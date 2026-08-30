"""SqlSchemaMatchReviewer — verify every SQL string references real columns.

Catches the class of bug where staged code says
``INSERT INTO cc_staff_audit_log (..., ip_address, ...)`` but the schema
column is actually named ``ip_inet``. Without this reviewer the bug ships
to the lab gate; with it, the smoke gate flags it inside ~30s of dispatch.

Generic across the target repo: walks every .py under the staging dir, AST-extracts
every ``sa_text("...")``/``text("...")`` string literal (handling Python's
implicit multi-line string concatenation), parses each as SQL with a
narrow grammar (INSERT/SELECT/UPDATE/DELETE — DDL is skipped), and
compares referenced columns against the union of schemas mined from:

  1. Sibling staged migration files (proposed but not-yet-merged).
  2. The repo's ``tgd/migrations/versions/*.py`` (already-merged).

A column reference that exists in NEITHER source becomes a finding.

Limitations (deliberate first-cut scope):
  * No data-type checking. ``int_column = :uuid_param`` is not flagged.
  * No NULL/NOT NULL constraint check.
  * Aggregate functions (``count(*)``) and DB functions (``now()``) are
    skipped, not validated.
  * Only DML (INSERT/SELECT/UPDATE/DELETE). DDL (CREATE/ALTER/DROP) is
    intentionally skipped — alembic migrations write their own DDL.
  * Schema mining tracks ``op.create_table`` and ``op.add_column``;
    ``op.drop_column`` is NOT tracked, so a column dropped in a later
    migration still appears as "exists." Acceptable for v1; revisit if
    drift becomes load-bearing.

Verdict mapping:
  accept  — every column reference matched a schema column.
  redo    — at least one column reference is unknown to the union schema.
  blocked — input shape unusable (no slice_id, no repo_path, etc.).
"""
from __future__ import annotations

import ast
import logging
import re
from pathlib import Path
from typing import Any

from orchestrator.agents import register
from orchestrator.agents.protocols import Verdict

logger = logging.getLogger(__name__)


# Identifiers we treat as columns: snake_case lowercase.
_IDENT_RE = re.compile(r"\b([a-z_][a-z0-9_]*)\b")
# SQL keywords + functions to ignore when scanning for column refs.
_SQL_KEYWORDS = frozenset({
    "select", "from", "where", "and", "or", "not", "in", "is", "null",
    "insert", "into", "values", "update", "set", "delete",
    "limit", "offset", "order", "by", "asc", "desc", "group",
    "having", "as", "on", "join", "left", "right", "inner", "outer",
    "true", "false", "case", "when", "then", "else", "end",
    "between", "like", "ilike", "exists", "any", "all", "distinct",
    "with", "returning", "do", "nothing", "conflict",
    # Functions we skip-rather-than-validate.
    "now", "count", "sum", "avg", "min", "max", "coalesce", "nullif",
    "current_setting", "current_user", "current_timestamp", "current_date",
    "gen_random_uuid", "uuid_generate_v4", "concat", "lower", "upper",
})
# Comparison operators that mark "column on the LHS, value on the RHS"
_OP_RE = re.compile(r"\b([a-z_][a-z0-9_]*)\s*(?:=|<>|<=|>=|<|>|\sIN\s|\sIS\s|\sLIKE\s|\sILIKE\s)", re.IGNORECASE)


