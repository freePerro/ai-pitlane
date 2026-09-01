"""GemmaStagingImplementer — turn a task markdown into a staged review folder.

Companion to GemmaLocalImplementer but for the staged-PR-generator pipeline
(decided 2026-04-26 Session 56). The orchestrator stages files; a human reviews
and commits by hand. No git ops in the target repo.

Pipeline shape:
1. Read the task markdown at ``task_md_path``.
2. Build the same structured prompt used by gemma_local (Create:/Replace:
   sections only — no Patch).
3. Dispatch to vLLM; write the full response to the orchestrator's
   ``ai-queue/gemma_work/<task_id>.md`` (audit artifact, same as gemma_local).
4. Parse the response into a ``ParsedDirections``.
5. Materialize each Create/Replace into ``<repo_path>/ai-queue/staged/<slice_id>/<rel_path>``.
   Path layout mirrors the target repo so a diff against main is trivial:
       ai-queue/staged/<slice_id>/tgd/control/models.py   (mirrors tgd/control/models.py)
6. Write a ``meta.json`` next to the staged files with:
       - slice_id, task_id, commit_subject
       - source_work_order (path)
       - generated_at (UTC ISO)
       - files: list of {rel_path, action, bytes}
       - vllm: {model, url}
7. Return an ``ImplementerResult(success=True, files_touched=[staged paths])``.
   ``commit_sha`` stays None — there is no commit. Doug commits on accept.

On any exception, return ``ImplementerResult(success=False, error=...)`` and
clean up the partial staging dir.
"""
from __future__ import annotations

import json
import logging
import re
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests  # noqa: F401 — tests substitute requests.post through this module

from orchestrator.agents import local_llm as _llm

from orchestrator.agents.target_repo import resolve_target_repo
from orchestrator.agents import register
from orchestrator.agents.protocols import Implementer, ImplementerResult
from orchestrator.paths import PATHS

logger = logging.getLogger(__name__)

#: The most this node asks for in one reply when ``max_tokens`` is 0 (fit).
#: The old fixed default; a whole-file Replace of a 40 KB file needs most of it.
_OUTPUT_CEILING = 16_000

_REPO_ROOT = PATHS.workspace_root


class DirectionsParseError(ValueError):
    """Gemma's response did not parse into a valid directions file."""


class DirectionsApplyError(RuntimeError):
    """A parsed directive failed to apply (e.g. AST patch could not locate target)."""


@dataclass(frozen=True)
class CreateFile:
    rel_path: Path
    content: str
    action: str = "create"


@dataclass(frozen=True)
class ReplaceFile:
    rel_path: Path
    content: str
    action: str = "replace"


@dataclass(frozen=True)
class PatchFunction:
    """AST-driven function-replacement patch.

    The implementer copies the original file from ``repo_root / rel_path`` into
    the staging dir, then for each (function_name, new_source) pair, parses the
    file's AST, locates the matching top-level FunctionDef, and splices the new
    source over its line range. Multiple replacements per file are applied in
    document order; positions are recomputed after each splice.
    """
    rel_path: Path
    replacements: tuple[tuple[str, str], ...]
    action: str = "patch"


Change = CreateFile | ReplaceFile | PatchFunction


@dataclass(frozen=True)
class ParsedDirections:
    task_id: str
    commit_subject: str
    changes: list[Change]
    blocker: tuple[str, str] | None = None  # (title, body) when Gemma flagged ambiguity


