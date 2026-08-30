"""The shipped cc-v2-multilane graph routes to exactly one lane.

This is a guard on a real defect, not a hypothetical. Every one of the
graph's 70 edges carried ``when_target: null``, so the router computed a
lane name that nothing consumed and **all five lanes fired on every
work-order** — while the run reported ``complete``. Three real runs on
2026-05-01 show it (``mode_runs/graph-20260501T22*/state.json``: router
output ``alembic``, all five implementers ``success=True``), and 16 of 37
staged ``cc2-*`` artifacts carry the wrong ``specialist_kind`` because
``implementer_staged_specialist_base`` ``rmtree``s the staging directory
before writing, so the last lane in topological order destroyed the routed
lane's output.

The subtlety that makes this worth a test rather than a one-line diff:
**the gate is per node, not per lane.** Gating only the five
``route → prompt_*`` edges — which is exactly what those edges'
``metadata.description`` fields have always claimed to do — leaves
``impl_*`` and ``validator_*`` with no gated incoming edge at all, so they
run anyway and then trip ``_validate_required_inputs`` on the skipped
prompt. Sixteen gated edges are needed, not five.

Every executable plugin is stubbed. This exercises the graph's *wiring*,
so it must never dispatch a model or write into a target repo.
"""
from __future__ import annotations

import json

import pytest

from orchestrator.agents import _REGISTRY, KINDS_BY_ROLE
from orchestrator.agents.protocols import (
    HaltDetector,
    Implementer,
    ImplementerResult,
    Reviewer,
    Scanner,
    Verdict,
)
from orchestrator.graph_schema import BudgetSpec, _graph_from_dict
from orchestrator.modes.graph_runtime import GraphRuntime
from orchestrator.paths import PATHS

GRAPH = PATHS.projects_dir / "cc-v2-multilane.graph.json"

#: What the router projects, per lane. Grounded in the 41 real work-orders
#: under tgd-platform's ai-queue/work-orders/cc-v2, not in the edge labels.
SLICE_TYPES = ("alembic", "python_module", "fastapi_router", "pytest", "celery_task")

LANE_OF = {
    "alembic": "alembic",
    "python_module": "pymod",
    "fastapi_router": "fastapi",
    "pytest": "pytest",
    "celery_task": "celery",
}

FIRED: list[str] = []


@pytest.fixture
def stubbed_plugins():
    """Replace every executable kind in the graph with an inert stub.

    ``frontmatter_router`` is deliberately NOT stubbed — it is the thing
    under test.
    """
    graph = _graph_from_dict(json.loads(GRAPH.read_text(encoding="utf-8")))
    pairs = {(n.role, n.kind) for n in graph.nodes}
    pairs.discard(("primitive", "frontmatter_router"))
    saved = {p: _REGISTRY.get(p) for p in pairs}
    FIRED.clear()

    def stub_primitive(kind: str):
        class StubPrimitive:
            def __init__(self, **kwargs):
                pass

            @classmethod
            def output_schema(cls):
                return {"properties": {
                    "ok": {}, "slice_id": {}, "task_md_path": {},
                    "repo_path": {}, "frontmatter": {},
                }}

            def run(self, inputs, execution_context, config):
                FIRED.append(config.get("_node_id") or kind)
                if kind == "work_order_picker":
                    return {
                        "ok": True,
                        "slice_id": "cc2-sTEST",
                        "task_md_path": "/dev/null",
                        "repo_path": "/tmp",
                        "frontmatter": {"slice_type": STUB_SLICE_TYPE[0]},
                    }
                return {"ok": True}
        return StubPrimitive

    class StubImplementer(Implementer):
        def __init__(self, **kwargs):
            pass

        def run(self, task_md_path, beacon_state):
            FIRED.append(f"impl:{beacon_state.get('node_id')}")
            return ImplementerResult(success=True, commit_sha="stub")

    class StubReviewer(Reviewer):
        def __init__(self, **kwargs):
            pass

        def review(self, head_sha, task_md_path, scan_results=None):
            return Verdict(verdict="accept", reason="stub")

    class StubScanner(Scanner):
        def __init__(self, **kwargs):
            pass

        def scan(self, scope):
            from orchestrator.agents.protocols import FindingsReport
            return FindingsReport(
                findings=[], scanner_kind="stub",
                scope_description="stub", pass_counts={},
            )

    class StubHalt(HaltDetector):
        def __init__(self, **kwargs):
            pass

        def tick(self, state):
            return None

    class StubSupervisor:
        def __init__(self, **kwargs):
            pass

        def classify(self, beacon_text, git_log, journal, now, config):
            return {"ok": True, "state": "idle"}

    for role, kind in pairs:
        cls = {
            "primitive": lambda k=kind: stub_primitive(k),
            "implementer": lambda: StubImplementer,
            "reviewer": lambda: StubReviewer,
            "scanner": lambda: StubScanner,
            "halt_detector": lambda: StubHalt,
            "supervisor": lambda: StubSupervisor,
        }[role]()
        _REGISTRY[(role, kind)] = cls
        KINDS_BY_ROLE.setdefault(role, set()).add(kind)

    yield graph

    for pair, cls in saved.items():
        if cls is None:
            _REGISTRY.pop(pair, None)
        else:
            _REGISTRY[pair] = cls


