"""A halt that names what stopped it (ERG-1 / CQ-2 S2).

The autonomous loop's finish line is: drop a work-order, walk away, come
back to a green commit *or a labeled halt that names what stopped it*.
Before this, an unattended failure came back as a beacon blocker string —
prose a person has to read and interpret, which is the pacing the loop
exists to remove.

The rule these tests exist to protect is the one that makes the label
trustworthy: **never guess**. An unrecognised blocker is ``unknown``, and
``unknown`` is never retryable. A loop that retries a failure it does not
understand is worse than one that stops.
"""
from __future__ import annotations

import json

import pytest

from orchestrator.agents import _builtin_registry, _REGISTRY  # noqa: F401
from orchestrator.agents.plugins.halt_classifier import (
    HaltClassifier,
    classify_blocker,
)
from orchestrator.agents.protocols import HaltSignal, SystemState


def _state(blocker: str = "", beacon_state: str = "blocked") -> SystemState:
    return SystemState(beacon_state=beacon_state, beacon_blocker=blocker)


# ── one branch per category, from real failure text ─────────────────


@pytest.mark.parametrize(
    "blocker,expected",
    [
        ("ANTHROPIC_API_KEY is not set in the environment", "missing_env"),
        ("ModuleNotFoundError: No module named 'orchestrator.foo'", "import_error"),
        ("container local_5060 is unhealthy after restart", "container_drift"),
        ("daily_usd_cap exceeded for project cc-v2", "budget_exceeded"),
        ("ContextBudgetError: context_overflow: input is ~26,100 tokens, which "
         "leaves no room in ornith-1.5-35b's 32,768-token window", "context_overflow"),
        ("vLLM request failed: HTTP 400: This model's maximum context length is "
         "32768 tokens. However, you requested 41000 tokens", "context_overflow"),
        ("contract baseline_stale: probe output differs from fixture", "contract_drift"),
        ("redo-loop: slice re-dispatched 4 times without progress", "redo_loop"),
        ("upstream returned 503 temporarily unavailable", "transient"),
    ],
)
def test_each_category_is_recognised(blocker: str, expected: str):
    category, _severity, _retryable = classify_blocker(blocker)
    assert category == expected


def test_an_unrecognised_blocker_is_unknown_and_never_retryable():
    """The never-guess rule. A confident wrong label is worse than none."""
    category, severity, retryable = classify_blocker(
        "the flux capacitor desynchronised from the warp core"
    )
    assert category == "unknown"
    assert severity == "medium"
    assert retryable is False


def test_only_transient_failures_are_retryable():
    """Otherwise the field is decoration and a loop would retry a dead run."""
    for blocker, _ in [
        ("ANTHROPIC_API_KEY not set", None),
        ("ImportError: cannot import name x", None),
        ("daily_usd_cap exceeded", None),
        ("redo-loop detected", None),
        ("context_overflow: input leaves no room in the window", None),
        ("nothing recognisable here", None),
    ]:
        assert classify_blocker(blocker)[2] is False, blocker
    assert classify_blocker("request timed out after 60s")[2] is True


def test_a_prompt_that_does_not_fit_is_not_a_spending_problem():
    """``ContextBudgetError`` contains the word budget. It must land in
    ``context_overflow``, not ``budget_exceeded`` — a retry with a bigger
    spend cap would not help, a shorter files_in would."""
    blocker = "ContextBudgetError: context_overflow: input is ~26,100 tokens"
    assert classify_blocker(blocker)[0] == "context_overflow"


def test_a_specific_category_beats_a_general_one():
    """A rate-limited import failure is an import failure."""
    blocker = "ModuleNotFoundError: no module named x (after rate limit backoff)"
    assert classify_blocker(blocker)[0] == "import_error"


def test_an_empty_blocker_is_unknown_not_a_crash():
    assert classify_blocker("") == ("unknown", "medium", False)
    assert classify_blocker("   ") == ("unknown", "medium", False)


# ── the detector ────────────────────────────────────────────────────


def test_a_healthy_run_does_not_fire():
    """An alarm that fires on a working system is one nobody keeps hearing."""
    detector = HaltClassifier()
    assert detector.tick(_state(blocker="", beacon_state="claude_in_progress")) is None


def test_a_blocked_beacon_fires_with_a_label():
    signal = HaltClassifier().tick(_state("ImportError: cannot import name Foo"))
    assert isinstance(signal, HaltSignal)
    assert signal.category == "import_error"
    assert signal.severity == "blocker"
    assert signal.retryable is False
    assert signal.detector_kind == "classifier"


def test_blocker_text_alone_fires_even_when_the_state_looks_fine():
    signal = HaltClassifier().tick(
        _state("daily_usd_cap exceeded", beacon_state="claude_in_progress")
    )
    assert signal is not None and signal.category == "budget_exceeded"


def test_that_can_be_turned_off():
    detector = HaltClassifier(fire_on_blocker_text=False)
    assert detector.tick(
        _state("daily_usd_cap exceeded", beacon_state="claude_in_progress")
    ) is None


def test_a_halted_state_with_no_blocker_text_still_reports_something_useful():
    signal = HaltClassifier().tick(_state("", beacon_state="arbitration_required"))
    assert signal is not None
    assert signal.category == "unknown"
    assert "arbitration_required" in signal.reason


def test_disabled_never_fires():
    assert HaltClassifier(enabled=False).tick(_state("ImportError: x")) is None


