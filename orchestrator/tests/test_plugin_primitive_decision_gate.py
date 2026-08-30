"""decision_gate: an implementer's question becomes a parked work-order.

What must hold:
  - a committed implementer, or one that stopped without a decision block,
    is a no-op (ok=True) — the gate must never invent a question;
  - a decision block writes the section, flips the status, logs, and fails
    with the namespaced sentinel;
  - the full closing message is preferred over the collapsed error string;
  - a second round parks the order as blocked instead of asking again;
  - a question with nowhere to land is a real failure, not a parked one.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from orchestrator.agents import _builtin_registry  # noqa: F401
from orchestrator.agents.plugins.primitive_decision_gate import DecisionGatePrimitive
from orchestrator.decision_block import (
    ANSWERS_HEADING,
    NEEDED_HEADING,
    NEEDS_DECISION_SENTINEL,
    parse_needed_section,
)


@dataclass
class _Impl:
    success: bool
    error: str | None = None
    commit_sha: str | None = None
    session: dict | None = field(default_factory=dict)


@dataclass
class _Out:
    output: object


_BLOCK = ('```decision\n{"questions": [{"id": "D1", "question": "Round how?", '
          '"options": ["half-up", "even"], "recommended": "half-up"}]}\n```')


def _order(tmp_path: Path, status: str = "in_progress", extra: str = "") -> Path:
    p = tmp_path / "issue-7-round-prices.md"
    p.write_text(
        f"---\nslice_id: issue-7\nstatus: {status}\nissue: 7\n---\n\n# Round\n\n"
        "## Goal\n\nRound prices.\n\n"
        "## Worker status updates\n\n- 2026-08-26T00:00:00Z — status -> in_progress — picked\n"
        + extra,
        encoding="utf-8",
    )
    return p


def _run(tmp_path: Path, impl: _Impl, *, config: dict | None = None,
         with_pick: bool = True, order: Path | None = None) -> dict:
    order = order or _order(tmp_path)
    inputs = {"impl": _Out(impl)}
    if with_pick:
        inputs["pick"] = _Out({"ok": True, "slice_id": "issue-7",
                               "task_md_path": str(order)})
    return DecisionGatePrimitive().run(inputs, None, config or {})


def test_a_committed_implementer_is_a_no_op(tmp_path):
    out = _run(tmp_path, _Impl(success=True, commit_sha="abc"))
    assert out["ok"] is True and out["applies"] is False
    assert "status: in_progress" in (tmp_path / "issue-7-round-prices.md").read_text()


def test_a_plain_failure_is_left_alone(tmp_path):
    out = _run(tmp_path, _Impl(success=False,
                               error="no new commits after dispatch; the agent said: tests red"))
    assert out["ok"] is True and out["applies"] is False
    assert "asked nothing" in out["detail"]
    text = (tmp_path / "issue-7-round-prices.md").read_text()
    assert "status: in_progress" in text and NEEDED_HEADING not in text


def test_a_decision_block_parks_the_order(tmp_path):
    impl = _Impl(success=False,
                 error="no new commits after dispatch (rc=0); the agent said: I need a decision",
                 session={"closing_message": "I need a decision.\n\n" + _BLOCK})
    out = _run(tmp_path, impl)
    assert out["ok"] is False
    assert out["outcome"] == "needs_decision"
    assert out["error"].startswith(NEEDS_DECISION_SENTINEL)
    assert "D1 Round how?" in out["error"]
    assert out["questions"][0]["recommended"] == "half-up"
    assert out["slice_id"] == "issue-7"

    text = (tmp_path / "issue-7-round-prices.md").read_text()
    assert "status: needs_decision" in text and "status: in_progress" not in text
    assert [q.id for q in parse_needed_section(text)] == ["D1"]
    assert "status -> needs_decision — decision_gate: implementer asked D1" in text
    # The section went in ahead of the audit trail, and the trail is intact.
    assert text.index(NEEDED_HEADING) < text.index("## Worker status updates")
    assert "picked\n" in text


def test_falls_back_to_the_collapsed_error_when_no_closing_message(tmp_path):
    collapsed = "no new commits; the agent said: " + " ".join(_BLOCK.split())
    out = _run(tmp_path, _Impl(success=False, error=collapsed, session={}))
    assert out["ok"] is False and out["outcome"] == "needs_decision"


def test_a_second_round_blocks_instead_of_asking_again(tmp_path):
    order = _order(tmp_path, extra=(
        "- 2026-08-26T01:00:00Z — status -> needs_decision — decision_gate: implementer asked D1\n"
        "- 2026-08-26T02:00:00Z — status -> pending — answered via dashboard: D1\n"
        "- 2026-08-26T03:00:00Z — status -> in_progress — picked\n"))
    impl = _Impl(success=False, error="x", session={"closing_message": _BLOCK})
    out = _run(tmp_path, impl, order=order)
    assert out["ok"] is False and out["outcome"] == "blocked"
    assert out["error"].startswith(NEEDS_DECISION_SENTINEL)
    text = order.read_text()
    assert "status: blocked" in text
    assert "rewrite the order" in text


def test_max_rounds_is_configurable(tmp_path):
    order = _order(tmp_path, extra=(
        "- t — status -> needs_decision — decision_gate: asked D1\n"))
    impl = _Impl(success=False, error="x", session={"closing_message": _BLOCK})
    out = _run(tmp_path, impl, order=order, config={"max_rounds": 3})
    assert out["outcome"] == "needs_decision"


def test_a_question_with_nowhere_to_land_is_a_real_failure(tmp_path):
    impl = _Impl(success=False, error="x", session={"closing_message": _BLOCK})
    out = _run(tmp_path, impl, with_pick=False)
    assert out["ok"] is False and out["outcome"] == "error"
    assert not out["error"].startswith(NEEDS_DECISION_SENTINEL)
    assert "task_md_path" in out["error"]


def test_an_answered_order_keeps_its_answers_when_reparked(tmp_path):
    """Round two (under a raised cap) must not erase round one's answers."""
    order = _order(tmp_path, extra="")
    text = order.read_text().replace(
        "## Worker status updates",
        f"{ANSWERS_HEADING}\n\n- D1: half-up\n\n## Worker status updates")
    order.write_text(text)
    impl = _Impl(success=False, error="x", session={"closing_message": _BLOCK})
    out = _run(tmp_path, impl, order=order, config={"max_rounds": 5})
    assert out["outcome"] == "needs_decision"
    assert "- D1: half-up" in order.read_text()


def test_the_gate_is_registered_under_its_kind():
    from orchestrator.agents import _REGISTRY
    assert any(k[0] == "primitive" and k[1] == "decision_gate" for k in _REGISTRY), \
        sorted(k for k in _REGISTRY if "decision" in str(k))
