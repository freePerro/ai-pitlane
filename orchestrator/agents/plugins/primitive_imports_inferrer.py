"""ImportsInfererPrimitive — finishes apply_manifest's job.

apply_manifest stitches helper bodies into a destination file but
emits no imports. The destination then has free names like ``Path``,
``Any``, ``TEMPLATES_DIR`` that fail at import-time.

This primitive runs after apply_manifest. It:

  1. AST-walks the staged destination file, collecting free names
     (referenced, not locally bound, not Python builtins, not
     co-located helper names defined in the same file).
  2. AST-walks the source file (the original module the helpers
     were extracted from) and catalogs:
       a. its imports (``import x``, ``from x import y``)
       b. its module-level definitions (assigns, classes, defs).
  3. For each free name, picks an import strategy:
       a. matches a source import → copy that import line.
       b. matches a source module-level definition → emit
          ``from <dest_module> import <name>``.
       c. otherwise → record as unresolved.
  4. Prepends a deduped, ordered import block to the destination file
     (after any existing module docstring / ``from __future__``).

Inputs (config or upstream payload via _iter_payloads):
  - ``source_file``  : abs path to the original module. Falls back to
                       the first ``### `<path>` lines N-M`` heading
                       inside the WO's smart_grep context_window block.
  - ``target_file``  : abs path to the staged destination. Falls back to
                       the first entry in upstream ``files_touched``.
  - ``dest_module``  : dotted module of source_file, used for the
                       fallback ``from X import Y`` line. Falls back
                       to deriving from source_file (parents up to the
                       repo root).
  - ``task_md_path`` : the WO file (only consulted if source_file
                       is not configured/derivable).

Output (dict):
  {
      "ok": bool,
      "success": bool,
      "files_touched": [<abs path>],
      "error": str | None,
      "imports_added": int,
      "names_resolved": [str],
      "names_unresolved": [str],
  }

Soundness: when any free name is unresolved, the primitive returns
success=False with an explicit list. Same fail-loud discipline as
apply_manifest — silent skip is the kind of gap that bit gate_contract.
"""
from __future__ import annotations

import ast
import builtins
import logging
import re
import symtable
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any

from orchestrator.agents import register

logger = logging.getLogger(__name__)

_BLOCK_BEGIN = "<!-- BEGIN smart_grep context_window -->"
_BLOCK_END = "<!-- END smart_grep context_window -->"
_HELPER_HEADING_RE = re.compile(
    r"^###\s+`(?P<file>[^`]+)`\s+lines\s+\d+-\d+",
    re.MULTILINE,
)


