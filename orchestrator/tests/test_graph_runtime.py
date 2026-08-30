"""Tests for the GraphRuntime core (PO-4a — simple-chain only)."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from orchestrator.agents import register
from orchestrator.agents.protocols import (
    Finding,
    FindingsReport,
    ForEachResultBatch,
    Implementer,
    ImplementerResult,
    Reviewer,
    Scanner,
    Verdict,
)
from orchestrator.graph_schema import (
    BudgetSpec,
    Edge,
    Node,
    ProjectGraph,
    ProjectSpec,
    TriggerSpec,
)
from orchestrator.hooks import HookEvent, _reset_for_tests, hook
from orchestrator.modes.graph_runtime import (
    GraphRuntime,
    _topological_order,
)


@pytest.fixture(autouse=True)
def _reset_hooks():
    """Reset hooks before and after each test."""
    _reset_for_tests()
    yield
    _reset_for_tests()


@pytest.fixture
def stub_plugins():
    """Register deterministic stub Scanner + Reviewer plugins."""
    from orchestrator.agents import _REGISTRY, KINDS_BY_ROLE

    @register("scanner", "stub_scanner_po4a")
    class StubScanner(Scanner):
        def scan(self, scope):
            return FindingsReport(
                findings=[Finding(severity="medium", category="x", description="stub")],
                scanner_kind="stub_scanner_po4a",
                scope_description=scope.describe() if hasattr(scope, "describe") else "stub",
                pass_counts={},
            )

    @register("reviewer", "stub_reviewer_po4a")
    class StubReviewer(Reviewer):
        def review(self, head_sha, task_md_path, scan_results=None):
            return Verdict(verdict="accept", reason=f"saw {len(scan_results or [])} reports")

    yield StubScanner, StubReviewer

    _REGISTRY.pop(("scanner", "stub_scanner_po4a"), None)
    _REGISTRY.pop(("reviewer", "stub_reviewer_po4a"), None)
    KINDS_BY_ROLE.get("scanner", set()).discard("stub_scanner_po4a")
    KINDS_BY_ROLE.get("reviewer", set()).discard("stub_reviewer_po4a")


def _scanner_reviewer_graph() -> ProjectGraph:
    """Build a minimal valid scanner → reviewer graph."""
    return ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="test"),
        budget=BudgetSpec(),
        nodes=[
            Node(id="scan_1", role="scanner", kind="stub_scanner_po4a"),
            Node(id="rev_1", role="reviewer", kind="stub_reviewer_po4a"),
        ],
        edges=[Edge(from_id="scan_1", to_id="rev_1")],
        triggers=[TriggerSpec(event="manual")],
    )


def test_topological_order_simple_chain(stub_plugins):
    """Ordered list puts scanner before reviewer on a simple chain."""
    graph = _scanner_reviewer_graph()
    ordered = _topological_order(graph)
    assert [n.id for n in ordered] == ["scan_1", "rev_1"]


def test_topological_order_raises_on_cycle(stub_plugins):
    """A graph with a cycle raises RuntimeError('cycle')."""
    graph = _scanner_reviewer_graph()
    graph.edges.append(Edge(from_id="rev_1", to_id="scan_1"))
    with pytest.raises(RuntimeError, match="cycle"):
        _topological_order(graph)


def test_execute_scanner_reviewer_chain(stub_plugins, tmp_path):
    """Full simple-chain execution produces the expected outputs."""
    graph = _scanner_reviewer_graph()
    runtime = GraphRuntime(graph, mode_runs_dir=tmp_path)
    run = runtime.execute()
    assert run.status == "complete"
    assert "scan_1" in run.outputs
    assert "rev_1" in run.outputs
    assert isinstance(run.outputs["scan_1"].output, FindingsReport)
    assert isinstance(run.outputs["rev_1"].output, Verdict)
    assert run.outputs["rev_1"].output.verdict == "accept"
    assert "saw 1 reports" in run.outputs["rev_1"].output.reason


def test_foreach_primitive_fans_out_scanner_and_reviewer_sees_reports(tmp_path):
    """Foreach is DAG-safe: one batch node fans a downstream scanner out."""
    from orchestrator.agents import _REGISTRY, KINDS_BY_ROLE
    from orchestrator.agents.plugins import primitive_foreach  # noqa: F401

    @register("scanner", "foreach_scope_probe")
    class ForeachScopeProbe(Scanner):
        def scan(self, scope):
            files = [str(p) for p in scope.files]
            return FindingsReport(
                findings=[
                    Finding(
                        severity="low",
                        category="scope",
                        description=scope.describe(),
                        file=files[0] if files else "",
                    )
                ],
                scanner_kind="foreach_scope_probe",
                scope_description=scope.describe(),
            )

    @register("reviewer", "foreach_review_probe")
    class ForeachReviewProbe(Reviewer):
        def review(self, head_sha, task_md_path, scan_results=None):
            count = sum(len(r.findings) for r in (scan_results or []))
            return Verdict(verdict="accept", reason=f"findings={count}")

    try:
        graph = ProjectGraph(
            schema_version=1,
            project=ProjectSpec(name="foreach_test"),
            budget=BudgetSpec(),
            nodes=[
                Node(
                    id="each",
                    role="primitive",
                    kind="foreach",
                    config={
                        "item_source": "config_items",
                        "items": [
                            {"value": "a.py", "scan_mode": "file", "scan_path": "a.py"},
                            {"value": "b.py", "scan_mode": "file", "scan_path": "b.py"},
                        ],
                    },
                ),
                Node(id="scan", role="scanner", kind="foreach_scope_probe"),
                Node(id="review", role="reviewer", kind="foreach_review_probe"),
            ],
            edges=[
                Edge(from_id="each", to_id="scan", required=True),
                Edge(from_id="scan", to_id="review", required=True),
            ],
            triggers=[TriggerSpec(event="manual")],
        )
        run = GraphRuntime(graph, mode_runs_dir=tmp_path).execute()
        assert run.status == "complete"
        assert isinstance(run.outputs["scan"].output, ForEachResultBatch)
        assert [r.item.label for r in run.outputs["scan"].output.results] == ["a.py", "b.py"]
        assert run.outputs["review"].output.reason == "findings=2"
    finally:
        _REGISTRY.pop(("scanner", "foreach_scope_probe"), None)
        _REGISTRY.pop(("reviewer", "foreach_review_probe"), None)
        KINDS_BY_ROLE.get("scanner", set()).discard("foreach_scope_probe")
        KINDS_BY_ROLE.get("reviewer", set()).discard("foreach_review_probe")


def test_execute_persists_state_json(stub_plugins, tmp_path):
    """execute() writes state.json to the run directory."""
    graph = _scanner_reviewer_graph()
    runtime = GraphRuntime(graph, mode_runs_dir=tmp_path)
    runtime.execute()
    state_file = tmp_path / runtime.run_id / "state.json"
    assert state_file.exists()
    data = json.loads(state_file.read_text())
    assert data["status"] == "complete"


def test_execute_fires_before_and_after_run_hooks(stub_plugins, tmp_path):
    """BEFORE_RUN and AFTER_RUN hooks fire, in that order."""
    tokens: list[str] = []

    @hook(HookEvent.BEFORE_RUN)
    def _b(**kwargs):
        tokens.append("before")

    @hook(HookEvent.AFTER_RUN)
    def _a(**kwargs):
        tokens.append("after")

    graph = _scanner_reviewer_graph()
    GraphRuntime(graph, mode_runs_dir=tmp_path).execute()
    assert tokens == ["before", "after"]


def test_execute_fires_node_hooks_for_each_node(stub_plugins, tmp_path):
    """BEFORE + AFTER node-execute hooks fire once per node in order."""
    tokens: list[str] = []

    @hook(HookEvent.BEFORE_NODE_EXECUTE)
    def _b(**kwargs):
        tokens.append(f"before_{kwargs['node'].id}")

    @hook(HookEvent.AFTER_NODE_EXECUTE)
    def _a(**kwargs):
        tokens.append(f"after_{kwargs['node'].id}")

    graph = _scanner_reviewer_graph()
    GraphRuntime(graph, mode_runs_dir=tmp_path).execute()
    assert tokens == [
        "before_scan_1", "after_scan_1",
        "before_rev_1", "after_rev_1",
    ]


def test_node_failure_recorded_in_outputs(tmp_path):
    """A plugin that raises records its error and fails the run."""
    from orchestrator.agents import _REGISTRY, KINDS_BY_ROLE

    @register("scanner", "fail_scanner_po4a_a")
    class FailScanner(Scanner):
        def scan(self, scope):
            raise RuntimeError("boom")

    try:
        graph = ProjectGraph(
            schema_version=1, project=ProjectSpec(name="t"),
            budget=BudgetSpec(),
            nodes=[Node(id="n1", role="scanner", kind="fail_scanner_po4a_a")],
            edges=[], triggers=[TriggerSpec(event="manual")],
        )
        runtime = GraphRuntime(graph, mode_runs_dir=tmp_path)
        run = runtime.execute()
        assert run.status == "failed"
        assert "RuntimeError: boom" in (run.outputs["n1"].error or "")
    finally:
        _REGISTRY.pop(("scanner", "fail_scanner_po4a_a"), None)
        KINDS_BY_ROLE.get("scanner", set()).discard("fail_scanner_po4a_a")


def test_node_failure_fires_on_node_failure_hook(tmp_path):
    """ON_NODE_FAILURE hook receives the raised exception via kwargs."""
    from orchestrator.agents import _REGISTRY, KINDS_BY_ROLE

    @register("scanner", "fail_scanner_po4a_b")
    class FailScanner(Scanner):
        def scan(self, scope):
            raise ValueError("failed")

    captured: list = []

    @hook(HookEvent.ON_NODE_FAILURE)
    def _f(**kwargs):
        captured.append(kwargs["exception"])

    try:
        graph = ProjectGraph(
            schema_version=1, project=ProjectSpec(name="t"),
            budget=BudgetSpec(),
            nodes=[Node(id="n1", role="scanner", kind="fail_scanner_po4a_b")],
            edges=[], triggers=[TriggerSpec(event="manual")],
        )
        GraphRuntime(graph, mode_runs_dir=tmp_path).execute()
        assert len(captured) == 1
        assert isinstance(captured[0], ValueError)
    finally:
        _REGISTRY.pop(("scanner", "fail_scanner_po4a_b"), None)
        KINDS_BY_ROLE.get("scanner", set()).discard("fail_scanner_po4a_b")


def test_run_id_has_expected_shape(stub_plugins, tmp_path):
    """run_id matches graph-YYYYMMDDTHHMMSSmicrosZ-pPID pattern."""
    graph = _scanner_reviewer_graph()
    runtime = GraphRuntime(graph, mode_runs_dir=tmp_path)
    assert re.match(r"graph-\d{8}T\d{6}\d{6}Z-p\d+", runtime.run_id)


def test_cycle_in_graph_marks_run_failed(tmp_path):
    """A graph with a cycle produces a failed run with a runtime-error output."""
    from orchestrator.agents import _REGISTRY, KINDS_BY_ROLE

    @register("scanner", "cycle_scanner_po4a")
    class _S(Scanner):
        def scan(self, scope):
            return FindingsReport(findings=[], scanner_kind="cycle_scanner_po4a",
                                  scope_description="", pass_counts={})

    try:
        graph = ProjectGraph(
            schema_version=1, project=ProjectSpec(name="t"),
            budget=BudgetSpec(),
            nodes=[
                Node(id="n1", role="scanner", kind="cycle_scanner_po4a"),
                Node(id="n2", role="scanner", kind="cycle_scanner_po4a"),
            ],
            edges=[Edge(from_id="n1", to_id="n2"), Edge(from_id="n2", to_id="n1")],
            triggers=[TriggerSpec(event="manual")],
        )
        runtime = GraphRuntime(graph, mode_runs_dir=tmp_path)
        run = runtime.execute()
        assert run.status == "failed"
        assert "topological-sort failed" in (run.outputs["__runtime__"].error or "")
    finally:
        _REGISTRY.pop(("scanner", "cycle_scanner_po4a"), None)
        KINDS_BY_ROLE.get("scanner", set()).discard("cycle_scanner_po4a")


def test_node_output_duration_is_recorded(stub_plugins, tmp_path):
    """Each node's duration_seconds is a non-negative float under 5s for stubs."""
    graph = _scanner_reviewer_graph()
    run = GraphRuntime(graph, mode_runs_dir=tmp_path).execute()
    for out in run.outputs.values():
        assert isinstance(out.duration_seconds, float)
        assert 0.0 <= out.duration_seconds < 5.0


