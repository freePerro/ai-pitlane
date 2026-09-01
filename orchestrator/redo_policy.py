"""What a reviewer's ``redo`` verdict does to a work-order — one implementation.

Decided 2026-09-01 (Doug: "default 1"). Until then a ``redo`` was mapped to the
same terminal status as ``accept`` by the only plugin that handled it, the
production graph stranded the order at ``in_progress`` when its audit gate
refused the push, and nothing counted how often a slice had been sent back.

The semantics, as built:

* ``redo`` **re-queues the same work-order** (``status: pending``) with the
  reviewer's reason and ``redo_scope`` written at the *top* of the body under
  ``## Reviewer feedback``, so the next attempt reads it first. The loop is
  across dispatch ticks — a re-queued order still waits for ``drain`` or the
  Launch button; nothing here dispatches.
* It is **bounded three ways**, and the bound that stopped it is named:
  ``max_redos`` (default **1** — Google's review study puts >80 % of changes at
  ≤1 iteration, and Olausson et al. found a second repair round on the same
  draft worth less than a fresh attempt); ``same_reason`` (the same critique
  twice is a loop, whatever the counter says — the OpenHands / Reflexion rule);
  ``spend`` (``max_redo_spend_usd`` over the slice's accumulated ``spent_usd``,
  0 = off; the project's daily cap still gates every dispatch).
* At a bound the order becomes ``status: blocked`` **for a human** — nobody in
  the field escalates a stuck loop to another model automatically.
* ``blocked`` never re-queues (Temporal's non-retryable class).
* **Counters live on the unit** (Airflow ``try_number``): frontmatter
  ``redo_count`` (bumped here), ``attempts`` (bumped by the picker on every
  pick — a crash loop shows as attempts without redos), ``spent_usd``,
  ``last_verdict``, ``last_verdict_sha``, ``last_redo_fingerprint``.

Pure functions over the work-order text. The plugin and the finalizer call
these; neither re-implements them.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any

from orchestrator.work_order_log import append_status_update, utc_stamp

FEEDBACK_HEADING = "## Reviewer feedback"
DEFAULT_MAX_REDOS = 1
DEFAULT_FEEDBACK_WINDOW = 3
REASON_MAX_CHARS = 600

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---[ \t]*(?:\n|\Z)", re.DOTALL)
_STATUS_LINE = re.compile(r"^(status:\s*)\S+\s*$", re.MULTILINE)
# cli_review prefixes its reason with "[model, 12.3s] " — timing noise that
# would defeat the same-reason check. Only that shape (a comma and a seconds
# figure) is stripped; "[tests/test_x.py] …" is content and stays.
_TIMING_PREFIX = re.compile(r"^\[[^\],]{0,60},\s*[\d.]+s\]\s*")
_NEXT_SECTION = re.compile(r"^##\s+", re.MULTILINE)

TERMINAL_STATUSES = frozenset({"ready_for_review", "merged", "completed", "complete"})


# ── frontmatter ──────────────────────────────────────────────────────────


def read_frontmatter_fields(text: str) -> dict[str, str]:
    """``key: value`` scalars from the frontmatter block, as strings."""
    m = _FRONTMATTER_RE.match(text or "")
    if not m:
        return {}
    out: dict[str, str] = {}
    for line in m.group(1).splitlines():
        if not line.strip() or line.lstrip().startswith("#") or ":" not in line:
            continue
        key, _, value = line.partition(":")
        out[key.strip()] = value.strip()
    return out


def set_frontmatter_field(text: str, key: str, value: Any) -> str:
    """Set ``key: value`` in the frontmatter, replacing the line if present or
    inserting it before the closing ``---``. Raises when there is no block."""
    m = _FRONTMATTER_RE.match(text or "")
    if not m:
        raise ValueError("work-order has no frontmatter block")
    block = m.group(1)
    line_re = re.compile(rf"^{re.escape(key)}:.*$", re.MULTILINE)
    rendered = f"{key}: {value}"
    if line_re.search(block):
        # A callable replacement: ``rendered`` is data, not an re template,
        # so a value containing ``\1`` cannot raise or expand.
        new_block = line_re.sub(lambda _m: rendered, block, count=1)
    else:
        new_block = block + "\n" + rendered
    return text[: m.start(1)] + new_block + text[m.end(1):]


def _int_field(fields: dict[str, str], key: str) -> int:
    try:
        return int(str(fields.get(key, "0")).strip().strip("\"'") or 0)
    except ValueError:
        return 0


def _float_field(fields: dict[str, str], key: str) -> float:
    try:
        return float(str(fields.get(key, "0")).strip().strip("\"'") or 0.0)
    except ValueError:
        return 0.0


def bump_attempts(text: str) -> str:
    """The picker's counter: every pick is an attempt, redo or not."""
    fields = read_frontmatter_fields(text)
    return set_frontmatter_field(text, "attempts", _int_field(fields, "attempts") + 1)


