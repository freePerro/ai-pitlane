"""PO-18 — pip-audit scanner plugin.

Runs `pip-audit --format=json` against the active Python environment
(or a specified requirements.txt) and emits one Finding per CVE.

Registered as kind "pip_audit_cves" under role "scanner".

pip-audit JSON shape (varies by version; both handled):
  [{name, version, vulns: [{id, fix_versions, description}, ...]}, ...]
  OR  {"dependencies": [...]}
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

_DEFAULT_BINARY = "pip-audit"
_DEFAULT_TIMEOUT_S = 180


@register("scanner", "pip_audit_cves")
class PipAuditCVEScanner(Scanner):
    """pip-audit wrapper; scope.files[0] (if present) is used as the
    requirements.txt target; otherwise pip-audit audits the ambient env."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "binary_path":      {"type": "string", "default": _DEFAULT_BINARY},
                "timeout_s":        {"type": "integer", "minimum": 1,
                                     "default": _DEFAULT_TIMEOUT_S},
                "requirements_file": {
                    "type": "string", "default": "",
                    "description": "Optional path to requirements.txt; empty = audit ambient env",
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
        requirements_file: str = "",
        extra_args: list[str] | None = None,
    ) -> None:
        self.binary_path = binary_path
        self.timeout_s = timeout_s
        self.requirements_file = requirements_file
        self.extra_args = list(extra_args or [])

    def scan(self, scope: ScanScope) -> FindingsReport:
        """PO-R3: Use execution_context.get_scan_base() for external-repo support."""
        started = datetime.now(timezone.utc)
        report = FindingsReport(
            findings=[], scanner_kind=self.kind,
            scope_description=scope.describe(), started_at=started,
        )
        scan_base = (
            scope.execution_context.get_scan_base()
            if scope.execution_context else _REPO_ROOT
        )
        cmd = [self.binary_path, "--format=json", *self.extra_args]
        if self.requirements_file:
            cmd += ["-r", str(scan_base / self.requirements_file
                               if not Path(self.requirements_file).is_absolute()
                               else self.requirements_file)]

        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True,
                timeout=self.timeout_s, check=False,
            )
        except FileNotFoundError:
            report.scanner_error = f"pip-audit binary not found: {self.binary_path!r}"
            report.finished_at = datetime.now(timezone.utc)
            return report
        except subprocess.TimeoutExpired:
            report.scanner_error = f"pip-audit timed out after {self.timeout_s}s"
            report.finished_at = datetime.now(timezone.utc)
            return report

        try:
            data = json.loads(proc.stdout) if proc.stdout.strip() else []
        except json.JSONDecodeError as exc:
            report.scanner_error = f"pip-audit JSON parse failed: {exc}"
            report.finished_at = datetime.now(timezone.utc)
            return report

        # Handle both shapes
        pkgs = data.get("dependencies", data) if isinstance(data, dict) else data
        for pkg in pkgs if isinstance(pkgs, list) else []:
            name = pkg.get("name") or pkg.get("package", "")
            version = pkg.get("version", "")
            for vuln in pkg.get("vulns", []):
                fix = vuln.get("fix_versions") or []
                fix_txt = ", ".join(fix) if fix else "no fix available"
                report.findings.append(Finding(
                    severity="high",  # CVEs default to high; refine via aliases later
                    category=vuln.get("id", "cve"),
                    description=f"{name}=={version}: {vuln.get('description', '')}".strip(),
                    fix=f"upgrade to: {fix_txt}",
                    file=self.requirements_file or "<ambient env>",
                    source=self.kind,
                ))

        report.finished_at = datetime.now(timezone.utc)
        return report