def test_to_dict_serializes_output_with_repr_and_data(stub_plugins, tmp_path):
    """run.to_dict() persists both readable repr and structured data."""
    graph = _scanner_reviewer_graph()
    run = GraphRuntime(graph, mode_runs_dir=tmp_path).execute()
    data = run.to_dict()
    assert isinstance(data["outputs"]["scan_1"]["output"], str)
    assert "FindingsReport" in data["outputs"]["scan_1"]["output"]
    assert data["outputs"]["scan_1"]["output_type"] == "FindingsReport"
    assert isinstance(data["outputs"]["scan_1"]["output_data"], dict)
    assert isinstance(data["outputs"]["rev_1"]["output"], str)
    assert "Verdict" in data["outputs"]["rev_1"]["output"]
    assert data["outputs"]["rev_1"]["output_type"] == "Verdict"


# ── PO-4b: Router fan-out via when_target edges ────────────────────


@pytest.fixture
def router_fanout_plugins():
    """Register a deterministic router + two leaf reviewers."""
    from orchestrator.agents import _REGISTRY, KINDS_BY_ROLE
    from orchestrator.agents.protocols import Router

    @register("router", "pick_first_po4b")
    class PickFirstRouter(Router):
        def route(self, task, available, config):
            return available[0]

    @register("reviewer", "leaf_a_po4b")
    class LeafA(Reviewer):
        def review(self, head_sha, task_md_path, scan_results=None):
            return Verdict(verdict="accept", reason="leaf_a fired")

    @register("reviewer", "leaf_b_po4b")
    class LeafB(Reviewer):
        def review(self, head_sha, task_md_path, scan_results=None):
            return Verdict(verdict="accept", reason="leaf_b fired")

    yield
    for role, kind in (
        ("router", "pick_first_po4b"),
        ("reviewer", "leaf_a_po4b"),
        ("reviewer", "leaf_b_po4b"),
    ):
        _REGISTRY.pop((role, kind), None)
        KINDS_BY_ROLE.get(role, set()).discard(kind)


