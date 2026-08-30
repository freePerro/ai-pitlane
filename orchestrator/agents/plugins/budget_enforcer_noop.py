"""NoOpBudgetEnforcer — testing / opt-out plugin.

Always allows. Records nothing. Useful in tests that need to bypass
budget logic without mocking HTTP or SQLite, and as the "budget is
off" enforcer in project graphs that explicitly don't want enforcement.
"""
from __future__ import annotations

from typing import Any

from orchestrator.agents import register
from orchestrator.agents.protocols import (
    BudgetDecision,
    BudgetEnforcer,
)


@register("budget_enforcer", "noop")
class NoOpBudgetEnforcer(BudgetEnforcer):
    """Always allows. Records nothing. Returns null cap on budget query."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "allow_reason": {
                    "type": "string",
                    "default": "noop",
                    "description": "Reason string returned when this enforcer allows a call",
                },
                "total_usd_cap": {
                    "type": ["number", "null"],
                    "default": None,
                    "description": "Optional synthetic cap shown in budget status",
                },
            },
            "additionalProperties": False,
        }

    def check_before_call(
        self, node: Any, estimated_cost_usd: float, config: dict[str, Any],
    ) -> BudgetDecision:
        reason = str(config.get("allow_reason") or "noop")
        return BudgetDecision(allow=True, reason=reason)

    def record_after_call(
        self, node: Any, actual_cost_usd: float, latency_ms: int,
        config: dict[str, Any],
    ) -> None:
        return None

    def get_spend_today(self, config: dict[str, Any]) -> dict[str, float]:
        return {"total_usd": 0.0}

    def get_budget_today(self, config: dict[str, Any]) -> dict[str, Any]:
        cap = config.get("total_usd_cap")
        if cap is None:
            return {"total_usd_cap": None}
        try:
            return {"total_usd_cap": float(cap)}
        except (TypeError, ValueError):
            return {"total_usd_cap": None}
