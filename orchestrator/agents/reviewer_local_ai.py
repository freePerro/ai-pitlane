"""LocalAIReviewer — the vLLM/Gemma reviewer wrapped as a Reviewer plugin.

Registered as kind ``"local_ai"``. Phase 2 keeps the existing
``local_ai_reviewer.run_review`` function as the implementation
(same Phase 1 pattern as ``AdversarialScanner``): the class is a
thin, ABC-conforming wrapper. Phase 3+ can migrate `run_review`'s
logic into this class and drop the delegation.

The Reviewer role's contract is specifically NOT "run the full
watcher-side review cycle." The class exposes a focused `review()`
entry point that takes a head commit + task file and returns a
Verdict — letting modes (Audit+Fix, Sprint Dispatch) orchestrate
the larger pipeline.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from orchestrator import local_ai_reviewer as _reviewer_mod
from orchestrator.agents import (
    FindingsReport,
    Reviewer,
    Verdict,
    VerdictLabel,
    register,
)

logger = logging.getLogger(__name__)

_DEFAULT_ENDPOINT = "http://127.0.0.1:11440/v1/chat/completions"
_DEFAULT_MODEL = "gemma-4-26b-a4b"
_DEFAULT_TIMEOUT_S = 120


@register("reviewer", "local_ai")
class LocalAIReviewer(Reviewer):
    """vLLM/Gemma reviewer. Delegates to ``local_ai_reviewer._build_messages``
    + ``_call_local_llm`` + ``_extract_json`` — the same primitives
    ``run_review`` uses — without firing the full run_review side
    effects (beacon flips, task-queue writes, health alerts). Modes
    can call review() as a PURE decision function.
    """

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "endpoint": {
                    "type": "string",
                    "default": _DEFAULT_ENDPOINT,
                },
                "model": {
                    "type": "string",
                    "default": _DEFAULT_MODEL,
                },
                "timeout_s": {
                    "type": "integer",
                    "minimum": 1,
                    "default": _DEFAULT_TIMEOUT_S,
                },
                "review_protocol": {
                    "type": "string",
                    "format": "textarea",
                    "default": _load_review_protocol(),
                    "description": "Review protocol prompt used to build reviewer messages",
                },
            },
            "additionalProperties": False,
        }

    def __init__(
        self,
        endpoint: str = _DEFAULT_ENDPOINT,
        model: str = _DEFAULT_MODEL,
        timeout_s: int = _DEFAULT_TIMEOUT_S,
        review_protocol: str = "",
    ) -> None:
        self.endpoint = endpoint
        self.model = model
        self.timeout_s = timeout_s
        # If empty, fall through to config.json's local_ai_prompt.
        self.review_protocol = review_protocol or _load_review_protocol()

    def review(
        self,
        head_sha: str,
        task_md_path: Path,
        scan_results: list[FindingsReport] | None = None,
    ) -> Verdict:
        """Call the LLM and return a Verdict. Never raises — returns
        verdict=blocked on infrastructure failure so the mode can
        surface the halt reason."""
        try:
            messages = _reviewer_mod._build_messages(
                self.review_protocol,
                test_output=None,
                silent_failure_scan=None,
                adversarial_scan=_scan_results_to_legacy_shape(scan_results),
            )
        except Exception as exc:
            logger.exception("LocalAIReviewer: _build_messages failed")
            return Verdict(
                verdict="blocked",
                reason=f"reviewer: failed to build messages: {exc}",
            )
        try:
            raw = _reviewer_mod._call_local_llm(
                messages, self.endpoint, self.model, self.timeout_s,
            )
        except Exception as exc:
            logger.exception("LocalAIReviewer: LLM call failed")
            return Verdict(
                verdict="blocked",
                reason=f"reviewer: vLLM endpoint failure: {exc}",
            )
        try:
            obj = _reviewer_mod._extract_json(raw)
        except Exception as exc:
            logger.exception("LocalAIReviewer: LLM returned non-JSON")
            return Verdict(
                verdict="blocked",
                reason=f"reviewer: model returned non-JSON: {exc}; raw[:200]={raw[:200]!r}",
            )
        verdict_label = _normalize_verdict(obj.get("verdict"))
        return Verdict(
            verdict=verdict_label,
            reason=str(obj.get("reason") or "")[:4000],
            redo_scope=str(obj.get("redo_scope") or "")[:2000],
            next_task_scope=str(obj.get("next_task_scope") or "")[:3000],
            next_task_subject=str(obj.get("next_task_subject") or "")[:160].strip(),
            q_block_body=str(obj.get("q_block_body") or "")[:2000],
            scanner_findings=list(scan_results or []),
        )


def _load_review_protocol() -> str:
    """Read the ``local_ai_prompt`` field from config.json; return
    empty string on any failure (the LLM will still function but
    without the configured REVIEW PROTOCOL block)."""
    try:
        cfg = _reviewer_mod._load_config()
        return str(cfg.get("local_ai_prompt", ""))
    except Exception as exc:
        logger.warning("LocalAIReviewer: failed to load review protocol: %s", exc)
        return ""


def _scan_results_to_legacy_shape(
    scan_results: list[FindingsReport] | None,
) -> dict[str, Any] | None:
    """Convert a list of FindingsReports into the single dict shape
    the legacy `_build_messages` expects (`adversarial_scan=`)."""
    if not scan_results:
        return None
    # Merge all findings from all reports; legacy shape expects one
    # dict with keys findings/pass1_count/pass2_count/scanner_error.
    merged_findings: list[dict[str, Any]] = []
    pass1 = 0
    pass2 = 0
    scanner_error: str | None = None
    for r in scan_results:
        for f in r.findings:
            merged_findings.append({
                "severity": f.severity,
                "file": f.file,
                "line": f.line,
                "issue": f.description,
                "fix": f.fix,
            })
        pass1 += int(r.pass_counts.get("pass1", 0))
        pass2 += int(r.pass_counts.get("pass2", 0))
        if r.scanner_error and not scanner_error:
            scanner_error = r.scanner_error
    return {
        "findings": merged_findings,
        "pass1_count": pass1,
        "pass2_count": pass2,
        "scanner_error": scanner_error,
    }


def _normalize_verdict(value: Any) -> VerdictLabel:
    v = str(value or "").strip().lower()
    if v in ("accept", "redo", "blocked"):
        return v
    return "blocked"