def _router_fanout_graph() -> ProjectGraph:
    """router → (leaf_a | leaf_b); router chooses leaf_a."""
    return ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="fanout"),
        budget=BudgetSpec(),
        nodes=[
            Node(id="rt", role="router", kind="pick_first_po4b"),
            Node(id="leaf_a", role="reviewer", kind="leaf_a_po4b"),
            Node(id="leaf_b", role="reviewer", kind="leaf_b_po4b"),
        ],
        edges=[
            Edge(from_id="rt", to_id="leaf_a", when_target="leaf_a_po4b"),
            Edge(from_id="rt", to_id="leaf_b", when_target="leaf_b_po4b"),
        ],
        triggers=[TriggerSpec(event="manual")],
    )


def test_router_executes_selected_branch(router_fanout_plugins, tmp_path):
    """Router picks leaf_a; leaf_a runs with a Verdict output."""
    run = GraphRuntime(_router_fanout_graph(), mode_runs_dir=tmp_path).execute()
    assert run.status == "complete"
    assert run.outputs["rt"].output == "leaf_a_po4b"
    assert isinstance(run.outputs["leaf_a"].output, Verdict)
    assert "leaf_a fired" in run.outputs["leaf_a"].output.reason


def test_router_skipped_branch_is_marked_skipped(router_fanout_plugins, tmp_path):
    """The non-chosen leaf gets a 'skipped' NodeOutput, not an execution."""
    run = GraphRuntime(_router_fanout_graph(), mode_runs_dir=tmp_path).execute()
    skipped = run.outputs["leaf_b"]
    assert skipped.output is None
    assert "skipped" in (skipped.error or "")


def test_router_available_is_sorted_when_target_set(router_fanout_plugins, tmp_path):
    """Router.route() receives 'available' derived from outgoing when_target values."""
    from orchestrator.agents import _REGISTRY, KINDS_BY_ROLE
    from orchestrator.agents.protocols import Router

    seen: list[list[str]] = []

    @register("router", "capture_available_po4b")
    class Capture(Router):
        def route(self, task, available, config):
            seen.append(list(available))
            return available[0]

    try:
        graph = ProjectGraph(
            schema_version=1, project=ProjectSpec(name="t"),
            budget=BudgetSpec(),
            nodes=[
                Node(id="rt", role="router", kind="capture_available_po4b"),
                Node(id="leaf_a", role="reviewer", kind="leaf_a_po4b"),
                Node(id="leaf_b", role="reviewer", kind="leaf_b_po4b"),
            ],
            edges=[
                Edge(from_id="rt", to_id="leaf_b", when_target="leaf_b_po4b"),
                Edge(from_id="rt", to_id="leaf_a", when_target="leaf_a_po4b"),
            ],
            triggers=[TriggerSpec(event="manual")],
        )
        GraphRuntime(graph, mode_runs_dir=tmp_path).execute()
        assert seen == [["leaf_a_po4b", "leaf_b_po4b"]]
    finally:
        _REGISTRY.pop(("router", "capture_available_po4b"), None)
        KINDS_BY_ROLE.get("router", set()).discard("capture_available_po4b")


