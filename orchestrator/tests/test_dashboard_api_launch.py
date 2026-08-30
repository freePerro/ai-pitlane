"""Tests for the launch / abort / status handlers.

These used to monkeypatch ``_call_watchdog`` and assert the exact JSON sent
over a unix socket. The socket is gone (``plans/0003`` Option E), so the
mechanism assertions went with it — but **every contract assertion they made
is preserved**, because the dashboard's Launch button was working and the
point of the change was what happens behind it.

Kept from the socket-era suite: 200 with ``launched`` on success, 400 for a
non-string ``reason`` / ``task_md`` / ``repo_path`` *without* calling the
launcher, 400 when the launcher reports failure, and ``cancelled`` in the
abort response.

Dropped deliberately: the two 503 "watchdog not running" tests. There is no
longer anything that can be not-running, and keeping a test for an
unreachable state would be a test that can never fail for a real defect.
"""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from orchestrator import run_launcher
from orchestrator.dashboard_api import launch as launch_mod


# ── fixtures ─────────────────────────────────────────────────────────


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A real graph on disk, since the handler now loads one itself."""
    projects = tmp_path / "ai-queue" / "operations" / "projects"
    projects.mkdir(parents=True)
    (projects / "default.graph.json").write_text(json.dumps({
        "schema_version": 1,
        "project": {"name": "default", "display_name": "default"},
        "budget": {"daily_usd_cap": 1.0, "mode": "hard", "enforcers": []},
        "nodes": [
            {"id": "a", "role": "supervisor", "kind": "deterministic_python",
             "config": {}, "ui": {"position": {"x": 0, "y": 0}}},
            {"id": "b", "role": "scanner", "kind": "adversarial_two_pass",
             "config": {}, "ui": {"position": {"x": 1, "y": 0}}},
        ],
        "edges": [],
        "triggers": [{"event": "manual", "path": None, "schedule": None,
                      "metadata": {}}],
    }), encoding="utf-8")

    monkeypatch.setattr(launch_mod, "PATHS",
                        SimpleNamespace(workspace_root=tmp_path))

    import orchestrator.modes.project_registry as reg_mod
    monkeypatch.setattr(
        reg_mod, "ProjectRegistry",
        lambda *a, **k: SimpleNamespace(active_project_name=lambda: "default"))
    return tmp_path


# ── launch ───────────────────────────────────────────────────────────


def test_launch_returns_success_and_the_project(project, monkeypatch):
    monkeypatch.setattr(run_launcher, "launch", MagicMock(return_value={
        "ok": True, "launched": "default", "unit": "pitlane-run-default-1",
        "supervisor": "systemd"}))
    status, _, body = launch_mod.launch(project="default", reason="test")
    assert status == 200
    payload = json.loads(body.decode())
    assert payload["launched"] == "default"
    assert payload["nodes"] == 2, "node count must survive the rewrite"


def test_launch_forwards_reason_and_metadata(project, monkeypatch):
    spy = MagicMock(return_value={"ok": True, "launched": "default"})
    monkeypatch.setattr(run_launcher, "launch", spy)
    launch_mod.launch(project="default", reason="why",
                      task_md="do a thing", repo_path="/tmp/r")
    kwargs = spy.call_args.kwargs
    assert kwargs["reason"] == "why"
    assert kwargs["metadata"]["task_md"] == "do a thing"
    assert kwargs["metadata"]["repo_path"] == "/tmp/r", (
        "repo_path must reach the run, or the operator cannot retarget it")


def test_launch_defaults_the_reason_and_the_project(project, monkeypatch):
    spy = MagicMock(return_value={"ok": True})
    monkeypatch.setattr(run_launcher, "launch", spy)
    launch_mod.launch(project=None)
    assert spy.call_args.kwargs["reason"] == "dashboard-click"
    assert spy.call_args.kwargs["project"] == "default", (
        "a launch with no project must use the ACTIVE project")


def test_launch_400_when_the_graph_will_not_load(project, monkeypatch):
    monkeypatch.setattr(run_launcher, "launch",
                        MagicMock(side_effect=AssertionError("must not be called")))
    status, _, body = launch_mod.launch(project="nope")
    assert status == 400
    assert "nope" in body.decode()


def test_launch_400_when_the_launcher_reports_failure(project, monkeypatch):
    monkeypatch.setattr(run_launcher, "launch", MagicMock(
        return_value={"ok": False, "error": "bad graph"}))
    status, _, body = launch_mod.launch(project="default")
    assert status == 400
    assert "bad graph" in body.decode()


@pytest.mark.parametrize("kwargs,expected", [
    ({"reason": {"bad": "type"}}, "reason must be a string"),
    ({"task_md": 123}, "task_md must be a string"),
    ({"repo_path": ["bad"]}, "repo_path must be a string"),
    ({"reason": "   "}, "non-empty"),
])
def test_launch_400_on_bad_input_without_starting_anything(
        project, monkeypatch, kwargs, expected):
    """Validation must happen BEFORE anything is spawned."""
    spy = MagicMock(return_value={"ok": True})
    monkeypatch.setattr(run_launcher, "launch", spy)
    status, _, body = launch_mod.launch(**kwargs)
    assert status == 400
    assert expected in body.decode()
    spy.assert_not_called()


def test_launch_500_on_an_unexpected_error(project, monkeypatch):
    monkeypatch.setattr(run_launcher, "launch",
                        MagicMock(side_effect=RuntimeError("boom")))
    status, _, body = launch_mod.launch(project="default")
    assert status == 500
    assert "boom" in body.decode()


# ── abort ────────────────────────────────────────────────────────────


def test_abort_reports_what_it_stopped(monkeypatch):
    monkeypatch.setattr(run_launcher, "abort", MagicMock(
        return_value={"ok": True, "stopped": 2, "cancelled": 2, "units": ["a", "b"]}))
    status, _, body = launch_mod.abort()
    assert status == 200
    assert json.loads(body.decode())["cancelled"] == 2, (
        "the 'cancelled' key is the one the old API used; keep it")


def test_abort_400_when_it_could_not_stop_something(monkeypatch):
    monkeypatch.setattr(run_launcher, "abort", MagicMock(
        return_value={"ok": False, "error": "cannot abort"}))
    status, _, body = launch_mod.abort()
    assert status == 400
    assert "cannot abort" in body.decode()


# ── status ───────────────────────────────────────────────────────────


def test_status_400_when_it_cannot_be_read(monkeypatch):
    monkeypatch.setattr(run_launcher, "status", MagicMock(
        return_value={"ok": False, "error": "status unavailable"}))
    status, _, body = launch_mod.status()
    assert status == 400
    assert "status unavailable" in body.decode()


def test_status_passes_the_report_through_unchanged(monkeypatch):
    """The handler adds nothing and drops nothing. Which keys the dashboard
    reads is asserted in test_live_run_state by parsing the template against
    a real ``run_launcher.status`` payload — the hand-typed list that used
    to live here omitted ``active_run``, the one key the page keyed every
    live overlay on, and passed for months."""
    report = {"ok": True, "active_project": "default", "active_runs": 1,
              "coordinator_held_by": "graph", "active_run": None}
    monkeypatch.setattr(run_launcher, "status", MagicMock(return_value=report))
    status, _, body = launch_mod.status()
    assert status == 200
    assert json.loads(body.decode()) == report


def test_reload_plugins_passes_through(monkeypatch):
    monkeypatch.setattr(run_launcher, "reload_plugins", MagicMock(
        return_value={"ok": True, "imported": ["x"], "errors": []}))
    status, _, body = launch_mod.reload_plugins()
    assert status == 200
    assert json.loads(body.decode())["imported"] == ["x"]
