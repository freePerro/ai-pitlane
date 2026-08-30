"""Verify task_md + repo_path flow from launch button → implementer beacon_state.

The pipeline under test:
  HTTP body → launch_api.launch() → run_launcher metadata
  → ORCHESTRATOR_TRIGGER_METADATA on the transient unit's environment
  → graph_runtime_cli builds TriggerSpec(metadata=...)
  → graph_runtime implementer branch surfaces in beacon_state.

The middle hop used to be a unix socket command to the watchdog; it is now
a transient systemd unit (``plans/0003`` Option E). The plumbing either side
is unchanged, and that is exactly what these tests pin — an operator
retargeting the graph at another repo must keep working across that swap.

Stubs the launcher + the implementer plugin so the test runs without
spinning up real units or LLMs.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from orchestrator.agents import _builtin_registry  # noqa: F401
from orchestrator.agents import KINDS_BY_ROLE, _REGISTRY
from orchestrator.agents.protocols import (
    Implementer,
    ImplementerResult,
)
from orchestrator import run_launcher
from orchestrator.dashboard_api import launch as launch_api
from orchestrator.graph_schema import (
    BudgetSpec,
    EnforcerSpec,
    Node,
    ProjectGraph,
    ProjectSpec,
    TriggerSpec,
    UIHints,
)
from orchestrator.modes.graph_runtime import GraphRuntime


# ── 1. dashboard_api.launch builds the right socket command ──────────


def _workspace(tmp_path, monkeypatch):
    """A real graph on disk — the handler loads one before launching."""
    from types import SimpleNamespace

    projects = tmp_path / "ai-queue" / "operations" / "projects"
    projects.mkdir(parents=True, exist_ok=True)
    (projects / "default.graph.json").write_text(json.dumps({
        "schema_version": 1,
        "project": {"name": "default", "display_name": "default"},
        "budget": {"daily_usd_cap": 1.0, "mode": "hard", "enforcers": []},
        "nodes": [{"id": "a", "role": "supervisor",
                   "kind": "deterministic_python", "config": {},
                   "ui": {"position": {"x": 0, "y": 0}}}],
        "edges": [],
        "triggers": [{"event": "manual", "path": None, "schedule": None,
                      "metadata": {}}],
    }), encoding="utf-8")
    monkeypatch.setattr(launch_api, "PATHS",
                        SimpleNamespace(workspace_root=tmp_path))
    import orchestrator.modes.project_registry as reg_mod
    monkeypatch.setattr(reg_mod, "ProjectRegistry", lambda *a, **k:
                        SimpleNamespace(active_project_name=lambda: "default"))


def test_launch_api_forwards_task_md_and_repo_path(tmp_path, monkeypatch):
    """task_md + repo_path in the HTTP call become the run's metadata."""
    _workspace(tmp_path, monkeypatch)
    captured: dict = {}

    def fake_launch(**kwargs):
        captured.update(kwargs)
        return {"ok": True, "launched": kwargs.get("project")}

    monkeypatch.setattr(run_launcher, "launch", fake_launch)
    status, _, _ = launch_api.launch(
        project="default",
        task_md="# Add a /healthz endpoint",
        repo_path="/tmp/some-repo",
    )

    assert status == 200
    assert captured["project"] == "default"
    assert captured["metadata"] == {
        "task_md": "# Add a /healthz endpoint",
        "repo_path": "/tmp/some-repo",
    }


def test_launch_api_omits_metadata_when_no_overrides(tmp_path, monkeypatch):
    """No task_md / repo_path → no metadata forwarded."""
    _workspace(tmp_path, monkeypatch)
    captured: dict = {}

    def fake_launch(**kwargs):
        captured.update(kwargs)
        return {"ok": True}

    monkeypatch.setattr(run_launcher, "launch", fake_launch)
    launch_api.launch(project="default")

    assert not captured.get("metadata")


# ── 2. graph_runtime surfaces metadata into beacon_state ─────────────