def test_router_with_no_when_target_edges_errors(tmp_path):
    """A router whose outgoing edges all lack when_target records an error."""
    from orchestrator.agents import _REGISTRY, KINDS_BY_ROLE
    from orchestrator.agents.protocols import Router

    @register("router", "orphan_router_po4b")
    class _R(Router):
        def route(self, task, available, config):
            return "never"

    try:
        graph = ProjectGraph(
            schema_version=1, project=ProjectSpec(name="t"),
            budget=BudgetSpec(),
            nodes=[Node(id="rt", role="router", kind="orphan_router_po4b")],
            edges=[], triggers=[TriggerSpec(event="manual")],
        )
        run = GraphRuntime(graph, mode_runs_dir=tmp_path).execute()
        assert run.status == "failed"
        assert run.outputs["rt"].error is not None
        assert "no outgoing edges" in (run.outputs["rt"].error or "")
    finally:
        _REGISTRY.pop(("router", "orphan_router_po4b"), None)
        KINDS_BY_ROLE.get("router", set()).discard("orphan_router_po4b")


def test_unconditional_edge_always_active(stub_plugins, tmp_path):
    """Edge with when_target=None still routes data through (PO-4a path)."""
    run = GraphRuntime(_scanner_reviewer_graph(), mode_runs_dir=tmp_path).execute()
    assert run.status == "complete"
    assert run.outputs["rev_1"].error is None


def test_mixed_gated_and_ungated_edges_respect_router(
    stub_plugins, router_fanout_plugins, tmp_path,
):
    """When a node has both a gated edge (from a router) and an ungated
    data edge (from another upstream), the router's choice wins —
    the unrouted lane is skipped, not silently activated by the
    ungated data edge.

    This was the cc-v2-multilane bug: prompt_* nodes had a gating
    edge from the frontmatter_router AND a data edge from wo_picker
    with when_target=None. The original ``not any(active)`` semantics
    treated the data edge as activation, so every lane fired.
    """
    graph = ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="mixed"),
        budget=BudgetSpec(),
        nodes=[
            # Data source — emits a FindingsReport (or whatever the stub
            # scanner emits). Plays the role of wo_picker.
            Node(id="scan_data", role="scanner", kind="stub_scanner_po4a"),
            # Router — picks leaf_a.
            Node(id="rt", role="router", kind="pick_first_po4b"),
            # Two leaves, each receiving BOTH the data edge AND the
            # corresponding gated edge.
            Node(id="leaf_a", role="reviewer", kind="leaf_a_po4b"),
            Node(id="leaf_b", role="reviewer", kind="leaf_b_po4b"),
        ],
        edges=[
            # Gated edges from the router.
            Edge(from_id="rt", to_id="leaf_a", when_target="leaf_a_po4b"),
            Edge(from_id="rt", to_id="leaf_b", when_target="leaf_b_po4b"),
            # Ungated data edges — present on BOTH leaves.
            Edge(from_id="scan_data", to_id="leaf_a"),
            Edge(from_id="scan_data", to_id="leaf_b"),
        ],
        triggers=[TriggerSpec(event="manual")],
    )
    run = GraphRuntime(graph, mode_runs_dir=tmp_path).execute()
    assert run.status == "complete"
    # Selected lane fires.
    assert isinstance(run.outputs["leaf_a"].output, Verdict)
    # Unselected lane is skipped — ungated data edge does NOT activate it.
    assert run.outputs["leaf_b"].output is None
    assert "skipped" in (run.outputs["leaf_b"].error or "")


# ── PO-4c: fan-in (multiple scanners → one reviewer) ───────────────


def test_fan_in_multiple_scanners_one_reviewer(stub_plugins, tmp_path):
    """Reviewer with two upstream scanners receives both FindingsReports."""
    graph = ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="fanin"),
        budget=BudgetSpec(),
        nodes=[
            Node(id="scan_a", role="scanner", kind="stub_scanner_po4a"),
            Node(id="scan_b", role="scanner", kind="stub_scanner_po4a"),
            Node(id="rev_1", role="reviewer", kind="stub_reviewer_po4a"),
        ],
        edges=[
            Edge(from_id="scan_a", to_id="rev_1"),
            Edge(from_id="scan_b", to_id="rev_1"),
        ],
        triggers=[TriggerSpec(event="manual")],
    )
    run = GraphRuntime(graph, mode_runs_dir=tmp_path).execute()
    assert run.status == "complete"
    assert isinstance(run.outputs["rev_1"].output, Verdict)
    assert "saw 2 reports" in run.outputs["rev_1"].output.reason


