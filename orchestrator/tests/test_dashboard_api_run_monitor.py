"""Tests for PO-14 run-monitor handlers."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from orchestrator.dashboard_api import run_monitor as rm


@pytest.fixture
def runs_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    d = tmp_path / "mode_runs"
    d.mkdir()
    monkeypatch.setattr(rm, "_MODE_RUNS_DIR", d)
    return d


def _write_run(
    runs_dir: Path, run_id: str, started_at: str, status: str = "complete",
) -> None:
    rd = runs_dir / run_id
    rd.mkdir()
    (rd / "state.json").write_text(json.dumps({
        "run_id": run_id,
        "project_name": "test",
        "trigger_event": "manual",
        "trigger_path": None,
        "started_at": started_at,
        "finished_at": "2026-04-19T03:00:00+00:00",
        "status": status,
        "outputs": {"n_1": {"node_id": "n_1", "error": None}},
    }))


def test_list_runs_empty_when_dir_missing(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(rm, "_MODE_RUNS_DIR", tmp_path / "nonexistent")
    status, _, body = rm.list_runs()
    assert status == 200
    assert json.loads(body.decode()) == {"runs": []}


def test_list_runs_returns_descending_by_started_at(runs_dir: Path):
    _write_run(runs_dir, "graph-20260419T010000111111Z-p1", "2026-04-19T01:00:00+00:00")
    _write_run(runs_dir, "graph-20260419T020000222222Z-p2", "2026-04-19T02:00:00+00:00")
    _write_run(runs_dir, "graph-20260419T030000333333Z-p3", "2026-04-19T03:00:00+00:00")
    status, _, body = rm.list_runs()
    assert status == 200
    runs = json.loads(body.decode())["runs"]
    assert len(runs) == 3
    # Descending by started_at
    assert runs[0]["run_id"] == "graph-20260419T030000333333Z-p3"
    assert runs[2]["run_id"] == "graph-20260419T010000111111Z-p1"
    # Brief view — no outputs
    assert "outputs" not in runs[0]


def test_list_runs_respects_limit(runs_dir: Path):
    for i in range(5):
        _write_run(
            runs_dir,
            f"graph-20260419T0{i}0000{i:06d}Z-p{i}",
            f"2026-04-19T0{i}:00:00+00:00",
        )
    status, _, body = rm.list_runs(limit=2)
    assert status == 200
    assert len(json.loads(body.decode())["runs"]) == 2


def test_list_runs_skips_dirs_without_state_json(runs_dir: Path):
    _write_run(runs_dir, "graph-20260419T010000111111Z-p1", "2026-04-19T01:00:00+00:00")
    (runs_dir / "graph-20260419T020000222222Z-p2").mkdir()  # no state.json
    status, _, body = rm.list_runs()
    assert json.loads(body.decode())["runs"][0]["run_id"].endswith("-p1")
    assert len(json.loads(body.decode())["runs"]) == 1


def test_list_runs_skips_non_graph_run_dirs(runs_dir: Path):
    _write_run(runs_dir, "graph-20260419T010000111111Z-p1", "2026-04-19T01:00:00+00:00")
    _write_run(runs_dir, "audit-fix-20260419T020000222222Z-p2", "2026-04-19T02:00:00+00:00")
    status, _, body = rm.list_runs()
    assert status == 200
    runs = json.loads(body.decode())["runs"]
    assert [r["run_id"] for r in runs] == ["graph-20260419T010000111111Z-p1"]


def test_get_run_returns_full_state(runs_dir: Path):
    run_id = "graph-20260419T010000111111Z-p1"
    _write_run(runs_dir, run_id, "2026-04-19T01:00:00+00:00")
    status, _, body = rm.get_run(run_id)
    assert status == 200
    data = json.loads(body.decode())
    assert data["run_id"] == run_id
    assert "outputs" in data


def test_get_run_400_for_invalid_id(runs_dir: Path):
    status, _, body = rm.get_run("../../etc/passwd")
    assert status == 400
    assert "invalid run_id" in body.decode()


def test_get_run_404_for_missing(runs_dir: Path):
    status, _, body = rm.get_run("graph-20260419T010000111111Z-p9")
    assert status == 404


def test_get_run_500_for_corrupt_state(runs_dir: Path):
    run_id = "graph-20260419T010000111111Z-p1"
    rd = runs_dir / run_id
    rd.mkdir()
    (rd / "state.json").write_text("{ not valid json }")
    status, _, body = rm.get_run(run_id)
    assert status == 500
    assert "corrupt" in body.decode()


# ── PO-14 S1: get_run_nodes ───────────────────────────────────────


def _write_run_with_outputs(
    runs_dir: Path, run_id: str, outputs: dict, status: str = "complete",
) -> None:
    rd = runs_dir / run_id
    rd.mkdir()
    (rd / "state.json").write_text(json.dumps({
        "run_id": run_id,
        "status": status,
        "started_at": "2026-04-19T01:00:00+00:00",
        "outputs": outputs,
    }))


def test_get_run_nodes_400_for_invalid_id(runs_dir: Path):
    status, _, _ = rm.get_run_nodes("nope")
    assert status == 400


def test_get_run_nodes_404_for_missing(runs_dir: Path):
    run_id = "graph-20260419T010000111111Z-p1"
    status, _, _ = rm.get_run_nodes(run_id)
    assert status == 404


def test_get_run_nodes_status_inference_for_a_finished_run(runs_dir: Path):
    """error → failed; skipped-prefix → skipped; any output → complete.

    A node with no output and no error in a FINISHED run is complete, not
    running: a plugin may return ``None`` (``halt`` does). Until 2026-08-28
    this test asserted ``running`` for that shape, and the dashboard showed
    192 phantom running nodes across 977 finished runs. The one exception
    is a node the runtime marked ``started_at`` and never finished — the
    run died on it, and that is ``failed`` with a reason that says so.
    """
    run_id = "graph-20260419T010000111111Z-p1"
    _write_run_with_outputs(runs_dir, run_id, {
        "n_fail":     {"node_id": "n_fail",     "role": "scanner",  "error": "boom"},
        "n_skipped":  {"node_id": "n_skipped",  "role": "impl",     "error": "skipped: router chose other branch"},
        "n_complete": {"node_id": "n_complete", "role": "reviewer", "verdict": "accept"},
        "n_legacy_none": {"node_id": "n_legacy_none", "role": "scanner"},
        "n_returned_none": {"node_id": "n_returned_none", "role": "halt_detector",
                            "output": None, "started_at": "2026-04-19T01:00:01+00:00",
                            "finished_at": "2026-04-19T01:00:02+00:00"},
        "n_interrupted": {"node_id": "n_interrupted", "role": "implementer",
                          "output": None, "error": None,
                          "started_at": "2026-04-19T01:00:03+00:00", "finished_at": None},
    }, status="failed")
    status, _, body = rm.get_run_nodes(run_id)
    assert status == 200
    payload = json.loads(body.decode())
    assert payload["finished"] is True
    nodes = payload["nodes"]
    assert nodes["n_fail"]["status"] == "failed"
    assert nodes["n_skipped"]["status"] == "skipped"
    assert nodes["n_complete"]["status"] == "complete"
    # Summary picks a sensible field
    assert "verdict" in nodes["n_complete"]["summary"]
    assert nodes["n_legacy_none"]["status"] == "complete", "pre-2026-08-28 entries were only ever written on return"
    assert nodes["n_returned_none"]["status"] == "complete"
    assert nodes["n_interrupted"]["status"] == "failed"
    assert nodes["n_interrupted"]["error"].startswith("interrupted:")
    assert "running" not in {n["status"] for n in nodes.values()}, (
        "a finished run has nothing running in it")


def test_get_run_nodes_shows_the_node_in_flight_while_the_run_is_unfinished(runs_dir: Path):
    """The runtime writes ``started_at`` before invoking a plugin; while the
    run is unfinished that node is ``running`` and everything returned is
    ``complete``. Red proof: make ``_derive_node_status`` ignore
    ``run_finished``."""
    run_id = "graph-20260419T010000111111Z-p1"
    _write_run_with_outputs(runs_dir, run_id, {
        "n_done":  {"node_id": "n_done", "role": "scanner", "output": "ok",
                    "started_at": "2026-04-19T01:00:01+00:00",
                    "finished_at": "2026-04-19T01:00:02+00:00"},
        "n_now":   {"node_id": "n_now", "role": "implementer", "output": None,
                    "error": None, "started_at": "2026-04-19T01:00:03+00:00",
                    "finished_at": None},
    }, status="running")
    status, _, body = rm.get_run_nodes(run_id)
    assert status == 200
    payload = json.loads(body.decode())
    assert payload["finished"] is False
    assert payload["nodes"]["n_done"]["status"] == "complete"
    assert payload["nodes"]["n_now"]["status"] == "running"
    assert payload["nodes"]["n_now"]["error"] is None
    # The viewer shows time elapsed for a running node, so it needs the
    # timestamp the runtime wrote — not the placeholder's 0.0 duration.
    assert payload["nodes"]["n_now"]["started_at"] == "2026-04-19T01:00:03+00:00"
    assert payload["nodes"]["n_now"]["finished_at"] is None
    assert payload["nodes"]["n_done"]["finished_at"] == "2026-04-19T01:00:02+00:00"


def test_a_hand_marked_failed_run_counts_as_finished(runs_dir: Path):
    """Seen 2026-08-27: ``status: failed`` with ``finished_at: null``, written
    by a person. Nothing in it is running."""
    run_id = "graph-20260419T010000111111Z-p1"
    _write_run_with_outputs(runs_dir, run_id, {
        "n_legacy_none": {"node_id": "n_legacy_none", "role": "scanner"},
    }, status="failed")
    _, _, body = rm.get_run_nodes(run_id)
    payload = json.loads(body.decode())
    assert payload["finished"] is True
    assert payload["nodes"]["n_legacy_none"]["status"] == "complete"


def test_get_run_nodes_500_for_read_error(runs_dir: Path, monkeypatch: pytest.MonkeyPatch):
    run_id = "graph-20260419T010000111111Z-p1"
    _write_run_with_outputs(runs_dir, run_id, {"n_1": {"node_id": "n_1"}})

    original_read_text = Path.read_text

    def _boom(self: Path, *args, **kwargs):
        if self == runs_dir / run_id / "state.json":
            raise OSError("read failure")
        return original_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", _boom)
    status, _, body = rm.get_run_nodes(run_id)
    assert status == 500
    assert "read failed" in body.decode()


def test_stream_run_returns_sse_snapshot(runs_dir: Path):
    run_id = "graph-20260419T010000111111Z-p1"
    _write_run(runs_dir, run_id, "2026-04-19T01:00:00+00:00")
    status, headers, body = rm.stream_run(run_id)
    assert status == 200
    assert headers["Content-Type"].startswith("text/event-stream")
    text = body.decode()
    assert "event: run" in text
    assert f'"run_id": "{run_id}"' in text


# ── 2026-09-01: usage records (state.json schema 2) ─────────────────────

_USAGE = {"model": "qwen3.8-27b", "provider": "local_llm", "input_tokens": 11842,
          "output_tokens": 1005, "finish_reason": "stop", "cost_usd": 0.0, "source": "server"}


def test_get_run_nodes_exposes_the_usage_record(runs_dir: Path):
    run_id = "graph-20260901T010000000000Z-p9"
    _write_run_with_outputs(runs_dir, run_id, {
        "rev": {"role": "reviewer", "kind": "x", "output_data": {"verdict": "accept"},
                "duration_seconds": 1.0, "finished_at": "2026-09-01T01:00:01+00:00", "usage": _USAGE},
        "quiet": {"role": "reviewer", "kind": "x", "output_data": {"verdict": "accept"},
                  "duration_seconds": 1.0, "finished_at": "2026-09-01T01:00:02+00:00"},
    })
    status, _, body = rm.get_run_nodes(run_id)
    nodes = json.loads(body)["nodes"]
    assert status == 200
    assert nodes["rev"]["usage"] == _USAGE
    assert nodes["quiet"]["usage"] is None, "absent is not zero"


def test_node_summary_falls_back_to_the_usage_line():
    out = {"output": "Verdict(verdict='accept')", "output_data": {"verdict": "accept"}, "usage": _USAGE}
    assert rm._node_summary(out) == "Verdict(verdict='accept') · qwen3.8-27b · 11,842→1,005 tok · $0.0000"
    with_session = {**out, "output_data": {"session": {"model": "claude-opus-5", "total_cost_usd": 1.5}}}
    assert rm._node_summary(with_session).endswith("claude-opus-5 · $1.5000"), "a session line still wins"
    estimated = {**_USAGE, "source": "estimate"}
    assert rm._node_usage_line(estimated).endswith("(estimated)")
    assert rm._node_usage_line(None) == ""


def test_compare_runs_reports_usage_deltas(runs_dir: Path):
    left, right = "graph-20260901T010000000000Z-p1", "graph-20260901T020000000000Z-p2"
    _write_run_with_outputs(runs_dir, left, {
        "rev": {"role": "reviewer", "kind": "x", "output_data": {"verdict": "accept"},
                "duration_seconds": 1.0, "usage": _USAGE},
        "only_right": {"role": "reviewer", "kind": "x", "output_data": {"ok": True}, "duration_seconds": 1.0},
    })
    _write_run_with_outputs(runs_dir, right, {
        "rev": {"role": "reviewer", "kind": "x", "output_data": {"verdict": "accept"},
                "duration_seconds": 1.0,
                "usage": {**_USAGE, "input_tokens": 12000, "output_tokens": 1000, "cost_usd": 0.01}},
        "only_right": {"role": "reviewer", "kind": "x", "output_data": {"ok": True},
                       "duration_seconds": 1.0, "usage": _USAGE},
    })
    status, _, body = rm.compare_runs(left, right)
    assert status == 200
    nodes = {n["node_id"]: n for n in json.loads(body)["nodes"]}
    assert nodes["rev"]["usage_delta"] == {"input_tokens": 158, "output_tokens": -5, "cost_usd": 0.01}
    assert nodes["rev"]["left_usage"] == _USAGE
    assert nodes["only_right"]["usage_delta"] is None, "a delta against nothing is not zero"
    assert nodes["only_right"]["left_usage"] is None and nodes["only_right"]["right_usage"] == _USAGE
