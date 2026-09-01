"""primitive.work_order_redo — act on the reviewers' verdict for a work-order.

Doug, 2026-09-01: *"Do some research and make a suggestion on the redo verdict.
Also there should be tracking on how many time a redo has happened."* — then
*"default 1"*.

Before this node existed a ``redo`` verdict had no consumer: the production
graph's audit gate refused the push and the work-order sat at ``in_progress``
for good (gdx ``wo-001`` / ``wo-002``, stranded since 2026-08-27); the one
plugin that mapped verdicts to statuses sent ``redo`` to the same status as
``accept``; ``redo_scope`` was written by eight reviewers and read by none.

What this node does, per :mod:`orchestrator.redo_policy` (one implementation,
shared with ``work_order_finalizer``):

* **redo** → the same work-order goes back to ``status: pending`` with the
  reason and ``redo_scope`` at the top of its body under ``## Reviewer
  feedback``; ``redo_count`` is bumped in the frontmatter. Bounded by
  ``max_redos`` (default 1), by a repeated reason, and optionally by
  ``max_redo_spend_usd`` over the order's accumulated ``spent_usd``. At a bound
  the order becomes ``status: blocked`` and the audit line names the bound.
* **blocked** → ``status: blocked``; never re-queued.
* **accept** → counters only (``last_verdict``, ``spent_usd``); landing is the
  finalizer's job.

Wire it like ``halt``: a *required* edge from the picker, non-required edges
from the audit gate, the reviewers and the implementer (for the commit and the
cost). It does not fail the run on a verdict — the gate already did that — and
returns ``ok: False`` only on a wiring fault (a verdict with no work-order to
record it on). Its job is to leave the work-order in a state the queue can act
on. A re-queued order still waits for ``drain`` or Launch: nothing here
dispatches, and nothing runs unattended.

**When the implementer did not succeed, this node stands down.** In
gdx-dispatch the reviewers sit on a required edge from ``impl``; when ``impl``
returns ``success: False`` they never run, the gate fail-closes with
``missing`` for each, and — found by the pre-commit audit of 2026-09-01 —
this node would have written ``status: blocked`` five nodes after
``decision_gate`` had parked the order as ``needs_decision``, erasing the
questions and blaming a reviewer that never ran. No reviewer judged the work,
so there is no verdict to act on: ``decision_gate`` and ``halt`` own the order.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from orchestrator import redo_policy
from orchestrator.agents import register, with_schema_defaults

logger = logging.getLogger(__name__)

_VERDICTS = ("accept", "redo", "blocked")
_SEVERITY = {"blocked": 3, "missing": 3, "redo": 2, "accept": 1}


@register("primitive", "work_order_redo")
class WorkOrderRedoPrimitive:
    """Send a work-order back once on ``redo``, block it at a bound, count it."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "max_redos": {
                    "type": "integer", "default": redo_policy.DEFAULT_MAX_REDOS, "minimum": 0,
                    "description": (
                        "How many times a reviewer's redo may re-queue the same work-order "
                        "before it is blocked for a human instead. Default 1 — the first "
                        "round is the one the evidence says pays; 0 means every redo blocks "
                        "and a person re-queues by hand."
                    ),
                },
                "max_redo_spend_usd": {
                    "type": "number", "default": 0.0, "minimum": 0,
                    "description": (
                        "Dollar ceiling over the work-order's accumulated spent_usd "
                        "(from each attempt's usage records) beyond which a redo blocks "
                        "instead of re-queuing. 0 = off; the project's daily cap still "
                        "gates every dispatch."
                    ),
                },
                "feedback_window": {
                    "type": "integer", "default": redo_policy.DEFAULT_FEEDBACK_WINDOW, "minimum": 1,
                    "description": (
                        "How many prior redo reasons the ## Reviewer feedback section keeps, "
                        "newest first. Small on purpose — the next attempt reads the critique, "
                        "not a transcript."
                    ),
                },
            },
            "additionalProperties": False,
        }

    @classmethod
    def output_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "ok": {"type": "boolean"},
                "applies": {"type": "boolean"},
                "action": {"type": "string", "enum": ["none", "accepted", "requeued", "blocked"]},
                "verdict": {"type": "string"},
                "bound": {"type": "string"},
                "reviewer": {"type": "string"},
                "reason": {"type": "string"},
                "redo_count": {"type": "integer"},
                "attempts": {"type": "integer"},
                "max_redos": {"type": "integer"},
                "spent_usd": {"type": "number"},
                "run_cost_usd": {"type": "number"},
                "new_status": {"type": ["string", "null"]},
                "slice_id": {"type": "string"},
                "task_md_path": {"type": "string"},
                "detail": {"type": "string"},
            },
            "required": ["ok", "applies", "action"],
        }

    def run(
        self,
        inputs: dict[str, Any],
        execution_context: Any,
        config: dict,
    ) -> dict[str, Any]:
        config = with_schema_defaults(type(self), config)
        payloads = {k: getattr(v, "output", v) for k, v in (inputs or {}).items()}

        task_md_path, slice_id = _work_order(payloads)
        impl_failed = _implementer_failed(payloads)
        if impl_failed:
            return {"ok": True, "applies": False, "action": "none",
                    "detail": ("the implementer did not succeed, so no reviewer judged the "
                               "work — decision_gate/halt own the order; nothing to redo")}
        verdicts = _collect_verdicts(payloads)
        if not verdicts:
            return {"ok": True, "applies": False, "action": "none",
                    "detail": "no reviewer verdict upstream"}
        reviewer, verdict, reason, redo_scope = _overall(verdicts)
        if task_md_path is None or not task_md_path.is_file():
            # A verdict with nowhere to record it is a wiring fault, and must
            # not look like "nothing to do".
            return {"ok": False, "applies": True, "action": "none", "verdict": verdict,
                    "error": ("work_order_redo: a reviewer returned a verdict but no "
                              "upstream payload names a task_md_path that exists")}

        commit_sha = _commit_sha(payloads)
        run_cost = _run_cost(payloads)
        text = task_md_path.read_text(encoding="utf-8")
        fields = redo_policy.read_frontmatter_fields(text)
        decision = redo_policy.decide(
            verdict, reason, fields=fields,
            max_redos=int(config["max_redos"]),
            max_spend_usd=float(config["max_redo_spend_usd"] or 0.0),
            run_cost_usd=run_cost,
        )
        new_text = redo_policy.apply(
            text, decision, reviewer=reviewer, reason=reason, redo_scope=redo_scope,
            commit_sha=commit_sha, run_cost_usd=run_cost,
            feedback_window=int(config["feedback_window"]),
        )
        if new_text != text:
            task_md_path.write_text(new_text, encoding="utf-8")
        after = redo_policy.read_frontmatter_fields(new_text)
        logger.info("work_order_redo: %s → %s (%s) %s", slice_id, decision.action,
                    decision.bound or decision.verdict, decision.detail)
        return {
            "ok": True,
            "applies": True,
            "action": decision.action,
            "verdict": decision.verdict,
            "bound": decision.bound,
            "reviewer": reviewer,
            "reason": redo_policy.normalize_reason(reason),
            "redo_count": _int(after.get("redo_count")),
            "attempts": _int(after.get("attempts")),
            "max_redos": decision.max_redos,
            "spent_usd": _float(after.get("spent_usd")),
            "run_cost_usd": round(run_cost, 6),
            "new_status": decision.new_status,
            "slice_id": slice_id,
            "task_md_path": str(task_md_path),
            "detail": decision.detail,
        }


