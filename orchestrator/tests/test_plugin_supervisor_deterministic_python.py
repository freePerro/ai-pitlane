"""Tests for the DeterministicPythonSupervisor plugin (PO-1)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

# Force plugin registration at import time:
from orchestrator.agents import (  # noqa: F401
    list_kinds,
    resolve,
    supervisor_deterministic_python,
)
from orchestrator.agents.protocols import (
    Supervisor,
    SupervisorClassification,
)
from orchestrator.agents.supervisor_deterministic_python import (
    DeterministicPythonSupervisor,
)


@pytest.fixture(autouse=True)
def _ensure_plugin_registered():
    """Other tests in the suite call ``agents._reset_registry_for_tests()``
    which wipes the registry. Python's import cache prevents the @register
    decorator from re-firing on subsequent imports. This fixture re-inserts
    the plugin into the registry if it's been cleared, so these tests are
    insulated from test-ordering side effects."""
    from orchestrator.agents import _REGISTRY, KINDS_BY_ROLE
    key = ("supervisor", "deterministic_python")
    if key not in _REGISTRY:
        _REGISTRY[key] = DeterministicPythonSupervisor
        KINDS_BY_ROLE.setdefault("supervisor", set()).add("deterministic_python")
    yield


def make_beacon(
    state: str = "ready_for_claude",
    updated_at: str = "2026-04-18T15:00:00+00:00",
    blocker: str = "none",
    updated_by: str = "watcher",
) -> str:
    """Helper to create formatted beacon strings."""
    return (
        "# Handoff Status Beacon\n\n## Current\n\n"
        f"- state: `{state}`\n- owner: `watcher`\n"
        f"- updated_at: `{updated_at}`\n- updated_by: `{updated_by}`\n"
        f"- blocker: `{blocker}`\n- next_check: `x`\n"
    )


NOW = datetime(2026, 4, 18, 15, 10, 0, tzinfo=timezone.utc)


def test_supervisor_registered_under_kind_deterministic_python():
    """Registry lookup: plugin is registered under ('supervisor', 'deterministic_python')."""
    assert "deterministic_python" in list_kinds("supervisor")


def test_resolve_returns_a_supervisor_instance():
    """resolve() returns an instance that isinstance-checks as Supervisor."""
    instance = resolve("supervisor", "deterministic_python")
    assert isinstance(instance, Supervisor)


def test_classify_returns_supervisor_classification_dataclass():
    """classify() returns a SupervisorClassification with HEALTHY verdict for a recent ready_for_claude beacon."""
    svc = resolve("supervisor", "deterministic_python")
    recent = (NOW - timedelta(minutes=5)).isoformat()
    beacon = make_beacon(updated_at=recent)
    res = svc.classify(beacon, [], [], NOW, {})
    assert isinstance(res, SupervisorClassification)
    assert res.verdict == "HEALTHY"


def test_classify_accepts_empty_config_dict():
    """classify() accepts config={} without raising."""
    svc = resolve("supervisor", "deterministic_python")
    res = svc.classify(make_beacon(), [], [], NOW, {})
    assert isinstance(res, SupervisorClassification)


def test_classify_accepts_arbitrary_config_dict():
    """classify() accepts unknown config keys without raising (future-override deferred)."""
    svc = resolve("supervisor", "deterministic_python")
    res = svc.classify(
        make_beacon(), [], [], NOW, {"unknown_key": "value", "nested": {"a": 1}},
    )
    assert isinstance(res, SupervisorClassification)


def test_classify_wraps_stuck_needs_human_correctly():
    """Dangerous blocker ('stall-watchdog') maps to STUCK_NEEDS_HUMAN verdict string."""
    svc = resolve("supervisor", "deterministic_python")
    stale = (NOW - timedelta(minutes=60)).isoformat()   # past Rule 1's 15-min window
    beacon = make_beacon(
        state="blocked", updated_at=stale, blocker="stall-watchdog fired",
    )
    res = svc.classify(beacon, [], [], NOW, {})
    assert res.verdict == "STUCK_NEEDS_HUMAN"
    assert res.action == "alert"


def test_classify_wraps_stuck_recoverable_with_recovery_state():
    """Commit-token blocker with matching git_log → STUCK_RECOVERABLE + recovery_state + sha."""
    svc = resolve("supervisor", "deterministic_python")
    stale = (NOW - timedelta(minutes=60)).isoformat()
    beacon = make_beacon(
        state="blocked", updated_at=stale,
        blocker="waiting for fix(ss4d-a.0) router refactor",
    )
    # git_log is newest-first list of (short_sha, subject).
    git_log = [("abc1234", "fix(ss4d-a.0): router refactor landed")]
    res = svc.classify(beacon, git_log, [], NOW, {})
    assert res.verdict == "STUCK_RECOVERABLE"
    assert res.recovery_state is not None
    assert res.matched_commit_sha == "abc1234"


def test_classify_wraps_unknown_with_reason_text():
    """Blocked with no matching pattern/token → UNKNOWN verdict + non-empty reason."""
    svc = resolve("supervisor", "deterministic_python")
    stale = (NOW - timedelta(minutes=60)).isoformat()
    beacon = make_beacon(
        state="blocked", updated_at=stale, blocker="totally novel reason",
    )
    res = svc.classify(beacon, [], [], NOW, {})
    assert res.verdict == "UNKNOWN"
    assert len(res.reason) > 0


def test_supervisor_config_can_tighten_healthy_window():
    svc = resolve("supervisor", "deterministic_python")
    fifteen_minutes_old = (NOW - timedelta(minutes=15)).isoformat()
    beacon = make_beacon(updated_at=fifteen_minutes_old)
    res = svc.classify(beacon, [], [], NOW, {"healthy_window_minutes": 5})
    assert res.verdict == "UNKNOWN"


def test_supervisor_config_can_override_dangerous_patterns():
    svc = resolve("supervisor", "deterministic_python")
    stale = (NOW - timedelta(minutes=60)).isoformat()
    beacon = make_beacon(
        state="blocked", updated_at=stale, blocker="custom panic marker",
    )
    res = svc.classify(
        beacon, [], [], NOW, {"dangerous_blocker_patterns": ["panic marker"]},
    )
    assert res.verdict == "STUCK_NEEDS_HUMAN"
