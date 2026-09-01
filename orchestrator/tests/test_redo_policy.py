"""The redo verdict, decided 2026-09-01 (Doug: "default 1").

Pure-function tests over :mod:`orchestrator.redo_policy`. Each names the
mutation that turns it red:

* ``decide`` maps redo → accepted (the pre-2026-09-01 bug) → the first test;
* drop the ``max_redos`` check → the second redo re-queues;
* drop the fingerprint check → a repeated reason re-queues;
* drop the spend check → an over-budget redo re-queues;
* ``apply`` stops bumping ``redo_count`` → the counter test;
* ``upsert_feedback_section`` appends at the end → the "top of the body" test.
"""
from __future__ import annotations

from orchestrator import redo_policy as rp
from orchestrator.work_order_log import SECTION_HEADING

WO = (
    "---\nslice_id: wo-007\nstatus: in_progress\npriority: 100\ndepends_on: []\n---\n"
    "# wo-007 — bulk tag customers\n\n## Goal\n\nTag them.\n\n## Acceptance\n\n- tests pass\n\n"
    f"{SECTION_HEADING}\n\n- 2026-09-01T00:00:00Z — status -> in_progress — picked by orchestrator work_order_picker\n"
)


# ── decide ───────────────────────────────────────────────────────────────


def test_a_first_redo_requeues_the_same_order():
    d = rp.decide("redo", "missing tests for the empty-list case", fields={})
    assert d.action == "requeued" and d.new_status == "pending"
    assert d.redo_count == 1 and d.max_redos == 1 and d.bound == ""


def test_the_second_redo_blocks_by_default():
    d = rp.decide("redo", "still missing tests", fields={"redo_count": "1"})
    assert d.action == "blocked" and d.new_status == "blocked" and d.bound == "max_redos"


def test_max_redos_zero_is_the_manual_policy():
    d = rp.decide("redo", "anything", fields={}, max_redos=0)
    assert d.action == "blocked" and d.bound == "max_redos"


def test_raising_max_redos_allows_more_rounds():
    d = rp.decide("redo", "round two", fields={"redo_count": "1"}, max_redos=3)
    assert d.action == "requeued" and d.redo_count == 2


def test_the_same_reason_twice_is_a_loop_not_progress():
    reason = "[claude-haiku-4-5, 12.3s] returns a+b for strings too"
    first = rp.fingerprint_reason(reason)
    again = "[claude-opus-5, 40.1s]   Returns a+b for strings   too"
    assert rp.fingerprint_reason(again) == first, "timing prefix, case and whitespace do not count"
    d = rp.decide("redo", again, fields={"redo_count": "1", "last_redo_fingerprint": first}, max_redos=5)
    assert d.action == "blocked" and d.bound == "same_reason"


def test_a_new_reason_is_progress():
    d = rp.decide("redo", "now the docstring is wrong",
                  fields={"redo_count": "1", "last_redo_fingerprint": rp.fingerprint_reason("old")},
                  max_redos=5)
    assert d.action == "requeued"


def test_the_spend_bound_reads_accumulated_plus_this_run():
    fields = {"spent_usd": "4.50"}
    assert rp.decide("redo", "r", fields=fields, max_spend_usd=5.0, run_cost_usd=0.40).action == "requeued"
    d = rp.decide("redo", "r", fields=fields, max_spend_usd=5.0, run_cost_usd=0.60)
    assert d.action == "blocked" and d.bound == "spend" and "$5.1000" in d.detail


def test_spend_bound_off_by_default():
    assert rp.decide("redo", "r", fields={"spent_usd": "999"}, run_cost_usd=999).action == "requeued"


def test_blocked_never_requeues_and_accept_is_left_alone():
    b = rp.decide("blocked", "endpoint down", fields={})
    assert b.action == "blocked" and b.bound == "verdict" and b.new_status == "blocked"
    a = rp.decide("accept", "fine", fields={"redo_count": "1"})
    assert a.action == "accepted" and a.new_status is None and a.redo_count == 1
    assert rp.decide("", "", fields={}).action == "none"
    assert rp.decide("unknown", "", fields={}).action == "none"


# ── apply ────────────────────────────────────────────────────────────────


def test_apply_requeue_writes_counters_feedback_status_and_one_audit_line():
    d = rp.decide("redo", "missing tests for the empty-list case", fields={})
    out = rp.apply(WO, d, reviewer="audit_claude", reason="missing tests for the empty-list case",
                   redo_scope="tests/test_tags.py: add the [] case", commit_sha="3f2a1c9deadbeef",
                   run_cost_usd=0.42, when="2026-09-01T01:00:00Z")
    fields = rp.read_frontmatter_fields(out)
    assert fields["status"] == "pending"
    assert fields["redo_count"] == "1"
    assert fields["last_verdict"] == "redo"
    assert fields["last_verdict_sha"] == "3f2a1c9dea"
    assert fields["spent_usd"] == "0.4200"
    assert fields["last_redo_fingerprint"] == rp.fingerprint_reason("missing tests for the empty-list case")
    # the picker's own fields survive untouched
    assert fields["priority"] == "100" and fields["depends_on"] == "[]"
    # one audit line, at the end of the log, naming reviewer, commit and count
    log = out[out.index(SECTION_HEADING):]
    assert log.count("\n- ") == 2
    assert "status -> pending — redo 1/1 by audit_claude on 3f2a1c9dea: missing tests" in log
    # the feedback section carries reason and scope
    assert "redo 1/1: missing tests for the empty-list case" in out
    assert "scope: tests/test_tags.py: add the [] case" in out


