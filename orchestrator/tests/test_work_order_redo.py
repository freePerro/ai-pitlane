"""The redo loop, end to end: node, detector, picker counter, API, finalizer, graph.

2026-09-01. Before this: a redo verdict in gdx-dispatch stranded the order at
``in_progress`` (wo-001/wo-002 since 2026-08-27); ``halt_detector_consecutive_redo``
grepped a marker nothing wrote; nothing counted attempts or redos; the API showed
neither; ``work_order_finalizer`` could not read the shipped picker's payload.

Mutations that go red here: the node stops flipping to ``pending`` (first test);
the detector stops reading ``redo_count`` (detector tests); the picker stops
bumping ``attempts``; the API drops the fields or the summary; the finalizer
stops calling the policy; the gdx graph loses the ``redo`` node or its edges.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from orchestrator import redo_policy as rp
from orchestrator.agents.plugins import halt_detector_consecutive_redo as det_mod
from orchestrator.agents.plugins import primitive_work_order_finalizer as fin_mod
from orchestrator.agents.plugins import primitive_work_order_redo as redo_mod
from orchestrator.agents.plugins.primitive_work_order_picker import _flip_status_in_file
from orchestrator.agents.protocols import ImplementerResult, SystemState, Verdict
from orchestrator.dashboard_api import work_orders as wo_api
from orchestrator.work_order_log import SECTION_HEADING

WO = (
    "---\nslice_id: {sid}\nstatus: in_progress\npriority: 100\ndepends_on: []\n---\n"
    "# {sid}\n\n## Goal\n\nDo the thing.\n\n"
    f"{SECTION_HEADING}\n\n- 2026-09-01T00:00:00Z — status -> in_progress — picked by orchestrator work_order_picker\n"
)


def _order(directory: Path, sid: str = "wo-007", **fields) -> Path:
    path = directory / f"{sid}.md"
    text = WO.format(sid=sid)
    for k, v in fields.items():
        text = rp.set_frontmatter_field(text, k, v)
    path.write_text(text, encoding="utf-8")
    return path


def _gate(verdicts: dict, reasons: dict | None = None) -> dict:
    """gdx-dispatch's audit_gate output shape."""
    blocks = [f"{k}: {v}" for k, v in verdicts.items() if v != "accept"]
    return {"ok": not blocks, "lane": "backend", "required": list(verdicts),
            "verdicts": verdicts, "reasons": reasons or {}, "blocks": blocks}


# ── the node ─────────────────────────────────────────────────────────────


def _run(inputs: dict, config: dict | None = None) -> dict:
    return redo_mod.WorkOrderRedoPrimitive().run(inputs, execution_context=None, config=config or {})


def test_a_redo_requeues_the_order_with_the_reason_in_front(tmp_path):
    wo = _order(tmp_path)
    out = _run({
        "pick": {"ok": True, "slice_id": "wo-007", "task_md_path": str(wo), "repo_path": str(tmp_path)},
        "impl": ImplementerResult(success=True, commit_sha="3f2a1c9deadbeef",
                                  session={"model": "claude-opus-5", "run_cost_usd": 1.25}),
        "audit_claude": Verdict(verdict="redo", reason="[claude-opus-5, 40s] tests missing for []",
                                redo_scope="add tests/test_tags.py::test_empty",
                                usage={"cost_usd": 0.02, "model": "claude-opus-5"}),
        "audit_gate": _gate({"audit_claude": "redo"}, {"audit_claude": "[claude-opus-5, 40s] tests missing for []"}),
    })
    assert out["ok"] and out["applies"] and out["action"] == "requeued"
    assert out["new_status"] == "pending" and out["redo_count"] == 1 and out["max_redos"] == 1
    assert out["reviewer"] == "audit_claude" and out["reason"] == "tests missing for []"
    assert out["run_cost_usd"] == pytest.approx(1.27) and out["spent_usd"] == pytest.approx(1.27)
    text = wo.read_text()
    fields = rp.read_frontmatter_fields(text)
    assert fields["status"] == "pending" and fields["redo_count"] == "1"
    assert fields["last_verdict_sha"] == "3f2a1c9dea"
    assert text.index(rp.FEEDBACK_HEADING) < text.index("## Goal"), "the next attempt reads it first"
    assert "scope: add tests/test_tags.py::test_empty" in text, "redo_scope finally has a reader"
    assert "redo 1/1 by audit_claude on 3f2a1c9dea: tests missing for []" in text


