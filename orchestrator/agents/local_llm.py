"""One client for local OpenAI-compatible servers, with a token budget.

Until 2026-08-31 four plugins each carried their own copy of a
``_call_vllm`` that POSTed to ``/v1/chat/completions`` and turned every
failure into ``ConnectionError("vLLM request failed: …")``. That flattening
hid the one failure that is not a connection problem at all: vLLM refusing
a request because *prompt + max_tokens* exceeds the model's window. The
refusal is an HTTP 400 whose body says "This model's maximum context length
is 32768 tokens…", and ``raise_for_status`` keeps only the status and URL.
A budget overflow was therefore recorded as "connection failed" —
indistinguishable from the server being down.

This module is the one place that:

* knows the model's **context window** — a per-node override, else the
  profile stored for that endpoint on ``/connections``, else a shipped
  default for a known alias, else *unknown* (budgeting is then disabled and
  said so in the log);
* plans the **budget**: ``max_tokens = 0`` means *fit* — the room left after
  the prompt and a safety margin, capped at the plugin's ceiling. There is
  a **floor** too: a reply that would have to be shorter than
  ``min_output_tokens`` is refused *before* the call, because "fits" is not
  "works" — Doug's measured rule (2026-08-30) is that code replies need at
  least 4K tokens and 1K truncates Qwen mid-file. Nothing downstream would
  notice a cut file: the directions parser drops an unterminated section
  and applies the rest. An explicit ``max_tokens`` that would not fit is
  clamped down to the room when the room is above the floor, and refused
  when it is not;
* applies **thinking** — ``off`` sends ``enable_thinking: false``, a level
  sends ``reasoning_effort`` — and omits sampling parameters for endpoints
  whose profile says they reject them (DiffusionGemma on vLLM 0.28);
* keeps the **response body** of an HTTP failure, classifies an
  over-length 400 as :class:`ContextBudgetError`, and treats a reply the
  server cut off (``finish_reason: length``) as :class:`OutputTruncatedError`
  rather than handing a half-file to the parser. All three land in the
  ``context_overflow`` halt category.

Numbers behind the defaults: on the reference machine (RTX 3090, 24 GB)
Qwen3.8-27B runs at a 65,536-token window and Ornith / DiffusionGemma at
32,768 — set by KV-cache memory, not by the models. A fixed
``max_tokens: 16000`` reserved half of a 32K window before any input was
counted. Sizes are estimated at 3.5 bytes per token; measured on this
repo's files through the Qwen tokenizer it is 3.4–4.0, so the estimate
errs on the safe side.

The call shape ``requests.post(url, json=payload, timeout=timeout_s)`` is
kept exactly, because tests substitute ``requests.post`` with a fake that
takes those three arguments.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from typing import Any

import requests

from orchestrator import connection_store

logger = logging.getLogger(__name__)

#: Per-node values for ``thinking``. ``inherit`` defers to the project
#: defaults (folded in by ``effective_config``), then to the endpoint's
#: model profile, then to ``off``.
THINKING_CHOICES: tuple[str, ...] = ("inherit", "off", "low", "medium", "high")

#: What to do when the input alone does not fit. Only ``fail`` is
#: implemented; ``trim_ground_truth`` is declared so graphs can be written
#: against it, and until it exists it fails *loudly* rather than trimming
#: nothing and pretending.
OVERFLOW_CHOICES: tuple[str, ...] = ("fail", "trim_ground_truth")

DEFAULT_MARGIN_TOKENS = 512
DEFAULT_OUTPUT_CEILING = 16_000
#: The least a code reply may be budgeted. Doug, 2026-08-30: "≥ 4K
#: max_tokens; 1K truncates Qwen mid-file". Plugins whose reply is a
#: one-line verdict pass a smaller floor.
DEFAULT_OUTPUT_FLOOR = 4096
BYTES_PER_TOKEN = 3.5

#: Phrases an OpenAI-compatible server uses when it refuses an over-length
#: request. Stock vLLM: "This model's maximum context length is N tokens".
#: llama.cpp: "the request exceeds the available context size". The syv-ai
#: vLLM 0.27.1 fork on this machine (observed live 2026-08-31):
#: "max_tokens=N cannot be greater than max_model_len=max_total_tokens=M".
_OVERFLOW_MARKERS = (
    "maximum context length",
    "context length",
    "context size",
    "context window",
    "too many tokens",
    "max_model_len",
    "max_total_tokens",
)


class LocalLLMError(ConnectionError):
    """A local model call failed. Subclasses ConnectionError so callers that
    already catch the old wrapper's exception keep working; the message
    carries the HTTP body, which the old wrapper threw away."""


class ContextBudgetError(LocalLLMError):
    """The request cannot fit the model's context window with a usable
    reply — decided here before the call when the window is known, or
    reported by the server when it was not."""


class OutputTruncatedError(LocalLLMError):
    """The server stopped the reply at ``max_tokens`` (``finish_reason:
    length``). Raised instead of returning the fragment, because every
    caller would otherwise parse half a file as if it were whole."""


# ── sizing ───────────────────────────────────────────────────────────


def estimate_tokens(text: str) -> int:
    """Conservative token estimate: 3.5 bytes per token."""
    if not text:
        return 0
    return int(math.ceil(len(text.encode("utf-8")) / BYTES_PER_TOKEN))


def estimate_messages_tokens(messages: list[dict[str, Any]]) -> int:
    """Whole-request estimate: each message costs its text plus a few
    tokens of chat-template framing."""
    total = 0
    for message in messages:
        total += estimate_tokens(str(message.get("content") or "")) + 4
    return total


@dataclass(frozen=True)
class Budget:
    """What was decided before the call, kept so a run can show its work."""

    prompt_tokens: int
    window: int            # 0 = unknown; budgeting was disabled
    margin: int
    max_tokens: int        # what was actually sent
    requested: int         # the node's max_tokens; 0 = auto
    clamped: bool          # an explicit request was cut down to fit
    window_source: str     # node | manual | probe | shipped | unknown


def plan_budget(
    *,
    prompt_tokens: int,
    window: int,
    margin: int = DEFAULT_MARGIN_TOKENS,
    requested: int = 0,
    ceiling: int = DEFAULT_OUTPUT_CEILING,
    floor: int = DEFAULT_OUTPUT_FLOOR,
    window_source: str = "unknown",
    model: str = "",
) -> Budget:
    """Decide ``max_tokens``. Pure, so the arithmetic is testable.

    ``window <= 0`` means unknown: nothing is clamped and an explicit
    request (or the ceiling) is passed through unchanged. Otherwise the
    reply must fit *and* be at least ``floor`` tokens long, or the call is
    refused here — a reply cut mid-file is worse than no reply.
    """
    margin = max(0, int(margin))
    requested = max(0, int(requested))
    ceiling = max(1, int(ceiling))
    floor = max(1, min(int(floor), ceiling))
    if window <= 0:
        return Budget(
            prompt_tokens=prompt_tokens, window=0, margin=margin,
            max_tokens=requested or ceiling, requested=requested,
            clamped=False, window_source=window_source,
        )
    room = window - prompt_tokens - margin
    if room < floor:
        raise ContextBudgetError(
            f"context_overflow: input is ~{prompt_tokens:,} tokens, which "
            f"leaves {max(room, 0):,} for the reply in "
            f"{model or 'the model'}'s {window:,}-token window (margin "
            f"{margin:,}) — below the {floor:,}-token floor a usable reply "
            f"needs. Shorten files_in, raise the window on /connections, or "
            f"point the node at a bigger model."
        )
    if requested:
        clamped = requested > room
        max_tokens = room if clamped else requested
    else:
        clamped = False
        max_tokens = min(room, ceiling)
    return Budget(
        prompt_tokens=prompt_tokens, window=window, margin=margin,
        max_tokens=max_tokens, requested=requested, clamped=clamped,
        window_source=window_source,
    )


# ── profiles ─────────────────────────────────────────────────────────


def resolve_profile(endpoint: str, model: str) -> dict[str, Any]:
    """The model profile in force for this endpoint + alias, or ``{}``."""
    try:
        return connection_store.resolve_model_profile(endpoint, model) or {}
    except Exception as exc:  # noqa: BLE001 — a bad store must not stop a run
        logger.warning("model profile lookup failed for %s @ %s: %s", model, endpoint, exc)
        return {}


def resolve_window(
    endpoint: str,
    model: str,
    override: int = 0,
    *,
    profile: dict[str, Any] | None = None,
) -> tuple[int, str]:
    """``(window, source)``. A node's own ``context_window`` wins; then the
    stored or shipped profile; else ``(0, "unknown")``. Pass ``profile`` to
    reuse one already loaded."""
    if override and int(override) > 0:
        return int(override), "node"
    if profile is None:
        profile = resolve_profile(endpoint, model)
    window = int(profile.get("context_window") or 0)
    if window > 0:
        return window, str(profile.get("source") or "manual")
    return 0, "unknown"


def resolve_thinking(
    value: str | None,
    endpoint: str,
    model: str,
    *,
    profile: dict[str, Any] | None = None,
) -> str:
    """``inherit`` → the endpoint profile's opinion → ``off``."""
    chosen = str(value or "inherit").strip().lower()
    if chosen not in THINKING_CHOICES:
        logger.warning("unknown thinking=%r; using inherit", value)
        chosen = "inherit"
    if chosen != "inherit":
        return chosen
    if profile is None:
        profile = resolve_profile(endpoint, model)
    from_profile = str(profile.get("thinking") or "").strip().lower()
    return from_profile if from_profile in THINKING_CHOICES[1:] else "off"


