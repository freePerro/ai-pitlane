"""Guards for the one-shot drain and the stall-detector node.

The defect these exist for is the one on disk when they were written: a run
interrupted by a reboot stays ``status=running`` forever, its work-order
stays ``in_progress``, and because ``in_progress`` is not ``pending`` the
queue never offers it again. See ``plans/0002-what-starts-and-finishes-work.md``.

Two things here are load-bearing and are tested as such, because getting
either wrong costs real money or real work:

* **Nothing on a timer may requeue a work-order.** Re-running a slice spends
  a paid agent call. ``--reap`` marks the *run* failed and must leave the
  work-order exactly as it found it.
* **Liveness must be proved, not assumed.** A long run is not a dead run.
  The reboot and PID-reuse guards are tested against real processes.
"""
from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

from orchestrator import drain, queue_state
from orchestrator.agents.plugins.primitive_stall_check import diagnose


# ── fakes ────────────────────────────────────────────────────────────


class _Registry:
    def __init__(self, name="p"):
        self._name = name

    def active_project_name(self):
        return self._name


class _Lock:
    """Stands in for ActiveMode."""

    def __init__(self, pid, started_at, mode="graph", run_id="r1"):
        self.pid, self.started_at = pid, started_at
        self.mode, self.run_id = mode, run_id


class _Coordinator:
    def __init__(self, holder=None):
        self._holder = holder

    def read(self):
        return self._holder


def _graph_file(repo_root: Path, queue_dir: Path, name="p") -> Path:
    projects = repo_root / "ai-queue" / "operations" / "projects"
    projects.mkdir(parents=True, exist_ok=True)
    path = projects / f"{name}.graph.json"
    path.write_text(json.dumps({
        "schema_version": 1,
        "project": {
            "name": name, "display_name": name,
            "defaults": {"work_orders_dir": str(queue_dir)},
        },
        "budget": {"daily_usd_cap": 1.0, "mode": "hard", "enforcers": []},
        "nodes": [{"id": "sup", "role": "supervisor",
                   "kind": "deterministic_python", "config": {},
                   "ui": {"position": {"x": 0, "y": 0}}}],
        "edges": [],
        # A graph with no triggers fails validation, so this is not optional
        # decoration — without it the survey reports "the graph did not load"
        # and every drain test below asserts against a broken fixture.
        "triggers": [{"event": "manual", "path": None, "schedule": None,
                      "metadata": {}}],
    }), encoding="utf-8")
    return path


def _work_order(queue_dir: Path, name: str, status: str, slice_id=None) -> Path:
    queue_dir.mkdir(parents=True, exist_ok=True)
    path = queue_dir / name
    path.write_text(
        f"---\nslice_id: {slice_id or path.stem}\nstatus: {status}\n"
        f"priority: 10\ndepends_on: []\n---\n\n# {name}\n\n## Goal\n\nx\n",
        encoding="utf-8")
    return path


def _run_dir(repo_root: Path, run_id: str, *, status="running",
             started_at=None, finished=False) -> Path:
    d = repo_root / "ai-queue" / "operations" / "mode_runs" / run_id
    d.mkdir(parents=True, exist_ok=True)
    state = {
        "run_id": run_id, "project_name": "p", "status": status,
        "started_at": (started_at or queue_state.now_utc()).isoformat(),
        "finished_at": queue_state.now_utc().isoformat() if finished else None,
    }
    (d / "state.json").write_text(json.dumps(state), encoding="utf-8")
    return d


# ── liveness, against real processes ─────────────────────────────────


def test_a_live_process_is_reported_alive():
    import os
    assert queue_state.process_alive(os.getpid(), queue_state.now_utc()) is True


def test_a_missing_pid_is_reported_dead():
    assert queue_state.process_alive(4_000_000, queue_state.now_utc()) is False


def test_a_run_that_predates_the_last_boot_is_dead_whatever_the_pid_says():
    """The reboot case — the one that actually happened on this machine.

    The PID belongs to a live process (this test's own), so a check that
    only asked "does /proc/<pid> exist?" would call the run alive.
    """
    import os
    boot = queue_state.boot_time()
    assert boot is not None, "this test needs procfs"
    assert queue_state.process_alive(os.getpid(), boot - timedelta(hours=1)) is False


