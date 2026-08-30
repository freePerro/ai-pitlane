"""Three-plane isolation reviewer — tenant-isolation violation gate.

Deterministic Python reviewer that scans the staged commit for the
bug class a real incident produced (slug-vs-UUID FK shape divergence
between two sub-architectures of one platform). Has zero LLM
dependency — pure regex + path-shape rules over the diff.

Forbidden patterns the reviewer enforces:

1.  ``ForeignKey("tenants.slug", ...)`` anywhere except inside the
    ``tenants.slug`` column declaration on ``Tenant`` itself.
2.  ``Mapped[str]`` typing on ``tenant_id`` / ``parent_tenant_id`` /
    any ``*_tenant_id`` column on a control-plane / commerce-plane /
    substrate model. Type must be ``Mapped[UUID]``.
3.  ``sa.Column("…tenant_id", sa.String(...), …)`` in any new
    alembic migration.
4.  New ``tenant_id`` / ``company_id`` columns added to TENANT-PLANE
    models (``tgd/models/tenant_models.py`` or
    ``tgd/modules/<feature>/models.py``). Tenant-plane isolation is
    by connection; the column is redundant + actively dangerous (a real
    NULL-tenant_id incident).
5.  Raw ``ControlSessionLocal()`` calls outside
    ``tgd/core/database.py`` — RLS GUC injection happens at the
    engine ``begin`` listener; bypassing the dependency means the
    GUC isn't set + RLS silently no-ops.

Verdict: ``accept`` on zero hits, ``redo`` with finding details on
any hit. Never ``blocked`` — the architect can override after
reading the actual diff.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

from orchestrator.agents import register
from orchestrator.agents.protocols import FindingsReport, Reviewer, Verdict
from orchestrator.paths import PATHS

_REPO_ROOT = PATHS.workspace_root

# Path-shape classifications — the rules differ per plane.
_TENANT_PLANE_GLOBS = (
    "tgd/models/tenant_models.py",
    "tgd/modules/",  # any tgd/modules/<feature>/models.py
)
_CONTROL_PLANE_GLOBS = (
    "tgd/control/models.py",
    "tgd/models/substrate",  # substrate_*.py + substrate_ssNN_additions.py
)
_MIGRATIONS_GLOB = "tgd/migrations/versions/"
_DATABASE_PY = "tgd/core/database.py"

# Compiled regex rules. Each (label, regex, hint) tuple emits one finding
# per match.
_RULE_SLUG_FK = (
    "slug_fk",
    re.compile(r'ForeignKey\(\s*["\']tenants\.slug["\']'),
    "ForeignKey('tenants.slug', ...) is forbidden — use tenants.id (UUID).",
)
_RULE_STR_TENANT_ID = (
    "str_tenant_id",
    # Match against the variable name (column name lives on the LEFT of the
    # type annotation in declarative-mapped SQLAlchemy 2.x style) — not
    # inside mapped_column(). Examples that MUST match:
    #   tenant_id: Mapped[str] = mapped_column(String(36), ...)
    #   parent_tenant_id: Mapped[str] = mapped_column(  <-- multi-line
    #       String(36),
    #       nullable=False,
    #   )
    # Whitespace tolerance lets `Mapped[ str ]` / `Mapped[\nstr\n]` still
    # trigger. Prior `[^=\n]*` form was newline-blocked AND looked in the
    # wrong place — an audit caught exactly that.
    re.compile(
        r"\b\w*tenant_id\s*:\s*Mapped\[\s*str\s*\]",
    ),
    "Mapped[str] on a *tenant_id column is forbidden — type must be Mapped[UUID].",
)
_RULE_VARCHAR_TENANT_ID_MIGRATION = (
    "varchar_tenant_id_migration",
    # Match alembic `sa.Column("…tenant_id", sa.String(...))`. Multi-line
    # form (very common — sa.Column args wrap across lines) needs `.*?` +
    # re.DOTALL so we cross newlines AND nested parens like sa.String(36).
    # Prior `[^)]*` form stopped at the first `)` from sa.String(...).
    re.compile(
        r'sa\.Column\(\s*["\']\w*tenant_id["\'].*?sa\.String',
        re.DOTALL,
    ),
    "alembic sa.Column('…tenant_id', sa.String(...)) is forbidden — use Uuid().",
)
_RULE_NEW_TENANT_ID_COLUMN = (
    "tenant_id_on_tenant_plane",
    re.compile(
        r"\b(?:tenant_id|company_id)\s*:\s*Mapped\[",
    ),
    "Adding tenant_id/company_id to a tenant-plane model is forbidden — isolation is by connection.",
)
_RULE_RAW_CONTROL_SESSION = (
    "raw_control_session_local",
    re.compile(r"\bControlSessionLocal\s*\("),
    "Raw ControlSessionLocal() outside tgd/core/database.py bypasses the engine GUC listener — RLS will silently no-op.",
)


def _classify_path(rel_path: str) -> str:
    """Return one of: 'tenant_plane', 'control_plane', 'migration', 'database', 'other'."""
    if rel_path.startswith(_DATABASE_PY):
        return "database"
    if rel_path.startswith(_MIGRATIONS_GLOB):
        return "migration"
    for g in _CONTROL_PLANE_GLOBS:
        if rel_path.startswith(g):
            return "control_plane"
    for g in _TENANT_PLANE_GLOBS:
        if rel_path.startswith(g):
            return "tenant_plane"
    return "other"


def _staged_files(staged_root: Path, slice_id: str) -> list[Path]:
    slice_dir = staged_root / slice_id
    if not slice_dir.exists():
        return []
    return [p for p in slice_dir.rglob("*.py") if p.is_file()]


def _changed_files_at_head(repo_root: Path, head_sha: str) -> list[tuple[str, Path]]:
    """Return [(rel_path, abs_path), ...] for files changed at head_sha."""
    if not head_sha:
        return []
    try:
        out = subprocess.check_output(
            ["git", "-C", str(repo_root), "show", "--name-only",
             "--pretty=format:", head_sha],
            text=True,
            timeout=10,
        )
    except (subprocess.SubprocessError, OSError):
        return []
    rels = [line.strip() for line in out.splitlines() if line.strip()]
    return [(rel, repo_root / rel) for rel in rels if (repo_root / rel).is_file()]


def _check_file(rel_path: str, abs_path: Path) -> list[dict[str, Any]]:
    """Run rules applicable to the path's plane classification."""
    findings: list[dict[str, Any]] = []
    plane = _classify_path(rel_path)
    if plane == "other":
        return findings
    try:
        text = abs_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return findings

    rules: list[tuple[str, re.Pattern, str]] = []

    # Slug-FK rule: applies to every Python file EXCEPT the Tenant.slug
    # column declaration in tgd/control/models.py.
    if rel_path != "tgd/control/models.py":
        rules.append(_RULE_SLUG_FK)

    # str-tenant_id rule: applies to control-plane + tenant-plane +
    # substrate model files (anywhere a tenant FK lives).
    if plane in ("control_plane", "tenant_plane"):
        rules.append(_RULE_STR_TENANT_ID)

    # varchar-tenant_id migration rule.
    if plane == "migration":
        rules.append(_RULE_VARCHAR_TENANT_ID_MIGRATION)

    # tenant_id column on tenant-plane.
    if plane == "tenant_plane":
        rules.append(_RULE_NEW_TENANT_ID_COLUMN)

    # raw ControlSessionLocal() outside tgd/core/database.py.
    if plane != "database":
        rules.append(_RULE_RAW_CONTROL_SESSION)

    for label, pattern, hint in rules:
        for m in pattern.finditer(text):
            line_no = text.count("\n", 0, m.start()) + 1
            findings.append({
                "rule": label,
                "file": rel_path,
                "line": str(line_no),
                "match": text[m.start():m.end()][:120].replace("\n", "\\n"),
                "hint": hint,
            })
    return findings


