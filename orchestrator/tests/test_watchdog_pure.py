"""Pure-logic tests for the PO-7a watchdog helpers.

Covers ``classify_path`` and ``graph_wants_file_change`` /
``graph_wants_calendar`` — no asyncio, no watchfiles, no subprocess.
The full watchdog runtime lands in PO-7b with integration tests.
"""
from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path

import pytest

from orchestrator.graph_schema import (
    BudgetSpec,
    Node,
    ProjectGraph,
    ProjectSpec,
    TriggerSpec,
    UIHints,
)
from orchestrator.watchdog.event_classifier import (
    DEFAULT_EVENT_SOURCES,
    classify_path,
)
from orchestrator.watchdog.graph_filter import (
    graph_wants_calendar,
    graph_wants_file_change,
)

# ── classify_path ────────────────────────────────────────────────────


def test_classify_path_matches_beacon_absolute(tmp_path: Path):
    """An absolute path under the repo that matches the beacon source
    classifies as 'beacon'."""
    beacon = tmp_path / "ai-queue" / "orchestrator_status" / "handoff_status.md"
    beacon.parent.mkdir(parents=True)
    beacon.write_text("stub")
    assert classify_path(str(beacon), repo_root=tmp_path) == "beacon"


def test_classify_path_matches_task_relative(tmp_path: Path):
    """A repo-relative path still classifies correctly (resolved
    against repo_root)."""
    rel = "ai-queue/codex_to_claude/current_task.md"
    (tmp_path / "ai-queue" / "codex_to_claude").mkdir(parents=True)
    (tmp_path / rel).write_text("stub")
    assert classify_path(rel, repo_root=tmp_path) == "task"


def test_classify_path_returns_none_for_unknown(tmp_path: Path):
    """A path inside the repo but NOT in the event_sources map
    returns None."""
    other = tmp_path / "somewhere_else.txt"
    other.write_text("stub")
    assert classify_path(str(other), repo_root=tmp_path) is None


def test_classify_path_returns_none_for_path_outside_repo(tmp_path: Path):
    """A path outside repo_root returns None, never a false match."""
    outside = tmp_path.parent / "other_repo_root.txt"
    outside.write_text("stub")
    # repo_root is tmp_path, so outside is... outside
    assert classify_path(str(outside), repo_root=tmp_path) is None


def test_classify_path_honors_custom_event_sources(tmp_path: Path):
    """Callers can pass a custom event_sources dict to extend the map."""
    custom_file = tmp_path / "custom" / "beacon.md"
    custom_file.parent.mkdir(parents=True)
    custom_file.write_text("stub")
    sources = {"custom_beacon": "custom/beacon.md"}
    assert classify_path(str(custom_file), tmp_path, sources) == "custom_beacon"


def test_default_event_sources_contains_expected_keys():
    """Regression guard: the default map includes all four Plan O
    sources. Update this test when intentionally adding a new one.

    ERG-1 added ``work_orders``, the first source that names a directory
    rather than a file — dropping a work-order there is the gesture the
    autonomous loop starts from, and nothing watched it before.
    """
    assert set(DEFAULT_EVENT_SOURCES.keys()) == {
        "beacon", "task", "outbox", "git_head", "work_orders",
    }


def test_a_file_dropped_in_a_watched_directory_classifies(tmp_path: Path):
    """The autonomous loop's first step: drop a *.md, have it be seen."""
    wo = tmp_path / "ai-queue" / "work-orders" / "cq-s9-example.md"
    wo.parent.mkdir(parents=True)
    wo.write_text("# slice\n")
    assert classify_path(str(wo), tmp_path) == "work_orders"


def test_a_nested_file_in_a_watched_directory_classifies(tmp_path: Path):
    wo = tmp_path / "ai-queue" / "work-orders" / "sprint-x" / "s1.md"
    wo.parent.mkdir(parents=True)
    wo.write_text("# slice\n")
    assert classify_path(str(wo), tmp_path) == "work_orders"


