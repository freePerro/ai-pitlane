"""StallCheckPrimitive — if X amount of time has passed, find out why.

Doug, 2026-08-25: *"we could have a node that say's if x amount of time has
passed find out why"*, alongside choosing Option 2 in ``plans/0002``.

The distinction that makes this node worth having: **"nothing has happened
for an hour" is not a diagnosis.** It is the same observation whether the
queue is empty, an agent is thinking hard, a run died in a reboot, or a lock
is held by a process that no longer exists. Those need opposite responses,
and a node that only says "stalled" sends you to read logs to find out which.

So this node reports a *reason*, and each reason names the evidence it rests
on and what to do about it:

===========================  ====================================================
 the queue is empty           not a stall at all
 a run is still working       not a stall — says how long, and by what
 a run's process is gone      it died; the machine rebooted, or it was killed
 a work-order is orphaned     its run died and left it ``in_progress`` forever
 the lock is held by a ghost  every future drain is blocked, silently
 work is pending, nothing ran nothing is draining — the timer is off or failing
===========================  ====================================================

**Liveness is proved, not assumed.** Nothing here calls a run dead because it
is old — long agent runs are normal, and a node that killed one for taking an
hour would be worse than the bug it was written for.
``orchestrator.queue_state`` decides it on boot time and ``/proc``.

**It changes nothing.** Reporting is the entire job. Requeueing a work-order
re-runs paid work, and clearing a lock while its process is in fact alive
would let two runs commit over each other — neither belongs in a node that
fires on a timer. The report names the command to run; a human runs it.
"""
from __future__ import annotations

import logging
import shutil
import subprocess
from pathlib import Path
from typing import Any

from orchestrator import queue_state
from orchestrator.agents import register, with_schema_defaults
from orchestrator.paths import PATHS

logger = logging.getLogger(__name__)

_SYSTEMCTL_TIMEOUT_S = 10

#: Statuses that mean a slice was taken and never given back.
_IN_FLIGHT = {"in_progress"}
_NEEDS_DECISION = "needs_decision"
#: Statuses that mean a slice is waiting for someone to start it.
_WAITING = {"pending"}