def test_the_second_redo_blocks_for_a_human(tmp_path):
    wo = _order(tmp_path, redo_count=1, last_redo_fingerprint=rp.fingerprint_reason("old reason"))
    out = _run({
        "pick": {"slice_id": "wo-007", "task_md_path": str(wo)},
        "audit_gate": _gate({"audit_claude": "redo"}, {"audit_claude": "a new reason"}),
    })
    assert out["action"] == "blocked" and out["bound"] == "max_redos" and out["new_status"] == "blocked"
    fields = rp.read_frontmatter_fields(wo.read_text())
    assert fields["status"] == "blocked" and fields["redo_count"] == "1"
    assert "would exceed max_redos 1" in wo.read_text()


def test_max_redos_is_a_knob(tmp_path):
    wo = _order(tmp_path, redo_count=1, last_redo_fingerprint=rp.fingerprint_reason("old reason"))
    out = _run({"pick": {"slice_id": "wo-007", "task_md_path": str(wo)},
                "rev": Verdict(verdict="redo", reason="a new reason")}, config={"max_redos": 3})
    assert out["action"] == "requeued" and out["redo_count"] == 2 and out["max_redos"] == 3


def test_the_same_reason_twice_blocks_even_under_the_cap(tmp_path):
    wo = _order(tmp_path, redo_count=1, last_redo_fingerprint=rp.fingerprint_reason("tests missing"))
    out = _run({"pick": {"slice_id": "wo-007", "task_md_path": str(wo)},
                "rev": Verdict(verdict="redo", reason="[m, 1s] Tests   missing")}, config={"max_redos": 5})
    assert out["action"] == "blocked" and out["bound"] == "same_reason"


def test_blocked_verdict_and_missing_required_reviewer_never_requeue(tmp_path):
    wo = _order(tmp_path)
    out = _run({"pick": {"slice_id": "wo-007", "task_md_path": str(wo)},
                "audit_gate": _gate({"audit_claude": "redo", "audit_codex": "missing"},
                                    {"audit_claude": "r"})})
    assert out["action"] == "blocked" and out["bound"] == "verdict" and out["reviewer"] == "audit_codex"
    assert rp.read_frontmatter_fields(wo.read_text())["status"] == "blocked"

    wo2 = _order(tmp_path, sid="wo-008")
    out = _run({"pick": {"slice_id": "wo-008", "task_md_path": str(wo2)},
                "rev": Verdict(verdict="blocked", reason="endpoint down")})
    assert out["action"] == "blocked" and out["bound"] == "verdict"


def test_the_strictest_verdict_wins_and_the_direct_payload_supplies_scope(tmp_path):
    wo = _order(tmp_path)
    out = _run({
        "pick": {"slice_id": "wo-007", "task_md_path": str(wo)},
        "audit_gate": _gate({"audit_claude": "accept", "audit_codex": "redo"}, {"audit_codex": "dup helper"}),
        "audit_codex": Verdict(verdict="redo", reason="dup helper", redo_scope="reuse utils.tag()"),
    })
    assert out["action"] == "requeued" and out["reviewer"] == "audit_codex"
    assert "scope: reuse utils.tag()" in wo.read_text()


def test_accept_touches_only_the_counters(tmp_path):
    wo = _order(tmp_path)
    out = _run({"pick": {"slice_id": "wo-007", "task_md_path": str(wo)},
                "rev": Verdict(verdict="accept", reason="fine", usage={"cost_usd": 0.5})})
    assert out["action"] == "accepted" and out["new_status"] is None
    fields = rp.read_frontmatter_fields(wo.read_text())
    assert fields["status"] == "in_progress" and fields["last_verdict"] == "accept"
    assert fields["spent_usd"] == "0.5000" and "redo_count" not in fields