def test_a_sibling_directory_does_not_match_the_prefix(tmp_path: Path):
    """``work-orders-archive`` must not be mistaken for ``work-orders``."""
    other = tmp_path / "ai-queue" / "work-orders-archive" / "old.md"
    other.parent.mkdir(parents=True)
    other.write_text("x\n")
    assert classify_path(str(other), tmp_path) is None


def test_an_exact_file_source_still_wins_over_a_directory_source(tmp_path: Path):
    """Determinism: a path that is both keeps its specific event name."""
    sources = {
        "specific": "dir/one.md",
        "bucket": "dir",
    }
    target = tmp_path / "dir" / "one.md"
    target.parent.mkdir(parents=True)
    target.write_text("x\n")
    assert classify_path(str(target), tmp_path, sources) == "specific"


# ── graph_wants_file_change ──────────────────────────────────────────


def _minimal_graph(triggers: list[TriggerSpec]) -> ProjectGraph:
    """Build a graph with one dummy node so validate_graph would pass.
    We don't validate here — these tests exercise the filter, not
    the schema — but we keep the node list non-empty for realism."""
    return ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="t", display_name="t"),
        budget=BudgetSpec(),
        nodes=[Node(id="n", role="scanner", kind="x", ui=UIHints())],
        edges=[],
        triggers=triggers,
    )


def test_graph_wants_file_change_exact_match():
    graph = _minimal_graph([
        TriggerSpec(
            event="path_modified",
            path="ai-queue/orchestrator_status/handoff_status.md",
        ),
    ])
    assert graph_wants_file_change(
        graph, "ai-queue/orchestrator_status/handoff_status.md",
    ) is True


def test_graph_wants_file_change_rejects_non_matching_path():
    graph = _minimal_graph([
        TriggerSpec(event="path_modified", path="something/else.md"),
    ])
    assert graph_wants_file_change(
        graph, "ai-queue/orchestrator_status/handoff_status.md",
    ) is False


def test_graph_wants_file_change_ignores_calendar_triggers():
    """A calendar trigger must NOT fire on a path_modified event, even
    if the path string happens to match (defense-in-depth)."""
    graph = _minimal_graph([
        TriggerSpec(
            event="on_calendar",
            schedule="daily",
            path="ai-queue/orchestrator_status/handoff_status.md",
        ),
    ])
    assert graph_wants_file_change(
        graph, "ai-queue/orchestrator_status/handoff_status.md",
    ) is False


def test_graph_wants_file_change_ignores_manual_triggers():
    graph = _minimal_graph([
        TriggerSpec(event="manual", path="anywhere.md"),
    ])
    assert graph_wants_file_change(graph, "anywhere.md") is False


def test_graph_wants_file_change_empty_triggers_returns_false():
    graph = _minimal_graph([])
    assert graph_wants_file_change(graph, "any/path.md") is False


def test_graph_wants_file_change_trigger_without_path_ignored():
    """A trigger with event=path_modified but path=None is malformed;
    the filter skips it rather than treating None as a wildcard."""
    graph = _minimal_graph([
        TriggerSpec(event="path_modified", path=None),
    ])
    assert graph_wants_file_change(graph, "any.md") is False


# ── graph_wants_calendar ─────────────────────────────────────────────


def test_graph_wants_calendar_exact_match():
    graph = _minimal_graph([
        TriggerSpec(event="on_calendar", schedule="03:47 UTC"),
    ])
    assert graph_wants_calendar(graph, "03:47 UTC") is True


def test_graph_wants_calendar_rejects_non_matching_schedule():
    graph = _minimal_graph([
        TriggerSpec(event="on_calendar", schedule="03:47 UTC"),
    ])
    assert graph_wants_calendar(graph, "04:00 UTC") is False


def test_graph_wants_calendar_ignores_file_triggers():
    graph = _minimal_graph([
        TriggerSpec(event="path_modified", schedule="daily", path="f.md"),
    ])
    # Even though schedule matches by chance, event type must match too
    assert graph_wants_calendar(graph, "daily") is False


