"""Tests for the PO-7b OrchestratorWatchdog class.

Mocks filesystem + subprocess + watchfiles at the boundary. No real
processes fire; no real file watcher runs; tests complete in <1s.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from orchestrator.watchdog import __main__ as wd_main

# Use relative paths here — classify_path normalizes absolute paths
# to repo-relative posix form before matching against this dict.
_EVENT_SOURCES = {
    "beacon": "ai-queue/orchestrator_status/handoff_status.md",
}


@pytest.fixture
def fake_repo(tmp_path: Path) -> Path:
    """A throwaway repo-root with the beacon event-source file created."""
    root = tmp_path / "repo"
    (root / "ai-queue/orchestrator_status").mkdir(parents=True)
    (root / "ai-queue/orchestrator_status/handoff_status.md").write_text("stub")
    return root


def _fake_graph(triggers_path: str = "ai-queue/orchestrator_status/handoff_status.md"):
    """Minimal fake graph with one path_modified trigger."""
    from orchestrator.graph_schema import (
        BudgetSpec,
        Node,
        ProjectGraph,
        ProjectSpec,
        TriggerSpec,
        UIHints,
    )
    return ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="testproj", display_name="t"),
        budget=BudgetSpec(),
        nodes=[Node(id="n_0", role="supervisor", kind="x", config={}, ui=UIHints())],
        edges=[],
        triggers=[TriggerSpec(event="path_modified", path=triggers_path)],
    )


@pytest.fixture
def fake_registry():
    reg = MagicMock()
    reg.active_project_name.return_value = "default"
    reg.load_project.return_value = _fake_graph()
    return reg


@pytest.fixture
def fake_coordinator():
    coord = MagicMock()
    coord.read.return_value = None  # no lock by default
    return coord


@pytest.fixture
def watchdog(
    fake_repo: Path, fake_registry, fake_coordinator, tmp_path: Path,
):
    """Build a watchdog wired to tmp paths + fakes."""
    return wd_main.OrchestratorWatchdog(
        repo_root=fake_repo,
        event_sources=dict(_EVENT_SOURCES),
        socket_path=tmp_path / "test.sock",
        registry=fake_registry,
        coordinator=fake_coordinator,
    )


# ── _dispatch_command ────────────────────────────────────────────────


@pytest.mark.anyio
async def test_dispatch_command_status_returns_expected_shape(watchdog):
    res = await watchdog._dispatch_command({"cmd": "status"})
    assert res["ok"] is True
    assert res["active_project"] == "default"
    assert res["active_runs"] == 0
    assert res["coordinator_held_by"] is None


@pytest.mark.anyio
async def test_dispatch_command_launch_with_explicit_project(watchdog):
    with patch.object(watchdog, "_spawn_run") as mock_spawn:
        res = await watchdog._dispatch_command(
            {"cmd": "launch", "project": "default"},
        )
    assert res["ok"] is True
    assert res["launched"] == "default"
    assert res["nodes"] == 1
    mock_spawn.assert_called_once_with(
        graph_name="default",
        trigger_event="manual",
        trigger_path="socket-launch",
        trigger_metadata=None,
    )


@pytest.mark.anyio
async def test_dispatch_command_launch_defaults_to_active_project(watchdog):
    watchdog.registry.active_project_name.return_value = "active-proj"
    with patch.object(watchdog, "_spawn_run") as mock_spawn:
        res = await watchdog._dispatch_command({"cmd": "launch"})
    assert res["ok"] is True
    assert res["launched"] == "active-proj"
    mock_spawn.assert_called_once_with(
        graph_name="active-proj",
        trigger_event="manual",
        trigger_path="socket-launch",
        trigger_metadata=None,
    )


@pytest.mark.anyio
async def test_dispatch_command_launch_honors_reason_as_trigger_path(watchdog):
    with patch.object(watchdog, "_spawn_run") as mock_spawn:
        await watchdog._dispatch_command(
            {"cmd": "launch", "project": "default", "reason": "dashboard-click"},
        )
    mock_spawn.assert_called_once_with(
        graph_name="default",
        trigger_event="manual",
        trigger_path="dashboard-click",
        trigger_metadata=None,
    )


@pytest.mark.anyio
async def test_dispatch_command_launch_forwards_metadata(watchdog):
    """task_md / repo_path metadata on the launch cmd reaches _spawn_run."""
    with patch.object(watchdog, "_spawn_run") as mock_spawn:
        await watchdog._dispatch_command({
            "cmd": "launch", "project": "default",
            "metadata": {"task_md": "do thing", "repo_path": "/tmp/r"},
        })
    mock_spawn.assert_called_once_with(
        graph_name="default",
        trigger_event="manual",
        trigger_path="socket-launch",
        trigger_metadata={"task_md": "do thing", "repo_path": "/tmp/r"},
    )


@pytest.mark.anyio
async def test_dispatch_command_launch_rejects_load_failure(watchdog):
    watchdog.registry.load_project.side_effect = ValueError("bad graph")
    res = await watchdog._dispatch_command(
        {"cmd": "launch", "project": "bad"},
    )
    assert res["ok"] is False
    assert "bad graph" in res["error"]
    assert "bad" in res["error"]


@pytest.mark.anyio
async def test_dispatch_command_launch_rejects_non_string_reason(watchdog):
    res = await watchdog._dispatch_command(
        {"cmd": "launch", "project": "default", "reason": {"bad": "type"}},
    )
    assert res["ok"] is False
    assert "reason must be a non-empty string" in res["error"]


@pytest.mark.anyio
async def test_dispatch_command_abort_cancels_active_runs(watchdog):
    task1 = MagicMock(spec=asyncio.Task)
    task2 = MagicMock(spec=asyncio.Task)
    watchdog._active_runs = {task1, task2}

    res = await watchdog._dispatch_command({"cmd": "abort"})
    assert res["ok"] is True
    assert res["cancelled"] == 2
    task1.cancel.assert_called_once()
    task2.cancel.assert_called_once()


@pytest.mark.anyio
async def test_dispatch_command_stop_sets_stop_event(watchdog):
    watchdog._stop = asyncio.Event()
    res = await watchdog._dispatch_command({"cmd": "stop"})
    assert res["ok"] is True
    assert res["stopping"] is True
    assert watchdog._stop.is_set() is True


@pytest.mark.anyio
async def test_dispatch_command_unknown_returns_error(watchdog):
    res = await watchdog._dispatch_command({"cmd": "nope"})
    assert res["ok"] is False
    assert "unknown cmd" in res["error"]
    assert "nope" in res["error"]


# ── _handle_change ───────────────────────────────────────────────────


@pytest.mark.anyio
async def test_handle_change_ignores_unknown_path(watchdog):
    """Path outside the repo's event_sources → no dispatch, no registry call."""
    unrelated = str(watchdog.repo_root / "some_untracked.md")
    # create the file so _as_repo_relative can resolve it
    Path(unrelated).write_text("stub")
    with patch.object(watchdog, "_spawn_run") as mock_spawn:
        await watchdog._handle_change(unrelated)
    mock_spawn.assert_not_called()
    watchdog.registry.load_project.assert_not_called()


