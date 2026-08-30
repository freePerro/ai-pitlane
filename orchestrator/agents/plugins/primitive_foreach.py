"""DAG-safe foreach graph primitives.

These nodes do not create graph cycles. A foreach source emits a finite
``ForEachBatch``; the runtime fans downstream nodes out over that batch and
stores a ``ForEachResultBatch`` for the fan-in side.
"""
from __future__ import annotations

import fnmatch
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any

from orchestrator.agents import register
from orchestrator.agents.protocols import (
    ExecutionContext,
    Finding,
    FindingsReport,
    ForEachBatch,
    ForEachItem,
    ForEachItemResult,
    ForEachResultBatch,
)


def _as_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    return {"value": value}


def _get_attr_or_key(value: Any, key: str) -> Any:
    if isinstance(value, dict):
        return value.get(key)
    return getattr(value, key, None)


@register("primitive", "foreach")
class ForEachPrimitive:
    """Build a finite batch of items for a downstream DAG segment."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "item_source": {
                    "type": "string",
                    "enum": ["config_items", "scan_target_files", "upstream_list", "newline_text"],
                    "default": "config_items",
                    "description": "Where the foreach item list comes from",
                },
                "items": {
                    "type": "array",
                    "default": [],
                    "description": "Static items. Strings become path-like items; objects can set scan_mode/scan_path/label/metadata.",
                },
                "text": {
                    "type": "string",
                    "format": "textarea",
                    "default": "",
                    "description": "Newline-delimited items when item_source=newline_text",
                },
                "upstream_field": {
                    "type": "string",
                    "default": "items",
                    "description": "Field to read from upstream output when item_source=upstream_list",
                },
                "glob": {
                    "type": "string",
                    "default": "**/*",
                    "description": "Glob used with scan_target_files",
                },
                "extensions": {
                    "type": "array",
                    "default": [],
                    "description": "Optional file extensions to include, e.g. ['py','js']",
                },
                "exclude": {
                    "type": "array",
                    "default": [".git/**", ".venv/**", "node_modules/**", "__pycache__/**"],
                    "description": "Glob patterns skipped for scan_target_files",
                },
                "recursive": {
                    "type": "boolean",
                    "default": True,
                    "description": "Recurse directories when expanding scan targets",
                },
                "max_items": {
                    "type": "integer",
                    "default": 50,
                    "description": "Safety cap for generated items",
                },
                "fail_empty": {
                    "type": "boolean",
                    "default": False,
                    "description": "Raise if no items are generated",
                },
                "item_key": {
                    "type": "string",
                    "default": "item",
                    "description": "Metadata key downstream nodes can read",
                },
                "label": {
                    "type": "string",
                    "default": "For each",
                    "description": "Human label for this batch",
                },
            },
            "additionalProperties": False,
        }

    def __init__(
        self,
        item_source: str = "config_items",
        items: list[Any] | None = None,
        text: str = "",
        upstream_field: str = "items",
        glob: str = "**/*",
        extensions: list[str] | None = None,
        exclude: list[str] | None = None,
        recursive: bool = True,
        max_items: int = 50,
        fail_empty: bool = False,
        item_key: str = "item",
        label: str = "For each",
    ) -> None:
        self.item_source = item_source or "config_items"
        self.items = list(items or [])
        self.text = text or ""
        self.upstream_field = upstream_field or "items"
        self.glob = glob or "**/*"
        self.extensions = list(extensions or [])
        self.exclude = list(exclude or [".git/**", ".venv/**", "node_modules/**", "__pycache__/**"])
        self.recursive = bool(recursive)
        self.max_items = max(1, int(max_items or 50))
        self.fail_empty = bool(fail_empty)
        self.item_key = item_key or "item"
        self.label = label or "For each"

    def run(
        self,
        *,
        inputs: dict[str, Any],
        execution_context: ExecutionContext,
        config: dict[str, Any],
    ) -> ForEachBatch:
        if self.item_source == "scan_target_files":
            raw_items = self._items_from_scan_target(inputs, execution_context)
        elif self.item_source == "upstream_list":
            raw_items = self._items_from_upstream_list(inputs)
        elif self.item_source == "newline_text":
            raw_items = [line.strip() for line in self.text.splitlines() if line.strip()]
        else:
            raw_items = self.items

        items = [
            self._coerce_item(raw, idx)
            for idx, raw in enumerate(raw_items[: self.max_items])
        ]
        if self.fail_empty and not items:
            raise ValueError("foreach generated zero items")
        return ForEachBatch(
            items=items,
            source=self.item_source,
            item_key=self.item_key,
            metadata={
                "label": self.label,
                "generated": len(items),
                "max_items": self.max_items,
                "truncated": len(raw_items) > len(items),
            },
        )

    def _items_from_upstream_list(self, inputs: dict[str, Any]) -> list[Any]:
        for upstream in inputs.values():
            output = getattr(upstream, "output", None)
            value = _get_attr_or_key(output, self.upstream_field)
            if isinstance(value, list):
                return value
            if isinstance(value, tuple):
                return list(value)
        return []

    def _items_from_scan_target(
        self,
        inputs: dict[str, Any],
        execution_context: ExecutionContext,
    ) -> list[Any]:
        target = None
        for upstream in inputs.values():
            output = getattr(upstream, "output", None)
            if hasattr(output, "scan_mode") and hasattr(output, "scan_path"):
                target = output
                break
        base = execution_context.get_scan_base()
        scan_path = Path(str(getattr(target, "scan_path", ".") if target else "."))
        scan_mode = str(getattr(target, "scan_mode", "repo") if target else "repo")
        root = scan_path if scan_path.is_absolute() else base / scan_path
        candidates: list[Path] = []
        if scan_mode == "file":
            candidates = [root]
        elif scan_mode == "glob":
            candidates = sorted(base.glob(str(scan_path)))
        else:
            pattern = self.glob if self.recursive else "*"
            candidates = sorted(root.glob(pattern)) if root.exists() else []

        suffixes = {
            ext.lower() if str(ext).startswith(".") else f".{str(ext).lower()}"
            for ext in self.extensions
        }
        out: list[dict[str, Any]] = []
        for path in candidates:
            if not path.is_file():
                continue
            try:
                rel = path.relative_to(base)
            except ValueError:
                rel = path
            rel_s = str(rel)
            if suffixes and path.suffix.lower() not in suffixes:
                continue
            if any(fnmatch.fnmatch(rel_s, pat) for pat in self.exclude):
                continue
            out.append({
                "value": rel_s,
                "label": rel_s,
                "scan_mode": "file",
                "scan_path": rel_s,
                "metadata": {"absolute_path": str(path)},
            })
        return out

    def _coerce_item(self, raw: Any, index: int) -> ForEachItem:
        data = _as_dict(raw)
        value = data.get("value", raw)
        scan_path = data.get("scan_path")
        if scan_path is None and isinstance(value, (str, Path)):
            scan_path = str(value)
        label = str(data.get("label") or scan_path or value or f"item-{index}")
        raw_metadata = data.get("metadata")
        metadata: dict[str, Any] = {
            str(k): v for k, v in raw_metadata.items()
        } if isinstance(raw_metadata, dict) else {}
        return ForEachItem(
            index=index,
            value=value,
            label=label,
            scan_mode=data.get("scan_mode") or ("file" if scan_path else None),
            scan_path=str(scan_path) if scan_path is not None else None,
            metadata=metadata,
        )


@register("primitive", "foreach_collect")
class ForEachCollectPrimitive:
    """Collect or reshape foreach results at the fan-in point."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "collect_as": {
                    "type": "string",
                    "enum": ["batch", "findings_report", "summary"],
                    "default": "batch",
                    "description": "Output shape to emit",
                },
                "include_errors": {
                    "type": "boolean",
                    "default": True,
                    "description": "Carry foreach item errors into summaries/reports",
                },
                "scanner_kind": {
                    "type": "string",
                    "default": "foreach_collect",
                    "description": "scanner_kind when collect_as=findings_report",
                },
            },
            "additionalProperties": False,
        }

    def __init__(
        self,
        collect_as: str = "batch",
        include_errors: bool = True,
        scanner_kind: str = "foreach_collect",
    ) -> None:
        self.collect_as = collect_as or "batch"
        self.include_errors = bool(include_errors)
        self.scanner_kind = scanner_kind or "foreach_collect"

    def run(
        self,
        *,
        inputs: dict[str, Any],
        execution_context: ExecutionContext,
        config: dict[str, Any],
    ) -> Any:
        batches = [
            upstream.output for upstream in inputs.values()
            if isinstance(getattr(upstream, "output", None), ForEachResultBatch)
        ]
        if self.collect_as == "findings_report":
            return self._as_findings_report(batches)
        if self.collect_as == "summary":
            return self._as_summary(batches)
        results: list[ForEachItemResult] = []
        for batch in batches:
            results.extend(batch.results)
        return ForEachResultBatch(
            node_id="foreach_collect",
            source_batch=",".join(b.source_batch for b in batches if b.source_batch),
            results=results,
            metadata=self._as_summary(batches),
        )

    def _as_summary(self, batches: list[ForEachResultBatch]) -> dict[str, Any]:
        results = [r for batch in batches for r in batch.results]
        errors = [r for r in results if r.error]
        return {
            "batches": len(batches),
            "items": len(results),
            "successes": len(results) - len(errors),
            "errors": len(errors),
            "error_items": [
                {"index": r.item.index, "label": r.item.label, "error": r.error}
                for r in errors
            ] if self.include_errors else [],
        }

    def _as_findings_report(self, batches: list[ForEachResultBatch]) -> FindingsReport:
        findings: list[Finding] = []
        pass_counts = {"foreach_items": 0, "foreach_errors": 0}
        for batch in batches:
            for result in batch.results:
                pass_counts["foreach_items"] += 1
                if isinstance(result.output, FindingsReport):
                    findings.extend(result.output.findings)
                    continue
                if result.error and self.include_errors:
                    pass_counts["foreach_errors"] += 1
                    findings.append(Finding(
                        severity="medium",
                        category="Foreach item error",
                        description=f"{result.item.label}: {result.error}",
                        fix="Open the run detail for the failed foreach item and adjust the target, node config, or upstream input.",
                        file=result.item.scan_path or "",
                        source=self.scanner_kind,
                    ))
        return FindingsReport(
            findings=findings,
            scanner_kind=self.scanner_kind,
            scope_description=f"foreach collect over {pass_counts['foreach_items']} item(s)",
            pass_counts=pass_counts,
        )
