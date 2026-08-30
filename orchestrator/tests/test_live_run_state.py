"""Live run state — what a viewer can know about a run while it is running.

Three things had to be true for the dashboard's "nodes light up live" to
mean anything, and until 2026-08-28 none of them were:

1. The runtime writes the node that is executing *before* it executes it
   (``NodeOutput.started_at``), so ``state.json`` is not blank between nodes.
2. ``/api/runs/<id>/nodes`` reads that shape correctly — and stops calling a
   plugin that returned ``None`` "running" forever.
3. ``/api/graph/watchdog-status`` names the live run, keyed on the pid being
   alive, so the page has one source of truth that an aborted run drops off.

Every test here was proved red against the previous commit before it went
green — see the commit message for the run.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from orchestrator.agents import register
from orchestrator.agents.protocols import (
    FindingsReport,
    Reviewer,
    Scanner,
    Verdict,
)
from orchestrator.graph_schema import (
    BudgetSpec,
    Edge,
    Node,
    ProjectGraph,
    ProjectSpec,
    TriggerSpec,
)
from orchestrator.modes.graph_runtime import GraphRuntime


def _viewer() -> str:
    from orchestrator.paths import PATHS
    return (Path(PATHS.package_root) / "dashboard_api" / "templates"
            / "graph_viewer.html").read_text(encoding="utf-8")


def _between(text: str, start: str, end: str) -> str:
    a = text.index(start)
    return text[a:text.index(end, a)]


# ── 1. the runtime names the node in flight ──────────────────────────


def test_state_json_names_the_node_in_flight(tmp_path, monkeypatch):
    """While a plugin runs, state.json already carries its node with
    ``started_at`` set and nothing else; when it returns, ``finished_at``.

    The probe scanner reads its own run's state.json from *inside* ``scan``
    — that is the only vantage point from which "in flight" is observable.
    Red proof: remove ``_mark_in_flight`` from ``_execute_one``.
    """
    from orchestrator.agents import _REGISTRY, KINDS_BY_ROLE
    from orchestrator.dashboard_api import run_monitor as rm

    seen: dict = {}
    holder: dict = {}

    @register("scanner", "inflight_probe_scanner")
    class Probe(Scanner):
        def scan(self, scope):
            seen["mid"] = json.loads(holder["state"].read_text(encoding="utf-8"))
            return FindingsReport(findings=[], scanner_kind="inflight_probe_scanner",
                                  scope_description="probe", pass_counts={})

    @register("reviewer", "inflight_probe_reviewer")
    class Rev(Reviewer):
        def review(self, head_sha, task_md_path, scan_results=None):
            return Verdict(verdict="accept", reason="ok")

    try:
        graph = ProjectGraph(
            schema_version=1, project=ProjectSpec(name="test"), budget=BudgetSpec(),
            nodes=[Node(id="scan_1", role="scanner", kind="inflight_probe_scanner"),
                   Node(id="rev_1", role="reviewer", kind="inflight_probe_reviewer")],
            edges=[Edge(from_id="scan_1", to_id="rev_1")],
            triggers=[TriggerSpec(event="manual")],
        )
        runtime = GraphRuntime(graph, mode_runs_dir=tmp_path)
        holder["state"] = tmp_path / runtime.run_id / "state.json"
        # What the dashboard would have said at that same moment.
        monkeypatch.setattr(rm, "_MODE_RUNS_DIR", tmp_path)
        original_scan = Probe.scan

        def scan_and_ask_the_api(self, scope):
            out = original_scan(self, scope)
            _, _, body = rm.get_run_nodes(runtime.run_id)
            seen["api_mid"] = json.loads(body.decode())
            return out
        Probe.scan = scan_and_ask_the_api
        run = runtime.execute()
    finally:
        for role, kind in (("scanner", "inflight_probe_scanner"),
                           ("reviewer", "inflight_probe_reviewer")):
            _REGISTRY.pop((role, kind), None)
            KINDS_BY_ROLE.get(role, set()).discard(kind)

    assert run.status == "complete"
    mid = seen["mid"]
    assert mid["status"] == "running" and mid["finished_at"] is None
    entry = mid["outputs"]["scan_1"]
    assert entry["started_at"], "in-flight node must be timestamped"
    assert entry["finished_at"] is None
    assert entry["output"] is None and entry["error"] is None
    assert "rev_1" not in mid["outputs"], "a node not yet reached is absent"

    api = seen["api_mid"]
    assert api["finished"] is False
    assert api["nodes"]["scan_1"]["status"] == "running"

    final = json.loads(holder["state"].read_text(encoding="utf-8"))
    for node_id in ("scan_1", "rev_1"):
        assert final["outputs"][node_id]["started_at"]
        assert final["outputs"][node_id]["finished_at"]
    assert final["outputs"]["scan_1"]["started_at"] == entry["started_at"], (
        "the placeholder's started_at survives into the real output")
    _, _, body = rm.get_run_nodes(runtime.run_id)
    done = json.loads(body.decode())
    assert done["finished"] is True
    assert {done["nodes"][n]["status"] for n in ("scan_1", "rev_1")} == {"complete"}


# ── 3. status() names the live run ───────────────────────────────────


def _stub_registry_and_coordinator(monkeypatch):
    from types import SimpleNamespace
    import orchestrator.modes.project_registry as reg_mod
    import orchestrator.modes.coordinator as coord_mod
    monkeypatch.setattr(reg_mod, "ProjectRegistry",
                        lambda *a, **k: SimpleNamespace(
                            active_project_name=lambda: "default"))
    monkeypatch.setattr(coord_mod, "Coordinator",
                        lambda *a, **k: SimpleNamespace(read=lambda: None))


def _write_unfinished_run(root: Path, run_id: str, *, status: str = "running") -> None:
    from orchestrator import queue_state
    d = root / "ai-queue" / "operations" / "mode_runs" / run_id
    d.mkdir(parents=True)
    (d / "state.json").write_text(json.dumps({
        "run_id": run_id, "project_name": "demo", "status": status,
        "started_at": queue_state.now_utc().isoformat(), "finished_at": None,
        "outputs": {}}))


def _real_status(tmp_path, monkeypatch) -> dict:
    from orchestrator import run_launcher
    _stub_registry_and_coordinator(monkeypatch)
    return run_launcher.status(repo_root=tmp_path, runner=lambda argv: (0, "", ""))


def test_status_names_the_live_run_and_not_the_dead_one(tmp_path, monkeypatch):
    """``active_run`` is the run whose pid is alive; a stranded run is listed
    under ``stranded_runs`` and never here — so Abort makes it disappear
    instead of counting up forever. Red proof: drop ``active_run`` from
    ``run_launcher.status``."""
    live_id = f"graph-x-p{os.getpid()}"
    _write_unfinished_run(tmp_path, live_id, status="paused")
    _write_unfinished_run(tmp_path, "graph-y-p4000000")

    report = _real_status(tmp_path, monkeypatch)
    assert report["ok"] is True
    assert report["active_run"] == {
        "run_id": live_id, "project_name": "demo",
        "started_at": report["active_run"]["started_at"], "status": "paused",
    }
    assert report["active_run"]["started_at"], "started_at is what the runbar counts from"
    assert report["stranded_runs"] == ["graph-y-p4000000"]


def test_status_active_run_is_null_when_nothing_is_alive(tmp_path, monkeypatch):
    _write_unfinished_run(tmp_path, "graph-y-p4000000")
    report = _real_status(tmp_path, monkeypatch)
    assert report["active_runs"] == 0
    assert report["active_run"] is None


# ── the page reads what the backend sends — parsed, not hand-typed ───


def test_the_viewer_reads_only_keys_status_actually_sends(tmp_path, monkeypatch):
    """Every ``data.<key>`` the viewer reads off watchdog-status, and every
    ``run.<key>`` it reads off ``active_run``, must exist in a payload built
    by the real ``run_launcher.status`` — not a MagicMock with a hand-typed
    key list. The previous version of this guard (in
    test_dashboard_api_launch) asserted a list that omitted the one key the
    page actually depended on, and passed for months while the runbar said
    idle during every run."""
    viewer = _viewer()
    load_body = _between(viewer, "async function loadWatchdogStatus()",
                         "async function doLaunch()")
    tick_body = _between(viewer, "async function tick()", "// Kick off")
    runbar_body = _between(viewer, "function renderRunbar()", "rb.innerHTML = ''")
    banner_body = _between(viewer, "function showBanner(", "function hideBanner()")

    top_level = set(re.findall(r"\bdata\.([a-z_]+)", load_body))
    top_level |= set(re.findall(r"\bwsRes\.([a-z_]+)", tick_body))
    run_level = set(re.findall(r"\brun\.([a-z_]+)", runbar_body))
    run_level |= set(re.findall(r"\brun\.([a-z_]+)", banner_body))
    run_level |= set(re.findall(r"\bactive\.([a-z_]+)", tick_body))
    assert "active_run" in top_level, "the page no longer keys off active_run?"
    assert run_level, "the page reads nothing off the live run?"

    _write_unfinished_run(tmp_path, f"graph-x-p{os.getpid()}")
    payload = _real_status(tmp_path, monkeypatch)

    missing = top_level - set(payload)
    assert not missing, f"the viewer reads {sorted(missing)} but status() never sends them"
    missing_run = run_level - set(payload["active_run"])
    assert not missing_run, (
        f"the viewer reads {sorted(missing_run)} off active_run but it carries "
        f"{sorted(payload['active_run'])}")


# ── the page: what it does with the data ─────────────────────────────


def test_the_banner_iterates_nodes_as_the_object_the_api_returns():
    """``/api/runs/<id>/nodes`` returns ``nodes`` keyed by id. Iterating it
    with for-of throws ``nodes is not iterable`` — swallowed by the
    best-effort catch, so the banner never named a node and nothing pulsed.
    Red proof: restore ``for (const n of nodes)``."""
    tick = _between(_viewer(), "async function tick()", "// Kick off")
    assert "Object.entries(nodesRes.nodes" in tick
    assert "for (const n of nodes)" not in tick
    assert "n.node_id" not in tick
    # And it asks the endpoint that checks the pid, not the one that reads
    # `status` verbatim off a file a killed process never rewrites.
    assert "/api/graph/watchdog-status" in tick
    assert "/api/runs?limit" not in tick


def test_the_inspector_home_feeds_are_on_the_poll_tick():
    """Work queue and graph history change under a run without the graph
    changing, so they cannot ride the graph-saved refresh. Red proof: take
    ``loadWorkQueue()`` out of the 3s interval."""
    mounted = _between(_viewer(), "onMounted(async () => {", "watchEffect(() => { renderRunbar() })")
    ticks = re.findall(r"setInterval\(\(\) => \{([^}]*)\}, 3000\)", mounted, re.S)
    assert ticks, "no 3s tick"
    on_tick = " ".join(ticks)
    for fn in ("loadWatchdogStatus()", "loadRecentRuns()", "loadWorkQueue()", "loadSnapshots()"):
        assert fn in on_tick, f"{fn} is not polled"
    load_ws = _between(_viewer(), "async function loadWatchdogStatus()", "async function doLaunch()")
    assert "activeProject.value = data.active_project" in load_ws, (
        "the active-project badge is refreshed from the same payload")


def test_a_running_node_shows_elapsed_time_not_a_zero_duration():
    """The in-flight placeholder carries duration 0.0; rendering it as
    "[running · 0.00s]" told the operator the node took no time. Both the
    canvas label and the node card show seconds elapsed since started_at.
    Red proof: revert the canvas label to the duration-only expression."""
    viewer = _viewer()
    canvas = _between(viewer, "const nodesForFlow = computed(", "const edgesForFlow = computed(")
    assert "s.status === 'running'" in canvas
    assert "elapsedSeconds(s.started_at)" in canvas
    card = _between(viewer, "function renderRunStatusCard(n)", "function renderDecisionForm(")
    assert "elapsedSeconds(s.started_at)" in card


def test_the_runbar_shows_paused_as_live_not_idle():
    runbar = _between(_viewer(), "function renderRunbar()", "rb.innerHTML = ''")
    assert "run.status === 'paused'" in runbar
    assert "header .runbar .dot.paused" in _viewer()


def test_a_background_graph_refresh_keeps_the_operators_work():
    """SSE / fingerprint reloads pass ``background: true``; on that path the
    dirty project form, the work-queue message and the zoom are kept. Red
    proof: drop the ``background`` flag from refreshGraphIfChanged."""
    viewer = _viewer()
    refresh = _between(viewer, "async function refreshGraphIfChanged()", "async function loadGraph(")
    assert "background: true" in refresh
    load = _between(viewer, "async function loadGraph(", "function projectBufIsDirty(")
    assert "if (!background) setTimeout(() => { try { fitView() }" in load
    assert "if (!background) workQueueStatus.value = null" in load
    assert "if (!(background && projectBufIsDirty(previousRaw)))" in load


def test_a_failed_watchdog_check_reaches_the_runbar_as_its_issues_not_its_body():
    """/api/watchdog/check answers 500 with the diagnosis as the body. The
    page used to fetch it through fetchJSON, which throws on the status
    with the whole body as the message, so the runbar read
    "idle · 500 /api/watchdog/check: {"ok": false, "issues": [...], "systemd":
    {...}, "socket": {...}, "processes": {...}}" — every 3 s. Red proof:
    put the fetchJSON call back."""
    viewer = _viewer()
    load_ws = _between(viewer, "async function loadWatchdogStatus()", "async function doLaunch()")
    assert "fetchJSON('/api/watchdog/check')" not in load_ws
    assert "await fetch('/api/watchdog/check')" in load_ws
    assert "Array.isArray(diag.issues)" in load_ws
    runbar = _between(viewer, "function renderRunbar()", "if (showStart) {")
    assert "slice(0, 120)" in runbar, "an issue line is capped; the full text goes in the tooltip"
