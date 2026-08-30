"""Tests for the mode coordinator (D52v3 Phase 3 Slice 3.2)."""
from __future__ import annotations

import json
import multiprocessing
import os
from pathlib import Path

import pytest

from orchestrator.modes.coordinator import (
    ActiveMode,
    Coordinator,
    CoordinatorError,
    CoordinatorLocked,
    CoordinatorLockMismatch,
)

# ── fixtures ─────────────────────────────────────────────────────────


@pytest.fixture
def tmp_coordinator(tmp_path):
    """A Coordinator pointed at a tmp file."""
    return Coordinator(path=tmp_path / "current_mode.json")


# ── read ─────────────────────────────────────────────────────────────


def test_read_returns_none_when_file_missing(tmp_coordinator):
    assert tmp_coordinator.read() is None


def test_read_returns_active_mode_when_file_present(tmp_coordinator):
    tmp_coordinator.acquire(mode="red_team", run_id="rt-001")
    holder = tmp_coordinator.read()
    assert holder is not None
    assert holder.mode == "red_team"
    assert holder.run_id == "rt-001"
    assert holder.pid == os.getpid()


def test_read_returns_none_on_unparseable_json(tmp_coordinator):
    tmp_coordinator.path.parent.mkdir(parents=True, exist_ok=True)
    tmp_coordinator.path.write_text("{not valid json", encoding="utf-8")
    assert tmp_coordinator.read() is None


def test_read_returns_none_on_missing_fields(tmp_coordinator):
    tmp_coordinator.path.parent.mkdir(parents=True, exist_ok=True)
    tmp_coordinator.path.write_text(
        json.dumps({"mode": "partial"}), encoding="utf-8",
    )
    assert tmp_coordinator.read() is None


# ── acquire ──────────────────────────────────────────────────────────


def test_acquire_writes_json(tmp_coordinator):
    record = tmp_coordinator.acquire(mode="sprint_dispatch", run_id="sd-001")
    assert record.mode == "sprint_dispatch"
    assert record.run_id == "sd-001"
    assert tmp_coordinator.path.exists()
    data = json.loads(tmp_coordinator.path.read_text())
    assert data["mode"] == "sprint_dispatch"
    assert data["run_id"] == "sd-001"
    assert data["pid"] == os.getpid()


def test_acquire_when_held_raises_locked(tmp_coordinator):
    tmp_coordinator.acquire(mode="a", run_id="a-1")
    with pytest.raises(CoordinatorLocked) as exc_info:
        tmp_coordinator.acquire(mode="b", run_id="b-1")
    assert exc_info.value.holder.mode == "a"
    assert exc_info.value.holder.run_id == "a-1"


def test_acquire_rejects_empty_mode(tmp_coordinator):
    with pytest.raises(ValueError):
        tmp_coordinator.acquire(mode="", run_id="x")


def test_acquire_rejects_empty_run_id(tmp_coordinator):
    with pytest.raises(ValueError):
        tmp_coordinator.acquire(mode="x", run_id="")


def test_acquire_raises_locked_even_on_unparseable_existing(tmp_coordinator):
    """If the file exists but is garbage, acquire must still refuse —
    force_release is the correct tool for that case."""
    tmp_coordinator.path.parent.mkdir(parents=True, exist_ok=True)
    tmp_coordinator.path.write_text("garbage", encoding="utf-8")
    with pytest.raises(CoordinatorLocked):
        tmp_coordinator.acquire(mode="x", run_id="x-1")


# ── release ──────────────────────────────────────────────────────────


def test_release_removes_file_when_run_id_matches(tmp_coordinator):
    tmp_coordinator.acquire(mode="m", run_id="m-1")
    assert tmp_coordinator.path.exists()
    tmp_coordinator.release(run_id="m-1")
    assert not tmp_coordinator.path.exists()


def test_release_raises_on_run_id_mismatch(tmp_coordinator):
    tmp_coordinator.acquire(mode="m", run_id="m-1")
    with pytest.raises(CoordinatorLockMismatch):
        tmp_coordinator.release(run_id="wrong-id")
    # File still present — not released.
    assert tmp_coordinator.path.exists()


def test_release_raises_when_not_held(tmp_coordinator):
    with pytest.raises(CoordinatorLockMismatch):
        tmp_coordinator.release(run_id="any")


def test_release_rejects_empty_run_id(tmp_coordinator):
    with pytest.raises(ValueError):
        tmp_coordinator.release(run_id="")


# ── force_release ────────────────────────────────────────────────────


def test_force_release_returns_prior_holder(tmp_coordinator, caplog):
    tmp_coordinator.acquire(mode="m", run_id="m-1")
    prior = tmp_coordinator.force_release(reason="supervisor override for test")
    assert prior is not None
    assert prior.mode == "m"
    assert prior.run_id == "m-1"
    assert not tmp_coordinator.path.exists()
    # Audit trail: WARNING log with the reason embedded.
    assert any(
        "FORCE-RELEASE" in r.message and "supervisor override for test" in r.message
        for r in caplog.records
    )


def test_force_release_returns_none_when_not_held(tmp_coordinator):
    assert tmp_coordinator.force_release(reason="sanity check") is None


