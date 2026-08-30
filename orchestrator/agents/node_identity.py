"""Per-node identity: each AI node gets its own standing instructions.

Doug's goal, 2026-08-25: *"have each ai node act as its own session, have
its own claude.md or relevant version of that."*

A node's ``prompt_template`` is the *task* — one user turn, thrown away
afterwards. Standing rules are a different thing: how this node works, what
it may touch, what "done" means for its corner of the repo. Claude Code's
answer for a project is ``CLAUDE.md``; there was no per-node equivalent, so
house rules ended up copy-pasted into every node's task prompt. The default
``claude_cli`` template still carries two of them — "Make ONE focused commit"
and "Do not use --no-verify" — which are standing rules wearing a task's
clothes.

The mechanism differs per vendor, which is why this lives in one place:

* **Claude Code** takes ``--append-system-prompt``, layered on top of its
  normal system prompt *and* any ``CLAUDE.md`` it loads from the working
  directory. Node rules add to project rules rather than replacing them.
* **Codex** has no system-prompt flag at 0.149.1 — instructions reach it
  through the prompt, so they are prepended under a clear header.
* **Local vLLM** nodes already take ``system_prompt``; this feeds the same
  field.

An empty value changes nothing, so every existing node is unaffected.
"""
from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger(__name__)

#: Shared schema fragment, so every agent node describes this identically.
INSTRUCTIONS_SCHEMA: dict = {
    "type": "string",
    "format": "textarea",
    "description": (
        "Standing instructions for THIS node — its own CLAUDE.md. How it "
        "works, what it may touch, what done means. Layered on top of the "
        "project's own rules, not instead of them. Leave empty for none."
    ),
}

INSTRUCTIONS_FILE_SCHEMA: dict = {
    "type": "string",
    "description": (
        "Path to a file holding this node's standing instructions, instead "
        "of inlining them. Relative paths resolve against the workspace. "
        "Read at dispatch, so editing the file changes the next run."
    ),
}

_HEADER = "# Standing instructions for this node"


def resolve_instructions(
    inline: str | None,
    file_path: str | None,
    workspace: Path,
) -> str:
    """The node's standing instructions, or an empty string.

    A file and an inline value both present are concatenated rather than
    one silently winning — a node that carries both almost certainly means
    both, and quietly dropping half is the kind of silent behaviour this
    codebase treats as a defect.

    An unreadable file is logged and skipped rather than raised: a missing
    instructions file should degrade the node's guidance, not fail a run
    that would otherwise have worked.
    """
    parts: list[str] = []
    if file_path:
        candidate = Path(file_path)
        if not candidate.is_absolute():
            candidate = workspace / candidate
        try:
            text = candidate.read_text(encoding="utf-8").strip()
            if text:
                parts.append(text)
        except OSError as exc:
            logger.warning(
                "node instructions file %s could not be read: %s", candidate, exc
            )
    if inline and inline.strip():
        parts.append(inline.strip())
    return "\n\n".join(parts)


def prepend_instructions(instructions: str, prompt: str) -> str:
    """For agents with no system-prompt flag: fold rules into the prompt.

    Kept visually distinct from the task so a model is not left guessing
    which sentences are standing rules and which are this run's work.
    """
    if not instructions:
        return prompt
    return f"{_HEADER}\n\n{instructions}\n\n# Task\n\n{prompt}"
