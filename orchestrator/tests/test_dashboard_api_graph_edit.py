"""Tests for PO-13 drag-drop graph-edit handlers."""
from __future__ import annotations

import json

import pytest

from orchestrator.agents import (  # noqa: F401
    implementer_claude_cli,
    reviewer_local_ai,
    supervisor_deterministic_python,
)
from orchestrator.agents.plugins import (  # noqa: F401
    budget_enforcer_noop,
    implementer_gemma_local,
)
from orchestrator.dashboard_api import graph_edit as ge
from orchestrator.graph_schema import (
    BudgetSpec,
    Edge,
    Node,
    ProjectGraph,
    ProjectSpec,
    TriggerSpec,
    UIHints,
)


@pytest.fixture(autouse=True)
def _ensure_plugins_registered():
    from orchestrator.agents import _REGISTRY, KINDS_BY_ROLE
    from orchestrator.agents.plugins.implementer_gemma_local import (
        GemmaLocalImplementer,
    )
    from orchestrator.agents.plugins.budget_enforcer_noop import (
        NoOpBudgetEnforcer,
    )
    from orchestrator.agents.reviewer_local_ai import LocalAIReviewer
    from orchestrator.agents.supervisor_deterministic_python import (
        DeterministicPythonSupervisor,
    )
    for role, kind, cls in [
        ("supervisor", "deterministic_python", DeterministicPythonSupervisor),
        ("implementer", "gemma_local", GemmaLocalImplementer),
        ("reviewer", "local_ai", LocalAIReviewer),
        ("budget_enforcer", "noop", NoOpBudgetEnforcer),
    ]:
        key = (role, kind)
        if key not in _REGISTRY:
            _REGISTRY[key] = cls
            KINDS_BY_ROLE.setdefault(role, set()).add(kind)
    yield


def _seed_graph():
    return ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="p", display_name="P"),
        budget=BudgetSpec(),
        nodes=[
            Node(id="sup", role="supervisor", kind="deterministic_python",
                 config={}, ui=UIHints()),
            Node(id="rev", role="reviewer", kind="local_ai",
                 config={}, ui=UIHints()),
        ],
        edges=[Edge(from_id="sup", to_id="rev")],
        triggers=[TriggerSpec(event="path_modified", path="x.md")],
    )


@pytest.fixture
def registry_stub(monkeypatch: pytest.MonkeyPatch):
    """Monkeypatch ProjectRegistry with a controllable stub."""
    state = {"graph": _seed_graph(), "saved": []}

    class FakeRegistry:
        def load_project(self, name):
            if state["graph"] is None:
                from orchestrator.modes.project_registry import (
                    ProjectNotFoundError,
                )
                raise ProjectNotFoundError(name)
            return state["graph"]

        def save_project(self, graph):
            state["saved"].append(graph)
            state["graph"] = graph

    monkeypatch.setattr(ge, "ProjectRegistry", FakeRegistry)
    return state


def test_save_graph_layout_updates_positions(registry_stub):
    body = {
        "nodes": [
            {"id": "sup", "position": {"x": 111, "y": 222}},
            {"id": "rev", "position": {"x": 333, "y": 444}},
        ],
        "edges": [{"source": "sup", "target": "rev"}],
    }
    status, _, resp = ge.save_graph_layout("p", body)
    assert status == 200
    saved = registry_stub["saved"][-1]
    sup = next(n for n in saved.nodes if n.id == "sup")
    assert sup.ui.position.x == 111.0 and sup.ui.position.y == 222.0


def test_save_graph_layout_preserves_edge_contract_fields(registry_stub):
    body = {
        "nodes": [
            {"id": "sup", "position": {"x": 10, "y": 20}},
            {"id": "rev", "position": {"x": 30, "y": 40}},
        ],
        "edges": [{
            "source": "sup",
            "target": "rev",
            "when_target": "pass",
            "required": True,
            "merge_policy": "concat",
            "transform": "findings_only",
            "metadata": {"contract": "v1"},
        }],
    }
    status, _, _ = ge.save_graph_layout("p", body)
    assert status == 200
    saved = registry_stub["saved"][-1]
    edge = saved.edges[0]
    assert edge.required is True
    assert edge.merge_policy == "concat"
    assert edge.transform == "findings_only"
    assert edge.metadata == {"contract": "v1"}


