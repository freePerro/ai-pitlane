"""PO-11 S2 — every registered plugin returns a usable config schema.

Pragmatic checks (we don't pull in jsonschema — zero-dep discipline):
  - returns a dict
  - top-level 'type' == 'object'
  - 'properties' is a dict
  - optional '$widget' key is a string ending in '.widget.js'
  - if additionalProperties is present it's a bool
Plugins that don't override the ABC default inherit the permissive shape.
"""
from __future__ import annotations

import pytest

# Side-effect imports register the plugins into the agent registry.
from orchestrator.agents import (  # noqa: F401
    _REGISTRY,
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


def _valid_schema(schema) -> tuple[bool, str]:
    if not isinstance(schema, dict):
        return False, f"not a dict: {type(schema).__name__}"
    if schema.get("type") != "object":
        return False, f"top-level type must be 'object', got {schema.get('type')!r}"
    props = schema.get("properties")
    if not isinstance(props, dict):
        return False, f"properties must be a dict, got {type(props).__name__}"
    if "additionalProperties" in schema and not isinstance(
        schema["additionalProperties"], bool,
    ):
        return False, "additionalProperties must be a bool when present"
    widget = schema.get("$widget")
    if widget is not None:
        if not isinstance(widget, str) or not widget.endswith(".widget.js"):
            return False, f"$widget must be a '*.widget.js' string, got {widget!r}"
    return True, ""


@pytest.mark.parametrize(
    "role_kind",
    sorted(_REGISTRY.keys()),
    ids=lambda rk: f"{rk[0]}.{rk[1]}",
)
def test_every_plugin_returns_valid_config_schema(role_kind):
    role, kind = role_kind
    cls = _REGISTRY[role_kind]
    schema = cls.config_schema()
    ok, why = _valid_schema(schema)
    assert ok, f"{role}.{kind}: {why}"


def test_router_rule_based_advertises_widget():
    from orchestrator.agents.router_rule_based import RuleBasedRouter
    schema = RuleBasedRouter.config_schema()
    assert schema.get("$widget") == "router_rule_based.widget.js"
    # Still a valid schema that auto-form can fall back to
    assert "rules" in schema["properties"]
    assert "default_target" in schema["properties"]


def test_litellm_enforcer_schema_has_cap_and_mode():
    from orchestrator.agents.plugins.budget_enforcer_litellm import (
        LiteLLMBudgetEnforcer,
    )
    schema = LiteLLMBudgetEnforcer.config_schema()
    props = schema["properties"]
    assert props["daily_usd_cap"]["type"] == "number"
    assert set(props["mode"]["enum"]) == {"hard", "soft"}


def test_protocol_abc_default_is_permissive():
    """The protocol ABC default remains permissive for future plugins."""
    from orchestrator.agents.protocols import Scanner

    class _ProbeScanner(Scanner):
        def scan(self, scope):  # pragma: no cover - behavior not under test
            raise NotImplementedError

    schema = _ProbeScanner.config_schema()
    assert schema["type"] == "object"
    assert schema["properties"] == {}
    assert schema["additionalProperties"] is True


@pytest.mark.parametrize(
    "role_kind",
    sorted(_REGISTRY.keys()),
    ids=lambda rk: f"{rk[0]}.{rk[1]}",
)
def test_every_registered_plugin_has_at_least_one_config_field(role_kind):
    cls = _REGISTRY[role_kind]
    schema = cls.config_schema()
    props = schema.get("properties", {})
    assert isinstance(props, dict)
    assert len(props) >= 1


def test_claude_cli_schema_exposes_prompt_template():
    from orchestrator.agents.implementer_claude_cli import ClaudeCliImplementer

    schema = ClaudeCliImplementer.config_schema()
    props = schema["properties"]
    assert "prompt_template" in props
    assert props["prompt_template"]["type"] == "string"
    assert props["prompt_template"]["format"] == "textarea"


def test_local_ai_reviewer_schema_exposes_review_protocol():
    from orchestrator.agents.reviewer_local_ai import LocalAIReviewer

    schema = LocalAIReviewer.config_schema()
    props = schema["properties"]
    assert "review_protocol" in props
    assert props["review_protocol"]["type"] == "string"
    assert props["review_protocol"]["format"] == "textarea"
