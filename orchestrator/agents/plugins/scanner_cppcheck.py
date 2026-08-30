"""PO-15 — cppcheck scanner plugin.

Runs `cppcheck --enable=<...> --xml` against C/C++ files in the scope
and parses the XML report into Findings.

Registered as kind "cppcheck" under role "scanner".

cppcheck severity → Finding severity:
    error       → high
    warning     → medium
    style       → low
    performance → low
    information → nit
    portability → low
"""
from __future__ import annotations

import logging
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from xml.etree import ElementTree as ET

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

_DEFAULT_BINARY = "cppcheck"
_DEFAULT_TIMEOUT_S = 120
_DEFAULT_ENABLE = "warning,style,performance,portability"
_C_EXTS = {".c", ".cpp", ".cc", ".cxx", ".h", ".hpp", ".hh", ".hxx"}

_SEVERITY_MAP: dict[str, Severity] = {
    "error":       "high",
    "warning":     "medium",
    "style":       "low",
    "performance": "low",
    "portability": "low",
    "information": "nit",
}


@register("scanner", "cppcheck")
class CppcheckScanner(Scanner):
    """cppcheck wrapper; one subprocess call per scan."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "binary_path": {
                    "type": "string", "default": _DEFAULT_BINARY,
                    "description": "Path to the cppcheck executable",
                },
                "timeout_s": {
                    "type": "integer", "minimum": 1, "default": _DEFAULT_TIMEOUT_S,
                    "description": "Overall subprocess timeout in seconds",
                },
                "enable": {
                    "type": "string", "default": _DEFAULT_ENABLE,
                    "description": "Comma-separated --enable= categories",
                },
            },
            "additionalProperties": False,
        }

    def __init__(
        self,
        binary_path: str = _DEFAULT_BINARY,
        timeout_s: int = _DEFAULT_TIMEOUT_S,
        enable: str = _DEFAULT_ENABLE,
    ) -> None:
        self.binary_path = binary_path
        self.timeout_s = timeout_s
        self.enable = enable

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
                paths.append(d)   # cppcheck accepts a directory arg
        if scope.glob:
            for f in sorted(scan_base.glob(scope.glob)):
                if f.is_file() and f.suffix.lower() in _C_EXTS:
                    paths.append(f)
        # Dedupe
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
        paths = self._c_files_in_scope(scope)
        if not paths:
            report.finished_at = datetime.now(timezone.utc)
            return report

        cmd = [
            self.binary_path,
            f"--enable={self.enable}",
            "--xml", "--xml-version=2",
            *[str(p) for p in paths],
        ]
        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True,
                timeout=self.timeout_s, check=False,
            )
        except FileNotFoundError:
            report.scanner_error = f"cppcheck binary not found: {self.binary_path!r}"
            report.finished_at = datetime.now(timezone.utc)
            return report
        except subprocess.TimeoutExpired:
            report.scanner_error = f"cppcheck timed out after {self.timeout_s}s"
            report.finished_at = datetime.now(timezone.utc)
            return report

        # cppcheck writes its XML report to stderr, human output to stdout.
        xml_text = proc.stderr or proc.stdout
        try:
            root = ET.fromstring(xml_text) if xml_text.strip() else None
        except ET.ParseError as exc:
            report.scanner_error = f"cppcheck XML parse failed: {exc}"
            report.finished_at = datetime.now(timezone.utc)
            return report

        if root is not None:
            for err in root.findall(".//error"):
                severity = _SEVERITY_MAP.get(err.get("severity", ""), "low")
                msg = err.get("msg", "") or err.get("verbose", "")
                category = err.get("id", "cppcheck")
                loc = err.find("location")
                file_path = loc.get("file") if loc is not None else ""
                line_no = loc.get("line") if loc is not None else ""
                report.findings.append(Finding(
                    severity=severity, category=category,
                    description=msg, file=file_path or "", line=line_no or "",
                    source=self.kind,
                ))

        report.finished_at = datetime.now(timezone.utc)
        return report
