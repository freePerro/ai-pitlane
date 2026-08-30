"""PromptTemplatePrimitive — emit a system prompt for a downstream implementer.

Founding pipeline pattern: prompts belong in their own node, not baked
into the implementer. A graph that fans the same slice to two LLMs can
wire a different prompt_template upstream of each implementer, tuning
each one to its model's strengths without forking the implementer plugin.

Bash analog::

    cat task.md | prompt_template_5060 | impl_5060
    cat task.md | prompt_template_3090 | impl_3090

Config:
  system_prompt : str   — the system message body. Treated verbatim.
  description   : str   — optional; appears in graph metadata only.

Output: the ``system_prompt`` string. The graph runtime, in the
implementer branch, scans upstream NodeOutputs for any of kind
``prompt_template`` and injects their output into the implementer's
``beacon_state["system_prompt"]``.
"""
from __future__ import annotations

from typing import Any

from orchestrator.agents import register


@register("primitive", "prompt_template")
class PromptTemplatePrimitive:
    """A pure-data node that emits a system-prompt string."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "system_prompt": {
                    "type": "string",
                    "description": (
                        "System message body sent to the downstream implementer's "
                        "LLM call as role=system, before the task user message."
                    ),
                },
                "description": {
                    "type": "string",
                    "default": "",
                    "description": "Free text for graph metadata; not consumed by the LLM.",
                },
            },
            "required": ["system_prompt"],
            "additionalProperties": False,
        }

    def __init__(self, system_prompt: str, description: str = "") -> None:
        if not isinstance(system_prompt, str) or not system_prompt.strip():
            raise ValueError("prompt_template: system_prompt must be a non-empty string")
        self.system_prompt = system_prompt
        self.description = description

    def run(
        self,
        inputs: dict[str, Any],
        execution_context: Any,
        config: dict[str, Any],
    ) -> str:
        # Stateless: emit the configured prompt verbatim. Future extensions
        # (templating against work-order metadata, slice-id substitution,
        # etc.) hook in here.
        return self.system_prompt
