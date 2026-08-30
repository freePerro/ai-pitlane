"""InjectContextPrimitive — splice a smart_grep findings block into a work-order.

Sits between an upstream `smart_grep` scanner and a downstream implementer.
For each Finding (file + line range), reads the named lines from the source
and writes a single ``## context_window`` markdown block into the
work-order .md file. The implementer that reads the work-order body next
sees concrete ground-truth lines instead of a vague reference.

This is the primitive that lets the input-filter slice (smart_grep) be
load-bearing in the contract-guarded refactor circuit. Without it the
findings sit in graph state and never reach the implementer's prompt.

Idempotent: if a ``## context_window`` block already exists in the
work-order, it is replaced. The block is inserted before the
``## Worker status updates`` heading if present, else appended.

Inputs (consumed from upstream NodeOutputs):
  - a FindingsReport (typically from a `scanner: smart_grep` node).
  - a work_order_picker payload that names ``task_md_path`` (the .md to edit).

Output (dict): {
    "ok": bool,
    "task_md_path": str,
    "findings_injected": int,
    "block_chars": int,
    "skipped_reason": str | "",
}
"""
from __future__ import annotations

import logging
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any

from orchestrator.agents import register

logger = logging.getLogger(__name__)

_BLOCK_BEGIN = "<!-- BEGIN smart_grep context_window -->"
_BLOCK_END = "<!-- END smart_grep context_window -->"
_HEADING = "## Ground truth — context_window (verbatim source to copy into files_in)"
_INSERT_BEFORE = "## Worker status updates"


@register("primitive", "inject_context")
class InjectContextPrimitive:
    """Splice findings as a ground-truth code block into a work-order .md."""

    @classmethod
    def output_schema(cls) -> dict:
        """Declared outputs (ERG-1 S2). Passes ``task_md_path`` through so
        downstream nodes stay filled after the context injection step."""
        return {
            "type": "object",
            "properties": {
                "ok": {"type": "boolean"},
                "task_md_path": {
                    "type": "string",
                    "description": "Path to the work-order this enriched.",
                },
                "findings_injected": {"type": "integer"},
                "block_chars": {"type": "integer"},
            },
        }

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "task_md_path": {
                    "type": "string",
                    "description": (
                        "Override path to the work-order .md. If unset, "
                        "the value is read from upstream wo_picker output."
                    ),
                },
                "max_lines_per_finding": {
                    "type": "integer",
                    "default": 200,
                    "description": "Hard cap on lines emitted per finding.",
                },
                "max_total_chars": {
                    "type": "integer",
                    "default": 60_000,
                    "description": "Hard cap on the whole context block.",
                },
                "source_root": {
                    "type": "string",
                    "description": (
                        "Optional directory to resolve relative finding paths "
                        "against. Default: the work-order's parent directory."
                    ),
                },
            },
            "additionalProperties": False,
        }

    def __init__(
        self,
        task_md_path: str | None = None,
        max_lines_per_finding: int = 200,
        max_total_chars: int = 60_000,
        source_root: str | None = None,
    ) -> None:
        self.task_md_path = task_md_path
        self.max_lines_per_finding = max(1, int(max_lines_per_finding))
        self.max_total_chars = max(1, int(max_total_chars))
        self.source_root = source_root

    def run(
        self,
        inputs: dict[str, Any],
        execution_context: Any,
        config: dict[str, Any],
    ) -> dict[str, Any]:
        wo_path_str = self.task_md_path or _find_task_md_path(inputs)
        if not wo_path_str:
            return {
                "ok": False,
                "task_md_path": "",
                "findings_injected": 0,
                "block_chars": 0,
                "skipped_reason": "no task_md_path in config or upstream inputs",
            }

        wo_path = Path(wo_path_str)
        if not wo_path.exists():
            return {
                "ok": False,
                "task_md_path": str(wo_path),
                "findings_injected": 0,
                "block_chars": 0,
                "skipped_reason": f"work-order not found: {wo_path}",
            }

        findings = _collect_findings(inputs)
        if not findings:
            new_text, replaced = _strip_existing_block(wo_path.read_text(encoding="utf-8"))
            if replaced:
                wo_path.write_text(new_text, encoding="utf-8")
            return {
                "ok": True,
                "task_md_path": str(wo_path),
                "findings_injected": 0,
                "block_chars": 0,
                "skipped_reason": "no findings",
            }

        source_root = Path(self.source_root) if self.source_root else wo_path.parent
        block, used = _render_block(
            findings,
            source_root=source_root,
            max_lines_per_finding=self.max_lines_per_finding,
            max_total_chars=self.max_total_chars,
        )
        new_text = _splice_block(wo_path.read_text(encoding="utf-8"), block)
        wo_path.write_text(new_text, encoding="utf-8")

        return {
            "ok": True,
            "task_md_path": str(wo_path),
            "findings_injected": used,
            "block_chars": len(block),
            "skipped_reason": "",
        }


# ── input scanning ────────────────────────────────────────────────────────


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


def _iter_outputs(inputs: dict[str, Any]):
    for v in inputs.values():
        yield v
        for attr in ("output", "output_data"):
            if hasattr(v, attr):
                yield getattr(v, attr)


def _find_task_md_path(inputs: dict[str, Any]) -> str:
    for v in _iter_outputs(inputs):
        d = _coerce_to_dict(v)
        if d and isinstance(d.get("task_md_path"), str) and d["task_md_path"].strip():
            return d["task_md_path"]
    return ""


