"""PO-17 — migration safety scanner plugin.

Pure-Python scanner over Alembic/SQL migration files. Flags dangerous
DDL patterns that historically cause production outages:

  - DROP TABLE / DROP COLUMN without preceding rename-or-deprecate cycle
  - ALTER TABLE ... SET NOT NULL without a default or backfill
  - ALTER TABLE ... ADD COLUMN NOT NULL without DEFAULT (Postgres locks)
  - Non-concurrent CREATE INDEX on large tables
  - RENAME TABLE / RENAME COLUMN (requires coordinated deploy)
  - TRUNCATE (wipe)

Registered as kind "migration_safety" under role "scanner".

Zero external dependencies — runs locally, in-process.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from pathlib import Path

from orchestrator.agents import (
    Finding,
    FindingsReport,
    ScanScope,
    Scanner,
    Severity,
    register,
)
from orchestrator.paths import PATHS

logger = logging.getLogger(__name__)

_REPO_ROOT = PATHS.workspace_root

_MIGRATION_EXTS = {".sql", ".py"}


# (pattern, severity, category, description)
_PATTERNS: list[tuple[re.Pattern[str], Severity, str, str]] = [
    (re.compile(r"\bdrop\s+table\b", re.I), "high", "drop_table",
     "DROP TABLE — prefer rename-to-_deprecated + drop in a later migration"),
    (re.compile(r"\bdrop\s+column\b", re.I), "high", "drop_column",
     "DROP COLUMN — downstream readers may still select it"),
    (re.compile(r"\btruncate\b", re.I), "high", "truncate",
     "TRUNCATE wipes data — use DELETE with explicit WHERE if intentional"),
    (re.compile(r"\balter\s+table\b.*\brename\s+to\b", re.I | re.S), "high",
     "rename_table",
     "RENAME TABLE — requires coordinated app-code deploy"),
    (re.compile(r"\brename\s+column\b", re.I), "medium", "rename_column",
     "RENAME COLUMN — readers/writers must be updated in the same cycle"),
    (re.compile(r"\bset\s+not\s+null\b", re.I), "medium", "set_not_null",
     "SET NOT NULL — require a backfill + default before this runs"),
    (re.compile(r"\badd\s+column\b.*\bnot\s+null\b(?!.*\bdefault\b)",
                re.I | re.S), "high", "add_not_null_no_default",
     "ADD COLUMN NOT NULL without DEFAULT — Postgres takes AccessExclusiveLock"),
    (re.compile(r"\bcreate\s+index\b(?!\s+concurrently)", re.I), "medium",
     "create_index_blocking",
     "CREATE INDEX without CONCURRENTLY — locks the table on Postgres"),
]


@register("scanner", "migration_safety")
class MigrationSafetyScanner(Scanner):
    """Pattern-match dangerous DDL in migration files."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "extensions": {
                    "type": "array", "items": {"type": "string"},
                    "default": sorted(_MIGRATION_EXTS),
                    "description": "File extensions treated as migrations",
                },
            },
            "additionalProperties": False,
        }

    def __init__(
        self,
        extensions: list[str] | None = None,
    ) -> None:
        self.extensions = set(
            e.lower() if e.startswith(".") else f".{e.lower()}"
            for e in (extensions or _MIGRATION_EXTS)
        )

    def _migration_files(self, scope: ScanScope) -> list[Path]:
        """PO-R3: Use execution_context.get_scan_base() for external-repo support."""
        scan_base = (
            scope.execution_context.get_scan_base()
            if scope.execution_context else _REPO_ROOT
        )
        paths: list[Path] = []
        for p in scope.files:
            abs_p = p if p.is_absolute() else scan_base / p
            if abs_p.is_file() and abs_p.suffix.lower() in self.extensions:
                paths.append(abs_p)
        if scope.directory:
            d = scope.directory if scope.directory.is_absolute() else scan_base / scope.directory
            if d.is_dir():
                for f in sorted(d.rglob("*")):
                    if f.is_file() and f.suffix.lower() in self.extensions:
                        paths.append(f)
        if scope.glob:
            for f in sorted(scan_base.glob(scope.glob)):
                if f.is_file() and f.suffix.lower() in self.extensions:
                    paths.append(f)
        seen: set[Path] = set()
        out: list[Path] = []
        for p in paths:
            rp = p.resolve()
            if rp not in seen:
                seen.add(rp)
                out.append(p)
        return out

    def scan(self, scope: ScanScope) -> FindingsReport:
        started = datetime.now(timezone.utc)
        report = FindingsReport(
            findings=[], scanner_kind=self.kind,
            scope_description=scope.describe(), started_at=started,
        )
        for f in self._migration_files(scope):
            try:
                text = f.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                report.findings.append(Finding(
                    severity="low", category="read_error",
                    description=f"read failed: {exc}", file=str(f),
                    source=self.kind,
                ))
                continue
            for line_no, line in enumerate(text.splitlines(), start=1):
                for pat, sev, cat, msg in _PATTERNS:
                    if pat.search(line):
                        report.findings.append(Finding(
                            severity=sev, category=cat,
                            description=msg,
                            file=str(f), line=str(line_no),
                            source=self.kind,
                        ))
        report.finished_at = datetime.now(timezone.utc)
        return report
