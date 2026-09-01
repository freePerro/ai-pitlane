"""GemmaLocalImplementer — turn a task markdown into a git commit via Gemma.

Gemma (vLLM on localhost:11440) only generates text. This plugin bridges
that gap with the Shape A contract (plan-o rev 6, 2026-04-18):

1. Read the task markdown at ``task_md_path``.
2. Build a structured prompt asking Gemma to emit a directions file at
   ``ai-queue/gemma_work/<task_id>.md`` in a defined markdown format
   (YAML front-matter + ``## Create:`` / ``## Replace:`` sections only —
   ``## Patch:`` is parser-supported but the prompt no longer asks for it
   because LLMs reliably miscalculate hunk-header line counts and produce
   corrupt patches; full-file Replace is robust against that failure mode).
3. Dispatch to vLLM; write the full response to the directions path
   (that file is the audit artifact — parse from memory and from disk
   would diverge, so we parse what we wrote).
4. Parse the directions file into a ``ParsedDirections``.
5. Apply each change (write file or ``git apply`` diff). Best-effort
   rollback on partial failure.
6. Explicit-stage touched files + ``git commit`` with the
   front-matter's ``commit_subject``. Return an ``ImplementerResult``
   with the new HEAD SHA.

On any exception, return ``ImplementerResult(success=False, error=...)``
and try to leave the working tree clean. Gemma never shells out to git
herself; this plugin owns the commit.
"""
from __future__ import annotations

import logging
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests  # noqa: F401 — tests substitute requests.post through this module

from orchestrator.agents import local_llm as _llm
from orchestrator.agents.target_repo import resolve_target_repo
from orchestrator.agents import register
from orchestrator.agents.protocols import Implementer, ImplementerResult
from orchestrator.paths import PATHS

logger = logging.getLogger(__name__)

_REPO_ROOT = PATHS.workspace_root

#: The most this node will ask for in one reply when ``max_tokens`` is 0
#: (fit). The old fixed default; a whole-file Replace of a 40 KB file needs
#: most of it.
_OUTPUT_CEILING = 16_000


class DirectionsParseError(ValueError):
    """Gemma's response did not parse into a valid directions file."""


class DirectionsApplyError(RuntimeError):
    """A change in the directions file failed to apply to the working tree."""


@dataclass(frozen=True)
class CreateFile:
    path: Path
    content: str


@dataclass(frozen=True)
class ReplaceFile:
    path: Path
    content: str


@dataclass(frozen=True)
class PatchFile:
    path: Path
    diff: str


Change = CreateFile | ReplaceFile | PatchFile


@dataclass(frozen=True)
class ParsedDirections:
    task_id: str
    commit_subject: str
    changes: list[Change]


