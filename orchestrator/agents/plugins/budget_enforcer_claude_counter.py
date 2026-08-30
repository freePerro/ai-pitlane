"""ClaudeDispatchCounterEnforcer — count-based cap for Claude dispatches.

Closes the Anthropic-billing-visibility gap: the Anthropic API layer
doesn't expose per-call cost to us (Claude Code has its own billing
plane), so we enforce by dispatch COUNT instead of dollars. SQLite-
backed with daily rollover (UTC).

Default cap is ``max_dispatches_per_day: 0`` — zero-default discipline,
operator must opt in to allow any Claude dispatches per project.

Only gates nodes whose ``kind`` is in ``config["watched_kinds"]``
(default ``["claude_cli"]``). Everything else passes through.
"""
from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from orchestrator.agents import register
from orchestrator.agents.protocols import (
    BudgetDecision,
    BudgetEnforcer,
)
from orchestrator.paths import PATHS

logger = logging.getLogger(__name__)

_REPO_ROOT = PATHS.workspace_root


@register("budget_enforcer", "claude_counter")
class ClaudeDispatchCounterEnforcer(BudgetEnforcer):
    """Count Claude dispatches per day; cap at a per-project limit."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "watched_kinds": {
                    "type": "array",
                    "items": {"type": "string"},
                    "default": ["claude_cli"],
                    "description": "Implementer kinds whose dispatches are counted",
                },
                "max_dispatches_per_day": {
                    "type": "integer", "minimum": 0,
                    "description": "0 = no cap",
                },
            },
            "additionalProperties": False,
        }

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = db_path or (
            _REPO_ROOT / "ai-queue" / "orchestrator_status" / "claude_counter.db"
        )

    def check_before_call(
        self, node: Any, estimated_cost_usd: float, config: dict[str, Any],
    ) -> BudgetDecision:
        if estimated_cost_usd <= 0:
            return BudgetDecision(
                allow=True, reason="free call (cost=0); no cap check",
            )

        watched_kinds = config.get("watched_kinds", ["claude_cli"])
        if not hasattr(node, "kind") or node.kind not in watched_kinds:
            return BudgetDecision(allow=True, reason="unwatched node kind")

        cap = int(config.get("max_dispatches_per_day", 0))
        today_count = self._query_today_count()

        if today_count >= cap:
            return BudgetDecision(
                allow=False,
                reason=(
                    f"daily Claude dispatch cap {cap} reached "
                    f"({today_count} today)"
                ),
            )
        return BudgetDecision(allow=True, reason="within dispatch cap")

    def record_after_call(
        self, node: Any, actual_cost_usd: float, latency_ms: int,
        config: dict[str, Any],
    ) -> None:
        watched_kinds = config.get("watched_kinds", ["claude_cli"])
        if not hasattr(node, "kind") or node.kind not in watched_kinds:
            return

        today = datetime.now(timezone.utc).date().isoformat()
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            with sqlite3.connect(self.db_path) as conn:
                self._ensure_table(conn)
                conn.execute(
                    "INSERT OR REPLACE INTO dispatches "
                    "(dispatch_date, count) VALUES (?, "
                    "COALESCE((SELECT count FROM dispatches "
                    "WHERE dispatch_date = ?), 0) + 1)",
                    (today, today),
                )
        except sqlite3.Error:
            logger.exception(
                "ClaudeDispatchCounter: increment failed (non-fatal)",
            )

    def get_spend_today(self, config: dict[str, Any]) -> dict[str, int]:
        return {"claude_dispatches_today": self._query_today_count()}

    def get_budget_today(self, config: dict[str, Any]) -> dict[str, int]:
        return {
            "max_dispatches_per_day": int(
                config.get("max_dispatches_per_day", 0),
            ),
        }

    # ── helpers ──────────────────────────────────────────────────────

    def _ensure_table(self, conn: sqlite3.Connection) -> None:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS dispatches ("
            "dispatch_date TEXT PRIMARY KEY, "
            "count INTEGER NOT NULL DEFAULT 0)"
        )

    def _query_today_count(self) -> int:
        today = datetime.now(timezone.utc).date().isoformat()
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            with sqlite3.connect(self.db_path) as conn:
                self._ensure_table(conn)
                cur = conn.execute(
                    "SELECT count FROM dispatches WHERE dispatch_date = ?",
                    (today,),
                )
                row = cur.fetchone()
                return int(row[0]) if row else 0
        except sqlite3.Error:
            logger.exception("ClaudeDispatchCounter: query failed")
            return 0
