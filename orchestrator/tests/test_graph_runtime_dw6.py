"""D-W6 fix — per-role _invoke branches.

Each invocable role (scanner, reviewer, router, supervisor,
implementer, halt_detector) dispatches to the right plugin method
with a sensible config → args mapping. budget_enforcer as a node
raises a clear config-error.
"""
from __future__ import annotations

import pathlib
from datetime import datetime
from unittest.mock import MagicMock


from orchestrator.agents.protocols import (
    ImplementerResult,
    SystemState,
    SupervisorClassification,
    Verdict,
)
from orchestrator.graph_schema import (
    BudgetSpec, Edge, Node, Position, ProjectGraph, ProjectSpec,
    TriggerSpec, UIHints,
)
from orchestrator.modes.graph_runtime import GraphRuntime


def _graph_with_single_node(role: str, kind: str, **cfg) -> ProjectGraph:
    return ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="test", display_name="test"),
        budget=BudgetSpec(),
        nodes=[
            Node(id="n", role=role, kind=kind, config=dict(cfg),
                 ui=UIHints(position=Position())),
        ],
        edges=[],
        triggers=[TriggerSpec(event="manual")],
    )


def _temp_runs():
    """A throwaway runs directory.

    GraphRuntime defaults to the operator's REAL run history, and a test has
    no business writing there.
    """
    import tempfile

    return pathlib.Path(tempfile.mkdtemp(prefix="dw6-runs-"))


def _run_with_stub_plugin(graph: ProjectGraph, fake_plugin, monkeypatch,
                          tmp_path=None):
    """Monkeypatch resolve() to return our fake plugin, then execute.

    ``mode_runs_dir`` is passed deliberately: without it GraphRuntime writes
    into the operator's REAL run history. That was leaving seven directories
    there per suite run — 626 of them accumulated in one evening of repeated
    runs before anyone noticed.
    """
    import tempfile

    from orchestrator.modes import graph_runtime as gr
    monkeypatch.setattr(gr, "resolve", lambda role, kind: fake_plugin)
    monkeypatch.setattr(gr, "load_enforcers_for_project", lambda g: [])
    runs_dir = tmp_path or pathlib.Path(tempfile.mkdtemp(prefix="dw6-runs-"))
    rt = GraphRuntime(graph=graph, trigger=TriggerSpec(event="manual"),
                      mode_runs_dir=runs_dir)
    return rt.execute()


# ── supervisor ───────────────────────────────────────────────────────


def test_supervisor_dispatches_with_beacon_and_git(monkeypatch, tmp_path):
    # Write a minimal beacon so _read_text_safe returns non-empty
    beacon = tmp_path / "beacon.md"
    beacon.write_text("- state: `idle`\n- blocker: ``\n", encoding="utf-8")

    captured = {}
    fake_plugin = MagicMock()
    fake_plugin.classify.return_value = SupervisorClassification(
        verdict="HEALTHY", action="noop", reason="tests",
    )

    def classify(beacon_text, git_subjects, journal, now_utc, cfg):
        captured["beacon_text"] = beacon_text
        captured["git_subjects"] = git_subjects
        captured["journal"] = journal
        captured["now_utc"] = now_utc
        return fake_plugin.classify.return_value
    fake_plugin.classify.side_effect = classify

    # Stub git/journalctl helpers to avoid shelling out
    from orchestrator.modes import graph_runtime as gr
    monkeypatch.setattr(gr, "_recent_git_subjects",
        lambda n: [("abc123", "test commit")])
    # no journalctl_unit configured → _journalctl_tail not called

    graph = _graph_with_single_node(
        "supervisor", "deterministic_python",
        beacon_path=str(beacon),
    )
    run = _run_with_stub_plugin(graph, fake_plugin, monkeypatch)

    assert run.outputs["n"].error is None
    assert captured["beacon_text"].startswith("- state:")
    assert captured["git_subjects"] == [("abc123", "test commit")]
    assert captured["journal"] == []
    assert isinstance(captured["now_utc"], datetime)


def test_supervisor_pulls_journalctl_when_unit_configured(monkeypatch, tmp_path):
    from orchestrator.modes import graph_runtime as gr
    monkeypatch.setattr(gr, "_recent_git_subjects", lambda n: [])
    monkeypatch.setattr(gr, "_journalctl_tail",
        lambda unit, n: [f"line for {unit}"])

    captured = {}
    fake_plugin = MagicMock()
    def classify(beacon_text, git_subjects, journal, now_utc, cfg):
        captured["journal"] = journal
        return SupervisorClassification(
            verdict="HEALTHY", action="noop", reason="",
        )
    fake_plugin.classify.side_effect = classify

    graph = _graph_with_single_node(
        "supervisor", "deterministic_python",
        journalctl_unit="my-unit",
    )
    _run_with_stub_plugin(graph, fake_plugin, monkeypatch)
    assert captured["journal"] == ["line for my-unit"]


# ── implementer ──────────────────────────────────────────────────────


