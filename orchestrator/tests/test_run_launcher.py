"""Guards for the daemon-free run launcher (``plans/0003``, Option E).

The defect this replaces: the watchdog's socket ``abort`` cancelled an
asyncio task, which unwinds ``await proc.communicate()`` without touching
the child, then returned ``{"ok": true, "cancelled": N}`` while the run
carried on. A run's tree is ``graph_runtime_cli → claude/codex → children``,
so that left a **paid** CLI process billing.

So the thing most worth guarding here is not "does launch work" but **"does
abort tell the truth"**. Two levels:

* unit tests with an injected runner, for the decision logic;
* one **real** systemd test that starts a transient unit with a
  ``setsid``-detached grandchild and proves the grandchild dies — the case
  chosen because it escapes process-group kills and everything weaker.

The real test skips where systemd user sessions are unavailable rather than
failing, because that is an environment fact, not a defect.
"""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import pytest

from orchestrator import run_launcher


def _runner(script):
    """Build an injected runner from ``argv -> (code, out, err)``."""
    calls = []

    def run(argv):
        calls.append(argv)
        return script(argv)

    run.calls = calls
    return run


# ── unit naming ──────────────────────────────────────────────────────


def test_unit_names_are_unique_per_launch():
    """systemd-run --unit= FAILS if the unit exists.

    A reused name would make the second launch of a project fail rather
    than start, which is a bug that only shows up on the second click.
    """
    a = run_launcher.unit_name("proj", now_ns=1)
    b = run_launcher.unit_name("proj", now_ns=2)
    assert a != b
    assert a.startswith(run_launcher.UNIT_PREFIX)


def test_unit_names_are_systemd_safe():
    name = run_launcher.unit_name("a project/with spaces & junk!", now_ns=7)
    assert " " not in name and "/" not in name and "&" not in name
    assert name.startswith(run_launcher.UNIT_PREFIX)


def test_an_empty_project_name_still_produces_a_valid_unit():
    assert run_launcher.unit_name("", now_ns=1).startswith(run_launcher.UNIT_PREFIX)


# ── launch ───────────────────────────────────────────────────────────


def test_launch_builds_a_transient_unit_with_the_trigger_env(tmp_path):
    run = _runner(lambda argv: (0, "Running as unit: x.service", ""))
    report = run_launcher.launch(
        project="p", graph_path=tmp_path / "g.json", reason="why",
        metadata={"repo_path": "/tmp/r"}, repo_root=tmp_path,
        runner=run, use_systemd=True)

    assert report["ok"] is True
    assert report["supervisor"] == "systemd"
    argv = run.calls[0]
    assert argv[0] == "systemd-run" and "--user" in argv
    assert any(a.startswith("--unit=" + run_launcher.UNIT_PREFIX) for a in argv)
    assert "--collect" in argv, "an uncollected failed unit lingers forever"
    joined = " ".join(argv)
    assert "ORCHESTRATOR_TRIGGER_EVENT=manual" in joined
    assert "ORCHESTRATOR_TRIGGER_PATH=why" in joined
    assert "repo_path" in joined, "metadata must reach the run"
    assert str(tmp_path / "g.json") == argv[-1]


def test_launch_reports_failure_instead_of_raising(tmp_path):
    run = _runner(lambda argv: (1, "", "Unit x.service already exists."))
    report = run_launcher.launch(
        project="p", graph_path=tmp_path / "g.json", repo_root=tmp_path,
        runner=run, use_systemd=True)
    assert report["ok"] is False
    assert "already exists" in report["error"]


def test_launch_without_metadata_omits_the_metadata_env(tmp_path):
    run = _runner(lambda argv: (0, "", ""))
    run_launcher.launch(project="p", graph_path=tmp_path / "g.json",
                        repo_root=tmp_path, runner=run, use_systemd=True)
    assert "ORCHESTRATOR_TRIGGER_METADATA" not in " ".join(run.calls[0])


# ── abort: the honesty guards ────────────────────────────────────────


def test_aborting_nothing_is_not_reported_as_stopping_something():
    """The precise lie the old implementation told."""
    run = _runner(lambda argv: (0, "", ""))   # list-units returns nothing
    report = run_launcher.abort(runner=run)
    assert report["ok"] is True
    assert report["stopped"] == 0
    assert report["cancelled"] == 0
    assert "nothing was running" in report["detail"]