def test_required_input_edge_hardfails_by_default(tmp_path):
    from orchestrator.agents import _REGISTRY, KINDS_BY_ROLE

    @register("scanner", "fail_required_upstream_po")
    class _FailScanner(Scanner):
        def scan(self, scope):
            raise RuntimeError("scanner fail")

    @register("reviewer", "required_downstream_po")
    class _Reviewer(Reviewer):
        def review(self, head_sha, task_md_path, scan_results=None):
            return Verdict(verdict="accept", reason="ok")

    try:
        graph = ProjectGraph(
            schema_version=1,
            project=ProjectSpec(name="reqhard"),
            budget=BudgetSpec(),
            nodes=[
                Node(id="scan", role="scanner", kind="fail_required_upstream_po"),
                Node(id="rev", role="reviewer", kind="required_downstream_po"),
            ],
            edges=[Edge(from_id="scan", to_id="rev", required=True)],
            triggers=[TriggerSpec(event="manual")],
        )
        run = GraphRuntime(graph, mode_runs_dir=tmp_path).execute()
        assert run.status == "failed"
        assert "required upstream handoff" in (run.outputs["rev"].error or "")
    finally:
        _REGISTRY.pop(("scanner", "fail_required_upstream_po"), None)
        _REGISTRY.pop(("reviewer", "required_downstream_po"), None)
        KINDS_BY_ROLE.get("scanner", set()).discard("fail_required_upstream_po")
        KINDS_BY_ROLE.get("reviewer", set()).discard("required_downstream_po")


def test_required_input_edge_warn_mode_allows_downstream(tmp_path):
    from orchestrator.agents import _REGISTRY, KINDS_BY_ROLE

    @register("scanner", "fail_required_upstream_warn_po")
    class _FailScanner(Scanner):
        def scan(self, scope):
            raise RuntimeError("scanner fail")

    @register("reviewer", "required_downstream_warn_po")
    class _Reviewer(Reviewer):
        def review(self, head_sha, task_md_path, scan_results=None):
            return Verdict(verdict="accept", reason=f"saw {len(scan_results or [])}")

    try:
        graph = ProjectGraph(
            schema_version=1,
            project=ProjectSpec(
                name="reqwarn",
                handoff_config={"required_handoff_mode": "warn"},
            ),
            budget=BudgetSpec(),
            nodes=[
                Node(id="scan", role="scanner", kind="fail_required_upstream_warn_po"),
                Node(id="rev", role="reviewer", kind="required_downstream_warn_po"),
            ],
            edges=[Edge(from_id="scan", to_id="rev", required=True)],
            triggers=[TriggerSpec(event="manual")],
        )
        run = GraphRuntime(graph, mode_runs_dir=tmp_path).execute()
        assert run.outputs["rev"].error is None
        assert isinstance(run.outputs["rev"].output, Verdict)
    finally:
        _REGISTRY.pop(("scanner", "fail_required_upstream_warn_po"), None)
        _REGISTRY.pop(("reviewer", "required_downstream_warn_po"), None)
        KINDS_BY_ROLE.get("scanner", set()).discard("fail_required_upstream_warn_po")
        KINDS_BY_ROLE.get("reviewer", set()).discard("required_downstream_warn_po")


def test_implementer_task_md_path_string_in_trigger_meta_loads_file(tmp_path):
    """When trigger_meta['task_md'] is a single-line absolute path that
    points at an existing file, the runtime treats it as a path
    reference (reads the file's content) instead of writing the path
    string itself as the inline task body. This is the MCP launch_project
    overload bug — passing a path-shaped task_md should not produce a
    one-line task.md whose contents are the path string.
    """
    from orchestrator.agents import _REGISTRY, KINDS_BY_ROLE

    # Capture what the implementer actually receives.
    captured: dict[str, Any] = {}

    @register("implementer", "task_md_path_str_probe")
    class _Impl(Implementer):
        def run(self, task_md_path, beacon_state):
            captured["path"] = task_md_path
            captured["body"] = Path(task_md_path).read_text(encoding="utf-8")
            return ImplementerResult(success=True, commit_sha="ok", files_touched=[])

    try:
        wo = tmp_path / "wo.md"
        wo.write_text("# WO\n\nBody line A.\nBody line B.\n", encoding="utf-8")
        graph = ProjectGraph(
            schema_version=1,
            project=ProjectSpec(name="path_overload"),
            budget=BudgetSpec(),
            nodes=[Node(
                id="impl",
                role="implementer",
                kind="task_md_path_str_probe",
            )],
            edges=[],
            triggers=[TriggerSpec(event="manual")],
        )
        # Simulate the MCP launch_project(task_md=<path>) calling pattern.
        trigger = TriggerSpec(event="manual", metadata={"task_md": str(wo)})
        run = GraphRuntime(graph, trigger=trigger, mode_runs_dir=tmp_path).execute()
        assert run.status == "complete", run.outputs["impl"].error
        # The implementer should have received the WO's actual contents,
        # NOT a one-line file containing the path string.
        assert "Body line A." in captured["body"]
        assert "Body line B." in captured["body"]
        assert captured["body"].count("\n") >= 3
    finally:
        _REGISTRY.pop(("implementer", "task_md_path_str_probe"), None)
        KINDS_BY_ROLE.get("implementer", set()).discard("task_md_path_str_probe")


def test_implementer_inline_body_in_trigger_meta_still_works(tmp_path):
    """Multi-line inline task body in trigger_meta['task_md'] is still
    treated as inline content (written to a temp task.md). This is the
    dashboard 'Launch with task & repo' panel's pattern."""
    from orchestrator.agents import _REGISTRY, KINDS_BY_ROLE

    captured: dict[str, Any] = {}

    @register("implementer", "inline_body_probe")
    class _Impl(Implementer):
        def run(self, task_md_path, beacon_state):
            captured["body"] = Path(task_md_path).read_text(encoding="utf-8")
            return ImplementerResult(success=True, commit_sha="ok", files_touched=[])

    try:
        graph = ProjectGraph(
            schema_version=1,
            project=ProjectSpec(name="inline_body"),
            budget=BudgetSpec(),
            nodes=[Node(id="impl", role="implementer", kind="inline_body_probe")],
            edges=[],
            triggers=[TriggerSpec(event="manual")],
        )
        body = "# Inline WO\n\nThis is a multi-line\ninline task body.\n"
        trigger = TriggerSpec(event="manual", metadata={"task_md": body})
        run = GraphRuntime(graph, trigger=trigger, mode_runs_dir=tmp_path).execute()
        assert run.status == "complete", run.outputs["impl"].error
        assert captured["body"] == body
    finally:
        _REGISTRY.pop(("implementer", "inline_body_probe"), None)
        KINDS_BY_ROLE.get("implementer", set()).discard("inline_body_probe")