def _graph_with_trigger(path: str):
    from orchestrator.graph_schema import (
        BudgetSpec, Node, ProjectGraph, ProjectSpec, TriggerSpec,
    )
    return ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="p"),
        budget=BudgetSpec(),
        nodes=[Node(id="n", role="scanner", kind="adversarial_two_pass")],
        edges=[],
        triggers=[TriggerSpec(event="path_modified", path=path)],
    )


def test_a_graph_can_trigger_on_a_whole_directory():
    """"Run me when any work-order appears" — without naming each file."""
    from orchestrator.watchdog.graph_filter import graph_wants_file_change

    graph = _graph_with_trigger("ai-queue/work-orders")
    assert graph_wants_file_change(graph, "ai-queue/work-orders/cq-s9.md")
    assert graph_wants_file_change(graph, "ai-queue/work-orders/sprint/s1.md")


def test_a_directory_trigger_does_not_match_a_sibling_directory():
    from orchestrator.watchdog.graph_filter import graph_wants_file_change

    graph = _graph_with_trigger("ai-queue/work-orders")
    assert not graph_wants_file_change(graph, "ai-queue/work-orders-archive/o.md")


def test_an_exact_file_trigger_still_matches_only_that_file():
    from orchestrator.watchdog.graph_filter import graph_wants_file_change

    graph = _graph_with_trigger("ai-queue/codex_to_claude/current_task.md")
    assert graph_wants_file_change(graph, "ai-queue/codex_to_claude/current_task.md")
    assert not graph_wants_file_change(graph, "ai-queue/codex_to_claude/other.md")


# ── watching a repository that is not this one ──────────────────────
#
# Doug's goal is "I drop a work-order in work-orders/, walk away". Until
# 2026-08-25 that only held for THIS repo's queue: the watchdog watched a
# fixed table of paths relative to its own root and never read the active
# graph's triggers, so a project working on another repository declared a
# trigger nothing was watching. Every run had to be launched by hand.
#
# Worse, the dispatch half refused too: a change it could not make
# repo-relative was logged as "not under repo root; skipping".

from pathlib import Path  # noqa: E402

from orchestrator.graph_schema import (  # noqa: E402
    BudgetSpec, Node, Position, ProjectGraph, ProjectSpec, TriggerSpec, UIHints,
)
from orchestrator.watchdog.graph_filter import (  # noqa: E402
    graph_wants_file_change,
    trigger_paths,
)


def _graph(*paths: str) -> ProjectGraph:
    return ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="p", display_name="p"),
        budget=BudgetSpec(),
        nodes=[Node(id="n", role="primitive", kind="python_script", config={},
                    ui=UIHints(position=Position()))],
        edges=[],
        triggers=[TriggerSpec(event="path_modified", path=p) for p in paths],
    )


def test_an_absolute_trigger_path_is_reported_as_declared():
    """A graph working on another repo names a directory outside this one.
    Returning it verbatim is what lets the watcher watch it."""
    graph = _graph("/home/you/scratch-target/work-orders")
    assert trigger_paths(graph) == ["/home/you/scratch-target/work-orders"]


def test_a_change_outside_this_repo_matches_its_absolute_trigger(tmp_path):
    """The defect, stated as a test: this returned False for every graph
    that worked on another repository."""
    queue = tmp_path / "other-repo" / "work-orders"
    graph = _graph(str(queue))
    assert graph_wants_file_change(
        graph, str(queue / "wo-001.md"), repo_root=tmp_path / "self") is True


def test_a_repo_relative_trigger_still_matches(tmp_path):
    """Backwards compatibility: every existing graph is written this way."""
    graph = _graph("ai-queue/work-orders")
    assert graph_wants_file_change(
        graph, "ai-queue/work-orders/wo-001.md", repo_root=tmp_path) is True


