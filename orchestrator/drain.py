"""``drain`` — ask the queue for work, run one slice, exit.

Doug, 2026-08-25, choosing Option 2 from ``plans/0002``: *"i like option 2"* —
delete the long-running daemon in favour of a ``systemd.timer`` firing a
one-shot. This is the one-shot.

**Why this is smaller than the daemon it replaces.** The watchdog holds six
jobs and 673 lines because it has to remember things between events: what it
already dispatched, when it last polled, which paths it is watching. A
process that exits after every pass remembers nothing, so none of that code
has anywhere to live. The queue is the memory — a work-order's ``status:``
frontmatter is durable, and the picker flips ``pending`` to ``in_progress``
as a file edit, so the next firing sees the work is taken. That is the
level-triggered model from ``plans/research-watchdog-prior-art.md``, with the
scheduler supplied by the OS instead of by us.

**Exit codes are chosen for systemd, not for humans.** ``systemctl`` treats
non-zero as a failure and journald will keep it, so the only things that exit
non-zero are things a person should actually look at:

===  ============================================================
  0  nothing to do · the lock is held · a slice ran and completed
  1  drain could not proceed — no project, no graph, unreadable queue
  2  a slice ran and the run failed
===  ============================================================

"Nothing to do" **must** be 0: a timer firing every minute against an empty
queue would otherwise write a failure a minute forever. "The lock is held"
must be 0 for the same reason — a 20-minute agent run would log twenty
failures while working perfectly.

**It reaps nothing by default.** A stranded run (see
``orchestrator.queue_state``) is reported and skipped, never rewritten:
putting its work-order back to ``pending`` re-runs paid work, and that is
Doug's call, not a side effect of a timer. ``--reap`` opts in explicitly.

**``--require-opt-in`` separates the timer from the human.** The unit passes
it, so an unattended firing only touches a graph that declared a
``reconcile`` trigger; typing ``drain`` yourself is already consent and needs
no declaration. Installing the timer is a one-time machine-wide act, but the
*active project* changes underneath it, and a project becoming active is not
the same as asking for its queue to be run unattended.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any

# Side-effect import: populates the plugin registry that graph loading
# validates against. queue_state pulls this in too, but stating it here keeps
# the property uniform across entry points rather than depending on which
# module happens to be imported first.
from orchestrator.agents import _builtin_registry  # noqa: F401
from orchestrator import queue_state
from orchestrator.paths import PATHS

logger = logging.getLogger(__name__)

EXIT_OK = 0
EXIT_CANNOT_PROCEED = 1
EXIT_RUN_FAILED = 2


def _report(payload: dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, indent=2, default=str))
        return
    print(payload.get("detail", ""))
    for line in payload.get("notes", []):
        print(f"  - {line}")


def drain_once(
    *,
    repo_root: Path,
    registry: Any,
    coordinator: Any,
    dry_run: bool = False,
    reap: bool = False,
    require_opt_in: bool = False,
    runner: Any = None,
) -> dict[str, Any]:
    """One pass. Returns a report; the caller decides how to print it.

    ``require_opt_in`` makes this refuse to drain a graph that has not
    declared a ``reconcile`` trigger. **The timer unit passes it; a human
    typing ``drain`` does not.** That distinction is the whole point: you
    installed the timer once, machine-wide, but the *active project* changes
    underneath it, and a project becoming active is not consent to have its
    queue run unattended. Typing the command yourself is.

    It is the same opt-in the watchdog's reconcile loop honours, deliberately
    — the vocabulary survives the move from daemon to timer even though the
    daemon does not (``plans/0002``, Doug 2026-08-26).

    ``runner`` is injected so the decision logic can be tested without
    starting a real graph run — the default is the same entry point the
    watchdog spawned as a subprocess.
    """
    survey = queue_state.survey(
        repo_root=repo_root, registry=registry, coordinator=coordinator)

    notes: list[str] = []
    stranded = survey.stranded_runs
    for run in stranded:
        notes.append(
            f"run {run.run_id} is marked {run.status} but its process is gone")

    reaped: list[str] = []
    if reap and stranded:
        reaped = _reap(stranded, survey, dry_run=dry_run)
        notes.extend(f"reaped {r}" for r in reaped)

    if survey.problems:
        return {"exit": EXIT_CANNOT_PROCEED, "action": "blocked",
                "detail": survey.problems[0],
                "notes": notes + survey.problems[1:],
                "stranded": [r.run_id for r in stranded], "reaped": reaped}

    holder = survey.lock_holder
    if holder is not None and survey.lock_alive:
        return {"exit": EXIT_OK, "action": "lock_held",
                "detail": (f"the coordinator is held by {holder.mode} "
                           f"(run {holder.run_id}, pid {holder.pid}); "
                           "leaving it alone"),
                "notes": notes, "stranded": [r.run_id for r in stranded],
                "reaped": reaped}
    if holder is not None and not survey.lock_alive:
        # Reporting this is the whole point: a lock held by a dead process
        # blocks every future drain silently, which looks exactly like "there
        # is no work" from the outside.
        notes.append(
            f"the coordinator is held by pid {holder.pid}, which is gone — "
            "run `drain --reap` or `stall_check` to clear it")
        return {"exit": EXIT_CANNOT_PROCEED, "action": "lock_stale",
                "detail": (f"the coordinator lock is held by a dead process "
                           f"(pid {holder.pid}, run {holder.run_id})"),
                "notes": notes, "stranded": [r.run_id for r in stranded],
                "reaped": reaped}

    if require_opt_in and not survey.reconcile_opt_in:
        # An unattended firing against a graph that never asked. Exit 0: the
        # timer is behaving correctly, so this must not read as a failure
        # every minute in the journal.
        return {"exit": EXIT_OK, "action": "not_opted_in",
                "detail": (f"{survey.graph_name} declares no 'reconcile' "
                           "trigger, so it is not drained unattended; run "
                           "drain by hand to override"),
                "notes": notes, "stranded": [r.run_id for r in stranded],
                "reaped": reaped}

    if survey.eligible is None:
        return {"exit": EXIT_OK, "action": "idle",
                "detail": "nothing in the queue is eligible",
                "notes": notes, "stranded": [r.run_id for r in stranded],
                "reaped": reaped}

    slice_id = survey.eligible.slice_id
    if dry_run:
        return {"exit": EXIT_OK, "action": "would_run",
                "detail": f"would run {slice_id} from {survey.eligible.path.name}",
                "slice_id": slice_id, "notes": notes,
                "stranded": [r.run_id for r in stranded], "reaped": reaped}

    if survey.graph_path is None:
        return {"exit": EXIT_CANNOT_PROCEED, "action": "blocked",
                "detail": "the active project resolved no graph path to run",
                "notes": notes, "stranded": [r.run_id for r in stranded],
                "reaped": reaped}

    code = _run_graph(survey.graph_path, survey.eligible.path, runner=runner)
    if code == 0:
        return {"exit": EXIT_OK, "action": "ran", "slice_id": slice_id,
                "detail": f"ran {slice_id} and it completed",
                "notes": notes, "stranded": [r.run_id for r in stranded],
                "reaped": reaped}
    return {"exit": EXIT_RUN_FAILED, "action": "ran_failed", "slice_id": slice_id,
            "detail": f"ran {slice_id} and the run failed (exit {code})",
            "notes": notes, "stranded": [r.run_id for r in stranded],
            "reaped": reaped}


def _run_graph(graph_path: Path, work_order: Path, runner: Any = None) -> int:
    """Execute the graph in this process, announcing where the work came from."""
    if runner is None:
        from orchestrator.modes import graph_runtime_cli
        runner = graph_runtime_cli.main

    previous = {k: os.environ.get(k) for k in
                ("ORCHESTRATOR_TRIGGER_EVENT", "ORCHESTRATOR_TRIGGER_PATH")}
    os.environ["ORCHESTRATOR_TRIGGER_EVENT"] = "drain"
    os.environ["ORCHESTRATOR_TRIGGER_PATH"] = str(work_order)
    try:
        return int(runner([str(graph_path)]))
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _reap(stranded: list[Any], survey: Any, *, dry_run: bool) -> list[str]:
    """Mark dead runs failed so they stop looking like work in flight.

    **This does not touch work-orders.** Putting a slice back to ``pending``
    re-runs paid work, and nothing on a timer should be able to decide that.
    ``stall_check`` reports the stuck work-order and a human requeues it.
    """
    done: list[str] = []
    for run in stranded:
        state_path = run.path / "state.json"
        if dry_run:
            done.append(f"{run.run_id} (dry run, not written)")
            continue
        try:
            data = json.loads(state_path.read_text(encoding="utf-8"))
            data["status"] = "failed"
            data["finished_at"] = queue_state.now_utc().isoformat()
            data["failure_reason"] = (
                "reaped by drain: the process recorded in the run id was gone "
                "and the machine had rebooted or the pid was recycled")
            state_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except (OSError, ValueError) as exc:
            logger.warning("could not reap %s: %s", run.run_id, exc)
            continue
        done.append(run.run_id)
    return done


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="drain",
        description="Run one eligible slice from the active project's queue, "
                    "then exit. Intended to be fired by a systemd timer.")
    parser.add_argument("--repo-root", type=Path, default=None,
                        help="Defaults to the workspace root.")
    parser.add_argument("--dry-run", action="store_true",
                        help="Report what would happen and change nothing.")
    parser.add_argument("--reap", action="store_true",
                        help="Mark runs failed whose process is provably gone. "
                             "Never touches work-orders.")
    parser.add_argument("--require-opt-in", action="store_true",
                        help="Only drain a graph that declares a 'reconcile' "
                             "trigger. The timer unit passes this; a human "
                             "typing drain does not.")
    parser.add_argument("--json", action="store_true", dest="as_json",
                        help="Emit the report as JSON.")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s")

    from orchestrator.modes.coordinator import Coordinator
    from orchestrator.modes.project_registry import ProjectRegistry

    repo_root = (args.repo_root or PATHS.workspace_root).resolve()
    report = drain_once(
        repo_root=repo_root,
        registry=ProjectRegistry(),
        coordinator=Coordinator(),
        dry_run=args.dry_run,
        reap=args.reap,
        require_opt_in=args.require_opt_in,
    )
    _report(report, args.as_json)
    return int(report["exit"])


if __name__ == "__main__":
    sys.exit(main())