def _collect_findings(inputs: dict[str, Any]) -> list[dict[str, Any]]:
    """Pull every finding-shaped dict from any upstream FindingsReport.

    Handles the dataclass form (FindingsReport with .findings list of
    Finding dataclasses) and the dict form (already serialized)."""
    out: list[dict[str, Any]] = []
    for v in _iter_outputs(inputs):
        d = _coerce_to_dict(v)
        if not d:
            continue
        if "findings" in d and isinstance(d["findings"], list):
            for item in d["findings"]:
                item_d = _coerce_to_dict(item) if not isinstance(item, dict) else item
                if item_d and "file" in item_d and "line" in item_d:
                    out.append(item_d)
    return out


# ── rendering ─────────────────────────────────────────────────────────────


def _parse_line_range(label: Any) -> tuple[int, int] | None:
    if isinstance(label, int):
        return (label, label)
    if not isinstance(label, str) or not label.strip():
        return None
    text = label.strip()
    if "-" in text:
        a, _, b = text.partition("-")
        try:
            return (int(a), int(b))
        except ValueError:
            return None
    try:
        n = int(text)
        return (n, n)
    except ValueError:
        return None


def _render_block(
    findings: list[dict[str, Any]],
    *,
    source_root: Path,
    max_lines_per_finding: int,
    max_total_chars: int,
) -> tuple[str, int]:
    """Return (block_text, count_used). block_text includes the begin/end
    markers and the heading. Findings beyond the char cap are dropped."""
    pieces: list[str] = [_BLOCK_BEGIN, "", _HEADING, ""]
    pieces.append(
        "_Auto-generated by smart_grep + inject_context. These are SOURCE "
        "LINES from a related file, provided here as authoritative ground "
        "truth. COPY THEM VERBATIM into the destination files listed in "
        "`files_in`. They are NOT the current contents of files_in — they "
        "are source code to copy from. Do not invent content outside this "
        "block._"
    )
    pieces.append("")

    used = 0
    running = sum(len(p) + 1 for p in pieces)
    for finding in findings:
        file_str = str(finding.get("file") or "").strip()
        rng = _parse_line_range(finding.get("line"))
        reason = str(finding.get("description") or finding.get("reason") or "").strip()
        fix = str(finding.get("fix") or "")
        if not file_str or rng is None:
            continue
        line_start = rng[0]
        # Prefer the verbatim source if the upstream scanner already
        # carries it (e.g., python_helpers stores the full def/class
        # body in Finding.fix). Otherwise fall back to slicing the
        # source file by line range (smart_grep's shape).
        if fix.strip():
            fix_lines = fix.splitlines()[:max_lines_per_finding]
            line_end = line_start + len(fix_lines) - 1
            snippet = "\n".join(
                f"{i:4d}: {ln}" for i, ln in enumerate(fix_lines, start=line_start)
            )
        else:
            line_end = min(rng[1], line_start + max_lines_per_finding - 1)
            snippet = _read_snippet(Path(file_str), source_root, line_start, line_end)
            if snippet is None:
                logger.warning("inject_context could not read %s", file_str)
                continue

        header = f"### `{file_str}` lines {line_start}-{line_end}"
        if reason:
            header += f" — {reason}"
        chunk = "\n".join([header, "", "```python", snippet, "```", ""])

        if running + len(chunk) > max_total_chars:
            logger.warning(
                "inject_context truncated at %d findings (char cap %d)",
                used,
                max_total_chars,
            )
            break
        pieces.append(chunk)
        running += len(chunk) + 1
        used += 1

    pieces.append(_BLOCK_END)
    return ("\n".join(pieces) + "\n", used)


def _read_snippet(
    path: Path, source_root: Path, line_start: int, line_end: int
) -> str | None:
    candidate = path if path.is_absolute() else (source_root / path)
    try:
        text = candidate.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    lines = text.splitlines()
    if line_start < 1 or line_end < line_start or line_start > len(lines):
        return None
    end = min(line_end, len(lines))
    selected = lines[line_start - 1 : end]
    return "\n".join(f"{i:4d}: {line}" for i, line in enumerate(selected, start=line_start))


# ── splicing ──────────────────────────────────────────────────────────────


def _strip_existing_block(text: str) -> tuple[str, bool]:
    begin = text.find(_BLOCK_BEGIN)
    if begin < 0:
        return text, False
    end = text.find(_BLOCK_END, begin)
    if end < 0:
        # Malformed — strip from BEGIN to EOF rather than leave dangling.
        return text[:begin].rstrip() + "\n", True
    after = end + len(_BLOCK_END)
    # Eat one trailing newline if present, to avoid stacking blanks.
    if after < len(text) and text[after] == "\n":
        after += 1
    return text[:begin] + text[after:], True


def _splice_block(text: str, block: str) -> str:
    """Insert the block before the first occurrence of _INSERT_BEFORE
    that starts at the beginning of a line. Substring matches inside
    prose (e.g., a bold inline reference like ``**## Worker status
    updates**``) are ignored — only the actual markdown heading counts.
    """
    stripped, _ = _strip_existing_block(text)
    insertion = block if block.endswith("\n") else block + "\n"
    marker_idx = _find_heading_start(stripped, _INSERT_BEFORE)
    if marker_idx < 0:
        sep = "" if stripped.endswith("\n") else "\n"
        return stripped + sep + "\n" + insertion
    return stripped[:marker_idx] + insertion + "\n" + stripped[marker_idx:]


def _find_heading_start(text: str, heading: str) -> int:
    """Return the index of the first occurrence of ``heading`` that is
    anchored at the start of a line (either the very first character of
    the text, or immediately after a newline). Returns -1 if no such
    occurrence exists."""
    if text.startswith(heading):
        return 0
    needle = "\n" + heading
    idx = text.find(needle)
    return idx + 1 if idx >= 0 else -1