def test_save_graph_layout_rejects_mixed_merge_policies_on_same_target(
    registry_stub,
):
    body = {
        "nodes": [
            {"id": "sup", "position": {"x": 10, "y": 20}},
            {"id": "rev", "position": {"x": 30, "y": 40}},
            {"id": "impl", "position": {"x": 50, "y": 60}},
        ],
        "edges": [
            {
                "source": "sup",
                "target": "rev",
                "merge_policy": "concat",
            },
            {
                "source": "impl",
                "target": "rev",
                "merge_policy": "highest_severity",
            },
        ],
    }
    # Seed a third node so both incoming edges reference known ids.
    from orchestrator.graph_schema import Node
    graph = registry_stub["graph"]
    registry_stub["graph"] = ProjectGraph(
        schema_version=graph.schema_version,
        project=graph.project,
        budget=graph.budget,
        nodes=list(graph.nodes) + [
            Node(id="impl", role="implementer", kind="gemma_local", config={}, ui=UIHints()),
        ],
        edges=graph.edges,
        triggers=graph.triggers,
        extensions=graph.extensions,
    )
    status, _, body_out = ge.save_graph_layout("p", body)
    assert status == 400
    assert "mixed merge_policy" in body_out.decode()


def test_save_graph_layout_rejects_unknown_node(registry_stub):
    body = {"nodes": [{"id": "ghost", "position": {"x": 0, "y": 0}}]}
    status, _, body_out = ge.save_graph_layout("p", body)
    assert status == 400
    assert "ghost" in body_out.decode()


def test_save_graph_layout_404_missing_project(registry_stub):
    registry_stub["graph"] = None  # make load_project raise
    status, _, _ = ge.save_graph_layout("nope", {"nodes": [], "edges": []})
    assert status == 404


def test_add_node_appends_and_saves(registry_stub):
    body = {
        "id": "impl",
        "role": "implementer",
        "kind": "gemma_local",
        "config": {},
        "position": {"x": 500, "y": 100},
    }
    status, _, resp = ge.add_node("p", body)
    assert status == 200
    assert json.loads(resp.decode())["id"] == "impl"
    saved = registry_stub["saved"][-1]
    assert len(saved.nodes) == 3
    impl = next(n for n in saved.nodes if n.id == "impl")
    assert impl.kind == "gemma_local"
    assert impl.ui.position.x == 500.0


def test_add_node_rejects_duplicate_id(registry_stub):
    body = {
        "id": "sup", "role": "supervisor", "kind": "deterministic_python",
        "position": {"x": 0, "y": 0},
    }
    status, _, body_out = ge.add_node("p", body)
    assert status == 400
    assert "already exists" in body_out.decode()


def test_delete_node_removes_node_and_edges(registry_stub):
    status, _, resp = ge.delete_node("p", "rev")
    assert status == 200
    data = json.loads(resp.decode())
    assert data["removed_edges"] == 1
    saved = registry_stub["saved"][-1]
    assert all(n.id != "rev" for n in saved.nodes)
    assert saved.edges == []


def test_delete_node_404_for_missing(registry_stub):
    status, _, _ = ge.delete_node("p", "nope")
    assert status == 404


def test_save_project_settings_updates_handoff_config(registry_stub):
    status, _, body = ge.save_project_settings("p", {
        "handoff_config": {
            "output_mode": "report",
            "required_handoff_mode": "warn",
        },
    })
    assert status == 200
    saved = registry_stub["saved"][-1]
    assert saved.project.handoff_config["output_mode"] == "report"
    assert saved.project.handoff_config["required_handoff_mode"] == "warn"
    assert json.loads(body.decode())["ok"] is True


def test_save_project_settings_updates_graph_level_config(registry_stub):
    status, _, body = ge.save_project_settings("p", {
        "metadata": {"owner": "ops"},
        "beacon_config": {"status_path": "custom/status.md"},
        "budget": {
            "daily_usd_cap": 2.5,
            "mode": "soft",
            "enforcers": [{"kind": "noop", "config": {"allow_reason": "test"}}],
            "extensions": {"budget_note": "editable"},
        },
        "triggers": [
            {"event": "manual", "metadata": {"source": "dashboard"}},
        ],
        "extensions": {"top_level": True},
    })
    assert status == 200
    saved = registry_stub["saved"][-1]
    assert saved.project.metadata == {"owner": "ops"}
    assert saved.project.beacon_config == {"status_path": "custom/status.md"}
    assert saved.budget.daily_usd_cap == 2.5
    assert saved.budget.mode == "soft"
    assert saved.budget.enforcers[0].kind == "noop"
    assert saved.budget.enforcers[0].config == {"allow_reason": "test"}
    assert saved.budget.extensions == {"budget_note": "editable"}
    assert saved.triggers[0].event == "manual"
    assert saved.triggers[0].metadata == {"source": "dashboard"}
    assert saved.extensions == {"top_level": True}
    assert json.loads(body.decode())["ok"] is True


