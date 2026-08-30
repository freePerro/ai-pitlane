"""Tests for the ProjectGraph schema + validator (PO-3a)."""
from __future__ import annotations

import pytest

# Force plugin registration at import time — validate_graph checks that
# each node's kind is registered under its role. Using scanner_adversarial
# (kind="adversarial_two_pass") as the canonical always-available plugin.
from orchestrator.agents import scanner_adversarial  # noqa: F401
from orchestrator.agents.scanner_adversarial import AdversarialScanner
from orchestrator.graph_schema import (
    _EXTENSION_VALIDATORS,
    BudgetSpec,
    Edge,
    GraphValidationError,
    Node,
    Position,
    ProjectGraph,
    ProjectSpec,
    TriggerSpec,
    UIHints,
    load_graph_from_json,
    register_extension_validator,
    save_graph_to_json,
    validate_graph,
)


@pytest.fixture(autouse=True)
def _clear_ext_validators():
    """Isolate the extension-validator registry between tests."""
    _EXTENSION_VALIDATORS.clear()
    yield
    _EXTENSION_VALIDATORS.clear()


@pytest.fixture(autouse=True)
def _ensure_scanner_registered():
    """Re-register scanner_adversarial before each test. Another
    test's fixture may have wiped the agents registry; the @register
    decorator already fired once on first import so we reinsert the
    class into the registry directly."""
    from orchestrator.agents import _REGISTRY, KINDS_BY_ROLE
    key = ("scanner", "adversarial_two_pass")
    if key not in _REGISTRY:
        _REGISTRY[key] = AdversarialScanner
        KINDS_BY_ROLE.setdefault("scanner", set()).add("adversarial_two_pass")
    yield


def _minimal_graph(nodes=None, edges=None, triggers=None, extensions=None) -> ProjectGraph:
    """Build a valid minimal graph using a real registered scanner kind."""
    nodes = nodes if nodes is not None else [
        Node(id="n1", role="scanner", kind="adversarial_two_pass"),
    ]
    edges = edges if edges is not None else []
    triggers = triggers if triggers is not None else [
        TriggerSpec(event="manual"),
    ]
    return ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="test"),
        budget=BudgetSpec(),
        nodes=nodes,
        edges=edges,
        triggers=triggers,
        extensions=extensions or {},
    )


# ── core-validation passing case ────────────────────────────────────


def test_minimal_graph_validates():
    """A minimal valid graph passes validate_graph without raising."""
    validate_graph(_minimal_graph())


# ── version + name + required-field checks ──────────────────────────


def test_wrong_schema_version_raises():
    """schema_version=2 → GraphValidationError, match='schema_version'."""
    g = _minimal_graph()
    g = ProjectGraph(
        schema_version=2, project=g.project, budget=g.budget,
        nodes=g.nodes, edges=g.edges, triggers=g.triggers,
        extensions=g.extensions,
    )
    with pytest.raises(GraphValidationError, match="schema_version"):
        validate_graph(g)


def test_invalid_project_name_raises():
    """Uppercase project name → GraphValidationError, match='invalid project name'."""
    g = _minimal_graph()
    g = ProjectGraph(
        schema_version=1, project=ProjectSpec(name="Bad-Name"),
        budget=g.budget, nodes=g.nodes, edges=g.edges,
        triggers=g.triggers, extensions=g.extensions,
    )
    with pytest.raises(GraphValidationError, match="invalid project name"):
        validate_graph(g)


def test_empty_nodes_raises():
    """nodes=[] → GraphValidationError, match='at least one node'."""
    g = _minimal_graph(nodes=[])
    with pytest.raises(GraphValidationError, match="at least one node"):
        validate_graph(g)


def test_empty_triggers_raises():
    """triggers=[] → GraphValidationError, match='at least one trigger'."""
    g = _minimal_graph(triggers=[])
    with pytest.raises(GraphValidationError, match="at least one trigger"):
        validate_graph(g)


# ── per-node role + kind checks ─────────────────────────────────────


def test_unknown_role_raises():
    """Unknown node role → GraphValidationError, match='unknown role'."""
    g = _minimal_graph(nodes=[
        Node(id="n1", role="bogus_role", kind="adversarial_two_pass"),
    ])
    with pytest.raises(GraphValidationError, match="unknown role"):
        validate_graph(g)


def test_duplicate_node_id_raises():
    """Two nodes share id → GraphValidationError, match='duplicate node id'."""
    g = _minimal_graph(nodes=[
        Node(id="n1", role="scanner", kind="adversarial_two_pass"),
        Node(id="n1", role="scanner", kind="adversarial_two_pass"),
    ])
    with pytest.raises(GraphValidationError, match="duplicate node id"):
        validate_graph(g)