class _CaptureImplementer(Implementer):
    """Records the task_md_path + beacon_state it was called with."""
    captured: list[tuple[Path, dict]] = []

    def __init__(self, **_kwargs):
        pass

    def run(self, task_md_path, beacon_state):
        type(self).captured.append((task_md_path, dict(beacon_state)))
        return ImplementerResult(success=True, commit_sha="0" * 40)


@pytest.fixture(autouse=True)
def _register_capture_implementer():
    """Register the temporary capture implementer per-test.

    This avoids leaking ``_test_capture`` into global collection state
    where other tests may reset the registry between collection and
    execution.
    """
    key = ("implementer", "_test_capture")
    _REGISTRY[key] = _CaptureImplementer
    KINDS_BY_ROLE.setdefault("implementer", set()).add("_test_capture")
    try:
        yield
    finally:
        _REGISTRY.pop(key, None)
        kinds = KINDS_BY_ROLE.get("implementer")
        if kinds is not None:
            kinds.discard("_test_capture")


def _minimal_graph_with_capture() -> ProjectGraph:
    return ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="capture_test"),
        budget=BudgetSpec(enforcers=[EnforcerSpec(kind="noop")]),
        nodes=[
            Node(
                id="impl_1", role="implementer", kind="_test_capture",
                config={}, ui=UIHints(),
            ),
        ],
        edges=[],
        triggers=[TriggerSpec(event="manual")],
    )


def test_implementer_receives_task_md_via_temp_file(tmp_path):
    """Inline task_md from trigger metadata is materialized as a temp file."""
    _CaptureImplementer.captured = []
    graph = _minimal_graph_with_capture()
    trigger = TriggerSpec(
        event="manual",
        metadata={"task_md": "do the thing", "repo_path": "/work/repo"},
    )
    runtime = GraphRuntime(graph, trigger=trigger, mode_runs_dir=tmp_path)
    runtime.execute()

    assert len(_CaptureImplementer.captured) == 1
    task_md_path, beacon_state = _CaptureImplementer.captured[0]
    assert task_md_path.read_text(encoding="utf-8") == "do the thing"
    # Inline task files are stored under the run's configured mode_runs_dir.
    assert str(task_md_path).startswith(str(tmp_path))
    assert beacon_state["repo_path"] == "/work/repo"
    # task_md itself is stripped from beacon_state — it's already on disk
    assert "task_md" not in beacon_state


def test_implementer_no_metadata_falls_back_to_default(tmp_path):
    """With a configured task_md_path, no trigger metadata is fine.

    (Manual launches with NO task and no node-config now raise a friendly
    error before invoking the implementer — see graph_runtime.py — so the
    test provides a valid task file via node config.)"""
    _CaptureImplementer.captured = []
    task_file = tmp_path / "task.md"
    task_file.write_text("default task body", encoding="utf-8")
    graph = ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="capture_test"),
        budget=BudgetSpec(enforcers=[EnforcerSpec(kind="noop")]),
        nodes=[Node(
            id="impl_1", role="implementer", kind="_test_capture",
            config={"task_md_path": str(task_file)}, ui=UIHints(),
        )],
        edges=[], triggers=[TriggerSpec(event="manual")],
    )
    runtime = GraphRuntime(graph, mode_runs_dir=tmp_path)
    runtime.execute()

    assert len(_CaptureImplementer.captured) == 1
    _, beacon_state = _CaptureImplementer.captured[0]
    assert "repo_path" not in beacon_state


