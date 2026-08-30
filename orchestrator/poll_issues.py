"""``poll-issues`` — turn open GitHub issues into work-orders, then exit.

Doug, 2026-08-26: *"I thought we where getting rid of the watch dog for
timers."* Right — Option 2 in ``plans/0002`` deletes the daemon. This is the
piece that was standing in the way: issue polling lived **only** in the
watchdog, so retiring it would have closed the issue front door silently.

Same shape as ``orchestrator.drain``, deliberately. A one-shot that asks,
acts, and exits holds no state between firings, so there is nothing to lose
in a crash and nothing to supervise. The scheduler is systemd.

**This dispatches nothing.** It writes work-orders into the queue directory
and stops. Running them is drain's job. Keeping the two apart is what lets
them have different cadences — issues change on human time, the queue drains
on machine time — and means a GitHub outage cannot stop work that is already
queued.

**Idempotent by filename**, not by memory: ``github_issues.materialise``
names a work-order after the issue number, so a second poll finds it already
there and does nothing. That is why this can run every two minutes forever
without needing to remember anything.

Exit codes match drain's convention — only things worth looking at are
non-zero:

===  ============================================================
  0  nothing to do · issues polled · new work-orders written
  1  could not proceed — no project, no graph, no usable queue dir
  2  GitHub could not be read (logged out, offline, rate-limited)
===  ============================================================
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Any

# Side-effect import: loading a graph validates every node's kind against
# the plugin registry, and the registry is populated by import. Without this
# a perfectly valid graph is rejected with "registered: []". This is the
# THIRD place that footgun has fired — graph_runtime_cli records it from
# 2026-04-19, queue_state hit it on its first run, and this module hit it on
# its first real invocation. test_entry_points_register_plugins guards the
# class rather than this instance.
from orchestrator.agents import _builtin_registry  # noqa: F401
from orchestrator.paths import PATHS

logger = logging.getLogger(__name__)

EXIT_OK = 0
EXIT_CANNOT_PROCEED = 1
EXIT_GITHUB_UNREADABLE = 2

#: Default seconds between polls when a trigger names no interval. Matches
#: the watchdog's _ISSUE_POLL_S so behaviour does not change with the move.
DEFAULT_POLL_INTERVAL_S = 120.0
#: The floor a graph may ask for. A per-project interval is a number somebody
#: can typo, and a zero there would hammer the API.
MIN_POLL_INTERVAL_S = 20.0


def poll_once(
    *,
    repo_root: Path,
    registry: Any,
    dry_run: bool = False,
    materialiser: Any = None,
) -> dict[str, Any]:
    """One pass over the active project's ``github_issue`` triggers.

    ``materialiser`` is injected so the decision logic is testable without
    calling ``gh``.
    """
    from orchestrator import github_issues
    from orchestrator.graph_schema import substitute_tokens

    if materialiser is None:
        materialiser = github_issues.materialise

    try:
        name = registry.active_project_name()
        graph = registry.load_project(name)
    except Exception as exc:
        return {"exit": EXIT_CANNOT_PROCEED, "action": "blocked",
                "detail": f"no readable active project: {exc}",
                "created": [], "polled": 0}

    triggers = [t for t in (graph.triggers or []) if t.event == "github_issue"]
    if not triggers:
        # Not an error. Most graphs do not take work from issues, and a timer
        # firing against one must not report a failure every two minutes.
        return {"exit": EXIT_OK, "action": "not_declared",
                "detail": f"{name} declares no github_issue trigger",
                "created": [], "polled": 0}

    created: list[str] = []
    problems: list[str] = []
    # Informational lines that are NOT problems. Keeping these apart matters:
    # a dry run's "would poll into X" once landed in `problems` and tripped
    # the failure path below, so --dry-run reported exit 1 while doing
    # exactly what it was asked to.
    notes: list[str] = []
    polled = 0

    for trigger in triggers:
        meta = trigger.metadata or {}
        configured = (
            meta.get("work_orders_dir")
            or (graph.project.defaults or {}).get("work_orders_dir")
            or ""
        )
        resolved = substitute_tokens(str(configured), {"workspace": str(repo_root)})
        if not resolved or "${" in resolved:
            problems.append(
                "a github_issue trigger has no usable work_orders_dir, so "
                "issues cannot become work-orders")
            continue

        # Which repository's issues. A blank ``repo`` means the project's
        # target checkout (its ``repo_path`` default), so the graph never has
        # to name ``owner/name``. It must NOT fall through to gh's own
        # default — under the timer the working directory is this
        # orchestrator's checkout, and polling its issues into another
        # project's queue would be silent and wrong.
        repo = str(meta.get("repo") or "")
        kwargs: dict[str, Any] = {}
        if not repo:
            target = substitute_tokens(
                str((graph.project.defaults or {}).get("repo_path") or ""),
                {"workspace": str(repo_root)})
            if not target or "${" in target:
                problems.append(
                    "a github_issue trigger names no repo and the project has "
                    "no repo_path default, so there is no repository to read "
                    "issues from")
                continue
            kwargs["cwd"] = Path(target)

        if dry_run:
            notes.append(f"would poll {repo or kwargs['cwd']} into {resolved}")
            continue

        try:
            result = materialiser(
                Path(resolved),
                repo=repo,
                label=str(meta.get("label") or ""),
                **kwargs,
            )
        except github_issues.IssueError as exc:
            # A logged-out gh or a GitHub outage stops issues arriving; it
            # must say so rather than look like "no new issues".
            problems.append(f"could not read issues: {exc}")
            continue

        polled += int(result.get("issues") or 0)
        created.extend(result.get("created") or [])

    if created:
        logger.info("poll-issues: wrote %d new work-order(s): %s",
                    len(created), ", ".join(created))

    if not dry_run and not created and problems and polled == 0:
        unreadable = any("could not read issues" in p for p in problems)
        return {
            "exit": EXIT_GITHUB_UNREADABLE if unreadable else EXIT_CANNOT_PROCEED,
            "action": "failed", "detail": problems[0],
            "created": [], "polled": 0, "notes": problems[1:]}

    detail = ("; ".join(notes) or "nothing to poll") if dry_run else (
        f"polled {polled} open issue(s); wrote {len(created)} new work-order(s)")
    return {"exit": EXIT_OK, "action": "would_poll" if dry_run else "polled",
            "detail": detail, "created": created, "polled": polled,
            "notes": notes + problems}


def poll_interval_s(graph: Any) -> float:
    """Seconds between polls, from the trigger metadata, with a floor."""
    interval = DEFAULT_POLL_INTERVAL_S
    for trigger in (getattr(graph, "triggers", None) or []):
        if trigger.event != "github_issue":
            continue
        try:
            candidate = float((trigger.metadata or {}).get(
                "interval_s", DEFAULT_POLL_INTERVAL_S))
        except (TypeError, ValueError):
            continue
        if candidate > 0:
            interval = min(interval, candidate)
    return max(interval, MIN_POLL_INTERVAL_S)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="poll-issues",
        description="Turn open GitHub issues into work-orders, then exit. "
                    "Intended to be fired by a systemd timer.")
    parser.add_argument("--repo-root", type=Path, default=None)
    parser.add_argument("--dry-run", action="store_true",
                        help="Report what would be polled and write nothing.")
    parser.add_argument("--json", action="store_true", dest="as_json")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s")

    from orchestrator.modes.project_registry import ProjectRegistry

    report = poll_once(
        repo_root=(args.repo_root or PATHS.workspace_root).resolve(),
        registry=ProjectRegistry(),
        dry_run=args.dry_run,
    )
    if args.as_json:
        print(json.dumps(report, indent=2, default=str))
    else:
        print(report.get("detail", ""))
        for line in report.get("notes", []) or []:
            print(f"  - {line}")
    return int(report["exit"])


if __name__ == "__main__":
    sys.exit(main())
