"""Tests for the PO-6b.1 BudgetSpec migration: EnforcerSpec dataclass,
backwards-compat via normalize_enforcers, _graph_from_dict parsing of
the new enforcers list, and the shipped graph JSONs' new shape.
"""
from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

# Force plugin registrations so graph validate passes for the roundtrip
# + shipped-JSON tests.
from orchestrator.agents import (  # noqa: F401
    implementer_claude_cli,
    reviewer_local_ai,
    supervisor_deterministic_python,
)
from orchestrator.agents.plugins import (  # noqa: F401
    implementer_gemma_local,
)
from orchestrator.graph_schema import (
    BudgetSpec,
    Edge,
    EnforcerSpec,
    GraphValidationError,
    Node,
    ProjectGraph,
    ProjectSpec,
    TriggerSpec,
    UIHints,
    _graph_from_dict,
    load_graph_from_json,
    normalize_enforcers,
    save_graph_to_json,
)
from orchestrator.paths import PATHS


@pytest.fixture(autouse=True)
def _ensure_plugins_registered():
    """Other tests wipe the registry; re-insert the four kinds used
    by the shipped default graph."""
    from orchestrator.agents import _REGISTRY, KINDS_BY_ROLE
    from orchestrator.agents.implementer_claude_cli import (
        ClaudeCliImplementer,
    )
    from orchestrator.agents.plugins.implementer_gemma_local import (
        GemmaLocalImplementer,
    )
    from orchestrator.agents.reviewer_local_ai import (
        LocalAIReviewer,
    )
    from orchestrator.agents.supervisor_deterministic_python import (
        DeterministicPythonSupervisor,
    )
    for role, kind, cls in [
        ("supervisor", "deterministic_python", DeterministicPythonSupervisor),
        ("implementer", "claude_cli", ClaudeCliImplementer),
        ("implementer", "gemma_local", GemmaLocalImplementer),
        ("reviewer", "local_ai", LocalAIReviewer),
    ]:
        key = (role, kind)
        if key not in _REGISTRY:
            _REGISTRY[key] = cls
            KINDS_BY_ROLE.setdefault(role, set()).add(kind)
    yield


# ── EnforcerSpec dataclass ───────────────────────────────────────────


def test_enforcer_spec_is_frozen_dataclass():
    es = EnforcerSpec(kind="noop")
    assert es.kind == "noop"
    assert es.config == {}
    with pytest.raises(dataclasses.FrozenInstanceError):
        es.kind = "x"  # type: ignore[misc]


def test_enforcer_spec_config_defaults_to_empty_dict():
    assert EnforcerSpec(kind="litellm").config == {}


# ── BudgetSpec.enforcers field ───────────────────────────────────────


def test_budget_spec_default_empty_enforcers():
    assert BudgetSpec().enforcers == []


# ── normalize_enforcers ──────────────────────────────────────────────


def test_normalize_enforcers_passes_through_explicit_list():
    enforcers = [EnforcerSpec(kind="a"), EnforcerSpec(kind="b")]
    budget = BudgetSpec(enforcers=enforcers)
    out = normalize_enforcers(budget)
    assert len(out) == 2
    assert out[0].kind == "a"
    assert out[1].kind == "b"
    # Returns a copy — not the same list object
    assert out is not budget.enforcers


def test_normalize_enforcers_synthesizes_litellm_from_legacy_fields():
    budget = BudgetSpec(daily_usd_cap=2.5, mode="soft")
    out = normalize_enforcers(budget)
    assert len(out) == 1
    assert out[0].kind == "litellm"
    assert out[0].config == {"daily_usd_cap": 2.5, "mode": "soft"}


def test_normalize_enforcers_defaults_to_zero_cap_litellm():
    out = normalize_enforcers(BudgetSpec())
    assert len(out) == 1
    assert out[0].kind == "litellm"
    assert out[0].config == {"daily_usd_cap": 0.0, "mode": "hard"}


# ── _graph_from_dict: new + legacy + mixed shapes ────────────────────


def _minimal_graph_dict(budget_block: dict) -> dict:
    """Build the minimal JSON dict needed for _graph_from_dict to
    succeed for these schema-focused tests. Uses real registered
    plugin kinds so a subsequent validate_graph would pass."""
    return {
        "schema_version": 1,
        "project": {"name": "t", "display_name": "t"},
        "budget": budget_block,
        "nodes": [
            {"id": "s", "role": "supervisor", "kind": "deterministic_python", "config": {}, "ui": {"position": {"x": 0, "y": 0}}},
            {"id": "i", "role": "implementer", "kind": "gemma_local", "config": {}, "ui": {"position": {"x": 0, "y": 0}}},
            {"id": "r", "role": "reviewer", "kind": "local_ai", "config": {}, "ui": {"position": {"x": 0, "y": 0}}},
        ],
        "edges": [
            {"from": "s", "to": "i"},
            {"from": "i", "to": "r"},
        ],
        "triggers": [
            {"event": "path_modified", "path": "x.md"},
        ],
    }


