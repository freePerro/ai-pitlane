"""Default Supervisor plugin — wraps the pure-Python classifier.
Zero LLM calls. Registers under kind 'deterministic_python'."""

import logging
import re
from datetime import datetime

from orchestrator.agents import register
from orchestrator.agents.protocols import (
    Supervisor,
    SupervisorClassification,
)
from orchestrator.supervisor_classifier import (
    _DANGEROUS_BLOCKER_PATTERNS,
    _TOKEN_REGEXES,
    classify_beacon_state,
)

logger = logging.getLogger(__name__)


@register("supervisor", "deterministic_python")
class DeterministicPythonSupervisor(Supervisor):
    """Wraps existing classify_beacon_state function."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "healthy_window_minutes": {
                    "type": "integer",
                    "minimum": 1,
                    "default": 15,
                    "description": "Recent-beacon window classified as healthy",
                },
                "in_progress_max_minutes": {
                    "type": "integer",
                    "minimum": 1,
                    "default": 90,
                    "description": "Max age for *_in_progress to remain healthy",
                },
                "dangerous_blocker_patterns": {
                    "type": "array",
                    "items": {"type": "string"},
                    "default": list(_DANGEROUS_BLOCKER_PATTERNS),
                    "description": "Blocked-state substrings that force human alert",
                },
                "token_regexes": {
                    "type": "array",
                    "items": {"type": "string"},
                    "default": [r.pattern for r in _TOKEN_REGEXES],
                    "description": "Regexes used to match blocker tokens against recent commit subjects",
                },
            },
            "additionalProperties": False,
        }

    def classify(
        self,
        beacon_text: str,
        git_log_subjects: list[tuple[str, str]],
        journalctl_tail: list[str],
        now_utc: datetime,
        config: dict,
    ) -> SupervisorClassification:
        """Delegate to pure-Python classifier logic."""
        healthy_window_minutes = _coerce_positive_int(
            config.get("healthy_window_minutes"), 15,
        )
        in_progress_max_minutes = _coerce_positive_int(
            config.get("in_progress_max_minutes"), 90,
        )
        dangerous_patterns = _coerce_string_list(
            config.get("dangerous_blocker_patterns"),
            default=list(_DANGEROUS_BLOCKER_PATTERNS),
        )
        token_regexes = _compile_token_regexes(
            config.get("token_regexes"),
            default=[r.pattern for r in _TOKEN_REGEXES],
        )
        result = classify_beacon_state(
            beacon_text=beacon_text,
            git_log_subjects=git_log_subjects,
            journalctl_tail=journalctl_tail,
            now_utc=now_utc,
            healthy_window_minutes=healthy_window_minutes,
            in_progress_max_minutes=in_progress_max_minutes,
            dangerous_blocker_patterns=tuple(dangerous_patterns),
            token_regexes=tuple(token_regexes),
        )
        return SupervisorClassification.from_classifier_result(result)


def _coerce_positive_int(value: object, default: int) -> int:
    if not isinstance(value, (str, int, float)):
        return default
    try:
        parsed = int(value)
        return parsed if parsed >= 1 else default
    except (TypeError, ValueError):
        return default


def _coerce_string_list(value: object, default: list[str]) -> list[str]:
    if not isinstance(value, list):
        return list(default)
    out: list[str] = []
    for item in value:
        if isinstance(item, str) and item.strip():
            out.append(item.strip())
    return out or list(default)


def _compile_token_regexes(
    value: object, default: list[str],
) -> list[re.Pattern[str]]:
    patterns = _coerce_string_list(value, default=default)
    compiled: list[re.Pattern[str]] = []
    for pattern in patterns:
        try:
            compiled.append(re.compile(pattern, re.IGNORECASE))
        except re.error as exc:
            logger.warning("Invalid supervisor token regex %r: %s", pattern, exc)
    return compiled or list(_TOKEN_REGEXES)
