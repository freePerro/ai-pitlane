"""ErrorSummaryPrimitive — visibility node.

Reads every upstream node's output, classifies each into success /
failure / skipped, identifies cascade failures (downstream errors that
reduce to a single root cause), and emits a single human-readable
markdown report. Sits at the end of a graph as a "what happened" report.

Without this, diagnosing a failure requires reading 5+ separate node
outputs from get_run; with it, one paragraph at the end says what went
wrong and why.

Output (dict): {
    "ok": bool,
    "summary_path": str | "",
    "summary_text": str,
    "total_nodes": int,
    "successes": int,
    "failures": int,
    "skipped": int,
    "root_causes": [str, ...],
    "cascade_count": int,
}
"""
from __future__ import annotations

import logging
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from orchestrator.agents import register

logger = logging.getLogger(__name__)


@register("primitive", "error_summary")
class ErrorSummaryPrimitive:
    """Aggregate upstream node outputs into a human-readable report."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "output_path": {
                    "type": "string",
                    "description": (
                        "Where to write the markdown summary. If unset, "
                        "the summary is returned in output but not written."
                    ),
                },
                "title": {
                    "type": "string",
                    "default": "Run summary",
                },
                "include_successes": {
                    "type": "boolean",
                    "default": True,
                    "description": "If false, only failures appear in the report.",
                },
            },
            "additionalProperties": False,
        }

    def __init__(
        self,
        output_path: str | None = None,
        title: str = "Run summary",
        include_successes: bool = True,
    ) -> None:
        self.output_path = Path(output_path) if output_path else None
        self.title = title
        self.include_successes = bool(include_successes)

    def run(
        self,
        inputs: dict[str, Any],
        execution_context: Any,
        config: dict[str, Any],
    ) -> dict[str, Any]:
        summaries: list[_NodeSummary] = []
        for node_id, value in inputs.items():
            payload = _coerce_to_dict(_unwrap(value))
            summaries.append(_classify(node_id, payload, value))

        # Sort: failures first (in input order), then skipped, then successes.
        ordered = (
            [s for s in summaries if s.kind == "failure"]
            + [s for s in summaries if s.kind == "skipped"]
            + [s for s in summaries if s.kind == "success"]
        )

        # Cascade detection: if a downstream failure's reason references an
        # upstream node id, mark it as cascading. Heuristic but useful.
        node_ids = {s.node_id for s in summaries}
        for s in ordered:
            if s.kind != "failure":
                continue
            for upstream_id in node_ids:
                if upstream_id == s.node_id:
                    continue
                if upstream_id in (s.reason or ""):
                    s.cascade_of = upstream_id
                    break

        root_causes = [
            s.node_id for s in ordered
            if s.kind == "failure" and s.cascade_of is None
        ]
        cascade_count = sum(1 for s in ordered if s.cascade_of is not None)

        text = _render(
            ordered,
            title=self.title,
            include_successes=self.include_successes,
            root_causes=root_causes,
        )

        summary_path_str = ""
        if self.output_path is not None:
            try:
                self.output_path.parent.mkdir(parents=True, exist_ok=True)
                self.output_path.write_text(text, encoding="utf-8")
                summary_path_str = str(self.output_path)
            except OSError as exc:
                logger.warning("error_summary could not write %s: %s", self.output_path, exc)

        return {
            "ok": True,
            "summary_path": summary_path_str,
            "summary_text": text,
            "total_nodes": len(summaries),
            "successes": sum(1 for s in ordered if s.kind == "success"),
            "failures": sum(1 for s in ordered if s.kind == "failure"),
            "skipped": sum(1 for s in ordered if s.kind == "skipped"),
            "root_causes": root_causes,
            "cascade_count": cascade_count,
        }


# ── classification ──────────────────────────────────────────────────────


class _NodeSummary:
    __slots__ = (
        "node_id",
        "kind",       # "success" | "failure" | "skipped"
        "reason",     # one-line description
        "detail",     # optional longer detail
        "cascade_of", # node_id this failure echoes from, if any
    )

    def __init__(
        self,
        node_id: str,
        kind: str,
        reason: str = "",
        detail: str = "",
        cascade_of: str | None = None,
    ) -> None:
        self.node_id = node_id
        self.kind = kind
        self.reason = reason
        self.detail = detail
        self.cascade_of = cascade_of


def _unwrap(value: Any) -> Any:
    """Pull the most descriptive payload from a NodeOutput-shaped value."""
    if hasattr(value, "output_data"):
        d = getattr(value, "output_data")
        if d is not None:
            return d
    if hasattr(value, "output"):
        return getattr(value, "output")
    return value


def _coerce_to_dict(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if isinstance(value, dict):
        return value
    if is_dataclass(value) and not isinstance(value, type):
        try:
            return asdict(value)
        except TypeError:
            return None
    return None


def _classify(
    node_id: str, payload: dict[str, Any] | None, raw: Any
) -> _NodeSummary:
    """Decide success / failure / skipped from a node's output payload."""
    if not payload:
        # Non-dict payload — probably a string from a primitive like
        # prompt_template or prompt_compose. Treat as success-by-default
        # unless the raw is None.
        if raw is None:
            return _NodeSummary(node_id, "skipped", "no output")
        text = str(raw)
        if len(text) > 80:
            text = text[:77] + "..."
        return _NodeSummary(node_id, "success", "(no payload dict)", text)

    # 1. Explicit verdict (reviewers, validator, contract_guard, consensus)
    verdict = payload.get("verdict")
    if isinstance(verdict, str):
        if verdict == "blocked":
            return _NodeSummary(
                node_id, "failure",
                _trim_reason(payload.get("reason", "blocked")),
                _format_errors(payload.get("errors")),
            )
        if verdict == "redo":
            return _NodeSummary(
                node_id, "failure",
                "redo: " + _trim_reason(payload.get("reason", "")),
            )
        if verdict == "accept":
            return _NodeSummary(
                node_id, "success",
                _trim_reason(payload.get("reason", "accepted")),
            )

    # 2. Explicit error / scanner_error
    err = payload.get("error") or payload.get("scanner_error")
    if isinstance(err, str) and err.strip():
        return _NodeSummary(node_id, "failure", _trim_reason(err))

    # 3. Skipped-shape (checked BEFORE success, since gracefully-no-op
    # nodes typically set success=True alongside skipped_reason).
    if payload.get("skipped_reason"):
        return _NodeSummary(node_id, "skipped", str(payload["skipped_reason"]))

    # 4. ImplementerResult-like (success bool)
    if "success" in payload:
        if payload["success"] is True:
            ft = payload.get("files_touched") or []
            n = len(ft) if isinstance(ft, list) else 0
            return _NodeSummary(node_id, "success", f"{n} file(s) staged")
        return _NodeSummary(node_id, "failure", _trim_reason(str(payload.get("error", "implementer failed"))))

    # 5. Findings-shape (scan_helpers, smart_grep)
    if "findings" in payload:
        findings = payload.get("findings")
        n = len(findings) if isinstance(findings, list) else 0
        return _NodeSummary(node_id, "success", f"{n} finding(s)")

    # 6. inject_context-shape
    if "findings_injected" in payload:
        n = int(payload.get("findings_injected") or 0)
        return _NodeSummary(node_id, "success", f"{n} finding(s) injected")

    # 7. Catch-all: ok=true means success
    if payload.get("ok") is True:
        return _NodeSummary(node_id, "success", "ok")
    if payload.get("ok") is False:
        return _NodeSummary(node_id, "failure", "ok=false")

    return _NodeSummary(node_id, "skipped", "no recognizable shape")


