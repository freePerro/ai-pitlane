"""Tests for canvas annotations (plan 0005, slice B).

The defect this whole feature is designed against is one sentence long:
**an annotation must never become a graph node.** A node is dispatched, and
dispatch costs money. Everything below either proves that, or proves the
drawing survives ordinary editing.
"""
from __future__ import annotations

import json

import pytest

from orchestrator.dashboard_api import annotations as ann_api
from orchestrator.graph_schema import (
    ANNOTATIONS_KEY,
    COLORS,
    BudgetSpec,
    Edge,
    GraphValidationError,
    Node,
    Position,
    ProjectGraph,
    ProjectSpec,
    TriggerSpec,
    UIHints,
    annotations_of,
    prune_members,
    validate_annotations,
    validate_graph,
)


def _graph(**kw) -> ProjectGraph:
    return ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name=kw.pop("name", "annotated")),
        budget=BudgetSpec(),
        nodes=[
            Node(id="a", role="primitive", kind="foreach",
                 ui=UIHints(position=Position(x=0, y=0))),
            Node(id="b", role="primitive", kind="foreach",
                 ui=UIHints(position=Position(x=300, y=0))),
        ],
        edges=[Edge(from_id="a", to_id="b")],
        triggers=[TriggerSpec(event="manual")],
        **kw,
    )


# ── the validator ──────────────────────────────────────────────────────


def test_a_valid_drawing_is_accepted():
    validate_annotations({
        "notes": [{"id": "note1", "text": "why this tier exists",
                   "x": 10, "y": 20, "width": 260, "color": "yellow"}],
        "groups": [{"id": "tier1", "label": "routers",
                    "members": ["a", "b"], "color": "blue"}],
    })


@pytest.mark.parametrize("bad,reason", [
    ({"notes": "nope"}, "notes must be a list"),
    ({"groups": {}}, "groups must be a list"),
    ({"nodes": []}, "unknown key — a node is exactly what this must not be"),
    ({"notes": [{"id": "x"}, {"id": "x"}]}, "duplicate id"),
    ({"notes": [{"id": "x"}], "groups": [{"id": "x"}]}, "id collides across kinds"),
    ({"notes": [{"id": "has space"}]}, "id shape"),
    ({"notes": [{"id": "x", "color": "#ffffff"}]}, "free-form colour"),
    ({"notes": [{"id": "x", "text": 5}]}, "text type"),
    ({"notes": [{"id": "x", "x": "left"}]}, "coordinate type"),
    ({"notes": [{"id": "x", "width": 4}]}, "width below range"),
    ({"notes": [{"id": "x", "width": 9000}]}, "width above range"),
    ({"groups": [{"id": "g", "members": ["a", "a"]}]}, "duplicate members"),
    ({"groups": [{"id": "g", "members": [7]}]}, "member type"),
    ({"groups": [{"id": "g", "label": "x" * 200}]}, "label length"),
    ({"notes": [{"id": "x", "for": "has space"}]}, "for: id shape"),
    ({"notes": [{"id": "x", "for": 7}]}, "for: type"),
    ({"notes": [{"id": "x", "for": ""}]}, "for: empty"),
    ({"notes": [{"id": "x", "for": "x"}]}, "for: names itself"),
])
def test_malformed_drawings_are_rejected(bad, reason):
    with pytest.raises(ValueError):
        validate_annotations(bad)


@pytest.mark.parametrize("field", ["x", "y", "width", "height"])
def test_a_group_may_not_carry_geometry(field):
    """A stored rectangle would drift from the nodes it claims. Refuse it
    loudly rather than accepting a field that silently does nothing."""
    with pytest.raises(ValueError, match="must not carry geometry"):
        validate_annotations({"groups": [{"id": "g", field: 1}]})


def test_note_and_group_ceilings():
    with pytest.raises(ValueError, match="too many notes"):
        validate_annotations({"notes": [{"id": f"n{i}"} for i in range(201)]})
    with pytest.raises(ValueError, match="too many groups"):
        validate_annotations({"groups": [{"id": f"g{i}"} for i in range(51)]})