def test_a_repo_relative_trigger_matches_an_absolute_change(tmp_path):
    """watchfiles reports absolute paths; the graphs were written relative.
    Both spellings of the same file have to match."""
    graph = _graph("ai-queue/work-orders")
    changed = tmp_path / "ai-queue" / "work-orders" / "wo-001.md"
    changed.parent.mkdir(parents=True)
    changed.write_text("x")
    assert graph_wants_file_change(graph, str(changed), repo_root=tmp_path) is True


def test_an_unrelated_directory_does_not_match(tmp_path):
    graph = _graph(str(tmp_path / "wanted"))
    assert graph_wants_file_change(
        graph, str(tmp_path / "elsewhere" / "wo.md"), repo_root=tmp_path) is False


def test_a_sibling_directory_with_a_shared_prefix_does_not_match(tmp_path):
    """`work-orders` must not match `work-orders-archive` — the trailing
    slash is what stops it."""
    graph = _graph(str(tmp_path / "work-orders"))
    assert graph_wants_file_change(
        graph, str(tmp_path / "work-orders-archive" / "old.md"),
        repo_root=tmp_path) is False


def test_a_graph_with_no_file_trigger_wants_nothing(tmp_path):
    graph = ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="p", display_name="p"),
        budget=BudgetSpec(),
        nodes=[Node(id="n", role="primitive", kind="python_script", config={},
                    ui=UIHints(position=Position()))],
        edges=[], triggers=[TriggerSpec(event="manual")],
    )
    assert trigger_paths(graph) == []
    assert graph_wants_file_change(graph, "anything", repo_root=tmp_path) is False


# ── the watchdog derives its watch set from the active graph ────────


class _Registry:
    """Minimal stand-in for ProjectRegistry."""

    def __init__(self, graph, name="p", explode=False):
        self._graph, self._name, self._explode = graph, name, explode

    def active_project_name(self):
        return self._name

    def load_project(self, _name):
        if self._explode:
            raise RuntimeError("the active project is unreadable")
        return self._graph


@pytest.fixture(autouse=True)
def _never_the_production_socket(tmp_path, monkeypatch):
    """Every OrchestratorWatchdog built in this module without an explicit
    ``socket_path`` inherits DEFAULT_SOCKET_PATH — the socket the real
    watchdog is listening on. Pin it to a temp path for the whole module."""
    from orchestrator.watchdog import __main__ as wd
    monkeypatch.setattr(wd, "DEFAULT_SOCKET_PATH", tmp_path / "default-test.sock")


def _watchdog(tmp_path, graph, **kwargs):
    from orchestrator.watchdog.__main__ import OrchestratorWatchdog

    return OrchestratorWatchdog(
        repo_root=tmp_path,
        event_sources={},
        registry=_Registry(graph, **kwargs),
    )


def test_the_watch_set_includes_a_directory_outside_this_repo(tmp_path):
    """The whole point. Without this, dropping a work-order in another
    repository does nothing at all."""
    queue = tmp_path / "other" / "work-orders"
    queue.mkdir(parents=True)
    watchdog = _watchdog(tmp_path, _graph(str(queue)))
    assert str(queue) in watchdog._watched_paths()


def test_a_file_trigger_is_watched_by_its_parent_directory(tmp_path):
    """awatch on a single file misses a replace-and-rename save, and the
    directory is what actually changes."""
    watched_file = tmp_path / "queue" / "beacon.md"
    watched_file.parent.mkdir(parents=True)
    watched_file.write_text("x")
    watchdog = _watchdog(tmp_path, _graph(str(watched_file)))
    assert str(watched_file.parent) in watchdog._watched_paths()


def test_a_trigger_path_that_does_not_exist_is_reported(tmp_path, caplog):
    """Silently watching nothing is how "I dropped it and nothing happened"
    becomes an afternoon."""
    watchdog = _watchdog(tmp_path, _graph(str(tmp_path / "ghost" / "work-orders")))
    with caplog.at_level("WARNING"):
        watched = watchdog._watched_paths()
    assert not watched
    assert any("does not exist" in r.message for r in caplog.records)