@register("implementer", "gemma_staging")
@register("implementer", "vllm_staging")
class GemmaStagingImplementer(Implementer):
    """Wrap a vLLM/llama.cpp OpenAI-compatible model to materialize a task
    markdown into a staged review folder.

    Registered under both ``gemma_staging`` (historical) and ``vllm_staging``
    (neutral). The class is implementer-agnostic via ``vllm_url`` + ``model``
    config — point it at the 3090 (Gemma 26B) or the 5060 (local_5060 7.5B)
    or any other OpenAI-compatible endpoint."""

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
                "staged_root": {
                    "type": "string",
                    "default": "",
                    "description": "Optional override for staged root. Default: <repo_path>/ai-queue/staged",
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
        staged_root: str = "",
        thinking: str = "inherit",
        context_window: int = 0,
        context_margin_tokens: int = _llm.DEFAULT_MARGIN_TOKENS,
        on_overflow: str = "fail",
    ) -> None:
        self.vllm_url = vllm_url
        self.model = model
        self.timeout_s = timeout_s
        self.max_tokens = max_tokens
        self.temperature = temperature
        self.staged_root = staged_root
        self.thinking = thinking
        self.context_window = context_window
        self.context_margin_tokens = context_margin_tokens
        self.on_overflow = on_overflow

    def run(
        self,
        task_md_path: Path,
        beacon_state: dict[str, Any],
    ) -> ImplementerResult:
        # repo_path is the target repo. Staging dir is rooted there so Doug
        # reviews + commits in one place.
        repo_root, repo_error = resolve_target_repo(
            beacon_state, label="implementer.gemma_staging",
        )
        if repo_error:
            return ImplementerResult(success=False, error=repo_error)

        slice_id = str(beacon_state.get("slice_id") or beacon_state.get("task_id") or "unknown_slice")
        task_id = str(beacon_state.get("task_id") or slice_id)

        # When the runtime is fanning this implementer over a ForEachBatch
        # (e.g. chunk_planner upstream), graph_runtime injects the active
        # ForEachItem at beacon_state["foreach_item"]. Derive a per-chunk
        # slice_id so staging dirs and audit artifacts don't collide across
        # iterations, and capture the chunk payload for prompt augmentation.
        foreach_item = beacon_state.get("foreach_item")
        chunk_payload: dict[str, Any] | None = None
        if isinstance(foreach_item, dict):
            value = foreach_item.get("value")
            if isinstance(value, dict) and value.get("members"):
                chunk_payload = value
                idx = value.get("chunk_index")
                if isinstance(idx, int):
                    suffix = f"__chunk{idx:02d}"
                    slice_id = f"{slice_id}{suffix}"
                    task_id = f"{task_id}{suffix}"

        staged_root = Path(self.staged_root) if self.staged_root else repo_root / "ai-queue" / "staged"
        staging_dir = staged_root / slice_id

        if not task_md_path.exists():
            return ImplementerResult(
                success=False,
                error=f"task file not found: {task_md_path}",
            )

        # Audit artifact stays in the platform repo (same as gemma_local), so
        # every Gemma response is recoverable for forensics regardless of which
        # target repo this dispatch hit.
        audit_dir = _REPO_ROOT / "ai-queue" / "gemma_work"
        audit_path = audit_dir / f"{task_id}.md"

        # Wipe any prior staging for this slice — this run is the new truth.
        if staging_dir.exists():
            shutil.rmtree(staging_dir)
        staging_dir.mkdir(parents=True, exist_ok=True)

        try:
            task_body = task_md_path.read_text(encoding="utf-8")
            if chunk_payload is not None:
                files_in = _extract_files_in(task_body)
                task_body = task_body + "\n\n" + _build_chunk_block(chunk_payload, files_in)
            system_prompt = beacon_state.get("system_prompt")
            sp_str = system_prompt if isinstance(system_prompt, str) else None
            prompt = _build_prompt(task_body, audit_path, slice_id, sp_str)
            chat = _call_vllm_result(
                self.vllm_url,
                self.model,
                prompt,
                self.timeout_s,
                self.max_tokens,
                self.temperature,
                system_prompt=system_prompt if isinstance(system_prompt, str) else None,
                thinking=self.thinking,
                context_window=self.context_window,
                context_margin_tokens=self.context_margin_tokens,
                on_overflow=self.on_overflow,
            )
            response_text = chat.content
            _write_audit(audit_path, response_text)

            if _is_protocol_deferred(response_text):
                return ImplementerResult(
                    success=True,
                    commit_sha=None,
                    files_touched=[],
                )

            parsed = _parse_directions(response_text)

            # Blocker escape valve — Gemma flagged ambiguity instead of
            # guessing. Surface the diagnostic as blocker.md, return
            # success=True (the pipeline ran cleanly; the OUTPUT is
            # "needs human research") with a structured blocked outcome.
            if parsed.blocker is not None:
                title, body = parsed.blocker
                blocker_md = (
                    f"# Blocker — slice {slice_id}\n\n"
                    f"**Title:** {title}\n\n"
                    f"```\n{body}\n```\n\n"
                    f"_audit:_ {audit_path}\n"
                )
                (staging_dir / "blocker.md").write_text(blocker_md, encoding="utf-8")
                (staging_dir / "meta.json").write_text(
                    json.dumps({
                        "slice_id": slice_id,
                        "task_id": parsed.task_id,
                        "blocker": {"title": title, "body": body},
                        "source_work_order": str(beacon_state.get("task_md") or task_md_path),
                        "generated_at": datetime.now(timezone.utc).isoformat(),
                        "vllm": {"model": self.model, "url": self.vllm_url},
                        "audit_artifact": str(audit_path),
                    }, indent=2, sort_keys=True),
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
                full.write_text(change.content, encoding="utf-8")
                staged_paths.append(full)
                file_records.append({
                    "rel_path": str(change.rel_path),
                    "action": change.action,
                    "bytes": len(change.content.encode("utf-8")),
                })

            meta = {
                "slice_id": slice_id,
                "task_id": parsed.task_id,
                "commit_subject": parsed.commit_subject,
                "source_work_order": str(beacon_state.get("task_md") or task_md_path),
                "handoff_path": str(beacon_state.get("handoff_path") or ""),
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "vllm": {"model": self.model, "url": self.vllm_url},
                "files": file_records,
                "audit_artifact": str(audit_path),
            }
            (staging_dir / "meta.json").write_text(
                json.dumps(meta, indent=2, sort_keys=True), encoding="utf-8",
            )

            return ImplementerResult(
                success=True,
                commit_sha=None,
                files_touched=staged_paths,
                usage=chat.usage,
            )

        except DirectionsParseError as exc:
            _cleanup_staging(staging_dir)
            return ImplementerResult(
                success=False,
                error=f"parse error: {exc}",
            )
        except Exception as exc:  # noqa: BLE001 — bounded surface, return structured failure
            logger.exception("GemmaStagingImplementer: unexpected failure")
            _cleanup_staging(staging_dir)
            return ImplementerResult(
                success=False,
                error=f"{type(exc).__name__}: {exc}",
            )


# ── helpers ─────────────────────────────────────────────────────────────


def _build_prompt_protocol_active(
    task_body: str, audit_path: Path, slice_id: str,
) -> str:
    """User prompt for protocol-active dispatches. Owns no FORMAT spec —
    the system prompt does. Just delivers the task body."""
    return (
        "You are an implementer in a multi-agent coding pipeline. The "
        "FORMAT spec for your output is in the SYSTEM prompt above — "
        "follow it exactly. Do not invent any other directive shapes. "
        "Your entire response is parsed verbatim by a downstream Python "
        "plugin; emit ONLY the directives the system prompt specifies, "
        "with no prose before, after, or between.\n\n"
        f"task_id: {slice_id}\n\n"
        "TASK BODY (the work-order):\n"
        "──────────────────────────\n"
        f"{task_body}\n"
    )


def _build_prompt(
    task_body: str,
    audit_path: Path,
    slice_id: str,
    system_prompt: str | None = None,
) -> str:
    """Same prompt shape as gemma_local — Create/Replace only, no Patch.

    Protocol-aware short-circuit: if the system_prompt contains a
    ``PROTOCOL:`` declaration (set by ``primitive_prompt_compose``), the
    user message OMITS the implementer's own FORMAT/RULES block. The
    system prompt owns the format spec; the user message becomes a
    short preamble + the task body. This prevents the model from
    seeing TWO competing FORMAT specs and latching onto the wrong one.
    """
    if isinstance(system_prompt, str) and "PROTOCOL:" in system_prompt:
        return _build_prompt_protocol_active(task_body, audit_path, slice_id)

    fence = "```"
    return (
        "You are an implementer in a multi-agent coding pipeline. A human "
        "operator has queued a task for you. You do NOT run git, shell, or "
        "tests — you only emit a directions file that a Python plugin will "
        "parse and stage for human review.\n\n"
        "The task body BELOW will contain a section titled "
        "'## Ground truth — current contents of files_in (verbatim)' that "
        "shows the EXACT current contents of every file you may need to "
        "modify. Treat that ground truth as authoritative — never invent "
        "file contents.\n\n"
        "The task body MAY ALSO contain a section titled "
        "'## Ground truth — context_window (verbatim source to copy into "
        "files_in)'. The lines inside that section are SOURCE CODE FROM A "
        "RELATED FILE, provided as authoritative ground truth. They are "
        "NOT the current contents of files in your files_in list — they "
        "are source you must COPY INTO the destination files listed in "
        "files_in. Use them verbatim when constructing those new files. "
        "Do not invent content outside that block.\n\n"
        "If the task body includes a section titled '## Tests (authored "
        "by reviewer)' or similar, those tests are AUTHORITATIVE — your "
        "source code MUST make those tests pass without modifying the test "
        "file. Do NOT emit a Replace for any test file the reviewer "
        "supplied. If the supplied tests appear contradictory or impossible "
        "given the rest of the spec, use the Blocker escape valve below.\n\n"
        "Output a single markdown document in EXACTLY this format. Do not "
        "include ANY text outside the markdown — no prose before, no prose "
        "after. The plugin parses your entire response verbatim.\n\n"
        "FORMAT:\n"
        "---\n"
        f"task_id: {slice_id}\n"
        "commit_subject: <one-line conventional-commit subject>\n"
        "---\n\n"
        f"## Create: relative/path/to/new_file.py\n{fence}python\n<full file content>\n{fence}\n\n"
        f"## Replace: relative/path/to/existing_file.py\n{fence}python\n<full replacement content of the ENTIRE file>\n{fence}\n\n"
        "OUTPUT BUDGET — when the task body has a "
        "'## Ground truth — context_window' block AND the work consists "
        "entirely of copying named helpers from that block into "
        "destination files in files_in, prefer a single ## Manifest "
        "section over re-emitting the helper bodies. Each manifest line "
        "names a helper from the context_window and its destination. "
        "A downstream primitive (apply_manifest) reads each name from "
        "the context_window block and writes the verbatim source to "
        "the destination — you do not have to re-emit the source text. "
        "This keeps your output well under the token budget for tasks "
        "that copy many helpers.\n\n"
        "## Manifest\n"
        "copy: helper_name_1 → relative/path/to/dest.py\n"
        "copy: helper_name_2 → relative/path/to/dest.py\n"
        "copy: another_name  → relative/path/to/other_dest.py\n\n"
        "RULES for ## Manifest: each `copy:` line must reference a "
        "helper name that appears in the context_window block (the names "
        "are the JSON `name` fields in each `### ...` subheading). The "
        "destination is a relative path that will be created in the "
        "staging dir. Manifest order is preserved within each "
        "destination. You MAY combine ## Manifest with ## Create (e.g., "
        "Create the empty `__init__.py` and Manifest the helpers).\n\n"
        "ESCAPE VALVE — when the spec is unclear, contradicts the ground "
        "truth, or asks for something you cannot verify against the actual "
        "codebase, emit a SINGLE Blocker section INSTEAD of any Create/"
        "Replace and stop. The Blocker title is a short summary; the body "
        "explains exactly what's missing or contradictory and what the "
        "human must clarify:\n\n"
        f"## Blocker: brief title\n{fence}\n"
        "What I cannot resolve: <specific question or contradiction>\n"
        "What I'd need: <the concrete fact / file content / decision needed>\n"
        "What I see in ground truth: <quote the relevant ground-truth lines>\n"
        f"{fence}\n\n"
        "Blocker is preferred over guessing. A Blocker stops the pipeline "
        "for human review; guessing produces wrong code that wastes review "
        "time. When in doubt, file a Blocker.\n\n"
        "RULES:\n"
        "- Use ## Create: for files that DO NOT exist yet (the ground-truth "
        "block will say 'NEW FILE — does not exist yet').\n"
        "- Use ## Replace: for files that DO exist. The body MUST be the "
        "ENTIRE file content after your edit, not a diff. Take the ground "
        "truth, apply your edit, emit the result.\n"
        "- VERBATIM REPRODUCTION RULE (load-bearing — caused 57 syntax "
        "errors in a real slice when violated): when the "
        "ground truth block contains a file you are Replacing, your "
        "Replace body MUST contain the ground-truth bytes character-for-"
        "character, INCLUDING every line you don't need to change. Only "
        "the SPECIFIC characters required by the work-order's edit may "
        "differ from ground truth. Do NOT paraphrase. Do NOT skip lines. "
        "Do NOT 'optimize' code you didn't author. Do NOT collapse "
        "whitespace. Do NOT shorten comments. Do NOT re-order imports. If "
        "the work-order says 'add a key to a dict', the dict's other "
        "entries appear in your output IN THE EXACT ORDER and EXACT "
        "FORMATTING they appeared in ground truth, with your one new key "
        "added in the requested position. Every other function, class, "
        "constant, blank line, and comment in the file gets reproduced "
        "verbatim. If you cannot fit the verbatim reproduction in your "
        "output budget, file a Blocker — do NOT truncate.\n"
        "- DO NOT use ## Patch: sections.\n"
        "- Do NOT modify test files supplied by the reviewer in the task "
        "body. Treat them as the contract.\n"
        "- Paths are relative to the repo root. No absolute paths. No `..`.\n"
        "- Multiple Create/Replace sections allowed; they apply in the "
        "order written.\n"
        "- A Blocker section is mutually exclusive with Create/Replace — "
        "if you emit a Blocker, emit nothing else.\n"
        "- Do NOT wrap the whole response in an outer code fence.\n"
        "- ALLOWED FILES: emit Create/Replace ONLY for paths listed in the "
        "work-order's `## files_in` block. NEVER touch any other file. If "
        "the work-order's files_in does not include `tgd/main.py`, do not "
        "emit a Replace for `tgd/main.py`. If you believe another file must "
        "change to satisfy the spec, file a Blocker — do not silently "
        "expand scope.\n"
        "- ALL files_in PATHS MUST APPEAR in your output. If the work-order "
        "lists 2 paths in `## files_in`, you must emit either 2 Create/"
        "Replace sections covering both paths OR a Blocker. Common miss: "
        "the Acceptance Criteria say 'EXTEND tgd/foo/client.py' and "
        "files_in includes both `client.py` (existing) and a new test "
        "file. You MUST emit both — a Replace for client.py with the new "
        "methods added (full file content with extension), AND a Create "
        "for the test. Emitting only the test leaves the source unchanged "
        "and the tests fail with AttributeError. The ground-truth block "
        "shows the current contents of client.py — apply your additions "
        "to it and emit the result.\n"
        "- SCOPE NOTES: if the work-order has a quoted note at the top "
        "(e.g. '> Scope reduced …', '> Scope shrunk …'), that note "
        "OVERRIDES the original Acceptance Criteria. Honor the reduced "
        "scope. Do not re-implement what the note explicitly drops.\n"
        "- CONTRACT SIGNATURE: if the work-order's `## Contract` block "
        "imports a function from your source module (e.g. "
        "`from tgd.tools.foo import run_backfill_on_engine`), your source "
        "MUST expose that EXACT name with the EXACT signature the contract "
        "calls. Do not invent a different name (`run_backfill` ≠ "
        "`run_backfill_on_engine`). Match the contract verbatim.\n"
        "- ASCII-ONLY CODE: every Python identifier, keyword argument, and "
        "string literal you emit must be ASCII (or, for string literals, "
        "intentional well-formed unicode such as user-facing English text). "
        "NEVER emit a non-ASCII keyword argument name. Example: SQLAlchemy's "
        "`state.get_history(\"phone\", passive=True)` — the kwarg is "
        "`passive`, ASCII only. If you are unsure of an API's kwarg, file a "
        "Blocker rather than guessing in another language's script.\n\n"
        f"The plugin will persist your full response to: {audit_path}\n"
        "Each file you emit will be staged at: <repo>/ai-queue/staged/"
        f"{slice_id}/<rel_path> for human review before any git commit.\n\n"
        "TASK:\n"
        f"{task_body}\n"
    )


_FILES_IN_RE = re.compile(
    r"^##\s+files_in\s*\n((?:^[\-\*].*\n?)+)",
    re.MULTILINE,
)


def _extract_files_in(task_body: str) -> list[str]:
    """Pull the bullet-list items under a `## files_in` heading out of
    the work-order body. Returns the raw lines verbatim (without the
    leading bullet) so we can echo them back to Gemma unmodified."""
    m = _FILES_IN_RE.search(task_body)
    if not m:
        return []
    out: list[str] = []
    for line in m.group(1).splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith("-") or s.startswith("*"):
            s = s[1:].strip()
        out.append(s)
    return out


def _build_chunk_block(payload: dict[str, Any], files_in: list[str]) -> str:
    """Render a chunk_planner item value as a literal-source section.

    The planner emits one ForEachItem per chunk; ``payload`` is the item's
    ``value`` dict — keys: ``members`` (list of {name,kind,source,
    references,file,line}), ``chunk_index``, ``chunk_count``. We splice
    each member's verbatim source into the prompt so Gemma operates on a
    bounded literal excerpt rather than re-reading a multi-thousand-line
    target file from ``files_in``.
    """
    fence = "```"
    members = payload.get("members") or []
    idx = payload.get("chunk_index")
    total = payload.get("chunk_count")
    header_idx = (idx + 1) if isinstance(idx, int) else "?"
    header_total = total if isinstance(total, int) else "?"
    if files_in:
        files_in_block = "\n".join(f"- `{p}`" for p in files_in)
        destination_directive = (
            "Emit Create/Replace ONLY for the paths listed in `files_in` "
            "above. Do NOT invent a different filename. Do NOT use a "
            "different module path. The work-order's files_in is the "
            "contract for where this code lands.\n\n"
            f"files_in (verbatim from the work-order):\n{files_in_block}\n"
        )
    else:
        destination_directive = (
            "Use the destination path specified in the work-order's "
            "`## files_in` section. Do not invent a different filename."
        )
    lines: list[str] = [
        f"## Chunk {header_idx} of {header_total} — extract these helpers (literal source)",
        "",
        destination_directive,
        "",
        "Each block below is the VERBATIM current source of one helper. "
        "Append every helper in this chunk to the destination file. "
        "Reproduce each body character-for-character. Do NOT modify "
        "behavior; this is a mechanical move.",
        "",
    ]
    for m in members:
        name = m.get("name", "?")
        kind = m.get("kind", "def")
        src_file = m.get("file", "?")
        src_line = m.get("line", "?")
        refs = m.get("references") or []
        refs_str = ", ".join(refs) if refs else "(none)"
        lines.append(f"### {kind} `{name}` — from {src_file}:{src_line}")
        lines.append(f"Free-name references: {refs_str}")
        lines.append("")
        lines.append(f"{fence}python")
        lines.append(str(m.get("source", "")).rstrip("\n"))
        lines.append(fence)
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _call_vllm(
    url: str,
    model: str,
    prompt: str,
    timeout_s: int,
    max_tokens: int,
    temperature: float,
    *,
    system_prompt: str | None = None,
    thinking: str = "inherit",
    context_window: int = 0,
    context_margin_tokens: int = _llm.DEFAULT_MARGIN_TOKENS,
    on_overflow: str = "fail",
) -> str:
    """Build the messages, then let ``local_llm.chat`` budget and post.

    Kept under its old name because ``primitive_prompt_template`` tests
    call it directly to check the system-message rule: an empty
    ``system_prompt`` is no override, the same as ``None``.
    Returns the reply text; :func:`_call_vllm_result` returns the whole
    :class:`~orchestrator.agents.local_llm.ChatResult`, usage included.
    """
    return _call_vllm_result(
        url, model, prompt, timeout_s, max_tokens, temperature,
        system_prompt=system_prompt, thinking=thinking,
        context_window=context_window,
        context_margin_tokens=context_margin_tokens,
        on_overflow=on_overflow,
    ).content


def _call_vllm_result(
    url: str,
    model: str,
    prompt: str,
    timeout_s: int,
    max_tokens: int,
    temperature: float,
    *,
    system_prompt: str | None = None,
    thinking: str = "inherit",
    context_window: int = 0,
    context_margin_tokens: int = _llm.DEFAULT_MARGIN_TOKENS,
    on_overflow: str = "fail",
) -> _llm.ChatResult:
    """The call behind :func:`_call_vllm`, returning the ``ChatResult`` so
    the implementer can record what the call cost (``usage``)."""
    messages: list[dict[str, str]] = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": prompt})
    return _llm.chat(
        endpoint=url,
        model=model,
        messages=messages,
        timeout_s=timeout_s,
        max_tokens=max_tokens,
        temperature=temperature,
        thinking=thinking,
        context_window=context_window,
        context_margin_tokens=context_margin_tokens,
        on_overflow=on_overflow,
        output_ceiling=_OUTPUT_CEILING,
    )


def _write_audit(audit_path: Path, response_text: str) -> None:
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    audit_path.write_text(response_text, encoding="utf-8")


_DEFERRED_PROTOCOL_MARKERS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^##\s+Redirect\b", re.MULTILINE),
)


