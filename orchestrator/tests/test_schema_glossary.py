"""Shared config vocabulary, so a form can be drawn from a schema.

Sprint ERG-1 S4. Measured before the change: 150 config properties across
the 69 registered plugins had no ``description``. 43 distinct names
accounted for them, but the top eight covered 113 — ``timeout_s`` alone
appears in 27 plugins and means the same thing in all of them.

A correction to the record while measuring this: an earlier pass claimed
13 plugins declared no config properties at all. That was wrong — it read
the source text with a regex and missed schemas built through helpers.
Measured from the registry, **every** plugin has at least one property,
and ``test_plugin_config_schemas`` already guards that. The real gap was
descriptions, and it was larger than claimed: 37 plugins, not 10.

The glossary closes 129 of 150. The remaining 21 are genuinely
plugin-specific names (``dest_module``, ``check_file_size``) that belong
in their own plugin, not in a shared vocabulary. Those are held by a
ratchet rather than a promise: the count may shrink, never grow.
"""
from __future__ import annotations

import json

from orchestrator.agents import _builtin_registry, _REGISTRY  # noqa: F401
from orchestrator.agents.schema_glossary import (
    GLOSSARY,
    enrich_config_schema,
    undescribed_properties,
)
from orchestrator.dashboard_api import node_edit

# Named, not magic: this is debt with a number on it. Lower it when a
# plugin describes its own properties; never raise it.
UNDESCRIBED_BASELINE = 21


def _schema_of(role: str, kind: str) -> dict:
    getter = getattr(_REGISTRY[(role, kind)], "config_schema", None)
    return getter() if callable(getter) else {}


# ── the glossary ────────────────────────────────────────────────────


def test_a_missing_description_is_filled_from_the_glossary():
    out = enrich_config_schema(
        {"type": "object", "properties": {"timeout_s": {"type": "integer"}}}
    )
    assert out["properties"]["timeout_s"]["description"] == GLOSSARY["timeout_s"][0]


def test_the_plugins_own_description_always_wins():
    """The glossary is a floor, not an override."""
    out = enrich_config_schema(
        {
            "type": "object",
            "properties": {"timeout_s": {"type": "integer", "description": "mine"}},
        }
    )
    assert out["properties"]["timeout_s"]["description"] == "mine"


def test_infrastructure_keys_are_marked_and_others_are_not():
    out = enrich_config_schema(
        {
            "type": "object",
            "properties": {
                "endpoint": {"type": "string"},      # plumbing
                "system_prompt": {"type": "string"},  # about the job
            },
        }
    )
    assert out["properties"]["endpoint"]["x-infra"] is True
    assert "x-infra" not in out["properties"]["system_prompt"]


def test_x_infra_is_applied_even_when_the_plugin_wrote_its_own_description():
    out = enrich_config_schema(
        {"type": "object", "properties": {"model": {"description": "mine"}}}
    )
    assert out["properties"]["model"]["description"] == "mine"
    assert out["properties"]["model"]["x-infra"] is True


def test_an_unknown_property_name_is_left_exactly_as_it_was():
    spec = {"type": "string", "description": "bespoke"}
    out = enrich_config_schema({"type": "object", "properties": {"zzz": dict(spec)}})
    assert out["properties"]["zzz"] == spec


def test_the_plugins_schema_object_is_not_mutated():
    """config_schema() returns a literal in several plugins; mutating it
    would leak the change into every later call."""
    original = {"type": "object", "properties": {"timeout_s": {"type": "integer"}}}
    snapshot = json.loads(json.dumps(original))
    enrich_config_schema(original)
    assert original == snapshot


def test_malformed_schemas_pass_through_untouched():
    assert enrich_config_schema(None) is None
    assert enrich_config_schema({"type": "object"}) == {"type": "object"}
    weird = {"type": "object", "properties": {"a": "not-a-dict"}}
    assert enrich_config_schema(weird)["properties"]["a"] == "not-a-dict"