def test_an_unreadable_active_project_does_not_stop_the_watchdog(tmp_path, caplog):
    """A broken graph must not take file watching down with it."""
    source = tmp_path / "ai-queue" / "work-orders"
    source.mkdir(parents=True)
    from orchestrator.watchdog.__main__ import OrchestratorWatchdog

    watchdog = OrchestratorWatchdog(
        repo_root=tmp_path,
        event_sources={"work_orders": "ai-queue/work-orders"},
        registry=_Registry(None, explode=True),
    )
    with caplog.at_level("WARNING"):
        watched = watchdog._watched_paths()
    assert str(source) in watched          # the defaults still work
    assert any("active project" in r.message for r in caplog.records)


def test_the_default_event_sources_are_still_watched(tmp_path):
    """Existing graphs rely on these; adding graph-declared paths must not
    take them away."""
    source = tmp_path / "ai-queue" / "work-orders"
    source.mkdir(parents=True)
    from orchestrator.watchdog.__main__ import OrchestratorWatchdog

    watchdog = OrchestratorWatchdog(
        repo_root=tmp_path,
        event_sources={"work_orders": "ai-queue/work-orders"},
        registry=_Registry(_graph()),
    )
    assert str(source) in watchdog._watched_paths()


def test_the_same_directory_is_not_watched_twice(tmp_path):
    source = tmp_path / "ai-queue" / "work-orders"
    source.mkdir(parents=True)
    from orchestrator.watchdog.__main__ import OrchestratorWatchdog

    watchdog = OrchestratorWatchdog(
        repo_root=tmp_path,
        event_sources={"work_orders": "ai-queue/work-orders"},
        registry=_Registry(_graph("ai-queue/work-orders")),
    )
    assert watchdog._watched_paths().count(str(source)) == 1


def test_the_watchdog_polls_for_issues(tmp_path, monkeypatch):
    """A github_issue trigger has to actually be acted on.

    Nothing here dispatches: the materialiser writes a work-order into the
    directory the file-watch already watches, and that fires the graph. So an
    issue and a dropped file take the same path, and only one of them had to
    be built.
    """
    from orchestrator import github_issues
    from orchestrator.watchdog.__main__ import OrchestratorWatchdog

    queue = tmp_path / "queue"
    queue.mkdir()
    graph = ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="p", display_name="p",
                            defaults={"work_orders_dir": str(queue)}),
        budget=BudgetSpec(),
        nodes=[Node(id="n", role="primitive", kind="python_script", config={},
                    ui=UIHints(position=Position()))],
        edges=[],
        triggers=[TriggerSpec(event="github_issue",
                              metadata={"repo": "o/r", "interval_s": 45})],
    )
    seen = {}

    def fake_materialise(directory, repo="", label="", limit=30):
        seen.update(directory=directory, repo=repo)
        return {"created": ["issue-1-x.md"], "skipped": [], "issues": 1}

    monkeypatch.setattr(github_issues, "materialise", fake_materialise)
    watchdog = OrchestratorWatchdog(
        repo_root=tmp_path, event_sources={}, registry=_Registry(graph))

    interval = watchdog._materialise_issues_once()
    assert seen["directory"] == queue and seen["repo"] == "o/r"
    assert interval == 45


def test_a_project_with_no_issue_trigger_does_not_call_github(tmp_path, monkeypatch):
    """Polling an API nobody asked to poll is rude and rate-limited.

    The project is given a usable ``work_orders_dir`` on purpose: without one
    the poll bails for that reason instead, and the absence of the trigger —
    the thing this test is about — would never be what decided it.
    """
    from orchestrator import github_issues
    from orchestrator.watchdog.__main__ import OrchestratorWatchdog

    queue = tmp_path / "queue"
    queue.mkdir()
    graph = ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="p", display_name="p",
                            defaults={"work_orders_dir": str(queue)}),
        budget=BudgetSpec(),
        nodes=[Node(id="n", role="primitive", kind="python_script", config={},
                    ui=UIHints(position=Position()))],
        edges=[],
        triggers=[TriggerSpec(event="path_modified", path=str(queue))],
    )

    def explode(*a, **k):
        raise AssertionError("GitHub was polled without a github_issue trigger")

    monkeypatch.setattr(github_issues, "materialise", explode)
    watchdog = OrchestratorWatchdog(
        repo_root=tmp_path, event_sources={}, registry=_Registry(graph))
    watchdog._materialise_issues_once()