def test_implementer_explicit_task_md_path_in_trigger_meta(tmp_path):
    """An explicit ``task_md_path`` key in trigger_meta is honored
    without heuristics — even if a separate ``task_md`` value also
    exists. Lets MCP callers be unambiguous."""
    from orchestrator.agents import _REGISTRY, KINDS_BY_ROLE

    captured: dict[str, Any] = {}

    @register("implementer", "explicit_path_probe")
    class _Impl(Implementer):
        def run(self, task_md_path, beacon_state):
            captured["body"] = Path(task_md_path).read_text(encoding="utf-8")
            return ImplementerResult(success=True, commit_sha="ok", files_touched=[])

    try:
        wo = tmp_path / "explicit_wo.md"
        wo.write_text("# Explicit WO\n\nLine 1.\nLine 2.\n", encoding="utf-8")
        graph = ProjectGraph(
            schema_version=1,
            project=ProjectSpec(name="explicit_path"),
            budget=BudgetSpec(),
            nodes=[Node(id="impl", role="implementer", kind="explicit_path_probe")],
            edges=[],
            triggers=[TriggerSpec(event="manual")],
        )
        trigger = TriggerSpec(
            event="manual",
            metadata={"task_md_path": str(wo), "task_md": "should be ignored"},
        )
        run = GraphRuntime(graph, trigger=trigger, mode_runs_dir=tmp_path).execute()
        assert run.status == "complete", run.outputs["impl"].error
        assert "Line 1." in captured["body"]
        assert "Line 2." in captured["body"]
        assert "should be ignored" not in captured["body"]
    finally:
        _REGISTRY.pop(("implementer", "explicit_path_probe"), None)
        KINDS_BY_ROLE.get("implementer", set()).discard("explicit_path_probe")


def test_implementer_write_policy_rejects_paths_outside_allowed(tmp_path):
    from orchestrator.agents import _REGISTRY, KINDS_BY_ROLE

    @register("implementer", "write_policy_probe_po")
    class _Impl(Implementer):
        def run(self, task_md_path, beacon_state):
            return ImplementerResult(
                success=True,
                commit_sha="abc",
                files_touched=[Path("outside/nope.txt")],
            )

    try:
        task_file = tmp_path / "task.md"
        task_file.write_text("# task\n", encoding="utf-8")
        graph = ProjectGraph(
            schema_version=1,
            project=ProjectSpec(name="wpolicy"),
            budget=BudgetSpec(),
            nodes=[Node(
                id="impl",
                role="implementer",
                kind="write_policy_probe_po",
                config={
                    "task_md_path": str(task_file),
                    "write_policy": {
                        "mode": "auto",
                        "allowed_paths": ["allowed"],
                    },
                },
            )],
            edges=[],
            triggers=[TriggerSpec(event="manual")],
        )
        run = GraphRuntime(graph, mode_runs_dir=tmp_path).execute()
        assert run.status == "failed"
        assert "outside write_policy.allowed_paths" in (run.outputs["impl"].error or "")
    finally:
        _REGISTRY.pop(("implementer", "write_policy_probe_po"), None)
        KINDS_BY_ROLE.get("implementer", set()).discard("write_policy_probe_po")


def test_implementer_beacon_state_includes_output_mode_default(tmp_path):
    from orchestrator.agents import _REGISTRY, KINDS_BY_ROLE

    @register("implementer", "beacon_output_mode_probe_po")
    class _Impl(Implementer):
        def run(self, task_md_path, beacon_state):
            return ImplementerResult(
                success=True,
                commit_sha=str(beacon_state.get("handoff_output_mode", "missing")),
                files_touched=[],
            )

    try:
        task_file = tmp_path / "task.md"
        task_file.write_text("# task\n", encoding="utf-8")
        graph = ProjectGraph(
            schema_version=1,
            project=ProjectSpec(name="outmode"),
            budget=BudgetSpec(),
            nodes=[Node(
                id="impl",
                role="implementer",
                kind="beacon_output_mode_probe_po",
                config={"task_md_path": str(task_file)},
            )],
            edges=[],
            triggers=[TriggerSpec(event="manual")],
        )
        run = GraphRuntime(graph, mode_runs_dir=tmp_path).execute()
        out = run.outputs["impl"].output
        assert isinstance(out, ImplementerResult)
        assert out.commit_sha == "both"
    finally:
        _REGISTRY.pop(("implementer", "beacon_output_mode_probe_po"), None)
        KINDS_BY_ROLE.get("implementer", set()).discard("beacon_output_mode_probe_po")


