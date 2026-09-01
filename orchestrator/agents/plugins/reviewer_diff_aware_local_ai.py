"""DiffAwareLocalAIReviewer — local-LLM reviewer that actually sees the diff.

The vanilla `local_ai` reviewer ships only the review_protocol prompt to the
model — no diff, no work-order, no commit metadata. That's why every run was
returning "the user has provided no code, no diff, no manifest." This reviewer
fetches `git show --stat` and `git show -p` at the implementer's head_sha,
reads the work-order body, inlines both into the prompt, then calls the 5060
(or any OpenAI-compatible) endpoint for a verdict.

Verdict JSON expected from model:
    {"verdict": "accept" | "redo" | "blocked", "reason": "...", "redo_scope": "..."}

If the model can't be parsed as JSON, returns verdict=blocked with the raw
response truncated. That mirrors the local_ai parser shape so downstream
nodes don't choke on unexpected fields.
"""
from __future__ import annotations

import json
import logging
import re
import subprocess
from pathlib import Path

import requests  # noqa: F401 — tests substitute requests.post through this module

from orchestrator.agents import local_llm as _llm
from orchestrator.agents import register
from orchestrator.agents.protocols import FindingsReport, Reviewer, Verdict

logger = logging.getLogger(__name__)

#: A verdict is one JSON object; this is the most the node asks for when
#: ``max_tokens`` is 0 (fit) — the old fixed default — and the least it
#: will accept before refusing the call as context_overflow.
_OUTPUT_CEILING = 2048
_OUTPUT_FLOOR = 256

_DEFAULT_PROTOCOL = (
    "You are a first-pass code reviewer for a slice implementer's commit.\n"
    "You will receive: (1) the work-order describing intent and acceptance\n"
    "criteria, (2) git diff stat, (3) the full diff at the head_sha.\n\n"
    "Verdict criteria — return STRICT JSON only:\n"
    '  {\"verdict\": \"accept\"|\"redo\"|\"blocked\", \"reason\": \"<one sentence>\"}\n'
    "  - accept: diff is in-scope, syntax valid, intent matches the work-order.\n"
    "  - redo: scope drift, missing acceptance criterion, suspect logic.\n"
    "  - blocked: edits forbidden paths, deletes data, commits secrets, "
    "or security concern.\n"
    "Never auto-merge. Architect makes the final call.\n"
    "Respond with JSON only — no prose, no markdown fences."
)

_JSON_RE = re.compile(r"\{.*?\}", re.DOTALL)
_DIFF_MAX_BYTES = 60_000  # cap diff body so a giant commit doesn't blow context