def test_the_reboot_guard_catches_what_the_start_time_check_can_miss(monkeypatch):
    """Isolates the boot-time check, which the test above does *not*.

    Proved by injection: deleting the boot-time branch left every other test
    in this file green, because the start-time comparison happens to cover
    the same case — whenever its arithmetic is exact. That arithmetic goes
    through ``/proc`` clock ticks and ``SC_CLK_TCK`` and can land either
    side by a second.

    So this test simulates exactly that near-miss: a start time computed as
    marginally *before* the run's own timestamp, which would make the
    start-time check conclude "still ours". The run predates the last boot,
    so it is dead regardless, and only the boot guard can say so.
    """
    import os
    boot = queue_state.boot_time()
    assert boot is not None, "this test needs procfs"
    started = boot - timedelta(hours=1)
    monkeypatch.setattr(queue_state, "_process_start_time",
                        lambda pid: started - timedelta(seconds=1))
    assert queue_state.process_alive(os.getpid(), started) is False, (
        "a run from before the last boot must be dead even when the "
        "start-time comparison says otherwise")


def test_a_recycled_pid_is_not_mistaken_for_the_original_run():
    """PID reuse. plans/0002: 'PID plus start-time, not PID alone'."""
    import os
    started = queue_state._process_start_time(os.getpid())
    assert started is not None
    # The run claims to have begun before the process at this PID existed,
    # so the process is somebody else's.
    assert queue_state.process_alive(os.getpid(), started - timedelta(minutes=5)) is False


def test_liveness_is_not_claimed_when_it_cannot_be_checked():
    assert queue_state.process_alive(None, queue_state.now_utc()) is True
    assert queue_state.process_alive(0, queue_state.now_utc()) is True


def test_the_pid_is_recovered_from_the_run_id():
    assert queue_state.pid_from_run_id(
        "graph-20260826T014632686063Z-p3162458") == 3162458
    assert queue_state.pid_from_run_id("graph-nope") is None


# ── the survey ───────────────────────────────────────────────────────


def test_a_run_with_no_finished_at_is_reported_unfinished(tmp_path):
    _run_dir(tmp_path, "graph-x-p4000000")
    _run_dir(tmp_path, "graph-y-p4000001", status="complete", finished=True)
    runs = queue_state.unfinished_runs(
        tmp_path / "ai-queue" / "operations" / "mode_runs")
    assert [r.run_id for r in runs] == ["graph-x-p4000000"]
    assert runs[0].stranded is True


def test_the_survey_finds_the_eligible_work_order(tmp_path):
    queue = tmp_path / "wo"
    _graph_file(tmp_path, queue)
    _work_order(queue, "wo-001-a.md", "pending")
    survey = queue_state.survey(
        repo_root=tmp_path, registry=_Registry(), coordinator=_Coordinator())
    assert survey.problems == []
    assert survey.eligible is not None
    assert survey.eligible.slice_id == "wo-001-a"


def test_a_missing_graph_is_a_problem_not_a_crash(tmp_path):
    survey = queue_state.survey(
        repo_root=tmp_path, registry=_Registry(), coordinator=_Coordinator())
    assert survey.problems
    assert "graph" in survey.problems[0]


# ── drain: exit codes ────────────────────────────────────────────────


def _drain(tmp_path, **kwargs):
    return drain.drain_once(
        repo_root=tmp_path,
        registry=kwargs.pop("registry", _Registry()),
        coordinator=kwargs.pop("coordinator", _Coordinator()),
        **kwargs)


def test_an_empty_queue_exits_zero(tmp_path):
    """A timer firing every minute must not log a failure a minute."""
    queue = tmp_path / "wo"
    _graph_file(tmp_path, queue)
    queue.mkdir()
    report = _drain(tmp_path)
    assert report["exit"] == drain.EXIT_OK
    assert report["action"] == "idle"


def test_a_held_lock_exits_zero_and_runs_nothing(tmp_path):
    """A 20-minute agent run must not produce 20 failed timer firings."""
    import os
    queue = tmp_path / "wo"
    _graph_file(tmp_path, queue)
    _work_order(queue, "wo-001-a.md", "pending")
    ran = []
    report = _drain(tmp_path,
                    coordinator=_Coordinator(_Lock(os.getpid(), queue_state.now_utc())),
                    runner=lambda argv: ran.append(argv) or 0)
    assert report["exit"] == drain.EXIT_OK
    assert report["action"] == "lock_held"
    assert ran == [], "a held lock must not start a second run"


