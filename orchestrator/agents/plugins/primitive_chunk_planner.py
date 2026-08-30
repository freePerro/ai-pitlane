"""Primitive that groups an upstream FindingsReport's findings into
N chunks and emits a ForEachBatch ready for downstream foreach
dispatch. Designed to follow scanner_python_helpers in a contract-
guarded-refactor graph: scanner emits one Finding per helper; planner
chunks them into work-order-sized batches; foreach dispatches each
batch to an implementer with the helpers' verbatim source embedded
in the synthetic work-order body.

Two grouping modes:
- ``by_count``: each chunk gets up to ``items_per_chunk`` findings.
- ``by_chars``: each chunk's combined source ``Finding.fix`` totals stay
  under ``chars_per_chunk`` (token-budget-aware grouping).
"""
from __future__ import annotations

import json
from typing import Any

from orchestrator.agents import register
from orchestrator.agents.protocols import (
    ExecutionContext,
    Finding,
    FindingsReport,
    ForEachBatch,
    ForEachItem,
)


@register("primitive", "chunk_planner")
class ChunkPlannerPrimitive:
    """Group a FindingsReport's findings into batches and emit a
    ForEachBatch."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "mode": {
                    "type": "string",
                    "enum": ["by_count", "by_chars"],
                    "default": "by_chars",
                },
                "items_per_chunk": {
                    "type": "integer",
                    "default": 8,
                    "minimum": 1,
                    "description": "Max findings per chunk (used when mode=by_count).",
                },
                "chars_per_chunk": {
                    "type": "integer",
                    "default": 6000,
                    "minimum": 200,
                    "description": "Max combined source chars per chunk (used when mode=by_chars). 6000 chars ~= 1500 tokens.",
                },
                "item_key": {
                    "type": "string",
                    "default": "helper_chunk",
                    "description": "Logical key the runtime exposes to downstream nodes for each item.",
                },
            },
            "additionalProperties": False,
        }

    def run(
        self,
        inputs: dict[str, Any],
        execution_context: ExecutionContext,
        config: dict,
    ) -> ForEachBatch:
        mode = str(config.get("mode", "by_chars"))
        items_per_chunk = int(config.get("items_per_chunk", 8))
        chars_per_chunk = int(config.get("chars_per_chunk", 6000))
        item_key = str(config.get("item_key", "helper_chunk"))

        findings = _collect_findings(inputs)
        if not findings:
            return ForEachBatch(
                items=[],
                source="chunk_planner",
                item_key=item_key,
                metadata={"reason": "no findings on any upstream input"},
            )

        if mode == "by_count":
            groups = _group_by_count(findings, items_per_chunk)
        else:
            groups = _group_by_chars(findings, chars_per_chunk)

        items: list[ForEachItem] = []
        for idx, group in enumerate(groups):
            members = [_finding_to_dict(f) for f in group]
            label = f"chunk_{idx + 1}_of_{len(groups)}_({len(members)}_items)"
            items.append(
                ForEachItem(
                    index=idx,
                    value={
                        "members": members,
                        "chunk_index": idx,
                        "chunk_count": len(groups),
                    },
                    label=label,
                    metadata={
                        "char_total": sum(len(m.get("source") or "") for m in members),
                        "item_count": len(members),
                    },
                )
            )

        return ForEachBatch(
            items=items,
            source="chunk_planner",
            item_key=item_key,
            metadata={
                "mode": mode,
                "total_findings": len(findings),
                "chunk_count": len(items),
            },
        )


def _collect_findings(inputs: dict[str, Any]) -> list[Finding]:
    """Pull Finding objects from any upstream node whose output is a
    FindingsReport. Multiple upstream scanners are concatenated."""
    out: list[Finding] = []
    for upstream in inputs.values():
        candidate = getattr(upstream, "output", upstream)
        if isinstance(candidate, FindingsReport):
            out.extend(candidate.findings)
    return out


def _group_by_count(findings: list[Finding], n: int) -> list[list[Finding]]:
    return [findings[i : i + n] for i in range(0, len(findings), n)]


def _group_by_chars(findings: list[Finding], cap: int) -> list[list[Finding]]:
    groups: list[list[Finding]] = []
    current: list[Finding] = []
    running = 0
    for f in findings:
        size = len(f.fix or "")
        if current and running + size > cap:
            groups.append(current)
            current = []
            running = 0
        current.append(f)
        running += size
    if current:
        groups.append(current)
    return groups


def _finding_to_dict(f: Finding) -> dict[str, Any]:
    """Flatten a Finding into the shape downstream nodes consume.
    Pulls structured metadata out of Finding.description (encoded by
    scanner_python_helpers as JSON)."""
    meta: dict[str, Any] = {}
    desc = f.description or ""
    if desc.startswith("{") and desc.endswith("}"):
        try:
            parsed = json.loads(desc)
            if isinstance(parsed, dict):
                meta = parsed
        except json.JSONDecodeError:
            pass
    return {
        "name": meta.get("name") or "",
        "kind": meta.get("kind") or "",
        "references": meta.get("references") or [],
        "source": f.fix or "",
        "file": f.file,
        "line": f.line,
    }