# ── the reason ───────────────────────────────────────────────────────────


def normalize_reason(reason: str) -> str:
    flat = " ".join(str(reason or "").split())
    flat = _TIMING_PREFIX.sub("", flat)
    return flat[:REASON_MAX_CHARS]


def fingerprint_reason(reason: str) -> str:
    """Twelve hex chars that are equal for two reasons that say the same thing
    (modulo whitespace, case and cli_review's timing prefix)."""
    norm = normalize_reason(reason).lower()
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()[:12]


# ── the decision ─────────────────────────────────────────────────────────


@dataclass(frozen=True)
class RedoDecision:
    """What to do with the work-order, and why."""

    verdict: str                 # accept | redo | blocked | none
    action: str                  # accepted | requeued | blocked | none
    bound: str = ""              # "" | max_redos | same_reason | spend | verdict
    redo_count: int = 0          # after this decision
    max_redos: int = DEFAULT_MAX_REDOS
    detail: str = ""

    @property
    def new_status(self) -> str | None:
        return {"requeued": "pending", "blocked": "blocked"}.get(self.action)


def decide(
    verdict: str,
    reason: str,
    *,
    fields: dict[str, str],
    max_redos: int = DEFAULT_MAX_REDOS,
    max_spend_usd: float = 0.0,
    run_cost_usd: float = 0.0,
) -> RedoDecision:
    """Pure: the verdict plus the order's counters in, the decision out.

    Two empty reasons fingerprint alike and trip ``same_reason`` — a reviewer
    that sends work back twice without saying why is not making progress.
    """
    verdict = str(verdict or "").strip().lower()
    redo_count = _int_field(fields, "redo_count")
    max_redos = max(0, int(max_redos))
    if verdict == "accept":
        return RedoDecision("accept", "accepted", redo_count=redo_count, max_redos=max_redos)
    if verdict == "blocked":
        return RedoDecision(
            "blocked", "blocked", bound="verdict", redo_count=redo_count,
            max_redos=max_redos, detail="reviewer verdict blocked — never re-queued",
        )
    if verdict != "redo":
        return RedoDecision(verdict or "none", "none", redo_count=redo_count, max_redos=max_redos)

    if redo_count >= max_redos:
        return RedoDecision(
            "redo", "blocked", bound="max_redos", redo_count=redo_count, max_redos=max_redos,
            detail=f"redo {redo_count + 1} would exceed max_redos {max_redos}",
        )
    fp = fingerprint_reason(reason)
    if fp and fp == str(fields.get("last_redo_fingerprint", "")).strip():
        return RedoDecision(
            "redo", "blocked", bound="same_reason", redo_count=redo_count, max_redos=max_redos,
            detail="the reviewer gave the same reason as the previous redo — a loop, not progress",
        )
    if max_spend_usd > 0:
        spent = _float_field(fields, "spent_usd") + max(0.0, float(run_cost_usd or 0.0))
        if spent >= max_spend_usd:
            return RedoDecision(
                "redo", "blocked", bound="spend", redo_count=redo_count, max_redos=max_redos,
                detail=f"spent ${spent:.4f} of the ${max_spend_usd:.2f} redo budget",
            )
    return RedoDecision(
        "redo", "requeued", redo_count=redo_count + 1, max_redos=max_redos,
        detail=f"redo {redo_count + 1}/{max_redos}",
    )


# ── the feedback section ─────────────────────────────────────────────────


def _section_span(text: str, heading: str) -> tuple[int | None, int]:
    m = re.compile(rf"^{re.escape(heading)}\s*$", re.MULTILINE).search(text)
    if not m:
        return None, 0
    nxt = _NEXT_SECTION.search(text, m.end())
    return m.start(), (nxt.start() if nxt else len(text))


def feedback_entries(text: str) -> list[str]:
    """The bullet entries already under ``## Reviewer feedback``, newest first."""
    start, end = _section_span(text, FEEDBACK_HEADING)
    if start is None:
        return []
    entries: list[str] = []
    for raw in text[start:end].splitlines()[1:]:
        if raw.startswith("- "):
            entries.append(raw)
        elif raw.startswith("  ") and entries:
            entries[-1] += "\n" + raw
    return entries