@register("primitive", "stall_check")
class StallCheckPrimitive:
    """Say whether work has stopped moving, and if so, why."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "stale_after_s": {
                    "type": "integer", "minimum": 60, "default": 3600,
                    "description": (
                        "How long is 'x amount of time'. A work-order that "
                        "has not moved for longer than this is worth "
                        "explaining. One hour by default, because agent "
                        "runs of tens of minutes are normal here and a "
                        "shorter window would report healthy work as stuck."
                    ),
                },
                "fail_on_stall": {
                    "type": "boolean", "default": False,
                    "description": (
                        "Whether a stall fails this node. Off, because the "
                        "node's job is to explain — failing the run that "
                        "found the problem buries the explanation."
                    ),
                },
                "check_timer": {
                    "type": "boolean", "default": True,
                    "description": (
                        "Ask systemd whether the drain timer is actually "
                        "active. This is what distinguishes 'nothing is "
                        "draining' from 'nothing needs draining'."
                    ),
                },
                "timer_unit": {
                    "type": "string", "default": "ai-pitlane-drain.timer",
                    "description": "The user unit expected to be firing drain.",
                },
            },
            "additionalProperties": False,
        }

    @classmethod
    def output_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "ok": {"type": "boolean",
                       "description": "False only when fail_on_stall is set and something stalled."},
                "stalled": {"type": "boolean",
                            "description": "Whether anything has stopped moving."},
                "reasons": {
                    "type": "array",
                    "description": "One entry per finding, each naming its evidence and remedy.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "what": {"type": "string"},
                            "why": {"type": "string"},
                            "evidence": {"type": "string"},
                            "remedy": {"type": "string"},
                        },
                    },
                },
                "summary": {"type": "string",
                            "description": "One line a human can read in a notification."},
            },
        }

    def run(
        self,
        inputs: dict[str, Any],
        execution_context: Any,
        config: dict,
    ) -> dict[str, Any]:
        config = with_schema_defaults(type(self), config)
        stale_after = int(config.get("stale_after_s") or 3600)

        repo_root = Path(
            getattr(execution_context, "repo_root", None) or PATHS.workspace_root)

        from orchestrator.modes.coordinator import Coordinator
        from orchestrator.modes.project_registry import ProjectRegistry

        survey = queue_state.survey(
            repo_root=repo_root,
            registry=ProjectRegistry(),
            coordinator=Coordinator(),
        )
        reasons = diagnose(
            survey,
            stale_after_s=stale_after,
            timer_state=(_timer_state(str(config.get("timer_unit")))
                         if config.get("check_timer", True) else None),
        )

        stalled = bool(reasons)
        summary = (reasons[0]["what"] + " — " + reasons[0]["why"]
                   if stalled else
                   "nothing is stalled; the queue and the runs agree")
        if stalled and len(reasons) > 1:
            summary += f" (and {len(reasons) - 1} more)"

        for reason in reasons:
            logger.warning("stall_check: %s — %s (%s)",
                           reason["what"], reason["why"], reason["evidence"])

        return {
            "ok": not (stalled and config.get("fail_on_stall", False)),
            "stalled": stalled,
            "reasons": reasons,
            "summary": summary,
            "detail": summary,
        }


# ── the diagnosis, as a free function so it is testable ──────────────


def diagnose(
    survey: queue_state.Survey,
    *,
    stale_after_s: int,
    timer_state: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    """Turn a survey into reasons. Pure — no clock, no subprocess, no I/O."""
    reasons: list[dict[str, str]] = []

    for problem in survey.problems:
        reasons.append({
            "what": "the queue could not be read",
            "why": problem,
            "evidence": f"active project {survey.graph_name or '(none)'}",
            "remedy": "fix the project or graph before expecting anything to run",
        })

    # 1. A lock held by a process that no longer exists blocks every future
    #    drain, and from outside is indistinguishable from an empty queue.
    holder = survey.lock_holder
    if holder is not None and not survey.lock_alive:
        reasons.append({
            "what": "the coordinator lock is held by a process that is gone",
            "why": ("every drain sees the lock and defers, so nothing will "
                    "ever start until it is cleared"),
            "evidence": (f"lock held by {getattr(holder, 'mode', '?')} "
                         f"run {getattr(holder, 'run_id', '?')} "
                         f"pid {getattr(holder, 'pid', '?')}, which is not running"),
            "remedy": "python -m orchestrator.drain --reap",
        })

    # 2. Runs marked running whose process is provably gone.
    for run in survey.stranded_runs:
        reasons.append({
            "what": f"run {run.run_id} is marked {run.status} but is not running",
            "why": ("graph_runtime has no crash detection, so an interrupted "
                    "run stays 'running' forever and nothing finishes it"),
            "evidence": (f"pid {run.pid} is gone"
                         + (f"; the run began {run.age_s / 3600:.1f}h ago"
                            if run.age_s else "")),
            "remedy": "python -m orchestrator.drain --reap",
        })

    stranded_any = bool(survey.stranded_runs)
    live_run = any(not r.stranded for r in survey.unfinished_runs)

    # 3a. Work-orders waiting on a human. Not a stall the loop can fix, but
    # the one that rots quietly: nobody is paged when a question sits.
    for order in survey.work_orders:
        if order.status != _NEEDS_DECISION:
            continue
        if order.age_s is not None and order.age_s < stale_after_s:
            continue
        age = f"{order.age_s / 3600:.1f}h" if order.age_s else "an unknown time"
        reasons.append({
            "what": f"{order.path.name} has been waiting on a decision for {age}",
            "why": ("the implementer asked questions the acceptance criteria "
                    "do not settle; the queue will not offer it until they "
                    "are answered"),
            "evidence": f"slice {order.slice_id}; status: {_NEEDS_DECISION}",
            "remedy": ("answer it in the dashboard's Work queue, or fill in "
                       "## Decisions and set status: pending"),
        })

    # 3. Work-orders taken and never given back.
    for order in survey.work_orders:
        if order.status not in _IN_FLIGHT:
            continue
        if order.age_s is not None and order.age_s < stale_after_s:
            continue
        age = f"{order.age_s / 3600:.1f}h" if order.age_s else "an unknown time"
        if stranded_any and not live_run:
            reasons.append({
                "what": f"{order.path.name} has been in_progress for {age}",
                "why": ("the run that claimed it died, and 'in_progress' is "
                        "not 'pending', so the queue will never offer it again"),
                "evidence": f"slice {order.slice_id}; no live run holds it",
                "remedy": ("set its status back to pending to re-run it — this "
                           "costs a paid run, so it is a human's call"),
            })
        elif not live_run:
            reasons.append({
                "what": f"{order.path.name} has been in_progress for {age}",
                "why": "nothing is running, so nobody is working on it",
                "evidence": f"slice {order.slice_id}; no run is in flight",
                "remedy": "check whether its run was interrupted, then requeue it",
            })

    # 4. Work waiting with nothing draining. Only a stall if no run is live —
    #    a queue behind a working run is a queue, not a stall.
    waiting = [w for w in survey.work_orders if w.status in _WAITING]
    stale_waiting = [w for w in waiting
                     if w.age_s is not None and w.age_s >= stale_after_s]
    if stale_waiting and not live_run and survey.lock_holder is None:
        why = "nothing is draining the queue"
        remedy = "python -m orchestrator.drain"
        if timer_state is not None and not timer_state.get("active"):
            why = (f"the drain timer {timer_state.get('unit')} is not active "
                   f"({timer_state.get('detail')})")
            remedy = f"systemctl --user start {timer_state.get('unit')}"
        elif timer_state is not None and timer_state.get("active"):
            why = ("the drain timer is active but the work is still waiting, "
                   "so drain is firing and failing")
            remedy = (f"journalctl --user -u "
                      f"{str(timer_state.get('unit') or '').replace('.timer', '.service')} -n 50")
        oldest = max(stale_waiting, key=lambda w: w.age_s or 0)
        reasons.append({
            "what": (f"{len(stale_waiting)} work-order(s) have been pending, "
                     f"the oldest for {(oldest.age_s or 0) / 3600:.1f}h"),
            "why": why,
            "evidence": f"oldest is {oldest.path.name}",
            "remedy": remedy,
        })

    return reasons


def _timer_state(unit: str) -> dict[str, Any]:
    """Whether the drain timer is actually firing.

    Never raises and never fails the caller: systemd may not be the way this
    is scheduled at all, and "cannot tell" must not read as "broken".
    """
    if not shutil.which("systemctl"):
        return {"unit": unit, "active": None,
                "detail": "systemctl is not on PATH, so the timer cannot be checked"}
    try:
        proc = subprocess.run(
            ["systemctl", "--user", "is-active", unit],
            capture_output=True, text=True, timeout=_SYSTEMCTL_TIMEOUT_S,
            check=False, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError, subprocess.TimeoutExpired) as exc:
        return {"unit": unit, "active": None,
                "detail": f"could not ask systemd: {type(exc).__name__}"}
    state = (proc.stdout or proc.stderr or "").strip()
    return {"unit": unit, "active": state == "active", "detail": state or "unknown"}