def _is_protocol_deferred(text: str) -> bool:
    return any(p.search(text) for p in _DEFERRED_PROTOCOL_MARKERS)


_SECTION_RE = re.compile(
    r"##\s*(Create|Replace):\s*([^\n]+)\n```(?:\w+)?\n(.*?)\n```",
    re.DOTALL,
)
# AST-driven function replacement. Header line names the target file; one or
# more `### replace_function: <name>` subsections each carry a fenced python
# block that becomes the new source for that top-level def.
_PATCH_RE = re.compile(
    r"^##\s*Patch\s*:\s*([^\n]+)\n"
    r"((?:^###\s*replace_function\s*:\s*\S+\s*\n```(?:\w+)?\n.*?\n```\s*\n?)+)",
    re.DOTALL | re.MULTILINE,
)
_PATCH_REPLACEMENT_RE = re.compile(
    r"^###\s*replace_function\s*:\s*(\S+)\s*\n```(?:\w+)?\n(.*?)\n```",
    re.DOTALL | re.MULTILINE,
)
_BLOCKER_RE = re.compile(
    r"##\s*Blocker:\s*([^\n]+)\n```(?:\w+)?\n(.*?)\n```",
    re.DOTALL,
)
# Closing of the front-matter block is lenient: either an explicit ``---``
# fence (the documented format) or a blank line directly before the first
# ``## Section`` header. Gemma reliably forgets the closing fence when the
# next line is itself a delimiter; rejecting on that produces parse failures
# instead of useful staged output.
_FRONTMATTER_RE = re.compile(
    r"^---\s*\n(.*?)(?:\n---\s*\n|\n+(?=##\s))",
    re.DOTALL,
)


