"""The work-order's audit trail — one writer, in chronological order.

A work-order carries its own history in a ``## Worker status updates``
section. That section is the **durable** record of what happened to a slice:
it is tracked in git, committed, and pushed, unlike
``ai-queue/operations/mode_runs/`` which is gitignored, has no cleanup, and
had grown to 960 directories by 2026-08-26.

This module exists because two things were wrong with how it was written.

**It read newest-first.** Both writers inserted immediately after the
heading, so a slice picked three times showed::

    - 2026-08-26T17:09:06Z — status -> in_progress — picked by …
    - 2026-08-26T01:47:34Z — status -> in_progress — picked by …
    - 2026-08-26T01:46:32Z — status -> in_progress — picked by …

which is a log running backwards. Entries now append at the **end** of the
section, so it reads top-to-bottom like every other log. Safe to change:
nothing orders on this section — ``halt_detector_consecutive_redo`` reads
the frontmatter ``redo_count`` (since 2026-09-01), and the decision gate
counts ``status -> needs_decision`` flips wherever they sit.

**The note was hardcoded in one writer and rich in the other.**
``work_order_picker`` always wrote "picked by orchestrator
work_order_picker"; ``work_order_finalizer`` wrote "finalized by
orchestrator (reviewer verdict: accept)". The second is the useful shape —
it says *why*, not just *what* — and the first could not express it at all.
``note`` is now the caller's to supply.

That matters beyond tidiness. Three runs of ``issue-2`` logged three
identical "picked" lines and **not one line saying what any of them
concluded** — one spent $1.38 and opened a PR, another spent $0.60
discovering the work was already done. Neither outcome is in the record.
This is the slot that holds it (``plans/0004``).
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

#: The heading the audit trail lives under.
SECTION_HEADING = "## Worker status updates"

#: The placeholder a template leaves behind. An entry goes after it, not
#: before, so the invitation stays at the top of the section.
_PLACEHOLDER = "(Worker appends here)"

_HEADING_RE = re.compile(r"^##\s+Worker status updates\s*$", re.MULTILINE)
_NEXT_HEADING_RE = re.compile(r"^##\s+", re.MULTILINE)


def utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def format_line(new_status: str, note: str, when: str | None = None) -> str:
    """One audit line. ``note`` says *why*; without it the line is just noise."""
    stamp = when or utc_stamp()
    text = f"- {stamp} — status -> {new_status}"
    note = " ".join(str(note or "").split())
    return f"{text} — {note}" if note else text


def append_status_update(
    text: str,
    *,
    new_status: str,
    note: str,
    when: str | None = None,
) -> str:
    """Return ``text`` with one audit line appended to the section.

    Appends at the **end** of the section — before the next ``##`` heading if
    there is one, at the end of the document if not. Creates the section when
    it is missing.
    """
    line = format_line(new_status, note, when)

    match = _HEADING_RE.search(text)
    if match is None:
        body = text.rstrip("\n")
        return f"{body}\n\n{SECTION_HEADING}\n\n{line}\n"

    # Where the section ends: the next '## ' heading, or end of document.
    search_from = match.end()
    following = _NEXT_HEADING_RE.search(text, search_from)
    section_end = following.start() if following else len(text)

    head = text[:search_from]
    section = text[search_from:section_end]
    tail = text[section_end:]

    # Keep the blank line after the heading, drop trailing blanks so the new
    # entry sits directly under the last one rather than after a gap.
    section = section.rstrip("\n")
    if not section.strip():
        # Empty section — a blank line, then the entry.
        return f"{head}\n{line}\n" + (f"\n{tail}" if tail else "")

    return f"{head}{section}\n{line}\n" + (f"\n{tail}" if tail else "")


def has_placeholder(text: str) -> bool:
    """Whether the template's ``(Worker appends here)`` line is still present."""
    return _PLACEHOLDER in text
