"""A graph may say ``~/…`` instead of ``/home/<user>/…``.

Written for the public release (2026-08-30): the tracked graphs and docs
carried 207 absolute home paths, i.e. the operator's username on every
one of them. A leading ``~`` now expands at graph load, on every config
string leaf, on project defaults, and on a trigger's watched path — so a
committed graph can name a path on this machine without naming the account.

Mutation that turns these red: delete the ``_expand_home`` call from
``substitute_tokens``, or the ``.expanduser()`` in ``graph_triggers``.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from orchestrator.graph_schema import (
    BudgetSpec,
    Node,
    ProjectGraph,
    ProjectSpec,
    TriggerSpec,
    effective_config,
    substitute_tokens,
)


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path


def test_a_leading_tilde_expands_even_with_no_tokens(home):
    assert substitute_tokens("~/repo", {}) == str(home / "repo")
    assert substitute_tokens("~", {}) == str(home)


def test_it_expands_every_string_leaf_of_a_config_tree(home):
    cfg = {"repo_path": "~/r", "nested": {"paths": ["~/a", "plain"]}, "n": 3}
    out = substitute_tokens(cfg, {})
    assert out == {"repo_path": str(home / "r"),
                   "nested": {"paths": [str(home / "a"), "plain"]}, "n": 3}


def test_a_tilde_anywhere_else_is_text(home):
    """Only a leading ``~/`` is a path. A prompt that mentions ``a~b`` or a
    token whose value ends in a tilde must come through untouched."""
    assert substitute_tokens("a~b", {}) == "a~b"
    assert substitute_tokens("see ~/notes", {}) == "see ~/notes"
    assert substitute_tokens("${workspace}/~", {"workspace": "/w"}) == "/w/~"


def test_tokens_still_resolve_alongside_it(home):
    assert substitute_tokens("~/x/${slice_id}", {"slice_id": "s1"}) == str(home / "x" / "s1")


def test_a_project_default_written_with_a_tilde_reaches_the_node(home):
    graph = ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="p", defaults={"repo_path": "~/target"}),
        budget=BudgetSpec(),
        nodes=[Node(id="n", role="primitive", kind="python_script", config={})],
        edges=[], triggers=[TriggerSpec(event="manual")],
    )
    cfg = effective_config(graph.nodes[0], graph, accepted={"repo_path"})
    assert cfg["repo_path"] == str(home / "target")


def test_a_watched_trigger_path_is_rendered_expanded(home, tmp_path):
    from orchestrator.graph_triggers import render_unit_files

    graph = ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="p"),
        budget=BudgetSpec(),
        nodes=[Node(id="n", role="primitive", kind="python_script", config={})],
        edges=[],
        triggers=[TriggerSpec(event="path_modified", path="~/queue")],
    )
    units = render_unit_files(graph, tmp_path / "p.graph.json")
    path_units = [u for u in units if u.trigger_filename.endswith(".path")]
    assert path_units, "no .path unit rendered for a path_modified trigger"
    content = path_units[0].trigger_content
    assert f"PathModified={home / 'queue'}" in content
    assert "~" not in content