def test_feedback_section_lands_at_the_top_of_the_body_not_the_end():
    d = rp.decide("redo", "r1", fields={})
    out = rp.apply(WO, d, reviewer="rev", reason="r1", when="2026-09-01T01:00:00Z")
    body = out.split("---\n", 2)[2]
    title_at = body.index("# wo-007")
    feedback_at = body.index(rp.FEEDBACK_HEADING)
    goal_at = body.index("## Goal")
    assert title_at < feedback_at < goal_at, "right after the title, before the first section"


def test_feedback_window_keeps_the_newest_entries_first():
    text = WO
    for i in range(4):
        fields = rp.read_frontmatter_fields(text)
        d = rp.decide("redo", f"reason {i}", fields=fields, max_redos=10)
        text = rp.apply(text, d, reviewer="rev", reason=f"reason {i}", feedback_window=3,
                        when=f"2026-09-01T0{i}:00:00Z")
    entries = rp.feedback_entries(text)
    assert len(entries) == 3
    assert "reason 3" in entries[0] and "reason 1" in entries[2] and "reason 0" not in text.split(SECTION_HEADING)[0]
    assert rp.read_frontmatter_fields(text)["redo_count"] == "4"
    assert text.count(rp.FEEDBACK_HEADING) == 1, "replaced in place, not appended again"


def test_apply_blocked_names_the_bound_and_keeps_the_count():
    once = rp.set_frontmatter_field(WO, "redo_count", 1)
    d = rp.decide("redo", "still wrong", fields=rp.read_frontmatter_fields(once))
    out = rp.apply(once, d, reviewer="audit_claude", reason="still wrong", when="2026-09-01T02:00:00Z")
    fields = rp.read_frontmatter_fields(out)
    assert fields["status"] == "blocked"
    assert fields["redo_count"] == "1", "a blocked redo is not counted as a redo that happened"
    assert "status -> blocked — blocked after reviewer verdict redo by audit_claude — redo 2 would exceed max_redos 1" in out
    assert "a human decides whether to re-queue" in out
    assert rp.FEEDBACK_HEADING not in out, "a blocked order gets no new feedback entry to act on"


def test_apply_accept_records_only_counters():
    d = rp.decide("accept", "fine", fields={})
    out = rp.apply(WO, d, reviewer="rev", reason="fine", run_cost_usd=1.25)
    fields = rp.read_frontmatter_fields(out)
    assert fields["status"] == "in_progress", "landing is the finalizer's job"
    assert fields["last_verdict"] == "accept" and fields["spent_usd"] == "1.2500"
    assert out.count("\n- ") == WO.count("\n- "), "no audit line for a plain accept"


# ── the counters ─────────────────────────────────────────────────────────


def test_bump_attempts_counts_every_pick():
    once = rp.bump_attempts(WO)
    twice = rp.bump_attempts(once)
    assert rp.read_frontmatter_fields(once)["attempts"] == "1"
    assert rp.read_frontmatter_fields(twice)["attempts"] == "2"
    assert rp.read_frontmatter_fields(twice)["status"] == "in_progress"


def test_set_frontmatter_field_replaces_or_inserts_and_never_touches_the_body():
    out = rp.set_frontmatter_field(WO, "priority", 10)
    assert "priority: 10\n" in out and "priority: 100" not in out
    out = rp.set_frontmatter_field(out, "spent_usd", "0.5000")
    assert out.split("---\n")[1].rstrip().endswith("spent_usd: 0.5000")
    assert out.split("---\n", 2)[2] == WO.split("---\n", 2)[2]


# ── hardening from the pre-commit audit (2026-09-01) ─────────────────────


def test_only_cli_reviews_timing_prefix_is_stripped():
    assert rp.normalize_reason("[claude-opus-5, 38.2s] two plain locals") == "two plain locals"
    assert rp.normalize_reason("[tests/test_x.py] missing case") == "[tests/test_x.py] missing case", (
        "a bracketed path is content, not timing")
    assert rp.fingerprint_reason("") == rp.fingerprint_reason("   "), "two empty reasons trip same_reason"


def test_a_value_with_a_backreference_is_written_literally():
    out = rp.set_frontmatter_field(WO, "last_verdict", r"weird \1 value")
    assert r"last_verdict: weird \1 value" in out


def test_frontmatter_closed_at_end_of_file_still_parses():
    text = "---\nslice_id: x\nstatus: pending\n---"
    assert rp.read_frontmatter_fields(text)["status"] == "pending"
    assert "attempts: 1" in rp.bump_attempts(text)
