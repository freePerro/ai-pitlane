"""LiteLLMBudgetEnforcer — app-layer cap on paid-API spend.

Queries a LiteLLM proxy (default ``http://127.0.0.1:4000``) for
spend data and refuses calls that would exceed the configured
``daily_usd_cap``. Free calls (``estimated_cost_usd <= 0``) always
short-circuit to allow — otherwise a zero-budget project cannot run
its own free local plugins (Doug decision 2026-04-18, plan-o rev 5).

Fail-safe behavior: if the proxy is unreachable, a paid call is
REFUSED (not silently allowed). A free call still passes because we
never hit the HTTP probe for free calls.

LiteLLM proxy infrastructure (config.yaml / systemd) is NOT part of
this slice — this plugin just queries the proxy if one is running.
"""
from __future__ import annotations

import logging
from typing import Any

import requests

from orchestrator.agents import register
from orchestrator.agents.protocols import (
    BudgetDecision,
    BudgetEnforcer,
)

logger = logging.getLogger(__name__)


@register("budget_enforcer", "litellm")
class LiteLLMBudgetEnforcer(BudgetEnforcer):
    """Gate paid-API calls against a LiteLLM proxy's spend counter."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "daily_usd_cap": {
                    "type": "number", "minimum": 0,
                    "description": "Hard/soft dollar cap per day",
                },
                "mode": {
                    "type": "string", "enum": ["hard", "soft"],
                    "default": "hard",
                    "description": "hard = block; soft = suggest fallback_kind",
                },
                "fallback_kind": {
                    "type": "string",
                    "description": "Implementer kind to retry with in soft mode",
                },
            },
            "additionalProperties": False,
        }

    def __init__(
        self,
        proxy_url: str = "http://127.0.0.1:4000",
        timeout_s: int = 5,
    ) -> None:
        self.proxy_url = proxy_url.rstrip("/")
        self.timeout_s = timeout_s

    def check_before_call(
        self, node: Any, estimated_cost_usd: float, config: dict[str, Any],
    ) -> BudgetDecision:
        # 1. Free-call short-circuit (plan-o rev 5)
        if estimated_cost_usd <= 0:
            return BudgetDecision(
                allow=True,
                reason="free call (cost=0); no cap check",
            )

        # 2. Query spend total. Proxy-unreachable on a paid call = deny.
        try:
            resp = requests.get(
                f"{self.proxy_url}/spend/total",
                timeout=self.timeout_s,
            )
            resp.raise_for_status()
            spend = float(resp.json().get("total_usd", 0.0))
        except Exception:
            logger.exception("LiteLLM spend query failed")
            return BudgetDecision(
                allow=False,
                reason=(
                    "LiteLLM proxy unreachable; refusing paid call "
                    "(fail-safe)"
                ),
            )

        # 3. Cap check (zero default)
        cap = float(config.get("daily_usd_cap", 0.0))
        remainder = cap - spend
        if estimated_cost_usd <= remainder:
            return BudgetDecision(allow=True, reason="within budget")

        # 4. Over cap — hard deny, or soft deny with fallback_kind
        mode = config.get("mode", "hard")
        fallback_kind = config.get("fallback_kind") if mode == "soft" else None
        return BudgetDecision(
            allow=False,
            reason=f"daily cap ${cap} reached",
            fallback_kind=fallback_kind,
        )

    def record_after_call(
        self, node: Any, actual_cost_usd: float, latency_ms: int,
        config: dict[str, Any],
    ) -> None:
        # LiteLLM records via the proxy itself (each paid call already
        # went through it). This plugin keeps no local state.
        return None

    def get_spend_today(self, config: dict[str, Any]) -> dict[str, Any]:
        try:
            total_resp = requests.get(
                f"{self.proxy_url}/spend/total",
                timeout=self.timeout_s,
            )
            total_resp.raise_for_status()
            by_provider_resp = requests.get(
                f"{self.proxy_url}/spend/by_provider",
                timeout=self.timeout_s,
            )
            by_provider_resp.raise_for_status()
            return {
                "total_usd": float(total_resp.json().get("total_usd", 0.0)),
                "by_provider": by_provider_resp.json(),
            }
        except Exception as exc:
            logger.exception("LiteLLM get_spend_today failed")
            return {
                "total_usd": 0.0,
                "by_provider": {},
                "error": str(exc),
            }

    def get_budget_today(self, config: dict[str, Any]) -> dict[str, float]:
        return {"total_usd_cap": float(config.get("daily_usd_cap", 0.0))}