def test_a_lock_held_by_a_dead_process_is_reported_not_ignored(tmp_path):
    """A stale lock blocks every future drain and looks like an empty queue."""
    queue = tmp_path / "wo"
    _graph_file(tmp_path, queue)
    _work_order(queue, "wo-001-a.md", "pending")
    report = _drain(tmp_path,
                    coordinator=_Coordinator(_Lock(4_000_000, queue_state.now_utc())))
    assert report["exit"] == drain.EXIT_CANNOT_PROCEED
    assert report["action"] == "lock_stale"


def test_a_broken_project_exits_one(tmp_path):
    report = _drain(tmp_path)
    assert report["exit"] == drain.EXIT_CANNOT_PROCEED


def test_a_failed_run_exits_two(tmp_path):
    queue = tmp_path / "wo"
    _graph_file(tmp_path, queue)
    _work_order(queue, "wo-001-a.md", "pending")
    report = _drain(tmp_path, runner=lambda argv: 1)
    assert report["exit"] == drain.EXIT_RUN_FAILED
    assert report["action"] == "ran_failed"


def test_a_successful_run_exits_zero_and_names_the_slice(tmp_path):
    queue = tmp_path / "wo"
    graph = _graph_file(tmp_path, queue)
    _work_order(queue, "wo-001-a.md", "pending")
    seen = []
    report = _drain(tmp_path, runner=lambda argv: seen.append(argv) or 0)
    assert report["exit"] == drain.EXIT_OK
    assert report["slice_id"] == "wo-001-a"
    assert seen == [[str(graph)]], "drain must run the active project's graph"


def test_a_dry_run_starts_nothing(tmp_path):
    queue = tmp_path / "wo"
    _graph_file(tmp_path, queue)
    _work_order(queue, "wo-001-a.md", "pending")
    ran = []
    report = _drain(tmp_path, dry_run=True,
                    runner=lambda argv: ran.append(argv) or 0)
    assert report["action"] == "would_run"
    assert ran == []


# ── drain: the money guard ───────────────────────────────────────────


def test_reap_marks_the_run_failed(tmp_path):
    queue = tmp_path / "wo"
    _graph_file(tmp_path, queue)
    queue.mkdir()
    run = _run_dir(tmp_path, "graph-x-p4000000")
    report = _drain(tmp_path, reap=True)
    assert "graph-x-p4000000" in report["reaped"]
    state = json.loads((run / "state.json").read_text())
    assert state["status"] == "failed"
    assert state["finished_at"], "a reaped run must stop looking in-flight"


def test_reap_never_requeues_a_work_order(tmp_path):
    """The money guard.

    Putting a slice back to ``pending`` re-runs a paid agent call. Nothing
    that fires on a timer may decide that, so ``--reap`` must leave every
    work-order byte-for-byte as it found it — including the one orphaned by
    the run it is reaping.
    """
    queue = tmp_path / "wo"
    _graph_file(tmp_path, queue)
    orphan = _work_order(queue, "wo-001-a.md", "in_progress")
    before = orphan.read_bytes()
    _run_dir(tmp_path, "graph-x-p4000000")

    report = _drain(tmp_path, reap=True)

    assert report["reaped"], "the run should have been reaped"
    assert orphan.read_bytes() == before, (
        "reap rewrote a work-order; that re-runs paid work and is a human's call")


def test_drain_reports_a_stranded_run_even_when_it_reaps_nothing(tmp_path):
    queue = tmp_path / "wo"
    _graph_file(tmp_path, queue)
    queue.mkdir()
    _run_dir(tmp_path, "graph-x-p4000000")
    report = _drain(tmp_path)
    assert report["stranded"] == ["graph-x-p4000000"]
    assert report["reaped"] == []
    assert any("process is gone" in n for n in report["notes"])


# ── the stall node's diagnosis ───────────────────────────────────────


def _survey(tmp_path, **kw):
    return queue_state.survey(
        repo_root=tmp_path,
        registry=kw.pop("registry", _Registry()),
        coordinator=kw.pop("coordinator", _Coordinator()),
        **kw)


def test_a_healthy_queue_produces_no_reasons(tmp_path):
    queue = tmp_path / "wo"
    _graph_file(tmp_path, queue)
    _work_order(queue, "wo-001-a.md", "pending")
    reasons = diagnose(_survey(tmp_path), stale_after_s=3600)
    assert reasons == [], "fresh pending work is a queue, not a stall"