# ── reading the upstream payloads ────────────────────────────────────────


def _get(payload: Any, key: str) -> Any:
    if isinstance(payload, dict):
        return payload.get(key)
    return getattr(payload, key, None)


def _work_order(payloads: dict[str, Any]) -> tuple[Path | None, str]:
    for p in payloads.values():
        path = _get(p, "task_md_path")
        if path:
            return Path(str(path)).expanduser(), str(_get(p, "slice_id") or Path(str(path)).stem)
    return None, ""


def _collect_verdicts(payloads: dict[str, Any]) -> dict[str, tuple[str, str, str]]:
    """``{reviewer_id: (verdict, reason, redo_scope)}`` from two shapes:

    * a gate payload carrying ``verdicts: {rid: verdict}`` and ``reasons``
      (gdx-dispatch's ``audit_gate``) — ``missing`` counts as blocked, the
      gate's own rule for a required reviewer that never answered;
    * any payload with a ``verdict`` of its own (a ``Verdict`` dataclass or
      its dict form), keyed by its node id. A direct payload wins over the
      gate's copy because it carries ``redo_scope``.
    """
    found: dict[str, tuple[str, str, str]] = {}
    for node_id, p in payloads.items():
        gate_verdicts = _get(p, "verdicts")
        if isinstance(gate_verdicts, dict):
            reasons = _get(p, "reasons") if isinstance(_get(p, "reasons"), dict) else {}
            for rid, v in gate_verdicts.items():
                v = str(v or "").strip().lower()
                if v in _VERDICTS or v == "missing":
                    found.setdefault(str(rid), (v, str(reasons.get(rid) or ""), ""))
    for node_id, p in payloads.items():
        v = _get(p, "verdict")
        if isinstance(v, str) and v.strip().lower() in _VERDICTS and _get(p, "verdicts") is None:
            found[node_id] = (
                v.strip().lower(),
                str(_get(p, "reason") or ""),
                str(_get(p, "redo_scope") or ""),
            )
    return found


