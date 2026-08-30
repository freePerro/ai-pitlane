"""Declared outputs: what a node emits, so connecting fills the next one.

Sprint ERG-1 S2. The auto-attribute mechanism already existed — the runtime
walks upstream NodeOutputs and substitutes ``${key}`` into the downstream
node's config — but its vocabulary was one hardcoded line:

    _CONFIG_TEMPLATE_KEYS = ("slice_id", "task_md_path", "repo_path")

Three keys, chosen in advance, of which the shipped graphs used two.
Anything else an upstream produced was invisible downstream. Every plugin
declared what it *takes* via ``config_schema()``; nothing declared what it
*gives*.

``output_schema()`` is that mirror, and ``declared_output_keys`` reads it.
The tests below pin the two halves that matter: a declaring plugin widens
the vocabulary, and a plugin that declares nothing behaves exactly as it
did before — so plugins migrate one at a time rather than in a flag day.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# Side-effect import: the derivation is a registry lookup.
import pytest

from orchestrator.agents import _builtin_registry  # noqa: F401
from orchestrator.agents import _REGISTRY, declared_output_keys
from orchestrator.modes.graph_runtime import (
    _CONFIG_TEMPLATE_KEYS,
    _collect_template_values,
)


@dataclass
class _Up:
    """Stand-in for a NodeOutput: only role, kind and output are read."""

    role: str
    kind: str
    output: Any


class _ExplodingOutputs:
    """A broken third-party plugin: it must degrade to "declares nothing"
    rather than take the run down with it."""

    @classmethod
    def output_schema(cls) -> dict:
        raise RuntimeError("boom")


class _MalformedOutputs:
    @classmethod
    def output_schema(cls) -> dict:
        return {"type": "object"}  # no "properties" at all


@pytest.fixture
def temp_plugin():
    """Register a throwaway plugin for the duration of one test.

    Deliberately not a module-level ``@register``: the registry is process
    global, and ``test_plugin_config_schemas`` parametrizes over every entry
    in it. A fake registered at import time would be swept into that
    sibling suite and fail it — a test polluting another test's fixtures.
    """
    added: list[tuple[str, str]] = []

    def _add(role: str, kind: str, cls: type) -> None:
        _REGISTRY[(role, kind)] = cls
        added.append((role, kind))

    yield _add
    for key in added:
        _REGISTRY.pop(key, None)


# ── reading the declaration ─────────────────────────────────────────


def test_a_declaring_plugin_reports_its_keys():
    keys = declared_output_keys("primitive", "work_order_picker")
    assert {"slice_id", "task_md_path", "repo_path"} <= keys
    # The point of the slice: keys the hardcoded triple never had.
    assert {"handoff_path", "task_id", "task_md"} <= keys


def test_a_plugin_that_declares_nothing_reports_nothing():
    assert declared_output_keys("primitive", "foreach") == set()


def test_an_unregistered_plugin_reports_nothing():
    assert declared_output_keys("primitive", "no_such_kind_at_all") == set()


def test_a_plugin_whose_output_schema_raises_is_treated_as_undeclared(temp_plugin):
    temp_plugin("primitive", "_tmp_exploding", _ExplodingOutputs)
    assert declared_output_keys("primitive", "_tmp_exploding") == set()


def test_a_schema_without_properties_is_treated_as_undeclared(temp_plugin):
    temp_plugin("primitive", "_tmp_malformed", _MalformedOutputs)
    assert declared_output_keys("primitive", "_tmp_malformed") == set()


def test_the_fixture_leaves_no_trace_in_the_shared_registry():
    """The registry is process-global; a leaked fake breaks sibling suites."""
    assert ("primitive", "_tmp_exploding") not in _REGISTRY
    assert ("primitive", "_tmp_malformed") not in _REGISTRY


# ── using the declaration ───────────────────────────────────────────


def test_a_declared_key_outside_the_hardcoded_triple_now_resolves():
    """The headline: this was impossible before the slice.

    ``handoff_path`` is emitted by the picker and was invisible to every
    downstream node, because it was not one of the three names the runtime
    happened to know.
    """
    assert "handoff_path" not in _CONFIG_TEMPLATE_KEYS
    inputs = {
        "wo": _Up(
            role="primitive",
            kind="work_order_picker",
            output={"handoff_path": "/w/handoff.md", "slice_id": "s1"},
        )
    }
    values = _collect_template_values(inputs)
    assert values["handoff_path"] == "/w/handoff.md"
    assert values["slice_id"] == "s1"


def test_an_undeclared_plugin_still_yields_the_hardcoded_triple():
    """Coexistence: unmigrated plugins behave exactly as before."""
    inputs = {
        "x": _Up(
            role="primitive",
            kind="foreach",
            output={"slice_id": "s1", "repo_path": "/r", "other": "ignored"},
        )
    }
    values = _collect_template_values(inputs)
    assert values == {"slice_id": "s1", "repo_path": "/r"}
    assert "other" not in values


def test_declared_and_undeclared_upstreams_mix():
    inputs = {
        "wo": _Up("primitive", "work_order_picker", {"handoff_path": "/h"}),
        "fe": _Up("primitive", "foreach", {"slice_id": "s1"}),
    }
    values = _collect_template_values(inputs)
    assert values == {"handoff_path": "/h", "slice_id": "s1"}


def test_first_upstream_wins_for_a_repeated_key():
    """Unchanged behaviour, pinned so the rewrite cannot quietly flip it."""
    inputs = {
        "a": _Up("primitive", "work_order_picker", {"slice_id": "first"}),
        "b": _Up("primitive", "work_order_picker", {"slice_id": "second"}),
    }
    assert _collect_template_values(inputs)["slice_id"] == "first"


def test_non_dict_and_empty_outputs_are_skipped():
    inputs = {
        "a": _Up("primitive", "work_order_picker", "not-a-dict"),
        "b": _Up("primitive", "work_order_picker", None),
        "c": _Up("primitive", "work_order_picker", {"slice_id": ""}),
    }
    assert _collect_template_values(inputs) == {}


def test_no_upstreams_yields_nothing():
    assert _collect_template_values({}) == {}