def test_reviewer_transform_findings_only_drops_empty_reports(tmp_path):
    from orchestrator.agents import _REGISTRY, KINDS_BY_ROLE

    @register("scanner", "scan_empty_po")
    class _ScanEmpty(Scanner):
        def scan(self, scope):
            return FindingsReport(findings=[], scanner_kind="scan_empty_po", scope_description="s")

    @register("scanner", "scan_nonempty_po")
    class _ScanNonEmpty(Scanner):
        def scan(self, scope):
            return FindingsReport(
                findings=[Finding(severity="high", category="x", description="y")],
                scanner_kind="scan_nonempty_po",
                scope_description="s",
            )

    @register("reviewer", "review_count_po")
    class _ReviewCount(Reviewer):
        def review(self, head_sha, task_md_path, scan_results=None):
            return Verdict(verdict="accept", reason=f"saw {len(scan_results or [])}")

    try:
        graph = ProjectGraph(
            schema_version=1,
            project=ProjectSpec(name="xfm"),
            budget=BudgetSpec(),
            nodes=[
                Node(id="s1", role="scanner", kind="scan_empty_po"),
                Node(id="s2", role="scanner", kind="scan_nonempty_po"),
                Node(id="r", role="reviewer", kind="review_count_po"),
            ],
            edges=[
                Edge(from_id="s1", to_id="r", transform="findings_only"),
                Edge(from_id="s2", to_id="r", transform="findings_only"),
            ],
            triggers=[TriggerSpec(event="manual")],
        )
        run = GraphRuntime(graph, mode_runs_dir=tmp_path).execute()
        rv = run.outputs["r"].output
        assert isinstance(rv, Verdict)
        assert "saw 1" in rv.reason
    finally:
        _REGISTRY.pop(("scanner", "scan_empty_po"), None)
        _REGISTRY.pop(("scanner", "scan_nonempty_po"), None)
        _REGISTRY.pop(("reviewer", "review_count_po"), None)
        KINDS_BY_ROLE.get("scanner", set()).discard("scan_empty_po")
        KINDS_BY_ROLE.get("scanner", set()).discard("scan_nonempty_po")
        KINDS_BY_ROLE.get("reviewer", set()).discard("review_count_po")


# ── a failing agent must fail the run (ERG-1 / CQ-2) ─────────────────


def test_an_implementer_that_returns_success_false_fails_the_run():
    """The silent failure an unattended loop cannot afford.

    NodeOutput.error only carries exceptions. An Implementer that fails
    the way it is designed to — agent ran, committed nothing, returns
    ImplementerResult(success=False) — returns a value rather than
    raising, so the run came back "complete" with no commit and no error
    anywhere. Observed directly: a graph whose agent exited 1 with an
    ImportError reported status=complete.
    """
    from orchestrator.agents.protocols import ImplementerResult
    from orchestrator.modes.graph_runtime import _output_declares_failure

    assert _output_declares_failure(
        ImplementerResult(success=False, error="no new commits after dispatch")
    )
    assert not _output_declares_failure(
        ImplementerResult(success=True, commit_sha="abc123")
    )


def test_a_primitive_returning_ok_false_fails_the_run():
    from orchestrator.modes.graph_runtime import _output_declares_failure

    assert _output_declares_failure({"ok": False, "error": "work_orders_dir is required"})
    assert not _output_declares_failure({"ok": True, "slice_id": "s1"})


def test_a_blocked_verdict_does_not_fail_the_run():
    """Deliberate: file_output returns Verdict(verdict="blocked") on its
    ordinary success path, so treating that as failure would fail every
    graph that writes a report. The looseness is real but belongs in the
    plugin, not in a guess here."""
    from orchestrator.agents.protocols import Verdict
    from orchestrator.modes.graph_runtime import _output_declares_failure

    assert not _output_declares_failure(
        Verdict(verdict="blocked", reason="file_output wrote report to ...")
    )


def test_unremarkable_outputs_are_not_treated_as_failure():
    from orchestrator.modes.graph_runtime import _output_declares_failure

    for value in (None, "a string", 42, [], {}, {"ok": True}, {"other": "key"}):
        assert not _output_declares_failure(value), value


@pytest.fixture
def failing_implementer():
    """An implementer that runs cleanly and reports it achieved nothing."""
    from orchestrator.agents import _REGISTRY, KINDS_BY_ROLE
    from orchestrator.agents.protocols import Implementer, ImplementerResult

    @register("implementer", "stub_failing_impl_erg1")
    class StubFailingImplementer(Implementer):
        def run(self, task_md_path, beacon_state):
            return ImplementerResult(
                success=False,
                error="no new commits after dispatch (rc=1)",
            )

    yield StubFailingImplementer
    _REGISTRY.pop(("implementer", "stub_failing_impl_erg1"), None)
    KINDS_BY_ROLE.get("implementer", set()).discard("stub_failing_impl_erg1")


def test_a_run_whose_agent_committed_nothing_reports_failed(
    failing_implementer, tmp_path
):
    """The run-level guard for the silent failure.

    Observed live before the fix: a graph whose agent exited 1 with an
    ImportError and committed nothing reported ``status=complete``,
    because the failure lived inside the returned ImplementerResult
    rather than in NodeOutput.error. An unattended loop reporting
    "complete" when nothing happened is the one outcome it must never
    produce.
    """
    graph = ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="test"),
        budget=BudgetSpec(),
        nodes=[Node(id="impl", role="implementer", kind="stub_failing_impl_erg1")],
        edges=[],
        triggers=[TriggerSpec(event="manual")],
    )
    # The task has to come from the trigger. Without it the runtime falls
    # back to ai-queue/codex_to_claude/current_task.md — which is GITIGNORED,
    # so this test passed only on a machine where a stray copy happened to
    # exist. CI on a clean checkout failed it within minutes of being added,
    # which is the entire argument for having CI.
    run = GraphRuntime(
        graph,
        trigger=TriggerSpec(event="manual", metadata={"task_md": "do the thing\n"}),
        mode_runs_dir=tmp_path,
    ).execute()

    assert run.status == "failed", (
        "a run whose implementer committed nothing must not report complete"
    )
    assert run.outputs["impl"].output.success is False


