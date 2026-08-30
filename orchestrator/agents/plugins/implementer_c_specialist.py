"""PO-15 — C-specialist implementer plugin.

Posts the task markdown to an OpenAI-compatible chat/completions
endpoint and expects back a structured response whose ``content``
is a directions file in the same markdown shape as
implementer_gemma_local (Shape A, plan-o rev 6). The directions
are written to disk, parsed, applied, then committed.

Rather than reimplement the Shape-A parser, this plugin delegates
to implementer_gemma_local._apply_directions after dispatching to
the configured endpoint — same disk → parse → apply → commit path,
different LLM on the remote end.

Default endpoint: Cerebras chat/completions (Qwen 3 235B, strong
on C/C++). Any OpenAI-compatible endpoint works via config.

Registered as kind "c_specialist" under role "implementer".
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

import requests

from orchestrator.agents import register
from orchestrator.agents.protocols import (
    Implementer,
    ImplementerResult,
)
from orchestrator.paths import PATHS

logger = logging.getLogger(__name__)

_REPO_ROOT = PATHS.workspace_root

_DEFAULT_ENDPOINT = "https://api.cerebras.ai/v1/chat/completions"
_DEFAULT_MODEL = "qwen-3-235b"
_DEFAULT_API_KEY_ENV = "CEREBRAS_API_KEY"
_DEFAULT_TIMEOUT_S = 300
_DEFAULT_SYSTEM_PROMPT = (
    "You are a C/C++ specialist. Emit a directions file in the Shape-A "
    "format (YAML front-matter + ## Create / ## Replace / ## Patch "
    "sections) that implements the task exactly."
)


@register("implementer", "c_specialist")
class CSpecialistImplementer(Implementer):
    """Dispatches to a remote C-specialized LLM; reuses Gemma's
    directions-apply pipeline once the response arrives."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "endpoint": {
                    "type": "string", "default": _DEFAULT_ENDPOINT,
                    "description": "OpenAI-compatible chat/completions URL",
                },
                "model": {
                    "type": "string", "default": _DEFAULT_MODEL,
                    "description": "Model name the endpoint serves",
                },
                "api_key_env": {
                    "type": "string", "default": _DEFAULT_API_KEY_ENV,
                    "description": "Env var that holds the bearer token",
                },
                "timeout_s": {
                    "type": "integer", "minimum": 1, "default": _DEFAULT_TIMEOUT_S,
                    "description": "Per-call timeout in seconds",
                },
                "system_prompt": {
                    "type": "string", "default": _DEFAULT_SYSTEM_PROMPT,
                    "description": "System message describing the C-specialist role",
                },
                "max_tokens": {
                    "type": "integer", "minimum": 1, "default": 4096,
                    "description": "max_tokens in the chat/completions request",
                },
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
        max_tokens: int = 4096,
    ) -> None:
        self.endpoint = endpoint
        self.model = model
        self.api_key_env = api_key_env
        self.timeout_s = timeout_s
        self.system_prompt = system_prompt
        self.max_tokens = max_tokens

    def _dispatch(self, task_text: str) -> str:
        """POST to the chat/completions endpoint; return the
        assistant's content string. Raises on HTTP error.
        """
        api_key = os.environ.get(self.api_key_env, "")
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        body = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "messages": [
                {"role": "system", "content": self.system_prompt},
                {"role": "user",   "content": task_text},
            ],
        }
        resp = requests.post(
            self.endpoint, json=body, headers=headers, timeout=self.timeout_s,
        )
        resp.raise_for_status()
        data = resp.json()
        try:
            return data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError(
                f"unexpected response shape from {self.endpoint}: {exc}"
            )

    def run(
        self, task_md_path: Path, beacon_state: dict[str, Any],
    ) -> ImplementerResult:
        """Read task, dispatch to endpoint, reuse Gemma's apply pipeline."""
        # Import lazily so test-time monkeypatching is effective + avoids
        # a heavyweight import at module load.
        from orchestrator.agents.plugins import implementer_gemma_local as g

        touched_paths: list[Path] = []
        try:
            if not task_md_path.exists():
                return ImplementerResult(
                    success=False, error=f"task file not found: {task_md_path}",
                )
            task_text = task_md_path.read_text(encoding="utf-8")

            directions_text = self._dispatch(task_text)

            task_id = str(beacon_state.get("task_id") or task_md_path.stem)
            output_path = _REPO_ROOT / "ai-queue" / "gemma_work" / f"{task_id}.md"
            g._write_directions_file(output_path, directions_text)

            parsed = g._parse_directions(directions_text)

            for change in parsed.changes:
                try:
                    touched = g._apply_change(change, _REPO_ROOT)
                    touched_paths.append(touched)
                except g.DirectionsApplyError:
                    g._rollback(touched_paths, _REPO_ROOT)
                    raise

            sha = g._git_add_and_commit(
                _REPO_ROOT, touched_paths, parsed.commit_subject,
            )
            return ImplementerResult(
                success=True, commit_sha=sha, files_touched=touched_paths,
            )
        except g.DirectionsParseError as exc:
            return ImplementerResult(
                success=False, error=f"parse error: {exc}",
            )
        except g.DirectionsApplyError as exc:
            return ImplementerResult(
                success=False, error=f"apply error: {exc}",
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("CSpecialistImplementer: unexpected failure")
            g._rollback(touched_paths, _REPO_ROOT)
            return ImplementerResult(
                success=False, error=f"{type(exc).__name__}: {exc}",
            )
