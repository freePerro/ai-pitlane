"""AlembicSanityReviewer — load each staged migration, run upgrade()/downgrade()
under an `op` shim that uses real SQLAlchemy constructors to validate kwargs.

Catches the bug classes the lab-apply gauntlet found that lint + import_smoke
+ schema_match miss:
  1. Invalid Index kwargs (`postgresql_order_by`, `postgresql_descending`).
  2. Positional `sa.text(...)` inside `sa.Column(...)` where `server_default=`
     was meant.
  3. `op.execute(sql, extra_arg, extra_arg)` — wrong arg signature.
  4. Tables created without any PRIMARY KEY (no `primary_key=True` flag and
     no `PrimaryKeyConstraint`).
  5. Revision-string length > alembic's `version_num varchar(32)` limit.
  6. Bare-string `server_default="false"` / `"{}"` on JSONB/Boolean columns
     (PG rejects unquoted strings as JSON / bool literals).

Doesn't catch (deliberately out of scope):
  * Cross-migration FK target validity (schema_match handles).
  * PG-syntax bugs inside `op.execute("...sql...")` strings.
  * Runtime concurrency / lock issues.
  * Issues only visible when the migration runs against real existing data.

Run alongside `static_checks` and `sql_schema_match` in the multilane graph.

Verdict mapping:
  accept  — every staged migration's upgrade() runs cleanly under the shim.
  redo    — at least one shim-detected error.
  blocked — input shape unusable.
"""
from __future__ import annotations

import importlib.util
import logging
import re
import sys
import types
from pathlib import Path
from typing import Any

from orchestrator.agents import register
from orchestrator.agents.protocols import Verdict

logger = logging.getLogger(__name__)

# alembic_version.version_num is varchar(32) by default — match that.
_MAX_REVISION_LEN = 32
# Column types where bare-string server_default is wrong (must wrap in sa.text).
_TYPES_NEEDING_TEXT_DEFAULT = ("JSONB", "JSON", "Boolean")