def test_every_named_colour_is_accepted():
    for color in COLORS:
        validate_annotations({"notes": [{"id": "n", "color": color}]})


# ── `for`: a note docked to what it describes (plan 0015) ──────────────


def test_a_note_may_name_the_node_or_group_it_describes():
    validate_annotations({
        "notes": [
            {"id": "n-a", "text": "about node a", "for": "a"},
            {"id": "n-tier", "text": "about the tier", "for": "tier1"},
        ],
        "groups": [{"id": "tier1", "label": "routers", "members": ["a", "b"]}],
    })


def test_a_note_may_still_float():
    """`for` is optional. The graph-level notes have none, and that is the
    Design note panel's whole selection rule."""
    validate_annotations({"notes": [{"id": "n", "text": "about the graph"}]})


def test_for_is_not_checked_against_real_ids():
    """Same rule as `members`, same reason: a cosmetic mistake must not make
    a project unloadable. The viewer surfaces it; the loader does not refuse
    it."""
    validate_annotations({"notes": [{"id": "n", "for": "no-such-node"}]})
    validate_graph(_graph(extensions={ANNOTATIONS_KEY: {
        "notes": [{"id": "n", "for": "deleted-last-week"}], "groups": []}}))


def test_prune_never_drops_a_dangling_for():
    """The guard that matters. A pruned group member loses nothing — the id
    was already invisible. A pruned `for` would silently drop a note full of
    operator instructions back to a stale x,y. It must survive."""
    payload = {
        "notes": [{"id": "n", "text": "how to answer this gate",
                   "for": "gone", "x": 40, "y": 90}],
        "groups": [{"id": "g", "members": ["a", "gone"]}],
    }
    cleaned, dropped = prune_members(payload, {"a"})
    assert dropped == ["gone"], "the group member is still pruned"
    note = cleaned["notes"][0]
    assert note["for"] == "gone", "a dangling `for` must NOT be pruned"
    assert note["text"] == "how to answer this gate"
    assert (note["x"], note["y"]) == (40, 90), "kept, so un-attaching restores it"


# ── it reaches validate_graph, always ──────────────────────────────────


def test_the_validator_is_registered_without_importing_the_dashboard():
    """Registered in graph_schema, not dashboard_api.

    Red proof: move the register_extension_validator call back into
    dashboard_api and this fails whenever the dashboard is not imported.
    """
    from orchestrator.graph_schema import _EXTENSION_VALIDATORS
    assert ANNOTATIONS_KEY in _EXTENSION_VALIDATORS


def test_validate_graph_rejects_a_malformed_drawing():
    graph = _graph(extensions={ANNOTATIONS_KEY: {"notes": "not a list"}})
    with pytest.raises(GraphValidationError):
        validate_graph(graph)


def test_validate_graph_accepts_a_group_naming_a_deleted_node():
    """A cosmetic mistake must not make a project unloadable."""
    graph = _graph(extensions={
        ANNOTATIONS_KEY: {"groups": [{"id": "g", "members": ["gone"]}]}})
    validate_graph(graph)


def test_annotations_of_defaults_on_a_never_annotated_graph():
    assert annotations_of(_graph()) == {"notes": [], "groups": []}


# ── the safety property ────────────────────────────────────────────────


def test_annotations_are_not_nodes_and_never_execute():
    """The one that matters. An annotated graph must have exactly the
    nodes it had before, and the runtime's order must not grow."""
    from orchestrator.modes.graph_runtime import _topological_order

    plain = _graph()
    drawn = _graph(extensions={ANNOTATIONS_KEY: {
        "notes": [{"id": "note1", "text": "tier boundary"}],
        "groups": [{"id": "tier1", "label": "routers", "members": ["a", "b"]}],
    }})
    assert [n.id for n in drawn.nodes] == [n.id for n in plain.nodes]
    assert ([n.id for n in _topological_order(drawn)]
            == [n.id for n in _topological_order(plain)])