@register("reviewer", "sql_schema_match")
class SqlSchemaMatchReviewer:
    """Walk staged .py files, AST-extract SQL strings, verify columns exist."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "schema_dirs": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Repo-relative directories to mine for "
                        "op.create_table / op.add_column calls. Default: "
                        "['tgd/migrations/versions']."
                    ),
                },
                "tables_in_scope": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Table-name prefixes the scanner enforces. "
                        "References to tables outside this list are "
                        "skipped (not flagged unknown). Default: empty "
                        "= enforce on every table the schema knows."
                    ),
                },
                "ignore_tables": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Tables to skip entirely (use for tables managed "
                        "outside alembic, e.g. raw audit views)."
                    ),
                },
            },
            "additionalProperties": False,
        }

    def __init__(
        self,
        schema_dirs: list[str] | None = None,
        tables_in_scope: list[str] | None = None,
        ignore_tables: list[str] | None = None,
    ) -> None:
        self.schema_dirs = list(schema_dirs) if schema_dirs else ["tgd/migrations/versions"]
        self.tables_in_scope = set(tables_in_scope or [])
        self.ignore_tables = set(ignore_tables or [])

    def review_with_inputs(
        self,
        head_sha: str,
        task_md_path: Any,
        scan_results: list[Any],
        inputs: dict[str, Any],
    ) -> Verdict:
        # Discover slice_id + repo_path from upstream wo_picker output.
        beacon = self._derive_beacon(inputs)
        if beacon is None:
            return Verdict(
                verdict="blocked",
                reason="sql_schema_match: no upstream dict with slice_id+repo_path",
            )
        slice_id = beacon["slice_id"]
        repo_root = Path(beacon["repo_path"])
        staged_root = repo_root / "ai-queue" / "staged"
        staging_dir = staged_root / slice_id
        if not staging_dir.is_dir():
            return Verdict(
                verdict="accept",
                reason=f"sql_schema_match: nothing staged at {staging_dir} — skipping",
            )

        # Build schema: union of every create_table + add_column across
        # repo migrations + sibling staged dirs (latest staged wins on
        # column-set conflict, since it's the proposed truth).
        schema = self._mine_schema(repo_root, staged_root, slice_id)

        # Walk every .py in the current staging dir; pull SQL strings.
        findings: list[dict[str, Any]] = []
        for py_path in sorted(staging_dir.rglob("*.py")):
            if py_path.name == "__init__.py":
                continue
            try:
                src = py_path.read_text(encoding="utf-8")
                tree = ast.parse(src, filename=str(py_path))
            except (OSError, SyntaxError) as exc:
                # Don't fail this gate on parse errors — static_checks
                # already covers ruff. Just skip.
                logger.debug("sql_schema_match: skip %s: %s", py_path, exc)
                continue
            for sql, lineno in _extract_sql_strings(tree):
                for ref in _parse_sql_refs(sql):
                    table = ref["table"]
                    if table in self.ignore_tables:
                        continue
                    if self.tables_in_scope and not any(
                        table.startswith(p) for p in self.tables_in_scope
                    ):
                        continue
                    known = schema.get(table)
                    if known is None:
                        # Table unknown to schema — skip (might be a view,
                        # subquery alias, or out-of-tree table). Could be
                        # tightened later with explicit table allowlist.
                        continue
                    for col in ref["columns"]:
                        if col not in known:
                            findings.append({
                                "file": str(py_path.relative_to(repo_root)),
                                "line": lineno,
                                "table": table,
                                "unknown_column": col,
                                "known_columns": sorted(known)[:20],
                                "sql_excerpt": sql[:200],
                            })

        if not findings:
            return Verdict(
                verdict="accept",
                reason=(
                    f"sql_schema_match: every column reference matched the "
                    f"union schema ({len(schema)} tables checked)."
                ),
            )

        # Render a compact summary for the verdict; full detail in
        # error_summary's findings_path artifact (future).
        summary = "\n".join(
            f"  - {f['file']}:{f['line']} INTO {f['table']}: "
            f"unknown column '{f['unknown_column']}' "
            f"(known: {', '.join(f['known_columns'][:6])}...)"
            for f in findings[:10]
        )
        more = f"\n  ... + {len(findings) - 10} more" if len(findings) > 10 else ""
        return Verdict(
            verdict="redo",
            reason=(
                f"sql_schema_match: {len(findings)} unknown column "
                f"reference(s):\n{summary}{more}"
            ),
            redo_scope="sql_schema_match — column-name drift between staged SQL and schema",
        )

    def _derive_beacon(self, inputs: dict[str, Any]) -> dict[str, str] | None:
        for upstream in inputs.values():
            out = getattr(upstream, "output_data", None) or getattr(upstream, "output", None)
            if isinstance(out, dict) and out.get("slice_id") and out.get("repo_path"):
                return {
                    "slice_id": str(out["slice_id"]),
                    "repo_path": str(out["repo_path"]),
                }
        return None

    def _mine_schema(self, repo_root: Path, staged_root: Path, current_slice: str) -> dict[str, set[str]]:
        """Build {table: {cols}} from migrations across the union of
        (a) merged migrations in repo, (b) sibling staged migrations.
        Later sources update prior column sets (additions only — drops
        not tracked in v1)."""
        schema: dict[str, set[str]] = {}

        # 1. Repo migrations
        for rel in self.schema_dirs:
            d = repo_root / rel
            if not d.is_dir():
                continue
            for py in sorted(d.glob("*.py")):
                if py.name == "__init__.py":
                    continue
                _merge_schema(schema, _mine_one(py))

        # 2. Sibling staged migrations (proposed schema). Sort
        # alphabetically so dependency order is deterministic; the
        # current slice's own staged migration is overlaid LAST.
        if staged_root.is_dir():
            siblings = sorted(d for d in staged_root.iterdir() if d.is_dir())
            for sib in siblings:
                if sib.name == current_slice:
                    continue
                for py in sorted(sib.rglob("*.py")):
                    if py.name == "__init__.py":
                        continue
                    if "/migrations/versions/" not in str(py):
                        continue
                    _merge_schema(schema, _mine_one(py))
            current = staged_root / current_slice
            for py in sorted(current.rglob("*.py")):
                if "/migrations/versions/" not in str(py):
                    continue
                _merge_schema(schema, _mine_one(py))
        return schema


# ── AST helpers ─────────────────────────────────────────────────────────


def _mine_one(py_path: Path) -> dict[str, set[str]]:
    """Walk one alembic migration's AST; return {table: {cols}} from
    create_table + add_column calls."""
    out: dict[str, set[str]] = {}
    try:
        tree = ast.parse(py_path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return out
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        attr = _attr_name(node.func)
        if attr == "create_table":
            if not node.args or not _is_str(node.args[0]):
                continue
            table = _str_value(node.args[0])
            cols = out.setdefault(table, set())
            for arg in node.args[1:]:
                _collect_column_name(arg, cols)
        elif attr == "add_column":
            if len(node.args) < 2 or not _is_str(node.args[0]):
                continue
            table = _str_value(node.args[0])
            cols = out.setdefault(table, set())
            _collect_column_name(node.args[1], cols)
    return out


def _collect_column_name(node: ast.AST, cols: set[str]) -> None:
    """If node is `sa.Column("name", ...)` add 'name' to cols."""
    if not isinstance(node, ast.Call):
        return
    if _attr_name(node.func) != "Column":
        return
    if not node.args or not _is_str(node.args[0]):
        return
    cols.add(_str_value(node.args[0]))


def _attr_name(node: ast.AST) -> str:
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Name):
        return node.id
    return ""


def _is_str(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def _str_value(node: ast.AST) -> str:
    return node.value  # type: ignore[attr-defined]


def _merge_schema(dest: dict[str, set[str]], src: dict[str, set[str]]) -> None:
    for t, cols in src.items():
        dest.setdefault(t, set()).update(cols)


# ── SQL string extraction ────────────────────────────────────────────────


_SQL_CALL_NAMES = frozenset({"text", "sa_text"})


def _extract_sql_strings(tree: ast.AST) -> list[tuple[str, int]]:
    """Find every Call to text(...) or sa_text(...) whose first arg is a
    string literal (Python's implicit concat already collapsed). Returns
    list of (sql_text, line_number)."""
    found: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = _attr_name(node.func)
        if name not in _SQL_CALL_NAMES:
            continue
        if not node.args or not _is_str(node.args[0]):
            continue
        found.append((_str_value(node.args[0]), node.lineno))
    return found


# ── SQL parsing (narrow, no external deps) ───────────────────────────────


_INSERT_RE = re.compile(
    r"INSERT\s+INTO\s+(\w+)\s*\(\s*([^)]+?)\s*\)\s+VALUES",
    re.IGNORECASE | re.DOTALL,
)
_SELECT_RE = re.compile(
    r"SELECT\s+(.+?)\s+FROM\s+(\w+)",
    re.IGNORECASE | re.DOTALL,
)
_UPDATE_RE = re.compile(
    r"UPDATE\s+(\w+)\s+SET\s+(.+?)(?:\s+WHERE\b|\s*$)",
    re.IGNORECASE | re.DOTALL,
)
_DELETE_RE = re.compile(
    r"DELETE\s+FROM\s+(\w+)(?:\s+WHERE\b|\s*$)",
    re.IGNORECASE | re.DOTALL,
)
_WHERE_RE = re.compile(
    r"\bWHERE\s+(.+?)(?:\s+ORDER\s+BY\b|\s+LIMIT\b|\s+RETURNING\b|\s*$)",
    re.IGNORECASE | re.DOTALL,
)


def _parse_sql_refs(sql: str) -> list[dict[str, Any]]:
    """Return list of {table, columns} for each DML statement in sql.
    DDL (CREATE/ALTER/DROP) is silently skipped — those write the schema
    we're checking against."""
    refs: list[dict[str, Any]] = []
    if not sql:
        return refs
    sql_clean = _strip_comments(sql)

    # INSERT INTO t (col1, col2) VALUES ...
    for m in _INSERT_RE.finditer(sql_clean):
        table = m.group(1).lower()
        col_list = [c.strip() for c in m.group(2).split(",")]
        cols = {c for c in col_list if c and _is_ident(c)}
        # WHERE on INSERT (rare) — skip; INSERT itself doesn't take WHERE.
        refs.append({"table": table, "columns": cols})

    # UPDATE t SET col = ..., col = ... WHERE col = ...
    for m in _UPDATE_RE.finditer(sql_clean):
        table = m.group(1).lower()
        set_clause = m.group(2)
        cols = _set_clause_cols(set_clause)
        # Optional WHERE — extract its column refs
        where = _WHERE_RE.search(sql_clean[m.end():])
        if where:
            cols |= _where_cols(where.group(1))
        refs.append({"table": table, "columns": cols})

    # DELETE FROM t WHERE ...
    for m in _DELETE_RE.finditer(sql_clean):
        table = m.group(1).lower()
        cols: set[str] = set()
        where = _WHERE_RE.search(sql_clean[m.end():])
        if where:
            cols |= _where_cols(where.group(1))
        refs.append({"table": table, "columns": cols})

    # SELECT cols FROM t WHERE ...
    for m in _SELECT_RE.finditer(sql_clean):
        select_list = m.group(1)
        table = m.group(2).lower()
        cols = _select_cols(select_list)
        where = _WHERE_RE.search(sql_clean[m.end():])
        if where:
            cols |= _where_cols(where.group(1))
        refs.append({"table": table, "columns": cols})

    return refs


def _strip_comments(sql: str) -> str:
    """Remove SQL line comments and block comments."""
    sql = re.sub(r"--[^\n]*", "", sql)
    sql = re.sub(r"/\*.*?\*/", "", sql, flags=re.DOTALL)
    return sql


def _is_ident(s: str) -> bool:
    return bool(re.fullmatch(r"[a-z_][a-z0-9_]*", s, re.IGNORECASE))


def _select_cols(select_list: str) -> set[str]:
    """Best-effort: split on commas not inside parens, strip aliases,
    drop function calls + literals + wildcards."""
    cols: set[str] = set()
    for raw in _split_top_level_commas(select_list):
        token = raw.strip()
        if not token or token == "*":
            continue
        # Strip 'AS alias' or trailing alias
        m = re.match(r"(.+?)\s+(?:as\s+)?[a-z_][a-z0-9_]*\s*$", token, re.IGNORECASE | re.DOTALL)
        if m and "(" not in token:
            token = m.group(1).strip()
        # If it looks like a function call OR contains a paren, skip
        if "(" in token or ")" in token:
            continue
        # If it's a bare identifier, take it
        if _is_ident(token) and token.lower() not in _SQL_KEYWORDS:
            cols.add(token.lower())
    return cols


def _split_top_level_commas(s: str) -> list[str]:
    out: list[str] = []
    depth = 0
    last = 0
    for i, ch in enumerate(s):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            out.append(s[last:i])
            last = i + 1
    out.append(s[last:])
    return out


def _set_clause_cols(set_clause: str) -> set[str]:
    """SET col1 = ..., col2 = ... → {col1, col2} (LHS only)."""
    cols: set[str] = set()
    for raw in _split_top_level_commas(set_clause):
        token = raw.strip()
        m = re.match(r"([a-z_][a-z0-9_]*)\s*=", token, re.IGNORECASE)
        if m:
            name = m.group(1).lower()
            if name not in _SQL_KEYWORDS:
                cols.add(name)
    return cols


def _where_cols(where: str) -> set[str]:
    """Extract column names appearing on the LHS of comparisons in WHERE."""
    cols: set[str] = set()
    # Strip parameter references (`:name`) and string literals so they
    # don't pollute identifier matching.
    cleaned = re.sub(r":\w+", "", where)
    cleaned = re.sub(r"'[^']*'", "", cleaned)
    for m in _OP_RE.finditer(cleaned):
        name = m.group(1).lower()
        if name not in _SQL_KEYWORDS:
            cols.add(name)
    return cols
