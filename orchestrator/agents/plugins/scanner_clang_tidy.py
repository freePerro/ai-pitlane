"""PO-15 — clang-tidy scanner plugin.

Runs `clang-tidy` on C/C++ files in the scope and maps each emitted
diagnostic line into a Finding. Zero side effects outside subprocess
invocation.

Registered as kind "clang_tidy" under role "scanner".

clang-tidy output format (one-per-line):
    <path>:<line>:<col>: <level>: <message> [<check>]

Level → severity mapping:
    error    → high
    warning  → medium
    note     → low
"""
from __future__ import annotations

import logging
import re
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

_DEFAULT_BINARY = "clang-tidy"
_DEFAULT_TIMEOUT_S = 60
_C_EXTS = {".c", ".cpp", ".cc", ".cxx", ".h", ".hpp", ".hh", ".hxx"}

# path:line:col: level: message [check-name]
_DIAG_RE = re.compile(
    r"^(?P<path>[^:]+):(?P<line>\d+):\d+:\s+"
    r"(?P<level>error|warning|note):\s+(?P<msg>.*?)(?:\s+\[(?P<check>[^\]]+)\])?$"
)

_SEVERITY_MAP: dict[str, Severity] = {
    "error": "high", "warning": "medium", "note": "low",
}


@register("scanner", "clang_tidy")
class ClangTidyScanner(Scanner):
    """clang-tidy wrapper for C/C++ source files."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "binary_path": {
                    "type": "string",
                    "default": _DEFAULT_BINARY,
                    "description": "Path to the clang-tidy executable",
                },
                "timeout_s": {
                    "type": "integer", "minimum": 1, "default": _DEFAULT_TIMEOUT_S,
                    "description": "Per-file timeout in seconds",
                },
                "extra_args": {
                    "type": "array", "items": {"type": "string"}, "default": [],
                    "description": "Extra CLI args passed after the file path",
                },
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

    def _c_files_in_scope(self, scope: ScanScope) -> list[Path]:
        """PO-R3: Use execution_context.get_scan_base() for external-repo support."""
        scan_base = (
            scope.execution_context.get_scan_base()
            if scope.execution_context else _REPO_ROOT
        )
        paths: list[Path] = []
        for p in scope.files:
            abs_p = p if p.is_absolute() else scan_base / p
            if abs_p.is_file() and abs_p.suffix.lower() in _C_EXTS:
                paths.append(abs_p)
        if scope.directory:
            d = scope.directory if scope.directory.is_absolute() else scan_base / scope.directory
            if d.is_dir():
                for f in sorted(d.rglob("*")):
                    if f.is_file() and f.suffix.lower() in _C_EXTS:
                        paths.append(f)
        if scope.glob:
            for f in sorted(scan_base.glob(scope.glob)):
                if f.is_file() and f.suffix.lower() in _C_EXTS:
                    paths.append(f)
        # Dedupe preserving order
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
            findings=[],
            scanner_kind=self.kind,
            scope_description=scope.describe(),
            started_at=started,
        )
        files = self._c_files_in_scope(scope)
        if not files:
            report.finished_at = datetime.now(timezone.utc)
            return report

        for f in files:
            try:
                proc = subprocess.run(
                    [self.binary_path, str(f), *self.extra_args],
                    capture_output=True, text=True,
                    timeout=self.timeout_s, check=False,
                )
            except FileNotFoundError:
                report.scanner_error = (
                    f"clang-tidy binary not found: {self.binary_path!r}"
                )
                break
            except subprocess.TimeoutExpired:
                report.findings.append(Finding(
                    severity="medium",
                    category="timeout",
                    description=f"clang-tidy timed out after {self.timeout_s}s",
                    file=str(f), source=self.kind,
                ))
                continue

            for line in proc.stdout.splitlines():
                m = _DIAG_RE.match(line.strip())
                if not m:
                    continue
                report.findings.append(Finding(
                    severity=_SEVERITY_MAP.get(m.group("level"), "low"),
                    category=m.group("check") or "clang-tidy",
                    description=m.group("msg"),
                    file=m.group("path"),
                    line=m.group("line"),
                    source=self.kind,
                ))

        report.finished_at = datetime.now(timezone.utc)
        return report