def test_edge_from_unknown_node_raises():
    """edge.from_id references no node → GraphValidationError, match='from_id'."""
    g = _minimal_graph(edges=[Edge(from_id="doesnotexist", to_id="n1")])
    with pytest.raises(GraphValidationError, match="from_id"):
        validate_graph(g)


def test_edge_to_unknown_node_raises():
    """edge.to_id references no node → GraphValidationError, match='to_id'."""
    g = _minimal_graph(edges=[Edge(from_id="n1", to_id="doesnotexist")])
    with pytest.raises(GraphValidationError, match="to_id"):
        validate_graph(g)


def test_invalid_edge_merge_policy_raises():
    g = _minimal_graph(edges=[
        Edge(from_id="n1", to_id="n1", merge_policy="not_real"),
    ])
    with pytest.raises(GraphValidationError, match="merge_policy"):
        validate_graph(g)


def test_invalid_edge_transform_raises():
    g = _minimal_graph(edges=[
        Edge(from_id="n1", to_id="n1", transform="wrong"),
    ])
    with pytest.raises(GraphValidationError, match="transform"):
        validate_graph(g)


def test_unregistered_kind_raises():
    """Unknown kind for a real role → GraphValidationError, match='not registered for role'."""
    g = _minimal_graph(nodes=[
        Node(id="n1", role="scanner", kind="unregistered_xyz"),
    ])
    with pytest.raises(GraphValidationError, match="not registered for role"):
        validate_graph(g)


# ── structural checks ──────────────────────────────────────────────


def test_cycle_raises():
    """Two-node directed cycle → GraphValidationError, match='cycle'."""
    g = _minimal_graph(
        nodes=[
            Node(id="n1", role="scanner", kind="adversarial_two_pass"),
            Node(id="n2", role="scanner", kind="adversarial_two_pass"),
        ],
        edges=[
            Edge(from_id="n1", to_id="n2"),
            Edge(from_id="n2", to_id="n1"),
        ],
    )
    with pytest.raises(GraphValidationError, match="cycle"):
        validate_graph(g)


# ── defaults + pass-through behaviour ───────────────────────────────


def test_ui_hints_default_to_zero_position():
    """Node created without ui override has Position(0, 0)."""
    n = Node(id="x", role="scanner", kind="adversarial_two_pass")
    assert n.ui.position.x == 0.0
    assert n.ui.position.y == 0.0


def test_budget_defaults_are_zero_cap_hard_mode():
    """BudgetSpec defaults to daily_usd_cap=0.0 and mode='hard' (zero-default discipline)."""
    b = BudgetSpec()
    assert b.daily_usd_cap == 0.0
    assert b.mode == "hard"


def test_metadata_passes_through_untouched():
    """Arbitrary node metadata survives validate_graph byte-identical."""
    meta = {"owner": "doug", "arbitrary": {"nested": 42}}
    n = Node(id="n1", role="scanner", kind="adversarial_two_pass", metadata=meta)
    g = _minimal_graph(nodes=[n])
    validate_graph(g)
    assert g.nodes[0].metadata == meta


# ── roundtrip + extension validator ─────────────────────────────────


def test_save_load_roundtrip_preserves_all_fields(tmp_path):
    """Save + load preserves metadata/ui/extensions byte-identical."""
    meta = {"owner": "doug", "notes": "test"}
    ui = UIHints(
        position=Position(x=10.0, y=20.0),
        color="#fff", icon="star", group="test",
    )
    n = Node(
        id="n1", role="scanner", kind="adversarial_two_pass",
        ui=ui, metadata=meta, config={"endpoint": "http://localhost:11440"},
    )
    g = _minimal_graph(nodes=[n], extensions={"ext.key": "val"})

    path = tmp_path / "graph.json"
    save_graph_to_json(g, path)
    loaded = load_graph_from_json(path)

    assert loaded.project.name == g.project.name
    assert loaded.nodes[0].id == g.nodes[0].id
    assert loaded.nodes[0].ui.position.x == 10.0
    assert loaded.nodes[0].ui.position.y == 20.0
    assert loaded.nodes[0].ui.color == "#fff"
    assert loaded.nodes[0].ui.icon == "star"
    assert loaded.nodes[0].ui.group == "test"
    assert loaded.nodes[0].metadata == meta
    assert loaded.nodes[0].config == {"endpoint": "http://localhost:11440"}
    assert loaded.extensions == {"ext.key": "val"}


