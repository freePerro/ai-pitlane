"""Turn a stuck run into a *labeled* halt — category, severity, retryable.

Sprint ERG-1 / CQ-2 S2. The finish line for the autonomous loop is: drop a
work-order, walk away, come back to either a green commit or "a labeled
halt that names what stopped it." Without this, an unattended failure comes
back as a beacon blocker string — prose a person has to read and interpret,
which is exactly the pacing the loop is supposed to remove.

Deterministic, zero LLM calls, in the tradition of
``supervisor_classifier``: *"classification of file state is deterministic,
and paying an LLM to do it was pure waste."* Pattern tables in, structured
verdict out.

The categories are not invented. They are the failure classes this project
has actually hit, as recorded in Doug's failure-pattern tracker
(``container-drift``, ``missing-env``, ``import-error``) plus the ones
CQ-2's plan named from the circuit-board sketch.

**The rule that keeps it honest: never guess.** An unrecognised blocker is
``unknown`` at medium severity and never retryable. A loop that retries a
failure it does not understand is worse than one that stops — and a
classifier that guesses confidently is worse than one that admits it
cannot tell.
"""
from __future__ import annotations

import re
from typing import Final

from orchestrator.agents import register
from orchestrator.decision_block import NEEDS_DECISION_SENTINEL
from orchestrator.agents.protocols import (
    HaltDetector,
    HaltSignal,
    Severity,
    SystemState,
)

# Beacon states that mean "this run is not going anywhere on its own".
_HALTED_STATES: Final[frozenset[str]] = frozenset({
    "blocked",
    "arbitration_required",
})

# category -> (patterns, severity, retryable, what it means)
#
# Order matters: the first category whose pattern matches wins, so the
# specific sit above the general. `transient` is deliberately last of the
# real categories — a rate-limit message that also mentions an import error
# is an import error that happened to be rate-limited, not the reverse.
_RULES: Final[tuple[tuple[str, tuple[str, ...], Severity, bool], ...]] = (
    (
        "missing_env",
        (
            "environment variable", "env var", "not set", "unset",
            "keyerror", "missing env", "_api_key", "api key",
        ),
        "blocker",
        False,
    ),
    (
        "import_error",
        (
            "importerror", "modulenotfounderror", "no module named",
            "cannot import name", "import error",
        ),
        "blocker",
        False,
    ),
    (
        "container_drift",
        (
            "container", "docker", "image not found", "no such image",
            "compose", "unhealthy",
        ),
        "high",
        False,
    ),
    (
        # Above budget_exceeded on purpose: "ContextBudgetError" contains
        # "budget", and a prompt that does not fit the model's window is not
        # a spending problem. Raised by agents/local_llm before the call, or
        # read from vLLM's 400 body when the window was unknown.
        "context_overflow",
        (
            "context_overflow", "contextbudgeterror", "maximum context length",
            "context window", "exceeds the available context",
            # the syv-ai vLLM fork's wording, observed live 2026-08-31
            "max_model_len",
        ),
        "high",
        False,
    ),
    (
        "budget_exceeded",
        (
            "budget", "daily_usd_cap", "budgetexceeded", "max_dollars",
            "spend limit", "quota",
        ),
        "high",
        False,
    ),
    (
        "contract_drift",
        (
            "contract", "schema mismatch", "signature", "baseline_stale",
            "baseline stale", "drift",
        ),
        "high",
        False,
    ),
    (
        "redo_loop",
        (
            "redo-loop", "redo loop", "consecutive", "circuit-breaker",
            "re-dispatch", "max_commits",
        ),
        "high",
        False,
    ),
    (
        "transient",
        (
            "timeout", "timed out", "rate limit", "overloaded",
            "connection refused", "connection reset", "502", "503",
            "temporarily unavailable",
        ),
        "medium",
        True,
    ),
)

_WORD_BOUNDARY_SAFE = re.compile(r"^[a-z0-9_]+$")