def test_from_dict_parses_new_enforcers_shape():
    data = _minimal_graph_dict({
        "enforcers": [{"kind": "noop", "config": {"foo": "bar"}}],
    })
    graph = _graph_from_dict(data)
    assert len(graph.budget.enforcers) == 1
    assert graph.budget.enforcers[0].kind == "noop"
    assert graph.budget.enforcers[0].config == {"foo": "bar"}


def test_from_dict_handles_legacy_shape_without_enforcers():
    data = _minimal_graph_dict({"daily_usd_cap": 3.0, "mode": "soft"})
    graph = _graph_from_dict(data)
    assert graph.budget.enforcers == []
    assert graph.budget.daily_usd_cap == 3.0
    assert graph.budget.mode == "soft"
    # Normalize synthesizes the expected legacy-equivalent enforcer
    out = normalize_enforcers(graph.budget)
    assert len(out) == 1
    assert out[0].kind == "litellm"
    assert out[0].config == {"daily_usd_cap": 3.0, "mode": "soft"}


def test_from_dict_both_shapes_coexist_enforcers_wins_at_normalize():
    data = _minimal_graph_dict({
        "daily_usd_cap": 1.0,
        "mode": "hard",
        "enforcers": [{"kind": "noop"}],
    })
    graph = _graph_from_dict(data)
    # Legacy fields preserved on the BudgetSpec
    assert graph.budget.daily_usd_cap == 1.0
    # But normalize returns the explicit enforcers list
    out = normalize_enforcers(graph.budget)
    assert len(out) == 1
    assert out[0].kind == "noop"


def test_from_dict_rejects_enforcer_without_kind():
    data = _minimal_graph_dict({"enforcers": [{"config": {}}]})
    with pytest.raises(GraphValidationError, match="missing required 'kind'"):
        _graph_from_dict(data)


def test_from_dict_rejects_non_dict_enforcer_entry():
    data = _minimal_graph_dict({"enforcers": ["noop"]})
    with pytest.raises(GraphValidationError, match="must be an object"):
        _graph_from_dict(data)


def test_from_dict_rejects_non_list_enforcers_field():
    data = _minimal_graph_dict({"enforcers": "noop"})
    with pytest.raises(GraphValidationError, match="must be a list"):
        _graph_from_dict(data)


def test_from_dict_enforcer_config_defaults_to_empty_dict():
    data = _minimal_graph_dict({"enforcers": [{"kind": "noop"}]})
    graph = _graph_from_dict(data)
    assert graph.budget.enforcers[0].config == {}


# ── JSON roundtrip through save/load ─────────────────────────────────


def _sample_graph_with_enforcers(enforcers: list[EnforcerSpec]) -> ProjectGraph:
    return ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="t", display_name="t"),
        budget=BudgetSpec(enforcers=enforcers),
        nodes=[
            Node(id="s", role="supervisor", kind="deterministic_python",
                 config={}, ui=UIHints()),
            Node(id="i", role="implementer", kind="gemma_local",
                 config={}, ui=UIHints()),
            Node(id="r", role="reviewer", kind="local_ai",
                 config={}, ui=UIHints()),
        ],
        edges=[Edge(from_id="s", to_id="i"), Edge(from_id="i", to_id="r")],
        triggers=[TriggerSpec(event="path_modified", path="x.md")],
    )


def test_roundtrip_new_shape_survives_json(tmp_path: Path):
    enforcers = [
        EnforcerSpec(kind="litellm", config={"daily_usd_cap": 1.0}),
        EnforcerSpec(kind="claude_counter", config={"max_dispatches_per_day": 5}),
    ]
    graph = _sample_graph_with_enforcers(enforcers)
    json_file = tmp_path / "test.graph.json"
    save_graph_to_json(graph, json_file)
    loaded = load_graph_from_json(json_file)
    assert len(loaded.budget.enforcers) == 2
    assert loaded.budget.enforcers[0].kind == "litellm"
    assert loaded.budget.enforcers[0].config == {"daily_usd_cap": 1.0}
    assert loaded.budget.enforcers[1].kind == "claude_counter"
    assert loaded.budget.enforcers[1].config == {"max_dispatches_per_day": 5}


# ── Shipped graph JSONs ──────────────────────────────────────────────


_REPO_ROOT = PATHS.workspace_root


def test_shipped_default_graph_uses_new_enforcers_shape():
    graph = load_graph_from_json(
        _REPO_ROOT / "ai-queue" / "operations" / "projects" / "default.graph.json",
    )
    assert len(graph.budget.enforcers) == 2
    assert graph.budget.enforcers[0].kind == "litellm"
    assert graph.budget.enforcers[0].config == {"daily_usd_cap": 0.0, "mode": "hard"}
    assert graph.budget.enforcers[1].kind == "claude_counter"
    assert graph.budget.enforcers[1].config == {"max_dispatches_per_day": 0}