@pytest.mark.anyio
async def test_handle_change_debounces_rapid_events(watchdog, monkeypatch):
    """Two changes to the same source within _DISPATCH_DEBOUNCE_S → one dispatch."""
    monkeypatch.setattr(wd_main, "_DISPATCH_DEBOUNCE_S", 60.0)
    event_path = str(
        watchdog.repo_root / "ai-queue/orchestrator_status/handoff_status.md",
    )
    with patch.object(watchdog, "_spawn_run") as mock_spawn:
        await watchdog._handle_change(event_path)
        await watchdog._handle_change(event_path)
    assert mock_spawn.call_count == 1


@pytest.mark.anyio
async def test_handle_change_skips_when_graph_does_not_want_event(watchdog):
    """Graph trigger declared for a different path → no dispatch."""
    watchdog.registry.load_project.return_value = _fake_graph(
        triggers_path="some/other/thing.md",
    )
    event_path = str(
        watchdog.repo_root / "ai-queue/orchestrator_status/handoff_status.md",
    )
    with patch.object(watchdog, "_spawn_run") as mock_spawn:
        await watchdog._handle_change(event_path)
    mock_spawn.assert_not_called()


@pytest.mark.anyio
async def test_handle_change_skips_when_coordinator_is_held(watchdog):
    """Coordinator lock held → don't fan out a new dispatch."""
    watchdog.coordinator.read.return_value = SimpleNamespace(mode="other")
    event_path = str(
        watchdog.repo_root / "ai-queue/orchestrator_status/handoff_status.md",
    )
    with patch.object(watchdog, "_spawn_run") as mock_spawn:
        await watchdog._handle_change(event_path)
    mock_spawn.assert_not_called()


