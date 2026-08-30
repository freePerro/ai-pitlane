"""ToImplementerResultPrimitive — adapt an apply_*-shaped dict to ImplementerResult.

Founding pipeline pattern: deferred-protocol implementers (e.g. gemma_staging
running redirect_only) produce an audit tape with no staged files; a
downstream apply_* primitive (apply_redirect, apply_manifest, ...) materializes
the staged output and returns a dict ``{success, files_touched, error}``.
Reviewer gates (diff_consensus, contract_guard) collect upstream
``ImplementerResult`` instances to compare. Without an adapter, the dict-shaped
output is filtered out and the gates see nothing.

This primitive sits between an apply_* node and a reviewer gate, translating
the dict into ``ImplementerResult`` so the gate's existing collection logic
applies unchanged. No engine touches, no gate edits.

Bash analog::

    apply_redirect | to_implementer_result | gate_consensus
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from orchestrator.agents import register
from orchestrator.agents.protocols import ImplementerResult


@register("primitive", "to_implementer_result")
class ToImplementerResultPrimitive:
    """Adapter: dict (success, files_touched, error) → ImplementerResult."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "description": {
                    "type": "string",
                    "default": "",
                    "description": "Free text for graph metadata; not consumed at runtime.",
                },
            },
            "additionalProperties": False,
        }

    def __init__(self, description: str = "") -> None:
        self.description = description

    def run(
        self,
        inputs: dict[str, Any],
        execution_context: Any,
        config: dict[str, Any],
    ) -> ImplementerResult:
        for upstream in inputs.values():
            output = getattr(upstream, "output", None)
            if isinstance(output, dict) and "success" in output and "files_touched" in output:
                files = [Path(str(f)) for f in (output.get("files_touched") or [])]
                return ImplementerResult(
                    success=bool(output.get("success")),
                    commit_sha=output.get("commit_sha"),
                    error=output.get("error"),
                    files_touched=files,
                )
        return ImplementerResult(
            success=False,
            error="to_implementer_result: no upstream output with success+files_touched found",
        )