def test_abort_stops_each_running_unit():
    def script(argv):
        if "list-units" in argv:
            return 0, ("pitlane-run-a-1.service loaded active running x\n"
                       "pitlane-run-b-2.service loaded active running y\n"), ""
        return 0, "", ""

    run = _runner(script)
    report = run_launcher.abort(runner=run)
    assert report["ok"] is True
    assert report["stopped"] == 2
    stops = [a for a in run.calls if "stop" in a]
    assert len(stops) == 2
    assert "cgroup" in report["detail"], (
        "the report should say WHY this abort is trustworthy")


def test_a_failed_stop_is_reported_as_a_failure():
    """If systemd could not stop it, we must not say we did."""
    def script(argv):
        if "list-units" in argv:
            return 0, "pitlane-run-a-1.service loaded active running x\n", ""
        return 1, "", "Failed to stop pitlane-run-a-1.service"

    report = run_launcher.abort(runner=_runner(script))
    assert report["ok"] is False
    assert report["stopped"] == 0
    assert "Failed to stop" in report["error"]


def test_abort_only_ever_matches_our_own_units():
    """A glob that caught other units would stop unrelated user services."""
    run = _runner(lambda argv: (0, "", ""))
    run_launcher.abort(runner=run)
    listing = [a for a in run.calls if "list-units" in a][0]
    assert any(arg == f"{run_launcher.UNIT_PREFIX}*.service" for arg in listing)


def test_a_named_unit_is_stopped_without_listing():
    run = _runner(lambda argv: (0, "", ""))
    report = run_launcher.abort("pitlane-run-x-1.service", runner=run)
    assert report["stopped"] == 1
    assert not any("list-units" in a for a in run.calls)


# ── fallback honesty ─────────────────────────────────────────────────


def test_the_fallback_path_admits_it_is_weaker(tmp_path, monkeypatch):
    """Without systemd, abort must NOT claim a clean kill."""
    script = tmp_path / "g.json"
    script.write_text("{}")
    monkeypatch.setattr(run_launcher, "_FALLBACK", {})

    report = run_launcher.launch(
        project="p", graph_path=script, repo_root=tmp_path, use_systemd=False)
    assert report["ok"] is True
    assert report["supervisor"] == "process-group"
    assert "best-effort" in report["detail"]

    abort_report = run_launcher.abort(runner=_runner(lambda a: (0, "", "")))
    assert abort_report.get("best_effort") is True
    assert "could survive" in abort_report["detail"], (
        "the weaker path must say so rather than implying a clean kill")


# ── the real thing ───────────────────────────────────────────────────


_SYSTEMD = run_launcher.systemd_available()


@pytest.mark.skipif(not _SYSTEMD, reason="needs a systemd --user session")
def test_stopping_a_unit_kills_a_detached_grandchild(tmp_path):
    """The whole point of Option E, proved end to end against real systemd.

    A ``setsid`` grandchild is used deliberately: it leaves the parent's
    process group and session, so a plain kill, a process-group signal, and
    the old task.cancel() all miss it. Only the cgroup catches it.

    In ai-pitlane terms that grandchild is the ``claude`` CLI — a process
    that costs money for as long as it runs.
    """
    marker = tmp_path / "survived"
    pidfile = tmp_path / "child.pid"
    unit = run_launcher.unit_name("realtest")

    # Written to a file rather than inlined: nesting setsid inside sh -c
    # inside an f-string is three layers of quoting, and the first attempt
    # wrote a literal "$" into the pidfile instead of the pid.
    inner = tmp_path / "inner.sh"
    inner.write_text(
        "#!/bin/sh\n"
        f'echo $$ > "{pidfile}"\n'
        "sleep 20\n"
        f'echo SURVIVED > "{marker}"\n')
    inner.chmod(0o755)
    outer = tmp_path / "outer.sh"
    outer.write_text(f'#!/bin/sh\nsetsid "{inner}" &\nsleep 20\n')
    outer.chmod(0o755)

    code, out, err = run_launcher._run([
        "systemd-run", "--user", "--collect", f"--unit={unit}",
        "/bin/sh", str(outer),
    ], timeout=30)
    assert code == 0, f"systemd-run failed: {err or out}"

    try:
        deadline = time.time() + 10
        while time.time() < deadline and not pidfile.exists():
            time.sleep(0.2)
        assert pidfile.exists(), "the grandchild never started"
        child_pid = int(pidfile.read_text().strip())
        assert Path(f"/proc/{child_pid}").exists(), "grandchild should be alive"

        report = run_launcher.abort(unit)
        assert report["ok"] is True, report
        assert report["stopped"] == 1

        deadline = time.time() + 10
        while time.time() < deadline and Path(f"/proc/{child_pid}").exists():
            time.sleep(0.2)
        assert not Path(f"/proc/{child_pid}").exists(), (
            f"grandchild {child_pid} survived the abort — this is exactly the "
            "bug that made the old abort a lie")
        time.sleep(1.0)
        assert not marker.exists(), "the grandchild ran to completion anyway"
    finally:
        subprocess.run(["systemctl", "--user", "stop", unit],
                       capture_output=True, check=False, timeout=20)


