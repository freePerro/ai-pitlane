"""Per-node sessions: continuity, and what each node is actually costing.

Doug, 2026-08-25: *"the option for it to be conversational continuity or
not… we also need a way to keep track of how much context it has used and
what model it is using."*

Two things, one mechanism. ``claude -p --output-format json`` returns the
session id, the token usage and the model in a single payload, so a node
that asks for telemetry gets continuity for free and vice versa.

**Continuity is opt-in per node, deliberately.** A node doing repeated
work in one area benefits from remembering what it did last time. A node
running unrelated one-shot tasks is actively harmed by it: context grows
every run until it crowds out the task, and a session that goes wrong
stays wrong until someone clears it. So ``session_mode`` defaults to
``stateless`` — the behaviour every existing node already has — and
``reset_session`` exists because the failure mode needs an exit.

State lives beside the run history, one file per node, keyed by project
and node id so two graphs can use the same node id without colliding.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

VALID_SESSION_MODES = ("stateless", "continue")

_SAFE = re.compile(r"[^A-Za-z0-9_.-]+")

SESSION_MODE_SCHEMA: dict = {
    "type": "string",
    "enum": list(VALID_SESSION_MODES),
    "default": "stateless",
    "description": (
        "stateless: a fresh conversation every run — no memory, no growth. "
        "continue: this node resumes its own conversation, so it remembers "
        "previous runs. Continuity helps a node that works the same area "
        "repeatedly and hurts one doing unrelated one-shot tasks, because "
        "context grows every run."
    ),
}

RESET_SESSION_SCHEMA: dict = {
    "type": "boolean",
    "default": False,
    "description": (
        "Start a new conversation on the next run, discarding this node's "
        "stored session. The way out when a continued session has gone bad."
    ),
}


@dataclass
class NodeSession:
    """What one node remembers, and what it has spent doing so."""

    node_id: str = ""
    project: str = ""
    session_id: str | None = None
    model: str | None = None
    context_window: int | None = None
    #: Prompt size on the most recent run — the number that answers
    #: "how close is this node to filling its context window".
    last_context_tokens: int = 0
    last_output_tokens: int = 0
    #: Cumulative across every run this session has had.
    runs: int = 0
    total_turns: int = 0
    total_input_tokens: int = 0
    total_output_tokens: int = 0
    total_cost_usd: float = 0.0
    #: Why context occupancy is missing, when it is. Set rather than left
    #: to be inferred: a blank percentage and an unmeasurable one look the
    #: same to a reader, and only one of them is a defect.
    context_note: str | None = None
    last_run_at: str | None = None
    last_error: str | None = None
    history: list[dict] = field(default_factory=list)

    @property
    def context_pct(self) -> float | None:
        """Percent of the window the last run occupied, or None if unknown.

        ``None`` and ``0.0`` are different claims and the second one is a
        lie: a run whose occupancy cannot be derived is not a run that used
        nothing. A ``context_note`` is exactly the record that it cannot,
        so its presence means no percentage exists.
        """
        if self.context_note or not self.context_window:
            return None
        if not self.last_context_tokens:
            return None
        pct = round(100.0 * self.last_context_tokens / self.context_window, 1)
        # Belt and braces. A percentage over 100 means the inputs disagreed,
        # and passing it on would be repeating their mistake with more
        # confidence than either of them had.
        return pct if pct <= 100.0 else None

    def summary(self) -> dict:
        """The compact form a graph output or a UI should show."""
        return {
            "session_id": self.session_id,
            "model": self.model,
            "context_tokens": self.last_context_tokens,
            "context_window": self.context_window,
            "context_pct": self.context_pct,
            "context_note": self.context_note,
            "runs": self.runs,
            "total_turns": self.total_turns,
            "total_cost_usd": round(self.total_cost_usd, 6),
        }


def session_path(root: Path, project: str, node_id: str) -> Path:
    """One file per node, namespaced by project.

    Two graphs may both have a node called ``impl``; without the project in
    the key they would silently share a conversation.
    """
    safe_project = _SAFE.sub("_", project or "_")
    safe_node = _SAFE.sub("_", node_id or "_")
    return root / safe_project / f"{safe_node}.json"


def load_session(root: Path, project: str, node_id: str) -> NodeSession:
    """Read a node's session, or an empty one.

    A corrupt file yields a fresh session rather than raising: losing
    continuity is a far smaller problem than failing a run, and the reason
    is logged so it is not silent.
    """
    path = session_path(root, project, node_id)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return NodeSession(node_id=node_id, project=project)
    except (OSError, ValueError) as exc:
        logger.warning("node session %s unreadable, starting fresh: %s", path, exc)
        return NodeSession(node_id=node_id, project=project)
    known = {f for f in NodeSession.__dataclass_fields__}
    return NodeSession(**{k: v for k, v in data.items() if k in known})


def save_session(root: Path, session: NodeSession) -> None:
    """Persist a node's session. Best effort — never fails a run."""
    path = session_path(root, session.project, session.node_id)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(session), indent=2) + "\n", encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:
        logger.warning("could not persist node session %s: %s", path, exc)