@register("primitive", "imports_inferrer")
class ImportsInfererPrimitive:
    """Prepend the import lines a staged file needs to compile."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "source_file": {"type": "string"},
                "target_file": {"type": "string"},
                "dest_module": {"type": "string"},
                "task_md_path": {"type": "string"},
            },
            "additionalProperties": False,
        }

    def __init__(
        self,
        source_file: str | None = None,
        target_file: str | None = None,
        dest_module: str | None = None,
        task_md_path: str | None = None,
    ) -> None:
        self.source_file = source_file
        self.target_file = target_file
        self.dest_module = dest_module
        self.task_md_path = task_md_path

    def run(
        self,
        inputs: dict[str, Any],
        execution_context: Any,
        config: dict[str, Any],
    ) -> dict[str, Any]:
        target = self.target_file or _find_target_file(inputs)
        if not target:
            return _err("could not resolve target_file from config or upstream")
        target_path = Path(target)
        if not target_path.exists():
            return _err(f"target_file not found: {target_path}")

        source = self.source_file or _find_source_file_in_wo(
            self.task_md_path or _find_task_md_path(inputs)
        )
        if not source:
            return _err("could not resolve source_file from config, upstream, or WO context_window")
        source_path = Path(source)
        if not source_path.exists():
            return _err(f"source_file not found: {source_path}")

        dest_module = self.dest_module or _derive_dest_module(source_path)
        if not dest_module:
            return _err(f"could not derive dest_module from source_file: {source_path}")

        target_text = target_path.read_text(encoding="utf-8")
        source_text = source_path.read_text(encoding="utf-8")

        try:
            target_ast = ast.parse(target_text)
        except SyntaxError as e:
            return _err(f"target_file does not parse: {e}")
        try:
            source_ast = ast.parse(source_text)
        except SyntaxError as e:
            return _err(f"source_file does not parse: {e}")

        free_names = _collect_free_names(target_text)
        source_imports = _collect_imports(source_ast, source_text)
        source_defs = _collect_module_level_defs(source_ast)

        import_lines: list[str] = []
        seen_lines: set[str] = set()
        resolved: list[str] = []
        unresolved: list[str] = []

        for name in sorted(free_names):
            line = source_imports.get(name)
            if line is None and name in source_defs:
                line = f"from {dest_module} import {name}"
            if line is None:
                unresolved.append(name)
                continue
            resolved.append(name)
            if line not in seen_lines:
                seen_lines.add(line)
                import_lines.append(line)

        if unresolved:
            return _err(
                "free names not resolvable from source imports or module-level defs: "
                + ", ".join(unresolved),
                names_resolved=resolved,
                names_unresolved=unresolved,
            )

        new_text = _prepend_imports(target_text, import_lines)
        target_path.write_text(new_text, encoding="utf-8")

        return {
            "ok": True,
            "success": True,
            "files_touched": [str(target_path)],
            "error": None,
            "imports_added": len(import_lines),
            "names_resolved": resolved,
            "names_unresolved": [],
        }


# ── AST analysis ───────────────────────────────────────────────────────


def _collect_free_names(source_text: str) -> set[str]:
    """Names referenced anywhere in ``source_text`` that are not bound
    at module scope or in any enclosing function scope, and are not
    Python builtins.

    Uses ``symtable`` (stdlib) for proper scope-aware analysis: function
    parameters, locals, comprehension iter-vars, etc. are all handled.
    """
    builtin_names = set(dir(builtins))
    table = symtable.symtable(source_text, "<target>", "exec")

    module_bound: set[str] = set()
    for s in table.get_symbols():
        if s.is_assigned() or s.is_imported() or s.is_parameter():
            module_bound.add(s.get_name())

    free: set[str] = set()
    # Module-scope: referenced but not bound.
    for s in table.get_symbols():
        if s.is_referenced() and s.get_name() not in module_bound:
            free.add(s.get_name())

    def walk(scope: symtable.SymbolTable, enclosing: set[str]) -> None:
        for child in scope.get_children():
            local: set[str] = set()
            for s in child.get_symbols():
                if s.is_assigned() or s.is_imported() or s.is_parameter():
                    local.add(s.get_name())
            new_enclosing = enclosing | local
            for s in child.get_symbols():
                if not s.is_referenced():
                    continue
                n = s.get_name()
                if n in new_enclosing:
                    continue
                free.add(n)
            walk(child, new_enclosing)

    walk(table, module_bound)
    # Drop dunders Python synthesizes (e.g. __class__/__classdict__ for super()).
    return {
        n for n in free
        if n not in builtin_names and not (n.startswith("__") and n.endswith("__"))
    }


def _names_bound_by(node: ast.AST) -> list[str]:
    """Names a top-level statement binds at module scope."""
    out: list[str] = []
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        out.append(node.name)
    elif isinstance(node, ast.Assign):
        for tgt in node.targets:
            out.extend(_assign_targets(tgt))
    elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
        out.extend(_assign_targets(node.target))
    elif isinstance(node, (ast.Import, ast.ImportFrom)):
        for alias in node.names:
            out.append(alias.asname or alias.name.split(".")[0])
    return out


def _assign_targets(target: ast.AST) -> list[str]:
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, (ast.Tuple, ast.List)):
        out: list[str] = []
        for elt in target.elts:
            out.extend(_assign_targets(elt))
        return out
    return []


def _collect_imports(tree: ast.AST, source_text: str) -> dict[str, str]:
    """Map imported_name → the verbatim import line that brings it in.
    For ``from X import a, b, c`` we synthesize a single-name form so
    each name's line is independently emittable."""
    out: dict[str, str] = {}
    if not isinstance(tree, ast.Module):
        return out
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                bound = alias.asname or alias.name.split(".")[0]
                if alias.asname:
                    out[bound] = f"import {alias.name} as {alias.asname}"
                else:
                    # Preserve dotted form when the bound name is the root.
                    out[bound] = f"import {alias.name}"
        elif isinstance(node, ast.ImportFrom):
            module = ("." * (node.level or 0)) + (node.module or "")
            for alias in node.names:
                if alias.name == "*":
                    continue
                bound = alias.asname or alias.name
                if alias.asname:
                    out[bound] = f"from {module} import {alias.name} as {alias.asname}"
                else:
                    out[bound] = f"from {module} import {alias.name}"
    return out