def test_an_orphaned_work_order_is_explained_by_its_dead_run(tmp_path):
    """The exact situation on disk when this was written."""
    queue = tmp_path / "wo"
    _graph_file(tmp_path, queue)
    order = _work_order(queue, "issue-2-x.md", "in_progress")
    import os
    old = queue_state.now_utc() - timedelta(hours=3)
    os.utime(order, (old.timestamp(), old.timestamp()))
    _run_dir(tmp_path, "graph-x-p4000000")

    reasons = diagnose(_survey(tmp_path), stale_after_s=3600)
    whats = " ".join(r["what"] for r in reasons)
    whys = " ".join(r["why"] for r in reasons)
    assert "graph-x-p4000000" in whats
    assert "issue-2-x.md" in whats
    assert "never offer it again" in whys, (
        "the report must explain WHY in_progress is a trap, not just that it is old")
    assert any("human" in r["remedy"] for r in reasons)


def test_a_long_run_that_is_still_alive_is_not_called_a_stall(tmp_path):
    """A slow agent is not a dead one. This is the false-positive guard."""
    import os
    queue = tmp_path / "wo"
    _graph_file(tmp_path, queue)
    order = _work_order(queue, "wo-001-a.md", "in_progress")
    old = queue_state.now_utc() - timedelta(hours=5)
    os.utime(order, (old.timestamp(), old.timestamp()))
    # A run whose pid is this very process: provably alive.
    _run_dir(tmp_path, f"graph-x-p{os.getpid()}")

    reasons = diagnose(_survey(tmp_path), stale_after_s=3600)
    assert reasons == [], "a live run must never be reported as stalled"


def test_a_stale_lock_is_reported_as_blocking_everything(tmp_path):
    queue = tmp_path / "wo"
    _graph_file(tmp_path, queue)
    queue.mkdir()
    survey = _survey(tmp_path,
                     coordinator=_Coordinator(_Lock(4_000_000, queue_state.now_utc())))
    reasons = diagnose(survey, stale_after_s=3600)
    assert any("coordinator lock" in r["what"] for r in reasons)
    assert any("--reap" in r["remedy"] for r in reasons)


def test_waiting_work_with_an_inactive_timer_names_the_timer(tmp_path):
    import os
    queue = tmp_path / "wo"
    _graph_file(tmp_path, queue)
    order = _work_order(queue, "wo-001-a.md", "pending")
    old = queue_state.now_utc() - timedelta(hours=4)
    os.utime(order, (old.timestamp(), old.timestamp()))

    reasons = diagnose(
        _survey(tmp_path), stale_after_s=3600,
        timer_state={"unit": "ai-pitlane-drain.timer", "active": False,
                     "detail": "inactive"})
    assert any("ai-pitlane-drain.timer" in r["why"] for r in reasons)
    assert any("systemctl --user start" in r["remedy"] for r in reasons)


def test_waiting_work_with_an_active_timer_points_at_the_journal(tmp_path):
    """If the timer IS firing and work still waits, drain is failing."""
    import os
    queue = tmp_path / "wo"
    _graph_file(tmp_path, queue)
    order = _work_order(queue, "wo-001-a.md", "pending")
    old = queue_state.now_utc() - timedelta(hours=4)
    os.utime(order, (old.timestamp(), old.timestamp()))

    reasons = diagnose(
        _survey(tmp_path), stale_after_s=3600,
        timer_state={"unit": "ai-pitlane-drain.timer", "active": True,
                     "detail": "active"})
    assert any("firing and failing" in r["why"] for r in reasons)
    assert any("journalctl" in r["remedy"] for r in reasons)


def test_pending_work_behind_a_live_run_is_not_a_stall(tmp_path):
    import os
    queue = tmp_path / "wo"
    _graph_file(tmp_path, queue)
    order = _work_order(queue, "wo-001-a.md", "pending")
    old = queue_state.now_utc() - timedelta(hours=4)
    os.utime(order, (old.timestamp(), old.timestamp()))
    _run_dir(tmp_path, f"graph-x-p{os.getpid()}")

    reasons = diagnose(_survey(tmp_path), stale_after_s=3600,
                       timer_state={"unit": "u", "active": False, "detail": "x"})
    assert reasons == [], "a queue behind working work is a queue, not a stall"


