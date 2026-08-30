"""Red Team Gemma verifier.

Consumes candidate scanner findings and asks the main local Gemma model to
verify them. The markdown report body is returned in the Verdict so a separate
file-output node can decide where to persist it.
"""
from __future__ import annotations

from pathlib import Path

from orchestrator.agents import FindingsReport, Verdict, register
from orchestrator.agents.plugins.reviewer_red_team_report_writer import (
    RedTeamReportWriter,
    _render_report,
    _verdict_for,
)


@register("reviewer", "red_team_gemma_verifier")
class RedTeamGemmaVerifier(RedTeamReportWriter):
    """Verify local_5060 findings without writing files."""

    @classmethod
    def config_schema(cls) -> dict:
        schema = super().config_schema()
        schema["properties"].pop("report_path", None)
        return schema

    def review(
        self,
        head_sha: str,
        task_md_path: Path,
        scan_results: list[FindingsReport] | None = None,
    ) -> Verdict:
        from datetime import datetime, timezone

        reports = list(scan_results or [])
        candidate_findings = [f for report in reports for f in report.findings]
        scanner_errors = [
            f"{report.scanner_kind}: {report.scanner_error}"
            for report in reports
            if report.scanner_error
        ]

        verifier_error: str | None = None
        try:
            parsed = self._verify_with_gemma(reports)
            from orchestrator.agents.plugins.reviewer_red_team_report_writer import (
                _normalize_verified_findings,
            )

            verified = _normalize_verified_findings(parsed.get("verified_findings"))
            summary = str(parsed.get("summary") or "").strip()
        except Exception as exc:  # noqa: BLE001 - return a review artifact
            from orchestrator.agents.plugins.reviewer_red_team_report_writer import (
                _candidate_to_verified,
            )

            verifier_error = f"{type(exc).__name__}: {exc}"
            verified = [_candidate_to_verified(f) for f in candidate_findings]
            summary = "Gemma verification failed; report contains unverified 5060 findings."

        report_text = _render_report(
            generated_at=datetime.now(timezone.utc),
            head_sha=head_sha,
            task_md_path=task_md_path,
            reports=reports,
            verified_findings=verified,
            summary=summary,
            scanner_errors=scanner_errors,
            verifier_error=verifier_error,
        )
        verdict = _verdict_for(verified, scanner_errors, verifier_error)
        active_count = sum(
            1 for finding in verified
            if finding.get("status") != "rejected"
        )
        suffix = f"; verifier_error={verifier_error}" if verifier_error else ""
        reason = (
            f"red_team_gemma_verifier {verdict}: verified "
            f"{active_count} active finding(s); file output pending{suffix}"
        )
        return Verdict(
            verdict=verdict,
            reason=reason,
            q_block_body=report_text,
            scanner_findings=reports,
        )
