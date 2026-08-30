"""Local-LLM reviewer primitives.

The four primitives the Plan O reviewer plugin
(``agents/reviewer_local_ai.py``) calls:

  ``_build_messages``  — assemble the chat-completions payload
  ``_call_local_llm``  — POST to the vLLM endpoint
  ``_extract_json``    — pull the JSON verdict out of the model reply
  ``_load_config``     — read an optional review-protocol prompt
"""
from __future__ import annotations

import json
import logging
import os
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# Optional config file. If present, the ``local_ai_prompt`` field is
# prepended to every review prompt as a project-wide review protocol.
# Path is overridable via env var so the user can point at any config.
_CONFIG_PATH = Path(os.environ.get(
    "ORCHESTRATOR_REVIEWER_CONFIG",
    str(Path.home() / ".config" / "ai-pitlane" / "reviewer.json"),
))


def _load_config() -> dict[str, Any]:
    try:
        if _CONFIG_PATH.exists():
            return json.loads(_CONFIG_PATH.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("reviewer config load failed: %s", exc)
    return {}


def _build_messages(
    review_prompt: str,
    test_output: dict | None = None,
    silent_failure_scan: dict | None = None,
    adversarial_scan: dict | None = None,
) -> list[dict]:
    """Assemble chat-completions messages.

    Stripped from the platform version: no beacon/sprint/result reads,
    no codex-mention scrubbing, no recent-commits context. The model
    sees only what callers explicitly pass — adversarial_scan findings
    plus the review_prompt protocol.
    """
    blocks: list[str] = []
    if adversarial_scan:
        findings = adversarial_scan.get("findings") or []
        if findings:
            blocks.append("--- SCANNER FINDINGS ---")
            for f in findings[:50]:
                blocks.append(
                    f"[{f.get('severity', '?')}] {f.get('file', '?')}:"
                    f"{f.get('line', '?')} — {f.get('issue', '')}"
                )
        if adversarial_scan.get("scanner_error"):
            blocks.append(f"scanner_error: {adversarial_scan['scanner_error']}")
    if test_output:
        blocks.append("--- TEST OUTPUT ---")
        for k in ("cmd", "rc", "stdout_tail", "stderr_tail"):
            v = test_output.get(k)
            if v is not None:
                blocks.append(f"{k}: {v}")
    if silent_failure_scan:
        blocks.append(f"--- SILENT FAILURE SCAN ---\n{silent_failure_scan}")

    user_text = "\n".join(blocks) if blocks else "(no scanner or test output supplied)"

    system = (
        "You are a code-review decision engine. Respond with ONE JSON "
        "object and nothing else (no markdown, no prose). Schema:\n"
        '{"verdict": "accept" | "redo" | "blocked",\n'
        ' "reason": "<1-2 sentence justification>",\n'
        ' "redo_scope": "<if redo: concrete actions on specific files>",\n'
        ' "next_task_scope": "<if accept: scope of the next task, or empty>",\n'
        ' "next_task_subject": "<if accept: conventional-commit subject, or empty>",\n'
        ' "q_block_body": "<if blocked: short explanation, or empty>"}\n'
    )
    if review_prompt:
        system = system + "\n--- PROJECT REVIEW PROTOCOL ---\n" + review_prompt

    return [
        {"role": "system", "content": system},
        {"role": "user",   "content": user_text},
    ]


def _call_local_llm(
    messages: list[dict], endpoint: str, model: str, timeout_s: int,
) -> str:
    """POST messages to a chat-completions endpoint; return content text."""
    payload = json.dumps({
        "model": model,
        "messages": messages,
        "temperature": 0.1,
        "max_tokens": 2000,
    }).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        body = resp.read().decode("utf-8")
    obj = json.loads(body)
    return obj["choices"][0]["message"]["content"]


_FENCED_JSON = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


def _extract_json(text: str) -> dict[str, Any]:
    """Extract the first JSON object from an LLM reply.

    Tolerates the model wrapping output in code fences or trailing
    prose. Raises ValueError if no parseable object is found.
    """
    text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    m = _FENCED_JSON.search(text)
    if m:
        return json.loads(m.group(1))
    start = text.find("{")
    if start != -1:
        depth = 0
        for i, ch in enumerate(text[start:], start=start):
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return json.loads(text[start:i + 1])
    raise ValueError(f"no JSON object found in response: {text[:200]!r}")
