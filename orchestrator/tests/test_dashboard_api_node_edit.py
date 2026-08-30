"""PO-11 S3 — node-edit backend handlers (save_node / list_plugins / serve_widget)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

# Side-effect imports so _REGISTRY is populated for list_plugins tests.
from orchestrator.agents import (  # noqa: F401
    implementer_claude_cli,
    reviewer_local_ai,
    router_rule_based,
    scanner_adversarial,
    supervisor_deterministic_python,
)
from orchestrator.agents.plugins import (  # noqa: F401
    budget_enforcer_claude_counter,
    budget_enforcer_litellm,
    budget_enforcer_noop,
    implementer_gemma_local,
)
from orchestrator.dashboard_api import node_edit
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
        project=ProjectSpec(name="p", display_name="P"),
        budget=BudgetSpec(),
        nodes=[
            Node(id="sup", role="supervisor", kind="deterministic_python",
                 config={"k": "v"}, metadata={"note": "orig"},
                 ui=UIHints(position=Position(x=10.0, y=20.0), color="#abc")),
            Node(id="rev", role="reviewer", kind="local_ai",
                 config={}, ui=UIHints()),
        ],
        edges=[Edge(from_id="sup", to_id="rev")],
        triggers=[TriggerSpec(event="path_modified", path="x.md")],
    )


@pytest.fixture
def registry_stub(monkeypatch: pytest.MonkeyPatch):
    state = {"graph": _seed_graph(), "saved": []}

    class FakeRegistry:
        projects_dir = Path("/tmp/nonexistent_for_test")

        def load_project(self, name):
            if state["graph"] is None or name != "p":
                raise ProjectNotFoundError(name)
            return state["graph"]

        def save_project(self, graph):
            state["saved"].append(graph)
            state["graph"] = graph

    monkeypatch.setattr(node_edit, "ProjectRegistry", FakeRegistry)
    # Skip real git operations in unit tests
    monkeypatch.setattr(node_edit, "_git_commit", lambda *a, **kw: "sha-fake")
    return state


# ── save_node ────────────────────────────────────────────────────────


def test_save_node_updates_config(registry_stub):
    status, _, body = node_edit.save_node("p", {
        "node_id": "sup",
        "config": {"k": "v2", "new": 1},
    })
    assert status == 200
    saved = registry_stub["saved"][-1]
    sup = next(n for n in saved.nodes if n.id == "sup")
    assert sup.config == {"k": "v2", "new": 1}
    assert sup.metadata == {"note": "orig"}  # untouched
    assert sup.ui.color == "#abc"             # untouched
    assert json.loads(body)["commit_sha"] == "sha-fake"


def test_save_node_updates_metadata_only(registry_stub):
    status, _, _ = node_edit.save_node("p", {
        "node_id": "sup", "metadata": {"note": "new"},
    })
    assert status == 200
    saved = registry_stub["saved"][-1]
    sup = next(n for n in saved.nodes if n.id == "sup")
    assert sup.metadata == {"note": "new"}
    assert sup.config == {"k": "v"}  # untouched


def test_save_node_updates_ui_position_color(registry_stub):
    status, _, _ = node_edit.save_node("p", {
        "node_id": "sup",
        "ui": {"position": {"x": 99, "y": 88}, "color": "#def"},
    })
    assert status == 200
    saved = registry_stub["saved"][-1]
    sup = next(n for n in saved.nodes if n.id == "sup")
    assert sup.ui.position == Position(x=99.0, y=88.0)
    assert sup.ui.color == "#def"


def test_save_node_updates_role_and_kind(registry_stub):
    status, _, _ = node_edit.save_node("p", {
        "node_id": "rev",
        "role": "reviewer",
        "kind": "local_ai",
    })
    assert status == 200
    saved = registry_stub["saved"][-1]
    rev = next(n for n in saved.nodes if n.id == "rev")
    assert rev.role == "reviewer"
    assert rev.kind == "local_ai"


def test_save_node_renames_id_and_remaps_edges(registry_stub):
    status, _, body = node_edit.save_node("p", {
        "node_id": "sup",
        "id": "sup_renamed",
    })
    assert status == 200
    payload = json.loads(body)
    assert payload["node_id"] == "sup_renamed"
    assert payload["previous_node_id"] == "sup"
    saved = registry_stub["saved"][-1]
    sup = next(n for n in saved.nodes if n.id == "sup_renamed")
    assert sup.id == "sup_renamed"
    assert saved.edges[0].from_id == "sup_renamed"
    assert saved.edges[0].to_id == "rev"


def test_save_node_rejects_duplicate_new_id(registry_stub):
    status, _, body = node_edit.save_node("p", {
        "node_id": "sup",
        "id": "rev",
    })
    assert status == 400
    assert "already exists" in json.loads(body)["error"]


def test_save_node_rejects_non_string_role(registry_stub):
    status, _, body = node_edit.save_node("p", {
        "node_id": "sup",
        "role": {"not": "a string"},
    })
    assert status == 400
    assert "role must be a non-empty string" in json.loads(body)["error"]


def test_save_node_requires_node_id(registry_stub):
    status, _, body = node_edit.save_node("p", {"config": {}})
    assert status == 400
    assert "node_id" in json.loads(body)["error"]


def test_save_node_unknown_project(registry_stub):
    status, _, _ = node_edit.save_node("nope", {
        "node_id": "sup", "config": {},
    })
    assert status == 404


def test_save_node_unknown_node(registry_stub):
    status, _, _ = node_edit.save_node("p", {
        "node_id": "ghost", "config": {},
    })
    assert status == 404


def test_save_node_rejects_non_dict_config(registry_stub):
    status, _, body = node_edit.save_node("p", {
        "node_id": "sup", "config": "string",
    })
    assert status == 400
    assert "config must be an object" in json.loads(body)["error"]


def test_save_node_requires_at_least_one_field(registry_stub):
    status, _, body = node_edit.save_node("p", {"node_id": "sup"})
    assert status == 400
    assert "nothing to update" in json.loads(body)["error"]


# ── list_plugins ─────────────────────────────────────────────────────


def test_list_plugins_includes_every_registered_plugin():
    status, _, body = node_edit.list_plugins()
    assert status == 200
    payload = json.loads(body)
    keys = {(p["role"], p["kind"]) for p in payload["plugins"]}
    # Subset — don't pin to the exact list in case new plugins land.
    assert ("supervisor", "deterministic_python") in keys
    assert ("router", "rule_based") in keys
    assert ("implementer", "gemma_local") in keys


def test_list_plugins_includes_config_schema():
    _, _, body = node_edit.list_plugins()
    payload = json.loads(body)
    router_entry = next(
        p for p in payload["plugins"]
        if p["role"] == "router" and p["kind"] == "rule_based"
    )
    assert "rules" in router_entry["config_schema"]["properties"]


def test_list_plugins_widget_flag_set_when_file_present():
    _, _, body = node_edit.list_plugins()
    payload = json.loads(body)
    # router_rule_based advertises router_rule_based.widget.js and
    # the file ships in the repo (PO-11 S5), so the flag resolves.
    router_entry = next(
        p for p in payload["plugins"]
        if p["role"] == "router" and p["kind"] == "rule_based"
    )
    assert router_entry["widget"] == "router_rule_based.widget.js"


# ── serve_widget — path safety ───────────────────────────────────────


def test_serve_widget_rejects_traversal():
    status, _, _ = node_edit.serve_widget("../../etc/passwd")
    assert status == 404


def test_serve_widget_rejects_absolute_path():
    status, _, _ = node_edit.serve_widget("/etc/passwd")
    assert status == 404


def test_serve_widget_rejects_non_widget_suffix():
    status, _, _ = node_edit.serve_widget("router_rule_based.py")
    assert status == 404


def test_serve_widget_returns_404_when_file_missing():
    status, _, _ = node_edit.serve_widget("not_a_real_plugin.widget.js")
    assert status == 404


def test_autocommit_env_var_disables_commit(tmp_path: Path, monkeypatch):
    """ORCHESTRATOR_GRAPH_AUTOCOMMIT=0 causes _git_commit to no-op."""
    monkeypatch.setenv("ORCHESTRATOR_GRAPH_AUTOCOMMIT", "0")
    # Pass a path inside the repo so relative_to works
    target = Path(__file__)
    sha = node_edit._git_commit(target, "should not run")
    assert sha == ""


def test_autocommit_env_var_default_is_enabled(monkeypatch):
    monkeypatch.delenv("ORCHESTRATOR_GRAPH_AUTOCOMMIT", raising=False)
    assert node_edit._autocommit_enabled() is True


@pytest.mark.parametrize("val", ["0", "false", "no", "off", "False", "OFF"])
def test_autocommit_env_var_recognises_falsy_spellings(monkeypatch, val):
    monkeypatch.setenv("ORCHESTRATOR_GRAPH_AUTOCOMMIT", val)
    assert node_edit._autocommit_enabled() is False


def test_serve_widget_reads_a_real_file(tmp_path: Path, monkeypatch):
    fake_dir = tmp_path / "plugins"
    fake_dir.mkdir()
    widget = fake_dir / "probe.widget.js"
    widget.write_text("export default {}", encoding="utf-8")

    monkeypatch.setattr(node_edit, "_PLUGIN_DIRS", (fake_dir,))

    status, headers, body = node_edit.serve_widget("probe.widget.js")
    assert status == 200
    assert headers["Content-Type"].startswith("application/javascript")
    assert body.decode() == "export default {}"
