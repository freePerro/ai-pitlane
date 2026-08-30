"""ApplyRedirectPrimitive — the *Contract* half of an Expand-Contract Move.

Sibling of apply_manifest. Where apply_manifest stages a NEW file by
copying named helpers in from the WO's context_window block, this
primitive REWRITES an EXISTING file by:

  1. Deleting named top-level definitions (def/async def/class/assign)
     from the source file by AST node, preserving everything else
     byte-for-byte.
  2. Prepending one or more literal import lines that bring those
     names back into the source file's namespace from their new home,
     placed AFTER the module docstring and any ``from __future__``
     imports.

The implementer LLM emits ~5KB of intent in a ``## Redirect`` block; the
deterministic rewrite happens here.

Inputs (from upstream nodes via the runtime):
  - An ImplementerResult-shaped dict (slice_id resolution mirrors
    apply_manifest).

Config:
  - ``audit_dir``    : directory holding ``<slice_id>.md`` audit tapes.
  - ``staging_root`` : directory holding ``<slice_id>`` staging subdirs.
  - ``repo_path``    : root of the repo being modified — source files
                       referenced by ``delete: ... from <rel>`` lines are
                       read from ``<repo_path>/<rel>``.
  - ``slice_id``     : optional override; otherwise resolved from upstream.

Output (dict): mirrors apply_manifest's shape with redirect-flavored
counters (``redirect_lines_applied``, ``imports_added``).

Failure modes (all fail-loud — no silent skip):
  - Audit tape missing.
  - Source file missing or has a syntax error.
  - A ``delete:`` name not found at top level.
  - Same name defined more than once at top level.
  - An ``add_import:`` line that doesn't AST-parse to a single Import or
    ImportFrom statement.
"""
from __future__ import annotations

import ast
import logging
import re
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any

from orchestrator.agents import register

logger = logging.getLogger(__name__)

_REDIRECT_HEADING_RE = re.compile(r"^##\s+Redirect\b", re.MULTILINE)
_DELETE_LINE_RE = re.compile(
    r"^\s*delete\s*:\s*(?P<name>\S[^\s]*)\s+from\s+(?P<source>\S[^\n]*?)\s*$",
    re.MULTILINE,
)
_IMPORT_LINE_RE = re.compile(
    r"^\s*add_import\s*:\s*(?P<line>\S[^\n]*?)\s*$",
    re.MULTILINE,
)