def _collect_module_level_defs(tree: ast.AST) -> set[str]:
    """Names a module defines at top level (functions, classes, assigns).
    Used as the "fallback" pool for ``from <dest_module> import <name>``."""
    out: set[str] = set()
    if not isinstance(tree, ast.Module):
        return out
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.add(node.name)
        elif isinstance(node, ast.Assign):
            for tgt in node.targets:
                for n in _assign_targets(tgt):
                    out.add(n)
        elif isinstance(node, ast.AnnAssign):
            for n in _assign_targets(node.target):
                out.add(n)
    return out


# ── prepending imports ────────────────────────────────────────────────


_FUTURE_RE = re.compile(r"^from __future__ import .*$", re.MULTILINE)
_DOCSTRING_RE = re.compile(r'^\s*("""|\'\'\').*?\1', re.DOTALL)


def _prepend_imports(text: str, import_lines: list[str]) -> str:
    """Insert imports after any module docstring and any existing
    ``from __future__`` lines, but before the first real statement."""
    if not import_lines:
        return text

    # Find insertion point.
    insert_at = 0
    m = _DOCSTRING_RE.match(text)
    if m:
        insert_at = m.end()
        # Skip trailing newline if present.
        while insert_at < len(text) and text[insert_at] == "\n":
            insert_at += 1

    # If __future__ lines exist, insert after the last one.
    future_end = 0
    for fm in _FUTURE_RE.finditer(text):
        if fm.start() >= insert_at:
            future_end = fm.end()
    if future_end:
        insert_at = future_end
        while insert_at < len(text) and text[insert_at] == "\n":
            insert_at += 1

    block = "\n".join(import_lines) + "\n\n"
    head = text[:insert_at]
    tail = text[insert_at:]
    if head and not head.endswith("\n"):
        head += "\n"
    return head + block + tail


# ── upstream + WO scanning ─────────────────────────────────────────────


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


def _find_target_file(inputs: dict[str, Any]) -> str:
    for v in _iter_payloads(inputs):
        d = _coerce_to_dict(v)
        if not d:
            continue
        ft = d.get("files_touched")
        if isinstance(ft, list) and ft:
            for entry in ft:
                if isinstance(entry, str) and entry.endswith(".py"):
                    return entry
    return ""


def _find_task_md_path(inputs: dict[str, Any]) -> str:
    for v in _iter_payloads(inputs):
        d = _coerce_to_dict(v)
        if d and isinstance(d.get("task_md_path"), str) and d["task_md_path"].strip():
            return d["task_md_path"]
    return ""


def _find_source_file_in_wo(task_md_path: str) -> str:
    if not task_md_path:
        return ""
    p = Path(task_md_path)
    if not p.exists():
        return ""
    text = p.read_text(encoding="utf-8", errors="replace")
    begin = text.find(_BLOCK_BEGIN)
    end = text.find(_BLOCK_END)
    if begin < 0 or end < 0 or end < begin:
        return ""
    block = text[begin + len(_BLOCK_BEGIN) : end]
    m = _HELPER_HEADING_RE.search(block)
    return m.group("file") if m else ""


def _derive_dest_module(source_path: Path) -> str:
    """Walk parents until we find a directory NOT containing ``__init__.py``.
    Everything below that root forms the dotted module path."""
    if source_path.suffix != ".py":
        return ""
    parts: list[str] = [source_path.stem] if source_path.stem != "__init__" else []
    parent = source_path.parent
    while (parent / "__init__.py").exists():
        parts.insert(0, parent.name)
        parent = parent.parent
    return ".".join(parts)


def _err(msg: str, **extra: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        "ok": False,
        "success": False,
        "files_touched": [],
        "error": msg,
        "imports_added": 0,
        "names_resolved": [],
        "names_unresolved": [],
    }
    out.update(extra)
    return out