def _overall(verdicts: dict[str, tuple[str, str, str]]) -> tuple[str, str, str, str]:
    """The strictest verdict wins: blocked/missing > redo > accept. Returns
    ``(reviewer, verdict, reason, redo_scope)`` of the reviewer that set it."""
    rid, (v, reason, scope) = max(
        verdicts.items(), key=lambda kv: (_SEVERITY.get(kv[1][0], 0), kv[0]),
    )
    if v == "missing":
        return rid, "blocked", reason or f"{rid} produced no verdict", scope
    return rid, v, reason, scope


def _implementer_failed(payloads: dict[str, Any]) -> bool:
    """Did an implementer upstream declare failure (``success: False``)?
    ``ImplementerResult.success`` is a real boolean; a dict from a
    ``to_implementer_result``-shaped node carries the same key."""
    for p in payloads.values():
        success = _get(p, "success")
        if success is False:
            return True
    return False


def _commit_sha(payloads: dict[str, Any]) -> str:
    for p in payloads.values():
        sha = _get(p, "commit_sha")
        if sha:
            return str(sha)
    return ""


def _run_cost(payloads: dict[str, Any]) -> float:
    """What this run spent, from the usage records (state.json schema 2) or an
    agent session's ``run_cost_usd``. Summed across every upstream payload."""
    total = 0.0
    for p in payloads.values():
        usage = _get(p, "usage")
        if isinstance(usage, dict) and isinstance(usage.get("cost_usd"), (int, float)):
            total += float(usage["cost_usd"])
            continue
        session = _get(p, "session")
        if isinstance(session, dict) and isinstance(session.get("run_cost_usd"), (int, float)):
            total += float(session["run_cost_usd"])
            continue
        cost = _get(p, "cost_usd")
        if isinstance(cost, (int, float)) and not isinstance(cost, bool):
            total += float(cost)
    return total


def _int(value: Any) -> int:
    try:
        return int(str(value or 0).strip().strip("\"'"))
    except ValueError:
        return 0


def _float(value: Any) -> float:
    try:
        return float(str(value or 0).strip().strip("\"'"))
    except ValueError:
        return 0.0
