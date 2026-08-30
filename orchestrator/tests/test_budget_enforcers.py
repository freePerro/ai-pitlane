"""Tests for the three BudgetEnforcer plugins + multi-enforcer evaluator (PO-6)."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from orchestrator.agents import list_kinds, resolve
from orchestrator.agents.budget_eval import (
    evaluate_after,
    evaluate_before,
)

# Force plugin registration at import
from orchestrator.agents.plugins import (  # noqa: F401
    budget_enforcer_claude_counter,
    budget_enforcer_litellm,
    budget_enforcer_noop,
)
from orchestrator.agents.plugins.budget_enforcer_claude_counter import (
    ClaudeDispatchCounterEnforcer,
)
from orchestrator.agents.plugins.budget_enforcer_litellm import (
    LiteLLMBudgetEnforcer,
)
from orchestrator.agents.plugins.budget_enforcer_noop import (
    NoOpBudgetEnforcer,
)
from orchestrator.agents.protocols import (
    BudgetDecision,
    BudgetEnforcer,
)


@pytest.fixture(autouse=True)
def _ensure_plugins_registered():
    """Re-insert the three plugins if another suite wiped the registry."""
    from orchestrator.agents import _REGISTRY, KINDS_BY_ROLE
    for kind, cls in [
        ("noop", NoOpBudgetEnforcer),
        ("litellm", LiteLLMBudgetEnforcer),
        ("claude_counter", ClaudeDispatchCounterEnforcer),
    ]:
        key = ("budget_enforcer", kind)
        if key not in _REGISTRY:
            _REGISTRY[key] = cls
            KINDS_BY_ROLE.setdefault("budget_enforcer", set()).add(kind)
    yield


def _fake_node(kind: str = "claude_cli", role: str = "implementer"):
    return SimpleNamespace(kind=kind, role=role, id="n_1")


_LITELLM_MOD = (
    "orchestrator.agents.plugins.budget_enforcer_litellm.requests.get"
)


# ── registration ─────────────────────────────────────────────────────


def test_all_three_kinds_registered():
    kinds = list_kinds("budget_enforcer")
    assert {"noop", "litellm", "claude_counter"}.issubset(kinds)


def test_resolve_returns_budget_enforcer_instances():
    for kind in ["noop", "litellm", "claude_counter"]:
        enforcer = resolve("budget_enforcer", kind)
        assert isinstance(enforcer, BudgetEnforcer)


# ── NoOp ─────────────────────────────────────────────────────────────


def test_noop_always_allows():
    enforcer = NoOpBudgetEnforcer()
    decision = enforcer.check_before_call(_fake_node(), 1e9, {"daily_usd_cap": 0.0})
    assert decision.allow is True


def test_noop_uses_configured_reason_and_cap():
    enforcer = NoOpBudgetEnforcer()
    decision = enforcer.check_before_call(
        _fake_node(), 1.0, {"allow_reason": "operator override"},
    )
    assert decision.allow is True
    assert decision.reason == "operator override"
    assert enforcer.get_budget_today({"total_usd_cap": 3.5})["total_usd_cap"] == 3.5


# ── LiteLLM ──────────────────────────────────────────────────────────


def test_litellm_free_call_short_circuit():
    enforcer = LiteLLMBudgetEnforcer()
    with patch(_LITELLM_MOD) as mock_get:
        decision = enforcer.check_before_call(_fake_node(), 0.0, {"daily_usd_cap": 0.0})
    assert decision.allow is True
    mock_get.assert_not_called()


def test_litellm_allows_within_cap():
    enforcer = LiteLLMBudgetEnforcer()
    with patch(_LITELLM_MOD) as mock_get:
        mock_get.return_value.json.return_value = {"total_usd": 1.0}
        mock_get.return_value.raise_for_status = lambda: None
        decision = enforcer.check_before_call(_fake_node(), 0.5, {"daily_usd_cap": 5.0})
    assert decision.allow is True


def test_litellm_denies_over_cap_hard_mode():
    enforcer = LiteLLMBudgetEnforcer()
    with patch(_LITELLM_MOD) as mock_get:
        mock_get.return_value.json.return_value = {"total_usd": 4.5}
        mock_get.return_value.raise_for_status = lambda: None
        decision = enforcer.check_before_call(_fake_node(), 1.0, {"daily_usd_cap": 5.0})
    assert decision.allow is False
    assert "daily cap $5.0" in decision.reason
    assert decision.fallback_kind is None


def test_litellm_soft_mode_returns_fallback_kind():
    enforcer = LiteLLMBudgetEnforcer()
    with patch(_LITELLM_MOD) as mock_get:
        mock_get.return_value.json.return_value = {"total_usd": 4.5}
        mock_get.return_value.raise_for_status = lambda: None
        decision = enforcer.check_before_call(
            _fake_node(), 1.0,
            {"daily_usd_cap": 5.0, "mode": "soft", "fallback_kind": "gemma_local"},
        )
    assert decision.allow is False
    assert decision.fallback_kind == "gemma_local"


def test_litellm_proxy_unreachable_nonzero_cost_fails_safe():
    enforcer = LiteLLMBudgetEnforcer()
    with patch(_LITELLM_MOD, side_effect=Exception("connection refused")):
        decision = enforcer.check_before_call(_fake_node(), 0.01, {"daily_usd_cap": 10.0})
    assert decision.allow is False
    assert "unreachable" in decision.reason


def test_litellm_proxy_unreachable_zero_cost_still_allows():
    enforcer = LiteLLMBudgetEnforcer()
    with patch(_LITELLM_MOD, side_effect=Exception("connection refused")) as mock_get:
        decision = enforcer.check_before_call(_fake_node(), 0.0, {"daily_usd_cap": 10.0})
    assert decision.allow is True
    mock_get.assert_not_called()


def test_litellm_nonzero_at_zero_cap_blocked():
    enforcer = LiteLLMBudgetEnforcer()
    with patch(_LITELLM_MOD) as mock_get:
        mock_get.return_value.json.return_value = {"total_usd": 0.0}
        mock_get.return_value.raise_for_status = lambda: None
        decision = enforcer.check_before_call(_fake_node(), 0.01, {"daily_usd_cap": 0.0})
    assert decision.allow is False


def test_litellm_negative_cost_treated_as_free():
    enforcer = LiteLLMBudgetEnforcer()
    with patch(_LITELLM_MOD) as mock_get:
        decision = enforcer.check_before_call(_fake_node(), -1.0, {"daily_usd_cap": 10.0})
    assert decision.allow is True
    mock_get.assert_not_called()


# ── ClaudeDispatchCounter ────────────────────────────────────────────


def test_claude_counter_free_call_short_circuit(tmp_path: Path):
    enforcer = ClaudeDispatchCounterEnforcer(db_path=tmp_path / "counter.db")
    decision = enforcer.check_before_call(
        _fake_node(), 0.0, {"max_dispatches_per_day": 5},
    )
    assert decision.allow is True
    # Free call didn't touch the DB
    assert not (tmp_path / "counter.db").exists()


def test_claude_counter_allows_unwatched_kind(tmp_path: Path):
    enforcer = ClaudeDispatchCounterEnforcer(db_path=tmp_path / "counter.db")
    decision = enforcer.check_before_call(
        _fake_node(kind="gemma_local"),
        1.0,
        {"watched_kinds": ["claude_cli"], "max_dispatches_per_day": 0},
    )
    assert decision.allow is True


def test_claude_counter_zero_cap_blocks_immediately(tmp_path: Path):
    enforcer = ClaudeDispatchCounterEnforcer(db_path=tmp_path / "counter.db")
    decision = enforcer.check_before_call(
        _fake_node(kind="claude_cli"), 1.0, {"max_dispatches_per_day": 0},
    )
    assert decision.allow is False
    assert "cap 0 reached" in decision.reason


def test_claude_counter_increments_on_record(tmp_path: Path):
    enforcer = ClaudeDispatchCounterEnforcer(db_path=tmp_path / "counter.db")
    enforcer.record_after_call(
        _fake_node(kind="claude_cli"), 0.1, 100, {},
    )
    assert enforcer.get_spend_today({})["claude_dispatches_today"] == 1


def test_claude_counter_day_rollover(tmp_path: Path):
    enforcer = ClaudeDispatchCounterEnforcer(db_path=tmp_path / "counter.db")
    yesterday = (
        datetime.now(timezone.utc).date() - timedelta(days=1)
    ).isoformat()

    # Pre-seed yesterday's row directly
    enforcer.db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(enforcer.db_path) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS dispatches "
            "(dispatch_date TEXT PRIMARY KEY, count INTEGER NOT NULL DEFAULT 0)"
        )
        conn.execute(
            "INSERT INTO dispatches (dispatch_date, count) VALUES (?, ?)",
            (yesterday, 5),
        )

    # Today's count should be independent of yesterday's
    assert enforcer.get_spend_today({})["claude_dispatches_today"] == 0


# ── multi-enforcer evaluator ─────────────────────────────────────────


def test_evaluate_before_all_allow_returns_allow():
    a = (NoOpBudgetEnforcer(), {})
    b = (NoOpBudgetEnforcer(), {})
    decision = evaluate_before([a, b], _fake_node(), 0.5)
    assert decision.allow is True


def test_evaluate_before_first_denial_wins():
    a = NoOpBudgetEnforcer()                 # allows
    b = NoOpBudgetEnforcer()                 # mocked to deny
    b.check_before_call = MagicMock(
        return_value=BudgetDecision(allow=False, reason="denied_b"),
    )
    c = NoOpBudgetEnforcer()                 # mocked to track if called
    c.check_before_call = MagicMock(
        return_value=BudgetDecision(allow=True),
    )

    decision = evaluate_before(
        [(a, {}), (b, {}), (c, {})], _fake_node(), 10.0,
    )
    assert decision.allow is False
    assert decision.reason == "denied_b"
    c.check_before_call.assert_not_called()


def test_evaluate_before_exception_treated_as_allow():
    bad = NoOpBudgetEnforcer()
    bad.check_before_call = MagicMock(side_effect=RuntimeError("boom"))
    good = NoOpBudgetEnforcer()
    good.check_before_call = MagicMock(
        return_value=BudgetDecision(allow=True),
    )

    decision = evaluate_before([(bad, {}), (good, {})], _fake_node(), 1.0)
    assert decision.allow is True
    good.check_before_call.assert_called_once()


def test_evaluate_after_exception_does_not_abort_others():
    bad = NoOpBudgetEnforcer()
    bad.record_after_call = MagicMock(side_effect=RuntimeError("boom"))
    good = NoOpBudgetEnforcer()
    good.record_after_call = MagicMock()

    evaluate_after([(bad, {}), (good, {})], _fake_node(), 1.0, 100)
    good.record_after_call.assert_called_once()
