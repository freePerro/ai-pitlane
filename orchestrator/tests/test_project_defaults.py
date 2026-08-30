"""Project-level config defaults — the inheritance layer (ERG-1 S1).

Modelled on ``test_budget_spec_migration.py``: a new optional shape lands
beside the old one, a normalizer becomes the single source of truth, and
the tests pin passthrough, synthesis, coexistence, rejection and
round-trip so the two shapes can't drift apart.

The problem this solves, measured before the change: the same vLLM URL
appeared in 14 node configs across the shipped graphs, the same model
string 14 times, and 36 machine-specific absolute paths were embedded in
node config. Changing the model meant editing fourteen nodes.

Two properties here are load-bearing and easy to lose:

* **Injection safety.** A plugin whose constructor takes ``**kwargs``
  accepts anything, so defaults are *not* injected into it — otherwise it
  silently receives keys it never declared. Five registered plugins are
  in that category.
* **Phase separation.** ``${workspace}`` is a path token resolved at
  graph-load; ``${slice_id}`` is a dataflow token resolved later from
  upstream output. The load pass must leave dataflow tokens untouched, or
  they resolve to nothing before the data that fills them exists.
"""
from __future__ import annotations

import pytest

# Side-effect import: effective_config's registry lookup needs plugins loaded.
from orchestrator.agents import _builtin_registry  # noqa: F401
from orchestrator.agents import accepted_config_keys
from orchestrator.graph_schema import (
    BudgetSpec,
    Edge,
    GraphValidationError,
    Node,
    ProjectGraph,
    ProjectSpec,
    TriggerSpec,
    effective_config,
    graph_to_dict,
    substitute_tokens,
    validate_graph,
    _graph_from_dict,
)


def _graph(defaults: dict | None = None, config: dict | None = None) -> ProjectGraph:
    """A minimal valid one-node graph, optionally with project defaults."""
    return ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="proj", defaults=defaults or {}),
        budget=BudgetSpec(),
        nodes=[
            Node(
                id="n1",
                role="scanner",
                kind="adversarial_two_pass",
                config=config or {},
            )
        ],
        edges=[],
        triggers=[TriggerSpec(event="manual")],
    )


# ── resolution order ────────────────────────────────────────────────


def test_node_config_wins_over_project_default():
    graph = _graph(defaults={"model": "from-project"}, config={"model": "from-node"})
    assert effective_config(graph.nodes[0], graph)["model"] == "from-node"


def test_project_default_fills_a_key_the_node_omits():
    graph = _graph(defaults={"model": "from-project"})
    assert effective_config(graph.nodes[0], graph)["model"] == "from-project"


def test_a_graph_with_no_defaults_resolves_to_the_node_config_unchanged():
    """Coexistence: every existing graph must behave exactly as before."""
    config = {"model": "m", "endpoint": "http://x", "timeout_s": 5}
    graph = _graph(config=config)
    assert effective_config(graph.nodes[0], graph) == config


def test_effective_config_does_not_mutate_the_node():
    graph = _graph(defaults={"model": "from-project"})
    before = dict(graph.nodes[0].config)
    effective_config(graph.nodes[0], graph)
    assert graph.nodes[0].config == before


# ── injection safety ────────────────────────────────────────────────


def test_defaults_are_injected_only_for_keys_the_plugin_accepts():
    """An undeclared key must not reach a strict constructor."""
    graph = _graph(defaults={"model": "yes", "not_a_real_key": "no"})
    resolved = effective_config(graph.nodes[0], graph)
    assert resolved["model"] == "yes"
    assert "not_a_real_key" not in resolved


def test_a_kwargs_plugin_receives_no_injected_defaults():
    """The property that protects the five ``**kwargs`` plugins.

    They accept anything, so filtering is impossible; injecting the whole
    project defaults block would hand them keys they never declared.
    """
    assert accepted_config_keys("implementer", "test_contract_specialist") is None
    graph = ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="proj", defaults={"model": "should-not-arrive"}),
        budget=BudgetSpec(),
        nodes=[Node(id="n1", role="implementer", kind="test_contract_specialist")],
        edges=[],
        triggers=[TriggerSpec(event="manual")],
    )
    assert effective_config(graph.nodes[0], graph) == {}


def test_an_explicit_node_key_still_reaches_a_kwargs_plugin():
    """Injection is what's blocked — the node's own config is untouched."""
    graph = ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="proj", defaults={"model": "no"}),
        budget=BudgetSpec(),
        nodes=[
            Node(
                id="n1",
                role="implementer",
                kind="test_contract_specialist",
                config={"chosen": "yes"},
            )
        ],
        edges=[],
        triggers=[TriggerSpec(event="manual")],
    )
    assert effective_config(graph.nodes[0], graph) == {"chosen": "yes"}