def test_required_input_edge_stops_on_declared_failure(tmp_path):
    """A gate that RETURNS its refusal must stop a required edge.

    Found on the first real gdx-dispatch run (2026-08-27,
    graph-20260827T034250899693Z): ``checks`` returned ``{"ok": False}`` on a
    red test suite, ``audit_gate`` returned ``{"ok": False}``, and ``push``
    ran anyway — a pull request opened from a run the runtime itself then
    marked ``failed``. Required edges only recognised exceptions; every
    python_script gate returns, so none of them could ever gate.
    """
    from orchestrator.agents import _REGISTRY, KINDS_BY_ROLE

    calls: list[str] = []

    @register("primitive", "declares_failure_po")
    class _RedGate:
        def run(self, inputs, execution_context, config):
            return {"ok": False, "reason": "suite red"}

    @register("primitive", "must_not_run_po")
    class _Push:
        def run(self, inputs, execution_context, config):
            calls.append("pushed")
            return {"ok": True}

    try:
        graph = ProjectGraph(
            schema_version=1,
            project=ProjectSpec(name="reqdeclared"),
            budget=BudgetSpec(),
            nodes=[
                Node(id="gate", role="primitive", kind="declares_failure_po"),
                Node(id="push", role="primitive", kind="must_not_run_po"),
            ],
            edges=[Edge(from_id="gate", to_id="push", required=True)],
            triggers=[TriggerSpec(event="manual")],
        )
        run = GraphRuntime(graph, mode_runs_dir=tmp_path).execute()
        assert run.status == "failed"
        assert calls == [], "push ran behind a gate that declared failure"
        assert "failed=gate" in (run.outputs["push"].error or "")
    finally:
        for role, kind in (("primitive", "declares_failure_po"),
                           ("primitive", "must_not_run_po")):
            _REGISTRY.pop((role, kind), None)
            KINDS_BY_ROLE.get(role, set()).discard(kind)


def test_an_upstream_that_declines_skips_the_lane_instead_of_failing_the_run(tmp_path):
    """The picker on an empty queue returns {"ok": True, "skipped": True}.

    Everything behind it on required edges is skipped: not run (2026-08-27,
    the implementer ran on no task and spent $1.14) and not failed (until
    2026-08-28 the only way to stop it was a gate returning ok=False on a
    required edge, which made 8 of 20 idle wakes ``failed`` runs carrying a
    medium halt signal). The run is ``complete``; the skip cascades.
    Red proof: delete the ``_declined_by_upstream`` check in ``execute``.
    """
    from orchestrator.agents import _REGISTRY, KINDS_BY_ROLE

    calls: list[str] = []

    @register("primitive", "declines_po")
    class _EmptyQueue:
        def run(self, inputs, execution_context, config):
            return {"ok": True, "skipped": True, "reason": "no eligible work-order"}

    @register("primitive", "records_a_call_po")
    class _Impl:
        def run(self, inputs, execution_context, config):
            calls.append("ran")
            return {"ok": True}

    try:
        graph = ProjectGraph(
            schema_version=1,
            project=ProjectSpec(name="idle"),
            budget=BudgetSpec(),
            nodes=[
                Node(id="pick", role="primitive", kind="declines_po"),
                Node(id="impl", role="primitive", kind="records_a_call_po"),
                Node(id="push", role="primitive", kind="records_a_call_po"),
            ],
            edges=[Edge(from_id="pick", to_id="impl", required=True),
                   Edge(from_id="impl", to_id="push", required=True)],
            triggers=[TriggerSpec(event="manual")],
        )
        run = GraphRuntime(graph, mode_runs_dir=tmp_path).execute()
        assert run.status == "complete", "an idle wake is not a failure"
        assert calls == [], "nothing ran behind the decline"
        assert (run.outputs["impl"].error or "").startswith(
            "skipped: upstream pick declined: no eligible work-order")
        assert (run.outputs["push"].error or "").startswith(
            "skipped: upstream impl was skipped")
    finally:
        for kind in ("declines_po", "records_a_call_po"):
            _REGISTRY.pop(("primitive", kind), None)
            KINDS_BY_ROLE.get("primitive", set()).discard(kind)


def test_a_node_fed_only_by_skipped_nodes_is_skipped_too(tmp_path):
    """Non-required edges carry data, not obligation — but a node whose every
    upstream was skipped has no data either. On the first live idle wake
    after the decline rule (graph-20260829T030416) the lane went quiet, then
    `audit_gate` — fed by the reviewers on data-only edges — ran with no
    verdicts, fail-closed to ok=False, and the empty queue was a failed run
    again. Red proof: drop the every-upstream-skipped clause from
    ``_declined_by_upstream``.
    """
    from orchestrator.agents import _REGISTRY, KINDS_BY_ROLE

    calls: list[str] = []

    @register("primitive", "declines_po2")
    class _EmptyQueue:
        def run(self, inputs, execution_context, config):
            return {"ok": True, "skipped": True, "reason": "no eligible work-order"}

    @register("primitive", "gate_that_fails_closed_po2")
    class _Gate:
        def run(self, inputs, execution_context, config):
            calls.append("gate")
            return {"ok": False, "reason": "reviewer missing"}

    @register("primitive", "records_a_call_po2")
    class _Impl:
        def run(self, inputs, execution_context, config):
            calls.append("impl")
            return {"ok": True}

    try:
        graph = ProjectGraph(
            schema_version=1,
            project=ProjectSpec(name="idle2"),
            budget=BudgetSpec(),
            nodes=[
                Node(id="pick", role="primitive", kind="declines_po2"),
                Node(id="impl", role="primitive", kind="records_a_call_po2"),
                Node(id="gate", role="primitive", kind="gate_that_fails_closed_po2"),
            ],
            edges=[Edge(from_id="pick", to_id="impl", required=True),
                   Edge(from_id="impl", to_id="gate", required=False)],
            triggers=[TriggerSpec(event="manual")],
        )
        run = GraphRuntime(graph, mode_runs_dir=tmp_path).execute()
        assert calls == [], "neither the lane nor the gate behind it ran"
        assert (run.outputs["gate"].error or "").startswith("skipped: every upstream was skipped")
        assert run.status == "complete"
    finally:
        for kind in ("declines_po2", "gate_that_fails_closed_po2", "records_a_call_po2"):
            _REGISTRY.pop(("primitive", kind), None)
            KINDS_BY_ROLE.get("primitive", set()).discard(kind)
