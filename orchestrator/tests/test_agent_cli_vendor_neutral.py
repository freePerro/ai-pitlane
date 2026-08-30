"""The CLI implementer drives *an* agent, not *Claude* (ERG-1 S5).

The framework's claim is "swap any node, run any model". For coding-agent
CLIs that claim rests entirely on ``implementer.claude_cli``, whose
``cli_cmd`` is a configurable array and whose ``run()`` does
``subprocess.run(cli_cmd + [prompt])`` and then captures whatever commit
appeared. Nothing else in it is Claude-specific — the name is.

These tests turn that from an assertion into a property, using ``/bin/sh``
as a stand-in agent so the suite needs no vendor, no network and no
credentials. If a future change couples the node to Claude, they go red.

They also pin the limitation found while writing them, so it is a known
fact rather than a surprise: the node runs in ``_REPO_ROOT``, the
orchestrator's own workspace, and captures commits from it. The runtime
resolves an ``execution_context.target_repo`` and scanners honour it, but
this node never receives it, so it cannot operate on an external
repository. See the ERG-1 S5 halt note.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from orchestrator.agents import implementer_claude_cli as mod
from orchestrator.agents.implementer_claude_cli import ClaudeCliImplementer


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A throwaway git repo standing in for the orchestrator workspace."""
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    for key, value in (("user.email", "t@t"), ("user.name", "t")):
        subprocess.run(["git", "-C", str(tmp_path), "config", key, value], check=True)
    (tmp_path / "seed.txt").write_text("seed\n")
    subprocess.run(["git", "-C", str(tmp_path), "add", "-A"], check=True)
    subprocess.run(
        ["git", "-C", str(tmp_path), "commit", "-qm", "seed"], check=True
    )
    # run() reads the module global at call time, so patching it here
    # redirects both the subprocess cwd and the SHA capture.
    monkeypatch.setattr(mod, "_REPO_ROOT", tmp_path)
    return tmp_path


def _agent(script: str) -> list[str]:
    """A fake agent CLI. The prompt arrives as the trailing argv entry."""
    return ["/bin/sh", "-c", script + ' # prompt follows as "$0"']


def test_an_arbitrary_cli_is_invoked_and_its_commit_captured(repo: Path):
    """Vendor neutrality, proven: no Claude, no network, no credentials."""
    node = ClaudeCliImplementer(
        cli_cmd=_agent(
            f'cd "{repo}" && echo hi > made.txt && git add -A '
            f'&& git commit -qm "from the fake agent"'
        ),
        prompt_template="do the thing",
        timeout_s=60,
    )
    result = node.run(task_md_path=repo / "task.md", beacon_state={})

    assert result.success, result.error
    assert result.commit_sha
    assert (repo / "made.txt").read_text() == "hi\n"
    subject = subprocess.run(
        ["git", "-C", str(repo), "log", "-1", "--format=%s"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert subject == "from the fake agent"


def test_the_prompt_reaches_the_cli_as_the_last_argument(repo: Path):
    """``cmd = cli_cmd + [prompt]`` — the contract any agent CLI must meet."""
    node = ClaudeCliImplementer(
        cli_cmd=_agent(
            f'cd "{repo}" && printf %s "$0" > prompt.txt && git add -A '
            f'&& git commit -qm captured'
        ),
        prompt_template="THE-PROMPT-TEXT",
        timeout_s=60,
    )
    result = node.run(task_md_path=repo / "task.md", beacon_state={})
    assert result.success, result.error
    assert (repo / "prompt.txt").read_text() == "THE-PROMPT-TEXT"


def test_an_agent_that_commits_nothing_is_reported_as_failure(repo: Path):
    """No silent success: doing nothing is not the same as succeeding."""
    node = ClaudeCliImplementer(
        cli_cmd=_agent("true"), prompt_template="p", timeout_s=60
    )
    result = node.run(task_md_path=repo / "task.md", beacon_state={})
    assert not result.success
    assert result.error


def test_an_agent_that_exits_nonzero_without_committing_fails(repo: Path):
    """Relevant to Codex, whose exec exits 0 even on a hard API error —
    which is why the commit, not the exit code, is the success signal."""
    node = ClaudeCliImplementer(
        cli_cmd=_agent("exit 3"), prompt_template="p", timeout_s=60
    )
    result = node.run(task_md_path=repo / "task.md", beacon_state={})
    assert not result.success


def test_a_hung_agent_is_killed_at_the_timeout(repo: Path):
    node = ClaudeCliImplementer(
        cli_cmd=_agent("sleep 30"), prompt_template="p", timeout_s=1
    )
    result = node.run(task_md_path=repo / "task.md", beacon_state={})
    assert not result.success
    assert "timeout" in (result.error or "")


def test_a_missing_binary_is_reported_not_raised(repo: Path):
    node = ClaudeCliImplementer(
        cli_cmd=["/nonexistent/agent-cli"], prompt_template="p", timeout_s=10
    )
    result = node.run(task_md_path=repo / "task.md", beacon_state={})
    assert not result.success
    assert "subprocess error" in (result.error or "")


def test_the_default_command_is_claude_but_only_as_a_default(repo: Path):
    """The Claude default is configuration, not coupling."""
    assert ClaudeCliImplementer().cli_cmd[0] == "claude"
    schema_default = ClaudeCliImplementer.config_schema()["properties"]["cli_cmd"][
        "default"
    ]
    assert schema_default[0] == "claude"
    assert ClaudeCliImplementer(cli_cmd=["codex", "exec"]).cli_cmd == ["codex", "exec"]


def test_the_node_operates_on_repo_root_not_a_target_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Known limitation, pinned so it is a fact rather than a surprise.

    The runtime resolves ``execution_context.target_repo`` and scanners
    honour it, but ``Implementer.run(task_md_path, beacon_state)`` has no
    context parameter, so this node cannot be pointed anywhere else. A
    multi-vendor demo against an external repository needs that gap closed
    first — a protocol change across all 18 implementers, deliberately not
    attempted inside this slice.
    """
    workspace = tmp_path / "workspace"
    target = tmp_path / "target"
    for path in (workspace, target):
        subprocess.run(["git", "init", "-q", str(path)], check=True)
        for key, value in (("user.email", "t@t"), ("user.name", "t")):
            subprocess.run(["git", "-C", str(path), "config", key, value], check=True)
        (path / "seed.txt").write_text("seed\n")
        subprocess.run(["git", "-C", str(path), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(path), "commit", "-qm", "seed"], check=True)
    monkeypatch.setattr(mod, "_REPO_ROOT", workspace)

    node = ClaudeCliImplementer(
        cli_cmd=["/bin/sh", "-c", "pwd > where.txt; git add -A; git commit -qm w"],
        prompt_template="p",
        timeout_s=60,
    )
    node.run(task_md_path=target / "task.md", beacon_state={})

    # It wrote into the workspace, not into the repo the task belongs to.
    assert (workspace / "where.txt").exists()
    assert not (target / "where.txt").exists()
