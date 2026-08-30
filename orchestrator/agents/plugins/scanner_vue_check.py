"""PO-16 — Vue type-check scanner plugin.

Runs `vue-tsc --noEmit` (or configurable alternative) from the project
root and maps TypeScript compilation errors to Findings.

Registered as kind "vue_check" under role "scanner".

vue-tsc output format (one-per-line):
    <path>(<line>,<col>): error TS<code>: <message>
"""
from __future__ import annotations

import logging
import re
import subprocess
from datetime import datetime, timezone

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

_DEFAULT_BINARY = "vue-tsc"
_DEFAULT_TIMEOUT_S = 180
_DEFAULT_ARGS = ["--noEmit"]

# <path>(<line>,<col>): error TS<code>: <message>
_DIAG_RE = re.compile(
    r"^(?P<path>[^(]+)\((?P<line>\d+),\d+\):\s+"
    r"error\s+TS(?P<code>\d+):\s+(?P<msg>.*)$"
)


@register("scanner", "vue_check")
class VueCheckScanner(Scanner):
    """vue-tsc wrapper; invokes once per scan at the cwd."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "binary_path": {"type": "string", "default": _DEFAULT_BINARY},
                "timeout_s":   {"type": "integer", "minimum": 1,
                                "default": _DEFAULT_TIMEOUT_S},
                "cwd": {
                    "type": "string", "default": "tgd/frontend",
                    "description": "Directory to run vue-tsc in (tsconfig root)",
                },
                "extra_args": {
                    "type": "array", "items": {"type": "string"},
                    "default": _DEFAULT_ARGS,
                    "description": "CLI args passed to vue-tsc",
                },
            },
            "additionalProperties": False,
        }

    def __init__(
        self,
        binary_path: str = _DEFAULT_BINARY,
        timeout_s: int = _DEFAULT_TIMEOUT_S,
        cwd: str = "tgd/frontend",
        extra_args: list[str] | None = None,
    ) -> None:
        self.binary_path = binary_path
        self.timeout_s = timeout_s
        self.cwd = cwd
        self.extra_args = list(extra_args or _DEFAULT_ARGS)

    def scan(self, scope: ScanScope) -> FindingsReport:
        # vue-tsc is project-wide — scope.describe goes into the report
        # but doesn't subset the work. (A filtered scan would require a
        # separate tsconfig; skip for MVP.)
        started = datetime.now(timezone.utc)
        report = FindingsReport(
            findings=[], scanner_kind=self.kind,
            scope_description=scope.describe(), started_at=started,
        )
        cwd_abs = _REPO_ROOT / self.cwd
        if not cwd_abs.is_dir():
            report.scanner_error = f"vue_check cwd {self.cwd!r} does not exist"
            report.finished_at = datetime.now(timezone.utc)
            return report

        try:
            proc = subprocess.run(
                [self.binary_path, *self.extra_args],
                cwd=cwd_abs,
                capture_output=True, text=True,
                timeout=self.timeout_s, check=False,
            )
        except FileNotFoundError:
            report.scanner_error = f"vue-tsc binary not found: {self.binary_path!r}"
            report.finished_at = datetime.now(timezone.utc)
            return report
        except subprocess.TimeoutExpired:
            report.scanner_error = f"vue-tsc timed out after {self.timeout_s}s"
            report.finished_at = datetime.now(timezone.utc)
            return report

        # vue-tsc writes errors to stdout (most) and stderr (some)
        for line in (proc.stdout + "\n" + proc.stderr).splitlines():
            m = _DIAG_RE.match(line.strip())
            if not m:
                continue
            report.findings.append(Finding(
                severity="high",  # compile errors block builds
                category=f"TS{m.group('code')}",
                description=m.group("msg"),
                file=m.group("path"),
                line=m.group("line"),
                source=self.kind,
            ))

        report.finished_at = datetime.now(timezone.utc)
        return report
