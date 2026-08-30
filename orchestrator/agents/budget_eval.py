"""Multi-enforcer evaluator for BudgetEnforcer plugins (PO-6).

First-denial-wins semantics for ``evaluate_before``; best-effort
all-run for ``evaluate_after`` (bookkeeping errors logged, never
raised). If an enforcer raises during ``check_before_call``, it's
logged and treated as allow — one broken plugin must not block the
whole loop.

``load_enforcers_for_project`` resolves every EnforcerSpec in a
graph's budget block to a plugin instance, suitable for passing to
evaluate_before / evaluate_after.
"""
from __future__ import annotations

import logging
from typing import Any

from orchestrator.agents import resolve
from orchestrator.agents.protocols import (
    BudgetDecision,
    BudgetEnforcer,
)

logger = logging.getLogger(__name__)


def load_enforcers_for_project(graph: Any) -> list[tuple[BudgetEnforcer, dict]]:
    """Resolve every EnforcerSpec in ``graph.budget`` to a plugin
    instance paired with its per-spec config.

    Uses ``normalize_enforcers`` so a legacy graph (pre-PO-6b.1, with
    only ``daily_usd_cap + mode`` and no explicit enforcers list)
    still gets a working single-enforcer list — the normalizer
    synthesizes a ``litellm`` spec from the legacy fields.

    If a kind isn't registered, the bad spec is SKIPPED (logged) so
    a graph that references a missing plugin doesn't abort the whole
    run. That's intentional failure-safety — an unknown enforcer
    just doesn't gate, which is the same observable behavior as no
    enforcer at all. Graph validation (not this function) is the
    right place to catch unknown kinds strictly.
    """
    from orchestrator.graph_schema import normalize_enforcers
    specs = normalize_enforcers(graph.budget)
    out: list[tuple[BudgetEnforcer, dict]] = []
    for spec in specs:
        try:
            instance = resolve("budget_enforcer", spec.kind)
        except Exception:
            logger.exception(
                "load_enforcers_for_project: kind %r not registered; skipping",
                spec.kind,
            )
            continue
        out.append((instance, dict(spec.config)))
    return out


def evaluate_before(
    enforcers: list[tuple[BudgetEnforcer, dict[str, Any]]],
    node: Any,
    estimated_cost_usd: float,
) -> BudgetDecision:
    """Run every enforcer's ``check_before_call`` in order. Return the
    first decision with ``allow=False``. If every enforcer allows,
    return ``BudgetDecision(allow=True)``.

    If an enforcer raises, log it and keep going — a broken bookkeeping
    plugin must not take down the whole graph dispatch.
    """
    for enforcer, config in enforcers:
        try:
            decision = enforcer.check_before_call(
                node, estimated_cost_usd, config,
            )
        except Exception:
            logger.exception(
                "evaluate_before: %s.check_before_call raised; "
                "treating as allow",
                enforcer.__class__.__name__,
            )
            continue
        if not decision.allow:
            return decision
    return BudgetDecision(allow=True, reason="all enforcers allowed")


def evaluate_after(
    enforcers: list[tuple[BudgetEnforcer, dict[str, Any]]],
    node: Any,
    actual_cost_usd: float,
    latency_ms: int,
) -> None:
    """Run every enforcer's ``record_after_call``. Exceptions from any
    single enforcer are logged and swallowed so the others still run."""
    for enforcer, config in enforcers:
        try:
            enforcer.record_after_call(
                node, actual_cost_usd, latency_ms, config,
            )
        except Exception:
            logger.exception(
                "evaluate_after: %s.record_after_call raised; continuing",
                enforcer.__class__.__name__,
            )