@register("reviewer", "diff_aware_local_ai")
class DiffAwareLocalAIReviewer(Reviewer):
    """Local-LLM reviewer with the actual diff inlined."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "endpoint": {
                    "type": "string",
                    "default": "http://127.0.0.1:11441/v1/chat/completions",
                    "description": "OpenAI-compatible chat/completions endpoint",
                },
                "model": {
                    "type": "string",
                    "default": "local_5060",
                    "description": "Model alias served by the endpoint",
                },
                "repo_path": {
                    "type": "string",
                    "description": "Repo to run git show against for the diff (required)",
                },
                "review_protocol": {
                    "type": "string",
                    "format": "textarea",
                    "default": _DEFAULT_PROTOCOL,
                    "description": "Instructions handed to the model",
                },
                "timeout_s": {
                    "type": "integer",
                    "minimum": 1,
                    "default": 180,
                    "description": "vLLM request timeout",
                },
                # The token budget: shared wording and controls with the
                # other local-model nodes (agents/local_llm.py).
                **_llm.config_properties(
                    max_tokens_description=(
                        "max_tokens for the verdict response. 0 = fit: the "
                        "room the model's context window leaves after the "
                        "diff and margin, capped at 2,048."
                    ),
                ),
            },
            "additionalProperties": False,
        }

    def __init__(
        self,
        endpoint: str = "http://127.0.0.1:11441/v1/chat/completions",
        model: str = "local_5060",
        repo_path: str | None = None,
        review_protocol: str = _DEFAULT_PROTOCOL,
        timeout_s: int = 180,
        max_tokens: int = 0,
        thinking: str = "inherit",
        context_window: int = 0,
        context_margin_tokens: int = _llm.DEFAULT_MARGIN_TOKENS,
        on_overflow: str = "fail",
    ) -> None:
        if not repo_path:
            raise ValueError("repo_path is required")
        self.endpoint = endpoint
        self.model = model
        self.repo_path = Path(repo_path)
        self.review_protocol = review_protocol
        self.timeout_s = timeout_s
        self.max_tokens = max_tokens
        self.thinking = thinking
        self.context_window = context_window
        self.context_margin_tokens = context_margin_tokens
        self.on_overflow = on_overflow

    def review(
        self,
        head_sha: str,
        task_md_path: Path,
        scan_results: list[FindingsReport] | None = None,
    ) -> Verdict:
        if not head_sha or head_sha == "HEAD":
            return Verdict(
                verdict="blocked",
                reason="reviewer: no head_sha received from implementer",
            )

        try:
            stat = _git_show_stat(self.repo_path, head_sha)
            diff = _git_show_diff(self.repo_path, head_sha)
        except _GitError as exc:
            return Verdict(
                verdict="blocked",
                reason=f"reviewer: git show failed at {head_sha[:10]}: {exc}",
            )

        try:
            task_body = Path(task_md_path).read_text(encoding="utf-8") if task_md_path else ""
        except OSError as exc:
            task_body = f"(could not read task_md_path: {exc})"

        prompt = _build_prompt(self.review_protocol, head_sha, stat, diff, task_body)
        try:
            chat = _call_vllm_result(
                self.endpoint, self.model, prompt, self.timeout_s, self.max_tokens,
                thinking=self.thinking,
                context_window=self.context_window,
                context_margin_tokens=self.context_margin_tokens,
                on_overflow=self.on_overflow,
            )
        except ConnectionError as exc:
            return Verdict(
                verdict="blocked",
                reason=f"reviewer: vLLM call failed: {exc}",
            )

        verdict = _parse_verdict(chat.content)
        verdict.usage = chat.usage      # what the review cost, onto the record
        return verdict


# ── helpers ─────────────────────────────────────────────────────────────


class _GitError(RuntimeError):
    pass


def _git_show_stat(repo: Path, sha: str) -> str:
    p = subprocess.run(
        ["git", "show", "--stat", "--format=%h %s%n%b%n", sha],
        cwd=repo, capture_output=True, text=True, timeout=15, check=False,
    )
    if p.returncode != 0:
        raise _GitError(p.stderr.strip())
    return p.stdout


def _git_show_diff(repo: Path, sha: str) -> str:
    p = subprocess.run(
        ["git", "show", "-p", "--no-color", "--format=", sha],
        cwd=repo, capture_output=True, text=True, timeout=30, check=False,
    )
    if p.returncode != 0:
        raise _GitError(p.stderr.strip())
    out = p.stdout
    if len(out) > _DIFF_MAX_BYTES:
        out = out[:_DIFF_MAX_BYTES] + f"\n\n... [diff truncated; {len(out)} bytes total]"
    return out


def _build_prompt(
    protocol: str,
    head_sha: str,
    stat: str,
    diff: str,
    task_body: str,
) -> str:
    return (
        f"{protocol}\n\n"
        f"## Commit SHA\n{head_sha}\n\n"
        f"## Diff stat + commit message\n```\n{stat}\n```\n\n"
        f"## Full diff\n```diff\n{diff}\n```\n\n"
        f"## Work-order (intent + acceptance criteria)\n```markdown\n{task_body}\n```\n\n"
        f"Respond with the verdict JSON now."
    )


def _call_vllm(
    endpoint: str,
    model: str,
    prompt: str,
    timeout_s: int,
    max_tokens: int,
    *,
    thinking: str = "inherit",
    context_window: int = 0,
    context_margin_tokens: int = _llm.DEFAULT_MARGIN_TOKENS,
    on_overflow: str = "fail",
) -> str:
    """Budget against the model's window, then post — see ``local_llm``.
    Returns the reply text; :func:`_call_vllm_result` keeps the usage too."""
    return _call_vllm_result(
        endpoint, model, prompt, timeout_s, max_tokens,
        thinking=thinking, context_window=context_window,
        context_margin_tokens=context_margin_tokens, on_overflow=on_overflow,
    ).content


def _call_vllm_result(
    endpoint: str,
    model: str,
    prompt: str,
    timeout_s: int,
    max_tokens: int,
    *,
    thinking: str = "inherit",
    context_window: int = 0,
    context_margin_tokens: int = _llm.DEFAULT_MARGIN_TOKENS,
    on_overflow: str = "fail",
) -> _llm.ChatResult:
    """The call behind :func:`_call_vllm`; the ``ChatResult`` carries
    ``usage`` so the verdict can record what producing it cost."""
    try:
        return _llm.chat(
            endpoint=endpoint,
            model=model,
            messages=[{"role": "user", "content": prompt}],
            timeout_s=timeout_s,
            max_tokens=max_tokens,
            temperature=0.2,
            thinking=thinking,
            context_window=context_window,
            context_margin_tokens=context_margin_tokens,
            on_overflow=on_overflow,
            output_ceiling=_OUTPUT_CEILING,
            min_output_tokens=_OUTPUT_FLOOR,
        )
    except Exception as exc:  # noqa: BLE001
        raise ConnectionError(str(exc)) from exc


def _parse_verdict(raw: str) -> Verdict:
    """Find the first JSON object in the model output and coerce to Verdict.
    On any parse failure return verdict=blocked with the raw text truncated."""
    if not raw:
        return Verdict(verdict="blocked", reason="reviewer: empty model response")

    m = _JSON_RE.search(raw)
    if not m:
        snippet = raw.strip()[:200].replace("\n", " ")
        return Verdict(
            verdict="blocked",
            reason=f"reviewer: no JSON in model response — raw[:200]: {snippet}",
        )
    try:
        obj = json.loads(m.group(0))
    except json.JSONDecodeError as exc:
        return Verdict(
            verdict="blocked",
            reason=f"reviewer: json parse failed: {exc}",
        )

    verdict = str(obj.get("verdict", "")).strip().lower() or "blocked"
    if verdict not in ("accept", "redo", "blocked"):
        verdict = "blocked"
    reason = str(obj.get("reason", "")).strip() or "(no reason given)"
    redo_scope = str(obj.get("redo_scope", "")).strip()
    return Verdict(verdict=verdict, reason=reason, redo_scope=redo_scope)
