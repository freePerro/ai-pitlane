"""Pointing a node at a repo that is not the orchestrator's own.

Doug, 2026-08-25: *"Lets start a new private repo for testing that we can
connect it to."* a scratch repository is that repo. Connecting to it means an
agent node has to be able to work somewhere other than `PATHS.workspace_root`
— because a run that goes wrong should not commit into the engine that is
running it.

The channel already existed: the runtime spreads `trigger.metadata` into
`beacon_state`, and `work_order_picker` emits `repo_path`. What was missing
was that the two CLI implementers ignored it and hardcoded the platform repo.

Three implementers had already solved this, three different ways, and the
differences were real rather than accidental — a node that *commits* needs a
git working tree and can sensibly default to the platform repo, while one
that only *stages* files needs to be told where and need not be a repository
at all. `resolve_target_repo` keeps both contracts and spells them out per
caller; the tests below pin each contract separately so a future "cleanup"
cannot quietly collapse them.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from orchestrator.agents import implementer_claude_cli as claude_mod
from orchestrator.agents.implementer_claude_cli import ClaudeCliImplementer
from orchestrator.agents.plugins import implementer_codex_cli as codex_mod
from orchestrator.agents.plugins.implementer_codex_cli import CodexCliImplementer
from orchestrator.agents.target_repo import resolve_target_repo
from orchestrator.tests.test_node_session import (
    CLAUDE_JSON, CODEX_JSONL, _CLAUDE_BODY, _CODEX_BODY, _fake,
)


def _git_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    for key, value in (("user.email", "t@t"), ("user.name", "t")):
        subprocess.run(["git", "-C", str(path), "config", key, value], check=True)
    (path / "seed.txt").write_text("seed\n")
    subprocess.run(["git", "-C", str(path), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-qm", "seed"], check=True)
    return path


def _head(path: Path) -> str:
    return subprocess.run(
        ["git", "-C", str(path), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()


# ── the resolver, contract by contract ──────────────────────────────


def test_no_override_falls_back_to_the_default(tmp_path):
    """Every existing graph relies on this: absent repo_path means the
    orchestrator's own tree, exactly as before."""
    assert resolve_target_repo({}, default=tmp_path) == (tmp_path, None)


def test_a_node_with_no_default_demands_the_path(tmp_path):
    """gemma_staging's contract: a staging root has to be told where it is."""
    repo, error = resolve_target_repo({}, label="implementer.gemma_staging")
    assert repo is None
    assert "required for implementer.gemma_staging" in error


def test_a_relative_path_is_refused(tmp_path):
    """Relative to what? The node's cwd is the very thing being decided."""
    repo, error = resolve_target_repo({"repo_path": "../elsewhere"}, default=tmp_path)
    assert repo is None and "not an absolute path" in error


def test_a_committing_node_refuses_a_directory_that_is_not_a_repo(tmp_path):
    plain = tmp_path / "not-a-repo"
    plain.mkdir()
    repo, error = resolve_target_repo(
        {"repo_path": str(plain)}, default=tmp_path,
        require_git=True, label="implementer.claude_cli",
    )
    assert repo is None
    assert "not a git working tree" in error and "commits its work" in error


def test_a_committing_node_accepts_a_real_working_tree(tmp_path):
    target = _git_repo(tmp_path / "target")
    assert resolve_target_repo(
        {"repo_path": str(target)}, default=tmp_path, require_git=True
    ) == (target, None)


def test_a_staging_node_accepts_a_plain_directory(tmp_path):
    """The contract that a naive unification would have broken: staged
    output goes into a directory, which need not be a git repository."""
    plain = tmp_path / "staging-target"
    plain.mkdir()
    assert resolve_target_repo({"repo_path": str(plain)}) == (plain, None)


def test_a_staging_node_still_refuses_a_path_that_does_not_exist(tmp_path):
    repo, error = resolve_target_repo({"repo_path": str(tmp_path / "ghost")})
    assert repo is None and "not an existing directory" in error