def test_github_being_unreachable_does_not_stop_the_watchdog(tmp_path, monkeypatch, caplog):
    """An outage stops issues arriving. It must not stop file watching."""
    from orchestrator import github_issues
    from orchestrator.watchdog.__main__ import OrchestratorWatchdog

    queue = tmp_path / "queue"
    queue.mkdir()
    graph = ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="p", display_name="p",
                            defaults={"work_orders_dir": str(queue)}),
        budget=BudgetSpec(),
        nodes=[Node(id="n", role="primitive", kind="python_script", config={},
                    ui=UIHints(position=Position()))],
        edges=[],
        triggers=[TriggerSpec(event="github_issue", metadata={"repo": "o/r"})],
    )

    def boom(*a, **k):
        raise github_issues.IssueError("gh is not logged in")

    monkeypatch.setattr(github_issues, "materialise", boom)
    watchdog = OrchestratorWatchdog(
        repo_root=tmp_path, event_sources={}, registry=_Registry(graph))
    with caplog.at_level("WARNING"):
        watchdog._materialise_issues_once()      # must not raise
    assert any("could not read issues" in r.message for r in caplog.records)


# ── reconcile: the watch is an optimisation, this is correctness ────
#
# plans/research-watchdog-prior-art.md. The Kubernetes controller model
# pairs watch-based triggers for latency with a periodic resync for
# correctness; ours was purely edge-triggered, which the literature names as
# the commonest mistake and which reproduced immediately: a work-order
# dropped while the watchdog was down sat in a watched directory, marked
# pending, and was never seen.


def _queue_graph(queue, name="p", reconcile=True):
    """A graph with a queue. ``reconcile`` declares the opt-in trigger.

    It defaults True because most tests here exercise what reconcile DOES.
    The opt-in itself is guarded separately — a graph without the trigger
    must not have its queue drained on a timer, since that starts paid work
    nobody asked for (plans/0002, decided 2026-08-26).
    """
    triggers = [TriggerSpec(event="path_modified", path=str(queue))]
    if reconcile:
        triggers.append(TriggerSpec(event="reconcile"))
    return ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name=name, display_name=name,
                            defaults={"work_orders_dir": str(queue)}),
        budget=BudgetSpec(),
        nodes=[Node(id="n", role="primitive", kind="python_script", config={},
                    ui=UIHints(position=Position()))],
        edges=[],
        triggers=triggers,
    )


def _work_order(queue, name="wo-001.md", status="pending"):
    (queue / name).write_text(
        f"---\nslice_id: {Path(name).stem}\nstatus: {status}\n"
        f"depends_on: []\n---\n\n# work\n")
    return queue / name


class _Coordinator:
    def __init__(self, held=None):
        self._held = held

    def read(self):
        return self._held


def _reconciler(tmp_path, queue, held=None):
    from orchestrator.watchdog.__main__ import OrchestratorWatchdog

    watchdog = OrchestratorWatchdog(
        repo_root=tmp_path, event_sources={},
        registry=_Registry(_queue_graph(queue)),
        coordinator=_Coordinator(held),
    )
    return watchdog


def test_work_that_arrived_while_we_were_down_is_found(tmp_path):
    """The defect, as a test.

    Nothing announced this work-order — no event, no watch, nobody typed
    anything. Asking the queue is the only way it is ever seen.
    """
    queue = tmp_path / "queue"
    queue.mkdir()
    _work_order(queue)
    found = _reconciler(tmp_path, queue)._reconcile_once()
    assert found is not None
    graph_name, wo_path = found
    assert graph_name == "p" and Path(wo_path).name == "wo-001.md"