def test_a_failed_implementer_means_no_verdict_to_act_on(tmp_path):
    """Pre-commit audit, 2026-09-01: with impl at success:False the reviewers
    (required edge from impl) never run, audit_gate fail-closes with `missing`,
    and this node would have written `blocked` over decision_gate's
    `needs_decision`. No reviewer judged anything — stand down."""
    wo = _order(tmp_path, status="needs_decision")
    out = _run({
        "pick": {"slice_id": "wo-007", "task_md_path": str(wo)},
        "impl": ImplementerResult(success=False, error="stopped for a decision"),
        "audit_gate": _gate({"audit_claude": "missing", "audit_codex": "missing"}),
    })
    assert out["applies"] is False and out["action"] == "none" and "did not succeed" in out["detail"]
    assert rp.read_frontmatter_fields(wo.read_text())["status"] == "needs_decision", "untouched"


def test_no_verdict_upstream_is_not_an_error_and_no_order_is_a_wiring_fault(tmp_path):
    wo = _order(tmp_path)
    out = _run({"pick": {"slice_id": "wo-007", "task_md_path": str(wo)}, "impl": {"success": True}})
    assert out == {"ok": True, "applies": False, "action": "none", "detail": "no reviewer verdict upstream"}
    out = _run({"rev": Verdict(verdict="redo", reason="r")})
    assert out["ok"] is False and "task_md_path" in out["error"]
    out = _run({"pick": {"task_md_path": str(tmp_path / "gone.md")}, "rev": Verdict(verdict="redo", reason="r")})
    assert out["ok"] is False


def test_it_is_registered_with_described_config():
    from orchestrator.agents import _REGISTRY
    cls = _REGISTRY[("primitive", "work_order_redo")]
    props = cls.config_schema()["properties"]
    assert props["max_redos"]["default"] == 1
    assert all(p.get("description") for p in props.values()), "the glossary ratchet"
    assert "requeued" in cls.output_schema()["properties"]["action"]["enum"]


# ── the detector ─────────────────────────────────────────────────────────


def _tick(directory: Path, threshold: int = 3):
    det = det_mod.ConsecutiveRedoHaltDetector(work_orders_dir=str(directory), threshold=threshold)
    return det.tick(SystemState(beacon_state="", beacon_blocker=""))


def test_detector_fires_on_redo_count_for_live_orders(tmp_path):
    _order(tmp_path, sid="hot", redo_count=3)
    sig = _tick(tmp_path)
    assert sig is not None and sig.detector_kind == "consecutive_redo"
    assert "hot (3 redos)" in sig.reason and "redo-loop" in sig.reason


def test_detector_ignores_blocked_and_landed_orders_and_low_counts(tmp_path):
    _order(tmp_path, sid="cold", redo_count=1)
    _order(tmp_path, sid="stopped", redo_count=9, status="blocked")
    _order(tmp_path, sid="done", redo_count=9, status="ready_for_review")
    assert _tick(tmp_path) is None
    _order(tmp_path, sid="pending-hot", redo_count=2, status="pending")
    assert _tick(tmp_path, threshold=2) is not None


def test_detector_survives_junk_and_missing_dir(tmp_path):
    (tmp_path / "junk.md").write_text("no frontmatter here")
    _order(tmp_path, sid="weird", redo_count="lots")
    assert _tick(tmp_path) is None
    assert _tick(tmp_path / "nope") is None


# ── the picker counter ───────────────────────────────────────────────────


def test_every_pick_bumps_attempts(tmp_path):
    wo = _order(tmp_path, status="pending")
    _flip_status_in_file(wo_path=wo, new_status="in_progress")
    assert rp.read_frontmatter_fields(wo.read_text())["attempts"] == "1"
    wo.write_text(wo.read_text().replace("status: in_progress", "status: pending", 1))
    _flip_status_in_file(wo_path=wo, new_status="in_progress")
    fields = rp.read_frontmatter_fields(wo.read_text())
    assert fields["attempts"] == "2" and "redo_count" not in fields, "a re-pick is not a redo"


# ── the API ──────────────────────────────────────────────────────────────


