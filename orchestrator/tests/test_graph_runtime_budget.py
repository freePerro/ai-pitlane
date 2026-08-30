"""Runtime-level tests for the PO-6b.2 budget-enforcer wiring.

Verifies that GraphRuntime:
- loads enforcers from the project graph at __init__ time
- runs evaluate_before BEFORE the plugin dispatches
- raises BudgetExceededError → records node error when an enforcer denies
- runs evaluate_after AFTER a successful plugin call (claude_counter increments)
- passes fallback_kind through the decision when soft-mode denies
- treats nodes with no declared estimated_cost_usd as free (no gating)
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from orchestrator.agents import _REGISTRY, KINDS_BY_ROLE
from orchestrator.agents.protocols import (
    BudgetDecision,
    BudgetEnforcer,
    BudgetExceededError,
    FindingsReport,
    Scanner,
    ScanScope,
)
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

# ── stubs ────────────────────────────────────────────────────────────


class _StubScanner(Scanner):
    """Zero-finding scanner used as a benign plugin under test."""

    kind = "stub_for_budget_tests"

    def scan(self, scope: ScanScope) -> FindingsReport:
        return FindingsReport(
            scanner_kind=self.kind,
            scope_description="stub",
            findings=[],
        )


class _DenyingEnforcer(BudgetEnforcer):
    """Always-deny enforcer with a configurable reason + fallback_kind."""

    kind = "deny_for_budget_tests"

    def check_before_call(self, node, estimated_cost_usd, config):
        if estimated_cost_usd <= 0:
            return BudgetDecision(allow=True, reason="free call")
        return BudgetDecision(
            allow=False,
            reason=config.get("reason", "test denial"),
            fallback_kind=config.get("fallback_kind"),
        )

    def record_after_call(self, node, actual_cost_usd, latency_ms, config):
        return None

    def get_spend_today(self, config):
        return {"total_usd": 0.0}

    def get_budget_today(self, config):
        return {"total_usd_cap": 0.0}


class _TrackingEnforcer(BudgetEnforcer):
    """Allow-everything enforcer that records every after-call invocation
    so tests can assert the wiring ran it."""

    kind = "tracker_for_budget_tests"

    def __init__(self) -> None:
        self.after_calls: list[tuple[str, float, int]] = []

    def check_before_call(self, node, estimated_cost_usd, config):
        return BudgetDecision(allow=True, reason="allow for test")

    def record_after_call(self, node, actual_cost_usd, latency_ms, config):
        self.after_calls.append((node.id, actual_cost_usd, latency_ms))

    def get_spend_today(self, config):
        return {"total_usd": 0.0}

    def get_budget_today(self, config):
        return {"total_usd_cap": 0.0}


@pytest.fixture(autouse=True)
def _register_stubs():
    """Register the test-only plugins + guarantee the budget enforcer
    role is in the registry, even if another suite wiped it."""
    # Scanner stub
    _REGISTRY[("scanner", _StubScanner.kind)] = _StubScanner
    KINDS_BY_ROLE.setdefault("scanner", set()).add(_StubScanner.kind)
    # Budget enforcer stubs
    _REGISTRY[("budget_enforcer", _DenyingEnforcer.kind)] = _DenyingEnforcer
    KINDS_BY_ROLE.setdefault("budget_enforcer", set()).add(_DenyingEnforcer.kind)
    _REGISTRY[("budget_enforcer", _TrackingEnforcer.kind)] = _TrackingEnforcer
    KINDS_BY_ROLE.setdefault("budget_enforcer", set()).add(_TrackingEnforcer.kind)
    # Keep "litellm" known too so normalize_enforcers's legacy fallback
    # has something to resolve against in tests that don't set enforcers.
    from orchestrator.agents.plugins.budget_enforcer_litellm import (
        LiteLLMBudgetEnforcer,
    )
    _REGISTRY[("budget_enforcer", "litellm")] = LiteLLMBudgetEnforcer
    KINDS_BY_ROLE.setdefault("budget_enforcer", set()).add("litellm")
    yield


def _graph_with(
    enforcer_specs: list[EnforcerSpec],
    node_config: dict[str, Any] | None = None,
    tmp_path: Path | None = None,
) -> ProjectGraph:
    """Build a minimal 1-node graph with configurable budget + node cost."""
    return ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="budget_test", display_name="t"),
        budget=BudgetSpec(enforcers=enforcer_specs),
        nodes=[
            Node(
                id="s_1",
                role="scanner",
                kind=_StubScanner.kind,
                config=node_config or {},
                ui=UIHints(),
            ),
        ],
        edges=[],
        triggers=[TriggerSpec(event="manual")],
    )


# ── tests ────────────────────────────────────────────────────────────


def test_runtime_loads_enforcers_on_init(tmp_path: Path):
    graph = _graph_with([EnforcerSpec(kind=_TrackingEnforcer.kind)])
    runtime = GraphRuntime(graph, mode_runs_dir=tmp_path)
    assert len(runtime._enforcers) == 1
    enforcer_instance, config = runtime._enforcers[0]
    assert isinstance(enforcer_instance, _TrackingEnforcer)
    assert config == {}


def test_runtime_free_node_passes_enforcer_gate(tmp_path: Path):
    """A node with estimated_cost_usd=0 (default) gets short-circuit
    allow from the denying enforcer — the node runs successfully."""
    graph = _graph_with([EnforcerSpec(kind=_DenyingEnforcer.kind)])
    run = GraphRuntime(graph, mode_runs_dir=tmp_path).execute()
    assert run.status == "complete"
    out = run.outputs["s_1"]
    assert out.error is None
    assert out.output is not None


def test_runtime_paid_node_blocked_by_enforcer_denial(tmp_path: Path):
    """A node with estimated_cost_usd > 0 against the denying enforcer
    gets a BudgetExceededError recorded as a node error and the run fails."""
    graph = _graph_with(
        [EnforcerSpec(kind=_DenyingEnforcer.kind, config={"reason": "no $$"})],
        node_config={"estimated_cost_usd": 1.0},
    )
    run = GraphRuntime(graph, mode_runs_dir=tmp_path).execute()
    assert run.status == "failed"
    out = run.outputs["s_1"]
    assert out.error is not None
    assert "BudgetExceededError" in out.error
    assert "no $$" in out.error
    assert out.output is None


def test_runtime_fallback_kind_propagates_through_decision(tmp_path: Path):
    """A soft-cap denial carries fallback_kind. The exception surfaces
    it so a caller could retry with the suggested plugin."""
    graph = _graph_with(
        [EnforcerSpec(
            kind=_DenyingEnforcer.kind,
            config={"reason": "over cap", "fallback_kind": "gemma_local"},
        )],
        node_config={"estimated_cost_usd": 5.0},
    )
    # Capture the exception via the hook to inspect fallback_kind
    captured: dict = {}

    from orchestrator.hooks import (
        HookEvent,
        _reset_for_tests,
        hook,
    )

    _reset_for_tests()

    @hook(HookEvent.ON_NODE_FAILURE)
    def _on_failure(node, exception, **kw):  # noqa: F811
        captured["exc"] = exception

    try:
        GraphRuntime(graph, mode_runs_dir=tmp_path).execute()
    finally:
        _reset_for_tests()

    exc = captured.get("exc")
    assert isinstance(exc, BudgetExceededError)
    assert exc.fallback_kind == "gemma_local"
    assert exc.reason == "over cap"


def test_runtime_evaluate_after_runs_on_successful_node(tmp_path: Path):
    """When a node runs successfully, evaluate_after fires and the
    tracking enforcer records the (node.id, cost, latency) tuple."""
    graph = _graph_with([EnforcerSpec(kind=_TrackingEnforcer.kind)])
    runtime = GraphRuntime(graph, mode_runs_dir=tmp_path)
    # Grab the resolved instance so we can inspect after_calls
    tracker_instance, _config = runtime._enforcers[0]
    assert isinstance(tracker_instance, _TrackingEnforcer)

    run = runtime.execute()
    assert run.status == "complete"
    assert run.outputs["s_1"].error is None
    # evaluate_after recorded exactly one tick for our one node
    assert len(tracker_instance.after_calls) == 1
    node_id, cost, latency_ms = tracker_instance.after_calls[0]
    assert node_id == "s_1"
    assert cost == 0.0           # stub scanner has no cost_usd attr
    assert latency_ms >= 0


def test_runtime_evaluate_after_does_not_run_when_enforcer_denies(
    tmp_path: Path,
):
    """If the pre-call gate blocks, the post-call accounting must NOT
    run — we don't want to tick a dispatch count for a call that never
    happened. Using a tracking enforcer AFTER a denying one proves
    execution stopped at the first denial."""
    # Order: deny first, then tracker. First-denial-wins means tracker
    # never runs its check_before_call. Tracker's record_after_call
    # should also not fire because the plugin body never executed.
    graph = _graph_with(
        [
            EnforcerSpec(kind=_DenyingEnforcer.kind),
            EnforcerSpec(kind=_TrackingEnforcer.kind),
        ],
        node_config={"estimated_cost_usd": 1.0},
    )
    runtime = GraphRuntime(graph, mode_runs_dir=tmp_path)
    _, _ = runtime._enforcers[0]
    tracker_instance, _ = runtime._enforcers[1]
    assert isinstance(tracker_instance, _TrackingEnforcer)

    runtime.execute()
    assert tracker_instance.after_calls == []


def test_runtime_unknown_enforcer_kind_skipped_not_fatal(tmp_path: Path):
    """A graph referencing an unregistered enforcer kind logs + skips
    at load time. The graph still runs; no gating from the bad entry."""
    graph = _graph_with([
        EnforcerSpec(kind="nonexistent_kind_xyz"),
        EnforcerSpec(kind=_TrackingEnforcer.kind),
    ])
    runtime = GraphRuntime(graph, mode_runs_dir=tmp_path)
    assert len(runtime._enforcers) == 1  # bad one skipped
    assert isinstance(runtime._enforcers[0][0], _TrackingEnforcer)
    run = runtime.execute()
    assert run.status == "complete"
    assert run.outputs["s_1"].error is None


def test_runtime_legacy_budget_synthesizes_litellm_enforcer(tmp_path: Path):
    """A graph with no explicit enforcers list but legacy daily_usd_cap=0
    still loads a single litellm enforcer via normalize_enforcers."""
    graph = ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="legacy", display_name="t"),
        budget=BudgetSpec(daily_usd_cap=0.0, mode="hard"),
        nodes=[Node(
            id="s_1", role="scanner", kind=_StubScanner.kind,
            config={}, ui=UIHints(),
        )],
        edges=[],
        triggers=[TriggerSpec(event="manual")],
    )
    runtime = GraphRuntime(graph, mode_runs_dir=tmp_path)
    assert len(runtime._enforcers) == 1
    instance, config = runtime._enforcers[0]
    from orchestrator.agents.plugins.budget_enforcer_litellm import (
        LiteLLMBudgetEnforcer,
    )
    assert isinstance(instance, LiteLLMBudgetEnforcer)
    assert config == {"daily_usd_cap": 0.0, "mode": "hard"}
