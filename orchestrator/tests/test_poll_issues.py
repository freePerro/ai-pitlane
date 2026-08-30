"""Guards for the one-shot GitHub issue poller.

This exists because issue polling lived **only** in the watchdog, so
retiring the daemon (``plans/0002`` Option 2, Doug's choice) would have shut
the issue front door without a word. Doug, 2026-08-26: *"I thought we where
getting rid of the watch dog for timers."*

The behaviours worth protecting: a graph that takes no work from issues must
not be reported as failing, and a GitHub that cannot be read must NOT look
the same as "no new issues" — that distinction is the difference between a
quiet system and a broken one.
"""
from __future__ import annotations

from pathlib import Path

from orchestrator import poll_issues
from orchestrator.graph_schema import (
    BudgetSpec,
    Node,
    Position,
    ProjectGraph,
    ProjectSpec,
    TriggerSpec,
    UIHints,
)


class _Registry:
    def __init__(self, graph, name="p", explode=False):
        self._graph, self._name, self._explode = graph, name, explode

    def active_project_name(self):
        if self._explode:
            raise RuntimeError("no active project")
        return self._name

    def load_project(self, _name):
        if self._explode:
            raise RuntimeError("unreadable")
        return self._graph


def _graph(triggers, queue: Path | None = None):
    defaults = {"work_orders_dir": str(queue)} if queue else {}
    return ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="p", display_name="p", defaults=defaults),
        budget=BudgetSpec(),
        nodes=[Node(id="n", role="primitive", kind="python_script", config={},
                    ui=UIHints(position=Position()))],
        edges=[],
        triggers=triggers,
    )


def test_a_graph_without_an_issue_trigger_is_not_a_failure(tmp_path):
    """A timer firing every two minutes must not log a failure every time."""
    graph = _graph([TriggerSpec(event="manual")])
    report = poll_issues.poll_once(repo_root=tmp_path, registry=_Registry(graph))
    assert report["exit"] == poll_issues.EXIT_OK
    assert report["action"] == "not_declared"
    assert report["created"] == []


def test_issues_become_work_orders(tmp_path):
    queue = tmp_path / "wo"
    queue.mkdir()
    graph = _graph([TriggerSpec(event="github_issue",
                                metadata={"repo": "o/r", "label": "bug"})], queue)
    seen = {}

    def _fake(directory, repo="", label=""):
        seen.update(directory=directory, repo=repo, label=label)
        return {"created": ["issue-7-x.md"], "skipped": [], "issues": 3}

    report = poll_issues.poll_once(repo_root=tmp_path, registry=_Registry(graph),
                                   materialiser=_fake)
    assert report["exit"] == poll_issues.EXIT_OK
    assert report["created"] == ["issue-7-x.md"]
    assert report["polled"] == 3
    assert seen["directory"] == queue, "the queue directory must come from the graph"
    assert seen["repo"] == "o/r" and seen["label"] == "bug", (
        "repo and label must reach gh, or the poll reads the wrong project")


def test_an_unreadable_github_is_not_silence(tmp_path):
    """The distinction that matters.

    'gh is logged out' and 'there are no new issues' both produce zero
    work-orders. Only one of them means the front door is shut, so they must
    not exit the same way.
    """
    from orchestrator import github_issues

    queue = tmp_path / "wo"
    queue.mkdir()
    graph = _graph([TriggerSpec(event="github_issue", metadata={"repo": "o/r"})], queue)

    def _boom(directory, repo="", label=""):
        raise github_issues.IssueError("gh is not on PATH, so issues cannot be read")

    report = poll_issues.poll_once(repo_root=tmp_path, registry=_Registry(graph),
                                   materialiser=_boom)
    assert report["exit"] == poll_issues.EXIT_GITHUB_UNREADABLE
    assert "gh is not on PATH" in report["detail"]


