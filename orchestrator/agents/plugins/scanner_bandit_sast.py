"""PO-18 — Bandit SAST scanner plugin.

Runs `bandit -f json -r <paths>` on Python files in the scope and
maps each emitted result to a Finding.

Registered as kind "bandit_sast" under role "scanner".

Bandit JSON shape:
    {"results": [{filename, issue_severity, issue_text, line_number,
                  test_id, test_name}, ...]}

issue_severity → Finding.severity: HIGH → high, MEDIUM → medium,
LOW → low, UNDEFINED → low.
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
    Severity,
    register,
)
from orchestrator.paths import PATHS

logger = logging.getLogger(__name__)

_REPO_ROOT = PATHS.workspace_root

_DEFAULT_BINARY = "bandit"
_DEFAULT_TIMEOUT_S = 120
_PY_EXTS = {".py"}

_SEV: dict[str, Severity] = {
    "HIGH": "high", "MEDIUM": "medium", "LOW": "low", "UNDEFINED": "low",
}


@register("scanner", "bandit_sast")
class BanditSASTScanner(Scanner):
    """Bandit SAST wrapper; one subprocess call per scan."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "binary_path": {"type": "string", "default": _DEFAULT_BINARY},
                "timeout_s":   {"type": "integer", "minimum": 1,
                                "default": _DEFAULT_TIMEOUT_S},
                "extra_args":  {"type": "array", "items": {"type": "string"},
                                "default": []},
            },
            "additionalProperties": False,
        }

    def __init__(
        self,
        binary_path: str = _DEFAULT_BINARY,
        timeout_s: int = _DEFAULT_TIMEOUT_S,
        extra_args: list[str] | None = None,
    ) -> None:
        self.binary_path = binary_path
        self.timeout_s = timeout_s
        self.extra_args = list(extra_args or [])

    def _py_paths(self, scope: ScanScope) -> list[Path]:
        """PO-R3: Use execution_context.get_scan_base() for external-repo support."""
        scan_base = (
            scope.execution_context.get_scan_base()
            if scope.execution_context else _REPO_ROOT
        )
        paths: list[Path] = []
        for p in scope.files:
            abs_p = p if p.is_absolute() else scan_base / p
            if abs_p.is_file() and abs_p.suffix.lower() in _PY_EXTS:
                paths.append(abs_p)
        if scope.directory:
            d = scope.directory if scope.directory.is_absolute() else scan_base / scope.directory
            if d.is_dir():
                paths.append(d)
        if scope.glob:
            for f in sorted(scan_base.glob(scope.glob)):
                if f.is_file() and f.suffix.lower() in _PY_EXTS:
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
        paths = self._py_paths(scope)
        if not paths:
            report.finished_at = datetime.now(timezone.utc)
            return report

        cmd = [self.binary_path, "-f", "json", "-r",
               *self.extra_args, *[str(p) for p in paths]]
        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True,
                timeout=self.timeout_s, check=False,
            )
        except FileNotFoundError:
            report.scanner_error = f"bandit binary not found: {self.binary_path!r}"
            report.finished_at = datetime.now(timezone.utc)
            return report
        except subprocess.TimeoutExpired:
            report.scanner_error = f"bandit timed out after {self.timeout_s}s"
            report.finished_at = datetime.now(timezone.utc)
            return report

        try:
            data = json.loads(proc.stdout) if proc.stdout.strip() else {}
        except json.JSONDecodeError as exc:
            report.scanner_error = f"bandit JSON parse failed: {exc}"
            report.finished_at = datetime.now(timezone.utc)
            return report

        for r in data.get("results", []):
            report.findings.append(Finding(
                severity=_SEV.get(r.get("issue_severity", "LOW"), "low"),
                category=r.get("test_id") or r.get("test_name") or "bandit",
                description=r.get("issue_text", ""),
                file=r.get("filename", ""),
                line=str(r.get("line_number", "")),
                source=self.kind,
            ))

        report.finished_at = datetime.now(timezone.utc)
        return report
