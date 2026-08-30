"""Answering a parked work-order from the dashboard.

The endpoint makes the same three edits a human makes by hand — the
``## Decisions`` section, ``status: pending``, an audit line — so the file
ends up in one shape whichever way it was answered. And it refuses the two
things that would waste a paid run: a partial answer, and answering an order
that is not actually waiting.
"""
from __future__ import annotations

import json
from pathlib import Path

from orchestrator.decision_block import (
    Question,
    parse_answers_section,
    render_needed_section,
    upsert_section,
)
from orchestrator.tests.test_work_order_queue import _api, _payload

_QS = [
    Question(id="D1", question="Round how?", options=["half-up", "even"], recommended="half-up"),
    Question(id="D2", question="Backfill?", options=["yes", "no"]),
]


def _parked(tmp_path: Path, status: str = "needs_decision", questions=True) -> Path:
    queue = tmp_path / "queue"
    queue.mkdir(exist_ok=True)
    p = queue / "issue-7-round.md"
    text = (f"---\nslice_id: issue-7\nstatus: {status}\n---\n\n# Round\n\n"
            "## Goal\n\ng\n\n## Worker status updates\n\n"
            "- t — status -> needs_decision — decision_gate: implementer asked D1, D2\n")
    if questions:
        text = upsert_section(text, render_needed_section(_QS))
    p.write_text(text, encoding="utf-8")
    return p


def test_the_list_carries_the_questions(monkeypatch, tmp_path):
    api = _api(monkeypatch, tmp_path)
    _parked(tmp_path)
    rows = _payload(api.list_work_orders("p"))["work_orders"]
    assert rows[0]["status"] == "needs_decision" and rows[0]["eligible"] is False
    assert [q["id"] for q in rows[0]["questions"]] == ["D1", "D2"]
    assert rows[0]["questions"][0]["recommended"] == "half-up"
    assert rows[0]["answers"] == {}


def test_a_pending_order_carries_no_question_fields(monkeypatch, tmp_path):
    api = _api(monkeypatch, tmp_path)
    _parked(tmp_path, status="pending")
    row = _payload(api.list_work_orders("p"))["work_orders"][0]
    assert "questions" not in row


def test_answering_writes_flips_and_logs(monkeypatch, tmp_path):
    api = _api(monkeypatch, tmp_path)
    p = _parked(tmp_path)
    status, _h, body = api.answer_work_order(
        "p", {"file": p.name, "answers": {"D1": "half-up", "D2": "no — keep  rows"}})
    data = json.loads(body.decode())
    assert status == 200, data
    assert data["status"] == "pending" and data["answered"] == ["D1", "D2"]

    text = p.read_text()
    assert "status: pending" in text and "status: needs_decision" not in text
    assert parse_answers_section(text) == {"D1": "half-up", "D2": "no — keep rows"}
    assert "status -> pending — answered via dashboard: D1, D2" in text
    # The questions stay for the record; the audit trail is still last.
    assert "## Decisions needed" in text
    assert text.rstrip().endswith("answered via dashboard: D1, D2")
    # And the picker now sees it as eligible.
    row = _payload(api.list_work_orders("p"))["work_orders"][0]
    assert row["eligible"] is True


def test_a_partial_answer_is_refused_naming_the_gap(monkeypatch, tmp_path):
    api = _api(monkeypatch, tmp_path)
    p = _parked(tmp_path)
    status, _h, body = api.answer_work_order("p", {"file": p.name, "answers": {"D1": "even"}})
    data = json.loads(body.decode())
    assert status == 400 and data["missing"] == ["D2"]
    assert "status: needs_decision" in p.read_text()


def test_only_a_waiting_order_can_be_answered(monkeypatch, tmp_path):
    api = _api(monkeypatch, tmp_path)
    p = _parked(tmp_path, status="in_progress")
    status, _h, body = api.answer_work_order("p", {"file": p.name, "answers": {"D1": "a", "D2": "b"}})
    assert status == 409 and "in_progress" in json.loads(body.decode())["error"]
    assert "status: in_progress" in p.read_text()


def test_a_parked_order_without_readable_questions_says_so(monkeypatch, tmp_path):
    api = _api(monkeypatch, tmp_path)
    p = _parked(tmp_path, questions=False)
    status, _h, body = api.answer_work_order("p", {"file": p.name, "answers": {"D1": "a"}})
    assert status == 409 and "answer it in the file" in json.loads(body.decode())["error"]


def test_bad_requests(monkeypatch, tmp_path):
    api = _api(monkeypatch, tmp_path)
    _parked(tmp_path)
    assert api.answer_work_order("p", {"file": "../escape.md", "answers": {}})[0] == 400
    assert api.answer_work_order("p", {"file": "nope.md", "answers": {}})[0] == 404
    assert api.answer_work_order("p", {"file": "issue-7-round.md", "answers": "D1=a"})[0] == 400
    assert api.answer_work_order("nope", {"file": "issue-7-round.md", "answers": {}})[0] == 400
