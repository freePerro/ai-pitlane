"""PO-18 — Semgrep scanner plugin.

Runs `semgrep --json --config=<rules>` against the scope and maps
each match to a Finding.

Registered as kind "semgrep" under role "scanner".

Semgrep JSON shape:
    {"results": [{check_id, path, start: {line}, extra: {message, severity}}]}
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

_DEFAULT_BINARY = "semgrep"
_DEFAULT_TIMEOUT_S = 300
_DEFAULT_CONFIG = "auto"

_SEV: dict[str, Severity] = {"ERROR": "high", "WARNING": "medium", "INFO": "low"}


@register("scanner", "semgrep")
class SemgrepScanner(Scanner):
    """Semgrep wrapper; one subprocess call per scan."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "binary_path": {"type": "string", "default": _DEFAULT_BINARY},
                "timeout_s":   {"type": "integer", "minimum": 1,
                                "default": _DEFAULT_TIMEOUT_S},
                "config": {
                    "type": "string", "default": _DEFAULT_CONFIG,
                    "description": "semgrep --config value (ruleset URI, "
                                   "path, or 'auto')",
                },
                "extra_args": {"type": "array", "items": {"type": "string"},
                               "default": []},
            },
            "additionalProperties": False,
        }

    def __init__(
        self,
        binary_path: str = _DEFAULT_BINARY,
        timeout_s: int = _DEFAULT_TIMEOUT_S,
        config: str = _DEFAULT_CONFIG,
        extra_args: list[str] | None = None,
    ) -> None:
        self.binary_path = binary_path
        self.timeout_s = timeout_s
        self.config = config
        self.extra_args = list(extra_args or [])

    def _scope_paths(self, scope: ScanScope) -> list[Path]:
        """PO-R3: Use execution_context.get_scan_base() for external-repo support."""
        scan_base = (
            scope.execution_context.get_scan_base()
            if scope.execution_context else _REPO_ROOT
        )
        paths: list[Path] = []
        for p in scope.files:
            abs_p = p if p.is_absolute() else scan_base / p
            if abs_p.exists():
                paths.append(abs_p)
        if scope.directory:
            d = scope.directory if scope.directory.is_absolute() else scan_base / scope.directory
            if d.is_dir():
                paths.append(d)
        if scope.glob:
            for f in sorted(scan_base.glob(scope.glob)):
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
        paths = self._scope_paths(scope)
        if not paths:
            report.finished_at = datetime.now(timezone.utc)
            return report

        # Run semgrep from the repo root. Two effects:
        # 1. Relative --config paths resolve from the repo (cleaner UX).
        # 2. semgrep emits check_ids namespaced relative to cwd
        #    (e.g. "src.tools.py-except-pass") instead of an absolute
        #    path-based id.
        scan_base = (
            scope.execution_context.get_scan_base()
            if scope.execution_context else _REPO_ROOT
        )
        cwd = str(scan_base) if scan_base and Path(scan_base).is_dir() else None

        cmd = [
            self.binary_path, "--json", "--quiet",
            f"--config={self.config}",
            *self.extra_args,
            *[str(p) for p in paths],
        ]
        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True,
                timeout=self.timeout_s, check=False, cwd=cwd,
            )
        except FileNotFoundError:
            report.scanner_error = f"semgrep binary not found: {self.binary_path!r}"
            report.finished_at = datetime.now(timezone.utc)
            return report
        except subprocess.TimeoutExpired:
            report.scanner_error = f"semgrep timed out after {self.timeout_s}s"
            report.finished_at = datetime.now(timezone.utc)
            return report

        try:
            data = json.loads(proc.stdout) if proc.stdout.strip() else {}
        except json.JSONDecodeError as exc:
            report.scanner_error = f"semgrep JSON parse failed: {exc}"
            report.finished_at = datetime.now(timezone.utc)
            return report

        for r in data.get("results", []):
            extra = r.get("extra", {})
            sev_raw = str(extra.get("severity", "WARNING")).upper()
            start = r.get("start", {})
            report.findings.append(Finding(
                severity=_SEV.get(sev_raw, "medium"),
                category=r.get("check_id") or "semgrep",
                description=extra.get("message", ""),
                file=r.get("path", ""),
                line=str(start.get("line", "")),
                source=self.kind,
            ))

        report.finished_at = datetime.now(timezone.utc)
        return report