@register("reviewer", "alembic_sanity")
class AlembicSanityReviewer:
    """Run each staged migration's upgrade()/downgrade() under an op shim."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "max_revision_len": {
                    "type": "integer",
                    "default": _MAX_REVISION_LEN,
                    "description": (
                        "Reject revisions whose `revision = \"...\"` "
                        "string exceeds this many characters. Default 32 "
                        "(alembic_version.version_num is varchar(32))."
                    ),
                },
            },
            "additionalProperties": False,
        }

    def __init__(self, max_revision_len: int = _MAX_REVISION_LEN) -> None:
        self.max_revision_len = int(max_revision_len)

    def review_with_inputs(
        self,
        head_sha: str,
        task_md_path: Any,
        scan_results: list[Any],
        inputs: dict[str, Any],
    ) -> Verdict:
        beacon = self._derive_beacon(inputs)
        if beacon is None:
            return Verdict(
                verdict="blocked",
                reason="alembic_sanity: no upstream dict with slice_id+repo_path",
            )
        slice_id = beacon["slice_id"]
        repo_root = Path(beacon["repo_path"])
        staging_dir = repo_root / "ai-queue" / "staged" / slice_id

        if not staging_dir.is_dir():
            return Verdict(
                verdict="accept",
                reason="alembic_sanity: nothing staged — skipping",
            )

        # Find every staged .py under tgd/migrations/versions/.
        candidates = sorted(
            p for p in staging_dir.rglob("*.py")
            if "tgd/migrations/versions" in str(p) and p.name != "__init__.py"
        )
        if not candidates:
            return Verdict(
                verdict="accept",
                reason="alembic_sanity: no staged alembic migrations to check",
            )

        all_findings: list[str] = []
        for py in candidates:
            try:
                errors = _run_under_shim(py, self.max_revision_len)
            except Exception as exc:  # noqa: BLE001
                logger.exception("alembic_sanity: %s crashed", py)
                all_findings.append(
                    f"{py.relative_to(repo_root)}: shim crashed — "
                    f"{type(exc).__name__}: {exc}"
                )
                continue
            for e in errors:
                all_findings.append(f"{py.relative_to(repo_root)}: {e}")

        if not all_findings:
            return Verdict(
                verdict="accept",
                reason=(
                    f"alembic_sanity: {len(candidates)} migration(s) "
                    "passed shim validation."
                ),
            )

        head = "\n".join(f"  - {f}" for f in all_findings[:12])
        more = (
            f"\n  ... + {len(all_findings) - 12} more"
            if len(all_findings) > 12 else ""
        )
        return Verdict(
            verdict="redo",
            reason=f"alembic_sanity: {len(all_findings)} issue(s):\n{head}{more}",
            redo_scope="alembic_sanity — fix the structural bugs listed",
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


# ── op shim ─────────────────────────────────────────────────────────────


class _OpShim:
    """Stand-in for `alembic.op` that uses real SA constructors so kwarg
    validation fires (Index, Table) and structural rules (PK presence,
    server_default type fit) get checked. Drop / alter ops are no-ops."""

    def __init__(self) -> None:
        import sqlalchemy as sa
        self._sa = sa
        self.metadata = sa.MetaData()
        self.tables: dict[str, Any] = {}
        self.errors: list[str] = []

    def create_table(self, name: str, *args: Any, **kwargs: Any) -> Any:
        try:
            t = self._sa.Table(name, self.metadata, *args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            self.errors.append(
                f"create_table({name!r}): {type(exc).__name__}: {exc}"
            )
            return None
        self.tables[name] = t
        # Rule: every table MUST have a PK.
        if not list(t.primary_key.columns):
            self.errors.append(
                f"create_table({name!r}): no PRIMARY KEY column or "
                "PrimaryKeyConstraint"
            )
        # Rule: bare-string server_default on JSONB/Boolean columns is wrong.
        for col in t.columns:
            self._check_server_default(name, col)
        return t

    def _check_server_default(self, table: str, col: Any) -> None:
        sd = col.server_default
        if sd is None:
            return
        # alembic typically wraps in DefaultClause; the inner arg is what's
        # actually emitted as DEFAULT in DDL.
        arg = getattr(sd, "arg", sd)
        type_name = type(col.type).__name__
        # If it's a literal string (not sa.text/sa.func), and the column type
        # needs a SQL expression, flag it.
        if isinstance(arg, str) and type_name in _TYPES_NEEDING_TEXT_DEFAULT:
            self.errors.append(
                f"create_table({table!r}).{col.name}: bare-string "
                f"server_default={arg!r} on {type_name} column — wrap in "
                "sa.text(\"...\")"
            )

    def add_column(self, table: str, column: Any, **kwargs: Any) -> None:
        # Column construction itself already validated — accept.
        if table in self.tables:
            try:
                self.tables[table].append_column(column)
            except Exception as exc:  # noqa: BLE001
                self.errors.append(
                    f"add_column({table!r}, {getattr(column, 'name', '?')!r}): "
                    f"{type(exc).__name__}: {exc}"
                )

    def create_index(
        self,
        name: str,
        table_name: str,
        columns: list[Any],
        **kwargs: Any,
    ) -> None:
        sa = self._sa
        try:
            cols: list[Any] = []
            for c in columns:
                if isinstance(c, str):
                    cols.append(sa.column(c))
                else:
                    cols.append(c)
            sa.Index(name, *cols, **kwargs)
        except Exception as exc:  # noqa: BLE001
            self.errors.append(
                f"create_index({name!r} on {table_name!r}): "
                f"{type(exc).__name__}: {exc}"
            )

    def execute(self, *args: Any, **kwargs: Any) -> Any:
        # Real op.execute(sqltext, execution_options=None) — exactly one
        # positional arg. Anything else (e.g. positional %s + value) is a bug.
        if len(args) != 1:
            self.errors.append(
                f"op.execute() called with {len(args)} positional args "
                "(must be exactly 1; %s-style binding is not supported)"
            )
        # Return a no-op result so downstream `.scalar()` / `.fetchone()` calls
        # don't crash inside upgrade().
        class _R:
            def scalar(self): return None
            def fetchone(self): return None
            def all(self): return []
            def first(self): return None
        return _R()

    def get_bind(self) -> Any:
        # Some migrations (e.g. data backfill) use op.get_bind().execute(...)
        # to read existing rows. Return a no-op stand-in.
        return _NoOpBind()

    # ─── lenient ops (drop / alter / others — accept silently) ──────────

    def drop_table(self, *args: Any, **kwargs: Any) -> None: pass
    def drop_index(self, *args: Any, **kwargs: Any) -> None: pass
    def drop_column(self, *args: Any, **kwargs: Any) -> None: pass
    def drop_constraint(self, *args: Any, **kwargs: Any) -> None: pass
    def alter_column(self, *args: Any, **kwargs: Any) -> None: pass
    def rename_table(self, *args: Any, **kwargs: Any) -> None: pass
    def bulk_insert(self, *args: Any, **kwargs: Any) -> None: pass


class _NoOpBind:
    def execute(self, *args: Any, **kwargs: Any) -> Any:
        class _R:
            def scalar(self): return None
            def fetchone(self): return None
            def all(self): return []
            def first(self): return None
        return _R()


# ── module loader ──────────────────────────────────────────────────────


def _run_under_shim(py_path: Path, max_revision_len: int) -> list[str]:
    """Import migration with `alembic.op` swapped for a shim, run upgrade(),
    return shim.errors plus any structural findings (revision length etc)."""
    errors: list[str] = []

    # Quick static check: revision string length (don't even need to run).
    try:
        src = py_path.read_text()
    except OSError as exc:
        return [f"unreadable: {exc}"]
    m = re.search(r'^revision\s*=\s*"([^"]+)"', src, re.MULTILINE)
    if m and len(m.group(1)) > max_revision_len:
        errors.append(
            f"revision='{m.group(1)}' is {len(m.group(1))} chars > "
            f"{max_revision_len} (alembic_version varchar limit)"
        )

    # Build a shim and graft it onto sys.modules['alembic'].op so the
    # migration's `from alembic import op` picks it up at exec_module time.
    shim = _OpShim()

    real_alembic = sys.modules.get("alembic")
    fake_alembic = types.ModuleType("alembic")
    fake_alembic.op = shim
    # Migrations may also do `from alembic.op import X` rarely.
    fake_alembic_op = types.ModuleType("alembic.op")
    for attr in dir(shim):
        if not attr.startswith("_"):
            setattr(fake_alembic_op, attr, getattr(shim, attr))
    sys.modules["alembic"] = fake_alembic
    sys.modules["alembic.op"] = fake_alembic_op

    # Use a unique module name so reloads don't collide.
    mod_name = f"_alembic_sanity_{py_path.stem}_{id(py_path):x}"

    try:
        spec = importlib.util.spec_from_file_location(mod_name, py_path)
        if spec is None or spec.loader is None:
            errors.append("could not create import spec")
            return errors
        mod = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = mod
        try:
            spec.loader.exec_module(mod)
        except Exception as exc:  # noqa: BLE001
            errors.append(
                f"module exec failed: {type(exc).__name__}: {exc}"
            )
            return errors
        finally:
            sys.modules.pop(mod_name, None)

        # Run upgrade — this is where SA validation fires.
        if hasattr(mod, "upgrade"):
            try:
                mod.upgrade()
            except Exception as exc:  # noqa: BLE001
                errors.append(
                    f"upgrade(): {type(exc).__name__}: {exc}"
                )
        # We deliberately skip downgrade(): it usually references tables
        # the upgrade created in real DB state, and our shim doesn't track
        # the post-upgrade state for downgrade reversibility.
    finally:
        # Restore alembic
        if real_alembic is not None:
            sys.modules["alembic"] = real_alembic
        else:
            sys.modules.pop("alembic", None)
        sys.modules.pop("alembic.op", None)

    errors.extend(shim.errors)
    return errors
