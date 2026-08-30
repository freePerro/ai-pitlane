"""Shared base for staged specialist implementers.

Combines:
- ``SqlSpecialistImplementer._dispatch`` — OpenAI-compatible chat call with
  configurable endpoint / model / api_key_env / system_prompt. Subclasses
  set these to point at local vLLM (free) by default; per-node config can
  override.
- ``GemmaStagingImplementer``'s output discipline — writes each Create/
  Replace into ``<repo_path>/ai-queue/staged/<slice_id>/<rel_path>`` so
  Doug reviews + commits by hand. NEVER commits directly to the repo.

Subclasses provide a focused ``system_prompt`` (httpx / test-contract /
fastapi-router / webhook-handler / celery-task / etc) and optionally
override the LLM endpoint defaults.

This keeps the architect-led "stage and review" pattern intact while
letting us add specialty-prompted implementers without touching the
shared sql_specialist / gemma_staging plugins.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from orchestrator.agents.protocols import ImplementerResult
from orchestrator.agents.target_repo import resolve_target_repo
from orchestrator.agents.plugins.implementer_sql_specialist import (
    SqlSpecialistImplementer,
)
from orchestrator.paths import PATHS

logger = logging.getLogger(__name__)

_REPO_ROOT = PATHS.workspace_root


class StagedSpecialistImplementer(SqlSpecialistImplementer):
    """SqlSpecialist's LLM call + GemmaStaging's output discipline.

    Subclasses set ``_DEFAULT_SYSTEM_PROMPT`` (and optionally
    ``_LOCAL_ENDPOINT`` / ``_LOCAL_MODEL`` / ``_LOCAL_API_KEY_ENV``) to
    customize behavior. The ``run()`` method stages instead of committing.

    Config schema inherits from sql_specialist (endpoint, model,
    api_key_env, system_prompt, max_tokens, timeout_s) plus a new
    optional ``staged_root`` for tests + dashboard overrides.
    """

    @classmethod
    def config_schema(cls) -> dict:
        schema = super().config_schema()
        schema["properties"]["staged_root"] = {
            "type": "string",
            "default": "",
            "description": "Override staged root. Default: <repo_path>/ai-queue/staged",
        }
        return schema

    def __init__(self, staged_root: str = "", **kwargs) -> None:
        super().__init__(**kwargs)
        self.staged_root = staged_root

    def _build_specialist_prompt(self, task_body: str, audit_path: Path, slice_id: str) -> str:
        """Wrap gemma_staging's canonical Shape-A prompt with this specialist's
        focused system_prompt as a preamble.

        The user's ``system_prompt`` provides the SPECIALTY (e.g. "you are a
        webhook receiver specialist"); the gemma_staging template provides
        the FORMAT (Shape-A directions structure with example, Blocker
        escape valve, file-path rules). Without the format scaffolding,
        Gemma hallucinates the directions shape — observed during pc-s6a's
        first dispatch (parse error: missing front-matter).
        """
        from orchestrator.agents.plugins.implementer_gemma_staging import _build_prompt
        gemma_prompt = _build_prompt(task_body, audit_path, slice_id)
        return (
            "SPECIALIST FOCUS:\n"
            f"{self.system_prompt}\n\n"
            "---\n\n"
            f"{gemma_prompt}"
        )

    def _dispatch_specialist(self, task_body: str, audit_path: Path, slice_id: str) -> str:
        """Override sql_specialist's _dispatch path to send Gemma the full
        Shape-A-formatted prompt (specialty preamble + canonical template)
        as a single user message — vLLM-friendly."""
        import requests
        prompt = self._build_specialist_prompt(task_body, audit_path, slice_id)
        body = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "messages": [{"role": "user", "content": prompt}],
        }
        api_key = os.environ.get(self.api_key_env, "")
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        resp = requests.post(self.endpoint, json=body, headers=headers, timeout=self.timeout_s)
        resp.raise_for_status()
        data = resp.json()
        try:
            return data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError(
                f"unexpected response shape from {self.endpoint}: {exc}"
            )

    def run(
        self,
        task_md_path: Path,
        beacon_state: dict[str, Any],
    ) -> ImplementerResult:
        # Lazy import to avoid bootstrapping cycles + reuse gemma_local's
        # parser/applier/etc.
        from orchestrator.agents.plugins import implementer_gemma_staging as g

        repo_root, repo_error = resolve_target_repo(
            beacon_state, label="this staged specialist",
        )
        if repo_error:
            return ImplementerResult(success=False, error=repo_error)

        slice_id = str(
            beacon_state.get("slice_id")
            or beacon_state.get("task_id")
            or task_md_path.stem
        )
        task_id = str(beacon_state.get("task_id") or slice_id)

        if not task_md_path.exists():
            return ImplementerResult(
                success=False,
                error=f"task file not found: {task_md_path}",
            )

        staged_root = (
            Path(self.staged_root) if self.staged_root
            else repo_root / "ai-queue" / "staged"
        )
        staging_dir = staged_root / slice_id
        if staging_dir.exists():
            shutil.rmtree(staging_dir)
        staging_dir.mkdir(parents=True, exist_ok=True)

        # Mirror gemma_staging: audit response stays in the platform repo
        # so every dispatch is recoverable for forensics regardless of
        # which target repo this hit.
        audit_dir = _REPO_ROOT / "ai-queue" / "gemma_work"
        audit_dir.mkdir(parents=True, exist_ok=True)
        audit_path = audit_dir / f"{task_id}.md"

        try:
            task_text = task_md_path.read_text(encoding="utf-8")

            # Use the specialist-aware dispatch that wraps the focused
            # system_prompt with gemma_staging's full Shape-A format
            # scaffolding. Without this, Gemma drops the front-matter +
            # the directions parser fails (observed pc-s6a first dispatch).
            directions_text = self._dispatch_specialist(
                task_text, audit_path, slice_id,
            )
            audit_path.write_text(directions_text, encoding="utf-8")

            parsed = g._parse_directions(directions_text)

            # Blocker escape valve: implementer flagged ambiguity instead
            # of guessing. Surface as blocker.md in the staging dir.
            if parsed.blocker is not None:
                title, body = parsed.blocker
                (staging_dir / "blocker.md").write_text(
                    f"# Blocker — slice {slice_id}\n\n"
                    f"**Title:** {title}\n\n"
                    f"```\n{body}\n```\n\n"
                    f"_audit:_ {audit_path}\n",
                    encoding="utf-8",
                )
                return ImplementerResult(
                    success=True,
                    commit_sha=None,
                    files_touched=[staging_dir / "blocker.md"],
                    error=f"BLOCKER: {title}",
                )

            staged_paths: list[Path] = []
            file_records: list[dict[str, Any]] = []
            for change in parsed.changes:
                full = staging_dir / change.rel_path
                full.parent.mkdir(parents=True, exist_ok=True)
                if isinstance(change, g.PatchFunction):
                    original_path = repo_root / change.rel_path
                    if not original_path.exists():
                        raise g.DirectionsApplyError(
                            f"## Patch target does not exist in repo: {change.rel_path}"
                        )
                    text = original_path.read_text(encoding="utf-8")
                    for fn_name, new_source in change.replacements:
                        text = g.apply_function_patch(
                            original_source=text,
                            function_name=fn_name,
                            new_source=new_source,
                        )
                    full.write_text(text, encoding="utf-8")
                    staged_paths.append(full)
                    file_records.append({
                        "rel_path": str(change.rel_path),
                        "action": change.action,
                        "bytes": len(text.encode("utf-8")),
                        "patched_functions": [n for n, _ in change.replacements],
                    })
                else:
                    full.write_text(change.content, encoding="utf-8")
                    staged_paths.append(full)
                    file_records.append({
                        "rel_path": str(change.rel_path),
                        "action": change.action,
                        "bytes": len(change.content.encode("utf-8")),
                    })

            (staging_dir / "meta.json").write_text(
                json.dumps({
                    "slice_id": slice_id,
                    "task_id": parsed.task_id,
                    "commit_subject": parsed.commit_subject,
                    "specialist_kind": self.__class__.__name__,
                    "endpoint": self.endpoint,
                    "model": self.model,
                    "source_work_order": str(
                        beacon_state.get("task_md") or task_md_path
                    ),
                    "generated_at": datetime.now(timezone.utc).isoformat(),
                    "files": file_records,
                    "audit_artifact": str(audit_path),
                }, indent=2, sort_keys=True),
                encoding="utf-8",
            )

            return ImplementerResult(
                success=True,
                commit_sha=None,  # NEVER commits; Doug reviews + commits
                files_touched=staged_paths,
            )
        except g.DirectionsParseError as exc:
            return ImplementerResult(success=False, error=f"parse error: {exc}")
        except g.DirectionsApplyError as exc:
            return ImplementerResult(success=False, error=f"apply error: {exc}")
        except Exception as exc:  # noqa: BLE001
            logger.exception("StagedSpecialistImplementer: unexpected failure")
            return ImplementerResult(
                success=False, error=f"{type(exc).__name__}: {exc}",
            )
