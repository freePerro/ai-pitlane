"""Direct tests for the deterministic supervisor classifier."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from orchestrator.supervisor_classifier import (
    Action,
    Classification,
    Verdict,
    _extract_tokens,
    _find_matching_commit,
    classify_beacon_state,
)


NOW = datetime(2026, 4, 28, 16, 0, 0, tzinfo=timezone.utc)


def make_beacon(
    state: str = "ready_for_claude",
    updated_at: str | None = None,
    blocker: str = "none",
    updated_by: str = "watcher",
) -> str:
    if updated_at is None:
        updated_at = (NOW - timedelta(minutes=5)).isoformat()
    return (
        "# Handoff Status Beacon\n\n"
        "- owner: `watcher`\n"
        f"- state: `{state}`\n"
        f"- updated_at: `{updated_at}`\n"
        f"- updated_by: `{updated_by}`\n"
        f"- blocker: `{blocker}`\n"
    )


def classify(
    beacon_text: str,
    git_log_subjects: list[tuple[str, str]] | None = None,
    *,
    healthy_window_minutes: int = 15,
    in_progress_max_minutes: int = 90,
    dangerous_blocker_patterns: tuple[str, ...] | None = None,
    token_regexes: tuple[re.Pattern[str], ...] | None = None,
) -> Classification:
    return classify_beacon_state(
        beacon_text=beacon_text,
        git_log_subjects=git_log_subjects or [],
        journalctl_tail=[],
        now_utc=NOW,
        healthy_window_minutes=healthy_window_minutes,
        in_progress_max_minutes=in_progress_max_minutes,
        dangerous_blocker_patterns=dangerous_blocker_patterns,
        token_regexes=token_regexes,
    )


def test_recent_valid_state_is_healthy_noop():
    result = classify(make_beacon(state="ready_for_reviewer"))

    assert result.verdict is Verdict.HEALTHY
    assert result.action is Action.NOOP
    assert result.reason == "beacon updated 5m ago, state=ready_for_reviewer"
    assert result.recovery_state is None
    assert result.matched_commit_sha is None


def test_missing_required_beacon_field_is_unknown_alert():
    result = classify("- state: `ready_for_claude`\n- blocker: `none`\n")

    assert result == Classification(
        Verdict.UNKNOWN,
        Action.ALERT,
        "beacon file malformed or missing state/updated_at/blocker fields",
    )


def test_unparseable_updated_at_is_unknown_alert():
    result = classify(make_beacon(updated_at="not-a-date"))

    assert result.verdict is Verdict.UNKNOWN
    assert result.action is Action.ALERT
    assert result.reason == "unparseable updated_at: not-a-date"


def test_naive_updated_at_is_treated_as_utc():
    result = classify(make_beacon(updated_at="2026-04-28T15:58:00"))

    assert result.verdict is Verdict.HEALTHY
    assert result.reason == "beacon updated 2m ago, state=ready_for_claude"


def test_in_progress_with_recent_commits_is_healthy_until_max_age():
    updated_at = (NOW - timedelta(minutes=80)).isoformat()
    result = classify(
        make_beacon(state="codex_in_progress", updated_at=updated_at),
        git_log_subjects=[("abc1234", "chore(core): keep moving")],
    )

    assert result.verdict is Verdict.HEALTHY
    assert result.action is Action.NOOP
    assert result.reason == "state=codex_in_progress, 1 recent commits observed"


def test_dangerous_blocker_needs_human_after_recent_window():
    updated_at = (NOW - timedelta(minutes=30)).isoformat()
    result = classify(
        make_beacon(
            state="blocked",
            updated_at=updated_at,
            blocker="stall-watchdog fired twice",
        ),
    )

    assert result.verdict is Verdict.STUCK_NEEDS_HUMAN
    assert result.action is Action.ALERT
    assert result.reason.startswith("blocked by stall-watchdog:")


def test_recent_blocked_dangerous_indicator_is_still_healthy():
    result = classify(
        make_beacon(state="blocked", blocker="stall-watchdog fired twice"),
    )

    assert result.verdict is Verdict.HEALTHY
    assert result.action is Action.NOOP


def test_blocked_without_blocker_text_is_unknown_malformed():
    updated_at = (NOW - timedelta(minutes=30)).isoformat()
    result = classify(
        make_beacon(state="blocked", updated_at=updated_at, blocker="none"),
    )

    assert result.verdict is Verdict.UNKNOWN
    assert result.action is Action.ALERT
    assert "blocked state without a blocker text named" in result.reason


def test_blocked_matching_commit_is_recoverable_for_codex_or_reviewer():
    updated_at = (NOW - timedelta(minutes=30)).isoformat()
    result = classify(
        make_beacon(
            state="blocked",
            updated_at=updated_at,
            blocker="waiting on slice cq-s3",
            updated_by="codex",
        ),
        git_log_subjects=[
            ("new9999", "docs(readme): unrelated"),
            ("abc1234", "fix(core): finish slice cq-s3 tests"),
        ],
    )

    assert result.verdict is Verdict.STUCK_RECOVERABLE
    assert result.action is Action.UNBLOCK
    assert result.recovery_state == "ready_for_claude"
    assert result.matched_commit_sha == "abc1234"


def test_blocked_matching_commit_defaults_recovery_to_reviewer():
    updated_at = (NOW - timedelta(minutes=30)).isoformat()
    result = classify(
        make_beacon(
            state="blocked",
            updated_at=updated_at,
            blocker="waiting for fix(api_client)",
            updated_by="watcher",
        ),
        git_log_subjects=[("def5678", "fix(api_client): land client patch")],
    )

    assert result.verdict is Verdict.STUCK_RECOVERABLE
    assert result.recovery_state == "ready_for_reviewer"
    assert result.matched_commit_sha == "def5678"


def test_blocked_with_unrecognized_blocker_is_unknown():
    updated_at = (NOW - timedelta(minutes=30)).isoformat()
    result = classify(
        make_beacon(
            state="blocked",
            updated_at=updated_at,
            blocker="operator is thinking about next step",
        ),
    )

    assert result.verdict is Verdict.UNKNOWN
    assert result.action is Action.ALERT
    assert result.reason.startswith("blocked with unrecognized blocker:")


def test_stale_in_progress_without_recent_commits_is_unknown():
    updated_at = (NOW - timedelta(minutes=120)).isoformat()
    result = classify(
        make_beacon(state="reviewer_in_progress", updated_at=updated_at),
        in_progress_max_minutes=90,
    )

    assert result.verdict is Verdict.UNKNOWN
    assert result.action is Action.ALERT
    assert result.reason == (
        "stale reviewer_in_progress for 120m, no classifier branch matched"
    )


def test_unrecognized_stale_state_falls_through_to_unclassifiable():
    updated_at = (NOW - timedelta(minutes=120)).isoformat()
    result = classify(
        make_beacon(
            state="unexpected_state",
            updated_at=updated_at,
            blocker="none",
        ),
    )

    assert result.verdict is Verdict.UNKNOWN
    assert result.action is Action.ALERT
    assert result.reason == "unclassifiable: state=unexpected_state blocker=none"


def test_custom_dangerous_patterns_and_token_regexes_are_honored():
    updated_at = (NOW - timedelta(minutes=30)).isoformat()
    danger = classify(
        make_beacon(
            state="blocked",
            updated_at=updated_at,
            blocker="custom panic marker",
        ),
        dangerous_blocker_patterns=("panic marker",),
    )
    recoverable = classify(
        make_beacon(
            state="blocked",
            updated_at=updated_at,
            blocker="waiting on TICKET-123",
        ),
        git_log_subjects=[("ffff000", "fix: resolve TICKET-123")],
        token_regexes=(re.compile(r"\bTICKET-\d+\b", re.IGNORECASE),),
    )

    assert danger.verdict is Verdict.STUCK_NEEDS_HUMAN
    assert recoverable.verdict is Verdict.STUCK_RECOVERABLE
    assert recoverable.matched_commit_sha == "ffff000"


def test_extract_tokens_deduplicates_case_insensitively_in_pattern_order():
    assert _extract_tokens(
        "fix(api): covers slice cq-s3, D12, d12, SS4a-test and ss4a-test",
    ) == ["fix(api)", "slice cq-s3", "D12", "SS4a-test"]


def test_find_matching_commit_returns_newest_matching_subject():
    result = _find_matching_commit(
        ["slice cq-s3"],
        [
            ("new1111", "chore: finish slice cq-s3 follow-up"),
            ("old2222", "chore: finish slice cq-s3"),
        ],
    )

    assert result == ("new1111", "chore: finish slice cq-s3 follow-up")