def test_accepted_can_be_overridden_for_callers_that_already_know():
    graph = _graph(defaults={"anything": "v"})
    assert effective_config(graph.nodes[0], graph, accepted={"anything"}) == {
        "anything": "v"
    }


# ── token phases ────────────────────────────────────────────────────


def test_workspace_token_resolves_at_load_time():
    graph = _graph(defaults={"model": "${workspace}/models/x"})
    resolved = effective_config(graph.nodes[0], graph, tokens={"workspace": "/w"})
    assert resolved["model"] == "/w/models/x"


def test_dataflow_tokens_survive_the_load_pass_untouched():
    """The property that keeps the two substitution phases composable.

    ``${slice_id}`` is filled from upstream output at execute time. If the
    load pass consumed it, it would resolve to nothing before the data
    that fills it exists.
    """
    graph = _graph(config={"model": "${slice_id}", "path": "${workspace}/p"})
    resolved = effective_config(graph.nodes[0], graph, tokens={"workspace": "/w"})
    assert resolved["model"] == "${slice_id}"
    assert resolved["path"] == "/w/p"


def test_substitute_tokens_walks_nested_structures():
    value = {"a": ["${t}", {"b": "${t}"}], "c": 7, "d": None}
    assert substitute_tokens(value, {"t": "X"}) == {
        "a": ["X", {"b": "X"}],
        "c": 7,
        "d": None,
    }


def test_substitute_tokens_with_no_tokens_is_identity():
    value = {"a": "${t}"}
    assert substitute_tokens(value, {}) == value


# ── schema: validation, parsing, round-trip ─────────────────────────


def test_defaults_defaults_to_empty_dict():
    assert ProjectSpec(name="p").defaults == {}


def test_graph_with_defaults_validates():
    validate_graph(_graph(defaults={"model": "m"}))


def test_non_dict_defaults_is_rejected():
    graph = _graph()
    object.__setattr__(graph.project, "defaults", ["not", "a", "dict"])
    with pytest.raises(GraphValidationError, match="project.defaults must be an object"):
        validate_graph(graph)


def test_empty_string_key_in_defaults_is_rejected():
    graph = _graph()
    object.__setattr__(graph.project, "defaults", {"": "v"})
    with pytest.raises(GraphValidationError, match="non-empty strings"):
        validate_graph(graph)


def test_defaults_survive_a_dict_roundtrip():
    graph = _graph(defaults={"model": "m", "vllm_url": "http://x"})
    out = graph_to_dict(graph)
    assert out["project"]["defaults"] == {"model": "m", "vllm_url": "http://x"}
    assert _graph_from_dict(out).project.defaults == graph.project.defaults


def test_a_project_block_without_defaults_parses_to_empty():
    """Old-shape graphs on disk have no ``defaults`` key at all."""
    out = graph_to_dict(_graph())
    del out["project"]["defaults"]
    assert _graph_from_dict(out).project.defaults == {}


# ── config that arrives at call time, not through a constructor ──────


def test_a_primitive_inherits_defaults_even_with_no_constructor():
    """The defect the autoloop graph surfaced.

    Primitives receive config at call time — ``run(inputs,
    execution_context, config)`` — and most declare no ``__init__``. A
    constructor-only rule reported that they accept nothing, so no project
    default ever reached one. work_order_picker *requires* work_orders_dir
    and repo_path, so the loop graph would have failed at runtime with
    "work_orders_dir is required" despite both being set project-wide.
    """
    assert accepted_config_keys("primitive", "work_order_picker") == {
        "work_orders_dir",
        "repo_path",
    }
    graph = ProjectGraph(
        schema_version=1,
        project=ProjectSpec(
            name="proj",
            defaults={"work_orders_dir": "/w/wo", "repo_path": "/w", "unrelated": "x"},
        ),
        budget=BudgetSpec(),
        nodes=[Node(id="pick", role="primitive", kind="work_order_picker")],
        edges=[],
        triggers=[TriggerSpec(event="manual")],
    )
    resolved = effective_config(graph.nodes[0], graph)
    assert resolved == {"work_orders_dir": "/w/wo", "repo_path": "/w"}
    # Still filtered: a key the plugin never declared does not sneak in.
    assert "unrelated" not in resolved


def test_a_declared_schema_key_counts_even_when_the_constructor_lacks_it():
    """config_schema() is the plugin's declaration of what it takes,
    whichever way the value is delivered."""
    keys = accepted_config_keys("implementer", "claude_cli")
    assert keys is not None
    assert {"cli_cmd", "prompt_template", "timeout_s", "max_commits"} <= keys
