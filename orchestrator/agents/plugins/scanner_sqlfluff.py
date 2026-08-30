"""PO-17 — sqlfluff scanner plugin.

Runs `sqlfluff lint --format=json` on SQL files in the scope and
maps emitted violations into Findings.

Registered as kind "sqlfluff" under role "scanner".

sqlfluff JSON shape:
    [{filepath, violations: [{code, description, line_no, name}, ...]}]
"""
from __future__ import annotations

import json
import logging
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from orchestrator.agents import (
    Finding,
    FindingsReport,
    ScanScope,
    Scanner,
    register,
)
from orchestrator.paths import PATHS

logger = logging.getLogger(__name__)

_REPO_ROOT = PATHS.workspace_root

_DEFAULT_BINARY = "sqlfluff"
_DEFAULT_TIMEOUT_S = 120
_DEFAULT_DIALECT = "postgres"
_SQL_EXTS = {".sql"}


@register("scanner", "sqlfluff")
class SqlfluffScanner(Scanner):
    """sqlfluff wrapper; one subprocess call per scan."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "binary_path": {"type": "string", "default": _DEFAULT_BINARY},
                "timeout_s":   {"type": "integer", "minimum": 1,
                                "default": _DEFAULT_TIMEOUT_S},
                "dialect": {"type": "string", "default": _DEFAULT_DIALECT,
                            "description": "SQL dialect sqlfluff parses against"},
                "extra_args": {"type": "array", "items": {"type": "string"},
                               "default": []},
            },
            "additionalProperties": False,
        }

    def __init__(
        self,
        binary_path: str = _DEFAULT_BINARY,
        timeout_s: int = _DEFAULT_TIMEOUT_S,
        dialect: str = _DEFAULT_DIALECT,
        extra_args: list[str] | None = None,
    ) -> None:
        self.binary_path = binary_path
        self.timeout_s = timeout_s
        self.dialect = dialect
        self.extra_args = list(extra_args or [])

    def _sql_files(self, scope: ScanScope) -> list[Path]:
        """PO-R3: Use execution_context.get_scan_base() for external-repo support."""
        scan_base = (
            scope.execution_context.get_scan_base()
            if scope.execution_context else _REPO_ROOT
        )
        paths: list[Path] = []
        for p in scope.files:
            abs_p = p if p.is_absolute() else scan_base / p
            if abs_p.is_file() and abs_p.suffix.lower() in _SQL_EXTS:
                paths.append(abs_p)
        if scope.directory:
            d = scope.directory if scope.directory.is_absolute() else scan_base / scope.directory
            if d.is_dir():
                for f in sorted(d.rglob("*")):
                    if f.is_file() and f.suffix.lower() in _SQL_EXTS:
                        paths.append(f)
        if scope.glob:
            for f in sorted(scan_base.glob(scope.glob)):
                if f.is_file() and f.suffix.lower() in _SQL_EXTS:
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
        files = self._sql_files(scope)
        if not files:
            report.finished_at = datetime.now(timezone.utc)
            return report

        cmd = [
            self.binary_path, "lint", "--format=json",
            f"--dialect={self.dialect}", *self.extra_args,
            *[str(p) for p in files],
        ]
        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True,
                timeout=self.timeout_s, check=False,
            )
        except FileNotFoundError:
            report.scanner_error = f"sqlfluff binary not found: {self.binary_path!r}"
            report.finished_at = datetime.now(timezone.utc)
            return report
        except subprocess.TimeoutExpired:
            report.scanner_error = f"sqlfluff timed out after {self.timeout_s}s"
            report.finished_at = datetime.now(timezone.utc)
            return report

        try:
            results = json.loads(proc.stdout) if proc.stdout.strip() else []
        except json.JSONDecodeError as exc:
            report.scanner_error = f"sqlfluff JSON parse failed: {exc}"
            report.finished_at = datetime.now(timezone.utc)
            return report

        for result in results:
            file_path = result.get("filepath", "")
            for v in result.get("violations", []):
                report.findings.append(Finding(
                    severity="medium",
                    category=v.get("code") or "sqlfluff",
                    description=v.get("description", ""),
                    file=file_path,
                    line=str(v.get("line_no", "")),
                    source=self.kind,
                ))

        report.finished_at = datetime.now(timezone.utc)
        return report
