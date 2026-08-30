"""PO-16 — ESLint scanner plugin.

Runs `eslint --format=json` on JS/TS/Vue files in the scope and maps
each emitted message into a Finding.

Registered as kind "eslint" under role "scanner".

ESLint JSON shape:
    [{filePath, messages: [{severity, message, line, ruleId}, ...]}, ...]
severity 2 = error → medium, 1 = warning → low.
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

_DEFAULT_BINARY = "eslint"
_DEFAULT_TIMEOUT_S = 120
_JS_EXTS = {".js", ".jsx", ".ts", ".tsx", ".vue", ".mjs", ".cjs"}


@register("scanner", "eslint")
class ESLintScanner(Scanner):
    """ESLint wrapper; one subprocess call per scan."""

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

    def _files_in_scope(self, scope: ScanScope) -> list[Path]:
        """PO-R3: Use execution_context.get_scan_base() for external-repo support."""
        scan_base = (
            scope.execution_context.get_scan_base()
            if scope.execution_context else _REPO_ROOT
        )
        paths: list[Path] = []
        for p in scope.files:
            abs_p = p if p.is_absolute() else scan_base / p
            if abs_p.is_file() and abs_p.suffix.lower() in _JS_EXTS:
                paths.append(abs_p)
        if scope.directory:
            d = scope.directory if scope.directory.is_absolute() else scan_base / scope.directory
            if d.is_dir():
                paths.append(d)
        if scope.glob:
            for f in sorted(scan_base.glob(scope.glob)):
                if f.is_file() and f.suffix.lower() in _JS_EXTS:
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
        targets = self._files_in_scope(scope)
        if not targets:
            report.finished_at = datetime.now(timezone.utc)
            return report

        cmd = [self.binary_path, "--format=json", *self.extra_args,
               *[str(p) for p in targets]]
        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True,
                timeout=self.timeout_s, check=False,
            )
        except FileNotFoundError:
            report.scanner_error = f"eslint binary not found: {self.binary_path!r}"
            report.finished_at = datetime.now(timezone.utc)
            return report
        except subprocess.TimeoutExpired:
            report.scanner_error = f"eslint timed out after {self.timeout_s}s"
            report.finished_at = datetime.now(timezone.utc)
            return report

        # ESLint prints JSON to stdout even on non-zero exit (lints failed).
        try:
            results = json.loads(proc.stdout) if proc.stdout.strip() else []
        except json.JSONDecodeError as exc:
            report.scanner_error = f"eslint JSON parse failed: {exc}"
            report.finished_at = datetime.now(timezone.utc)
            return report

        for result in results:
            file_path = result.get("filePath", "")
            for msg in result.get("messages", []):
                sev_num = msg.get("severity", 1)
                severity = "medium" if sev_num == 2 else "low"
                report.findings.append(Finding(
                    severity=severity,
                    category=msg.get("ruleId") or "eslint",
                    description=msg.get("message", ""),
                    file=file_path,
                    line=str(msg.get("line", "")),
                    source=self.kind,
                ))

        report.finished_at = datetime.now(timezone.utc)
        return report