def parse_claude_result(stdout: str) -> dict[str, Any]:
    """Pull session id, model, usage and cost out of ``--output-format json``.

    Tolerant on purpose: the payload is another program's output and its
    shape is not ours to guarantee. Anything missing comes back absent
    rather than raising, because telemetry must never be the reason a node
    that did its work is reported as failed.
    """
    text = (stdout or "").strip()
    if not text:
        return {}
    payload: Any = None
    for line in reversed(text.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            payload = json.loads(line)
            break
        except ValueError:
            continue
    if not isinstance(payload, dict):
        return {}

    usage = payload.get("usage") or {}
    model_usage = payload.get("modelUsage") or {}
    model_name, model_stats = None, {}
    if isinstance(model_usage, dict) and model_usage:
        model_name, model_stats = next(iter(model_usage.items()))
        if not isinstance(model_stats, dict):
            model_stats = {}

    def _int(source: dict, *keys: str) -> int:
        total = 0
        for key in keys:
            value = source.get(key)
            if isinstance(value, (int, float)):
                total += int(value)
        return total

    # Summed across every turn of the run, not the size of the final prompt.
    #
    # This was reported as context-window OCCUPANCY until 2026-08-26, when a
    # 51-turn run reported 112.7% of a 1,000,000 window and gave itself away.
    # A single-turn run makes the two look identical, which is why it stood.
    # It is the same mistake this file already documents for Codex — and
    # having written CODEX_CONTEXT_NOTE about exactly this, reporting a
    # percentage that can exceed 100 was the sharper error of the two.
    #
    # True occupancy would need per-turn usage, which `--output-format json`
    # does not carry; `stream-json` does, and is the way to get it properly.
    consumed_tokens = _int(
        usage,
        "input_tokens",
        "cache_read_input_tokens",
        "cache_creation_input_tokens",
    )
    turns = payload.get("num_turns")
    out: dict[str, Any] = {
        "session_id": payload.get("session_id"),
        "model": model_stats.get("canonicalModel") or model_name,
        "context_window": model_stats.get("contextWindow"),
        "input_tokens": consumed_tokens,
        "output_tokens": _int(usage, "output_tokens"),
        "num_turns": turns,
        "cost_usd": payload.get("total_cost_usd"),
        "is_error": bool(payload.get("is_error")),
        "result": payload.get("result"),
    }
    # A single-turn run spent exactly one prompt, so the total IS that
    # prompt and occupancy is real. More than one and it is not — say so
    # rather than divide and hope.
    try:
        single_turn = int(turns) <= 1
    except (TypeError, ValueError):
        single_turn = False
    window = model_stats.get("contextWindow")
    if not single_turn:
        out["context_note"] = CLAUDE_MULTI_TURN_NOTE
    elif window and consumed_tokens > int(window):
        # One turn cannot hold more than the window, so the two numbers
        # contradict each other and neither can be trusted to describe
        # occupancy. Reporting the ratio anyway is how 2500% happens.
        out["context_note"] = (
            f"reported usage ({consumed_tokens:,}) exceeds the stated window "
            f"({int(window):,}), so occupancy cannot be derived"
        )
    else:
        out["context_tokens"] = consumed_tokens
    return {k: v for k, v in out.items() if v is not None}


def record_run(session: NodeSession, parsed: dict[str, Any]) -> NodeSession:
    """Fold one run's telemetry into a node's session."""
    if not parsed:
        return session
    if parsed.get("session_id"):
        session.session_id = parsed["session_id"]
    if parsed.get("model"):
        session.model = parsed["model"]
    if parsed.get("context_window"):
        session.context_window = int(parsed["context_window"])

    # Occupancy and consumption are two different numbers, and only one
    # vendor reports both. ``context_tokens`` is "how full is the window
    # right now"; ``input_tokens`` is "how much has been spent". Codex
    # publishes only the latter — see CODEX_CONTEXT_NOTE — so a missing
    # ``context_tokens`` leaves occupancy alone instead of inventing it.
    if "context_tokens" in parsed:
        session.last_context_tokens = int(parsed.get("context_tokens") or 0)
    session.context_note = parsed.get("context_note")
    session.last_output_tokens = int(parsed.get("output_tokens", 0) or 0)
    session.runs += 1
    session.total_turns += int(parsed.get("num_turns", 0) or 0)
    session.total_input_tokens += int(
        parsed.get("input_tokens", parsed.get("context_tokens", 0)) or 0
    )
    session.total_output_tokens += session.last_output_tokens
    session.total_cost_usd += float(parsed.get("cost_usd", 0.0) or 0.0)
    session.last_run_at = datetime.now(timezone.utc).isoformat()
    session.last_error = parsed.get("error")

    session.history.append({
        "at": session.last_run_at,
        "model": session.model,
        "context_tokens": session.last_context_tokens if not session.context_note else None,
        "context_pct": session.context_pct,
        "cost_usd": round(float(parsed.get("cost_usd", 0.0) or 0.0), 6),
    })
    # Bounded: a continued node runs indefinitely, and an unbounded history
    # would grow the state file without ever being read.
    session.history = session.history[-25:]
    return session


# Codex reports consumption, not occupancy. Its own issue tracker says so:
# "the turn.completed JSONL event reports cumulative session token totals.
# This makes it impossible to determine current context window utilization
# … the cumulative numbers grow across API calls and quickly exceed the
# context window size (e.g. 6.9M cumulative input_tokens against a 272K
# window)" — https://github.com/openai/codex/issues/17539.
#
# Observed directly at codex-cli 0.149.1: a `turn.completed` usage block is
# {input_tokens, cached_input_tokens, cache_write_input_tokens,
# output_tokens, reasoning_output_tokens}. There is no model, no context
# window and no cost anywhere in the stream. Reporting input_tokens as
# "context used" would be a guess, and a wrong one, so it is not reported.
#: Why a multi-turn Claude run reports no occupancy. Kept beside the Codex
#: note because it is the same lesson twice: a usage total is what was
#: spent, and only a single-turn run makes that the same as what is held.
CLAUDE_MULTI_TURN_NOTE = (
    "context occupancy is not derivable for a multi-turn run — the usage "
    "totals cover every turn. Tokens shown are consumption."
)

CODEX_CONTEXT_NOTE = (
    "codex does not report context-window occupancy — its usage totals are "
    "cumulative (openai/codex#17539). Tokens shown are consumption."
)


def parse_codex_events(stdout: str, model: str | None = None) -> dict[str, Any]:
    """Pull thread id and usage out of ``codex exec --json`` JSONL.

    ``model`` is what *we* asked for, read off our own argv — never inferred
    from the output, which does not carry it.
    """
    text = (stdout or "").strip()
    if not text:
        return {}
    thread_id: str | None = None
    usage: dict[str, Any] = {}
    turns = 0
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        if kind == "thread.started" and event.get("thread_id"):
            thread_id = str(event["thread_id"])
        elif kind == "turn.completed":
            turns += 1
            if isinstance(event.get("usage"), dict):
                usage = event["usage"]
    if thread_id is None and not usage and not turns:
        return {}

    def _int(key: str) -> int:
        value = usage.get(key)
        return int(value) if isinstance(value, (int, float)) else 0

    out: dict[str, Any] = {
        "session_id": thread_id,
        "model": model,
        "input_tokens": _int("input_tokens"),
        "output_tokens": _int("output_tokens") + _int("reasoning_output_tokens"),
        "num_turns": turns,
        "context_note": CODEX_CONTEXT_NOTE,
    }
    return {k: v for k, v in out.items() if v is not None}


#: Cap on how much agent prose reaches an error string. Long enough to carry a
#: real explanation, short enough that a GitHub comment stays readable.
AGENT_MESSAGE_MAX = 400


CLOSING_MESSAGE_MAX = 20_000


def closing_message(stdout: str, parsed: dict[str, Any] | None = None,
                    *, limit: int = CLOSING_MESSAGE_MAX) -> str:
    """The agent's closing message, uncollapsed. ``agent_message`` is the
    one-line excerpt; this is the original, for anything that has to parse
    structure out of it (a fenced ``decision`` block survives newlines being
    collapsed only by luck)."""
    if parsed is None:
        parsed = parse_claude_result(stdout)
    text = str((parsed or {}).get("result") or "").strip()
    if not text:
        text = (stdout or "").strip()[-limit:]
    return text[:limit]


def agent_message(stdout: str, parsed: dict[str, Any] | None = None,
                  *, limit: int = AGENT_MESSAGE_MAX) -> str:
    """What the agent actually *said*, not the telemetry wrapped around it.

    The defect this exists for, measured on 2026-08-26: a failing node built
    its error as ``stdout_tail={proc.stdout[-200:]!r}``. With
    ``--output-format json`` the tail of stdout is the END of the JSON
    envelope, and the envelope puts ``result`` early and the instrumentation
    late — so the last 200 characters were ``ttft_ms``, ``duration_ms`` and a
    ``uuid``. That string then went three places it should not have:

    * into a GitHub comment a human reads;
    * into the halt classifier, which matches **regexes against prose** and
      duly returned ``unknown`` because it was handed JSON;
    * into the runbook's advice to "read stdout_tail", which by then pointed
      at noise.

    ``result`` is the model's own closing message and is what all three of
    those wanted. Falls back to the raw tail when there is no JSON to read —
    a node with a custom ``cli_cmd`` may emit plain text, and half an answer
    beats none.
    """
    if parsed is None:
        parsed = parse_claude_result(stdout)
    text = str((parsed or {}).get("result") or "").strip()
    if not text:
        text = (stdout or "").strip()[-limit:]
    else:
        text = text[:limit]
    # Collapse newlines: this lands in one-line error strings and in markdown
    # bullets, and a raw newline breaks both.
    return " ".join(text.split())