def test_the_queue_api_shows_the_counters_and_a_summary(tmp_path, monkeypatch):
    _order(tmp_path, sid="wo-001", status="pending", attempts=2, redo_count=1, spent_usd="1.2500", last_verdict="redo")
    _order(tmp_path, sid="wo-002", status="in_progress", attempts=6)
    _order(tmp_path, sid="wo-003", status="ready_for_review", attempts=1, last_verdict="accept", spent_usd="0.50")
    _order(tmp_path, sid="wo-004", status="blocked", attempts=2, redo_count=1, last_verdict="redo")
    monkeypatch.setattr(wo_api, "_work_orders_dir", lambda project: (tmp_path, None))
    status, _, body = wo_api.list_work_orders("any")
    assert status == 200
    data = json.loads(body)
    by_id = {e["slice_id"]: e for e in data["work_orders"]}
    assert by_id["wo-001"]["redo_count"] == 1 and by_id["wo-001"]["attempts"] == 2
    assert by_id["wo-001"]["spent_usd"] == pytest.approx(1.25) and by_id["wo-001"]["last_verdict"] == "redo"
    assert by_id["wo-002"]["convergence_warning"] is True, "6 attempts, no accept"
    assert by_id["wo-003"]["convergence_warning"] is False and by_id["wo-003"]["last_verdict"] == "accept"
    s = data["summary"]
    assert s["orders"] == 4 and s["judged"] == 3 and s["with_redo"] == 2
    assert s["redo_rate"] == pytest.approx(0.667, abs=1e-3) and s["redos_total"] == 2 and s["attempts_total"] == 11
    assert s["stuck_in_progress"] == 1 and s["blocked"] == 1 and s["convergence_warnings"] == ["wo-002"]
    assert s["spent_usd"] == pytest.approx(1.75)


# ── the finalizer, now usable and policy-driven ──────────────────────────


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)


@pytest.fixture
def repo_with_order(tmp_path):
    repo = tmp_path / "repo"
    (repo / "ai-queue" / "work-orders").mkdir(parents=True)
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    wo = _order(repo / "ai-queue" / "work-orders")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "seed")
    return repo, wo


def test_finalizer_reads_the_shipped_pickers_payload_and_requeues_on_redo(repo_with_order):
    repo, wo = repo_with_order
    inputs = {
        "pick": SimpleNamespace(output={"ok": True, "slice_id": "wo-007", "task_md_path": str(wo),
                                        "repo_path": str(repo)}),          # no "branch" — as shipped
        "impl": SimpleNamespace(output={"success": True, "commit_sha": "abc1234def", "files_touched": ["a.py"],
                                        "session": {"run_cost_usd": 2.0}}),
        "rev": SimpleNamespace(output={"verdict": "redo", "reason": "helper duplicated"}),
    }
    out = fin_mod.WorkOrderFinalizerPrimitive().run(inputs, None, {"push": False})
    assert out["ok"], out
    assert out["status"] == "pending" and out["redo_action"] == "requeued" and out["redo_count"] == 1
    text = wo.read_text()
    fields = rp.read_frontmatter_fields(text)
    assert fields["status"] == "pending" and fields["redo_count"] == "1" and fields["spent_usd"] == "2.0000"
    assert rp.FEEDBACK_HEADING in text and "## Verification Manifest" in text
    log = subprocess.run(["git", "log", "--oneline", "-1"], cwd=repo, capture_output=True, text=True).stdout
    assert "finalize status=pending" in log


def test_finalizer_still_lands_an_accept(repo_with_order):
    repo, wo = repo_with_order
    inputs = {
        "pick": SimpleNamespace(output={"slice_id": "wo-007", "task_md_path": str(wo), "repo_path": str(repo)}),
        "impl": SimpleNamespace(output={"success": True, "commit_sha": "abc1234def", "files_touched": []}),
        "rev": SimpleNamespace(output={"verdict": "accept", "reason": "fine"}),
    }
    out = fin_mod.WorkOrderFinalizerPrimitive().run(inputs, None, {"push": False})
    assert out["ok"] and out["status"] == "ready_for_review" and out["redo_action"] == "none"
    assert rp.read_frontmatter_fields(wo.read_text())["status"] == "ready_for_review"


