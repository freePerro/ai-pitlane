"""Tests for the prompt_template primitive and its threading into
the staging implementer's vLLM call.

The primitive itself is trivially deterministic (input → configured
string out). What matters is the wiring:
  * config validation rejects empty prompts
  * run() returns the configured prompt verbatim regardless of inputs
  * _call_vllm prepends a system message when system_prompt is provided
  * _call_vllm omits the system message when system_prompt is None
"""
from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest

from orchestrator.agents.plugins import primitive_prompt_template  # noqa: F401
from orchestrator.agents.plugins.primitive_prompt_template import (
    PromptTemplatePrimitive,
)
from orchestrator.agents.plugins import implementer_gemma_staging
from orchestrator.agents.plugins.implementer_gemma_staging import _call_vllm


def test_prompt_template_returns_configured_string() -> None:
    plugin = PromptTemplatePrimitive(system_prompt="be terse")
    out = plugin.run(inputs={}, execution_context=None, config={})
    assert out == "be terse"


def test_prompt_template_ignores_inputs_and_context() -> None:
    """Stateless: same output regardless of upstream noise."""
    plugin = PromptTemplatePrimitive(system_prompt="hello")
    out_a = plugin.run(inputs={}, execution_context=None, config={})
    out_b = plugin.run(
        inputs={"some_node": object()},
        execution_context=object(),
        config={"unused": True},
    )
    assert out_a == out_b == "hello"


def test_prompt_template_rejects_empty_prompt() -> None:
    with pytest.raises(ValueError, match="non-empty"):
        PromptTemplatePrimitive(system_prompt="")
    with pytest.raises(ValueError, match="non-empty"):
        PromptTemplatePrimitive(system_prompt="   ")


class _FakeResponse:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        return

    def json(self) -> dict[str, Any]:
        return self._payload


_VLLM_OK_PAYLOAD = {
    "choices": [{"message": {"content": "ok"}}],
}


def test_call_vllm_prepends_system_message_when_provided() -> None:
    captured: dict[str, Any] = {}

    def fake_post(url: str, json: dict[str, Any], timeout: int) -> _FakeResponse:
        captured["url"] = url
        captured["json"] = json
        return _FakeResponse(_VLLM_OK_PAYLOAD)

    with patch.object(implementer_gemma_staging.requests, "post", fake_post):
        out = _call_vllm(
            "http://x/v1/chat/completions", "model-x", "task body",
            timeout_s=5, max_tokens=10, temperature=0.0,
            system_prompt="you are terse",
        )

    assert out == "ok"
    msgs = captured["json"]["messages"]
    assert msgs == [
        {"role": "system", "content": "you are terse"},
        {"role": "user", "content": "task body"},
    ]


def test_call_vllm_omits_system_message_when_absent() -> None:
    captured: dict[str, Any] = {}

    def fake_post(url: str, json: dict[str, Any], timeout: int) -> _FakeResponse:
        captured["json"] = json
        return _FakeResponse(_VLLM_OK_PAYLOAD)

    with patch.object(implementer_gemma_staging.requests, "post", fake_post):
        _call_vllm(
            "http://x/v1/chat/completions", "model-x", "task body",
            timeout_s=5, max_tokens=10, temperature=0.0,
        )

    msgs = captured["json"]["messages"]
    assert msgs == [{"role": "user", "content": "task body"}]


def test_call_vllm_omits_system_message_for_empty_string() -> None:
    """Empty system_prompt is treated as 'no override' — same as None.
    Prevents accidental empty-system messages from blank graph config."""
    captured: dict[str, Any] = {}

    def fake_post(url: str, json: dict[str, Any], timeout: int) -> _FakeResponse:
        captured["json"] = json
        return _FakeResponse(_VLLM_OK_PAYLOAD)

    with patch.object(implementer_gemma_staging.requests, "post", fake_post):
        _call_vllm(
            "http://x/v1/chat/completions", "model-x", "task body",
            timeout_s=5, max_tokens=10, temperature=0.0,
            system_prompt="",
        )

    msgs = captured["json"]["messages"]
    assert msgs == [{"role": "user", "content": "task body"}]