@register("primitive", "apply_redirect")
class ApplyRedirectPrimitive:
    """Materialize ## Redirect delete/add_import directives into staged files."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "audit_dir": {"type": "string"},
                "staging_root": {"type": "string"},
                "repo_path": {"type": "string"},
                "slice_id": {"type": "string"},
            },
            "additionalProperties": False,
        }

    def __init__(
        self,
        audit_dir: str | None = None,
        staging_root: str | None = None,
        repo_path: str | None = None,
        slice_id: str | None = None,
    ) -> None:
        self.audit_dir = Path(audit_dir) if audit_dir else None
        self.staging_root = Path(staging_root) if staging_root else None
        self.repo_path = Path(repo_path) if repo_path else None
        self.slice_id = slice_id

    def run(
        self,
        inputs: dict[str, Any],
        execution_context: Any,
        config: dict[str, Any],
    ) -> dict[str, Any]:
        slice_id = self.slice_id or _find_slice_id(inputs)
        if not slice_id:
            return _err("could not resolve slice_id from config or upstream")
        if self.repo_path is None:
            return _err("repo_path config is required")

        audit_dir = self.audit_dir or _default_audit_dir()
        staging_root = self.staging_root or _default_staging_root()

        audit_path = audit_dir / f"{slice_id}.md"
        if not audit_path.exists():
            return _err(f"audit tape not found: {audit_path}")

        audit_text = audit_path.read_text(encoding="utf-8", errors="replace")
        parsed = _parse_redirect(audit_text)
        deletes = parsed["deletes"]
        imports = parsed["imports"]

        if not deletes and not imports:
            return {
                "ok": True,
                "success": True,
                "files_touched": [],
                "error": None,
                "redirect_lines_applied": 0,
                "imports_added": 0,
                "skipped_reason": "no redirect block in audit tape",
            }

        # Validate every import line BEFORE touching disk.
        for imp_line in imports:
            err = _validate_import_line(imp_line)
            if err:
                return _err(f"malformed add_import line {imp_line!r}: {err}")

        # Group deletes by source file.
        per_source: dict[str, list[str]] = {}
        for entry in deletes:
            per_source.setdefault(entry["source"], []).append(entry["name"])

        slice_dir = staging_root / slice_id
        slice_dir.mkdir(parents=True, exist_ok=True)
        files_touched: list[str] = []

        for rel, names in per_source.items():
            src_abs = (self.repo_path / rel).resolve()
            if not src_abs.exists():
                return _err(f"source file not found: {rel}")
            try:
                src_text = src_abs.read_text(encoding="utf-8")
            except OSError as exc:
                return _err(f"could not read {rel}: {exc}")

            try:
                rewritten = _rewrite_source(src_text, names, imports)
            except _RedirectError as exc:
                return _err(f"{rel}: {exc}")

            dest_abs = slice_dir / rel
            dest_abs.parent.mkdir(parents=True, exist_ok=True)
            dest_abs.write_text(rewritten, encoding="utf-8")
            files_touched.append(str(dest_abs))

        return {
            "ok": True,
            "success": True,
            "files_touched": files_touched,
            "error": None,
            "redirect_lines_applied": len(deletes),
            "imports_added": len(imports),
            "skipped_reason": "",
        }


# ── parsing ────────────────────────────────────────────────────────────


def _parse_redirect(audit_text: str) -> dict[str, list]:
    """Find a ## Redirect section and parse delete: + add_import: lines."""
    m = _REDIRECT_HEADING_RE.search(audit_text)
    if not m:
        return {"deletes": [], "imports": []}
    after = audit_text[m.end():]
    next_heading = re.search(r"\n##\s+\S", after)
    section = after[: next_heading.start()] if next_heading else after

    deletes: list[dict[str, str]] = []
    for cm in _DELETE_LINE_RE.finditer(section):
        name = cm.group("name").strip()
        source = cm.group("source").strip()
        if name and source:
            deletes.append({"name": name, "source": source})

    imports: list[str] = []
    for im in _IMPORT_LINE_RE.finditer(section):
        line = im.group("line").strip()
        if line:
            imports.append(line)

    return {"deletes": deletes, "imports": imports}


def _validate_import_line(line: str) -> str:
    """Return error message or empty string if line is a valid import."""
    try:
        tree = ast.parse(line)
    except SyntaxError as exc:
        return f"not parseable as Python: {exc.msg}"
    if len(tree.body) != 1:
        return "must be a single import statement"
    node = tree.body[0]
    if not isinstance(node, (ast.Import, ast.ImportFrom)):
        return "not an import statement"
    return ""


# ── source rewrite ─────────────────────────────────────────────────────


class _RedirectError(Exception):
    pass


def _rewrite_source(src_text: str, delete_names: list[str], imports: list[str]) -> str:
    """Return src_text with named top-level defs removed and imports prepended."""
    try:
        tree = ast.parse(src_text)
    except SyntaxError as exc:
        raise _RedirectError(f"syntax error parsing source: {exc.msg}") from exc

    # Map name -> list of (start_line, end_line) for top-level removable nodes.
    by_name: dict[str, list[tuple[int, int]]] = {}
    for node in tree.body:
        for name in _node_top_level_names(node):
            start = _node_start_line(node)
            end = node.end_lineno or start
            by_name.setdefault(name, []).append((start, end))

    # Validate every name resolves to exactly one top-level node.
    spans_to_remove: list[tuple[int, int]] = []
    for name in delete_names:
        spans = by_name.get(name)
        if not spans:
            raise _RedirectError(f"name {name!r} not found at top level")
        if len(spans) > 1:
            raise _RedirectError(
                f"multiple top-level definitions of {name!r} — refusing to delete"
            )
        spans_to_remove.append(spans[0])

    # Remove spans from the source by line.
    lines = src_text.splitlines(keepends=True)
    to_drop: set[int] = set()
    for start, end in spans_to_remove:
        for ln in range(start, end + 1):
            to_drop.add(ln)  # 1-indexed

    kept = [ln for i, ln in enumerate(lines, start=1) if i not in to_drop]
    deleted_text = "".join(kept)

    # Re-parse to find the import insertion point on the trimmed text.
    if imports:
        deleted_text = _prepend_imports(deleted_text, imports)

    return deleted_text


