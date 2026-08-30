"""PO-18 — security-focused reviewer plugin.

OpenAI-compatible chat/completions reviewer with a security-emphasis
system prompt. Takes a commit SHA + task markdown + optional scanner
reports and returns a Verdict(accept | redo | blocked).

Registered as kind "security_focused" under role "reviewer".

Response contract — the remote LLM must return a JSON object:
    {"verdict": "accept" | "redo" | "blocked",
     "reason":  "<short explanation>",
     "redo_scope": "<optional — files the implementer should rework>"}
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
from pathlib import Path

import requests

from orchestrator.agents import register
from orchestrator.agents.protocols import (
    FindingsReport,
    Reviewer,
    Verdict,
)
from orchestrator.paths import PATHS

logger = logging.getLogger(__name__)

_REPO_ROOT = PATHS.workspace_root

_DEFAULT_ENDPOINT = "https://api.openai.com/v1/chat/completions"
_DEFAULT_MODEL = "gpt-4o"
_DEFAULT_API_KEY_ENV = "OPENAI_API_KEY"
_DEFAULT_TIMEOUT_S = 120
_DEFAULT_SYSTEM_PROMPT = (
    "You are a security-focused code reviewer. Examine the diff at HEAD "
    "and the scanner reports provided. Flag: missing input validation, "
    "tenant-isolation gaps, SQL injection risk, path-traversal risk, "
    "unsafe deserialization, secrets in source, over-broad permissions. "
    "Respond ONLY with JSON: {\"verdict\": \"accept\"|\"redo\"|\"blocked\", "
    "\"reason\": \"...\", \"redo_scope\": \"...\"}. A 'blocked' verdict "
    "means the commit must not merge; 'redo' means the implementer has "
    "work to do. Prefer 'blocked' over 'accept' when a security defect "
    "is plausible and not ruled out."
)


@register("reviewer", "security_focused")
class SecurityFocusedReviewer(Reviewer):
    """Remote security-reviewer."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "endpoint":      {"type": "string", "default": _DEFAULT_ENDPOINT},
                "model":         {"type": "string", "default": _DEFAULT_MODEL},
                "api_key_env":   {"type": "string", "default": _DEFAULT_API_KEY_ENV},
                "timeout_s":     {"type": "integer", "minimum": 1,
                                  "default": _DEFAULT_TIMEOUT_S},
                "system_prompt": {"type": "string", "default": _DEFAULT_SYSTEM_PROMPT},
                "max_tokens":    {"type": "integer", "minimum": 1, "default": 2048},
            },
            "additionalProperties": False,
        }

    def __init__(
        self,
        endpoint: str = _DEFAULT_ENDPOINT,
        model: str = _DEFAULT_MODEL,
        api_key_env: str = _DEFAULT_API_KEY_ENV,
        timeout_s: int = _DEFAULT_TIMEOUT_S,
        system_prompt: str = _DEFAULT_SYSTEM_PROMPT,
        max_tokens: int = 2048,
    ) -> None:
        self.endpoint = endpoint
        self.model = model
        self.api_key_env = api_key_env
        self.timeout_s = timeout_s
        self.system_prompt = system_prompt
        self.max_tokens = max_tokens

    def _head_diff(self, head_sha: str) -> str:
        """Shell out to git to capture the HEAD diff. Best-effort —
        empty string on error (reviewer can still reason from the task)."""
        try:
            proc = subprocess.run(
                ["git", "show", "--no-color", head_sha],
                cwd=_REPO_ROOT, capture_output=True, text=True,
                timeout=30, check=False,
            )
            return proc.stdout[:100_000]  # cap for prompt budget
        except (OSError, subprocess.SubprocessError) as exc:
            logger.warning("git show failed for %s: %s", head_sha, exc)
            return ""

    def _build_user_message(
        self,
        head_sha: str,
        task_md_path: Path,
        scan_results: list[FindingsReport] | None,
    ) -> str:
        parts: list[str] = []
        try:
            parts.append(f"## TASK\n\n{task_md_path.read_text(encoding='utf-8')}")
        except OSError:
            parts.append(f"## TASK\n\n(task file {task_md_path} not readable)")

        diff = self._head_diff(head_sha)
        parts.append(f"## HEAD DIFF ({head_sha})\n\n{diff or '(diff unavailable)'}")

        if scan_results:
            parts.append("## SCANNER REPORTS\n")
            for rep in scan_results:
                summary = (
                    f"- {rep.scanner_kind}: {len(rep.findings)} finding(s)"
                )
                if rep.scanner_error:
                    summary += f" [error: {rep.scanner_error}]"
                parts.append(summary)
                for f in rep.findings[:20]:  # cap per-scanner
                    parts.append(
                        f"  · {f.severity} {f.category} "
                        f"{f.file}:{f.line} — {f.description[:200]}"
                    )

        return "\n\n".join(parts)

    def review(
        self,
        head_sha: str,
        task_md_path: Path,
        scan_results: list[FindingsReport] | None = None,
    ) -> Verdict:
        api_key = os.environ.get(self.api_key_env, "")
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        user_msg = self._build_user_message(head_sha, task_md_path, scan_results)
        body = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": self.system_prompt},
                {"role": "user",   "content": user_msg},
            ],
        }

        try:
            resp = requests.post(
                self.endpoint, json=body, headers=headers,
                timeout=self.timeout_s,
            )
            resp.raise_for_status()
            data = resp.json()
            content = data["choices"][0]["message"]["content"]
        except Exception as exc:
            logger.exception("SecurityFocusedReviewer dispatch failed")
            return Verdict(
                verdict="blocked",
                reason=f"reviewer infrastructure error: {type(exc).__name__}: {exc}",
            )

        try:
            parsed = json.loads(content)
        except json.JSONDecodeError as exc:
            return Verdict(
                verdict="blocked",
                reason=f"reviewer returned non-JSON: {exc}",
            )

        v = parsed.get("verdict", "blocked")
        if v not in ("accept", "redo", "blocked"):
            return Verdict(
                verdict="blocked",
                reason=f"reviewer returned invalid verdict {v!r}",
            )
        return Verdict(
            verdict=v,
            reason=parsed.get("reason", ""),
            redo_scope=parsed.get("redo_scope", ""),
        )