# ── the call ─────────────────────────────────────────────────────────


def build_payload(
    *,
    model: str,
    messages: list[dict[str, Any]],
    max_tokens: int,
    temperature: float | None,
    thinking: str,
    profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The chat/completions body. Pure, so the shape is testable."""
    profile = profile or {}
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "max_tokens": int(max_tokens),
    }
    if temperature is not None and not profile.get("no_sampling_params"):
        payload["temperature"] = temperature
    if thinking == "off":
        payload["chat_template_kwargs"] = {"enable_thinking": False}
    elif thinking in ("low", "medium", "high"):
        payload["chat_template_kwargs"] = {"reasoning_effort": thinking}
    return payload


@dataclass(frozen=True)
class ChatResult:
    content: str
    budget: Budget
    thinking: str
    finish_reason: str
    # The metered record of this call — see :func:`usage_record`. Plugins copy
    # it onto their result's ``usage`` field; the runtime copies that onto
    # ``NodeOutput.usage``; state.json keeps it.
    usage: dict[str, Any] = field(default_factory=dict)


def _int_or_none(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def usage_record(
    *,
    data: Any,
    budget: Budget,
    content: str,
    model: str,
    finish_reason: str,
    endpoint: str = "",
) -> dict[str, Any]:
    """One call's metered record, in the one shape every node uses.

    ``source`` says how the token counts were obtained. ``server`` when the
    reply carried an OpenAI-style ``usage`` object — vLLM behind llama-swap
    does (probed 2026-09-01: ``prompt_tokens``, ``completion_tokens``,
    ``total_tokens``, ``completion_tokens_details.reasoning_tokens``).
    ``estimate`` when it did not, in which case the counts are this module's
    3.5-bytes/token guess and the record says so rather than passing a guess
    off as a measurement.

    ``estimated_input_tokens`` is always the pre-call estimate that
    :func:`plan_budget` worked from, so every record measures the estimator
    against the server — plan 0006 measured that ratio once ("3.4–4.0") and
    nothing has checked it since. ``window`` / ``max_tokens`` /
    ``window_source`` are the budget decision itself, kept so a run can show
    its work (and so the context-cliff plan has numbers to read).

    Local lanes cost nothing in vendor dollars: ``cost_usd`` is ``0.0`` and
    present, because an absent cost reads as unknown.
    """
    payload = data if isinstance(data, dict) else {}
    server = payload.get("usage")
    server = server if isinstance(server, dict) else None
    if server:
        input_tokens = _int_or_none(server.get("prompt_tokens"))
        output_tokens = _int_or_none(server.get("completion_tokens"))
        source = "server"
    else:
        input_tokens = budget.prompt_tokens
        output_tokens = estimate_tokens(content)
        source = "estimate"
    record: dict[str, Any] = {
        "model": str(payload.get("model") or model),
        "provider": "local_llm",
        "endpoint": endpoint,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "finish_reason": finish_reason,
        "cost_usd": 0.0,
        "source": source,
        "estimated_input_tokens": budget.prompt_tokens,
        "window": budget.window,
        "max_tokens": budget.max_tokens,
        "window_source": budget.window_source,
    }
    details = server.get("completion_tokens_details") if server else None
    if isinstance(details, dict):
        reasoning = _int_or_none(details.get("reasoning_tokens"))
        if reasoning is not None:
            record["reasoning_tokens"] = reasoning
    return record


def _body_text(resp: Any) -> str:
    try:
        text = getattr(resp, "text", "")
        return text if isinstance(text, str) else ""
    except Exception:  # noqa: BLE001 — a fake response may have no body
        return ""


def _looks_like_overflow(status: Any, body: str) -> bool:
    """Only a 400 can be the server's own length check; a 5xx that
    happens to mention context is something else."""
    if str(status) != "400":
        return False
    lowered = body.lower()
    return any(marker in lowered for marker in _OVERFLOW_MARKERS)


def chat(
    *,
    endpoint: str,
    model: str,
    messages: list[dict[str, Any]],
    timeout_s: int,
    max_tokens: int = 0,
    temperature: float | None = 0.2,
    thinking: str = "inherit",
    context_window: int = 0,
    context_margin_tokens: int = DEFAULT_MARGIN_TOKENS,
    on_overflow: str = "fail",
    output_ceiling: int = DEFAULT_OUTPUT_CEILING,
    min_output_tokens: int = DEFAULT_OUTPUT_FLOOR,
) -> ChatResult:
    """Budget, then POST. Raises :class:`ContextBudgetError` when the input
    cannot fit with a usable reply, :class:`OutputTruncatedError` when the
    server cut the reply at ``max_tokens``, and :class:`LocalLLMError` for
    everything else — all ``ConnectionError`` subclasses, all carrying the
    reason."""
    profile = resolve_profile(endpoint, model)
    window, source = resolve_window(endpoint, model, context_window, profile=profile)
    prompt_tokens = estimate_messages_tokens(messages)
    try:
        budget = plan_budget(
            prompt_tokens=prompt_tokens, window=window,
            margin=context_margin_tokens, requested=max_tokens,
            ceiling=output_ceiling, floor=min_output_tokens,
            window_source=source, model=model,
        )
    except ContextBudgetError as exc:
        if on_overflow == "trim_ground_truth":
            raise ContextBudgetError(
                f"{exc} (on_overflow=trim_ground_truth is not implemented "
                f"yet — nothing was trimmed.)"
            ) from exc
        raise
    if window == 0:
        logger.info(
            "no context window known for %s at %s — token budget disabled; "
            "add a model profile on /connections", model, endpoint,
        )
    elif budget.clamped:
        logger.warning(
            "max_tokens %d does not fit %s's %d-token window after a ~%d-token "
            "prompt; sending %d", max_tokens, model, window, prompt_tokens,
            budget.max_tokens,
        )
    else:
        logger.info(
            "budget for %s: prompt ~%d of %d (%s), max_tokens %d",
            model, prompt_tokens, window, source, budget.max_tokens,
        )
    effective_thinking = resolve_thinking(thinking, endpoint, model, profile=profile)
    payload = build_payload(
        model=model, messages=messages, max_tokens=budget.max_tokens,
        temperature=temperature, thinking=effective_thinking, profile=profile,
    )
    try:
        resp = requests.post(endpoint, json=payload, timeout=timeout_s)
    except Exception as exc:  # noqa: BLE001 — every transport failure, one type
        logger.exception("local model call failed")
        raise LocalLLMError(f"vLLM request failed: {exc}") from exc
    try:
        resp.raise_for_status()
    except Exception as exc:  # noqa: BLE001 — keep the body, which is the reason
        body = _body_text(resp)
        status = getattr(resp, "status_code", "?")
        message = f"vLLM request failed: HTTP {status} from {endpoint}: {body[:300]}"
        if _looks_like_overflow(status, body):
            raise ContextBudgetError(f"context_overflow: {message}") from exc
        raise LocalLLMError(message) from exc
    try:
        data = resp.json()
        choice = data["choices"][0]
        content = str(choice["message"]["content"])
        finish_reason = str(choice.get("finish_reason") or "")
    except Exception as exc:  # noqa: BLE001 — a 200 with the wrong shape
        raise LocalLLMError(f"vLLM request failed: unreadable response: {exc}") from exc
    if finish_reason == "length":
        raise OutputTruncatedError(
            f"context_overflow: {model} stopped mid-reply at max_tokens "
            f"{budget.max_tokens:,} (finish_reason=length); the reply was "
            f"discarded rather than applied in part. Shorten files_in, split "
            f"the work-order, or raise the window on /connections."
        )
    return ChatResult(
        content=content, budget=budget, thinking=effective_thinking,
        finish_reason=finish_reason,
        usage=usage_record(
            data=data, budget=budget, content=content, model=model,
            finish_reason=finish_reason, endpoint=endpoint,
        ),
    )


def config_properties(
    *,
    max_tokens_default: int = 0,
    max_tokens_description: str | None = None,
) -> dict[str, dict[str, Any]]:
    """The five budget properties, ready to splice into a
    ``config_schema()``. Shared so the four local plugins describe them in
    the same words and the inspector draws the same controls."""
    return {
        "max_tokens": {
            "type": "integer",
            "minimum": 0,
            "default": max_tokens_default,
            "description": max_tokens_description or (
                "Upper bound on tokens generated in one response. 0 = fit: "
                "whatever room the model's context window leaves after the "
                "prompt and margin, capped at the plugin's ceiling."
            ),
        },
        "thinking": {
            "type": "string",
            "enum": list(THINKING_CHOICES),
            "default": "inherit",
            "description": (
                "Reasoning mode sent as chat_template_kwargs. off disables "
                "thinking; low/medium/high set reasoning_effort; inherit "
                "takes the project default, then the endpoint's model "
                "profile, then off."
            ),
        },
        "context_window": {
            "type": "integer",
            "minimum": 0,
            "default": 0,
            "description": (
                "Model context window in tokens. 0 = use the model profile "
                "recorded for this endpoint on /connections; set it here "
                "only to override that for one node."
            ),
        },
        "context_margin_tokens": {
            "type": "integer",
            "minimum": 0,
            "default": DEFAULT_MARGIN_TOKENS,
            "description": (
                "Safety margin kept free in the window, because prompt "
                "sizes are estimated (3.5 bytes per token)."
            ),
        },
        "on_overflow": {
            "type": "string",
            "enum": list(OVERFLOW_CHOICES),
            "default": "fail",
            "description": (
                "What to do when the input leaves no usable room for the "
                "reply. fail stops the node with a context_overflow error "
                "before any call; trim_ground_truth is declared but not "
                "built yet and also fails, saying so."
            ),
        },
    }
