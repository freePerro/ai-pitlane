"""What is in the queue, what is running, and whether it is still alive.

One query, asked by two callers. ``orchestrator.drain`` asks "is there work I
should start?"; ``primitive.stall_check`` asks "something has not moved for a
while — why?". Both need the same picture, and building it twice is how the
two answers drift apart.

**The central fact this module exists for:** a run interrupted mid-flight
stays ``status=running`` forever. ``graph_runtime`` has no resume path and no
crash detection, so nothing marks it failed and its work-order stays
``in_progress`` — which is *not* ``pending``, so the queue never offers it
again. One such run is on disk right now
(``graph-20260826T014632686063Z-p3162458``), stranded by the reboot at
02:50 on 2026-08-26.

**Liveness is decided on evidence, never on age.** A run is not "probably
dead because it is old" — long agent runs are normal and killing one because
it took an hour would be worse than the bug. Two facts settle it, in order:

1. **The machine booted after the run started.** Then the process cannot
   exist, whatever the PID says.
2. **``/proc/<pid>`` is gone**, or the process there started *after* the run
   record did — meaning the PID was recycled onto something else.

Check 2 is the load-bearing one, and it alone answers the classic PID-reuse
bug ``plans/0002`` named — *"PID plus start-time, not PID alone"*. After a
reboot the kernel hands out low PIDs again, so a stale ``-p3162458`` may well
match a live process that has nothing to do with us; comparing start times
catches that.

**Check 1 is deliberately redundant, and the redundancy is the point.**
Enumerated when this was written: if ``/proc/<pid>`` is missing check 2
already returns dead, and if it is present then every live process started
after boot, so ``proc_started > started_at`` is already true for any run that
predates the boot. Check 1 therefore changes no outcome *while check 2's
arithmetic is exact* — and that arithmetic is the weak part. It converts
``/proc/<pid>/stat`` field 22 from clock ticks through ``SC_CLK_TCK`` and
adds it to ``btime``, which is coarse and can land a second either side.
Check 1 needs none of that: it compares two timestamps that are already
absolute. It is a cheap short-circuit that also covers a near-miss in the
expensive check, which is why it runs first and why it stays.

Do not delete it because a coverage tool calls it redundant; it is guarded
by a test that isolates it precisely because the ordinary tests cannot.

Nothing here mutates anything. Deciding what to *do* about a dead run is the
caller's job, because the two callers make opposite choices: drain skips it,
the stall node reports it, and only an explicit opt-in ever rewrites a file.
"""
from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Side-effect import, at module level rather than inside survey(). Loading a
# graph validates each node's kind against the plugin registry, which is
# populated only by importing the plugins. Doing it here makes the property
# uniform — importing any graph-loading entry point leaves the registry
# populated — which is what test_every_graph_loading_entry_point_registers_plugins
# measures. Verified non-circular before moving it.
from orchestrator.agents import _builtin_registry  # noqa: F401

logger = logging.getLogger(__name__)

#: ``graph-20260826T014632686063Z-p3162458`` — the run id carries the PID of
#: the process that created it. That is the only reason crash detection is
#: possible at all without a new state file.
_RUN_ID_PID_RE = re.compile(r"-p(\d+)$")

#: Clock ticks per second, for reading ``/proc/<pid>/stat`` field 22.
_CLOCK_TICKS = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


# ── liveness ─────────────────────────────────────────────────────────