def test_a_quiet_poll_is_success(tmp_path):
    queue = tmp_path / "wo"
    queue.mkdir()
    graph = _graph([TriggerSpec(event="github_issue", metadata={"repo": "o/r"})], queue)
    report = poll_issues.poll_once(
        repo_root=tmp_path, registry=_Registry(graph),
        materialiser=lambda d, repo="", label="": {
            "created": [], "skipped": ["issue-1-x.md"], "issues": 1})
    assert report["exit"] == poll_issues.EXIT_OK
    assert report["created"] == []


def test_an_unusable_work_orders_dir_is_reported(tmp_path):
    graph = _graph([TriggerSpec(event="github_issue")])  # no dir anywhere
    report = poll_issues.poll_once(repo_root=tmp_path, registry=_Registry(graph),
                                   materialiser=lambda *a, **k: {})
    assert report["exit"] == poll_issues.EXIT_CANNOT_PROCEED
    assert "work_orders_dir" in report["detail"]


def test_an_unreadable_project_does_not_crash(tmp_path):
    report = poll_issues.poll_once(
        repo_root=tmp_path, registry=_Registry(None, explode=True))
    assert report["exit"] == poll_issues.EXIT_CANNOT_PROCEED


def test_a_dry_run_writes_nothing(tmp_path):
    queue = tmp_path / "wo"
    queue.mkdir()
    graph = _graph([TriggerSpec(event="github_issue")], queue)
    called = []
    report = poll_issues.poll_once(
        repo_root=tmp_path, registry=_Registry(graph), dry_run=True,
        materialiser=lambda *a, **k: called.append(a) or {})
    assert called == [], "a dry run called the materialiser"
    assert report["exit"] == poll_issues.EXIT_OK


def test_the_poll_interval_has_a_floor(tmp_path):
    """A zero in metadata would hammer the API."""
    fast = _graph([TriggerSpec(event="github_issue", metadata={"interval_s": 1})])
    assert poll_issues.poll_interval_s(fast) == poll_issues.MIN_POLL_INTERVAL_S

    sane = _graph([TriggerSpec(event="github_issue", metadata={"interval_s": 300})])
    assert poll_issues.poll_interval_s(sane) == poll_issues.DEFAULT_POLL_INTERVAL_S

    typo = _graph([TriggerSpec(event="github_issue", metadata={"interval_s": "soon"})])
    assert poll_issues.poll_interval_s(typo) == poll_issues.DEFAULT_POLL_INTERVAL_S


def test_the_units_exist_and_name_the_right_entry_points():
    """A unit that invokes a module that does not exist fails at first start."""
    root = Path(__file__).resolve().parents[2]
    service = root / "deploy" / "systemd" / "ai-pitlane-poll-issues.service"
    assert service.is_file(), "the poll-issues unit is missing"
    text = service.read_text()
    assert "orchestrator.poll_issues" in text
    assert "TimeoutStartSec=" in text, (
        "Type=oneshot disables the start timeout by default; state it")

    drain_service = root / "deploy" / "systemd" / "ai-pitlane-drain.service"
    assert "--require-opt-in" in drain_service.read_text(), (
        "the unattended timer must honour the per-project opt-in")


def test_every_graph_loading_entry_point_registers_plugins():
    """The footgun that has now fired three times, guarded as a class.

    Loading a graph validates each node's kind against the plugin registry,
    and the registry is populated purely by import side-effect. An entry
    point that does not pull it in — directly or transitively — rejects every
    valid graph with "kind 'X' not registered ... registered: []".

    History: graph_runtime_cli records it from 2026-04-19; queue_state hit it
    on its first run; poll_issues hit it on its first real invocation. Three
    instances of one shape is where the guard should cover the shape.

    **Checked behaviourally, in a fresh interpreter each time.** The first
    version of this test grepped for the import name and was wrong twice
    over: it failed drain, which loads graphs correctly via queue_state, and
    it would have passed a module that imported the symbol without the
    import ever taking effect. What matters is whether the registry is
    populated after the module is imported, so that is what is measured.
    A subprocess per entry point is the only way to see a cold registry.
    """
    import subprocess
    import sys

    entry_points = [
        "orchestrator.drain",
        "orchestrator.poll_issues",
        "orchestrator.queue_state",
        "orchestrator.modes.graph_runtime_cli",
        "orchestrator.watchdog.__main__",
    ]
    root = Path(__file__).resolve().parents[2]
    empty = []
    for name in entry_points:
        probe = (
            f"import importlib; importlib.import_module({name!r});"
            "from orchestrator.agents import _REGISTRY; print(len(_REGISTRY))"
        )
        proc = subprocess.run([sys.executable, "-c", probe], cwd=root,
                              capture_output=True, text=True, timeout=120)
        assert proc.returncode == 0, f"{name} failed to import: {proc.stderr[-400:]}"
        if int((proc.stdout or "0").strip() or 0) == 0:
            empty.append(name)

    assert not empty, (
        "importing these leaves the plugin registry empty, so they will "
        f"reject valid graphs with 'registered: []': {empty}")


