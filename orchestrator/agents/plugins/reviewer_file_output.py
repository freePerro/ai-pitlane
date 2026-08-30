"""Reviewer node that writes upstream output to a selected markdown file."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from orchestrator.agents import FindingsReport, Verdict, register
from orchestrator.agents.protocols import Reviewer
from orchestrator.paths import PATHS

_DEFAULT_OUTPUT_PATH = "ai-queue/red_team/findings.md"


@register("reviewer", "file_output")
class FileOutputReviewer(Reviewer):
    """Persist upstream reviewer/scanner output as a markdown artifact."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "output_path": {
                    "type": "string",
                    "default": _DEFAULT_OUTPUT_PATH,
                    "description": "Markdown file to write, relative to the orchestrator workspace unless absolute",
                },
                "title": {
                    "type": "string",
                    "default": "Red Team Findings",
                    "description": "Report title used when no upstream report body is available",
                },
            },
            "additionalProperties": False,
        }

    def __init__(
        self,
        output_path: str | Path = _DEFAULT_OUTPUT_PATH,
        title: str = "Red Team Findings",
    ) -> None:
        self.output_path = Path(output_path)
        self.title = title or "Red Team Findings"

    def review(
        self,
        head_sha: str,
        task_md_path: Path,
        scan_results: list[FindingsReport] | None = None,
    ) -> Verdict:
        report = self._render_fallback(head_sha, task_md_path, scan_results or [])
        path = self._write(report)
        return Verdict(
            verdict="accept",
            reason=f"file_output wrote report to {path}",
            q_block_body=report[:2000],
            scanner_findings=list(scan_results or []),
        )

    def review_with_inputs(
        self,
        head_sha: str,
        task_md_path: Path,
        scan_results: list[FindingsReport],
        inputs: dict[str, Any],
    ) -> Verdict:
        upstream_verdicts = [
            node_out.output for node_out in inputs.values()
            if isinstance(getattr(node_out, "output", None), Verdict)
        ]
        source_verdict = upstream_verdicts[-1] if upstream_verdicts else None
        report = (
            source_verdict.q_block_body
            if source_verdict and source_verdict.q_block_body
            else self._render_fallback(head_sha, task_md_path, scan_results)
        )
        path = self._write(report)
        verdict = source_verdict.verdict if source_verdict else "accept"
        return Verdict(
            verdict=verdict,
            reason=f"file_output wrote report to {path}",
            q_block_body=report[:2000],
            scanner_findings=list(scan_results or []),
        )

    def _write(self, report: str) -> Path:
        path = self.output_path
        if not path.is_absolute():
            path = PATHS.workspace_root / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(report, encoding="utf-8")
        self.output_path = path
        return path

    def _render_fallback(
        self,
        head_sha: str,
        task_md_path: Path,
        scan_results: list[FindingsReport],
    ) -> str:
        lines = [
            f"# {self.title}",
            "",
            f"- generated_at: {datetime.now(timezone.utc).isoformat()}",
            f"- head_sha: {head_sha}",
            f"- task_md_path: {task_md_path}",
            f"- reports: {len(scan_results)}",
            "",
            "## Findings",
            "",
        ]
        count = 0
        for report in scan_results:
            if report.scanner_error:
                lines.append(f"- scanner_error ({report.scanner_kind}): {report.scanner_error}")
            for finding in report.findings:
                count += 1
                where = finding.file
                if finding.line:
                    where = f"{where}:{finding.line}"
                lines.append(
                    f"- [{finding.severity}] {finding.category} at "
                    f"{where or 'not specified'}: {finding.description}"
                )
        if count == 0:
            lines.append("- none")
        lines.append("")
        return "\n".join(lines)
