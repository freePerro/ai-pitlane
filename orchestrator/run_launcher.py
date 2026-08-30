"""Start, stop and report on graph runs — without a daemon.

Option E of ``plans/0003-the-launch-button-without-a-daemon.md``, which Doug
chose on 2026-08-26. It replaces the watchdog's unix-socket control API, the
last thing keeping the daemon alive.

**Each of the four commands gets the mechanism it actually needs**, rather
than one mechanism stretched over four different problems:

===============  ==========================================================
 ``launch``       a transient systemd unit (``systemd-run --user``)
 ``abort``        ``systemctl --user stop`` — kills the unit's whole cgroup
 ``status``       read from disk (coordinator + run records), no IPC at all
 ``reload``       a direct in-process call; it was never remote to begin with
===============  ==========================================================

**Why a cgroup and not a kill.** The socket's ``abort`` never worked: it
cancelled an asyncio task, which unwinds ``await proc.communicate()`` without
touching the child, then reported ``{"ok": true, "cancelled": N}`` while the
run carried on. Measured, with the child surviving and writing its marker.

Killing the pid would not have been enough either. A run's process tree is::

    graph_runtime_cli → claude / codex CLI → its children

so a bare ``kill`` leaves a **paid** CLI process billing. This is not a
niche worry — Gitea runner #1011, GitLab runner #3121 and GitLab #462181 are
all the same bug in mature products, and everyone who fixes it kills a
*tree*. On Linux the durable form of that is a cgroup, which is what a
systemd unit gives away for free. Verified on this machine against a
``setsid``-detached grandchild — chosen because it escapes every lesser
method — and ``systemctl --user stop`` killed it.

**There is a fallback, and it is honest about being weaker.** Without a
systemd user session, launching falls back to a plain process group. That
still beats what the socket did, but a double-forked child escapes it, so
``abort`` reports ``best_effort`` rather than claiming a clean kill. The one
thing this module will not do is what the old one did: say it stopped
something when it did not.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

# Side-effect import: populates the plugin registry that graph loading
# validates against. See test_every_graph_loading_entry_point_registers_plugins.
from orchestrator.agents import _builtin_registry  # noqa: F401
from orchestrator.paths import PATHS

logger = logging.getLogger(__name__)

#: Every unit this module creates starts with this, so ``abort`` can find
#: them all and nothing else on the machine is ever matched.
UNIT_PREFIX = "pitlane-run-"

_UNIT_SAFE = re.compile(r"[^a-zA-Z0-9_.-]+")
_SYSTEMCTL_TIMEOUT_S = 15
_LAUNCH_TIMEOUT_S = 30

#: Processes started by the fallback path, so it has something to stop.
#: Deliberately process-group keyed, not pid keyed.
_FALLBACK: dict[str, subprocess.Popen] = {}


class LaunchError(RuntimeError):
    """Something the caller should report, not crash on."""


# ── capability ───────────────────────────────────────────────────────


def systemd_available() -> bool:
    """Is there a systemd **user** session we can create units in?

    Both halves matter. ``systemd-run`` on PATH is not enough — in a
    container, over a bare ssh session, or on a machine without lingering,
    the user manager may not be reachable, and the launch would fail at the
    worst possible moment instead of falling back cleanly.
    """
    if not shutil.which("systemd-run") or not shutil.which("systemctl"):
        return False
    try:
        proc = subprocess.run(
            ["systemctl", "--user", "is-system-running"],
            capture_output=True, text=True, timeout=_SYSTEMCTL_TIMEOUT_S,
            check=False, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError, subprocess.TimeoutExpired):
        return False
    # "running", "degraded", "starting" all mean the manager answers.
    # "offline"/"failed to connect" mean it does not.
    out = (proc.stdout or "").strip()
    return out in {"running", "degraded", "starting", "maintenance"}


def unit_name(project: str, *, now_ns: int | None = None) -> str:
    """A unique, systemd-safe unit name for one run.

    Uniqueness is required, not cosmetic: ``systemd-run --unit=`` fails if
    the unit already exists, so reusing a name would make the second launch
    of a project fail rather than queue.
    """
    stamp = now_ns if now_ns is not None else time.time_ns()
    slug = _UNIT_SAFE.sub("-", str(project or "graph")).strip("-")[:40] or "graph"
    return f"{UNIT_PREFIX}{slug}-{stamp}"


# ── launch ───────────────────────────────────────────────────────────


def launch(
    *,
    project: str,
    graph_path: Path,
    reason: str = "dashboard-click",
    metadata: dict | None = None,
    repo_root: Path | None = None,
    runner: Any = None,
    use_systemd: bool | None = None,
) -> dict[str, Any]:
    """Start one graph run. Returns a report; never raises for expected
    failure.

    ``runner`` is injected in tests so the decision logic can be exercised
    without creating real units.
    """
    root = Path(repo_root or PATHS.workspace_root).resolve()
    unit = unit_name(project)
    env = {
        "ORCHESTRATOR_TRIGGER_EVENT": "manual",
        "ORCHESTRATOR_TRIGGER_PATH": str(reason),
    }
    if metadata:
        env["ORCHESTRATOR_TRIGGER_METADATA"] = json.dumps(metadata)

    if use_systemd is None:
        use_systemd = systemd_available()

    if use_systemd:
        argv = [
            "systemd-run", "--user", "--collect",
            f"--unit={unit}",
            f"--description=ai-pitlane graph run: {project}",
            f"--working-directory={root}",
        ]
        for key, value in env.items():
            argv += [f"--setenv={key}={value}"]
        argv += [sys.executable, "-m", "orchestrator.modes.graph_runtime_cli",
                 str(graph_path)]

        code, out, err = _run(argv, runner=runner, timeout=_LAUNCH_TIMEOUT_S)
        if code != 0:
            return {"ok": False, "error": (err or out or "systemd-run failed").strip()[:400],
                    "supervisor": "systemd"}
        return {"ok": True, "launched": project, "unit": unit,
                "supervisor": "systemd",
                "abortable": True,
                "detail": f"running as {unit}"}

    # Fallback. Weaker, and says so rather than pretending.
    try:
        proc = subprocess.Popen(  # noqa: S603
            [sys.executable, "-m", "orchestrator.modes.graph_runtime_cli",
             str(graph_path)],
            cwd=str(root), env={**os.environ, **env},
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            # Its own process group, so abort has a group to signal instead
            # of a lone pid. A double-forked grandchild still escapes.
            start_new_session=True,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "error": f"could not start the run: {exc}",
                "supervisor": "process-group"}

    _FALLBACK[unit] = proc
    return {"ok": True, "launched": project, "unit": unit,
            "supervisor": "process-group", "pid": proc.pid,
            "abortable": True,
            "detail": (f"running as pid {proc.pid} in its own process group; "
                       "no systemd user session, so abort is best-effort")}


# ── abort ────────────────────────────────────────────────────────────


def abort(unit: str | None = None, *, runner: Any = None) -> dict[str, Any]:
    """Stop one run, or every run this module started.

    Returns what actually happened. If nothing was running, that is
    ``stopped: 0`` and ``ok: True`` — aborting nothing is not a failure, but
    it must not be reported as having stopped something.
    """
    targets = [unit] if unit else running_units(runner=runner)
    targets = [t for t in targets if t]

    stopped: list[str] = []
    failed: list[str] = []
    best_effort = False

    for name in targets:
        if name in _FALLBACK:
            proc = _FALLBACK.pop(name)
            best_effort = True
            try:
                # Signal the GROUP, not the pid — that is the whole reason
                # start_new_session was used at launch.
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                stopped.append(name)
            except (ProcessLookupError, PermissionError, OSError) as exc:
                failed.append(f"{name}: {exc}")
            continue

        code, out, err = _run(
            ["systemctl", "--user", "stop", name], runner=runner,
            timeout=_SYSTEMCTL_TIMEOUT_S)
        if code == 0:
            stopped.append(name)
        else:
            failed.append(f"{name}: {(err or out).strip()[:200]}")

    report: dict[str, Any] = {
        "ok": not failed,
        "stopped": len(stopped),
        "cancelled": len(stopped),  # the key the old socket API used
        "units": stopped,
    }
    if best_effort:
        report["best_effort"] = True
        report["detail"] = (
            "stopped via process group; a double-forked child could survive")
    elif stopped:
        report["detail"] = (
            f"stopped {len(stopped)} run(s); systemd killed each unit's whole "
            "cgroup, so child CLI processes went with them")
    else:
        report["detail"] = "nothing was running"
    if failed:
        report["error"] = "; ".join(failed)
    return report


def running_units(*, runner: Any = None) -> list[str]:
    """Every ``pitlane-run-*`` unit currently active, plus fallback runs."""
    names = list(_FALLBACK)
    code, out, _ = _run(
        ["systemctl", "--user", "list-units", "--no-legend", "--plain",
         "--state=active", f"{UNIT_PREFIX}*.service"],
        runner=runner, timeout=_SYSTEMCTL_TIMEOUT_S)
    if code == 0:
        for line in (out or "").splitlines():
            parts = line.split()
            if parts and parts[0].startswith(UNIT_PREFIX):
                names.append(parts[0])
    return names


# ── status ───────────────────────────────────────────────────────────


def status(*, repo_root: Path | None = None, runner: Any = None) -> dict[str, Any]:
    """What is active — read from disk, not from a process's memory.

    This is strictly better than the counter the socket returned: it is
    derived from the coordinator file and the run records, so it stays
    correct across a dashboard restart, and it can see a run that something
    else started.
    """
    from orchestrator import queue_state
    from orchestrator.modes.coordinator import Coordinator
    from orchestrator.modes.project_registry import ProjectRegistry

    root = Path(repo_root or PATHS.workspace_root).resolve()
    try:
        active_project = ProjectRegistry().active_project_name()
    except Exception as exc:
        return {"ok": False, "error": f"could not read the active project: {exc}"}

    try:
        holder = Coordinator().read()
    except Exception as exc:
        return {"ok": False, "error": f"could not read the coordinator: {exc}"}

    runs = queue_state.unfinished_runs(
        root / "ai-queue" / "operations" / "mode_runs")
    live = [r for r in runs if not r.stranded]
    units = running_units(runner=runner)

    newest = max(live, key=lambda r: r.started_at.timestamp() if r.started_at else 0.0,
                 default=None)
    return {
        "ok": True,
        "active_project": active_project,
        "active_runs": len(live),
        # The dashboard's runbar, canvas overlay and banner key off this.
        # It is None when nothing is live — a stranded run (pid gone) is
        # reported under stranded_runs, never here, so an aborted run drops
        # off the runbar instead of counting up forever.
        "active_run": _run_summary(newest) if newest is not None else None,
        "coordinator_held_by": holder.mode if holder is not None else None,
        "units": units,
        "stranded_runs": [r.run_id for r in runs if r.stranded],
        "supervisor": "systemd" if systemd_available() else "process-group",
    }


def _run_summary(record: Any) -> dict[str, Any]:
    """The four fields a viewer needs to show a live run."""
    started = record.started_at
    return {
        "run_id": record.run_id,
        "project_name": record.project_name,
        "started_at": started.isoformat() if started is not None else None,
        "status": record.status,
    }


# ── reload ───────────────────────────────────────────────────────────


def reload_plugins() -> dict[str, Any]:
    """Re-import the local plugin pack, in *this* process.

    The socket version asked the watchdog to reload its own registry, which
    did nothing for the dashboard's. Calling it directly reloads the process
    that actually serves the pages — which is what the button was for.
    """
    try:
        from orchestrator.dashboard_api.files import _reload_plugin_pack

        result = _reload_plugin_pack()
        return {
            "ok": result.get("ok") is True,
            "imported": result.get("imported", []),
            "errors": result.get("errors", []),
        }
    except Exception as exc:
        logger.exception("plugin reload failed")
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


# ── plumbing ─────────────────────────────────────────────────────────


def _run(argv: list[str], *, runner: Any = None,
         timeout: int = _SYSTEMCTL_TIMEOUT_S) -> tuple[int, str, str]:
    """Run a command, returning ``(code, stdout, stderr)``. Never raises."""
    if runner is not None:
        return runner(argv)
    try:
        proc = subprocess.run(  # noqa: S603
            argv, capture_output=True, text=True, timeout=timeout,
            check=False, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return 124, "", f"timed out after {timeout}s: {' '.join(argv[:3])}"
    except (OSError, subprocess.SubprocessError) as exc:
        return 127, "", f"{type(exc).__name__}: {exc}"
    return proc.returncode, proc.stdout or "", proc.stderr or ""