# ── a blank repo means the project's target checkout ───────────────────
# 2026-08-30: the last private repository name in a public graph was the
# testbed's ``github_issue`` trigger. Blank must mean the project's own
# checkout — and must not fall through to gh's default, which under the
# timer is THIS orchestrator's checkout.
# Mutation that turns these red: drop the ``cwd`` branch in poll_once.


def test_a_blank_repo_polls_the_projects_target_checkout(tmp_path):
    queue = tmp_path / "wo"
    queue.mkdir()
    target = tmp_path / "target"
    target.mkdir()
    graph = _graph([TriggerSpec(event="github_issue", metadata={"repo": ""})], queue)
    graph.project.defaults["repo_path"] = str(target)
    seen = {}

    def _fake(directory, repo="", label="", cwd=None):
        seen.update(repo=repo, cwd=cwd)
        return {"created": [], "skipped": [], "issues": 0}

    report = poll_issues.poll_once(repo_root=tmp_path, registry=_Registry(graph),
                                   materialiser=_fake)
    assert report["exit"] == poll_issues.EXIT_OK
    assert seen["repo"] == "" and seen["cwd"] == target, (
        "gh must run inside the target checkout, not wherever the timer fired")


def test_a_blank_repo_with_no_target_is_reported_not_guessed(tmp_path):
    queue = tmp_path / "wo"
    queue.mkdir()
    graph = _graph([TriggerSpec(event="github_issue", metadata={"repo": ""})], queue)
    calls = []

    def _fake(directory, repo="", label="", **kw):
        calls.append(repo)
        return {"created": [], "skipped": [], "issues": 0}

    report = poll_issues.poll_once(repo_root=tmp_path, registry=_Registry(graph),
                                   materialiser=_fake)
    assert calls == [], "with nothing to point gh at, it must not be run"
    assert report["exit"] == poll_issues.EXIT_CANNOT_PROCEED
    assert "no repository" in report["detail"]


def test_a_named_repo_still_wins_over_the_checkout(tmp_path):
    queue = tmp_path / "wo"
    queue.mkdir()
    graph = _graph([TriggerSpec(event="github_issue", metadata={"repo": "o/r"})], queue)
    graph.project.defaults["repo_path"] = str(tmp_path)
    seen = {}

    def _fake(directory, repo="", label="", **kw):
        seen.update(repo=repo, kw=kw)
        return {"created": [], "skipped": [], "issues": 0}

    poll_issues.poll_once(repo_root=tmp_path, registry=_Registry(graph), materialiser=_fake)
    assert seen["repo"] == "o/r" and "cwd" not in seen["kw"]


def test_gh_is_run_inside_the_checkout_when_told_to(tmp_path, monkeypatch):
    from orchestrator import github_issues

    seen = {}

    def _run(argv, **kw):
        seen["cwd"] = kw.get("cwd")
        seen["argv"] = argv

        class P:
            returncode, stdout, stderr = 0, "[]", ""
        return P()

    monkeypatch.setattr(github_issues.shutil, "which", lambda _: "/usr/bin/gh")
    monkeypatch.setattr(github_issues.subprocess, "run", _run)
    github_issues.list_open_issues(repo="", cwd=tmp_path)
    assert seen["cwd"] == str(tmp_path)
    assert "--repo" not in seen["argv"]