@register("implementer", "gemma_local")
class GemmaLocalImplementer(Implementer):
    """Wrap Gemma (vLLM) to turn a task markdown into one git commit."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "vllm_url": {
                    "type": "string",
                    "default": "http://127.0.0.1:11440/v1/chat/completions",
                    "description": "OpenAI-compatible endpoint for local vLLM",
                },
                "model": {
                    "type": "string",
                    "default": "gemma-4-26b-a4b",
                    "description": "Model name served by vLLM",
                },
                "timeout_s": {
                    "type": "integer",
                    "minimum": 1,
                    "default": 600,
                    "description": "Request timeout for one model call",
                },
                "temperature": {
                    "type": "number",
                    "minimum": 0.0,
                    "maximum": 2.0,
                    "default": 0.2,
                    "description": "Sampling temperature",
                },
                # The token budget: shared wording and controls with the
                # other local-model nodes (agents/local_llm.py).
                **_llm.config_properties(
                    max_tokens_description=(
                        "max_tokens sent to the chat/completions API. 0 = fit: "
                        "the room the model's context window leaves after the "
                        "prompt and margin, capped at 16,000."
                    ),
                ),
            },
            "additionalProperties": False,
        }

    def __init__(
        self,
        vllm_url: str = "http://127.0.0.1:11440/v1/chat/completions",
        model: str = "gemma-4-26b-a4b",
        timeout_s: int = 600,
        max_tokens: int = 0,
        temperature: float = 0.2,
        thinking: str = "inherit",
        context_window: int = 0,
        context_margin_tokens: int = _llm.DEFAULT_MARGIN_TOKENS,
        on_overflow: str = "fail",
    ) -> None:
        self.vllm_url = vllm_url
        self.model = model
        self.timeout_s = timeout_s
        self.max_tokens = max_tokens
        self.thinking = thinking
        self.context_window = context_window
        self.context_margin_tokens = context_margin_tokens
        self.on_overflow = on_overflow
        self.temperature = temperature

    def run(
        self,
        task_md_path: Path,
        beacon_state: dict[str, Any],
    ) -> ImplementerResult:
        # repo_path lets the operator point this implementer at an
        # external git tree (set via launch button / trigger.metadata).
        # When unset, Gemma operates on the platform repo as before.
        repo_root, repo_error = resolve_target_repo(
            beacon_state, default=_REPO_ROOT,
            require_git=True, label="implementer.gemma_local",
        )
        if repo_error:
            return ImplementerResult(success=False, error=repo_error)

        touched_paths: list[Path] = []
        usage: dict[str, Any] | None = None   # what the model call cost, once made
        try:
            if not task_md_path.exists():
                return ImplementerResult(
                    success=False,
                    error=f"task file not found: {task_md_path}",
                )
            task_body = task_md_path.read_text(encoding="utf-8")

            task_id = str(beacon_state.get("task_id") or "unknown_task")
            # Audit artifact stays in the platform repo regardless of
            # repo_root — that's where the orchestrator writes its own
            # state, and a worker repo shouldn't be polluted with
            # ai-queue/ directories.
            output_dir = _REPO_ROOT / "ai-queue" / "gemma_work"
            output_path = output_dir / f"{task_id}.md"

            prompt = _build_prompt(task_body, output_path)
            chat = _llm.chat(
                endpoint=self.vllm_url,
                model=self.model,
                messages=[{"role": "user", "content": prompt}],
                timeout_s=self.timeout_s,
                max_tokens=self.max_tokens,
                temperature=self.temperature,
                thinking=self.thinking,
                context_window=self.context_window,
                context_margin_tokens=self.context_margin_tokens,
                on_overflow=self.on_overflow,
                output_ceiling=_OUTPUT_CEILING,
            )
            response_text, usage = chat.content, chat.usage
            _write_directions_file(output_path, response_text)

            parsed = _parse_directions(response_text, repo_root=repo_root)

            for change in parsed.changes:
                try:
                    touched = _apply_change(change, repo_root)
                    touched_paths.append(touched)
                except DirectionsApplyError:
                    _rollback(touched_paths, repo_root)
                    raise

            sha = _git_add_and_commit(
                repo_root, touched_paths, parsed.commit_subject,
            )
            return ImplementerResult(
                success=True,
                commit_sha=sha,
                files_touched=touched_paths,
                usage=usage,
            )

        except DirectionsParseError as exc:
            return ImplementerResult(
                success=False,
                error=f"parse error: {exc}",
                usage=usage,
            )
        except DirectionsApplyError as exc:
            return ImplementerResult(
                success=False,
                error=f"apply error: {exc}",
                usage=usage,
            )
        except Exception as exc:  # noqa: BLE001 — bounded surface, we return structured failure
            logger.exception("GemmaLocalImplementer: unexpected failure")
            _rollback(touched_paths, repo_root)
            return ImplementerResult(
                success=False,
                error=f"{type(exc).__name__}: {exc}",
                usage=usage,
            )


# ── helpers ─────────────────────────────────────────────────────────────


def _build_prompt(task_body: str, output_path: Path) -> str:
    """Structured prompt that asks Gemma to emit a directions file.

    Output path is in the prompt so Gemma echoes a reminder, but we
    don't trust her to write there herself — we write the response
    text to that path ourselves.

    NOTE on Replace-only: previous versions allowed ``## Patch:`` sections
    with unified diffs. LLMs reliably miscalculate the ``@@ -X,Y +X,Z @@``
    hunk header line counts (off-by-one on context lines), producing
    "corrupt patch" errors at git apply. Full-file Replace bypasses this
    failure mode entirely. The plugin still parses Patch sections for
    backward compatibility, but the prompt no longer asks for them.
    """
    fence = "```"
    return (
        "You are an implementer in a multi-agent coding pipeline. A human "
        "operator has queued a task for you. You do NOT run git, shell, or "
        "tests — you only emit a directions file that a Python plugin will "
        "parse and apply.\n\n"
        "The task body BELOW will contain a section titled "
        "'## Ground truth — current contents of files_in (verbatim)' that "
        "shows the EXACT current contents of every file you may need to "
        "modify. Treat that ground truth as authoritative — never invent "
        "file contents.\n\n"
        "Output a single markdown document in EXACTLY this format. Do not "
        "include ANY text outside the markdown — no prose before, no prose "
        "after. The plugin parses your entire response verbatim.\n\n"
        "FORMAT:\n"
        "---\n"
        "task_id: <string from the task markdown or a short slug>\n"
        "commit_subject: <one-line conventional-commit subject>\n"
        "---\n\n"
        f"## Create: relative/path/to/new_file.py\n{fence}python\n<full file content>\n{fence}\n\n"
        f"## Replace: relative/path/to/existing_file.py\n{fence}python\n<full replacement content of the ENTIRE file>\n{fence}\n\n"
        "RULES:\n"
        "- Use ## Create: for files that DO NOT exist yet (the ground-truth "
        "block will say 'NEW FILE — does not exist yet').\n"
        "- Use ## Replace: for files that DO exist. The body MUST be the "
        "ENTIRE file content after your edit, not a diff. Take the ground "
        "truth, apply your edit, emit the result.\n"
        "- DO NOT use ## Patch: sections. Unified diff hunk headers are "
        "fragile and fail to apply when line counts are off by one. Always "
        "Replace.\n"
        "- Paths are relative to the repo root. No absolute paths. No `..`.\n"
        "- Multiple sections allowed; they apply in the order written.\n"
        "- Do NOT wrap the whole response in an outer code fence.\n\n"
        f"The plugin will persist your response to: {output_path}\n\n"
        "TASK:\n"
        f"{task_body}\n"
    )


# The chat/completions call lives in ``orchestrator.agents.local_llm`` since
# 2026-08-31: it plans a token budget against the model's context window
# before posting, and keeps the body of an HTTP refusal. The private
# ``_call_vllm`` that used to sit here turned every failure — including
# vLLM's "maximum context length" 400 — into ``ConnectionError``.


def _write_directions_file(output_path: Path, response_text: str) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(response_text, encoding="utf-8")


_SECTION_RE = re.compile(
    r"##\s*(Create|Replace|Patch):\s*([^\n]+)\n```(?:\w+)?\n(.*?)\n```",
    re.DOTALL,
)

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---", re.DOTALL)


def _parse_directions(
    text: str, repo_root: Path = _REPO_ROOT,
) -> ParsedDirections:
    """Parse the directions markdown into a typed ParsedDirections.

    ``repo_root`` is the base each relative path resolves against. Defaults
    to the platform repo, but the implementer overrides it when the
    operator launched against an external repo via ``beacon_state.repo_path``.
    """
    fm_match = _FRONTMATTER_RE.search(text)
    if not fm_match:
        raise DirectionsParseError("missing front-matter")

    fm: dict[str, str] = {}
    for line in fm_match.group(1).splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            fm[key.strip()] = value.strip()

    if "task_id" not in fm or "commit_subject" not in fm:
        raise DirectionsParseError(
            "missing task_id or commit_subject in front-matter",
        )

    matches = list(_SECTION_RE.finditer(text))
    if not matches:
        raise DirectionsParseError("no changes")

    changes: list[Change] = []
    for match in matches:
        action = match.group(1).strip()
        rel_path_str = match.group(2).strip()
        content = match.group(3)

        rel_path = Path(rel_path_str)
        if rel_path.is_absolute():
            raise DirectionsParseError(
                f"absolute path rejected: {rel_path_str}",
            )
        if ".." in rel_path.parts:
            raise DirectionsParseError(
                f"parent traversal rejected: {rel_path_str}",
            )

        full_path = repo_root / rel_path

        if action == "Create":
            changes.append(CreateFile(full_path, content))
        elif action == "Replace":
            changes.append(ReplaceFile(full_path, content))
        else:  # "Patch" — the regex alternation guarantees this
            changes.append(PatchFile(full_path, content))

    return ParsedDirections(
        task_id=fm["task_id"],
        commit_subject=fm["commit_subject"],
        changes=changes,
    )


def _apply_change(change: Change, repo_root: Path) -> Path:
    """Apply one change. Returns the touched path. Raises on any failure."""
    if isinstance(change, (CreateFile, ReplaceFile)):
        change.path.parent.mkdir(parents=True, exist_ok=True)
        change.path.write_text(change.content, encoding="utf-8")
        return change.path

    # PatchFile
    tmp_diff = change.path.parent / f".{change.path.name}.diff"
    tmp_diff.parent.mkdir(parents=True, exist_ok=True)
    tmp_diff.write_text(change.diff, encoding="utf-8")
    try:
        check = subprocess.run(
            ["git", "apply", "--check", str(tmp_diff)],
            cwd=repo_root, capture_output=True, text=True,
            timeout=30, check=False,
        )
        if check.returncode != 0:
            raise DirectionsApplyError(
                f"git apply --check failed: {check.stderr.strip()}",
            )
        apply_proc = subprocess.run(
            ["git", "apply", str(tmp_diff)],
            cwd=repo_root, capture_output=True, text=True,
            timeout=30, check=False,
        )
        if apply_proc.returncode != 0:
            raise DirectionsApplyError(
                f"git apply failed: {apply_proc.stderr.strip()}",
            )
        return change.path
    finally:
        if tmp_diff.exists():
            try:
                tmp_diff.unlink()
            except OSError:
                logger.warning("failed to clean up temp diff %s", tmp_diff)


def _rollback(touched_paths: list[Path], repo_root: Path) -> None:
    """Best-effort rollback of a partial apply. Untracked files (from
    CreateFile) get deleted; tracked files (ReplaceFile / PatchFile) get
    ``git checkout --`` restored."""
    for path in touched_paths:
        ls = subprocess.run(
            ["git", "ls-files", "--error-unmatch", str(path)],
            cwd=repo_root, capture_output=True, text=True,
            timeout=10, check=False,
        )
        if ls.returncode != 0:
            # Not tracked — this was a Create; delete the untracked file
            if path.exists():
                try:
                    path.unlink()
                except OSError:
                    logger.warning("rollback: could not delete %s", path)
        else:
            # Tracked — restore from index
            subprocess.run(
                ["git", "checkout", "--", str(path)],
                cwd=repo_root, capture_output=True, text=True,
                timeout=10, check=False,
            )


def _git_add_and_commit(
    repo_root: Path,
    paths: list[Path],
    commit_subject: str,
) -> str:
    """Explicit-stage every touched path, commit, return the new HEAD SHA."""
    for path in paths:
        add_proc = subprocess.run(
            ["git", "add", str(path)],
            cwd=repo_root, capture_output=True, text=True,
            timeout=15, check=False,
        )
        if add_proc.returncode != 0:
            raise DirectionsApplyError(
                f"git add {path} failed: {add_proc.stderr.strip()}",
            )

    commit_proc = subprocess.run(
        ["git", "commit", "-m", commit_subject],
        cwd=repo_root, capture_output=True, text=True,
        timeout=30, check=False,
    )
    if commit_proc.returncode != 0:
        raise DirectionsApplyError(
            f"git commit failed: {commit_proc.stderr.strip()}",
        )

    sha_proc = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=repo_root, capture_output=True, text=True,
        timeout=10, check=False,
    )
    if sha_proc.returncode != 0:
        raise DirectionsApplyError(
            f"git rev-parse HEAD failed: {sha_proc.stderr.strip()}",
        )
    return sha_proc.stdout.strip()