def test_save_project_settings_rejects_bad_budget_type(registry_stub):
    status, _, body = ge.save_project_settings("p", {
        "budget": [],
    })
    assert status == 400
    assert "budget must be an object" in body.decode()


def test_save_project_settings_rejects_empty_triggers(registry_stub):
    status, _, body = ge.save_project_settings("p", {
        "triggers": [],
    })
    assert status == 400
    assert "graph must have at least one trigger" in body.decode()


def test_save_project_settings_rejects_bad_handoff_config_type(registry_stub):
    status, _, body = ge.save_project_settings("p", {
        "handoff_config": "not-an-object",
    })
    assert status == 400
    assert "handoff_config must be an object" in body.decode()


# ── PO-13 S1: create_project ────────────────────────────────────────


def test_create_project_requires_name(registry_stub):
    status, _, body = ge.create_project({})
    assert status == 400
    assert "name required" in json.loads(body)["error"]


def test_create_project_409_on_conflict(registry_stub):
    # registry_stub's FakeRegistry has no list_projects method so the
    # real-conflict path isn't covered here — tested by integration
    # test test_create_project_conflicts_on_existing in
    # test_graph_dashboard.py instead.
    pass


def test_create_project_seeds_supervisor_node_so_validator_passes(
    registry_stub, monkeypatch,
):
    """The validator requires >=1 node and >=1 trigger. create_project
    MUST seed both or save_project raises GraphValidationError."""
    saved = []

    class FakeReg:
        def list_projects(self): return []
        def save_project(self, graph):
            # Mirror save_graph_to_json's validate_graph call
            from orchestrator.graph_schema import validate_graph
            validate_graph(graph)
            saved.append(graph)

    monkeypatch.setattr(ge, "ProjectRegistry", FakeReg)

    status, _, body = ge.create_project({"name": "wip"})
    assert status == 201, body
    assert len(saved) == 1
    g = saved[0]
    assert len(g.nodes) >= 1
    assert len(g.triggers) >= 1
    assert g.nodes[0].role == "supervisor"


def test_create_project_seeds_zero_cost_enforcers(registry_stub, monkeypatch):
    """Per Plan O §9.5 breaking change #1: a freshly-created project
    must have budget enforcers that cap paid-API spend to zero. No
    project should ship with an empty enforcer list or a 'noop' pair
    that would silently allow paid calls."""
    saved = []

    class FakeReg:
        def list_projects(self): return []
        def save_project(self, graph):
            from orchestrator.graph_schema import validate_graph
            validate_graph(graph)
            saved.append(graph)

    monkeypatch.setattr(ge, "ProjectRegistry", FakeReg)
    status, _, _ = ge.create_project({"name": "wip"})
    assert status == 201
    g = saved[0]
    kinds = {e.kind for e in g.budget.enforcers}
    assert "litellm" in kinds, (
        "create_project MUST seed a litellm enforcer — prevents accidental paid calls"
    )
    assert "claude_counter" in kinds, (
        "create_project MUST seed a claude_counter — caps Anthropic dispatches"
    )
    # And the caps must actually be zero
    litellm = next(e for e in g.budget.enforcers if e.kind == "litellm")
    assert litellm.config.get("daily_usd_cap") == 0.0
    counter = next(e for e in g.budget.enforcers if e.kind == "claude_counter")
    assert counter.config.get("max_dispatches_per_day") == 0


def test_save_project_settings_updates_project_defaults(registry_stub):
    """Plan 0006: `"defaults": {"thinking": "off"}` is the day-to-day
    setting for the local-model token budget, so the settings panel must be
    able to write it — before this, defaults could only be edited in the
    graph JSON on disk."""
    status, _, body = ge.save_project_settings("p", {
        "defaults": {"thinking": "off", "context_margin_tokens": 1024},
    })
    assert status == 200
    saved = registry_stub["saved"][-1]
    assert saved.project.defaults == {"thinking": "off", "context_margin_tokens": 1024}
    assert json.loads(body.decode())["ok"] is True


def test_save_project_settings_rejects_bad_defaults_type(registry_stub):
    status, _, body = ge.save_project_settings("p", {"defaults": ["thinking"]})
    assert status == 400
    assert "defaults must be an object" in body.decode()


def test_save_project_settings_rejects_a_bad_defaults_key_via_the_validator(registry_stub):
    """Key validation deliberately stays in validate_graph, so the 400
    carries the validator's own wording."""
    status, _, body = ge.save_project_settings("p", {"defaults": {"": "x"}})
    assert status == 400
    assert "defaults" in body.decode()
