"""The whole path, inside the real runtime (docs/0014).

Unit tests prove each piece; this proves the wiring the gdx graph relies on:

* ``impl → decision_gate`` is a NON-required edge, so the gate runs when the
  implementer failed (a required edge would have skipped it — that is the
  exact reason the edge is not required);
* the gate parks the file, and its failure reaches the halt classifier as
  ``needs_decision``, not as whatever the implementer's prose matched;
* a committed implementer leaves the gate a green no-op.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from orchestrator.agents import _REGISTRY, KINDS_BY_ROLE, register
from orchestrator.agents import _builtin_registry  # noqa: F401
from orchestrator.agents.protocols import Implementer, ImplementerResult
from orchestrator.decision_block import NEEDS_DECISION_SENTINEL
from orchestrator.graph_schema import (
    BudgetSpec, Edge, Node, ProjectGraph, ProjectSpec, TriggerSpec,
)
from orchestrator.modes.graph_runtime import GraphRuntime

_BLOCK = ('```decision\n{"questions": [{"id": "D1", "question": "Round how?", '
          '"options": ["half-up", "even"], "recommended": "half-up"}]}\n```')


@pytest.fixture
def stub_implementer():
    calls: dict = {"mode": "ask"}

    @register("implementer", "stub_impl_0013")
    class StubImpl(Implementer):
        def run(self, task_md_path, beacon_state):
            if calls["mode"] == "commit":
                return ImplementerResult(success=True, commit_sha="abc123")
            return ImplementerResult(
                success=False,
                error="no new commits after dispatch (rc=0); the agent said: "
                      "the acceptance criteria do not set the rounding rule",
                session={"closing_message": "I stopped.\n\n" + _BLOCK},
            )

    yield calls
    _REGISTRY.pop(("implementer", "stub_impl_0013"), None)
    KINDS_BY_ROLE.get("implementer", set()).discard("stub_impl_0013")


def _order(tmp_path: Path) -> Path:
    p = tmp_path / "queue" / "issue-3-round.md"
    p.parent.mkdir()
    p.write_text("---\nslice_id: issue-3\nstatus: in_progress\nissue: 3\n---\n\n"
                 "# Round\n\n## Goal\n\ng\n\n## Worker status updates\n\n"
                 "- t — status -> in_progress — picked\n", encoding="utf-8")
    return p


def _graph(order: Path, beacon: Path) -> ProjectGraph:
    pick_code = ("result = {'ok': True, 'slice_id': 'issue-3', "
                 f"'task_md_path': {str(order)!r}}}")
    return ProjectGraph(
        schema_version=1, project=ProjectSpec(name="t"), budget=BudgetSpec(),
        nodes=[
            Node(id="pick", role="primitive", kind="python_script",
                 config={"code": pick_code, "timeout_s": 10}),
            Node(id="impl", role="implementer", kind="stub_impl_0013",
                 config={"task_md_path": str(order)}),
            Node(id="decision_gate", role="primitive", kind="decision_gate", config={}),
            Node(id="halt", role="halt_detector", kind="classifier",
                 config={"beacon_path": str(beacon)}),
        ],
        edges=[
            Edge(from_id="pick", to_id="impl", required=True),
            Edge(from_id="impl", to_id="decision_gate", required=False),
            Edge(from_id="pick", to_id="decision_gate", required=True),
            Edge(from_id="decision_gate", to_id="halt", required=False),
            Edge(from_id="impl", to_id="halt", required=False),
        ],
        triggers=[TriggerSpec(event="manual")],
    )


def test_a_question_travels_from_implementer_to_labelled_halt(stub_implementer, tmp_path):
    order = _order(tmp_path)
    run = GraphRuntime(_graph(order, tmp_path / "beacon.md"),
                       mode_runs_dir=tmp_path / "runs").execute()

    gate = run.outputs["decision_gate"]
    assert gate.error is None, gate.error
    assert gate.output["outcome"] == "needs_decision"
    assert gate.output["error"].startswith(NEEDS_DECISION_SENTINEL)

    text = order.read_text()
    assert "status: needs_decision" in text
    assert "### D1 — Round how?" in text

    halt = run.outputs["halt"].output
    assert halt is not None, "the halt detector must fire on a parked question"
    assert halt.category == "needs_decision", (
        f"got {halt.category!r} — the implementer's prose says 'not set', which "
        "the substring rules read as missing_env; the sentinel must win")
    assert halt.retryable is False
    assert run.status == "failed", "a parked question ends the run; no lane is burnt"


def test_a_committed_implementer_leaves_the_gate_green(stub_implementer, tmp_path):
    stub_implementer["mode"] = "commit"
    order = _order(tmp_path)
    run = GraphRuntime(_graph(order, tmp_path / "beacon.md"),
                       mode_runs_dir=tmp_path / "runs").execute()
    gate = run.outputs["decision_gate"]
    assert gate.output["ok"] is True and gate.output["applies"] is False
    assert "status: in_progress" in order.read_text()
    assert run.outputs["halt"].output is None