def classify_blocker(blocker: str) -> tuple[str, Severity, bool]:
    """Map a blocker string to ``(category, severity, retryable)``.

    Pure and exported so the table can be tested directly, and so anything
    else that has a blocker string — a dashboard, a report writer — can
    label it the same way rather than inventing a second taxonomy.
    """
    text = (blocker or "").lower()
    if not text.strip():
        return ("unknown", "medium", False)
    # A parked question is not a failure to diagnose. decision_gate emits a
    # namespaced sentinel precisely so this check is structural: the prose
    # rules below would otherwise read "the criteria do not set X" as
    # missing_env. Checked first, on purpose.
    if NEEDS_DECISION_SENTINEL in text:
        return ("needs_decision", "medium", False)
    for category, patterns, severity, retryable in _RULES:
        for pattern in patterns:
            if pattern in text:
                return (category, severity, retryable)
    return ("unknown", "medium", False)


@register("halt_detector", "classifier")
class HaltClassifier(HaltDetector):
    """Classifies a halted beacon into a structured, machine-readable signal.

    Fires only when the run is actually stuck: a halted beacon state, or a
    non-empty blocker. A healthy run returns ``None`` and the graph carries
    on — a halt detector that fires on a working system is an alarm nobody
    will keep listening to.
    """

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "enabled": {
                    "type": "boolean",
                    "default": True,
                    "description": "Set false to disable this detector entirely.",
                },
                "halted_states": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Beacon states treated as halted. Defaults to "
                        "blocked and arbitration_required."
                    ),
                },
                "fire_on_blocker_text": {
                    "type": "boolean",
                    "default": True,
                    "description": (
                        "Also fire when the beacon carries blocker text even "
                        "though its state does not say halted."
                    ),
                },
            },
            "additionalProperties": False,
        }

    @classmethod
    def output_schema(cls) -> dict:
        """ERG-1 S2: what downstream nodes can read off this one."""
        return {
            "type": "object",
            "properties": {
                "category": {
                    "type": "string",
                    "description": (
                        "One of: missing_env, import_error, container_drift, "
                        "budget_exceeded, contract_drift, redo_loop, "
                        "transient, unknown."
                    ),
                },
                "severity": {"type": "string", "description": "blocker|high|medium."},
                "retryable": {
                    "type": "boolean",
                    "description": "True only for transient failures.",
                },
                "reason": {"type": "string", "description": "The blocker text."},
            },
        }

    def __init__(
        self,
        enabled: bool = True,
        halted_states: list[str] | None = None,
        fire_on_blocker_text: bool = True,
    ) -> None:
        self.enabled = bool(enabled)
        self.halted_states = (
            frozenset(str(s).strip().lower() for s in halted_states)
            if halted_states
            else _HALTED_STATES
        )
        self.fire_on_blocker_text = bool(fire_on_blocker_text)

    def tick(self, state: SystemState) -> HaltSignal | None:
        if not self.enabled:
            return None

        beacon_state = (state.beacon_state or "").strip().lower()
        blocker = (state.beacon_blocker or "").strip()
        failures = list(getattr(state, "node_failures", []) or [])

        is_halted = beacon_state in self.halted_states
        has_blocker = bool(blocker) and self.fire_on_blocker_text
        has_failures = bool(failures)
        if not (is_halted or has_blocker or has_failures):
            return None

        # The beacon describes the loop between runs; node failures describe
        # THIS run. When a node has failed, that is the more specific and
        # more recent account of what stopped things, so it wins.
        if failures:
            # A decision request explains the implementer's own "no new
            # commits" failure that precedes it in run order, so it wins.
            decisions = [f for f in failures if NEEDS_DECISION_SENTINEL in str(f[1])]
            node_id, message = (decisions or failures)[0]
            blocker = f"{node_id}: {message}"
            if len(failures) > 1:
                others = ", ".join(nid for nid, _ in failures[1:])
                blocker = f"{blocker} (also failed: {others})"

        category, severity, retryable = classify_blocker(blocker)
        if not blocker:
            reason = f"beacon state {beacon_state!r} with no blocker text"
        else:
            reason = blocker

        return HaltSignal(
            detector_kind="classifier",
            severity=severity,
            reason=reason,
            category=category,
            retryable=retryable,
        )