def _parse_directions(text: str) -> ParsedDirections:
    # Bare-Blocker fast path: when Gemma escapes for missing context, she
    # reliably skips the front-matter prefix. Treat a top-level Blocker
    # block as a complete response on its own — front-matter is only
    # meaningful for Create/Replace flows.
    blocker_match = _BLOCKER_RE.search(text)

    fm_match = _FRONTMATTER_RE.search(text)
    if not fm_match:
        if blocker_match:
            title = blocker_match.group(1).strip()
            body = blocker_match.group(2).strip()
            return ParsedDirections(
                task_id="unknown_slice",
                commit_subject=f"BLOCKER: {title}",
                changes=[],
                blocker=(title, body),
            )
        raise DirectionsParseError("missing front-matter")

    fm: dict[str, str] = {}
    for line in fm_match.group(1).splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            fm[key.strip()] = value.strip()

    if "task_id" not in fm or "commit_subject" not in fm:
        raise DirectionsParseError("missing task_id or commit_subject in front-matter")

    # Blocker takes precedence — if Gemma escaped, no Create/Replace is
    # accepted. The pipeline halts and surfaces the diagnostic.
    if blocker_match:
        title = blocker_match.group(1).strip()
        body = blocker_match.group(2).strip()
        return ParsedDirections(
            task_id=fm["task_id"],
            commit_subject=fm["commit_subject"],
            changes=[],
            blocker=(title, body),
        )

    section_matches = list(_SECTION_RE.finditer(text))
    patch_matches = list(_PATCH_RE.finditer(text))
    if not section_matches and not patch_matches:
        raise DirectionsParseError(
            "no Create/Replace/Patch sections found (and no Blocker)"
        )

    # Preserve document order across both directive families so a single
    # WO that mixes ## Create and ## Patch lines applies in the order it
    # was authored.
    annotated: list[tuple[int, str, Any]] = []
    for m in section_matches:
        annotated.append((m.start(), "section", m))
    for m in patch_matches:
        annotated.append((m.start(), "patch", m))
    annotated.sort(key=lambda t: t[0])

    changes: list[Change] = []
    for _, kind, match in annotated:
        if kind == "section":
            action = match.group(1).strip()
            rel_path_str = match.group(2).strip()
            content = match.group(3)

            rel_path = Path(rel_path_str)
            if rel_path.is_absolute():
                raise DirectionsParseError(
                    f"absolute path rejected: {rel_path_str}"
                )
            if ".." in rel_path.parts:
                raise DirectionsParseError(
                    f"parent traversal rejected: {rel_path_str}"
                )

            if action == "Create":
                changes.append(CreateFile(rel_path, content))
            else:  # Replace
                changes.append(ReplaceFile(rel_path, content))
        else:  # patch
            rel_path_str = match.group(1).strip()
            replacements_blob = match.group(2)

            rel_path = Path(rel_path_str)
            if rel_path.is_absolute():
                raise DirectionsParseError(
                    f"absolute path rejected: {rel_path_str}"
                )
            if ".." in rel_path.parts:
                raise DirectionsParseError(
                    f"parent traversal rejected: {rel_path_str}"
                )

            replacements: list[tuple[str, str]] = []
            for sub in _PATCH_REPLACEMENT_RE.finditer(replacements_blob):
                fn_name = sub.group(1).strip()
                new_source = sub.group(2)
                if not fn_name.isidentifier():
                    raise DirectionsParseError(
                        f"replace_function name not a valid identifier: {fn_name}"
                    )
                replacements.append((fn_name, new_source))

            if not replacements:
                raise DirectionsParseError(
                    f"## Patch: {rel_path_str} has no ### replace_function: blocks"
                )
            changes.append(PatchFunction(rel_path, tuple(replacements)))

    return ParsedDirections(
        task_id=fm["task_id"],
        commit_subject=fm["commit_subject"],
        changes=changes,
    )