def test_a_home_relative_path_is_expanded(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    target = _git_repo(tmp_path / "target")
    got, error = resolve_target_repo(
        {"repo_path": "~/target"}, default=tmp_path, require_git=True
    )
    assert error is None and got == target


def test_the_label_names_the_node_that_refused():
    """An operator reading a run log has to know which node objected."""
    _, error = resolve_target_repo({"repo_path": "rel"}, default=Path("/tmp"),
                                   label="implementer.codex_cli")
    assert "implementer.codex_cli" in error


# ── the agent nodes, working somewhere else ─────────────────────────


@pytest.fixture
def two_repos(tmp_path, monkeypatch):
    """An orchestrator tree and a separate target tree.

    Keeping them distinct is the whole test: a node given `repo_path` must
    commit in the target and leave the orchestrator's own repo untouched.
    """
    platform = _git_repo(tmp_path / "platform")
    target = _git_repo(tmp_path / "target")
    monkeypatch.setattr(claude_mod, "_REPO_ROOT", platform)
    monkeypatch.setattr(codex_mod, "_REPO_ROOT", platform)
    monkeypatch.setattr(claude_mod, "_SESSION_ROOT", tmp_path / "sessions")
    monkeypatch.setattr(codex_mod, "_SESSION_ROOT", tmp_path / "sessions")
    monkeypatch.setenv("PAYLOAD", CLAUDE_JSON)
    return platform, target


def test_claude_commits_in_the_target_not_the_orchestrator(two_repos, monkeypatch):
    platform, target = two_repos
    monkeypatch.setenv("REPO", str(target))
    before_platform = _head(platform)
    node = ClaudeCliImplementer(
        cli_cmd=[_fake(target, "claude", _CLAUDE_BODY), "--print"],
        prompt_template="the task", timeout_s=60,
    )
    result = node.run(
        task_md_path=target / "t.md",
        beacon_state={"repo_path": str(target), "node_id": "impl", "project": "p"},
    )
    assert result.success, result.error
    assert result.commit_sha == _head(target)
    assert _head(platform) == before_platform, "the orchestrator's repo moved"


def test_codex_commits_in_the_target_not_the_orchestrator(two_repos, monkeypatch):
    platform, target = two_repos
    monkeypatch.setenv("REPO", str(target))
    monkeypatch.setenv("PAYLOAD", CODEX_JSONL)
    before_platform = _head(platform)
    node = CodexCliImplementer(
        cli_cmd=[_fake(target, "codex", _CODEX_BODY), "exec"],
        prompt_template="the task", timeout_s=60,
    )
    result = node.run(
        task_md_path=target / "t.md",
        beacon_state={"repo_path": str(target), "node_id": "impl", "project": "p"},
    )
    assert result.success, result.error
    assert result.commit_sha == _head(target)
    assert _head(platform) == before_platform, "the orchestrator's repo moved"


def test_without_repo_path_the_platform_repo_is_still_used(two_repos, monkeypatch):
    """Backward compatibility, stated as a test rather than hoped for."""
    platform, _ = two_repos
    monkeypatch.setenv("REPO", str(platform))
    node = ClaudeCliImplementer(
        cli_cmd=[_fake(platform, "claude", _CLAUDE_BODY), "--print"],
        prompt_template="the task", timeout_s=60,
    )
    result = node.run(task_md_path=platform / "t.md", beacon_state={})
    assert result.success, result.error
    assert result.commit_sha == _head(platform)


def test_a_bad_target_fails_before_the_agent_is_launched(two_repos, monkeypatch):
    """No silent failure, and no wasted agent run: the path is checked first,
    so a misconfigured graph costs nothing."""
    platform, target = two_repos
    monkeypatch.setenv("REPO", str(target))
    marker = target / "agent-ran.txt"
    node = ClaudeCliImplementer(
        cli_cmd=["/bin/sh", "-c", f'touch "{marker}"'],
        prompt_template="p", timeout_s=60,
    )
    result = node.run(
        task_md_path=target / "t.md",
        beacon_state={"repo_path": str(target / "does-not-exist")},
    )
    assert not result.success
    assert "not a git working tree" in result.error
    assert not marker.exists(), "the agent was launched despite a bad target"


def test_the_node_reads_its_instructions_from_the_target_repo(two_repos, monkeypatch):
    """Standing instructions are per-node but the *file* is relative to the
    repo being worked in — the platform tree may not even have it."""
    platform, target = two_repos
    monkeypatch.setenv("REPO", str(target))
    (target / "node-rules.md").write_text("Only touch pricing.py.\n")
    node = ClaudeCliImplementer(
        cli_cmd=[_fake(target, "claude", _CLAUDE_BODY), "--print"],
        prompt_template="the task", instructions_file="node-rules.md",
        timeout_s=60,
    )
    result = node.run(
        task_md_path=target / "t.md",
        beacon_state={"repo_path": str(target)},
    )
    assert result.success, result.error
    assert "Only touch pricing.py." in (target / "argv.txt").read_text()


# ── the migrated siblings keep their own contracts ──────────────────


def test_gemma_staging_still_requires_an_explicit_target():
    from orchestrator.agents.plugins.implementer_gemma_staging import (
        GemmaStagingImplementer,
    )
    result = GemmaStagingImplementer().run(task_md_path=Path("/tmp/t.md"),
                                           beacon_state={})
    assert not result.success and "required" in result.error


def test_gemma_local_still_defaults_instead_of_demanding_one(tmp_path, monkeypatch):
    """The asymmetry that had to survive the sweep: this one has a default,
    gemma_staging does not."""
    from orchestrator.agents.plugins import implementer_gemma_local as gl

    monkeypatch.setattr(gl, "_REPO_ROOT", tmp_path)
    resolved, error = resolve_target_repo(
        {}, default=gl._REPO_ROOT, require_git=True,
        label="implementer.gemma_local",
    )
    assert error is None and resolved == tmp_path


# ── the project's target reaches every node, not just the picker ────


def test_a_projects_repo_path_reaches_beacon_state(tmp_path, monkeypatch):
    """The false negative this closes, found by running it rather than by
    reading it.

    `project.defaults` feeds `effective_config`, so a `repo_path` default
    reached the picker — whose schema accepts that key — and the picker duly
    read work-orders from the target repo. It never reached `beacon_state`,
    which is what an implementer reads, because that dict was built from
    trigger metadata alone. So the agent did the work in the target repo and
    the node, still watching the orchestrator's own HEAD, reported "no new
    commits after dispatch". A live run against the scratch repository on
    2026-08-25 produced exactly that: tier added, 24 tests to 26, one commit
    in the testbed, and the graph marked `failed`.
    """
    from orchestrator.graph_schema import (
        BudgetSpec, Node, Position, ProjectGraph, ProjectSpec, TriggerSpec,
        UIHints,
    )
    from orchestrator.modes import graph_runtime as gr

    target = _git_repo(tmp_path / "target")
    graph = ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="p", display_name="p",
                            defaults={"repo_path": str(target)}),
        budget=BudgetSpec(),
        nodes=[Node(id="n", role="implementer", kind="claude_cli", config={},
                    ui=UIHints(position=Position()))],
        edges=[], triggers=[TriggerSpec(event="manual")],
    )
    runtime = gr.GraphRuntime(graph=graph, trigger=TriggerSpec(event="manual"),
                              mode_runs_dir=tmp_path / "runs")
    assert runtime._project_default_beacon_state() == {"repo_path": str(target)}


