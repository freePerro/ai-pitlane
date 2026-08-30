"""Corpus guard: every graph shipped in this repo must stay loadable.

Sprint ERG-1 S0. This is the regression net for the ergonomics work
(``project.defaults`` in S1, ``output_schema()`` in S2, edge checking in
S3). Those slices change how a node's effective config is assembled, and
the failure mode that matters is silent: an existing graph that stops
validating, or that loses a field on the way through the dataclass layer.

Two properties, per graph, so a failure names the file:

1. **It validates.** ``load_graph_from_json`` runs ``validate_graph``,
   which checks roles, registered kinds, edge endpoints and cycles.
2. **The schema layer is lossless.** dict -> ProjectGraph -> dict is a
   fixed point. A new optional field that ``_graph_from_dict`` parses but
   ``graph_to_dict`` forgets to emit would drop it on the next dashboard
   save; this catches that at the slice that introduces it.

Both graph directories are covered: the live projects the runtime uses,
and the shipped examples.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

# Side-effect import: validate_graph rejects a node whose (role, kind) is
# not registered, so every built-in plugin must be imported first. This is
# the same bootstrap the dashboard, the CLI runner and the MCP server use.
from orchestrator.agents import _builtin_registry  # noqa: F401
from orchestrator.graph_schema import (
    _graph_from_dict,
    graph_to_dict,
    load_graph_from_json,
)
from orchestrator.paths import PATHS

_REPO_ROOT = PATHS.workspace_root


def _corpus() -> list[Path]:
    """Every ``*.graph.json`` this repo ships, sorted for stable test ids."""
    roots = [PATHS.projects_dir, _REPO_ROOT / "examples-tgd"]
    found: list[Path] = []
    for root in roots:
        if root.is_dir():
            found.extend(sorted(root.glob("*.graph.json")))
    return found


CORPUS = _corpus()

# Guard the guard: if the glob silently finds nothing, every parametrized
# test below would "pass" by not running. That is exactly the shape of
# regression net that looks green and protects nothing.
pytestmark = pytest.mark.skipif(
    not CORPUS, reason="no graphs found — corpus guard cannot run"
)


def _ids(paths: list[Path]) -> list[str]:
    return [p.name for p in paths]


def test_corpus_is_not_empty():
    """The corpus must actually contain graphs, or the net is a no-op."""
    assert CORPUS, "no *.graph.json found in projects/ or examples-tgd/"


@pytest.mark.parametrize("path", CORPUS, ids=_ids(CORPUS))
def test_shipped_graph_validates(path: Path):
    """Every shipped graph loads and passes validate_graph."""
    graph = load_graph_from_json(path)
    assert graph.nodes, f"{path.name}: graph has no nodes"


@pytest.mark.parametrize("path", CORPUS, ids=_ids(CORPUS))
def test_shipped_graph_roundtrip_is_a_fixed_point(path: Path):
    """dict -> ProjectGraph -> dict loses nothing.

    Compared against a second round trip rather than against the file on
    disk: the file's formatting and key order are not the contract, but
    the schema layer's completeness is.
    """
    raw = json.loads(path.read_text(encoding="utf-8"))
    once = graph_to_dict(_graph_from_dict(raw))
    twice = graph_to_dict(_graph_from_dict(once))
    assert once == twice, f"{path.name}: schema layer is not a fixed point"


@pytest.mark.parametrize("path", CORPUS, ids=_ids(CORPUS))
def test_roundtrip_preserves_every_node_and_edge(path: Path):
    """No node or edge is dropped, and node config survives intact.

    Config is the field the ergonomics slices touch, so it is asserted
    explicitly rather than relying on the whole-dict comparison above.
    """
    raw = json.loads(path.read_text(encoding="utf-8"))
    out = graph_to_dict(_graph_from_dict(raw))

    assert [n["id"] for n in out["nodes"]] == [n["id"] for n in raw["nodes"]]
    assert len(out["edges"]) == len(raw["edges"])

    for original, resolved in zip(raw["nodes"], out["nodes"]):
        assert resolved.get("config", {}) == original.get("config", {}), (
            f"{path.name}: node {original['id']!r} lost or changed config"
        )


@pytest.mark.parametrize("path", CORPUS, ids=_ids(CORPUS))
def test_every_required_config_key_resolves(path: Path):
    """A node's required config must be satisfied once defaults are folded in.

    Doug, 2026-08-25, looking at the dashboard: *"in the multivendor it shows
    2 issues in the graph check."* Both were false alarms — ``pick: required
    config work_orders_dir is missing`` and the same for ``repo_path``. The
    picker's own config block is `{}` in that graph because both values come
    from ``project.defaults``, which ``effective_config`` folds in and the
    runtime resolves perfectly well; the browser's check simply did not know
    defaults existed.

    A checker that cries wolf gets ignored, which is worse than no checker,
    so this pins the truth the dashboard has to agree with: after
    ``effective_config``, nothing required is blank. The dashboard's copy of
    the rule lives in ``graph_viewer.html``'s ``graphValidationIssues`` and
    is not reachable from pytest — if this test and that function ever
    disagree, this one is right.

    A sibling check for *disconnected* nodes was written and deliberately
    dropped: a node dragged onto the canvas and not yet wired is normal
    mid-edit, and a suite that goes red while someone is still working is a
    guard people learn to ignore. The dashboard already warns about it live,
    which is the right place for advice about an unfinished graph.
    """
    from orchestrator.agents import _REGISTRY
    from orchestrator.graph_schema import effective_config

    graph = load_graph_from_json(path)
    missing: list[str] = []
    for node in graph.nodes:
        plugin = _REGISTRY.get((node.role, node.kind))
        getter = getattr(plugin, "config_schema", None)
        schema = getter() if callable(getter) else {}
        required = (schema or {}).get("required") or []
        if not required:
            continue
        resolved = effective_config(
            node, graph, tokens={"workspace": str(_REPO_ROOT)}
        )
        for key in required:
            value = resolved.get(key)
            if value is None or value == "":
                missing.append(f"{node.id}.{key}")
    assert not missing, (
        f"{path.name}: required config unresolved after defaults: {missing}"
    )