def test_node_config_overrides_trigger_metadata(tmp_path):
    """Per-node beacon_state config wins over trigger metadata."""
    _CaptureImplementer.captured = []
    task_file = tmp_path / "task.md"
    task_file.write_text("config task body", encoding="utf-8")
    graph = ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="override_test"),
        budget=BudgetSpec(enforcers=[EnforcerSpec(kind="noop")]),
        nodes=[Node(
            id="impl_1", role="implementer", kind="_test_capture",
            config={
                "task_md_path": str(task_file),
                "beacon_state": {"repo_path": "/from/config"},
            },
            ui=UIHints(),
        )],
        edges=[],
        triggers=[TriggerSpec(event="manual")],
    )
    trigger = TriggerSpec(
        event="manual", metadata={"repo_path": "/from/trigger"},
    )
    runtime = GraphRuntime(graph, trigger=trigger, mode_runs_dir=tmp_path)
    runtime.execute()

    _, beacon_state = _CaptureImplementer.captured[0]
    assert beacon_state["repo_path"] == "/from/config"


# ── 3. graph_runtime_cli reads env into TriggerSpec.metadata ─────────


def test_graph_runtime_cli_env_to_trigger_metadata(tmp_path, monkeypatch):
    """ORCHESTRATOR_TRIGGER_METADATA env var becomes TriggerSpec.metadata."""
    from orchestrator.modes import graph_runtime_cli

    _CaptureImplementer.captured = []
    graph = _minimal_graph_with_capture()
    graph_path = tmp_path / "g.graph.json"
    from orchestrator.graph_schema import save_graph_to_json
    save_graph_to_json(graph, graph_path)

    monkeypatch.setenv("ORCHESTRATOR_TRIGGER_EVENT", "manual")
    monkeypatch.setenv(
        "ORCHESTRATOR_TRIGGER_METADATA",
        json.dumps({"task_md": "from env", "repo_path": "/env/repo"}),
    )
    monkeypatch.delenv("ORCHESTRATOR_TRIGGER_PATH", raising=False)

    rc = graph_runtime_cli.main([
        str(graph_path), "--mode-runs-dir", str(tmp_path / "runs"),
    ])
    assert rc == 0

    assert len(_CaptureImplementer.captured) == 1
    task_md_path, beacon_state = _CaptureImplementer.captured[0]
    assert task_md_path.read_text(encoding="utf-8") == "from env"
    assert beacon_state["repo_path"] == "/env/repo"


def test_graph_runtime_cli_invalid_metadata_json_warns_not_crashes(
    tmp_path, monkeypatch, capsys,
):
    """Bad JSON in env var → warning to stderr, run still proceeds."""
    from orchestrator.modes import graph_runtime_cli

    _CaptureImplementer.captured = []
    graph = _minimal_graph_with_capture()
    graph_path = tmp_path / "g.graph.json"
    from orchestrator.graph_schema import save_graph_to_json
    save_graph_to_json(graph, graph_path)
    task_file = tmp_path / "task.md"
    task_file.write_text("from trigger path", encoding="utf-8")

    monkeypatch.setenv("ORCHESTRATOR_TRIGGER_EVENT", "path_modified")
    monkeypatch.setenv("ORCHESTRATOR_TRIGGER_METADATA", "not-json{{")
    monkeypatch.setenv("ORCHESTRATOR_TRIGGER_PATH", str(task_file))

    rc = graph_runtime_cli.main([
        str(graph_path), "--mode-runs-dir", str(tmp_path / "runs"),
    ])
    assert rc == 0
    err = capsys.readouterr().err
    assert "ORCHESTRATOR_TRIGGER_METADATA" in err


def test_graph_runtime_ignores_non_string_repo_path_metadata(tmp_path):
    """Non-string repo_path metadata is ignored instead of crashing runtime init."""
    _CaptureImplementer.captured = []
    graph = _minimal_graph_with_capture()
    trigger = TriggerSpec(
        event="manual",
        metadata={"task_md": "ok", "repo_path": {"bad": "type"}},
    )
    runtime = GraphRuntime(graph, trigger=trigger, mode_runs_dir=tmp_path)
    runtime.execute()

    assert len(_CaptureImplementer.captured) == 1
    _, beacon_state = _CaptureImplementer.captured[0]
    assert "repo_path" not in beacon_state