def test_force_release_requires_reason(tmp_coordinator):
    with pytest.raises(ValueError):
        tmp_coordinator.force_release(reason="")


def test_force_release_wipes_even_unparseable_file(tmp_coordinator, caplog):
    """A stale/corrupt current_mode.json must be clearable by supervisor."""
    tmp_coordinator.path.parent.mkdir(parents=True, exist_ok=True)
    tmp_coordinator.path.write_text("garbage", encoding="utf-8")
    tmp_coordinator.force_release(reason="clearing corrupt file")
    assert not tmp_coordinator.path.exists()


# ── acquire/release cycle ────────────────────────────────────────────


def test_acquire_release_cycle_allows_reacquisition(tmp_coordinator):
    tmp_coordinator.acquire(mode="a", run_id="a-1")
    tmp_coordinator.release(run_id="a-1")
    # Now a different mode can acquire.
    record = tmp_coordinator.acquire(mode="b", run_id="b-1")
    assert record.mode == "b"


# ── cross-process mutual exclusion ───────────────────────────────────


def _acquire_in_worker(path_str: str, mode: str, run_id: str, queue):
    """Run in a forked worker. Report success/failure back via queue."""
    coord = Coordinator(path=Path(path_str))
    try:
        coord.acquire(mode=mode, run_id=run_id)
        queue.put(("ok", run_id))
    except CoordinatorLocked as exc:
        queue.put(("locked", exc.holder.run_id))
    except Exception as exc:  # pragma: no cover
        queue.put(("error", f"{type(exc).__name__}: {exc}"))


def test_cross_process_mutual_exclusion(tmp_coordinator):
    """Two processes racing to acquire — exactly one wins."""
    ctx = multiprocessing.get_context("fork")
    q = ctx.Queue()
    p1 = ctx.Process(
        target=_acquire_in_worker,
        args=(str(tmp_coordinator.path), "p1", "p1-1", q),
    )
    p2 = ctx.Process(
        target=_acquire_in_worker,
        args=(str(tmp_coordinator.path), "p2", "p2-1", q),
    )
    p1.start()
    p2.start()
    p1.join(timeout=5)
    p2.join(timeout=5)

    results = [q.get(timeout=1) for _ in range(2)]
    outcomes = sorted(r[0] for r in results)
    # One wins (ok), one loses (locked).
    assert outcomes == ["locked", "ok"], f"unexpected: {results}"


# ── ActiveMode dataclass ─────────────────────────────────────────────


def test_active_mode_roundtrip():
    am = ActiveMode(
        mode="t", run_id="t-1", started_at="2026-04-18T12:00:00+00:00",
        pid=42, acquired_by="host",
    )
    d = am.to_dict()
    assert ActiveMode.from_dict(d) == am


def test_active_mode_from_dict_accepts_missing_acquired_by():
    am = ActiveMode.from_dict({
        "mode": "t", "run_id": "t-1",
        "started_at": "2026-04-18T12:00:00+00:00", "pid": 42,
    })
    assert am.acquired_by == "unknown"


def test_coordinator_locked_is_coordinator_error(tmp_coordinator):
    tmp_coordinator.acquire(mode="a", run_id="a-1")
    with pytest.raises(CoordinatorError):
        tmp_coordinator.acquire(mode="b", run_id="b-1")


# ── default path ─────────────────────────────────────────────────────


def test_default_path_is_canonical():
    coord = Coordinator()
    assert str(coord.path).endswith(
        "ai-queue/operations/current_mode.json"
    )


# ── zero-byte window regression (Gemma H1 fix) ───────────────────────


def test_acquire_never_leaves_zero_byte_or_partial_file(tmp_coordinator):
    """After acquire() returns, the coordinator file must contain the
    FULL payload — no zero-byte or partial-write window. The tmpfile +
    os.link pattern guarantees this; a naive O_EXCL + os.write would
    leave a zero-byte file if killed between syscalls."""
    tmp_coordinator.acquire(mode="m", run_id="zero-byte-check")
    data = tmp_coordinator.path.read_bytes()
    assert len(data) > 0, "coordinator file is zero bytes"
    parsed = json.loads(data)
    assert parsed["mode"] == "m"
    assert parsed["run_id"] == "zero-byte-check"


def test_acquire_cleans_tmpfile_on_success(tmp_coordinator):
    """The per-PID tmpfile must be unlinked after a successful acquire,
    even on the happy path — no accumulation of .tmp.pidN.* litter."""
    tmp_coordinator.acquire(mode="m", run_id="tmp-cleanup")
    leftover = list(tmp_coordinator.path.parent.glob("current_mode.json.tmp*"))
    assert leftover == []


def test_acquire_cleans_tmpfile_on_contention(tmp_coordinator):
    """If link() fails because another holder exists, the staging
    tmpfile must still be unlinked — the finally guarantees no leak."""
    tmp_coordinator.acquire(mode="a", run_id="a-1")
    with pytest.raises(CoordinatorLocked):
        tmp_coordinator.acquire(mode="b", run_id="b-1")
    leftover = list(tmp_coordinator.path.parent.glob("current_mode.json.tmp*"))
    assert leftover == []