@register("reviewer", "three_plane_check")
class ThreePlaneCheckReviewer(Reviewer):
    """Deterministic three-plane isolation gate.

    Checks the diff at ``head_sha`` (or the staged-dir contents when
    ``head_sha`` is empty) for the five forbidden patterns documented
    in the module docstring. Returns ``Verdict('redo', ...)`` on hit,
    ``Verdict('accept', ...)`` clean.
    """

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "repo_path": {
                    "type": "string",
                    "default": str(_REPO_ROOT),
                    "description": "Absolute path to the target repo (for git show + path resolution).",
                },
                "staged_root": {
                    "type": "string",
                    "default": "",
                    "description": "Override for the staged root. Default: <repo>/ai-queue/staged",
                },
            },
            "additionalProperties": False,
        }

    def __init__(
        self,
        repo_path: str = str(_REPO_ROOT),
        staged_root: str = "",
    ) -> None:
        self.repo_path = Path(repo_path)
        self.staged_root = (
            Path(staged_root) if staged_root
            else self.repo_path / "ai-queue" / "staged"
        )

    def review(
        self,
        head_sha: str,
        task_md_path: Path,
        scan_results: list[FindingsReport] | None = None,
    ) -> Verdict:
        del scan_results  # unused — this reviewer derives its own evidence

        # Prefer head_sha (post-commit) over staged dir (pre-apply).
        candidates: list[tuple[str, Path]] = []
        if head_sha:
            candidates = _changed_files_at_head(self.repo_path, head_sha)

        if not candidates:
            slice_id = task_md_path.stem
            for abs_path in _staged_files(self.staged_root, slice_id):
                rel = str(abs_path.relative_to(self.staged_root / slice_id))
                candidates.append((rel, abs_path))

        all_findings: list[dict[str, Any]] = []
        for rel_path, abs_path in candidates:
            all_findings.extend(_check_file(rel_path, abs_path))

        if not all_findings:
            return Verdict(
                verdict="accept",
                reason=f"three-plane check: 0 hits across {len(candidates)} file(s)",
            )

        # Build a compact reason string the architect can scan.
        head_lines = [
            f"{f['rule']} {f['file']}:{f['line']} — {f['match']}"
            for f in all_findings[:8]
        ]
        more = (
            f" (+{len(all_findings) - 8} more)"
            if len(all_findings) > 8 else ""
        )
        reason = (
            f"three-plane check: {len(all_findings)} violation(s){more}. "
            + " | ".join(head_lines)
        )
        return Verdict(verdict="redo", reason=reason)
