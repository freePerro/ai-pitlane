"""Red Team verifier and markdown report writer.

Consumes scanner findings, asks the main local Gemma model to verify them,
and writes a durable report artifact under ai-queue/red_team/.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

from orchestrator.agents import (
    Finding,
    FindingsReport,
    Verdict,
    VerdictLabel,
    register,
)
from orchestrator.agents.protocols import Reviewer
from orchestrator.paths import PATHS

logger = logging.getLogger(__name__)

_DEFAULT_ENDPOINT = "http://127.0.0.1:11440/v1/chat/completions"
_DEFAULT_MODEL = "gemma-4-26b-a4b"
_DEFAULT_TIMEOUT_S = 300
_DEFAULT_CHUNK_SIZE = 40
_DEFAULT_REPORT_PATH = PATHS.workspace_root / "ai-queue" / "red_team" / "findings.md"
_DEFAULT_VERIFIER_PROMPT = (
    "You are the verification pass in a red-team pipeline. The RTX 5060 "
    "model produced candidate security findings. Verify them strictly from "
    "the provided evidence. Keep real issues, downgrade uncertain issues, "
    "and mark hallucinated or unsupported issues as rejected."
)
_FENCED_JSON = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


@register("reviewer", "red_team_report_writer")
class RedTeamReportWriter(Reviewer):
    """Verify local_5060 findings with Gemma and write a markdown report."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "endpoint": {"type": "string", "default": _DEFAULT_ENDPOINT},
                "model": {"type": "string", "default": _DEFAULT_MODEL},
                "timeout_s": {
                    "type": "integer",
                    "minimum": 1,
                    "default": _DEFAULT_TIMEOUT_S,
                },
                "report_path": {
                    "type": "string",
                    "default": str(_DEFAULT_REPORT_PATH),
                },
                "verifier_prompt": {
                    "type": "string",
                    "format": "textarea",
                    "default": _DEFAULT_VERIFIER_PROMPT,
                    "description": "Prompt instructions for main Gemma verification and triage",
                },
                "chunk_size": {
                    "type": "integer",
                    "minimum": 1,
                    "default": _DEFAULT_CHUNK_SIZE,
                    "description": "Max candidate findings per verifier LLM call. Findings above this count are split into multiple sequential calls so prompts stay under the model's context window.",
                },
            },
            "additionalProperties": False,
        }

    def __init__(
        self,
        endpoint: str = _DEFAULT_ENDPOINT,
        model: str = _DEFAULT_MODEL,
        timeout_s: int = _DEFAULT_TIMEOUT_S,
        report_path: str | Path = _DEFAULT_REPORT_PATH,
        verifier_prompt: str = _DEFAULT_VERIFIER_PROMPT,
        chunk_size: int = _DEFAULT_CHUNK_SIZE,
    ) -> None:
        self.endpoint = endpoint
        self.model = model
        self.timeout_s = timeout_s
        self.report_path = Path(report_path)
        self.verifier_prompt = verifier_prompt or _DEFAULT_VERIFIER_PROMPT
        self.chunk_size = max(1, int(chunk_size or _DEFAULT_CHUNK_SIZE))

    def review(
        self,
        head_sha: str,
        task_md_path: Path,
        scan_results: list[FindingsReport] | None = None,
    ) -> Verdict:
        reports = list(scan_results or [])
        candidate_findings = [f for report in reports for f in report.findings]
        scanner_errors = [
            f"{report.scanner_kind}: {report.scanner_error}"
            for report in reports
            if report.scanner_error
        ]

        verified: list[dict[str, Any]]
        summary: str
        verifier_error: str | None = None
        try:
            parsed = self._verify_with_gemma(reports)
            verified = _normalize_verified_findings(parsed.get("verified_findings"))
            summary = str(parsed.get("summary") or "").strip()
        except Exception as exc:  # noqa: BLE001 - report fallback is more useful than failing
            logger.exception("red_team_report_writer verification failed")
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
        self._write_report(report_text)

        verdict = _verdict_for(verified, scanner_errors, verifier_error)
        reason = _reason_for(verdict, verified, self.report_path, verifier_error)
        return Verdict(
            verdict=verdict,
            reason=reason,
            q_block_body=report_text[:2000],
            scanner_findings=reports,
        )

    def _verify_with_gemma(self, reports: list[FindingsReport]) -> dict[str, Any]:
        # Chunk candidate findings so each LLM call stays well under the
        # context window. Findings within one chunk are evaluated together
        # but chunks are independent — a chunk failure marks its findings
        # as needs_human and the run continues.
        all_findings: list[tuple[FindingsReport, Finding]] = [
            (report, finding) for report in reports for finding in report.findings
        ]
        if not all_findings:
            return self._verify_chunk(reports)

        chunks: list[list[tuple[FindingsReport, Finding]]] = [
            all_findings[i:i + self.chunk_size]
            for i in range(0, len(all_findings), self.chunk_size)
        ]
        verified_all: list[Any] = []
        summaries: list[str] = []
        chunk_errors: list[str] = []

        logger.info(
            "red_team_verifier: %d findings → %d chunks of <= %d",
            len(all_findings), len(chunks), self.chunk_size,
        )
        for index, chunk in enumerate(chunks, start=1):
            chunk_reports = self._reports_for_chunk(reports, chunk)
            try:
                parsed = self._verify_chunk(chunk_reports)
            except Exception as exc:  # noqa: BLE001 — degrade per-chunk
                err = f"chunk {index}/{len(chunks)}: {type(exc).__name__}: {exc}"
                logger.warning("red_team_verifier: %s", err)
                chunk_errors.append(err)
                # Mark this chunk's candidates as needs_human so they survive.
                for _report, finding in chunk:
                    fd = finding.as_dict()
                    fd["status"] = "needs_human"
                    fd["verification_note"] = f"verifier chunk failed: {err}"
                    verified_all.append(fd)
                continue
            chunk_verified = parsed.get("verified_findings") or []
            if isinstance(chunk_verified, list):
                verified_all.extend(chunk_verified)
            chunk_summary = str(parsed.get("summary") or "").strip()
            if chunk_summary:
                summaries.append(f"[chunk {index}/{len(chunks)}] {chunk_summary}")

        summary = " ".join(summaries) if summaries else ""
        if chunk_errors:
            summary = (summary + " " if summary else "") + (
                f"({len(chunk_errors)}/{len(chunks)} chunks failed; "
                "their findings preserved as needs_human.)"
            )
        return {"summary": summary, "verified_findings": verified_all}

    @staticmethod
    def _reports_for_chunk(
        all_reports: list[FindingsReport],
        chunk: list[tuple[FindingsReport, Finding]],
    ) -> list[FindingsReport]:
        # Re-attach findings to their parent report so the prompt's
        # CANDIDATE_REPORTS context still carries scanner_kind / scope.
        grouped: dict[int, list[Finding]] = {}
        for report, finding in chunk:
            grouped.setdefault(id(report), []).append(finding)
        out: list[FindingsReport] = []
        for report in all_reports:
            findings = grouped.get(id(report))
            if not findings:
                continue
            out.append(FindingsReport(
                findings=findings,
                scanner_kind=report.scanner_kind,
                scope_description=report.scope_description,
                pass_counts=report.pass_counts,
                scanner_error=report.scanner_error,
                started_at=report.started_at,
                finished_at=report.finished_at,
            ))
        return out

    def _verify_chunk(self, reports: list[FindingsReport]) -> dict[str, Any]:
        payload = {
            "reports": [
                {
                    "scanner_kind": report.scanner_kind,
                    "scope_description": report.scope_description,
                    "scanner_error": report.scanner_error,
                    "findings": [finding.as_dict() for finding in report.findings],
                }
                for report in reports
            ],
        }
        prompt = (
            f"{self.verifier_prompt}\n\n"
            "Return one JSON object and nothing else with this schema:\n"
            '{"summary":"short summary",'
            '"verified_findings":[{"status":"verified|needs_human|rejected",'
            '"severity":"blocker|high|medium|low|nit","category":"...",'
            '"file":"...","line":"...","description":"...",'
            '"fix":"...","verification_note":"why this status"}]}\n\n'
            f"CANDIDATE_REPORTS:\n{json.dumps(payload, indent=2)}"
        )
        body = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.1,
            "max_tokens": 6000,
            "response_format": {"type": "json_object"},
            "chat_template_kwargs": {"enable_thinking": False},
        }
        response = requests.post(
            self.endpoint,
            json=body,
            timeout=self.timeout_s,
        )
        response.raise_for_status()
        data = response.json()
        return _extract_json(str(data["choices"][0]["message"]["content"]))

    def _write_report(self, report_text: str) -> None:
        path = self.report_path
        if not path.is_absolute():
            path = PATHS.workspace_root / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(report_text, encoding="utf-8")
        self.report_path = path


