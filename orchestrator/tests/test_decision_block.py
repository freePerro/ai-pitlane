"""The one shape a question has (docs/0014 in vscode-orchestrator).

The rule these tests guard: **never guess**. A fence that is not a valid
question list is an error naming why, not an empty list the gate would
silently treat as "asked nothing".
"""
from __future__ import annotations

import pytest

from orchestrator.decision_block import (
    ANSWERS_HEADING,
    NEEDED_HEADING,
    Question,
    count_status_flips,
    flip_status,
    parse_answers_section,
    parse_decision_block,
    parse_needed_section,
    remove_section,
    render_answers_section,
    render_needed_section,
    upsert_section,
)

_BLOCK = (
    "I read the order. Two things are not settled.\n\n"
    "```decision\n"
    '{"questions": [\n'
    '  {"id": "D1", "question": "Round half-up or banker\'s?",\n'
    '   "options": ["half-up", "banker\'s"], "recommended": "half-up"},\n'
    '  {"question": "Backfill existing rows?", "options": ["yes", "no"]}\n'
    "]}\n"
    "```\n"
)


def test_parses_questions_and_assigns_missing_ids():
    qs, err = parse_decision_block(_BLOCK)
    assert err == ""
    assert [q.id for q in qs] == ["D1", "D2"]
    assert qs[0].options == ["half-up", "banker's"]
    assert qs[0].recommended == "half-up"
    assert qs[1].question == "Backfill existing rows?"
    assert qs[1].recommended == ""


def test_survives_newlines_being_collapsed():
    """The implementer's `error` string collapses whitespace; the block
    must still parse from it when the full message is not available."""
    collapsed = " ".join(_BLOCK.split())
    qs, err = parse_decision_block(collapsed)
    assert err == "" and len(qs) == 2


@pytest.mark.parametrize("text,expected", [
    ("", "no decision block"),
    ("I could not finish because the migration is unclear.", "no decision block"),
    ("```decision\n{not json}\n```", "not valid JSON"),
    ('```decision\n{"questions": []}\n```', "no questions list"),
    ('```decision\n{"answers": [1]}\n```', "no questions list"),
    ('```decision\n{"questions": ["just a string"]}\n```', "is not an object"),
    ('```decision\n{"questions": [{"options": ["a"]}]}\n```', "has no text"),
])
def test_never_guesses(text, expected):
    qs, err = parse_decision_block(text)
    assert qs == []
    assert expected in err


def test_caps_the_question_count():
    many = ", ".join(f'{{"question": "q{i}"}}' for i in range(9))
    qs, err = parse_decision_block(f"```decision\n{{\"questions\": [{many}]}}\n```")
    assert qs == [] and "cap is 8" in err


def test_duplicate_or_odd_ids_are_renumbered():
    qs, _ = parse_decision_block(
        '```decision\n{"questions": [{"id": "D1", "question": "a"}, '
        '{"id": "D1", "question": "b"}, {"id": "x", "question": "c"}]}\n```')
    assert [q.id for q in qs] == ["D1", "D2", "D3"]


def test_needed_section_round_trips_exactly():
    qs, _ = parse_decision_block(_BLOCK)
    section = render_needed_section(qs, where_to_answer="use the dashboard")
    assert section.startswith(NEEDED_HEADING)
    assert "### D1 — Round half-up or banker's?" in section
    assert "← the implementer would pick this" in section
    assert "use the dashboard" in section
    assert parse_needed_section(section) == qs


def test_answers_round_trip_and_tolerate_hand_edits():
    section = render_answers_section({"D1": "half-up", "D2": "no,  keep\nrows"})
    assert section.startswith(ANSWERS_HEADING)
    assert parse_answers_section(section) == {"D1": "half-up", "D2": "no, keep rows"}
    # A human typing by hand: no bullet, an em-dash, lower-case id.
    hand = f"{ANSWERS_HEADING}\n\nd1 — half-up\nD2: yes\n\n## Next\n\nD3: not an answer\n"
    assert parse_answers_section(hand) == {"D1": "half-up", "D2": "yes"}


_DOC = (
    "---\nslice_id: wo-1\nstatus: in_progress\n---\n\n# WO-1\n\n"
    "## Goal\n\nSomething.\n\n"
    "## Worker status updates\n\n- 2026-08-26T00:00:00Z — status -> in_progress — picked\n"
)


def test_upsert_lands_before_the_audit_trail_and_replaces_itself():
    once = upsert_section(_DOC, f"{NEEDED_HEADING}\n\nfirst\n")
    assert once.index(NEEDED_HEADING) < once.index("## Worker status updates")
    assert once.index("## Goal") < once.index(NEEDED_HEADING)
    twice = upsert_section(once, f"{NEEDED_HEADING}\n\nsecond\n")
    assert twice.count(NEEDED_HEADING) == 1
    assert "first" not in twice and "second" in twice
    # The audit trail is untouched by either write.
    assert twice.endswith("picked\n")


def test_upsert_appends_when_there_is_no_audit_trail():
    doc = "---\nstatus: pending\n---\n\n# X\n\n## Goal\n\ng\n"
    out = upsert_section(doc, f"{ANSWERS_HEADING}\n\n- D1: a\n")
    assert out.endswith("- D1: a\n") and out.count("## Goal") == 1


def test_remove_section():
    doc = upsert_section(_DOC, f"{NEEDED_HEADING}\n\nq\n")
    assert NEEDED_HEADING not in remove_section(doc, NEEDED_HEADING)
    assert remove_section(_DOC, NEEDED_HEADING) == _DOC


def test_flip_status_rewrites_any_status_and_refuses_none():
    assert "status: needs_decision" in flip_status(_DOC, "needs_decision")
    assert flip_status(_DOC, "needs_decision").count("status:") == 1
    with pytest.raises(ValueError):
        flip_status("# no frontmatter\n", "pending")


def test_count_status_flips_reads_the_audit_trail():
    doc = _DOC + "- t — status -> needs_decision — asked\n- t — status -> pending — answered\n"
    assert count_status_flips(doc, "needs_decision") == 1
    assert count_status_flips(doc, "pending") == 1
    assert count_status_flips(doc, "blocked") == 0


def test_question_to_dict_is_json_shaped():
    q = Question(id="D1", question="q", options=["a"], recommended="a")
    assert q.to_dict() == {"id": "D1", "question": "q", "options": ["a"], "recommended": "a"}