def test_finalizer_decide_status_no_longer_owns_redo():
    """The pre-2026-09-01 mapping (redo → ready_for_review) is only reachable
    when the policy declines — i.e. never for a successful redo."""
    assert fin_mod._decide_status(True, "", "accept") == "ready_for_review"
    assert fin_mod._decide_status(True, "", "blocked") == "blocked"
    ctx = SimpleNamespace(impl_success=True, verdict="redo", reason="r", task_md_path="/nonexistent")
    assert fin_mod._policy_decision(ctx, {}).action == "requeued"


# ── the production graph ─────────────────────────────────────────────────


def test_gdx_dispatch_wires_the_redo_node():
    from orchestrator.paths import PATHS
    raw = json.loads((PATHS.projects_dir / "gdx-dispatch.graph.json").read_text(encoding="utf-8"))
    nodes = {n["id"]: n for n in raw["nodes"]}
    assert nodes["redo"]["kind"] == "work_order_redo" and nodes["redo"]["config"] == {"max_redos": 1}
    edges = {(e["from"], e["to"]): e for e in raw["edges"]}
    assert edges[("pick", "redo")]["required"] is True
    for src in ("audit_gate", "audit_claude", "audit_codex", "impl"):
        assert (src, "redo") in edges and edges[(src, "redo")]["required"] is False
    assert ("redo", "report") in edges
    assert "## Reviewer feedback" in nodes["impl"]["config"]["instructions"], "the next attempt is told where to look"
    groups = {g["label"]: g["members"] for g in raw["extensions"]["annotations"]["groups"]}
    assert "redo" in groups["Telemetry"]


# ── through the runtime, with gdx-dispatch's edge shape ──────────────────
#
# The pre-commit audit (2026-09-01) found the plugin-level tests could not
# catch the one production bug: with impl failed, the reviewer's required edge
# from impl fails, the gate fail-closes with `missing`, and the redo node ran
# anyway. These two tests drive the real GraphRuntime with stub plugins wired
# exactly like gdx-dispatch: pick → impl (required) → rev (required from impl)
# → gate (non-required) → redo (required from pick, non-required from gate/impl).


@pytest.fixture
def gdx_shaped_plugins(tmp_path):
    from orchestrator.agents import KINDS_BY_ROLE, _REGISTRY, register
    from orchestrator.agents.protocols import Implementer, Reviewer
    from orchestrator.agents.plugins import primitive_work_order_redo  # noqa: F401 — registers the kind

    wo = _order(tmp_path)
    behaviour = {"impl_success": True, "verdict": "redo"}

    @register("primitive", "redo_probe_pick")
    class Pick:
        def run(self, inputs, execution_context, config):
            return {"ok": True, "slice_id": "wo-007", "task_md_path": str(wo), "repo_path": str(tmp_path)}

    @register("implementer", "redo_probe_impl")
    class Impl(Implementer):
        def run(self, task_md_path, beacon_state):
            if behaviour["impl_success"]:
                return ImplementerResult(success=True, commit_sha="abc1234def0",
                                         session={"model": "m", "run_cost_usd": 0.5})
            return ImplementerResult(success=False, error="stopped for a decision")

    @register("reviewer", "redo_probe_rev")
    class Rev(Reviewer):
        def review(self, head_sha, task_md_path, scan_results=None):
            return Verdict(verdict=behaviour["verdict"], reason="helper duplicated", redo_scope="reuse utils.tag()")

    @register("primitive", "redo_probe_gate")
    class Gate:
        """audit_gate in miniature: required reviewer absent → missing → ok False."""
        def run(self, inputs, execution_context, config):
            rev = inputs.get("rev")
            rev = getattr(rev, "output", rev)
            v = getattr(rev, "verdict", None) if rev is not None and not isinstance(rev, dict) else (rev or {}).get("verdict")
            r = getattr(rev, "reason", "") if rev is not None and not isinstance(rev, dict) else (rev or {}).get("reason", "")
            verdicts = {"rev": v or "missing"}
            return {"ok": v == "accept", "verdicts": verdicts, "reasons": {"rev": r or ""},
                    "blocks": [] if v == "accept" else [f"rev: {verdicts['rev']}"]}

    yield wo, behaviour
    for key in (("primitive", "redo_probe_pick"), ("implementer", "redo_probe_impl"),
                ("reviewer", "redo_probe_rev"), ("primitive", "redo_probe_gate")):
        _REGISTRY.pop(key, None)
        KINDS_BY_ROLE.get(key[0], set()).discard(key[1])


