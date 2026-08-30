"""Deterministic supervisor classifier — replaces the Claude-based
supervisor_claude_cron classifier with pure Python.

The previous implementation spawned ``claude --print`` every 10 minutes
(~144 dispatches/day) to classify beacon state as HEALTHY /
STUCK_RECOVERABLE / STUCK_NEEDS_HUMAN / UNKNOWN. That was one of the
most expensive design decisions in the orchestrator: classification of
file state is deterministic, and paying an LLM to do it was pure waste.

This module does the same classification with zero LLM calls. Called
from supervisor_claude_cron.py's main() after the beacon + git log +
journalctl are collected as plain strings. ~100x cheaper; faster;
more predictable; easier to test. When the classifier genuinely can't
match a pattern (rare), it returns ``UNKNOWN`` with ``Action.ALERT``
and the supervisor driver can optionally escalate to one Claude call
— but that escalation is the operator's decision, not the default.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum


class Verdict(str, Enum):
    HEALTHY = "HEALTHY"
    STUCK_RECOVERABLE = "STUCK_RECOVERABLE"
    STUCK_NEEDS_HUMAN = "STUCK_NEEDS_HUMAN"
    UNKNOWN = "UNKNOWN"


class Action(str, Enum):
    NOOP = "noop"
    UNBLOCK = "unblock"
    ALERT = "alert"


@dataclass(frozen=True)
class Classification:
    verdict: Verdict
    action: Action
    reason: str
    recovery_state: str | None = None
    matched_commit_sha: str | None = None


_VALID_STATES = frozenset({
    "ready_for_claude",
    "ready_for_codex",
    "ready_for_reviewer",
    "claude_in_progress",
    "codex_in_progress",
    "reviewer_in_progress",
    "blocked",
    "arbitration_required",
    "sprint_complete",
    "audit_fix_in_progress",
    "sprint_dispatch_in_progress",
})

_DANGEROUS_BLOCKER_PATTERNS = (
    "stall-watchdog",
    "push failed",
    "could not resolve",
    "redo-loop",
    "circuit-breaker",
    "baseline_stale",
    "baseline stale",
    "arbitration",
    "max_commits",
    "max_tokens",
    "max_dollars",
    "supervisor_halt",
    "awaiting_supervisor",
    "rethinking_approach",
)

_TOKEN_REGEXES = (
    re.compile(r"\b(?:fix|feat|chore|docs)\([a-z0-9._-]+\)", re.IGNORECASE),
    re.compile(r"\bslice\s+[a-z0-9._-]+\b", re.IGNORECASE),
    re.compile(r"\bd\d{1,3}\b", re.IGNORECASE),
    re.compile(r"\bss\d+[a-z]?(?:-[a-z0-9]+)?\b", re.IGNORECASE),
)


def _get_beacon_field(beacon_text: str, field: str) -> str | None:
    pattern = rf"^-\s*{re.escape(field)}:\s*`([^`]*)`"
    m = re.search(pattern, beacon_text, re.MULTILINE)
    return m.group(1).strip() if m else None


def _parse_iso_utc(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None


def _extract_tokens(blocker: str) -> list[str]:
    """All unique tokens (case-preserved) that could name a
    conventional-commit scope, slice ID, D-item, or SS-slice."""
    seen: set[str] = set()
    tokens: list[str] = []
    for regex in _TOKEN_REGEXES:
        for match in regex.finditer(blocker):
            token = match.group(0)
            key = token.lower()
            if key not in seen:
                seen.add(key)
                tokens.append(token)
    return tokens


def _extract_tokens_with_patterns(
    blocker: str, token_regexes: tuple[re.Pattern[str], ...],
) -> list[str]:
    """Token extraction variant that uses caller-provided regexes."""
    seen: set[str] = set()
    tokens: list[str] = []
    for regex in token_regexes:
        for match in regex.finditer(blocker):
            token = match.group(0)
            key = token.lower()
            if key not in seen:
                seen.add(key)
                tokens.append(token)
    return tokens


def _find_matching_commit(
    tokens: list[str],
    git_log_subjects: list[tuple[str, str]],
) -> tuple[str, str] | None:
    """Return (short_sha, subject) of the NEWEST commit whose subject
    contains any of the tokens (case-insensitive). None if no match.

    git_log_subjects is newest-first; iterating in order and returning
    the first hit means the newest matching commit wins regardless of
    which token pattern produced it.
    """
    lowered_tokens = [t.lower() for t in tokens]
    for sha, subject in git_log_subjects:
        subj_lower = subject.lower()
        for token in lowered_tokens:
            if token in subj_lower:
                return (sha, subject)
    return None


def classify_beacon_state(
    beacon_text: str,
    git_log_subjects: list[tuple[str, str]],
    journalctl_tail: list[str],
    now_utc: datetime,
    healthy_window_minutes: int = 15,
    in_progress_max_minutes: int = 90,
    dangerous_blocker_patterns: tuple[str, ...] | None = None,
    token_regexes: tuple[re.Pattern[str], ...] | None = None,
) -> Classification:
    danger_patterns = dangerous_blocker_patterns or _DANGEROUS_BLOCKER_PATTERNS
    token_patterns = token_regexes or _TOKEN_REGEXES
    state = _get_beacon_field(beacon_text, "state")
    updated_at_str = _get_beacon_field(beacon_text, "updated_at")
    blocker = _get_beacon_field(beacon_text, "blocker")
    updated_by = _get_beacon_field(beacon_text, "updated_by") or ""

    if state is None or updated_at_str is None or blocker is None:
        return Classification(
            Verdict.UNKNOWN,
            Action.ALERT,
            "beacon file malformed or missing state/updated_at/blocker fields",
        )

    updated_at = _parse_iso_utc(updated_at_str)
    if updated_at is None:
        return Classification(
            Verdict.UNKNOWN,
            Action.ALERT,
            f"unparseable updated_at: {updated_at_str[:40]}",
        )
    if updated_at.tzinfo is None:
        updated_at = updated_at.replace(tzinfo=timezone.utc)

    age_minutes = (now_utc - updated_at).total_seconds() / 60.0

    # ── Rule 1: recent beacon transition ─────────────────────────────
    if state in _VALID_STATES and age_minutes <= healthy_window_minutes:
        return Classification(
            Verdict.HEALTHY,
            Action.NOOP,
            f"beacon updated {int(age_minutes)}m ago, state={state}",
        )

    # ── Rule 2: in-progress with recent commits ──────────────────────
    if (
        state.endswith("_in_progress")
        and git_log_subjects
        and age_minutes <= in_progress_max_minutes
    ):
        return Classification(
            Verdict.HEALTHY,
            Action.NOOP,
            f"state={state}, {len(git_log_subjects)} recent commits observed",
        )

    # ── Rule 3: dangerous blocker patterns — human only ──────────────
    if state == "blocked":
        blocker_lower = blocker.lower()
        for pattern in danger_patterns:
            if pattern in blocker_lower:
                return Classification(
                    Verdict.STUCK_NEEDS_HUMAN,
                    Action.ALERT,
                    f"blocked by {pattern}: {blocker[:80]}",
                )

        # ── Rule 3b: blocked with NO blocker text named ──────────────
        #
        # A real beacon seen in production had state=blocked + blocker="none".
        # That's a malformed state — "blocked" implies there SHOULD be a
        # blocker description. Calling this an "unrecognized blocker" is
        # misleading; treat it as its own distinct case so operators see
        # the right message.
        if blocker.strip().lower() in {"none", ""}:
            return Classification(
                Verdict.UNKNOWN,
                Action.ALERT,
                "blocked state without a blocker text named — "
                "malformed beacon; manual review required",
            )

        # ── Rule 4: blocker references a now-landed commit ───────────
        tokens = _extract_tokens_with_patterns(blocker, token_patterns)
        if tokens:
            match = _find_matching_commit(tokens, git_log_subjects)
            if match is not None:
                sha, subject = match
                if "reviewer" in updated_by.lower() or "codex" in updated_by.lower():
                    recovery_state = "ready_for_claude"
                else:
                    recovery_state = "ready_for_reviewer"
                return Classification(
                    Verdict.STUCK_RECOVERABLE,
                    Action.UNBLOCK,
                    f"blocker cleared by {sha}: {subject[:80]}",
                    recovery_state=recovery_state,
                    matched_commit_sha=sha,
                )

        # ── Rule 5a: blocked with unrecognized blocker ───────────────
        return Classification(
            Verdict.UNKNOWN,
            Action.ALERT,
            f"blocked with unrecognized blocker: {blocker[:120]}",
        )

    # ── Rule 5b: stale in-progress ───────────────────────────────────
    if state.endswith("_in_progress") and age_minutes > in_progress_max_minutes:
        return Classification(
            Verdict.UNKNOWN,
            Action.ALERT,
            f"stale {state} for {int(age_minutes)}m, no classifier branch matched",
        )

    # ── Rule 5c: final catch-all ─────────────────────────────────────
    return Classification(
        Verdict.UNKNOWN,
        Action.ALERT,
        f"unclassifiable: state={state} blocker={blocker[:60]}",
    )