def _trim_reason(text: str, limit: int = 200) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."


def _format_errors(errors: Any) -> str:
    if not errors:
        return ""
    if isinstance(errors, list):
        return "; ".join(str(e) for e in errors)
    return str(errors)


# ── rendering ───────────────────────────────────────────────────────────


def _render(
    summaries: list[_NodeSummary],
    *,
    title: str,
    include_successes: bool,
    root_causes: list[str],
) -> str:
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    failures = [s for s in summaries if s.kind == "failure"]
    skipped = [s for s in summaries if s.kind == "skipped"]
    successes = [s for s in summaries if s.kind == "success"]

    # Top-level status line
    if not failures:
        status = "✅ all checks passed"
    elif root_causes:
        status = (
            f"❌ {len(failures)} failure(s); "
            f"{len(root_causes)} root cause(s): "
            + ", ".join(root_causes)
        )
    else:
        status = f"❌ {len(failures)} failure(s) (no clear root cause)"

    lines: list[str] = [
        f"# {title}",
        "",
        f"_Generated {now}_",
        "",
        f"**Status:** {status}",
        "",
        f"- Total nodes: {len(summaries)}",
        f"- Successes: {len(successes)}",
        f"- Failures: {len(failures)}",
        f"- Skipped: {len(skipped)}",
        "",
    ]

    if failures:
        lines.append("## Failures")
        lines.append("")
        for s in failures:
            tag = "(root)" if s.cascade_of is None else f"(cascade of `{s.cascade_of}`)"
            lines.append(f"- **`{s.node_id}`** {tag} — {s.reason}")
            if s.detail:
                lines.append(f"    - detail: {s.detail}")
        lines.append("")

    if skipped:
        lines.append("## Skipped")
        lines.append("")
        for s in skipped:
            lines.append(f"- `{s.node_id}` — {s.reason}")
        lines.append("")

    if include_successes and successes:
        lines.append("## Successes")
        lines.append("")
        for s in successes:
            lines.append(f"- `{s.node_id}` — {s.reason}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"