def test_an_empty_queue_dispatches_nothing(tmp_path):
    queue = tmp_path / "queue"
    queue.mkdir()
    assert _reconciler(tmp_path, queue)._reconcile_once() is None


def test_work_already_in_progress_is_not_dispatched_again(tmp_path):
    """Idempotency comes from the work-order's own status, not from this
    process remembering — which is what makes it survive a restart. Storing
    "already handled" in memory is the mistake the controller literature
    names."""
    queue = tmp_path / "queue"
    queue.mkdir()
    _work_order(queue, status="in_progress")
    assert _reconciler(tmp_path, queue)._reconcile_once() is None


def test_reconcile_defers_while_another_run_holds_the_lock(tmp_path):
    """Not an error: the next pass finds the slice still eligible, which is
    the whole point of asking about state rather than remembering an event."""
    queue = tmp_path / "queue"
    queue.mkdir()
    _work_order(queue)
    held = type("Held", (), {"mode": "graphrun"})()
    assert _reconciler(tmp_path, queue, held=held)._reconcile_once() is None


def test_reconcile_dispatches_nothing_itself(tmp_path):
    """It runs in an executor thread where asyncio.create_task has no loop
    to attach to. The first version called _spawn_run from there and blew up
    — loudly, which is the only reason it is worth a test."""
    import inspect

    from orchestrator.watchdog.__main__ import OrchestratorWatchdog

    source = inspect.getsource(OrchestratorWatchdog._reconcile_once)
    assert "_spawn_run" not in source


@pytest.mark.anyio
async def test_the_reconcile_loop_is_actually_scheduled(tmp_path, monkeypatch):
    """A correct method nobody calls is not a correctness guarantee.

    Every other test here calls ``_reconcile_once`` directly, which proves
    the query and nothing about whether ``run()`` ever asks it — deleting the
    task from the gather left them all green.
    """
    from orchestrator.watchdog import __main__ as wd

    queue = tmp_path / "queue"
    queue.mkdir()
    _work_order(queue)

    watchdog = wd.OrchestratorWatchdog(
        repo_root=tmp_path, event_sources={},
        registry=_Registry(_queue_graph(queue)),
        coordinator=_Coordinator(),
        socket_path=tmp_path / "test.sock",   # NEVER the default: run()'s
        # finally cleans the socket path up, and the default is production's
    )
    dispatched: list[str] = []
    monkeypatch.setattr(watchdog, "_spawn_run",
                        lambda **kw: dispatched.append(kw["trigger_event"]))
    # Nothing to watch, no socket: the reconcile task is the only thing that
    # can produce a dispatch here, so the assertion cannot pass by accident.
    for quiet in ("_watch_files", "_poll_github_issues", "_serve_socket"):
        monkeypatch.setattr(watchdog, quiet, lambda: asyncio.sleep(5))
    monkeypatch.setattr(wd, "_RECONCILE_FIRST_S", 0.05)

    task = asyncio.create_task(watchdog.run())
    await asyncio.sleep(1.0)
    if watchdog._stop is not None:
        watchdog._stop.set()
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError, Exception):
        await task

    assert "reconcile" in dispatched, "run() never reconciled the queue"


def test_a_project_with_no_queue_configured_is_skipped(tmp_path):
    from orchestrator.watchdog.__main__ import OrchestratorWatchdog

    watchdog = OrchestratorWatchdog(
        repo_root=tmp_path, event_sources={},
        registry=_Registry(_graph()), coordinator=_Coordinator())
    assert watchdog._reconcile_once() is None


