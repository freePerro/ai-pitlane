"""DailySpendEnforcer — a cap in dollars, on the money actually spent.

Doug, 2026-08-25, asked what was missing. One answer: the three graphs that
call a paid model — ``testbed``, ``autoloop``, ``multivendor`` — all used the
``noop`` enforcer, which "always allows, records nothing". Their
``daily_usd_cap: 0.0`` was decorative. An unattended loop with no ceiling is
precisely the thing you cannot walk away from.

``claude_counter`` exists and caps by *dispatch count*, because when it was
written "the Anthropic API layer doesn't expose per-call cost to us". That is
no longer true: ``claude -p --output-format json`` reports ``total_cost_usd``
per call, and the session tracker already records it. So a cap can be in the
unit people actually think in.

Counting dispatches and capping dollars answer different questions and both
are useful — a cheap model 200 times is not the same risk as one expensive
run. This enforcer does not replace the counter; run both if you want both.

**Rollover is UTC-daily**, matching ``claude_counter`` so two enforcers on
one project cannot disagree about when "today" started.

Failure posture, deliberately asymmetric:

* A ledger it cannot **read** *denies*. Not knowing what has been spent is
  not the same as having spent nothing, and the safe reading of "unknown" on
  a spending question is "stop".
* A ledger it cannot **write** logs and allows the run to finish. Losing the
  record of a call that already happened must not also fail the work.
"""
from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from orchestrator.agents import register
from orchestrator.agents.protocols import BudgetDecision, BudgetEnforcer
from orchestrator.paths import PATHS

logger = logging.getLogger(__name__)

_REPO_ROOT = PATHS.workspace_root


@register("budget_enforcer", "daily_spend")
class DailySpendEnforcer(BudgetEnforcer):
    """Deny once the day's recorded spend reaches the cap."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "max_usd_per_day": {
                    "type": "number",
                    "minimum": 0,
                    "default": 5.0,
                    "description": (
                        "Stop spending once this much has been recorded "
                        "today (UTC). A run in progress is never killed "
                        "mid-flight; the next paid node is refused."
                    ),
                },
                "watched_kinds": {
                    "type": "array",
                    "items": {"type": "string"},
                    "default": [],
                    "description": (
                        "Node kinds to meter. Empty means every node that "
                        "reports a cost, which is the useful default — a "
                        "list has to be updated every time a paid node is "
                        "added, and forgetting is silent."
                    ),
                },
            },
            "additionalProperties": False,
        }

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = db_path or (
            _REPO_ROOT / "ai-queue" / "orchestrator_status" / "daily_spend.db"
        )

    # ── the gate ────────────────────────────────────────────────────

    def check_before_call(
        self, node: Any, estimated_cost_usd: float, config: dict[str, Any],
    ) -> BudgetDecision:
        if not self._watches(node, config):
            return BudgetDecision(allow=True, reason="unwatched node kind")

        cap = float(config.get("max_usd_per_day", 5.0) or 0.0)
        if cap <= 0:
            # An explicit zero is a stop, not an "unlimited". Reading it the
            # other way is how a cap of nothing becomes a licence for
            # everything — which is what noop was doing here.
            return BudgetDecision(
                allow=False,
                reason="max_usd_per_day is 0, so no paid call is permitted",
            )

        spent, readable = self._spent_today()
        if not readable:
            return BudgetDecision(
                allow=False,
                reason=(
                    "the spend ledger could not be read, so today's total is "
                    "unknown — refusing rather than guessing it is zero"
                ),
            )
        if spent >= cap:
            return BudgetDecision(
                allow=False,
                reason=f"daily spend cap ${cap:.2f} reached (${spent:.2f} today)",
            )
        # The estimate is usually 0 because nothing can know a run's cost in
        # advance. It is honoured when a caller does supply one.
        if estimated_cost_usd > 0 and spent + estimated_cost_usd > cap:
            return BudgetDecision(
                allow=False,
                reason=(
                    f"this call is estimated at ${estimated_cost_usd:.2f} and "
                    f"${spent:.2f} of ${cap:.2f} is already spent today"
                ),
            )
        return BudgetDecision(
            allow=True,
            reason=f"${spent:.2f} of ${cap:.2f} spent today",
        )

    def record_after_call(
        self, node: Any, actual_cost_usd: float, latency_ms: int,
        config: dict[str, Any],
    ) -> None:
        if actual_cost_usd <= 0 or not self._watches(node, config):
            return
        today = datetime.now(timezone.utc).date().isoformat()
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            with sqlite3.connect(self.db_path) as conn:
                self._ensure_table(conn)
                conn.execute(
                    "INSERT INTO spend (spend_date, usd) VALUES (?, ?) "
                    "ON CONFLICT(spend_date) DO UPDATE SET usd = usd + ?",
                    (today, actual_cost_usd, actual_cost_usd),
                )
        except sqlite3.Error:
            # The call already happened and was already paid for. Failing the
            # run now would lose the work as well as the record.
            logger.exception("daily_spend: could not record $%.4f (non-fatal)",
                             actual_cost_usd)

    # ── reporting ───────────────────────────────────────────────────

    def get_spend_today(self, config: dict[str, Any]) -> dict[str, float]:
        spent, _readable = self._spent_today()
        return {"usd_today": round(spent, 4)}

    def get_budget_today(self, config: dict[str, Any]) -> dict[str, float]:
        return {"max_usd_per_day": float(config.get("max_usd_per_day", 5.0) or 0.0)}

    # ── internals ───────────────────────────────────────────────────

    @staticmethod
    def _watches(node: Any, config: dict[str, Any]) -> bool:
        watched = config.get("watched_kinds") or []
        if not watched:
            return True
        return getattr(node, "kind", None) in watched

    @staticmethod
    def _ensure_table(conn: sqlite3.Connection) -> None:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS spend ("
            "  spend_date TEXT PRIMARY KEY,"
            "  usd REAL NOT NULL DEFAULT 0"
            ")"
        )

    def _spent_today(self) -> tuple[float, bool]:
        """``(usd, readable)``. Never raises.

        The second value matters: a ledger that cannot be read is reported
        as such rather than as zero, because the caller's response to those
        two is different.
        """
        today = datetime.now(timezone.utc).date().isoformat()
        if not self.db_path.exists():
            return 0.0, True          # nothing spent yet is a real answer
        try:
            with sqlite3.connect(self.db_path) as conn:
                self._ensure_table(conn)
                row = conn.execute(
                    "SELECT usd FROM spend WHERE spend_date = ?", (today,),
                ).fetchone()
        except sqlite3.Error:
            logger.exception("daily_spend: ledger unreadable")
            return 0.0, False
        return (float(row[0]) if row and row[0] is not None else 0.0), True