#: Mutable so the picker stub can see which slice type this run is for.
STUB_SLICE_TYPE = ["alembic"]


def _run(graph, slice_type, tmp_path):
    STUB_SLICE_TYPE[0] = slice_type
    FIRED.clear()
    import dataclasses
    # Budget enforcers are a separate concern and this graph caps at $0.
    graph = dataclasses.replace(graph, budget=BudgetSpec())
    return GraphRuntime(graph, mode_runs_dir=tmp_path).execute()


def _lane_states(run):
    """Per lane: did its implementer execute, or was it skipped?"""
    out = {}
    for lane in LANE_OF.values():
        node = run.outputs.get(f"impl_{lane}")
        out[lane] = (
            "missing" if node is None
            else "skipped" if (node.error or "").startswith("skipped:")
            else "errored" if node.error
            else "ran"
        )
    return out


# ── the shipped graph ──────────────────────────────────────────────────


def test_the_shipped_graph_carries_sixteen_gates():
    """Five is the number the edge descriptions imply; sixteen is the
    number the runtime needs. Red proof: gate only the prompt_* edges."""
    graph = _graph_from_dict(json.loads(GRAPH.read_text(encoding="utf-8")))
    gated = [e for e in graph.edges
             if e.from_id == "route_by_slice_type" and e.when_target]
    assert len(gated) == 16, [f"{e.to_id}={e.when_target}" for e in gated]
    # Every node in every lane, plus the alembic-only reviewer.
    assert {e.to_id for e in gated} == {
        f"{prefix}_{lane}"
        for prefix in ("prompt", "impl", "validator")
        for lane in LANE_OF.values()
    } | {"alembic_sanity"}


def test_every_gate_names_a_slice_type_that_exists():
    graph = _graph_from_dict(json.loads(GRAPH.read_text(encoding="utf-8")))
    used = {e.when_target for e in graph.edges if e.when_target}
    assert used == set(SLICE_TYPES)


@pytest.mark.parametrize("slice_type", SLICE_TYPES)
def test_exactly_one_lane_fires(stubbed_plugins, slice_type, tmp_path):
    """The whole point. One work-order, one specialist."""
    run = _run(stubbed_plugins, slice_type, tmp_path)
    states = _lane_states(run)
    expected = LANE_OF[slice_type]
    assert states[expected] == "ran", states
    assert [lane for lane, s in states.items() if s == "ran"] == [expected], states
    assert run.status == "complete", {
        nid: o.error for nid, o in run.outputs.items() if o.error
        and not o.error.startswith("skipped:")
    }


@pytest.mark.parametrize("slice_type", SLICE_TYPES)
def test_the_other_four_lanes_are_skipped_not_errored(
    stubbed_plugins, slice_type, tmp_path,
):
    """Skipped and errored are very different outcomes.

    Gating only the router's first hop produces *errored* — the
    implementer runs, then fails required-handoff on the skipped prompt,
    and the run reports ``failed`` every time. That is the trap this graph
    fell into, and it is worth failing loudly if anyone re-introduces it.
    """
    run = _run(stubbed_plugins, slice_type, tmp_path)
    for lane, state in _lane_states(run).items():
        if lane == LANE_OF[slice_type]:
            continue
        assert state == "skipped", f"lane {lane}: {state}"
        for prefix in ("prompt", "validator"):
            out = run.outputs[f"{prefix}_{lane}"]
            assert (out.error or "").startswith("skipped:"), (prefix, lane, out.error)


def test_the_routed_implementer_is_the_matching_specialist(
    stubbed_plugins, tmp_path,
):
    """16 of 37 staged artifacts carried CcCeleryTaskSpecialist because the
    last lane in topological order overwrote the routed one. Pin the pairing
    so a lane cannot be wired to the wrong specialist."""
    graph = stubbed_plugins
    kinds = {n.id: n.kind for n in graph.nodes}
    for slice_type, lane in LANE_OF.items():
        run = _run(graph, slice_type, tmp_path / slice_type)
        ran = [nid for nid, o in run.outputs.items()
               if nid.startswith("impl_") and not (o.error or "").startswith("skipped:")]
        assert ran == [f"impl_{lane}"], (slice_type, ran)
        assert slice_type.split("_")[0][:4] in kinds[ran[0]].replace("cc_", "")


def test_shared_reviewers_still_run_for_every_lane(stubbed_plugins, tmp_path):
    """The joins must NOT be gated — they are fed by all five lanes."""
    for slice_type in SLICE_TYPES:
        run = _run(stubbed_plugins, slice_type, tmp_path / slice_type)
        for join in ("static_checks", "sql_schema_match", "error_summary", "out_status"):
            out = run.outputs[join]
            assert not (out.error or "").startswith("skipped:"), (slice_type, join)


def test_alembic_sanity_is_gated_to_its_own_lane(stubbed_plugins, tmp_path):
    """It reviews alembic migrations; on a pytest slice it has nothing to
    check and used to run anyway, reporting 'no staged alembic migrations'."""
    run = _run(stubbed_plugins, "alembic", tmp_path / "a")
    assert not (run.outputs["alembic_sanity"].error or "").startswith("skipped:")
    run = _run(stubbed_plugins, "pytest", tmp_path / "b")
    assert (run.outputs["alembic_sanity"].error or "").startswith("skipped:")