def test_a_queue_directory_that_does_not_exist_is_not_an_error(tmp_path):
    """A queue nobody has used yet is a normal state, not a failure.

    Note the `is_dir()` check this passes through is a shortcut rather than
    a guard: `Path.glob` on a missing directory yields nothing rather than
    raising, so removing it changes no behaviour. Kept because doing no work
    is clearer than doing work that happens to find nothing.
    """
    ghost = tmp_path / "never-made"
    assert _reconciler(tmp_path, ghost)._reconcile_once() is None


def test_an_unreadable_active_project_does_not_break_reconcile(tmp_path):
    from orchestrator.watchdog.__main__ import OrchestratorWatchdog

    watchdog = OrchestratorWatchdog(
        repo_root=tmp_path, event_sources={},
        registry=_Registry(None, explode=True), coordinator=_Coordinator())
    assert watchdog._reconcile_once() is None


def test_a_corrupt_work_order_does_not_stop_the_pass(tmp_path):
    """One unparseable file must not hide every other slice behind it."""
    queue = tmp_path / "queue"
    queue.mkdir()
    (queue / "broken.md").write_text("no frontmatter here\n")
    _work_order(queue, "wo-002.md")
    found = _reconciler(tmp_path, queue)._reconcile_once()
    assert found is not None and Path(found[1]).name == "wo-002.md"


# ── reconcile is opt-in, per project ─────────────────────────────────


def test_a_graph_that_does_not_ask_for_reconcile_is_not_drained(tmp_path):
    """The money guard for the timer.

    Reconcile dispatches PAID agent work with nothing announcing it. It
    shipped on-by-default in 839f4a7 during a turn Doug had asked to be
    research; he was right to object, and it is opt-in as of 2026-08-26.

    A queue with eligible work and no ``reconcile`` trigger must be left
    alone — the work is still reachable by a file event or by drain.
    """
    queue = tmp_path / "queue"
    queue.mkdir()
    _work_order(queue)

    from orchestrator.watchdog.__main__ import OrchestratorWatchdog
    watchdog = OrchestratorWatchdog(
        repo_root=tmp_path, event_sources={},
        registry=_Registry(_queue_graph(queue, reconcile=False)),
        coordinator=_Coordinator(None),
    )
    assert watchdog._reconcile_once() is None, (
        "a graph that never asked for reconcile had its queue drained anyway")


def test_a_graph_that_asks_for_reconcile_is_drained(tmp_path):
    """The other half — opt-in must actually opt in."""
    queue = tmp_path / "queue"
    queue.mkdir()
    _work_order(queue)
    found = _reconciler(tmp_path, queue)._reconcile_once()
    assert found is not None, "declaring a reconcile trigger should enable it"


def test_the_reconcile_interval_comes_from_the_trigger(tmp_path):
    from orchestrator.watchdog.graph_filter import (
        DEFAULT_RECONCILE_INTERVAL_S,
        reconcile_interval_s,
    )
    queue = tmp_path / "q"
    graph = _queue_graph(queue, reconcile=False)
    fast = ProjectGraph(
        schema_version=graph.schema_version, project=graph.project,
        budget=graph.budget, nodes=graph.nodes, edges=graph.edges,
        triggers=[TriggerSpec(event="reconcile", metadata={"interval_s": 15})],
    )
    assert reconcile_interval_s(fast) == 15
    assert reconcile_interval_s(graph) == DEFAULT_RECONCILE_INTERVAL_S


def test_a_typo_in_the_interval_does_not_take_the_watchdog_down(tmp_path):
    from orchestrator.watchdog.graph_filter import (
        DEFAULT_RECONCILE_INTERVAL_S,
        reconcile_interval_s,
    )
    graph = _queue_graph(tmp_path / "q", reconcile=False)
    bad = ProjectGraph(
        schema_version=graph.schema_version, project=graph.project,
        budget=graph.budget, nodes=graph.nodes, edges=graph.edges,
        triggers=[TriggerSpec(event="reconcile", metadata={"interval_s": "soon"})],
    )
    assert reconcile_interval_s(bad) == DEFAULT_RECONCILE_INTERVAL_S