def boot_time() -> datetime | None:
    """When this machine last booted, from ``/proc/stat``'s ``btime``.

    ``None`` on anything without procfs, which makes every caller fall back
    to "cannot prove it is dead" — the safe direction. Never claim a run is
    dead because the check was unavailable.
    """
    try:
        with open("/proc/stat", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("btime "):
                    return datetime.fromtimestamp(
                        int(line.split()[1]), timezone.utc)
    except (OSError, ValueError, IndexError):
        return None
    return None


def _process_start_time(pid: int) -> datetime | None:
    """When the process holding ``pid`` started, or ``None`` if it is gone."""
    boot = boot_time()
    if boot is None:
        return None
    try:
        with open(f"/proc/{int(pid)}/stat", encoding="utf-8") as handle:
            raw = handle.read()
    except (OSError, ValueError):
        return None
    # The comm field is parenthesised and may itself contain spaces or
    # parentheses, so split after the LAST ')' rather than on whitespace.
    close = raw.rfind(")")
    if close < 0:
        return None
    fields = raw[close + 2:].split()
    # field 22 overall == index 19 after (pid, comm, state) are removed
    try:
        ticks = int(fields[19])
    except (IndexError, ValueError):
        return None
    return boot + _seconds(ticks / _CLOCK_TICKS)


def _seconds(value: float):
    from datetime import timedelta
    return timedelta(seconds=value)


def process_alive(pid: int | None, started_at: datetime | None) -> bool:
    """Is the process that created this run still running?

    ``started_at`` is the run's own record of when it began, and it is what
    makes the answer trustworthy rather than a guess. Returns ``True`` when
    the question cannot be answered — an unprovable death is not a death.
    """
    if not pid or pid <= 0:
        return True  # nothing to check against; do not claim it is dead

    boot = boot_time()
    if boot is not None and started_at is not None and started_at < boot:
        # The machine has rebooted since this run began. Decisive: no
        # process from before the boot survives it, and the PID may well
        # have been handed to something unrelated by now.
        return False

    proc_started = _process_start_time(pid)
    if proc_started is None:
        # No /proc entry. If we could read boot time then procfs works and
        # the absence is real; otherwise we simply cannot tell.
        return boot is None

    if started_at is not None and proc_started > started_at:
        # A process exists at this PID but began AFTER the run record was
        # written, so it is not ours — the PID was recycled.
        return False
    return True


def pid_from_run_id(run_id: str) -> int | None:
    match = _RUN_ID_PID_RE.search(str(run_id or ""))
    return int(match.group(1)) if match else None


def _parse_ts(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


# ── the picture ──────────────────────────────────────────────────────


@dataclass
class RunRecord:
    """A run directory that never recorded a finish."""

    run_id: str
    path: Path
    project_name: str
    status: str
    started_at: datetime | None
    pid: int | None
    alive: bool

    @property
    def age_s(self) -> float | None:
        if self.started_at is None:
            return None
        return (now_utc() - self.started_at).total_seconds()

    @property
    def stranded(self) -> bool:
        """Marked running, but the process behind it is provably gone."""
        return not self.alive


@dataclass
class WorkOrder:
    """A work-order file, as the queue sees it."""

    path: Path
    slice_id: str
    status: str
    age_s: float | None = None


@dataclass
class Survey:
    """Everything both callers need, gathered once."""

    graph_name: str = ""
    graph_path: Path | None = None
    queue_dir: Path | None = None
    eligible: WorkOrder | None = None
    work_orders: list[WorkOrder] = field(default_factory=list)
    unfinished_runs: list[RunRecord] = field(default_factory=list)
    lock_holder: Any = None
    lock_alive: bool = True
    #: Whether the graph declares a ``reconcile`` trigger — i.e. consents to
    #: having its queue drained unattended. Recorded here so callers do not
    #: have to load the graph a second time to ask.
    reconcile_opt_in: bool = False
    problems: list[str] = field(default_factory=list)

    def by_status(self, status: str) -> list[WorkOrder]:
        return [w for w in self.work_orders if w.status == status]

    @property
    def stranded_runs(self) -> list[RunRecord]:
        return [r for r in self.unfinished_runs if r.stranded]


def unfinished_runs(mode_runs_dir: Path) -> list[RunRecord]:
    """Every run that recorded no ``finished_at``, with liveness decided.

    Reads ``state.json`` and nothing else. A directory we cannot parse is
    skipped rather than guessed at — an unreadable run is not evidence of a
    stalled one.
    """
    found: list[RunRecord] = []
    if not mode_runs_dir.is_dir():
        return found
    for state_path in sorted(mode_runs_dir.glob("graph-*/state.json")):
        try:
            data = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or data.get("finished_at"):
            continue
        run_id = str(data.get("run_id") or state_path.parent.name)
        started = _parse_ts(data.get("started_at"))
        pid = pid_from_run_id(run_id)
        found.append(RunRecord(
            run_id=run_id,
            path=state_path.parent,
            project_name=str(data.get("project_name") or ""),
            status=str(data.get("status") or "unknown"),
            started_at=started,
            pid=pid,
            alive=process_alive(pid, started),
        ))
    return found


def queue_dir_for(graph: Any, repo_root: Path) -> Path | None:
    """The work-order directory a graph declares, with tokens resolved."""
    from orchestrator.graph_schema import substitute_tokens

    configured = (getattr(graph, "project", None)
                  and (graph.project.defaults or {}).get("work_orders_dir")) or ""
    resolved = substitute_tokens(str(configured), {"workspace": str(repo_root)})
    if not resolved or "${" in resolved:
        return None
    return Path(resolved)


def survey(
    *,
    repo_root: Path,
    registry: Any,
    coordinator: Any,
    mode_runs_dir: Path | None = None,
) -> Survey:
    """The whole picture, gathered once, mutating nothing."""
    from orchestrator.agents.plugins.primitive_work_order_picker import (
        _pick_next_eligible,
        _is_work_order_file,
        _read_status,
    )
    from orchestrator.graph_schema import load_graph_from_json

    out = Survey()

    runs_dir = mode_runs_dir or (repo_root / "ai-queue" / "operations" / "mode_runs")
    out.unfinished_runs = unfinished_runs(runs_dir)

    holder = None
    try:
        holder = coordinator.read()
    except Exception as exc:  # a coordinator we cannot read is a problem
        out.problems.append(f"could not read the coordinator lock: {exc}")
    out.lock_holder = holder
    if holder is not None:
        out.lock_alive = process_alive(
            getattr(holder, "pid", None), _parse_ts(getattr(holder, "started_at", None)))

    try:
        name = registry.active_project_name()
    except Exception as exc:
        out.problems.append(f"could not read the active project: {exc}")
        return out
    if not name:
        out.problems.append("no project is active, so nothing can be drained")
        return out
    out.graph_name = str(name)

    graph_path = (repo_root / "ai-queue" / "operations" / "projects"
                  / f"{name}.graph.json")
    out.graph_path = graph_path
    if not graph_path.is_file():
        out.problems.append(f"the active project has no graph at {graph_path}")
        return out

    try:
        graph = load_graph_from_json(graph_path)
    except Exception as exc:
        out.problems.append(f"the graph did not load: {exc}")
        return out

    from orchestrator.watchdog.graph_filter import graph_wants_reconcile
    out.reconcile_opt_in = graph_wants_reconcile(graph)

    queue = queue_dir_for(graph, repo_root)
    out.queue_dir = queue
    if queue is None:
        out.problems.append(
            "the graph declares no work_orders_dir, so there is no queue to read")
        return out
    if not queue.is_dir():
        out.problems.append(f"the queue directory does not exist: {queue}")
        return out

    now = now_utc()
    for path in sorted(queue.glob("*.md")):
        if not _is_work_order_file(path):
            continue
        try:
            _, frontmatter = _read_status(path)
        except Exception:
            continue
        try:
            age = (now - datetime.fromtimestamp(
                path.stat().st_mtime, timezone.utc)).total_seconds()
        except OSError:
            age = None
        out.work_orders.append(WorkOrder(
            path=path,
            slice_id=str(frontmatter.get("slice_id") or path.stem),
            status=str(frontmatter.get("status", "")).strip(),
            age_s=age,
        ))

    try:
        picked = _pick_next_eligible(queue)
    except Exception as exc:
        out.problems.append(f"could not read the queue at {queue}: {exc}")
        return out
    if picked is not None:
        path, slice_id, frontmatter = picked
        out.eligible = WorkOrder(
            path=path,
            slice_id=str(slice_id),
            status=str(frontmatter.get("status", "")).strip(),
        )
    return out
