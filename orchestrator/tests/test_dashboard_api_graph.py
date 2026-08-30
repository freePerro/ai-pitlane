"""Tests for PO-10 dashboard graph-view handlers (read-only)."""
from __future__ import annotations

import json

import pytest

from orchestrator.dashboard_api import graph as gv
from orchestrator.graph_schema import (
    BudgetSpec,
    Edge,
    Node,
    Position,
    ProjectGraph,
    ProjectSpec,
    TriggerSpec,
    UIHints,
)
from orchestrator.modes.project_registry import (
    ProjectNotFoundError,
)


def _seed_graph() -> ProjectGraph:
    return ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="demo", display_name="Demo Project"),
        budget=BudgetSpec(),
        nodes=[
            Node(
                id="sup", role="supervisor", kind="deterministic_python",
                config={"threshold": 3},
                ui=UIHints(position=Position(x=100.0, y=50.0)),
            ),
            Node(
                id="rev", role="reviewer", kind="local_ai",
                config={},
                ui=UIHints(position=Position(x=300.0, y=50.0)),
            ),
        ],
        edges=[Edge(from_id="sup", to_id="rev", when_target="pass")],
        triggers=[TriggerSpec(event="path_modified", path="x.md")],
    )


@pytest.fixture
def registry_stub(monkeypatch: pytest.MonkeyPatch):
    state = {"graph": _seed_graph(), "active": "demo"}

    class FakeRegistry:
        def list_projects(self):
            return ["demo"] if state["graph"] else []

        def load_project(self, name):
            if state["graph"] is None or name != "demo":
                raise ProjectNotFoundError(name)
            return state["graph"]

        def active_project_name(self):
            return state["active"]

    monkeypatch.setattr(gv, "ProjectRegistry", FakeRegistry)
    return state


def test_list_projects_marks_active(registry_stub):
    status, headers, body = gv.list_projects()
    assert status == 200
    payload = json.loads(body)
    assert payload["active"] == "demo"
    assert payload["projects"] == [
        {"name": "demo", "display_name": "Demo Project", "active": True},
    ]


def test_list_projects_empty_when_no_projects(registry_stub):
    registry_stub["graph"] = None
    registry_stub["active"] = "default"
    status, _, body = gv.list_projects()
    assert status == 200
    assert json.loads(body)["projects"] == []


def test_get_graph_returns_vue_flow_shape(registry_stub):
    status, headers, body = gv.get_graph("demo")
    assert status == 200
    assert headers["Content-Type"].startswith("application/json")
    payload = json.loads(body)

    assert payload["project"] == {"name": "demo", "display_name": "Demo Project"}

    # Structural assertions — exact style dict tested separately below
    assert len(payload["nodes"]) == 2
    n0, n1 = payload["nodes"]
    assert n0["id"] == "sup"
    assert n0["position"] == {"x": 100.0, "y": 50.0}
    assert n0["data"]["role"] == "supervisor"
    assert n0["data"]["kind"] == "deterministic_python"
    assert n0["data"]["label"].startswith("sup")
    assert "background" in n0["style"]
    # Supervisor and reviewer get different color backgrounds
    assert n0["style"]["background"] != n1["style"]["background"]
    # No 'type' key — Vue Flow's built-in default is used (avoids
    # the "unknown type → process undefined" warn crash from 2026-04-19).
    assert "type" not in n0

    assert payload["edges"] == [
        {
            "id": "sup->rev@pass", "source": "sup", "target": "rev",
            "type": "smoothstep", "label": "pass",
            "required": False,
            "merge_policy": None,
            "transform": None,
            "metadata": {},
        },
    ]

    # raw ProjectGraph is included for config inspection in side panel
    assert payload["raw"]["project"]["name"] == "demo"
    assert payload["raw"]["nodes"][0]["config"] == {"threshold": 3}


def test_get_graph_unknown_project_returns_404(registry_stub):
    status, _, body = gv.get_graph("nope")
    assert status == 404
    assert "not found" in json.loads(body)["error"]


def test_get_graph_edge_id_omits_when_target_if_none(registry_stub):
    # rebuild the seed graph with a plain edge
    graph = _seed_graph()
    plain_graph = ProjectGraph(
        schema_version=graph.schema_version,
        project=graph.project,
        budget=graph.budget,
        nodes=graph.nodes,
        edges=[Edge(from_id="sup", to_id="rev")],
        triggers=graph.triggers,
    )
    registry_stub["graph"] = plain_graph
    _, _, body = gv.get_graph("demo")
    payload = json.loads(body)
    assert payload["edges"][0]["id"] == "sup->rev"
    assert payload["edges"][0]["label"] == ""
    assert payload["edges"][0]["required"] is False
