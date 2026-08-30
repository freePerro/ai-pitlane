"""Guards for the work-order audit trail.

Two defects, both visible in a real work-order on 2026-08-26:

* **The log ran backwards.** Both writers inserted immediately after the
  heading, so `issue-2` showed 17:09 above 01:47 above 01:46.
* **The note was hardcoded in one writer.** `work_order_picker` could only
  ever say "picked by orchestrator work_order_picker"; `work_order_finalizer`
  said "finalized by orchestrator (reviewer verdict: accept)". The second is
  the useful shape and the first could not express it.

Neither was pinned by a test — flipping the order broke nothing in the suite,
which is why these exist.
"""
from __future__ import annotations

from orchestrator.work_order_log import (
    SECTION_HEADING,
    append_status_update,
    format_line,
)


def _entries(text: str) -> list[str]:
    """The audit lines, in document order."""
    out, seen_heading = [], False
    for line in text.splitlines():
        if line.strip() == SECTION_HEADING:
            seen_heading = True
            continue
        if seen_heading and line.startswith("## "):
            break
        if seen_heading and line.startswith("- "):
            out.append(line)
    return out


def _doc(*entries: str, trailing_section: bool = False) -> str:
    body = "---\nslice_id: x\nstatus: pending\n---\n\n# Title\n\n"
    body += f"{SECTION_HEADING}\n\n"
    for e in entries:
        body += e + "\n"
    if trailing_section:
        body += "\n## Notes\n\nsomething after\n"
    return body


# ── the ordering guard ───────────────────────────────────────────────


def test_entries_append_in_chronological_order():
    """The defect, as a test.

    Fails against the old implementation, which inserted after the heading
    and therefore produced a log that read newest-first.
    """
    doc = _doc("- 2026-08-26T01:00:00Z — status -> in_progress — first")
    doc = append_status_update(doc, new_status="in_progress",
                               note="second", when="2026-08-26T02:00:00Z")
    doc = append_status_update(doc, new_status="merged",
                               note="third", when="2026-08-26T03:00:00Z")

    stamps = [e.split(" — ")[0] for e in _entries(doc)]
    assert stamps == sorted(stamps), f"the log is not chronological: {stamps}"
    assert "first" in _entries(doc)[0]
    assert "third" in _entries(doc)[-1]


def test_a_following_section_is_not_disturbed():
    """The section boundary matters: appending must not land in ## Notes."""
    doc = _doc("- 2026-08-26T01:00:00Z — status -> in_progress — first",
               trailing_section=True)
    out = append_status_update(doc, new_status="merged", note="second",
                               when="2026-08-26T02:00:00Z")

    assert len(_entries(out)) == 2, "the new entry left the section"
    assert out.index("## Notes") > out.index("second"), (
        "the entry must go before the next heading, not after it")
    assert "something after" in out


def test_the_section_is_created_when_missing():
    doc = "---\nslice_id: x\nstatus: pending\n---\n\n# Title\n"
    out = append_status_update(doc, new_status="in_progress", note="picked",
                               when="2026-08-26T01:00:00Z")
    assert SECTION_HEADING in out
    assert len(_entries(out)) == 1


def test_an_empty_section_gets_its_first_entry():
    out = append_status_update(_doc(), new_status="in_progress", note="picked",
                               when="2026-08-26T01:00:00Z")
    assert len(_entries(out)) == 1
    assert SECTION_HEADING in out


def test_appending_repeatedly_does_not_duplicate_the_heading():
    doc = _doc()
    for i in range(4):
        doc = append_status_update(doc, new_status="in_progress",
                                   note=f"pass {i}",
                                   when=f"2026-08-26T0{i}:00:00Z")
    assert doc.count(SECTION_HEADING) == 1
    assert len(_entries(doc)) == 4


# ── the note guard ───────────────────────────────────────────────────


def test_the_note_says_why_not_just_what():
    """The finalizer's shape, now available to every caller."""
    line = format_line("merged", "squashed into main as c15a494 via PR #1",
                       when="2026-08-26T02:00:00Z")
    assert "status -> merged" in line
    assert "PR #1" in line, "the caller's reason must survive into the log"


def test_an_empty_note_leaves_no_dangling_separator():
    line = format_line("merged", "", when="2026-08-26T02:00:00Z")
    assert not line.rstrip().endswith("—"), f"dangling separator: {line!r}"
    assert "status -> merged" in line


def test_a_multiline_note_stays_on_one_line():
    """An agent's explanation may contain newlines; a log entry may not."""
    line = format_line("blocked", "line one\nline two", when="2026-08-26T02:00:00Z")
    assert "\n" not in line
    assert "line one line two" in line


# ── the reader still works ───────────────────────────────────────────


def test_the_redo_detector_still_counts_entries_after_the_reorder():
    """Order changed; the only reader counts, so it must be unaffected.

    Checked before changing the order rather than after, but pinned here so
    a future change to the section's shape cannot silently break the halt
    detector that reads it.
    """
    import re

    doc = _doc()
    for i in range(3):
        doc = append_status_update(doc, new_status="in_progress",
                                   note=f"pass {i}",
                                   when=f"2026-08-26T0{i}:00:00Z")

    # The detector's own regexes, from halt_detector_consecutive_redo.
    heading = re.compile(r"^##\s+Worker status updates\s*$", re.MULTILINE)
    next_section = re.compile(r"^##\s+", re.MULTILINE)
    m = heading.search(doc)
    assert m is not None
    nxt = next_section.search(doc, m.end())
    section = doc[m.end():nxt.start() if nxt else len(doc)]
    assert len([ln for ln in section.splitlines() if ln.startswith("- ")]) == 3


def test_both_writers_produce_the_same_shape():
    """Picker and finalizer used to have independent copies of this logic."""
    from orchestrator.agents.plugins.primitive_work_order_finalizer import (
        _append_status_update_line,
    )

    doc = _doc()
    out = _append_status_update_line(doc, "merged", "slice-x", "accept")
    entries = _entries(out)
    assert len(entries) == 1
    assert "status -> merged" in entries[0]
    assert "reviewer verdict: accept" in entries[0]