def render_feedback_entry(
    *, reviewer: str, commit_sha: str, redo_count: int, max_redos: int,
    reason: str, redo_scope: str = "", when: str | None = None,
) -> str:
    stamp = when or utc_stamp()
    sha = (commit_sha or "")[:10]
    head = (
        f"- {stamp} — {reviewer or 'reviewer'}"
        + (f" on `{sha}`" if sha else "")
        + f" — redo {redo_count}/{max_redos}: {normalize_reason(reason) or '(no reason given)'}"
    )
    scope = " ".join(str(redo_scope or "").split())
    if scope:
        head += f"\n  scope: {scope[:REASON_MAX_CHARS]}"
    return head


def upsert_feedback_section(text: str, entries: list[str]) -> str:
    """Write ``## Reviewer feedback`` at the **top of the body** — after the
    frontmatter and the ``# `` title if there is one — replacing an existing
    section in place. Newest entry first; the caller decides the window."""
    intro = (
        "_A prior reviewer sent this work-order back. Address the newest entry "
        "first and say what changed. The commit named is the one it judged; it "
        "may not exist in your checkout (an unpushed attempt is reset by the "
        "next sync), so treat this as a fresh attempt that must answer the "
        "feedback._"
    )
    block = FEEDBACK_HEADING + "\n\n" + intro + "\n\n" + "\n".join(entries) + "\n"
    start, end = _section_span(text, FEEDBACK_HEADING)
    if start is not None:
        return text[:start] + block + ("\n" if end < len(text) else "") + text[end:]
    m = _FRONTMATTER_RE.match(text)
    body_start = m.end() if m else 0
    title = re.compile(r"^# .*$", re.MULTILINE).search(text, body_start)
    if title and not text[body_start:title.start()].strip():
        insert_at = title.end()
        return text[:insert_at] + "\n\n" + block + "\n" + text[insert_at:].lstrip("\n")
    return text[:body_start] + block + "\n" + text[body_start:].lstrip("\n")


# ── apply ────────────────────────────────────────────────────────────────


def apply(
    text: str,
    decision: RedoDecision,
    *,
    reviewer: str,
    reason: str,
    redo_scope: str = "",
    commit_sha: str = "",
    run_cost_usd: float = 0.0,
    feedback_window: int = DEFAULT_FEEDBACK_WINDOW,
    when: str | None = None,
) -> str:
    """Return the work-order text with the decision applied: counters,
    feedback section, status flip and one audit line. Never raises on a
    missing status line — the audit line still lands."""
    fields = read_frontmatter_fields(text)
    stamp = when or utc_stamp()
    spent = _float_field(fields, "spent_usd") + max(0.0, float(run_cost_usd or 0.0))
    text = set_frontmatter_field(text, "spent_usd", f"{spent:.4f}")
    text = set_frontmatter_field(text, "last_verdict", decision.verdict)
    if commit_sha:
        text = set_frontmatter_field(text, "last_verdict_sha", commit_sha[:10])

    if decision.action == "requeued":
        text = set_frontmatter_field(text, "redo_count", decision.redo_count)
        text = set_frontmatter_field(text, "last_redo_fingerprint", fingerprint_reason(reason))
        entry = render_feedback_entry(
            reviewer=reviewer, commit_sha=commit_sha, redo_count=decision.redo_count,
            max_redos=decision.max_redos, reason=reason, redo_scope=redo_scope, when=stamp,
        )
        window = max(1, int(feedback_window))
        text = upsert_feedback_section(text, [entry, *feedback_entries(text)][:window])
        note = (
            f"redo {decision.redo_count}/{decision.max_redos} by {reviewer or 'reviewer'}"
            + (f" on {commit_sha[:10]}" if commit_sha else "")
            + f": {normalize_reason(reason)[:240] or '(no reason given)'}"
        )
        text = _flip(text, "pending")
        return append_status_update(text, new_status="pending", note=note, when=stamp)

    if decision.action == "blocked":
        why = decision.detail or decision.bound
        note = (
            f"blocked after reviewer verdict {decision.verdict} by {reviewer or 'reviewer'}"
            + (f" on {commit_sha[:10]}" if commit_sha else "")
            + f" — {why}"
            + (f": {normalize_reason(reason)[:240]}" if reason else "")
            + " — a human decides whether to re-queue"
        )
        text = _flip(text, "blocked")
        return append_status_update(text, new_status="blocked", note=note, when=stamp)

    return text


def _flip(text: str, new_status: str) -> str:
    if _STATUS_LINE.search(text):
        return _STATUS_LINE.sub(rf"\g<1>{new_status}", text, count=1)
    return set_frontmatter_field(text, "status", new_status)
