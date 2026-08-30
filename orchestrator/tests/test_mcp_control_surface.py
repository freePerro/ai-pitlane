from __future__ import annotations

import json
import dataclasses

from orchestrator import mcp_server
from orchestrator.mcp_tools import _constants, _helpers
from orchestrator.graph_schema import (
    BudgetSpec,
    Node,
    ProjectGraph,
    ProjectSpec,
    TriggerSpec,
)


def _graph() -> ProjectGraph:
    return ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="p"),
        budget=BudgetSpec(),
        nodes=[
            Node(id="sup", role="supervisor", kind="deterministic_python"),
        ],
        edges=[],
        triggers=[TriggerSpec(event="manual")],
    )


def test_tool_specs_include_new_surface_and_serialize():
    specs = _helpers._tool_specs()
    names = {spec["name"] for spec in specs}
    assert "apply_graph_diff" in names
    assert "pause_run" in names
    assert "mcp_capabilities" in names
    json.dumps(specs)


def test_apply_graph_diff_dry_run_does_not_save(monkeypatch):
    state = {"saved": 0, "graph": _graph()}

    class FakeRegistry:
        def active_project_name(self):
            return "p"

        def load_project(self, name):
            assert name == "p"
            return state["graph"]

        def save_project(self, graph):
            state["saved"] += 1

    monkeypatch.setattr(mcp_server, "ProjectRegistry", FakeRegistry)

    payload = mcp_server.tool_apply_graph_diff({
        "project": "p",
        "dry_run": True,
        "ops": [{
            "op": "add_node",
            "node_id": "rev",
            "role": "reviewer",
            "kind": "local_ai",
        }],
    })

    assert payload["ok"] is True
    assert payload["dry_run"] is True
    assert payload["diff"]["added_nodes"] == ["rev"]
    assert state["saved"] == 0


def test_run_control_writes_pause_and_cancel(tmp_path, monkeypatch):
    run_id = "graph-20260426T120000000000Z-p123"
    run_dir = tmp_path / run_id
    run_dir.mkdir()
    (run_dir / "state.json").write_text(
        json.dumps({"run_id": run_id, "outputs": {}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        _helpers,
        "PATHS",
        dataclasses.replace(_helpers.PATHS, mode_runs_dir=tmp_path),
    )

    pause = mcp_server.tool_pause_run({"run_id": run_id})
    cancel = mcp_server.tool_cancel_node({"run_id": run_id, "node_id": "n1"})

    assert pause["control"]["pause"] is True
    assert "n1" in cancel["control"]["cancel_nodes"]
    control = json.loads((run_dir / "control.json").read_text(encoding="utf-8"))
    assert control["pause"] is True
    assert control["cancel_nodes"] == ["n1"]


def test_artifact_range_uses_allowed_roots(tmp_path, monkeypatch):
    artifact = tmp_path / "run.txt"
    artifact.write_text("abcdef", encoding="utf-8")
    monkeypatch.setattr(_constants, "ARTIFACT_ROOTS", (tmp_path,))
    monkeypatch.setattr(_helpers, "ARTIFACT_ROOTS", (tmp_path,))

    payload = mcp_server.tool_read_artifact_range({
        "path": str(artifact),
        "offset": 2,
        "length": 3,
    })

    assert payload["text"] == "cde"