def test_implementer_passes_task_md_from_config(monkeypatch, tmp_path):
    task = tmp_path / "task.md"
    task.write_text("work", encoding="utf-8")

    captured = {}
    fake_plugin = MagicMock()
    def run(task_md_path, beacon_state):
        captured["task"] = task_md_path
        captured["beacon"] = beacon_state
        return ImplementerResult(success=True, commit_sha="deadbeef")
    fake_plugin.run.side_effect = run

    graph = _graph_with_single_node(
        "implementer", "gemma_local",
        task_md_path=str(task),
    )
    _run_with_stub_plugin(graph, fake_plugin, monkeypatch)

    assert captured["task"] == task
    assert captured["beacon"]["trigger_event"] == "manual"
    assert captured["beacon"]["task_id"] == "task"


def test_implementer_falls_back_to_trigger_path(monkeypatch, tmp_path):
    task = tmp_path / "from_trigger.md"
    task.write_text("t", encoding="utf-8")

    captured = {}
    fake_plugin = MagicMock()
    fake_plugin.run.side_effect = lambda p, st: (
        captured.setdefault("task", p)
        or ImplementerResult(success=True, commit_sha="x")
    )

    graph = _graph_with_single_node("implementer", "gemma_local")  # no task_md_path
    from orchestrator.modes import graph_runtime as gr
    monkeypatch.setattr(gr, "resolve", lambda role, kind: fake_plugin)
    monkeypatch.setattr(gr, "load_enforcers_for_project", lambda g: [])
    rt = GraphRuntime(graph=graph,
                      trigger=TriggerSpec(event="path_modified", path=str(task)),
                      mode_runs_dir=_temp_runs())
    rt.execute()
    assert captured["task"] == task


# ── halt_detector ────────────────────────────────────────────────────


def test_halt_detector_builds_system_state(monkeypatch, tmp_path):
    beacon = tmp_path / "beacon.md"
    beacon.write_text(
        "- state: `ready_for_claude`\n- blocker: `none`\n",
        encoding="utf-8",
    )

    captured = {}
    fake_plugin = MagicMock()
    def tick(state: SystemState):
        captured["state"] = state
        return None  # no halt
    fake_plugin.tick.side_effect = tick

    from orchestrator.modes import graph_runtime as gr
    monkeypatch.setattr(gr, "_recent_git_subjects",
        lambda n: [("sha", "subject")])

    graph = _graph_with_single_node(
        "halt_detector", "some_kind",
        beacon_path=str(beacon),
    )
    _run_with_stub_plugin(graph, fake_plugin, monkeypatch)

    s = captured["state"]
    assert s.beacon_state == "ready_for_claude"
    assert s.beacon_blocker == "none"
    assert s.recent_commits == [("sha", "subject")]


# ── budget_enforcer as node = error ──────────────────────────────────


def test_budget_enforcer_as_node_raises_clear_error(monkeypatch):
    fake_plugin = MagicMock()  # never invoked — the dispatch raises first
    graph = _graph_with_single_node("budget_enforcer", "noop")
    run = _run_with_stub_plugin(graph, fake_plugin, monkeypatch)

    err = run.outputs["n"].error or ""
    assert "not invocable as" in err or "not invocable" in err
    assert "budget.enforcers" in err


# ── end-to-end: default-shaped graph no longer NotImplementedErrors ──


def test_supervisor_implementer_reviewer_chain_executes(monkeypatch, tmp_path):
    """Regression: this is the shape the 'default' project has. Before
    D-W6 every node errored NotImplementedError; after, each plugin
    method is invoked and the outputs chain through."""
    from orchestrator.modes import graph_runtime as gr

    task = tmp_path / "task.md"
    task.write_text("x", encoding="utf-8")

    sup = MagicMock()
    sup.classify.return_value = SupervisorClassification(
        verdict="HEALTHY", action="noop", reason="",
    )
    imp = MagicMock()
    imp.run.return_value = ImplementerResult(success=True, commit_sha="abc")
    rev = MagicMock()
    rev.review_with_inputs = None
    rev.review.return_value = Verdict(verdict="accept", reason="ok")

    def fake_resolve(role, kind):
        return {"supervisor": sup, "implementer": imp, "reviewer": rev}[role]

    monkeypatch.setattr(gr, "resolve", fake_resolve)
    monkeypatch.setattr(gr, "load_enforcers_for_project", lambda g: [])
    monkeypatch.setattr(gr, "_recent_git_subjects", lambda n: [])

    graph = ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="default", display_name="default"),
        budget=BudgetSpec(),
        nodes=[
            Node(id="sup",  role="supervisor",  kind="deterministic_python",
                 config={}, ui=UIHints()),
            Node(id="imp",  role="implementer", kind="gemma_local",
                 config={"task_md_path": str(task)}, ui=UIHints()),
            Node(id="rev",  role="reviewer",    kind="local_ai",
                 config={}, ui=UIHints()),
        ],
        edges=[
            Edge(from_id="sup", to_id="imp"),
            Edge(from_id="imp", to_id="rev"),
        ],
        triggers=[TriggerSpec(event="manual")],
    )

    rt = GraphRuntime(graph=graph, trigger=TriggerSpec(event="manual"),
                      mode_runs_dir=_temp_runs())
    run = rt.execute()

    # All three nodes ran without error
    for node_id in ("sup", "imp", "rev"):
        err = run.outputs[node_id].error
        assert err is None, f"{node_id} errored: {err}"
    sup.classify.assert_called_once()
    imp.run.assert_called_once()
    rev.review.assert_called_once()
