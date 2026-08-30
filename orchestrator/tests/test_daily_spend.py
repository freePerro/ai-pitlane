"""A cap in dollars, on money actually spent.

Doug, 2026-08-25, asked what was missing. One answer: the three graphs that
call a paid model — testbed, autoloop, multivendor — all used the ``noop``
enforcer, which "always allows, records nothing". Their
``daily_usd_cap: 0.0`` was decorative, and three runs of the testbed had
already cost $2.16.

``claude_counter`` caps by dispatch *count*, because when it was written the
Anthropic layer did not expose per-call cost. ERG-1 S6 changed that:
``claude -p --output-format json`` reports ``total_cost_usd``, so a cap can
be in the unit people think in.

The failure posture is asymmetric on purpose, and most of this file is about
that: an unreadable ledger **denies** (not knowing what has been spent is not
the same as having spent nothing), while an unwritable one **allows** (the
call already happened; losing the record must not also lose the work).
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from orchestrator.agents.plugins.budget_enforcer_daily_spend import (
    DailySpendEnforcer,
)


class _Node:
    def __init__(self, kind="claude_cli"):
        self.kind = kind


@pytest.fixture
def enforcer(tmp_path):
    return DailySpendEnforcer(db_path=tmp_path / "spend.db")


def _spend(enforcer, amount, node=None, config=None):
    enforcer.record_after_call(node or _Node(), amount, 0, config or {})


# ── the gate ────────────────────────────────────────────────────────


def test_an_empty_ledger_allows(enforcer):
    decision = enforcer.check_before_call(_Node(), 0.0, {"max_usd_per_day": 5.0})
    assert decision.allow is True


def test_spending_accumulates_across_calls(enforcer):
    _spend(enforcer, 0.80)
    _spend(enforcer, 1.36)
    assert enforcer.get_spend_today({})["usd_today"] == pytest.approx(2.16)


def test_the_cap_denies_once_it_is_reached(enforcer):
    _spend(enforcer, 5.0)
    decision = enforcer.check_before_call(_Node(), 0.0, {"max_usd_per_day": 5.0})
    assert decision.allow is False and "cap $5.00 reached" in decision.reason


def test_being_just_under_the_cap_still_allows(enforcer):
    _spend(enforcer, 4.99)
    assert enforcer.check_before_call(
        _Node(), 0.0, {"max_usd_per_day": 5.0}).allow is True


def test_a_zero_cap_is_a_stop_not_an_unlimited(enforcer):
    """Reading 0 as "no limit" is how a cap of nothing becomes a licence for
    everything — which is exactly what noop was doing on these graphs."""
    decision = enforcer.check_before_call(_Node(), 0.0, {"max_usd_per_day": 0})
    assert decision.allow is False and "no paid call is permitted" in decision.reason


def test_an_estimate_that_would_cross_the_cap_is_refused(enforcer):
    _spend(enforcer, 4.50)
    decision = enforcer.check_before_call(_Node(), 1.00, {"max_usd_per_day": 5.0})
    assert decision.allow is False and "estimated at $1.00" in decision.reason


def test_an_estimate_that_fits_is_allowed(enforcer):
    _spend(enforcer, 1.00)
    assert enforcer.check_before_call(
        _Node(), 1.00, {"max_usd_per_day": 5.0}).allow is True


# ── what it meters ──────────────────────────────────────────────────


def test_by_default_every_node_that_reports_a_cost_is_metered(enforcer):
    """An allow-list has to be updated every time a paid node is added, and
    forgetting is silent."""
    _spend(enforcer, 3.0, node=_Node("some_new_vendor_cli"))
    assert enforcer.get_spend_today({})["usd_today"] == pytest.approx(3.0)


def test_an_explicit_watch_list_is_honoured(enforcer):
    config = {"watched_kinds": ["claude_cli"]}
    _spend(enforcer, 3.0, node=_Node("codex_cli"), config=config)
    assert enforcer.get_spend_today({})["usd_today"] == 0.0
    assert enforcer.check_before_call(
        _Node("codex_cli"), 0.0, {**config, "max_usd_per_day": 0}).allow is True


def test_a_free_call_records_nothing(enforcer):
    _spend(enforcer, 0.0)
    assert enforcer.get_spend_today({})["usd_today"] == 0.0


# ── rollover ────────────────────────────────────────────────────────


def test_yesterdays_spend_does_not_count_against_today(enforcer):
    yesterday = (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()
    enforcer.db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(enforcer.db_path) as conn:
        DailySpendEnforcer._ensure_table(conn)
        conn.execute("INSERT INTO spend (spend_date, usd) VALUES (?, ?)",
                     (yesterday, 99.0))
    assert enforcer.get_spend_today({})["usd_today"] == 0.0
    assert enforcer.check_before_call(
        _Node(), 0.0, {"max_usd_per_day": 5.0}).allow is True


# ── failure posture, which is the point ─────────────────────────────


def test_an_unreadable_ledger_denies(enforcer):
    """Not knowing what has been spent is not the same as having spent
    nothing, and the safe reading of "unknown" on a spending question is
    "stop"."""
    enforcer.db_path.parent.mkdir(parents=True, exist_ok=True)
    enforcer.db_path.write_bytes(b"this is not a database")
    decision = enforcer.check_before_call(_Node(), 0.0, {"max_usd_per_day": 5.0})
    assert decision.allow is False and "could not be read" in decision.reason


def test_an_unwritable_ledger_does_not_fail_the_run(enforcer, caplog):
    """The call already happened and was already paid for. Failing now would
    lose the work as well as the record."""
    enforcer.db_path.parent.mkdir(parents=True, exist_ok=True)
    enforcer.db_path.write_bytes(b"not a database")
    with caplog.at_level("ERROR"):
        _spend(enforcer, 1.0)          # must not raise
    assert any("could not record" in r.message for r in caplog.records)


def test_a_ledger_that_does_not_exist_yet_is_zero_not_unknown(enforcer):
    assert enforcer.db_path.exists() is False
    assert enforcer.check_before_call(
        _Node(), 0.0, {"max_usd_per_day": 5.0}).allow is True


# ── the wiring that makes it real ───────────────────────────────────


def test_a_claude_run_reports_this_calls_cost_not_its_lifetime_total():
    """Conflating them would bill every run for its own history."""
    from orchestrator.agents.node_session import (
        NodeSession, parse_claude_result, record_run,
    )
    import json as _json

    payload = _json.dumps({
        "session_id": "x", "total_cost_usd": 0.50, "num_turns": 1,
        "usage": {"input_tokens": 1, "output_tokens": 1},
        "modelUsage": {"m": {"contextWindow": 1000, "canonicalModel": "m"}},
    })
    session = NodeSession()
    record_run(session, parse_claude_result(payload))
    record_run(session, parse_claude_result(payload))
    assert session.summary()["total_cost_usd"] == pytest.approx(1.00)
    assert parse_claude_result(payload)["cost_usd"] == pytest.approx(0.50)


def test_the_runtime_reads_a_nodes_reported_cost():
    """Without this the enforcer meters zero forever and the cap never
    triggers — the defect that made daily_usd_cap decorative."""
    from orchestrator.modes.graph_runtime import _actual_cost

    class _Result:
        session = {"run_cost_usd": 0.82}

    assert _actual_cost(_Result()) == pytest.approx(0.82)


def test_the_runtime_still_reads_a_self_metering_plugin():
    from orchestrator.modes.graph_runtime import _actual_cost

    class _Result:
        cost_usd = 0.25
        session = None

    assert _actual_cost(_Result()) == pytest.approx(0.25)


def test_a_node_that_reports_nothing_costs_nothing():
    from orchestrator.modes.graph_runtime import _actual_cost

    assert _actual_cost(None) == 0.0
    assert _actual_cost(object()) == 0.0


def test_every_paid_graph_has_a_real_enforcer_and_a_real_cap():
    """The finding this slice exists for: testbed, autoloop and multivendor
    all used `noop`, which always allows and records nothing."""
    from pathlib import Path

    from orchestrator.agents import _builtin_registry  # noqa: F401
    from orchestrator.graph_schema import load_graph_from_json
    from orchestrator.paths import PATHS

    for name in ("testbed", "autoloop", "multivendor"):
        graph = load_graph_from_json(
            PATHS.projects_dir / f"{name}.graph.json")
        kinds = [e.kind for e in graph.budget.enforcers]
        assert "noop" not in kinds, f"{name} still opts out of budgeting"
        assert kinds, f"{name} has no enforcer at all"
        assert graph.budget.daily_usd_cap > 0, f"{name} has a $0 cap"
