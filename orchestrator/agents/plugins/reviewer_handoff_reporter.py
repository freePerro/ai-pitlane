"""Structured handoff reporter reviewer plugin.

Builds a compact markdown handoff from scanner findings so a downstream
master AI (or human operator) gets deterministic context.
"""
from __future__ import annotations

from pathlib import Path
from typing import Literal

from orchestrator.agents import FindingsReport, Verdict, register
from orchestrator.agents.protocols import Reviewer


@register("reviewer", "handoff_reporter")
class HandoffReporterReviewer(Reviewer):
    """Emit a structured handoff report with deterministic verdicting.

    Config:
    - block_on: severities that force verdict='blocked' (default: ['blocker'])
    - redo_on: severities that force verdict='redo' (default: ['high', 'medium'])
    - max_findings_in_body: cap number of rendered findings in q_block_body
      (default: 25)
    """

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "block_on": {
                    "type": "array",
                    "items": {"type": "string"},
                    "default": ["blocker"],
                },
                "redo_on": {
                    "type": "array",
                    "items": {"type": "string"},
                    "default": ["high", "medium"],
                },
                "max_findings_in_body": {
                    "type": "integer",
                    "minimum": 1,
                    "default": 25,
                },
            },
            "additionalProperties": True,
        }

    def __init__(
        self,
        *,
        block_on: list[str] | None = None,
        redo_on: list[str] | None = None,
        max_findings_in_body: int = 25,
    ) -> None:
        self.block_on = {s.lower() for s in (block_on or ["blocker"])}
        self.redo_on = {s.lower() for s in (redo_on or ["high", "medium"])}
        self.max_findings_in_body = max(1, int(max_findings_in_body))

    def review(
        self,
        head_sha: str,
        task_md_path: Path,
        scan_results: list[FindingsReport] | None = None,
    ) -> Verdict:
        reports = list(scan_results or [])
        findings = [f for report in reports for f in report.findings]

        counts: dict[str, int] = {}
        for finding in findings:
            sev = str(finding.severity).lower()
            counts[sev] = counts.get(sev, 0) + 1

        has_block = any(sev in self.block_on for sev in counts)
        has_redo = any(sev in self.redo_on for sev in counts)

        if has_block:
            verdict = "blocked"
        elif has_redo:
            verdict = "redo"
        else:
            verdict = "accept"

        verdict_label: Literal["accept", "redo", "blocked"]
        if verdict == "blocked":
            verdict_label = "blocked"
        elif verdict == "redo":
            verdict_label = "redo"
        else:
            verdict_label = "accept"

        return Verdict(
            verdict=verdict_label,
            reason=self._reason(verdict_label, counts, reports),
            q_block_body=self._handoff_body(head_sha, task_md_path, reports, counts),
            scanner_findings=reports,
        )

    def _reason(
        self,
        verdict: str,
        counts: dict[str, int],
        reports: list[FindingsReport],
    ) -> str:
        ordered = ["blocker", "high", "medium", "low", "nit"]
        summary = ", ".join(
            f"{sev}:{counts[sev]}" for sev in ordered if counts.get(sev, 0)
        ) or "no findings"
        return (
            f"handoff_reporter {verdict}: reports={len(reports)}, "
            f"findings={sum(counts.values())}, {summary}"
        )

    def _handoff_body(
        self,
        head_sha: str,
        task_md_path: Path,
        reports: list[FindingsReport],
        counts: dict[str, int],
    ) -> str:
        ordered = ["blocker", "high", "medium", "low", "nit"]
        sev_line = ", ".join(
            f"{sev}={counts[sev]}" for sev in ordered if counts.get(sev, 0)
        ) or "none"

        lines: list[str] = [
            "# Handoff Summary",
            f"- head_sha: {head_sha}",
            f"- task_md_path: {task_md_path}",
            f"- reports: {len(reports)}",
            f"- severities: {sev_line}",
            "",
            "## Scanner Errors",
        ]

        had_error = False
        for report in reports:
            if report.scanner_error:
                had_error = True
                lines.append(
                    f"- {report.scanner_kind or 'unknown'}: {report.scanner_error}",
                )
        if not had_error:
            lines.append("- none")

        lines.append("")
        lines.append("## Findings (top)")

        emitted = 0
        for report in reports:
            for finding in report.findings:
                if emitted >= self.max_findings_in_body:
                    break
                where = f" ({finding.file}:{finding.line})" if finding.file else ""
                lines.append(
                    f"- [{finding.severity}] {finding.category}: "
                    f"{finding.description}{where}",
                )
                emitted += 1
            if emitted >= self.max_findings_in_body:
                break

        if emitted == 0:
            lines.append("- none")

        remaining = sum(len(r.findings) for r in reports) - emitted
        if remaining > 0:
            lines.append(f"- ... {remaining} more finding(s) omitted")

        return "\n".join(lines)