def apply_function_patch(
    *, original_source: str, function_name: str, new_source: str,
) -> str:
    """Replace the top-level def named `function_name` in `original_source`
    with `new_source`. Returns the rewritten file text.

    Uses ast for location only — the new source is spliced verbatim, so
    callers can rely on byte-for-byte preservation outside the target def.
    """
    import ast as _ast

    try:
        tree = _ast.parse(original_source)
    except SyntaxError as exc:
        raise DirectionsApplyError(
            f"original file is not valid Python: {exc}"
        ) from exc

    target = None
    for node in tree.body:
        if isinstance(node, (_ast.FunctionDef, _ast.AsyncFunctionDef)) and node.name == function_name:
            target = node
            break
    if target is None:
        raise DirectionsApplyError(
            f"top-level function '{function_name}' not found"
        )

    # Include leading decorators in the replaced range so re-emitting decorators
    # in the new source remains the author's choice (and we never strand stale
    # decorators above a fresh body).
    start_line = (
        min((d.lineno for d in target.decorator_list), default=target.lineno)
    )
    end_line = target.end_lineno
    if end_line is None:
        raise DirectionsApplyError(
            f"could not locate end of '{function_name}'"
        )

    lines = original_source.splitlines(keepends=True)
    head = "".join(lines[: start_line - 1])
    tail = "".join(lines[end_line:])
    new_block = new_source if new_source.endswith("\n") else new_source + "\n"
    return head + new_block + tail


def _cleanup_staging(staging_dir: Path) -> None:
    """Best-effort wipe of a partial staging dir on failure."""
    if staging_dir.exists():
        try:
            shutil.rmtree(staging_dir)
        except OSError:
            logger.warning("staging cleanup failed for %s", staging_dir)