def test_the_node_registers_and_reports_a_clean_survey():
    from orchestrator.agents import _REGISTRY, _builtin_registry  # noqa: F401
    assert ("primitive", "stall_check") in _REGISTRY


# ── --require-opt-in: the timer is not the human ─────────────────────


def _graph_file_with_reconcile(repo_root: Path, queue_dir: Path, name="p") -> Path:
    path = _graph_file(repo_root, queue_dir, name)
    data = json.loads(path.read_text())
    data["triggers"].append({"event": "reconcile", "path": None,
                             "schedule": None, "metadata": {}})
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_the_timer_does_not_drain_a_graph_that_never_asked(tmp_path):
    """The money guard for unattended firing.

    Installing the drain timer is a one-time, machine-wide act. The ACTIVE
    PROJECT changes underneath it, and a project becoming active is not
    consent to have its queue run unattended. Without this gate, switching
    projects would silently enrol the new one in paid dispatch.
    """
    queue = tmp_path / "wo"
    _graph_file(tmp_path, queue)           # no reconcile trigger
    _work_order(queue, "wo-001-a.md", "pending")
    ran = []
    report = _drain(tmp_path, require_opt_in=True,
                    runner=lambda argv: ran.append(argv) or 0)
    assert report["action"] == "not_opted_in"
    assert ran == [], "an unattended firing ran a graph that never opted in"
    assert report["exit"] == drain.EXIT_OK, (
        "a correctly-behaving timer must not log a failure every minute")


def test_the_timer_does_drain_a_graph_that_asked(tmp_path):
    queue = tmp_path / "wo"
    _graph_file_with_reconcile(tmp_path, queue)
    _work_order(queue, "wo-001-a.md", "pending")
    ran = []
    report = _drain(tmp_path, require_opt_in=True,
                    runner=lambda argv: ran.append(argv) or 0)
    assert report["action"] == "ran"
    assert len(ran) == 1


def test_a_human_typing_drain_is_not_blocked_by_the_opt_in(tmp_path):
    """Typing the command IS the consent. No declaration required."""
    queue = tmp_path / "wo"
    _graph_file(tmp_path, queue)           # no reconcile trigger
    _work_order(queue, "wo-001-a.md", "pending")
    ran = []
    report = _drain(tmp_path, runner=lambda argv: ran.append(argv) or 0)
    assert report["action"] == "ran"
    assert len(ran) == 1


def test_the_survey_records_whether_the_graph_opted_in(tmp_path):
    queue = tmp_path / "wo"
    _graph_file(tmp_path, queue)
    queue.mkdir(exist_ok=True)
    assert queue_state.survey(
        repo_root=tmp_path, registry=_Registry(),
        coordinator=_Coordinator()).reconcile_opt_in is False

    other = tmp_path / "b"
    q2 = other / "wo"
    _graph_file_with_reconcile(other, q2)
    q2.mkdir(parents=True, exist_ok=True)
    assert queue_state.survey(
        repo_root=other, registry=_Registry(),
        coordinator=_Coordinator()).reconcile_opt_in is True


# ── a question left unanswered is reported, not forgotten (docs/0014) ─


def test_a_work_order_waiting_on_a_decision_is_reported_once_stale(tmp_path):
    """needs_decision is not in_progress: nobody is working on it, and the
    queue will not offer it. Without this it rots exactly as the eight-week
    'blocked' agents did."""
    import os
    queue = tmp_path / "wo"
    _graph_file(tmp_path, queue)
    order = _work_order(queue, "issue-9-round.md", "needs_decision")
    old = queue_state.now_utc() - timedelta(hours=30)
    os.utime(order, (old.timestamp(), old.timestamp()))

    reasons = diagnose(_survey(tmp_path), stale_after_s=3600)
    assert len(reasons) == 1, reasons
    assert "issue-9-round.md" in reasons[0]["what"]
    assert "waiting on a decision" in reasons[0]["what"]
    assert "Work queue" in reasons[0]["remedy"]


def test_a_fresh_question_is_not_a_stall(tmp_path):
    queue = tmp_path / "wo"
    _graph_file(tmp_path, queue)
    _work_order(queue, "issue-9-round.md", "needs_decision")
    assert diagnose(_survey(tmp_path), stale_after_s=3600) == []
