"""Graph-wants-this-event predicate for the orchestrator watchdog.

The watchdog fires only when the active project's graph declares a
matching trigger. This module contains the pure predicate that
decides. Runtime wiring (asyncio / subprocess spawn) lives in the
watchdog main process; this file stays import-safe + unit-testable.
"""
from __future__ import annotations

from pathlib import Path, PurePosixPath

from orchestrator.graph_schema import ProjectGraph


def trigger_paths(graph: ProjectGraph) -> list[str]:
    """Every path this graph asks to be watched, as declared.

    Returned verbatim — absolute paths stay absolute — because a graph
    working on another repository names a directory outside this one, and
    that is the normal case rather than the exception.
    """
    return [
        str(trigger.path)
        for trigger in graph.triggers
        if trigger.event == "path_modified" and trigger.path
    ]


def graph_wants_file_change(
    graph: ProjectGraph, rel_path: str, repo_root: Path | None = None,
) -> bool:
    """Return True if ``graph`` declares a ``path_modified`` trigger matching.

    ``rel_path`` may be repo-relative or absolute. Both are compared, because
    a graph that works on another repository declares an absolute trigger
    path and the change that arrives is absolute too — while the graphs that
    watch this repo were written repo-relative and must keep working.

    No globbing: a directory trigger matches anything beneath it, which is
    all a drop-a-file-here workflow needs. The trailing slash is what stops
    ``work-orders`` matching ``work-orders-archive``.
    """
    candidates = {PurePosixPath(rel_path).as_posix()}
    root = Path(repo_root).resolve() if repo_root else None
    given = Path(rel_path)
    if root is not None:
        # Offer the other spelling of the same file, so a trigger written
        # either way matches a change reported either way.
        try:
            if given.is_absolute():
                candidates.add(given.resolve().relative_to(root).as_posix())
            else:
                candidates.add((root / given).as_posix())
        except (OSError, ValueError):
            pass

    for declared_raw in trigger_paths(graph):
        declared = PurePosixPath(declared_raw).as_posix()
        for target in candidates:
            if declared == target:
                return True
            if declared and target.startswith(declared.rstrip("/") + "/"):
                return True
    return False


def graph_wants_calendar(graph: ProjectGraph, schedule: str) -> bool:
    """Return True if ``graph`` has an `on_calendar` trigger whose
    ``schedule`` string matches ``schedule`` exactly. Used by the
    watchdog's systemd-timer path; the timer already encodes the
    schedule, so the predicate is a sanity-check that the project is
    still configured for that timer."""
    return any(
        trigger.event == "on_calendar" and trigger.schedule == schedule
        for trigger in graph.triggers
    )


#: Default seconds between reconcile passes when a graph opts in without
#: naming an interval.
DEFAULT_RECONCILE_INTERVAL_S = 60.0


def graph_wants_reconcile(graph: ProjectGraph) -> bool:
    """Does this graph ask to have its queue drained on a timer?

    **Opt-in, deliberately.** Reconcile dispatches PAID agent work with
    nothing announcing it, so it happens only where a graph asks for it by
    declaring a ``reconcile`` trigger::

        {"event": "reconcile", "metadata": {"interval_s": 60}}

    It shipped on-by-default in 839f4a7 and was made opt-in on 2026-08-26 at
    Doug's decision (``plans/0002``). The reasoning is the one that governs
    every paid path here: correctness where it is asked for, rather than a
    timer inherited by every graph because the controller literature
    recommends one.

    ``reconcile`` has no systemd unit — the watchdog runs it — so
    ``graph_triggers`` skips it the way it skips ``manual`` and
    ``github_issue``.
    """
    return any(t.event == "reconcile" for t in (graph.triggers or []))


def reconcile_interval_s(graph: ProjectGraph) -> float:
    """Seconds between reconcile passes, from the trigger's metadata.

    The shortest interval any ``reconcile`` trigger asks for wins, matching
    how ``github_issue`` triggers are read. A bad value is ignored rather
    than raised on — a typo in metadata must not take the watchdog down.
    """
    interval = DEFAULT_RECONCILE_INTERVAL_S
    for trigger in (graph.triggers or []):
        if trigger.event != "reconcile":
            continue
        try:
            candidate = float((trigger.metadata or {}).get(
                "interval_s", DEFAULT_RECONCILE_INTERVAL_S))
        except (TypeError, ValueError):
            continue
        if candidate > 0:
            interval = min(interval, candidate)
    return interval