def test_save_load_roundtrip_preserves_project_beacon_config(tmp_path):
    """ProjectSpec.beacon_config survives JSON roundtrip unchanged."""
    g = ProjectGraph(
        schema_version=1,
        project=ProjectSpec(
            name="test",
            beacon_config={
                "default_task_path": "custom/task.md",
                "default_beacon_path": "custom/status.md",
            },
        ),
        budget=BudgetSpec(),
        nodes=[Node(id="n1", role="scanner", kind="adversarial_two_pass")],
        edges=[],
        triggers=[TriggerSpec(event="manual")],
    )

    path = tmp_path / "graph_beacon.json"
    save_graph_to_json(g, path)
    loaded = load_graph_from_json(path)

    assert loaded.project.beacon_config == {
        "default_task_path": "custom/task.md",
        "default_beacon_path": "custom/status.md",
    }


def test_save_load_roundtrip_preserves_handoff_config(tmp_path):
    g = ProjectGraph(
        schema_version=1,
        project=ProjectSpec(
            name="test",
            handoff_config={
                "required_handoff_mode": "warn",
                "output_mode": "both",
            },
        ),
        budget=BudgetSpec(),
        nodes=[Node(id="n1", role="scanner", kind="adversarial_two_pass")],
        edges=[],
        triggers=[TriggerSpec(event="manual")],
    )

    path = tmp_path / "graph_handoff.json"
    save_graph_to_json(g, path)
    loaded = load_graph_from_json(path)
    assert loaded.project.handoff_config == {
        "required_handoff_mode": "warn",
        "output_mode": "both",
    }


def test_unknown_extension_key_passes_through_with_warning():
    """Unknown extension key (no validator registered) → validate passes, preserved."""
    g = _minimal_graph(extensions={"novel_plugin.thing": [1, 2, 3]})
    validate_graph(g)  # no raise
    assert g.extensions == {"novel_plugin.thing": [1, 2, 3]}


def test_registered_extension_validator_fires():
    """Registered validator that raises → GraphValidationError wraps it."""
    def bad_validator(val):
        raise ValueError("bad value")

    register_extension_validator("my.key", bad_validator)
    g = _minimal_graph(extensions={"my.key": "data"})
    with pytest.raises(GraphValidationError, match="failed validation"):
        validate_graph(g)


def test_save_refuses_invalid_graph(tmp_path):
    """save_graph_to_json raises on invalid graph; file is NOT written."""
    g = _minimal_graph(nodes=[])
    path = tmp_path / "invalid.json"
    with pytest.raises(GraphValidationError, match="at least one node"):
        save_graph_to_json(g, path)
    assert not path.exists()


# ── closing Blind Spots flagged in the PO-3a Manifest ─────────────


def test_load_malformed_json_raises_json_decode_error(tmp_path):
    """Contract: invalid JSON propagates json.JSONDecodeError, not
    wrapped in GraphValidationError. Callers expecting validation
    errors should catch both."""
    import json as _json
    path = tmp_path / "malformed.json"
    path.write_text("{not valid json at all", encoding="utf-8")
    with pytest.raises(_json.JSONDecodeError):
        load_graph_from_json(path)


def test_load_nonexistent_file_raises_file_not_found(tmp_path):
    """Contract: missing file propagates FileNotFoundError, not
    wrapped in GraphValidationError."""
    path = tmp_path / "does_not_exist.json"
    with pytest.raises(FileNotFoundError):
        load_graph_from_json(path)


def test_save_load_roundtrip_preserves_unicode_metadata(tmp_path):
    """Emoji + non-ASCII characters in metadata survive JSON round-
    trip with UTF-8 encoding."""
    exotic_meta = {
        "owner": "Test 👷",
        "description": "Sample project — café",
        "tags": ["日本語", "한국어", "العربية", "🎮"],
        "nested": {"greeting": "こんにちは"},
    }
    n = Node(
        id="n1", role="scanner", kind="adversarial_two_pass",
        metadata=exotic_meta,
    )
    g = _minimal_graph(nodes=[n])
    path = tmp_path / "unicode.json"
    save_graph_to_json(g, path)
    loaded = load_graph_from_json(path)
    assert loaded.nodes[0].metadata == exotic_meta


def test_graph_with_no_edges_is_valid():
    """A 3-node graph with zero edges: every node has in-degree 0,
    all visited in the first Kahn pass, no cycle."""
    g = _minimal_graph(
        nodes=[
            Node(id="a", role="scanner", kind="adversarial_two_pass"),
            Node(id="b", role="scanner", kind="adversarial_two_pass"),
            Node(id="c", role="scanner", kind="adversarial_two_pass"),
        ],
        edges=[],
    )
    validate_graph(g)   # no raise
