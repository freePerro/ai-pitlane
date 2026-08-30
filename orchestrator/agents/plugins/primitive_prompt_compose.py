"""PromptComposePrimitive — protocol-aware sender.

Sits where a plain ``prompt_template`` would. Detects whether a named
protocol applies to the current work-order; if so, composes a system
prompt that constrains the LLM to that protocol's shape (e.g.,
manifest_only's ## Manifest format, omitting Create/Replace). If the
protocol does not apply, falls back to a plain ``default_system_prompt``.

Pairs with ``primitive_response_validator``: both reference the same
``protocol_id`` in their node config. The protocol itself is the link;
the nodes never speak directly. RFC-1958-style.

Output: the composed system_prompt string. ``graph_runtime`` already
knows how to inject this into a downstream implementer's beacon_state
(the same path used by ``prompt_template``).
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from orchestrator import protocols as proto_mod
from orchestrator.agents import register

logger = logging.getLogger(__name__)


_DEFAULT_BASE_PROMPT = (
    "You are an implementer in a multi-agent coding pipeline. Follow "
    "the work-order's files_in list strictly. Output only the markdown "
    "directive format the user message describes. No prose before or "
    "after. When the work-order body provides ground truth, treat it "
    "as authoritative — never invent file contents."
)


@register("primitive", "prompt_compose")
class PromptComposePrimitive:
    """Compose a system prompt that activates a protocol when it applies."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "protocol_id": {
                    "type": "string",
                    "description": (
                        "Protocol id (key in orchestrator.protocols.PROTOCOLS). "
                        "If the protocol's applies_when condition holds for the "
                        "current task_md, the system prompt activates it."
                    ),
                },
                "task_md_path": {
                    "type": "string",
                    "description": (
                        "Path to the work-order .md to inspect. May be "
                        "overridden by upstream wo_picker output."
                    ),
                },
                "base_prompt": {
                    "type": "string",
                    "description": (
                        "Base preamble used in both protocol-active and "
                        "default branches. The protocol's format_block + "
                        "rules are appended when active."
                    ),
                },
                "default_prompt": {
                    "type": "string",
                    "description": (
                        "System prompt used when the protocol does NOT "
                        "apply. Defaults to base_prompt unchanged."
                    ),
                },
            },
            "required": ["protocol_id"],
            "additionalProperties": False,
        }

    def __init__(
        self,
        protocol_id: str,
        task_md_path: str | None = None,
        base_prompt: str | None = None,
        default_prompt: str | None = None,
    ) -> None:
        if not protocol_id or not isinstance(protocol_id, str):
            raise ValueError("prompt_compose: protocol_id must be a non-empty string")
        if proto_mod.get(protocol_id) is None:
            raise ValueError(f"prompt_compose: unknown protocol_id {protocol_id!r}")
        self.protocol_id = protocol_id
        self.task_md_path = task_md_path
        self.base_prompt = (base_prompt or _DEFAULT_BASE_PROMPT).strip()
        self.default_prompt = (default_prompt or self.base_prompt).strip()

    def run(
        self,
        inputs: dict[str, Any],
        execution_context: Any,
        config: dict[str, Any],
    ) -> str:
        wo_path = self.task_md_path or _find_task_md_path(inputs)
        wo_text = ""
        if wo_path:
            try:
                wo_text = Path(wo_path).read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                logger.warning("prompt_compose could not read %s: %s", wo_path, exc)

        if not proto_mod.applies(self.protocol_id, wo_text):
            return self.default_prompt

        proto = proto_mod.get(self.protocol_id) or {}
        format_block = proto.get("format_block", "")
        rules = proto.get("rules", "")

        # Layout: base preamble → strong protocol activation header →
        # the only allowed FORMAT block → rules. Order matters — the
        # FORMAT shape the model latches onto must be the protocol's.
        parts = [
            self.base_prompt,
            "",
            "PROTOCOL: " + self.protocol_id,
            "This task uses a constrained output protocol. The ONLY "
            "allowed directive shape for the bulk of your output is "
            "shown in FORMAT below. Do NOT emit any other directive "
            "shape for files covered by the protocol.",
            "",
            "FORMAT:",
            "---",
            "task_id: <slice id>",
            "commit_subject: <one-line conventional-commit subject>",
            "---",
            "",
            format_block,
            "",
            rules,
        ]
        return "\n".join(p for p in parts if p is not None).strip()


# ── upstream input scanning ────────────────────────────────────────────


def _find_task_md_path(inputs: dict[str, Any]) -> str:
    for v in inputs.values():
        for attr in ("output", "output_data"):
            if hasattr(v, attr):
                val = getattr(v, attr)
                if isinstance(val, dict):
                    p = val.get("task_md_path")
                    if isinstance(p, str) and p.strip():
                        return p
        if isinstance(v, dict):
            p = v.get("task_md_path")
            if isinstance(p, str) and p.strip():
                return p
    return ""
