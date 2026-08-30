"""Each AI node gets its own standing instructions — its own CLAUDE.md.

Doug's goal, 2026-08-25: *"have each ai node act as its own session, have
its own claude.md or relevant version of that."*

``prompt_template`` is the *task*: one user turn, gone afterwards.
Standing rules are a different thing — how this node works, what it may
touch, what "done" means for its corner of the repo. With nowhere to put
them, they ended up copy-pasted into task prompts; the shipped
``claude_cli`` default still carries "Make ONE focused commit" and "Do not
use --no-verify", which are standing rules wearing a task's clothes.

The vendors differ, which is the whole reason this is one shared helper:
Claude Code takes ``--append-system-prompt`` and layers it over any
CLAUDE.md it already loads, while Codex has no such flag at 0.149.1 and
must be told through the prompt. These tests pin both routes, and that an
empty value changes nothing so every existing node is unaffected.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from orchestrator.agents.node_identity import (
    prepend_instructions,
    resolve_instructions,
)
from orchestrator.agents import implementer_claude_cli as claude_mod
from orchestrator.agents.implementer_claude_cli import ClaudeCliImplementer
from orchestrator.agents.plugins import implementer_codex_cli as codex_mod
from orchestrator.agents.plugins.implementer_codex_cli import CodexCliImplementer


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    for key, value in (("user.email", "t@t"), ("user.name", "t")):
        subprocess.run(["git", "-C", str(tmp_path), "config", key, value], check=True)
    (tmp_path / "seed.txt").write_text("seed\n")
    subprocess.run(["git", "-C", str(tmp_path), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-qm", "seed"], check=True)
    monkeypatch.setattr(claude_mod, "_REPO_ROOT", tmp_path)
    monkeypatch.setattr(codex_mod, "_REPO_ROOT", tmp_path)
    return tmp_path


def _recorder(repo: Path) -> list[str]:
    """A stand-in agent that writes its own argv out for inspection."""
    return [
        "/bin/sh", "-c",
        f'cd "{repo}" && printf "%s\\n" "$@" > argv.txt '
        f'&& echo x > done.txt && git add -A && git commit -qm rec',
        "argv0",
    ]


def _argv(repo: Path) -> list[str]:
    """One argv entry per line.

    Only safe for single-line entries — a multi-line argument (Codex's
    combined prompt) is split across several lines, so read _raw() instead.
    """
    return (repo / "argv.txt").read_text().splitlines()


def _raw(repo: Path) -> str:
    """Everything the agent received, unsplit."""
    return (repo / "argv.txt").read_text()


# ── resolving what a node's instructions are ────────────────────────


def test_no_instructions_resolves_to_nothing():
    assert resolve_instructions("", "", Path("/tmp")) == ""
    assert resolve_instructions(None, None, Path("/tmp")) == ""


def test_inline_instructions_are_used(tmp_path: Path):
    assert resolve_instructions("Be terse.", "", tmp_path) == "Be terse."


def test_a_file_is_read_relative_to_the_workspace(tmp_path: Path):
    (tmp_path / "node.md").write_text("Only touch migrations.\n")
    assert resolve_instructions("", "node.md", tmp_path) == "Only touch migrations."


def test_a_file_and_inline_value_are_both_kept(tmp_path: Path):
    """Silently dropping half of what a node declares is the kind of
    quiet behaviour this codebase treats as a defect."""
    (tmp_path / "node.md").write_text("From the file.")
    out = resolve_instructions("And inline.", "node.md", tmp_path)
    assert "From the file." in out and "And inline." in out


def test_an_unreadable_file_degrades_rather_than_failing(tmp_path: Path):
    """Missing guidance should not fail a run that would otherwise work."""
    assert resolve_instructions("inline survives", "/nope/missing.md", tmp_path) == (
        "inline survives"
    )


def test_prepending_separates_rules_from_the_task():
    out = prepend_instructions("Be terse.", "Do the thing")
    assert "Be terse." in out and "Do the thing" in out
    assert out.index("Be terse.") < out.index("Do the thing")
    assert "# Task" in out


def test_prepending_nothing_leaves_the_prompt_alone():
    assert prepend_instructions("", "Do the thing") == "Do the thing"


# ── Claude: --append-system-prompt ──────────────────────────────────


def test_claude_passes_instructions_as_a_system_prompt(repo: Path):
    node = ClaudeCliImplementer(
        cli_cmd=_recorder(repo),
        prompt_template="the task",
        instructions="Only touch alembic migrations.",
        timeout_s=60,
    )
    assert node.run(task_md_path=repo / "t.md", beacon_state={}).success
    argv = _argv(repo)
    assert "--append-system-prompt" in argv
    assert "Only touch alembic migrations." in argv
    # The task still arrives last, where the CLI expects the prompt.
    assert argv[-1] == "the task"


def test_claude_without_instructions_passes_no_extra_flag(repo: Path):
    """Backwards compatibility: an existing node's argv is unchanged."""
    node = ClaudeCliImplementer(
        cli_cmd=_recorder(repo), prompt_template="the task", timeout_s=60
    )
    assert node.run(task_md_path=repo / "t.md", beacon_state={}).success
    argv = _argv(repo)
    assert "--append-system-prompt" not in argv
    assert argv[-1] == "the task"


def test_claude_reads_a_per_node_instructions_file(repo: Path):
    (repo / "alembic-node.md").write_text("Never edit models.py.\n")
    node = ClaudeCliImplementer(
        cli_cmd=_recorder(repo),
        prompt_template="the task",
        instructions_file="alembic-node.md",
        timeout_s=60,
    )
    assert node.run(task_md_path=repo / "t.md", beacon_state={}).success
    assert "Never edit models.py." in _argv(repo)


# ── Codex: no such flag, so it travels in the prompt ────────────────


def test_codex_folds_instructions_into_the_prompt(repo: Path):
    node = CodexCliImplementer(
        cli_cmd=_recorder(repo),
        prompt_template="the task",
        instructions="Only touch the frontend.",
        timeout_s=60,
    )
    assert node.run(task_md_path=repo / "t.md", beacon_state={}).success
    # Codex receives ONE argument, and it spans several lines, so the whole
    # recorded text is the prompt.
    prompt = _raw(repo)
    assert "Only touch the frontend." in prompt
    assert "the task" in prompt
    assert prompt.index("Only touch the frontend.") < prompt.index("the task")
    assert "# Task" in prompt


def test_codex_without_instructions_sends_the_bare_prompt(repo: Path):
    node = CodexCliImplementer(
        cli_cmd=_recorder(repo), prompt_template="the task", timeout_s=60
    )
    assert node.run(task_md_path=repo / "t.md", beacon_state={}).success
    assert _raw(repo).strip() == "the task"


# ── two nodes, two identities ───────────────────────────────────────


def test_two_nodes_of_the_same_kind_carry_different_instructions(repo: Path):
    """The point of the feature: same plugin, different standing rules."""
    for text in ("I am the migrations node.", "I am the tests node."):
        node = ClaudeCliImplementer(
            cli_cmd=_recorder(repo),
            prompt_template="the task",
            instructions=text,
            timeout_s=60,
        )
        node.run(task_md_path=repo / "t.md", beacon_state={})
        assert text in _argv(repo)
