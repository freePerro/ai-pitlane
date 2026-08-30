"""Wiring checks: catch an unresolvable ${token} while drawing, not at run time.

Sprint ERG-1 S3. ``substitute_tokens`` deliberately leaves an unknown token
intact, so before this check a typo produced no error at all — the node ran
with the literal string ``"${slice_di}"`` and failed somewhere downstream,
or quietly did the wrong thing. Nothing in ``validate_graph`` looked at
whether an edge could actually carry what the downstream node asked for.

``check_graph_wiring`` returns warnings rather than raising, and is exported
so an editor can call it while a connection is being drawn.
``validate_graph`` decides what to do with them via
``project.validation_config["edge_check"]``: ``off``, ``warn`` (default) or
``hardfail``. Default is ``warn`` on the precedent of
``required_handoff_mode`` — six live graphs had never been checked, and
turning strictness on for them would be a flag day rather than a guard.
"""
from __future__ import annotations

import glob
import json

import pytest

from orchestrator.agents import _builtin_registry  # noqa: F401
from orchestrator.graph_schema import (
    BudgetSpec,
    Edge,
    GraphValidationError,
    Node,
    ProjectGraph,
    ProjectSpec,
    TriggerSpec,
    _graph_from_dict,
    check_graph_wiring,
    graph_to_dict,
    validate_graph,
)
from orchestrator.paths import PATHS


def _two_node_graph(downstream_config: dict, *, wired: bool = True,
                    validation: dict | None = None) -> ProjectGraph:
    """picker -> consumer. ``work_order_picker`` declares its outputs (S2)."""
    edges = [Edge(from_id="pick", to_id="use")] if wired else []
    return ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="proj", validation_config=validation or {}),
        budget=BudgetSpec(),
        nodes=[
            Node(id="pick", role="primitive", kind="work_order_picker"),
            Node(id="use", role="scanner", kind="adversarial_two_pass",
                 config=downstream_config),
        ],
        edges=edges,
        triggers=[TriggerSpec(event="manual")],
    )


# ── the check itself ────────────────────────────────────────────────


def test_a_token_the_upstream_declares_is_clean():
    assert check_graph_wiring(_two_node_graph({"model": "${slice_id}"})) == []


def test_a_key_only_reachable_because_of_S2_is_clean():
    """``handoff_path`` was invisible before output_schema() existed."""
    assert check_graph_wiring(_two_node_graph({"model": "${handoff_path}"})) == []


def test_a_typo_is_caught_and_names_the_node_and_token():
    warnings = check_graph_wiring(_two_node_graph({"model": "${slice_di}"}))
    assert len(warnings) == 1
    assert "'use'" in warnings[0] and "${slice_di}" in warnings[0]
    assert "pick" in warnings[0]


def test_a_node_with_no_incoming_edge_says_so_specifically():
    warnings = check_graph_wiring(
        _two_node_graph({"model": "${slice_id}"}, wired=False)
    )
    assert len(warnings) == 1
    assert "no incoming edge" in warnings[0]


def test_the_workspace_path_token_needs_no_upstream():
    """It is resolved by the load phase itself, not by a neighbour."""
    assert check_graph_wiring(
        _two_node_graph({"dir": "${workspace}/x"}, wired=False)
    ) == []


def test_tokens_are_found_at_any_depth_in_config():
    warnings = check_graph_wiring(
        _two_node_graph({"a": {"b": ["${nope}"]}, "c": "${slice_id}"})
    )
    assert len(warnings) == 1 and "${nope}" in warnings[0]


def test_an_undeclared_upstream_is_credited_with_the_legacy_keys():
    """Coexistence: an unmigrated plugin must not start producing warnings."""
    graph = ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="proj"),
        budget=BudgetSpec(),
        nodes=[
            Node(id="up", role="primitive", kind="foreach"),
            Node(id="use", role="scanner", kind="adversarial_two_pass",
                 config={"model": "${slice_id}"}),
        ],
        edges=[Edge(from_id="up", to_id="use")],
        triggers=[TriggerSpec(event="manual")],
    )
    assert check_graph_wiring(graph) == []


def test_a_graph_with_no_tokens_is_clean():
    assert check_graph_wiring(_two_node_graph({"model": "literal"})) == []


# ── the dial ────────────────────────────────────────────────────────


def test_warn_is_the_default_and_does_not_raise():
    validate_graph(_two_node_graph({"model": "${slice_di}"}))


def test_off_skips_the_check():
    validate_graph(
        _two_node_graph({"model": "${slice_di}"}, validation={"edge_check": "off"})
    )


def test_hardfail_raises_and_names_the_token():
    with pytest.raises(GraphValidationError, match=r"slice_di"):
        validate_graph(
            _two_node_graph(
                {"model": "${slice_di}"}, validation={"edge_check": "hardfail"}
            )
        )


def test_hardfail_on_a_clean_graph_passes():
    validate_graph(
        _two_node_graph({"model": "${slice_id}"}, validation={"edge_check": "hardfail"})
    )


def test_an_unknown_mode_is_rejected():
    with pytest.raises(GraphValidationError, match="invalid edge_check"):
        validate_graph(
            _two_node_graph({"model": "x"}, validation={"edge_check": "loud"})
        )


def test_validation_config_survives_a_roundtrip():
    graph = _two_node_graph({"model": "x"}, validation={"edge_check": "hardfail"})
    out = graph_to_dict(graph)
    assert out["project"]["validation_config"] == {"edge_check": "hardfail"}
    assert _graph_from_dict(out).project.validation_config == graph.project.validation_config


def test_a_project_block_without_validation_config_parses_to_empty():
    out = graph_to_dict(_two_node_graph({"model": "x"}))
    del out["project"]["validation_config"]
    assert _graph_from_dict(out).project.validation_config == {}


# ── the shipped graphs ──────────────────────────────────────────────


def test_every_shipped_graph_is_wired_cleanly():
    """The claim this slice ships with: zero warnings across the corpus.

    If this ever fails, the warning names a real pre-existing defect — the
    right response is to fix the graph or record why it is acceptable, not
    to loosen the check.
    """
    found: dict[str, list[str]] = {}
    for path in sorted(PATHS.projects_dir.glob("*.graph.json")):
        warnings = check_graph_wiring(
            _graph_from_dict(json.loads(path.read_text(encoding="utf-8")))
        )
        if warnings:
            found[path.name] = warnings
    assert not found, f"wiring warnings in shipped graphs: {found}"