def test_halted_states_are_configurable():
    detector = HaltClassifier(halted_states=["my_custom_halt"], fire_on_blocker_text=False)
    assert detector.tick(_state("", beacon_state="my_custom_halt")) is not None
    assert detector.tick(_state("", beacon_state="blocked")) is None


# ── it has to leave the process ─────────────────────────────────────


def test_the_signal_survives_json():
    """A halt that cannot be serialized cannot be reported to anything
    outside this process — which is the entire point of labelling it."""
    signal = HaltClassifier().tick(_state("connection refused talking to vLLM"))
    assert signal is not None
    payload = json.loads(json.dumps(signal.to_dict()))
    assert payload["category"] == "transient"
    assert payload["retryable"] is True
    assert payload["severity"] == "medium"
    assert set(payload) == {
        "detector_kind", "severity", "reason", "arbitration_file",
        "category", "retryable",
    }


def test_existing_signals_keep_their_defaults():
    """Additive change: every detector written before this still works."""
    old = HaltSignal(detector_kind="consecutive_redo", severity="high", reason="r")
    assert old.category == "unknown"
    assert old.retryable is False


# ── it coexists with what was already there ─────────────────────────


def test_it_is_registered_alongside_the_existing_detector():
    assert ("halt_detector", "classifier") in _REGISTRY
    assert ("halt_detector", "consecutive_redo") in _REGISTRY


def test_it_does_not_disturb_the_supervisor_classifier():
    """Both classify state; they must not be the same thing wearing two hats.

    The supervisor answers "is the loop healthy"; this answers "what kind of
    failure is this". CQ-2 flagged the overlap as an open question — this
    pins that they are independent.
    """
    from orchestrator.supervisor_classifier import Verdict, classify_beacon_state

    assert {v.value for v in Verdict} == {
        "HEALTHY", "STUCK_RECOVERABLE", "STUCK_NEEDS_HUMAN", "UNKNOWN",
    }
    assert callable(classify_beacon_state)


# ── the label has to reach a failure that happened in THIS run ───────


def test_a_node_failure_in_this_run_produces_a_label():
    """The gap that made the loop's second half unfinished.

    The beacon describes the loop *between* runs. A node that failed
    inside the current run never reaches it, so a classifier reading only
    the beacon returned None on a genuinely failed run — the run knew it
    had failed and the halt came back empty.
    """
    signal = HaltClassifier().tick(
        SystemState(
            beacon_state="",
            beacon_blocker="",
            node_failures=[
                ("impl", "no new commits after dispatch (rc=1); "
                         "stderr_tail=\"ModuleNotFoundError: No module named 'x'\"")
            ],
        )
    )
    assert signal is not None
    assert signal.category == "import_error"
    assert signal.severity == "blocker"
    assert signal.retryable is False
    assert signal.reason.startswith("impl: ")


def test_a_run_failure_outranks_a_stale_beacon():
    """Both present: the run is more specific and more recent."""
    signal = HaltClassifier().tick(
        SystemState(
            beacon_state="blocked",
            beacon_blocker="daily_usd_cap exceeded",       # stale, from before
            node_failures=[("impl", "connection refused talking to vLLM")],
        )
    )
    assert signal is not None
    assert signal.category == "transient"
    assert signal.retryable is True
    assert "impl:" in signal.reason


def test_several_failures_are_all_named():
    signal = HaltClassifier().tick(
        SystemState(
            beacon_state="",
            beacon_blocker="",
            node_failures=[("impl", "ImportError: x"), ("checks", "blocked")],
        )
    )
    assert signal is not None
    assert "also failed: checks" in signal.reason


def test_a_clean_run_still_produces_no_halt():
    """The no-false-alarm rule, now that a third trigger exists."""
    assert HaltClassifier().tick(
        SystemState(
            beacon_state="claude_in_progress",
            beacon_blocker="",
            node_failures=[],
        )
    ) is None


def test_a_detector_written_before_this_still_works():
    """node_failures is optional with a safe default."""
    state = SystemState(beacon_state="blocked", beacon_blocker="ImportError: x")
    assert state.node_failures == []
    assert HaltClassifier().tick(state) is not None


# ── a parked question is not a failure to diagnose (docs/0014) ──────


def test_a_decision_request_is_labelled_structurally_not_by_prose():
    """The sentinel wins even when the prose would match a rule: this text
    contains "not set", which is a missing_env pattern."""
    from orchestrator.decision_block import NEEDS_DECISION_SENTINEL
    blocker = (f"decision_gate: {NEEDS_DECISION_SENTINEL} D1 the acceptance "
               "criteria do not set the rounding rule — implementer asked D1")
    assert classify_blocker(blocker) == ("needs_decision", "medium", False)
    # Sanity: without the sentinel that same prose is misread, which is the
    # reason the sentinel exists.
    assert classify_blocker("the acceptance criteria do not set the rule")[0] == "missing_env"


def test_the_decision_explains_the_implementers_earlier_failure():
    """impl fails first ("no new commits"), decision_gate second. The halt
    must name the question, not the symptom that precedes it in run order."""
    from orchestrator.decision_block import NEEDS_DECISION_SENTINEL
    state = SystemState(
        beacon_state="", beacon_blocker="",
        node_failures=[
            ("impl", "no new commits after dispatch (rc=0); the agent said: I need a decision"),
            ("decision_gate", f"{NEEDS_DECISION_SENTINEL} D1 Round how? — implementer asked D1"),
        ],
    )
    signal = HaltClassifier().tick(state)
    assert signal is not None
    assert signal.category == "needs_decision"
    assert signal.retryable is False
    assert signal.reason.startswith("decision_gate:")