def test_a_launch_time_repo_path_beats_the_project_default(tmp_path):
    """An override that does not override is not an override."""
    from orchestrator.graph_schema import (
        BudgetSpec, Node, Position, ProjectGraph, ProjectSpec, TriggerSpec,
        UIHints,
    )
    from orchestrator.modes import graph_runtime as gr

    default_repo = _git_repo(tmp_path / "default")
    launch_repo = _git_repo(tmp_path / "launched")
    graph = ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="p", display_name="p",
                            defaults={"repo_path": str(default_repo)}),
        budget=BudgetSpec(),
        nodes=[Node(id="n", role="implementer", kind="claude_cli", config={},
                    ui=UIHints(position=Position()))],
        edges=[], triggers=[TriggerSpec(event="manual")],
    )
    trigger = TriggerSpec(event="manual", metadata={"repo_path": str(launch_repo)})
    runtime = gr.GraphRuntime(graph=graph, trigger=trigger,
                              mode_runs_dir=tmp_path / "runs")
    merged = {
        **runtime._project_default_beacon_state(),
        **{k: v for k, v in runtime._trigger_meta.items() if k != "task_md"},
    }
    assert merged["repo_path"] == str(launch_repo)


def test_a_workspace_token_default_arrives_as_a_real_path(tmp_path, monkeypatch):
    """autoloop's default is literally `"${workspace}"`. Seeding beacon_state
    without the path-token pass would hand an implementer that string, and it
    would refuse it as not-absolute — breaking the graph this change was
    supposed to leave alone."""
    from orchestrator.graph_schema import (
        BudgetSpec, Node, Position, ProjectGraph, ProjectSpec, TriggerSpec,
        UIHints,
    )
    from orchestrator.modes import graph_runtime as gr

    monkeypatch.setattr(gr, "_REPO_ROOT", tmp_path)
    graph = ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="p", display_name="p",
                            defaults={"repo_path": "${workspace}"}),
        budget=BudgetSpec(),
        nodes=[Node(id="n", role="implementer", kind="claude_cli", config={},
                    ui=UIHints(position=Position()))],
        edges=[], triggers=[TriggerSpec(event="manual")],
    )
    runtime = gr.GraphRuntime(graph=graph, trigger=TriggerSpec(event="manual"),
                              mode_runs_dir=tmp_path / "runs")
    got = runtime._project_default_beacon_state()["repo_path"]
    assert got == str(tmp_path)
    assert "${" not in got