def _node_top_level_names(node: ast.AST) -> list[str]:
    """Names a top-level statement defines that are eligible for delete."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return [node.name]
    if isinstance(node, ast.Assign):
        names: list[str] = []
        for tgt in node.targets:
            if isinstance(tgt, ast.Name):
                names.append(tgt.id)
        return names
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        return [node.target.id]
    return []


def _node_start_line(node: ast.AST) -> int:
    """Effective start line — accounts for decorators on def/class nodes."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        if node.decorator_list:
            # Decorator lineno is the @ line itself.
            return min(d.lineno for d in node.decorator_list)
    return node.lineno


def _prepend_imports(src_text: str, imports: list[str]) -> str:
    """Insert import lines after the module docstring + __future__ imports."""
    tree = ast.parse(src_text)
    insert_after_line = 0  # 1-indexed; 0 means "at very top"

    body = list(tree.body)
    idx = 0
    # Skip module docstring.
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        insert_after_line = body[0].end_lineno or body[0].lineno
        idx = 1
    # Skip __future__ imports.
    while idx < len(body):
        node = body[idx]
        if isinstance(node, ast.ImportFrom) and node.module == "__future__":
            insert_after_line = node.end_lineno or node.lineno
            idx += 1
        else:
            break

    lines = src_text.splitlines(keepends=True)
    block = "".join(line + "\n" for line in imports)

    if insert_after_line == 0:
        return block + src_text

    # Insert AFTER the named line. Keep one blank line of separation if
    # the next line isn't already blank.
    head = "".join(lines[:insert_after_line])
    tail = "".join(lines[insert_after_line:])
    sep = "" if tail.startswith("\n") else "\n"
    return head + sep + block + tail


# ── upstream input scanning (mirrors apply_manifest) ───────────────────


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


def _iter_payloads(inputs: dict[str, Any]):
    for v in inputs.values():
        yield v
        for attr in ("output", "output_data"):
            if hasattr(v, attr):
                yield getattr(v, attr)


def _find_slice_id(inputs: dict[str, Any]) -> str:
    for v in _iter_payloads(inputs):
        d = _coerce_to_dict(v)
        if not d:
            continue
        for key in ("slice_id", "task_id"):
            val = d.get(key)
            if isinstance(val, str) and val.strip() and val != "unknown_slice":
                return val.strip()
        bs = d.get("beacon_state")
        if isinstance(bs, dict):
            for key in ("slice_id", "task_id"):
                val = bs.get(key)
                if isinstance(val, str) and val.strip() and val != "unknown_slice":
                    return val.strip()
        ft = d.get("files_touched")
        if isinstance(ft, list) and ft:
            first = str(ft[0])
            parts = first.split("/staged/", 1)
            if len(parts) == 2:
                tail = parts[1].split("/", 1)[0]
                if tail:
                    return tail
    return ""


def _default_audit_dir() -> Path:
    return Path(__file__).resolve().parents[3] / "ai-queue" / "gemma_work"


def _default_staging_root() -> Path:
    return _default_audit_dir().parent / "staged"


def _err(msg: str, **extra: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        "ok": False,
        "success": False,
        "files_touched": [],
        "error": msg,
        "redirect_lines_applied": 0,
        "imports_added": 0,
        "skipped_reason": "",
    }
    out.update(extra)
    return out