def test_the_viewer_never_sends_an_annotation_to_the_layout_endpoint():
    """persistLayout maps nodes.value into graph.nodes — the exact line
    that would turn a sticky note into a billable node.

    Red proof: delete the ANNOTATION_PREFIX filter from persistLayout.
    """
    from pathlib import Path

    from orchestrator.paths import PATHS
    viewer = (Path(PATHS.package_root) / "dashboard_api" / "templates"
              / "graph_viewer.html").read_text(encoding="utf-8")
    persist = viewer[viewer.index("async function persistLayout()"):]
    persist = persist[:persist.index("async function saveEdgeContract")]
    assert "ANNOTATION_PREFIX" in persist, "layout save does not exclude annotations"
    assert "filter(" in persist

    # And they are never put into nodes.value to begin with.
    assert "annotationFlowNodes" in viewer
    assert "nodes.value = [...annotationFlowNodes" not in viewer


def _viewer() -> str:
    from pathlib import Path

    from orchestrator.paths import PATHS
    return (Path(PATHS.package_root) / "dashboard_api" / "templates"
            / "graph_viewer.html").read_text(encoding="utf-8")


def test_the_canvas_offers_both_annotation_kinds():
    """Both kinds can still be CREATED. What changed in plan 0015 is where a
    note is read: `node-pitlane-note` was deleted because notes are no longer
    emitted as canvas nodes, so that renderer became unreachable."""
    viewer = _viewer()
    for needle in ('data-testid": "btn-add-note',
                   'data-testid": "btn-add-group',
                   "node-pitlane-group"):
        assert needle.replace('"', "'") in viewer or needle in viewer, needle
    assert "node-pitlane-note" not in viewer, (
        "unreachable renderer is back; notes are not emitted as flow nodes")


# ── the note is readable somewhere (plan 0015) ─────────────────────────


def test_notes_are_not_emitted_as_canvas_nodes():
    """The line that used to push a note into the flow. If it comes back,
    every docked note is drawn twice — once on its card, once loose."""
    viewer = _viewer()
    block = viewer[viewer.index("const annotationFlowNodes"):]
    block = block[:block.index("const nodesForFlow")]
    assert "type: 'pitlane-group'" in block, "groups are still canvas nodes"
    assert "type: 'pitlane-note'" not in block, (
        "a note is being emitted as a canvas node again")


def test_the_card_can_carry_a_note_badge():
    """Red proof: drop `type: 'pitlane-task'` from nodesForFlow and the node
    falls back to Vue Flow's default renderer, which has nowhere for a badge."""
    viewer = _viewer()
    assert "'node-pitlane-task'" in viewer, "no renderer for a real node"
    assert "type: 'pitlane-task'" in viewer, "nodes are not routed to it"
    # The two labelled halves Doug chose, and the field each comes from.
    assert "metadata.why" in viewer and "Operator notes" in viewer
    # The badge must not change the card box; groupBounds assumes a size.
    assert ".vue-flow__node-pitlane-task { width: 150px; }" in viewer, (
        "custom node type does not match the default node width")
    assert "position: absolute" in viewer.split(".node-note-badge {")[1][:200]


def test_a_note_can_be_docked_from_the_screen_it_appears_on():
    """`for` set only by API would make the feature unreachable in the UI."""
    viewer = _viewer()
    assert "'ann-for'" in viewer, "no docked-to control in the note inspector"
    assert "designPanelOpen.value = true" in viewer, (
        "adding a note does not open the panel it lands in — a dead end")


def test_the_design_note_panel_has_a_way_in():
    viewer = _viewer()
    assert "'btn-design-note'" in viewer
    assert "'design-panel'" in viewer


# ── pruning ────────────────────────────────────────────────────────────


