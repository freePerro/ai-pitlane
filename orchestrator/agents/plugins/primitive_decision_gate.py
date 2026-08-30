"""DecisionGate — turns an implementer's "I need a human" into a question
that can be answered where the work-order lives.

Before this node, an implementer that stopped for a decision (its standing
instructions tell it to, for migrations, money-math and customer-facing
changes the acceptance criteria do not settle) came back as a *failed run*:
``no new commits after dispatch … the agent said: <prose>``. The halt
classifier then labelled that prose by substring — ``missing_env`` if it
contained "not set", ``budget_exceeded`` if it mentioned a budget — the issue
got a "did not complete" comment, and the work-order sat ``in_progress``
forever because nothing flips it back.

This node runs on a NON-required edge from the implementer, so it sees the
failure rather than being skipped by it. When the implementer's closing
message carries a ```` ```decision ```` block (see
``orchestrator.decision_block``), it:

1. writes a ``## Decisions needed`` section into the work-order,
2. flips the frontmatter to ``status: needs_decision`` (the picker only
   takes ``pending``, so the order is parked, not lost),
3. appends an audit line, and
4. fails with a namespaced message — ``needs_decision: D1 …`` — that the
   halt classifier and the issue reporter recognise *structurally*.

When the implementer succeeded, or stopped without a decision block, this
node returns ``ok: True`` and changes nothing: it must never turn an ordinary
failure into a question, or a green run into anything.

A work-order that comes back here a second time is flipped to ``blocked``
instead — re-asking is the loop failure mode (LangGraph's interrupt docs warn
about the same shape), and two rounds of questions means the order needs
rewriting, not a third round.

Wire: ``impl → decision_gate`` (required=false), ``pick → decision_gate``
(required=true, for the path), then ``decision_gate → halt / report /
report_issue`` (required=false) like every other failure source.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from orchestrator.agents import register, with_schema_defaults
from orchestrator.decision_block import (
    NEEDS_DECISION_SENTINEL,
    Question,
    count_status_flips,
    flip_status,
    parse_decision_block,
    render_needed_section,
    upsert_section,
)
from orchestrator.work_order_log import append_status_update

logger = logging.getLogger(__name__)

_DEFAULT_STATUS = "needs_decision"
_DEFAULT_CAP_STATUS = "blocked"


@register("primitive", "decision_gate")
class DecisionGatePrimitive:
    """Park a work-order on the implementer's questions instead of failing it."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "status": {
                    "type": "string",
                    "default": _DEFAULT_STATUS,
                    "description": (
                        "Frontmatter status a questioned work-order is parked "
                        "at. Anything but 'pending' keeps it out of the picker."
                    ),
                },
                "max_rounds": {
                    "type": "integer",
                    "default": 1,
                    "minimum": 1,
                    "description": (
                        "Rounds of questions one work-order may go through "
                        "before coming back here flips it to 'blocked' instead. "
                        "Default 1: ask once; an order that needs a second "
                        "round needs rewriting, not more answers."
                    ),
                },
                "where_to_answer": {
                    "type": "string",
                    "default": "answer in the dashboard's Work queue",
                    "description": "Appended to the instructions written into the order.",
                },
            },
            "additionalProperties": False,
        }

    @classmethod
    def output_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "ok": {"type": "boolean",
                       "description": "False only when questions were parked."},
                "applies": {"type": "boolean",
                            "description": "Whether the implementer asked anything."},
                "outcome": {"type": "string",
                            "description": "no_decision | needs_decision | blocked"},
                "error": {"type": "string",
                          "description": f"Starts with '{NEEDS_DECISION_SENTINEL}' when parked."},
                "questions": {"type": "array", "items": {"type": "object"}},
                "slice_id": {"type": "string"},
                "task_md_path": {"type": "string"},
                "detail": {"type": "string"},
            },
        }

    def run(
        self,
        inputs: dict[str, Any],
        execution_context: Any,
        config: dict,
    ) -> dict[str, Any]:
        config = with_schema_defaults(type(self), config)
        payloads = [getattr(v, "output", v) for v in (inputs or {}).values()]

        impl = _implementer_payload(payloads)
        if impl is None:
            return {"ok": True, "applies": False, "outcome": "no_decision",
                    "detail": "no implementer output upstream"}
        if getattr(impl, "success", None) is not False:
            return {"ok": True, "applies": False, "outcome": "no_decision",
                    "detail": "the implementer committed; nothing to decide"}

        questions, why_not = parse_decision_block(_closing_message(impl))
        if not questions:
            return {"ok": True, "applies": False, "outcome": "no_decision",
                    "detail": f"the implementer stopped, but asked nothing ({why_not})"}

        task_md_path, slice_id = _work_order(payloads)
        if task_md_path is None or not task_md_path.is_file():
            # The question exists but there is nowhere to put it. That is a
            # real failure of the graph's wiring, and it must not pretend to
            # be a parked question.
            return {"ok": False, "applies": True, "outcome": "error",
                    "error": ("decision_gate: the implementer asked questions "
                              "but no upstream payload names a task_md_path "
                              "that exists"),
                    "questions": [q.to_dict() for q in questions]}

        text = task_md_path.read_text(encoding="utf-8")
        rounds = count_status_flips(text, str(config["status"]))
        if rounds >= int(config["max_rounds"]):
            new_status = _DEFAULT_CAP_STATUS
            note = (f"asked {rounds} round(s) of questions already; "
                    f"parked as {new_status} — rewrite the order")
            outcome = "blocked"
        else:
            new_status = str(config["status"])
            note = "implementer asked " + ", ".join(q.id for q in questions)
            outcome = "needs_decision"

        text = upsert_section(text, render_needed_section(
            questions, where_to_answer=str(config.get("where_to_answer") or "")))
        text = flip_status(text, new_status)
        text = append_status_update(text, new_status=new_status,
                                    note=f"decision_gate: {note}")
        task_md_path.write_text(text, encoding="utf-8")
        logger.info("decision_gate: %s -> %s (%s)", task_md_path.name, new_status, note)

        summary = "; ".join(f"{q.id} {q.question}" for q in questions)
        return {
            "ok": False,
            "applies": True,
            "outcome": outcome,
            "error": f"{NEEDS_DECISION_SENTINEL} {summary} — {note}",
            "questions": [q.to_dict() for q in questions],
            "slice_id": slice_id or task_md_path.stem,
            "task_md_path": str(task_md_path),
            "status": new_status,
            "detail": f"{task_md_path.name} parked at status: {new_status}",
        }


# ── helpers ──────────────────────────────────────────────────────────


def _implementer_payload(payloads: list[Any]) -> Any:
    """The ImplementerResult upstream, if any. Ducked, not isinstance'd —
    the runtime hands over whatever the plugin returned."""
    for p in payloads:
        if hasattr(p, "success") and hasattr(p, "error"):
            return p
    return None


def _closing_message(impl: Any) -> str:
    """Where the decision block lives: the full closing message when the
    implementer recorded one, else the (400-char, newline-collapsed) error."""
    session = getattr(impl, "session", None)
    if isinstance(session, dict):
        closing = session.get("closing_message")
        if isinstance(closing, str) and closing.strip():
            return closing
    return str(getattr(impl, "error", "") or "")


def _work_order(payloads: list[Any]) -> tuple[Path | None, str]:
    for p in payloads:
        if not isinstance(p, dict):
            continue
        raw = p.get("task_md_path")
        if raw:
            return Path(str(raw)).expanduser(), str(p.get("slice_id") or "")
    return None, ""


__all__ = ["DecisionGatePrimitive", "Question"]