def test_a_project_with_no_default_adds_nothing(tmp_path):
    """Additive: a graph that never mentioned repo_path is untouched."""
    from orchestrator.graph_schema import (
        BudgetSpec, Node, Position, ProjectGraph, ProjectSpec, TriggerSpec,
        UIHints,
    )
    from orchestrator.modes import graph_runtime as gr

    graph = ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="p", display_name="p"),
        budget=BudgetSpec(),
        nodes=[Node(id="n", role="implementer", kind="claude_cli", config={},
                    ui=UIHints(position=Position()))],
        edges=[], triggers=[TriggerSpec(event="manual")],
    )
    runtime = gr.GraphRuntime(graph=graph, trigger=TriggerSpec(event="manual"),
                              mode_runs_dir=tmp_path / "runs")
    assert runtime._project_default_beacon_state() == {}


def test_a_real_run_commits_in_the_project_target(tmp_path, monkeypatch):
    """The guard that would have caught the live failure.

    The four tests above call `_project_default_beacon_state()` directly, so
    they stay green if the runtime never merges it into `beacon_state` — the
    exact shape of hole that let the false negative through. This one walks a
    real graph and checks the target repo's HEAD.
    """
    from orchestrator.graph_schema import (
        BudgetSpec, Node, Position, ProjectGraph, ProjectSpec, TriggerSpec,
        UIHints,
    )
    from orchestrator.modes import graph_runtime as gr
    from orchestrator.tests.test_node_session import CLAUDE_JSON

    platform = _git_repo(tmp_path / "platform")
    target = _git_repo(tmp_path / "target")
    monkeypatch.setattr(claude_mod, "_REPO_ROOT", platform)
    monkeypatch.setattr(claude_mod, "_SESSION_ROOT", tmp_path / "sessions")
    monkeypatch.setattr(gr, "load_enforcers_for_project", lambda g: [])
    monkeypatch.setenv("REPO", str(target))
    monkeypatch.setenv("PAYLOAD", CLAUDE_JSON)

    before_platform = _head(platform)
    before_target = _head(target)
    graph = ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="p", display_name="p",
                            defaults={"repo_path": str(target)}),
        budget=BudgetSpec(),
        nodes=[Node(id="impl", role="implementer", kind="claude_cli",
                    config={"cli_cmd": [_fake(target, "claude", _CLAUDE_BODY),
                                        "--print"],
                            "prompt_template": "do the slice", "timeout_s": 60},
                    ui=UIHints(position=Position()))],
        edges=[], triggers=[TriggerSpec(event="manual")],
    )
    run = gr.GraphRuntime(
        graph=graph,
        trigger=TriggerSpec(event="manual", metadata={"task_md": "do it\nnow"}),
        mode_runs_dir=tmp_path / "runs",
    ).execute()

    result = run.outputs["impl"].output
    assert result.success, result.error
    assert _head(target) != before_target, "nothing was committed in the target"
    assert result.commit_sha == _head(target)
    assert _head(platform) == before_platform, "the orchestrator's repo moved"
    assert run.status == "complete", run.status
