"""Scanner that AST-walks a Python file and emits one Finding per
module-level helper symbol (function or class) NOT in a configured
public_names set. Each Finding carries the helper's verbatim source
text (``Finding.fix``) and the imports its body references
(``Finding.description`` includes them as JSON metadata).

Designed for the contract-guarded-refactor pattern: feed this into a
chunk_planner + foreach so each helper (or a small group of helpers)
becomes a tractable slice for an LLM with limited context, instead of
grounding the entire source file every dispatch.
"""
from __future__ import annotations

import ast
import json
from datetime import datetime, timezone
from pathlib import Path

from orchestrator.agents import register
from orchestrator.agents.protocols import (
    Finding,
    FindingsReport,
    Scanner,
    ScanScope,
)


@register("scanner", "python_helpers")
class PythonHelpersScanner(Scanner):
    """Identify module-level helper symbols (def/class) excluded from a
    public names set. Emits one Finding per helper carrying the source."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "source_path": {
                    "type": "string",
                    "description": "Absolute or scope-relative path to the Python file to scan.",
                },
                "public_names": {
                    "type": "array",
                    "items": {"type": "string"},
                    "default": [],
                    "description": "Symbol names to exclude (these are public; do not extract).",
                },
                "public_names_from_dict": {
                    "type": "string",
                    "default": "",
                    "description": "Optional: name of a module-level dict whose keys are also treated as public_names (e.g. 'TOOLS').",
                },
                "exclude_dunder": {
                    "type": "boolean",
                    "default": True,
                    "description": "Skip dunder names like __all__, main, etc.",
                },
                "extra_excluded": {
                    "type": "array",
                    "items": {"type": "string"},
                    "default": ["main"],
                    "description": "Additional names to skip (e.g. main, run, _main).",
                },
            },
            "required": ["source_path"],
            "additionalProperties": False,
        }

    def __init__(
        self,
        source_path: str = "",
        public_names: list[str] | None = None,
        public_names_from_dict: str = "",
        exclude_dunder: bool = True,
        extra_excluded: list[str] | None = None,
    ) -> None:
        self.source_path = source_path
        self.public_names = set(public_names or [])
        self.public_names_from_dict = public_names_from_dict
        self.exclude_dunder = bool(exclude_dunder)
        self.extra_excluded = set(extra_excluded or ["main"])

    def scan(self, scope: ScanScope) -> FindingsReport:
        report = FindingsReport(
            scanner_kind=self.kind,
            scope_description=scope.describe(),
            started_at=datetime.now(timezone.utc),
        )

        try:
            src_path = self._resolve_source(scope)
        except _ScannerError as exc:
            report.scanner_error = str(exc)
            report.finished_at = datetime.now(timezone.utc)
            return report

        try:
            text = src_path.read_text(encoding="utf-8")
        except OSError as exc:
            report.scanner_error = f"failed to read {src_path}: {exc}"
            report.finished_at = datetime.now(timezone.utc)
            return report

        try:
            tree = ast.parse(text, filename=str(src_path))
        except SyntaxError as exc:
            report.scanner_error = f"syntax error in {src_path}: {exc}"
            report.finished_at = datetime.now(timezone.utc)
            return report

        public = set(self.public_names)
        if self.public_names_from_dict:
            public |= _names_from_module_dict(tree, self.public_names_from_dict)

        src_lines = text.splitlines(keepends=True)

        for node in tree.body:
            name = _top_level_name(node)
            if name is None:
                continue
            if name in public:
                continue
            if name in self.extra_excluded:
                continue
            if self.exclude_dunder and name.startswith("__") and name.endswith("__"):
                continue

            source_text = ast.get_source_segment(text, node) or _fallback_source(node, src_lines)
            kind = _node_kind(node)
            references = sorted(_referenced_names(node))

            metadata = {"name": name, "kind": kind, "references": references}
            report.findings.append(
                Finding(
                    severity="nit",
                    category="helper",
                    description=json.dumps(metadata, sort_keys=True),
                    fix=source_text,
                    file=str(src_path),
                    line=str(getattr(node, "lineno", "")),
                    source=self.kind,
                )
            )

        report.finished_at = datetime.now(timezone.utc)
        report.pass_counts = {"helpers_found": len(report.findings)}
        return report

    def _resolve_source(self, scope: ScanScope) -> Path:
        candidate = Path(self.source_path)
        if not candidate.is_absolute():
            base = (
                scope.execution_context.get_scan_base()
                if scope.execution_context is not None
                else None
            )
            if base is not None:
                candidate = base / candidate
        if not candidate.is_file():
            raise _ScannerError(f"source_path not found or not a file: {candidate}")
        return candidate


class _ScannerError(RuntimeError):
    pass


def _top_level_name(node: ast.AST) -> str | None:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return node.name
    return None


def _node_kind(node: ast.AST) -> str:
    if isinstance(node, ast.AsyncFunctionDef):
        return "async_def"
    if isinstance(node, ast.FunctionDef):
        return "def"
    if isinstance(node, ast.ClassDef):
        return "class"
    return type(node).__name__


def _names_from_module_dict(tree: ast.AST, dict_name: str) -> set[str]:
    """Find module-level dict assignments and updates for ``<dict_name>``
    and return their string-literal keys.

    Recognized forms:
    * ``DICT = {...}`` (Assign with a Dict value)
    * ``DICT: <ann> = {...}`` (AnnAssign with a Dict value)
    * ``DICT.update({...})`` (call expression at module scope)
    """
    out: set[str] = set()
    for node in tree.body if hasattr(tree, "body") else []:
        # plain assign
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == dict_name:
                    out |= _dict_string_keys(node.value)
        # annotated assign (TOOLS: dict[...] = {...})
        elif isinstance(node, ast.AnnAssign):
            if isinstance(node.target, ast.Name) and node.target.id == dict_name:
                if node.value is not None:
                    out |= _dict_string_keys(node.value)
        # call expression: DICT.update({...})
        elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
            call = node.value
            func = call.func
            if (
                isinstance(func, ast.Attribute)
                and func.attr == "update"
                and isinstance(func.value, ast.Name)
                and func.value.id == dict_name
                and call.args
            ):
                out |= _dict_string_keys(call.args[0])
    return out


def _dict_string_keys(value: ast.AST) -> set[str]:
    """Return string keys plus any function-name references in tuple
    values. The latter handles dispatch tables of the form
    ``{"tool": (description, schema, tool_function)}`` — the third
    element is a Name pointing at the implementation we want to mark
    public, even though the key itself is a short alias."""
    if not isinstance(value, ast.Dict):
        return set()
    out: set[str] = set()
    for key in value.keys:
        if isinstance(key, ast.Constant) and isinstance(key.value, str):
            out.add(key.value)
    for v in value.values:
        out |= _names_in_expr(v)
    return out


def _names_in_expr(node: ast.AST) -> set[str]:
    """Return Name identifiers referenced anywhere inside the
    expression. Used to surface callable references in dispatch-table
    values so the scanner doesn't mistake them for private helpers."""
    out: set[str] = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Name):
            out.add(sub.id)
    return out


def _referenced_names(node: ast.AST) -> set[str]:
    """Free names referenced inside the node body (not the symbol's own name)."""
    refs: set[str] = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Name):
            refs.add(sub.id)
        elif isinstance(sub, ast.Attribute):
            base = sub
            while isinstance(base, ast.Attribute):
                base = base.value
            if isinstance(base, ast.Name):
                refs.add(base.id)
    own_name = _top_level_name(node)
    if own_name:
        refs.discard(own_name)
    return refs


def _fallback_source(node: ast.AST, src_lines: list[str]) -> str:
    """Best-effort source extraction when ast.get_source_segment fails
    (Python <3.8 quirks or missing line info)."""
    start = getattr(node, "lineno", None)
    end = getattr(node, "end_lineno", None)
    if start is None or end is None:
        return ""
    return "".join(src_lines[start - 1 : end])
