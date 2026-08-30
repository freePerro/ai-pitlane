"""The second vendor, and the contract difference that makes it one.

Sprint ERG-1 S5. Verified against codex-cli 0.149.1 on 2026-08-25:
``codex exec --approve-for-me`` edits the working tree and stops. It
leaves the changes *uncommitted*. Claude Code's CLI commits its own work,
so ``claude_cli`` treats "a new commit appeared" as the success signal —
point that class at Codex and every successful run reports failure, with
the work sitting there uncommitted.

``codex_cli`` closes that gap by committing what the agent left behind.
These tests drive it with ``/bin/sh`` standing in for the agent, so the
suite needs no vendor, no network and no credentials, and each of the
three outcomes is pinned:

  agent committed        -> use its commit
  agent changed, didn't  -> this node commits, and says so
  agent did nothing      -> failure

The exit code is deliberately not the success signal. ``codex exec``
exits 0 on hard failures — observed on an unsupported-model error and
again on an unknown argument — so only the working tree is trusted. That
is the property most likely to be "simplified" away later, so it has its
own test.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from orchestrator.agents.plugins import implementer_codex_cli as mod
from orchestrator.agents.plugins.implementer_codex_cli import CodexCliImplementer


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    for key, value in (("user.email", "t@t"), ("user.name", "t")):
        subprocess.run(["git", "-C", str(tmp_path), "config", key, value], check=True)
    (tmp_path / "seed.txt").write_text("seed\n")
    subprocess.run(["git", "-C", str(tmp_path), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-qm", "seed"], check=True)
    monkeypatch.setattr(mod, "_REPO_ROOT", tmp_path)
    return tmp_path


def _agent(script: str) -> list[str]:
    return ["/bin/sh", "-c", script]


def _subjects(repo: Path) -> list[str]:
    """Commit subjects, newest first. One per line — not per word."""
    out = subprocess.run(
        ["git", "-C", str(repo), "log", "--format=%s"],
        capture_output=True, text=True, check=True,
    )
    return [line for line in out.stdout.splitlines() if line.strip()]


# ── the three outcomes ──────────────────────────────────────────────


def test_uncommitted_agent_work_is_committed_by_the_node(repo: Path):
    """The Codex case: files changed, nothing committed."""
    node = CodexCliImplementer(
        cli_cmd=_agent(f'cd "{repo}" && echo ok > hello.txt'),
        prompt_template="p",
        timeout_s=60,
        commit_message="codex_cli: apply slice",
    )
    result = node.run(task_md_path=repo / "task.md", beacon_state={})

    assert result.success, result.error
    assert result.commit_sha
    assert (repo / "hello.txt").read_text() == "ok\n"
    subject = subprocess.run(
        ["git", "-C", str(repo), "log", "-1", "--format=%s"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert subject == "codex_cli: apply slice"


def test_an_agent_that_commits_for_itself_keeps_its_own_commit(repo: Path):
    """The Claude case, through the same node — no double commit."""
    node = CodexCliImplementer(
        cli_cmd=_agent(
            f'cd "{repo}" && echo ok > hello.txt && git add -A '
            f'&& git commit -qm "the agent committed this"'
        ),
        prompt_template="p",
        timeout_s=60,
    )
    result = node.run(task_md_path=repo / "task.md", beacon_state={})

    assert result.success, result.error
    subjects = _subjects(repo)
    assert subjects[0] == "the agent committed this"
    # seed + the agent's commit. A third would mean this node committed
    # on top of work that was already committed.
    assert subjects == ["the agent committed this", "seed"]


def test_an_agent_that_changes_nothing_fails(repo: Path):
    """Doing nothing is not succeeding."""
    node = CodexCliImplementer(
        cli_cmd=_agent("true"), prompt_template="p", timeout_s=60
    )
    result = node.run(task_md_path=repo / "task.md", beacon_state={})
    assert not result.success
    assert "changed nothing" in (result.error or "")


# ── the exit code is not the signal ─────────────────────────────────


def test_work_done_with_a_nonzero_exit_still_succeeds(repo: Path):
    """codex exec exits 0 on hard failures, so the tree is the evidence.

    The converse matters too: an agent that did the work but exited
    nonzero has still done the work.
    """
    node = CodexCliImplementer(
        cli_cmd=_agent(f'cd "{repo}" && echo ok > hello.txt && exit 3'),
        prompt_template="p",
        timeout_s=60,
    )
    result = node.run(task_md_path=repo / "task.md", beacon_state={})
    assert result.success, result.error
    assert (repo / "hello.txt").exists()


def test_a_zero_exit_with_no_work_still_fails(repo: Path):
    """The failure mode actually observed from codex: exit 0, nothing done."""
    node = CodexCliImplementer(
        cli_cmd=_agent('echo "ERROR: model not supported"; exit 0'),
        prompt_template="p",
        timeout_s=60,
    )
    result = node.run(task_md_path=repo / "task.md", beacon_state={})
    assert not result.success
    assert "model not supported" in (result.error or "")


# ── options and edges ───────────────────────────────────────────────


def test_auto_commit_off_refuses_to_commit_for_the_agent(repo: Path):
    node = CodexCliImplementer(
        cli_cmd=_agent(f'cd "{repo}" && echo ok > hello.txt'),
        prompt_template="p",
        timeout_s=60,
        auto_commit=False,
    )
    result = node.run(task_md_path=repo / "task.md", beacon_state={})
    assert not result.success
    assert "auto_commit is off" in (result.error or "")
    assert (repo / "hello.txt").exists()  # the work is left for a human


def test_untracked_files_are_committed_too(repo: Path):
    """A brand-new file is the normal case for a code-writing agent."""
    node = CodexCliImplementer(
        cli_cmd=_agent(f'cd "{repo}" && mkdir -p sub && echo x > sub/new.py'),
        prompt_template="p",
        timeout_s=60,
    )
    assert node.run(task_md_path=repo / "t.md", beacon_state={}).success
    tracked = subprocess.run(
        ["git", "-C", str(repo), "ls-files"], capture_output=True, text=True, check=True
    ).stdout
    assert "sub/new.py" in tracked


def test_a_hung_agent_is_killed_at_the_timeout(repo: Path):
    node = CodexCliImplementer(
        cli_cmd=_agent("sleep 30"), prompt_template="p", timeout_s=1
    )
    result = node.run(task_md_path=repo / "t.md", beacon_state={})
    assert not result.success
    assert "timeout" in (result.error or "")


def test_a_missing_binary_is_reported_not_raised(repo: Path):
    node = CodexCliImplementer(
        cli_cmd=["/nonexistent/codex"], prompt_template="p", timeout_s=10
    )
    result = node.run(task_md_path=repo / "t.md", beacon_state={})
    assert not result.success
    assert "subprocess error" in (result.error or "")


def test_the_default_command_matches_the_verified_cli_surface(repo: Path):
    """0.149 removed --full-auto from exec; --approve-for-me replaced it."""
    cmd = CodexCliImplementer().cli_cmd
    assert cmd[:2] == ["codex", "exec"]
    assert "--approve-for-me" in cmd
    assert "--full-auto" not in cmd
