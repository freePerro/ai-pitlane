"""Reusable scan target node.

This scanner-kind does not scan code itself. It emits a small target spec that
downstream scanner nodes can consume to decide which repo path/glob to scan.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from orchestrator.agents import Scanner, ScanScope, register


@dataclass(frozen=True)
class ScanTarget:
    scan_mode: str = "repo"
    scan_path: str = "."
    label: str = "Scan Target"


@register("scanner", "scan_target")
class ScanTargetNode(Scanner):
    """Configuration-only node for selecting scanner input scope."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "label": {
                    "type": "string",
                    "default": "Scan Target",
                    "description": "Human label for this reusable scan target",
                },
                "scan_mode": {
                    "type": "string",
                    "enum": ["repo", "directory", "file", "glob"],
                    "default": "repo",
                    "description": "What downstream scanners should read",
                },
                "scan_path": {
                    "type": "string",
                    "default": ".",
                    "description": "Directory, file, or glob. Relative paths resolve inside the launched repo.",
                },
            },
            "additionalProperties": False,
        }

    def __init__(
        self,
        label: str = "Scan Target",
        scan_mode: str = "repo",
        scan_path: str | Path = ".",
    ) -> None:
        self.label = label or "Scan Target"
        self.scan_mode = scan_mode or "repo"
        self.scan_path = str(scan_path or ".")

    def scan(self, scope: ScanScope) -> Any:
        return ScanTarget(
            scan_mode=self.scan_mode,
            scan_path=self.scan_path,
            label=self.label,
        )