def _gdx_shaped_graph(wo: Path):
    from orchestrator.graph_schema import BudgetSpec, Edge, Node, ProjectGraph, ProjectSpec, TriggerSpec
    return ProjectGraph(
        schema_version=1, project=ProjectSpec(name="redo-runtime-probe"), budget=BudgetSpec(),
        nodes=[
            Node(id="pick", role="primitive", kind="redo_probe_pick"),
            Node(id="impl", role="implementer", kind="redo_probe_impl", config={"task_md_path": str(wo)}),
            Node(id="rev", role="reviewer", kind="redo_probe_rev"),
            Node(id="gate", role="primitive", kind="redo_probe_gate"),
            Node(id="redo", role="primitive", kind="work_order_redo"),
        ],
        edges=[
            Edge(from_id="pick", to_id="impl", required=True),
            Edge(from_id="impl", to_id="rev", required=True),
            Edge(from_id="rev", to_id="gate"),
            Edge(from_id="pick", to_id="redo", required=True),
            Edge(from_id="gate", to_id="redo"),
            Edge(from_id="rev", to_id="redo"),      # gdx: audit_claude → redo, for redo_scope
            Edge(from_id="impl", to_id="redo"),
        ],
        triggers=[TriggerSpec(event="manual")],
    )


def test_runtime_redo_requeues_when_the_reviewer_ran(gdx_shaped_plugins, tmp_path):
    from orchestrator.modes.graph_runtime import GraphRuntime
    wo, behaviour = gdx_shaped_plugins
    behaviour.update(impl_success=True, verdict="redo")
    rt = GraphRuntime(_gdx_shaped_graph(wo), mode_runs_dir=tmp_path / "runs")
    rt.execute()
    out = rt.run.outputs["redo"].output
    assert rt.run.outputs["redo"].error is None
    assert out["action"] == "requeued" and out["reviewer"] == "rev" and out["run_cost_usd"] == pytest.approx(0.5)
    text = wo.read_text()
    fields = rp.read_frontmatter_fields(text)
    assert fields["status"] == "pending" and fields["redo_count"] == "1" and fields["last_verdict_sha"] == "abc1234def"
    assert "scope: reuse utils.tag()" in text
    assert rt.run.status == "failed", "the gate's ok:False still fails the run; the redo node records, it does not absolve"


def test_runtime_redo_stands_down_when_the_implementer_failed(gdx_shaped_plugins, tmp_path):
    """The audit's scenario: impl fails → rev never runs (required edge) → gate
    says `missing` → the node must NOT touch the order decision_gate parked."""
    from orchestrator.modes.graph_runtime import GraphRuntime
    wo, behaviour = gdx_shaped_plugins
    behaviour.update(impl_success=False)
    wo.write_text(wo.read_text().replace("status: in_progress", "status: needs_decision", 1))
    rt = GraphRuntime(_gdx_shaped_graph(wo), mode_runs_dir=tmp_path / "runs")
    rt.execute()
    assert rt.run.outputs["rev"].error, "the reviewer's required edge from impl fails, as in gdx-dispatch"
    gate = rt.run.outputs["gate"].output
    assert gate["verdicts"] == {"rev": "missing"}, "the gate fail-closes with missing, as audit_gate does"
    out = rt.run.outputs["redo"].output
    assert rt.run.outputs["redo"].error is None
    assert out["action"] == "none" and out["applies"] is False and "did not succeed" in out["detail"]
    assert rp.read_frontmatter_fields(wo.read_text())["status"] == "needs_decision", "left to decision_gate"