def _extract_json(text: str) -> dict[str, Any]:
    text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    match = _FENCED_JSON.search(text)
    if match:
        return json.loads(match.group(1))
    start = text.find("{")
    if start >= 0:
        depth = 0
        for index, char in enumerate(text[start:], start=start):
            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    return json.loads(text[start:index + 1])
    raise ValueError(f"model response did not contain JSON: {text[:200]!r}")


def _normalize_verified_findings(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw[:100]:
        if not isinstance(item, dict):
            continue
        out.append({
            "status": _normalize_status(item.get("status")),
            "severity": _normalize_severity(item.get("severity")),
            "category": str(item.get("category") or "security")[:120],
            "file": str(item.get("file") or ""),
            "line": str(item.get("line") or ""),
            "description": str(item.get("description") or "")[:1200],
            "fix": str(item.get("fix") or "")[:1200],
            "verification_note": str(item.get("verification_note") or "")[:1200],
        })
    return out


def _candidate_to_verified(finding: Finding) -> dict[str, Any]:
    return {
        "status": "needs_human",
        "severity": _normalize_severity(finding.severity),
        "category": finding.category,
        "file": finding.file,
        "line": finding.line,
        "description": finding.description,
        "fix": finding.fix,
        "verification_note": "Gemma verification did not complete.",
    }


def _render_report(
    *,
    generated_at: datetime,
    head_sha: str,
    task_md_path: Path,
    reports: list[FindingsReport],
    verified_findings: list[dict[str, Any]],
    summary: str,
    scanner_errors: list[str],
    verifier_error: str | None,
) -> str:
    lines = [
        "# Red Team Findings",
        "",
        f"- generated_at: {generated_at.isoformat()}",
        f"- head_sha: {head_sha}",
        f"- task_md_path: {task_md_path}",
        f"- candidate_reports: {len(reports)}",
        f"- verified_findings: {len(verified_findings)}",
        "",
        "## Summary",
        "",
        summary or "No summary provided.",
        "",
        "## Pipeline Errors",
        "",
    ]
    if not scanner_errors and not verifier_error:
        lines.append("- none")
    for error in scanner_errors:
        lines.append(f"- scanner: {error}")
    if verifier_error:
        lines.append(f"- verifier: {verifier_error}")

    lines.extend(["", "## Verified Findings", ""])
    visible = [
        finding for finding in verified_findings
        if finding.get("status") != "rejected"
    ]
    if not visible:
        lines.append("- none")
    for index, finding in enumerate(visible, start=1):
        where = finding["file"]
        if finding["line"]:
            where = f"{where}:{finding['line']}"
        lines.extend([
            f"### {index}. [{finding['severity']}] {finding['category']}",
            "",
            f"- status: {finding['status']}",
            f"- location: {where or 'not specified'}",
            f"- description: {finding['description'] or 'not specified'}",
            f"- fix: {finding['fix'] or 'not specified'}",
            f"- verification: {finding['verification_note'] or 'not specified'}",
            "",
        ])

    rejected = [
        finding for finding in verified_findings
        if finding.get("status") == "rejected"
    ]
    lines.extend(["## Rejected Candidates", ""])
    if not rejected:
        lines.append("- none")
    for finding in rejected:
        location = finding["file"] or "not specified"
        lines.append(
            f"- [{finding['severity']}] {finding['category']} at {location}: "
            f"{finding['verification_note'] or finding['description']}"
        )
    lines.append("")
    return "\n".join(lines)


def _verdict_for(
    verified_findings: list[dict[str, Any]],
    scanner_errors: list[str],
    verifier_error: str | None,
) -> VerdictLabel:
    if scanner_errors or verifier_error:
        return "blocked"
    severities = {
        finding.get("severity")
        for finding in verified_findings
        if finding.get("status") in {"verified", "needs_human"}
    }
    if "blocker" in severities:
        return "blocked"
    if severities.intersection({"high", "medium"}):
        return "redo"
    return "accept"


def _reason_for(
    verdict: VerdictLabel,
    verified_findings: list[dict[str, Any]],
    report_path: Path,
    verifier_error: str | None,
) -> str:
    active = [
        finding for finding in verified_findings
        if finding.get("status") != "rejected"
    ]
    suffix = f"; verifier_error={verifier_error}" if verifier_error else ""
    return (
        f"red_team_report_writer {verdict}: wrote {len(active)} finding(s) "
        f"to {report_path}{suffix}"
    )


def _normalize_status(value: Any) -> str:
    status = str(value or "needs_human").strip().lower()
    if status in {"verified", "needs_human", "rejected"}:
        return status
    return "needs_human"


def _normalize_severity(value: Any) -> str:
    severity = str(value or "low").strip().lower()
    if severity in {"blocker", "high", "medium", "low", "nit"}:
        return severity
    if severity in {"critical", "crit"}:
        return "blocker"
    if severity in {"warn", "warning", "med"}:
        return "medium"
    if severity in {"info", "notice"}:
        return "low"
    return "low"