@pytest.mark.skipif(not _SYSTEMD, reason="needs a systemd --user session")
def test_a_launched_unit_appears_in_running_units_and_then_stops(tmp_path):
    """launch → visible in status → abort → gone. The operator's whole loop."""
    unit = run_launcher.unit_name("visibility")
    code, out, err = run_launcher._run([
        "systemd-run", "--user", "--collect", f"--unit={unit}",
        "/bin/sh", "-c", "sleep 20"], timeout=30)
    assert code == 0, err or out
    try:
        deadline = time.time() + 10
        while time.time() < deadline and unit not in " ".join(run_launcher.running_units()):
            time.sleep(0.3)
        assert any(u.startswith(unit) for u in run_launcher.running_units()), (
            "a launched run must show up in status, or the operator is blind")

        run_launcher.abort(unit)
        deadline = time.time() + 10
        while time.time() < deadline and any(
                u.startswith(unit) for u in run_launcher.running_units()):
            time.sleep(0.3)
        assert not any(u.startswith(unit) for u in run_launcher.running_units())
    finally:
        subprocess.run(["systemctl", "--user", "stop", unit],
                       capture_output=True, check=False, timeout=20)


# ── status ───────────────────────────────────────────────────────────


def test_status_reads_from_disk_not_from_memory(tmp_path, monkeypatch):
    """The reason status is better than the counter it replaces.

    Derived from the run records, so it is right after a restart and can see
    runs this process did not start.
    """
    import json

    from orchestrator import queue_state

    runs = tmp_path / "ai-queue" / "operations" / "mode_runs"
    live = runs / f"graph-x-p{os.getpid()}"
    live.mkdir(parents=True)
    (live / "state.json").write_text(json.dumps({
        "run_id": f"graph-x-p{os.getpid()}", "status": "running",
        "started_at": queue_state.now_utc().isoformat(), "finished_at": None}))
    dead = runs / "graph-y-p4000000"
    dead.mkdir(parents=True)
    (dead / "state.json").write_text(json.dumps({
        "run_id": "graph-y-p4000000", "status": "running",
        "started_at": queue_state.now_utc().isoformat(), "finished_at": None}))

    from types import SimpleNamespace
    import orchestrator.modes.project_registry as reg_mod
    import orchestrator.modes.coordinator as coord_mod
    monkeypatch.setattr(reg_mod, "ProjectRegistry",
                        lambda *a, **k: SimpleNamespace(
                            active_project_name=lambda: "default"))
    monkeypatch.setattr(coord_mod, "Coordinator",
                        lambda *a, **k: SimpleNamespace(read=lambda: None))

    report = run_launcher.status(repo_root=tmp_path,
                                 runner=_runner(lambda a: (0, "", "")))
    assert report["ok"] is True
    assert report["active_project"] == "default"
    assert report["active_runs"] == 1, "only the live run counts"
    assert report["stranded_runs"] == ["graph-y-p4000000"], (
        "a dead run must be surfaced, not counted as active")


def test_systemd_availability_needs_more_than_the_binary(monkeypatch):
    """systemd-run on PATH is not proof of a reachable user manager."""
    monkeypatch.setattr(run_launcher.shutil, "which", lambda _n: None)
    assert run_launcher.systemd_available() is False