@pytest.mark.anyio
async def test_handle_change_survives_load_project_error(watchdog):
    """load_project raising is logged + absorbed; no crash."""
    watchdog.registry.load_project.side_effect = RuntimeError("corrupt")
    event_path = str(
        watchdog.repo_root / "ai-queue/orchestrator_status/handoff_status.md",
    )
    with patch.object(watchdog, "_spawn_run") as mock_spawn:
        await watchdog._handle_change(event_path)  # must not raise
    mock_spawn.assert_not_called()


# ── crash-hardening regressions ──────────────────────────────────────


@pytest.mark.anyio
async def test_handle_change_survives_relative_to_error(watchdog, monkeypatch):
    """Path normalization errors are absorbed so file-watch keeps running."""
    monkeypatch.setattr(wd_main, "classify_path", lambda *_args, **_kwargs: "beacon")
    with patch.object(watchdog, "_spawn_run") as mock_spawn:
        await watchdog._handle_change("/tmp/not-under-repo.md")
    mock_spawn.assert_not_called()


@pytest.mark.anyio
async def test_watch_files_without_watchfiles_waits_for_stop(watchdog, monkeypatch):
    """Missing watchfiles does not crash watchdog; it idles until stop."""
    monkeypatch.setattr(wd_main, "awatch", None)
    watchdog._stop = asyncio.Event()
    task = asyncio.create_task(watchdog._watch_files())
    await asyncio.sleep(0)
    watchdog._stop.set()
    await asyncio.wait_for(task, timeout=1.0)


@pytest.mark.anyio
async def test_watch_files_survives_handle_change_exception(watchdog, monkeypatch):
    """One bad event handler call is logged + swallowed, not process-fatal."""
    event_path = str(
        watchdog.repo_root / "ai-queue/orchestrator_status/handoff_status.md",
    )

    async def fake_awatch(*_args, **_kwargs):
        yield {(None, event_path)}
        watchdog._stop.set()

    async def boom(_raw_path: str):
        raise RuntimeError("boom")

    monkeypatch.setattr(wd_main, "awatch", fake_awatch)
    monkeypatch.setattr(watchdog, "_handle_change", boom)
    watchdog._stop = asyncio.Event()
    await asyncio.wait_for(watchdog._watch_files(), timeout=1.0)


# ── _cleanup_socket ──────────────────────────────────────────────────


def test_cleanup_socket_is_idempotent(watchdog, tmp_path: Path):
    """Calling cleanup on a missing path is a no-op both times."""
    watchdog.socket_path = tmp_path / "does_not_exist.sock"
    watchdog._cleanup_socket()
    watchdog._cleanup_socket()
    assert not watchdog.socket_path.exists()


def test_cleanup_socket_removes_existing_file(watchdog, tmp_path: Path):
    """Cleanup unlinks an existing socket file."""
    sock = tmp_path / "stale.sock"
    sock.touch()
    watchdog.socket_path = sock
    watchdog._cleanup_socket()
    assert not sock.exists()


def test_serve_socket_refuses_to_clobber_a_live_listener(watchdog):
    """A second watchdog must not unlink the first one's socket. It did,
    until 2026-08-28, and the systemd unit ran for a day with no control
    channel. Red proof: remove the ``_socket_is_live`` check."""
    import asyncio
    import socket as _socket

    live = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    live.bind(str(watchdog.socket_path))
    live.listen(1)
    try:
        watchdog._stop = asyncio.Event()
        with pytest.raises(RuntimeError, match="already listening"):
            asyncio.run(watchdog._serve_socket())
        assert watchdog.socket_path.exists(), "the live socket was left alone"
    finally:
        live.close()


def test_a_stale_socket_file_is_not_live(watchdog):
    """A file nobody answers on is cleaned up as before."""
    import socket as _socket

    stale = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    stale.bind(str(watchdog.socket_path))
    stale.close()                       # file stays; nothing listens
    assert watchdog.socket_path.exists()
    assert wd_main._socket_is_live(watchdog.socket_path) is False


def test_cleanup_socket_leaves_a_live_socket_alone(watchdog):
    """``run()``'s finally calls cleanup even when this object never bound
    the socket. If something is listening at the path, it is not ours to
    delete. Red proof: drop the ``_socket_is_live`` check from
    ``_cleanup_socket``."""
    import socket as _socket

    live = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    live.bind(str(watchdog.socket_path))
    live.listen(1)
    try:
        watchdog._cleanup_socket()
        assert watchdog.socket_path.exists(), "a live socket was unlinked"
    finally:
        live.close()
