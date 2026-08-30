"""Master aggregator reviewer plugin.

Combines findings from multiple upstream scanners and emits a single
verdict suitable for driving a downstream implementer or supervisor.
"""
from __future__ import annotations

from pathlib import Path

from orchestrator.agents import FindingsReport, Verdict, register
from orchestrator.agents.protocols import Reviewer


@register("reviewer", "master_aggregator")
class MasterAggregatorReviewer(Reviewer):
    """Deterministic fan-in reviewer for multi-scanner graphs.

    Config:
    - block_on: list[str] severities that force verdict='blocked'
      default: ['blocker']
    - redo_on: list[str] severities that force verdict='redo' when no block
      default: ['high', 'medium']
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
                    "description": "Severities that cause blocked verdict",
                },
                "redo_on": {
                    "type": "array",
                    "items": {"type": "string"},
                    "default": ["high", "medium"],
                    "description": "Severities that cause redo verdict",
                },
            },
            "additionalProperties": True,
        }

    def __init__(self, *, block_on: list[str] | None = None, redo_on: list[str] | None = None) -> None:
        self.block_on = {s.lower() for s in (block_on or ["blocker"])}
        self.redo_on = {s.lower() for s in (redo_on or ["high", "medium"])}

    def review(
        self,
        head_sha: str,
        task_md_path: Path,
        scan_results: list[FindingsReport] | None = None,
    ) -> Verdict:
        reports = list(scan_results or [])
        findings = [f for r in reports for f in r.findings]
        counts: dict[str, int] = {}
        for f in findings:
            sev = str(f.severity).lower()
            counts[sev] = counts.get(sev, 0) + 1

        has_block = any(sev in self.block_on for sev in counts)
        has_redo = any(sev in self.redo_on for sev in counts)

        if has_block:
            return Verdict(
                verdict="blocked",
                reason=self._reason("blocked", counts, reports),
                scanner_findings=reports,
            )
        if has_redo:
            return Verdict(
                verdict="redo",
                reason=self._reason("redo", counts, reports),
                scanner_findings=reports,
            )
        return Verdict(
            verdict="accept",
            reason=self._reason("accept", counts, reports),
            scanner_findings=reports,
        )

    def _reason(self, verdict: str, counts: dict[str, int], reports: list[FindingsReport]) -> str:
        ordered = ["blocker", "high", "medium", "low", "nit"]
        parts = [f"{sev}:{counts[sev]}" for sev in ordered if counts.get(sev, 0) > 0]
        breakdown = ", ".join(parts) if parts else "no findings"
        return (
            f"master_aggregator {verdict}: reports={len(reports)}, "
            f"findings={sum(counts.values())}, {breakdown}"
        )