# ── the ratchet ─────────────────────────────────────────────────────


def test_undescribed_properties_do_not_grow():
    """Debt with a number on it, in the ratchet idiom.

    A failure here means a new plugin landed with undescribed config, or a
    description was removed. Fix the plugin — or, if the name is genuinely
    shared vocabulary, add it to the glossary and lower the baseline.
    """
    total = 0
    offenders: dict[str, list[str]] = {}
    for (role, kind) in sorted(_REGISTRY):
        left = undescribed_properties(_schema_of(role, kind))
        if left:
            offenders[f"{role}.{kind}"] = left
            total += len(left)
    assert total <= UNDESCRIBED_BASELINE, (
        f"undescribed config properties rose to {total} "
        f"(baseline {UNDESCRIBED_BASELINE}): {offenders}"
    )


def test_the_recurring_names_are_all_covered():
    """The eight names that accounted for 113 of the 150."""
    for name in ("timeout_s", "model", "endpoint", "max_tokens",
                 "api_key_env", "system_prompt", "binary_path", "extra_args"):
        assert name in GLOSSARY, f"{name} is shared vocabulary and must be described once"


# ── what the API serves ─────────────────────────────────────────────


def test_the_plugins_endpoint_serves_enriched_schemas():
    payload = json.loads(node_edit.list_plugins()[2])["plugins"]
    assert len(payload) == len(_REGISTRY)
    scanner = next(p for p in payload if p["kind"] == "adversarial_two_pass")
    props = scanner["config_schema"]["properties"]
    assert all(v.get("description") for v in props.values())
    assert props["endpoint"]["x-infra"] is True


def test_the_plugins_endpoint_serves_declared_outputs():
    """S2's declarations have to reach a UI to be worth anything."""
    payload = json.loads(node_edit.list_plugins()[2])["plugins"]
    picker = next(p for p in payload if p["kind"] == "work_order_picker")
    assert "slice_id" in picker["output_schema"]["properties"]
    foreach = next(p for p in payload if p["kind"] == "foreach")
    assert foreach["output_schema"] == {}


# ── x-presets: a dropdown of known values, without restricting the field ──


def test_the_agent_nodes_offer_cli_presets():
    """cli_cmd is an argv array — the least guessable field in the registry.

    ``enum`` would have restricted it to the listed options; ``x-presets``
    only fills it, so the raw editor stays available for an invocation
    nobody anticipated. Same vendor-extension convention as ``x-infra``.
    """
    for role, kind in (("implementer", "claude_cli"), ("implementer", "codex_cli")):
        presets = _schema_of(role, kind)["properties"]["cli_cmd"].get("x-presets")
        assert presets, f"{role}.{kind} has no cli_cmd presets"
        for entry in presets:
            assert isinstance(entry.get("label"), str) and entry["label"].strip()
            assert isinstance(entry.get("value"), list) and entry["value"]
            assert all(isinstance(part, str) for part in entry["value"])


def test_each_nodes_default_is_among_its_own_presets():
    """A dropdown whose current value is missing from it reads as broken."""
    for role, kind in (("implementer", "claude_cli"), ("implementer", "codex_cli")):
        field = _schema_of(role, kind)["properties"]["cli_cmd"]
        values = [entry["value"] for entry in field["x-presets"]]
        assert field["default"] in values, f"{role}.{kind} default is not offered"


def test_both_agents_can_be_pointed_at_the_other_vendor():
    """The multi-vendor claim, visible in the UI: either node's dropdown
    offers the other vendor, because the difference is the commit contract
    rather than the command."""
    claude = _schema_of("implementer", "claude_cli")["properties"]["cli_cmd"]
    codex = _schema_of("implementer", "codex_cli")["properties"]["cli_cmd"]
    assert any(v["value"][0] == "codex" for v in claude["x-presets"])
    assert any(v["value"][0] == "claude" for v in codex["x-presets"])