def test_prune_members_drops_only_the_dead_ones():
    cleaned, dropped = prune_members(
        {"groups": [{"id": "g", "members": ["a", "gone", "b"]}]}, {"a", "b"})
    assert cleaned["groups"][0]["members"] == ["a", "b"]
    assert dropped == ["gone"]


def test_prune_members_leaves_a_clean_drawing_alone():
    payload = {"groups": [{"id": "g", "members": ["a"]}]}
    cleaned, dropped = prune_members(payload, {"a"})
    assert dropped == []
    assert cleaned["groups"][0]["members"] == ["a"]


# ── the HTTP surface ───────────────────────────────────────────────────


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A real project on disk, through the real registry."""
    from orchestrator.graph_schema import graph_to_dict
    from orchestrator.modes import project_registry

    projects = tmp_path / "projects"
    projects.mkdir()
    (projects / "annotated.graph.json").write_text(
        json.dumps(graph_to_dict(_graph())), encoding="utf-8")
    # PATHS is a frozen dataclass; the registry reads these module-level
    # defaults, which is the seam the other registry tests use too.
    monkeypatch.setattr(project_registry, "DEFAULT_PROJECTS_DIR", projects)
    monkeypatch.setattr(
        project_registry, "DEFAULT_ACTIVE_PROJECT_PATH",
        tmp_path / "active_project.txt")
    (tmp_path / "active_project.txt").write_text("annotated", encoding="utf-8")
    return "annotated"


def test_get_is_empty_then_reflects_a_save(project):
    status, _, raw = ann_api.get_annotations(project)
    assert status == 200
    payload = json.loads(raw)
    assert payload["notes"] == [] and payload["groups"] == []
    # The node ids come back too — a group's members are chosen from them.
    assert payload["node_ids"] == ["a", "b"]
    assert payload["colors"] == list(COLORS)

    status, _, raw = ann_api.save_annotations(project, {
        "notes": [{"id": "note1", "text": "hello"}],
        "groups": [{"id": "tier1", "label": "routers", "members": ["a"]}],
    })
    assert status == 200, raw
    assert json.loads(raw)["notes"] == 1

    _, _, raw = ann_api.get_annotations(project)
    payload = json.loads(raw)
    assert payload["notes"][0]["text"] == "hello"
    assert payload["groups"][0]["members"] == ["a"]


def test_saving_annotations_does_not_disturb_nodes_or_edges(project):
    from orchestrator.modes.project_registry import ProjectRegistry

    before = ProjectRegistry().load_project(project)
    ann_api.save_annotations(project, {"notes": [{"id": "n1", "text": "x"}]})
    after = ProjectRegistry().load_project(project)
    assert [n.id for n in after.nodes] == [n.id for n in before.nodes]
    assert [(e.from_id, e.to_id) for e in after.edges] == [
        (e.from_id, e.to_id) for e in before.edges]


def test_a_malformed_save_is_400_and_writes_nothing(project):
    status, _, raw = ann_api.save_annotations(
        project, {"groups": [{"id": "g", "x": 5}]})
    assert status == 400
    assert "geometry" in json.loads(raw)["error"]
    _, _, raw = ann_api.get_annotations(project)
    assert json.loads(raw)["groups"] == []


def test_a_save_prunes_members_that_are_not_nodes_and_says_so(project):
    status, _, raw = ann_api.save_annotations(project, {
        "groups": [{"id": "g", "members": ["a", "ghost"]}]})
    assert status == 200
    assert json.loads(raw)["pruned_members"] == ["ghost"]
    _, _, raw = ann_api.get_annotations(project)
    assert json.loads(raw)["groups"][0]["members"] == ["a"]


def test_for_round_trips_through_save_and_get(project):
    status, _, raw = ann_api.save_annotations(project, {
        "notes": [{"id": "n-a", "text": "about a", "for": "a"},
                  {"id": "note-design", "text": "about the graph"}],
        "groups": [],
    })
    assert status == 200, raw
    _, _, raw = ann_api.get_annotations(project)
    notes = {n["id"]: n for n in json.loads(raw)["notes"]}
    assert notes["n-a"]["for"] == "a"
    assert "for" not in notes["note-design"], "a floating note gains no key"


def test_deleting_a_node_leaves_its_note_attached_and_findable(project):
    """Contrast with the tier test below: a group member vanishes, a note
    does not. The note keeps pointing at the dead id so the viewer can list
    it as Unattached rather than the text just not being there any more."""
    from orchestrator.dashboard_api import graph_edit

    ann_api.save_annotations(project, {
        "notes": [{"id": "n-b", "text": "operator instructions for b",
                   "for": "b"}],
        "groups": [{"id": "g", "label": "t", "members": ["a", "b"]}],
    })
    status, _, raw = graph_edit.delete_node(project, "b")
    assert status == 200, raw
    _, _, raw = ann_api.get_annotations(project)
    payload = json.loads(raw)
    assert payload["groups"][0]["members"] == ["a"], "member pruned"
    assert payload["notes"][0]["for"] == "b", "note NOT pruned"
    assert payload["notes"][0]["text"] == "operator instructions for b"


def test_a_save_with_a_malformed_for_is_400_and_writes_nothing(project):
    status, _, raw = ann_api.save_annotations(
        project, {"notes": [{"id": "n", "for": "not a node id"}]})
    assert status == 400
    assert "for" in json.loads(raw)["error"]
    _, _, raw = ann_api.get_annotations(project)
    assert json.loads(raw)["notes"] == []


def test_unknown_project_is_404(project):
    assert ann_api.get_annotations("no-such-project")[0] == 404
    assert ann_api.save_annotations("no-such-project", {})[0] == 404


def test_deleting_a_node_prunes_it_from_its_tier(project):
    from orchestrator.dashboard_api import graph_edit

    ann_api.save_annotations(project, {
        "groups": [{"id": "g", "label": "t", "members": ["a", "b"]}]})
    status, _, raw = graph_edit.delete_node(project, "b")
    assert status == 200, raw
    assert json.loads(raw)["pruned_group_members"] == ["b"]
    _, _, raw = ann_api.get_annotations(project)
    assert json.loads(raw)["groups"][0]["members"] == ["a"]


# ── the agent path ─────────────────────────────────────────────────────


def test_mcp_exposes_annotation_tools_with_guiding_descriptions():
    from orchestrator.mcp_server import TOOLS
    for name in ("get_annotations", "set_annotations"):
        assert name in TOOLS
    blurb = TOOLS["set_annotations"][0]
    assert "NO geometry" in blurb
    assert "executable" in blurb        # names the trap it steers away from


def test_mcp_set_annotations_dry_run_validates_and_writes_nothing(project):
    from orchestrator.mcp_server import TOOLS
    from orchestrator.mcp_tools._helpers import ToolError

    out = TOOLS["set_annotations"][2](
        {"project": project, "notes": [{"id": "n1", "text": "x"}], "dry_run": True})
    assert out["dry_run"] is True and out["notes"] == 1
    _, _, raw = ann_api.get_annotations(project)
    assert json.loads(raw)["notes"] == []

    with pytest.raises(ToolError):
        TOOLS["set_annotations"][2](
            {"project": project, "groups": [{"id": "g", "x": 1}], "dry_run": True})


def test_mcp_round_trip(project):
    from orchestrator.mcp_server import TOOLS

    TOOLS["set_annotations"][2](
        {"project": project, "groups": [{"id": "g", "label": "tier", "members": ["a"]}]})
    out = TOOLS["get_annotations"][2]({"project": project})
    assert out["groups"][0]["label"] == "tier"


def test_agents_md_briefs_on_annotations():
    from orchestrator.paths import PATHS
    text = (PATHS.workspace_root / "AGENTS.md").read_text(encoding="utf-8")
    assert "set_annotations" in text
    assert "graph.extensions" in text
