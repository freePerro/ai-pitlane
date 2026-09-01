"""The finalizer's status-update line carries the reviewer's reason (2026-09-01).

Plan 0004 made ``## Worker status updates`` the durable record of a slice. Until
now the finalizer wrote only the verdict *label* there — the reason went to the
Manifest, where the next dispatch does not look. Mutation: drop the ``reason``
argument from ``_append_status_update_line`` → the first test fails.
"""
from __future__ import annotations

from orchestrator.agents.plugins.primitive_work_order_finalizer import (
    _REASON_IN_NOTE_MAX,
    _append_status_update_line,
)
from orchestrator.work_order_log import SECTION_HEADING

BASE = f"---\nstatus: pending\n---\n# S1\n\n{SECTION_HEADING}\n"


def _appended(text: str) -> str:
    assert text.startswith(BASE.rstrip("\n"))
    return text[len(BASE.rstrip("\n")):]


def test_the_reviewers_reason_reaches_the_status_update():
    out = _append_status_update_line(
        BASE, "ready_for_review", "S1", "redo", "missing tests for\n   the new branch",
    )
    tail = _appended(out)
    assert "(reviewer verdict: redo; reason: missing tests for the new branch)" in tail
    assert "missing tests for the new branch" in tail and "for\n" not in tail, (
        "newlines inside the reason are collapsed — one entry, one line")


def test_no_reason_keeps_the_old_note_exactly():
    out = _append_status_update_line(BASE, "ready_for_review", "S1", "accept")
    tail = _appended(out)
    assert "finalized by orchestrator (reviewer verdict: accept)" in tail
    assert "; reason:" not in tail


def test_a_long_reason_is_capped_and_says_so():
    out = _append_status_update_line(BASE, "blocked", "S1", "blocked", "x" * 1000)
    tail = _appended(out)
    assert "…" in tail
    assert len(tail) <= _REASON_IN_NOTE_MAX + 120, "timestamp + prefix + capped reason, nothing else"
