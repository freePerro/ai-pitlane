"""ResponseValidatorPrimitive — protocol-aware catcher.

Reads the implementer's audit tape (the verbatim LLM response, written
by gemma_staging to ``ai-queue/gemma_work/<slice_id>.md``). Loads the
same protocol the sender used. If the protocol applies to this WO and
the response violates the protocol's rules, returns a blocked-shaped
verdict; otherwise passes through.

Pairs with ``primitive_prompt_compose``: both reference the same
``protocol_id`` in their node config. They never speak; the protocol
is the contract.

Output: a verdict-shaped dict downstream gates can consume:
    {
        "ok": bool,                # plumbing health (audit found etc.)
        "verdict": "accept" | "blocked",
        "reason": str,
        "valid": bool,             # protocol-specific check
        "errors": [str, ...],
        "protocol_id": str,
        "applied": bool,           # did the protocol apply to this WO?
    }
"""
from __future__ import annotations

import logging
import re
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any

import requests  # noqa: F401 — tests substitute requests.post through this module

from orchestrator import protocols as proto_mod
from orchestrator.agents import local_llm as _llm
from orchestrator.agents import register

logger = logging.getLogger(__name__)

#: The most a retry asks for when ``retry_max_tokens`` is 0 (fit). The old
#: fixed default.
_OUTPUT_CEILING = 8000


@register("primitive", "response_validator")
class ResponseValidatorPrimitive:
    """Validate an implementer's audit tape against a protocol."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "protocol_id": {
                    "type": "string",
                    "description": "Must match the sender's protocol_id.",
                },
                "audit_dir": {
                    "type": "string",
                    "description": (
                        "Directory holding <slice_id>.md audit tapes. "
                        "Default: <repo>/ai-queue/gemma_work."
                    ),
                },
                "slice_id": {
                    "type": "string",
                    "description": (
                        "Slice id whose audit tape to validate. Falls "
                        "back to upstream beacon_state.slice_id."
                    ),
                },
                "task_md_path": {
                    "type": "string",
                    "description": (
                        "Path to the WO. Used to evaluate the protocol's "
                        "applies_when condition. Falls back to upstream."
                    ),
                },
                "max_retries": {
                    "type": "integer",
                    "default": 0,
                    "description": (
                        "If >0 and the audit violates the protocol, "
                        "compose a corrective re-prompt and call vLLM "
                        "to overwrite the audit tape. Bounded retry."
                    ),
                },
                "vllm_url": {
                    "type": "string",
                    "description": (
                        "vLLM endpoint to use for retry dispatches. "
                        "Required when max_retries > 0."
                    ),
                },
                "model": {
                    "type": "string",
                    "description": "Model name passed to vLLM during retry.",
                },
                "retry_timeout_s": {
                    "type": "integer",
                    "default": 600,
                },
                "retry_max_tokens": {
                    "type": "integer",
                    "minimum": 0,
                    "default": 0,
                    "description": (
                        "max_tokens for a retry call. 0 = fit: the room the "
                        "model's context window leaves after the corrective "
                        "prompt and margin, capped at 8,000."
                    ),
                },
                "retry_temperature": {
                    "type": "number",
                    "default": 0.0,
                },
                "retry_system_prompt": {
                    "type": "string",
                    "description": (
                        "System prompt to send during retry (typically "
                        "the same one the original sender produced)."
                    ),
                },
                # The token budget for the retry call: shared wording and
                # controls with the other local-model nodes. max_tokens is
                # spelled retry_max_tokens here, so that one is left out.
                **{
                    name: spec
                    for name, spec in _llm.config_properties().items()
                    if name != "max_tokens"
                },
            },
            "required": ["protocol_id"],
            "additionalProperties": False,
        }

    def __init__(
        self,
        protocol_id: str,
        audit_dir: str | None = None,
        slice_id: str | None = None,
        task_md_path: str | None = None,
        max_retries: int = 0,
        vllm_url: str | None = None,
        model: str | None = None,
        retry_timeout_s: int = 600,
        retry_max_tokens: int = 0,
        retry_temperature: float = 0.0,
        retry_system_prompt: str | None = None,
        thinking: str = "inherit",
        context_window: int = 0,
        context_margin_tokens: int = _llm.DEFAULT_MARGIN_TOKENS,
        on_overflow: str = "fail",
    ) -> None:
        if not protocol_id or not isinstance(protocol_id, str):
            raise ValueError("response_validator: protocol_id must be a non-empty string")
        if proto_mod.get(protocol_id) is None:
            raise ValueError(f"response_validator: unknown protocol_id {protocol_id!r}")
        self.protocol_id = protocol_id
        self.audit_dir = Path(audit_dir) if audit_dir else None
        self.slice_id = slice_id
        self.task_md_path = task_md_path
        self.max_retries = max(0, int(max_retries))
        if self.max_retries > 0 and not vllm_url:
            raise ValueError(
                "response_validator: vllm_url required when max_retries > 0"
            )
        self.vllm_url = vllm_url
        self.model = model or "local"
        self.retry_timeout_s = int(retry_timeout_s)
        self.retry_max_tokens = int(retry_max_tokens)
        self.retry_temperature = float(retry_temperature)
        self.retry_system_prompt = retry_system_prompt
        self.thinking = thinking
        self.context_window = int(context_window)
        self.context_margin_tokens = int(context_margin_tokens)
        self.on_overflow = on_overflow

    def run(
        self,
        inputs: dict[str, Any],
        execution_context: Any,
        config: dict[str, Any],
    ) -> dict[str, Any]:
        slice_id = self.slice_id or _find_slice_id(inputs)
        task_md_path_str = self.task_md_path or _find_task_md_path(inputs)
        audit_dir = self.audit_dir or _default_audit_dir()

        if not slice_id:
            return _err("could not resolve slice_id", protocol_id=self.protocol_id)
        if not task_md_path_str:
            return _err("could not resolve task_md_path", protocol_id=self.protocol_id)

        wo_path = Path(task_md_path_str)
        if not wo_path.exists():
            return _err(
                f"task_md_path not found: {wo_path}",
                protocol_id=self.protocol_id,
            )
        wo_text = wo_path.read_text(encoding="utf-8", errors="replace")
        applied = proto_mod.applies(self.protocol_id, wo_text)

        if not applied:
            # Protocol doesn't apply to this WO — pass through.
            return {
                "ok": True,
                "verdict": "accept",
                "reason": f"protocol {self.protocol_id} does not apply to this WO",
                "valid": True,
                "errors": [],
                "protocol_id": self.protocol_id,
                "applied": False,
            }

        audit_path = audit_dir / f"{slice_id}.md"
        if not audit_path.exists():
            return {
                "ok": False,
                "verdict": "blocked",
                "reason": f"audit tape not found for slice {slice_id}: {audit_path}",
                "valid": False,
                "errors": [f"missing audit: {audit_path}"],
                "protocol_id": self.protocol_id,
                "applied": True,
            }

        proto = proto_mod.get(self.protocol_id) or {}
        attempts = 0
        retries_used = 0
        retry_usages: list[dict[str, Any]] = []   # one record per corrective call
        while True:
            attempts += 1
            audit_text = audit_path.read_text(encoding="utf-8", errors="replace")
            errors = _check_protocol(audit_text, proto)
            if not errors:
                return {
                    "ok": True,
                    "verdict": "accept",
                    "reason": (
                        f"protocol {self.protocol_id} satisfied"
                        + (f" after {retries_used} retry" if retries_used else "")
                    ),
                    "valid": True,
                    "errors": [],
                    "protocol_id": self.protocol_id,
                    "applied": True,
                    "retries_used": retries_used,
                    "usage": _fold_usage(retry_usages),
                }

            if retries_used >= self.max_retries or not self.vllm_url:
                return {
                    "ok": True,
                    "verdict": "blocked",
                    "reason": (
                        f"protocol {self.protocol_id} violated"
                        + (f" after {retries_used} retry" if retries_used else "")
                        + ": " + "; ".join(errors)
                    ),
                    "valid": False,
                    "errors": errors,
                    "protocol_id": self.protocol_id,
                    "applied": True,
                    "retries_used": retries_used,
                    "usage": _fold_usage(retry_usages),
                }

            # Compose corrective prompt + retry.
            correction = _build_correction_prompt(
                audit_text, proto, errors, wo_text=wo_text,
            )
            try:
                retry = _call_vllm_for_retry_result(
                    self.vllm_url,
                    self.model,
                    user_msg=correction,
                    system_prompt=self.retry_system_prompt,
                    timeout_s=self.retry_timeout_s,
                    max_tokens=self.retry_max_tokens,
                    temperature=self.retry_temperature,
                    thinking=self.thinking,
                    context_window=self.context_window,
                    context_margin_tokens=self.context_margin_tokens,
                    on_overflow=self.on_overflow,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("response_validator retry failed: %s", exc)
                return {
                    "ok": True,
                    "verdict": "blocked",
                    "reason": (
                        f"protocol {self.protocol_id} violated; "
                        f"retry call failed: {type(exc).__name__}: {exc}"
                    ),
                    "valid": False,
                    "errors": errors + [f"retry-call-failed: {exc}"],
                    "protocol_id": self.protocol_id,
                    "applied": True,
                    "retries_used": retries_used,
                    "usage": _fold_usage(retry_usages),
                }
            new_response = retry.content
            retry_usages.append(retry.usage)
            # Overwrite audit tape so apply_manifest reads the corrected
            # response. Keep the original under .pre_retry for forensics.
            try:
                audit_path.with_suffix(
                    f".pre_retry_{retries_used + 1}.md"
                ).write_text(audit_text, encoding="utf-8")
            except OSError:
                pass
            audit_path.write_text(new_response, encoding="utf-8")
            retries_used += 1
            # Loop: re-validate the new audit text.


def _build_correction_prompt(
    audit_text: str,
    proto: dict[str, Any],
    errors: list[str],
    *,
    wo_text: str = "",
) -> str:
    """Compose a re-prompt that tells the model exactly what it did
    wrong and what shape is required. Includes the previous response so
    the model has a concrete contrast — and the original work-order body
    so it has the same context as before."""
    format_block = proto.get("format_block", "")
    rules = proto.get("rules", "")
    err_list = "\n".join(f"- {e}" for e in errors)
    parts = [
        "Your previous response did not satisfy the protocol. Specific "
        "violations:",
        err_list,
        "",
        "The protocol requires this exact FORMAT (and only this):",
        "",
        format_block,
        "",
        rules,
        "",
        "Re-emit your response using ONLY the required FORMAT. Do not "
        "repeat the previous response's content; emit the corrected "
        "shape from scratch.",
        "",
        "PREVIOUS RESPONSE (for reference, do not repeat):",
        "─────────────────────────────────────────────────",
        audit_text[:3000] + ("..." if len(audit_text) > 3000 else ""),
    ]
    if wo_text:
        parts.extend([
            "",
            "WORK-ORDER BODY (the same task, unchanged):",
            "──────────────────────────────────────────",
            wo_text,
        ])
    return "\n".join(parts)


def _call_vllm_for_retry(
    url: str,
    model: str,
    *,
    user_msg: str,
    system_prompt: str | None,
    timeout_s: int,
    max_tokens: int,
    temperature: float,
    thinking: str = "inherit",
    context_window: int = 0,
    context_margin_tokens: int = _llm.DEFAULT_MARGIN_TOKENS,
    on_overflow: str = "fail",
) -> str:
    """The retry call, budgeted against the model's window by
    ``local_llm.chat`` so a corrective prompt cannot itself overflow.
    Mirrors the implementer's message shape. Caller catches exceptions.
    Returns the reply text; :func:`_call_vllm_for_retry_result` returns the
    ``ChatResult`` with its ``usage``."""
    return _call_vllm_for_retry_result(
        url, model, user_msg=user_msg, system_prompt=system_prompt,
        timeout_s=timeout_s, max_tokens=max_tokens, temperature=temperature,
        thinking=thinking, context_window=context_window,
        context_margin_tokens=context_margin_tokens, on_overflow=on_overflow,
    ).content


def _call_vllm_for_retry_result(
    url: str,
    model: str,
    *,
    user_msg: str,
    system_prompt: str | None,
    timeout_s: int,
    max_tokens: int,
    temperature: float,
    thinking: str = "inherit",
    context_window: int = 0,
    context_margin_tokens: int = _llm.DEFAULT_MARGIN_TOKENS,
    on_overflow: str = "fail",
) -> _llm.ChatResult:
    messages: list[dict[str, str]] = []
    if system_prompt and system_prompt.strip():
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": user_msg})
    return _llm.chat(
        endpoint=url,
        model=model,
        messages=messages,
        timeout_s=timeout_s,
        max_tokens=max_tokens,
        temperature=temperature,
        thinking=thinking,
        context_window=context_window,
        context_margin_tokens=context_margin_tokens,
        on_overflow=on_overflow,
        output_ceiling=_OUTPUT_CEILING,
    )


def _fold_usage(records: list[dict[str, Any]]) -> dict[str, Any] | None:
    """What the corrective calls cost, as one record. ``None`` when the audit
    tape passed first time — the validator itself spends no model."""
    if not records:
        return None
    if len(records) == 1:
        return dict(records[0])
    def _sum(key: str) -> int | float | None:
        values = [r[key] for r in records if isinstance(r.get(key), (int, float))]
        return sum(values) if values else None
    last = records[-1]
    return {
        "model": last.get("model"),
        "provider": last.get("provider"),
        "input_tokens": _sum("input_tokens"),
        "output_tokens": _sum("output_tokens"),
        "finish_reason": last.get("finish_reason", ""),
        "cost_usd": _sum("cost_usd"),
        "source": "aggregate",
        "items": len(records),
    }


def _check_protocol(audit_text: str, proto: dict[str, Any]) -> list[str]:
    """Run the protocol's regex constraints against the audit text.
    Returns a list of error strings; empty list means valid."""
    errors: list[str] = []

    must = proto.get("must_contain_re")
    if must:
        if not re.search(must, audit_text, re.MULTILINE):
            errors.append(f"missing required pattern: {must!r}")

    must_not = proto.get("must_not_contain_re")
    if must_not:
        m = re.search(must_not, audit_text, re.MULTILINE)
        if m:
            errors.append(
                f"forbidden pattern found at offset {m.start()}: "
                f"matched {m.group(0)!r}"
            )

    min_copy = int(proto.get("min_copy_lines", 0) or 0)
    copy_re = proto.get("copy_line_re")
    if min_copy and copy_re:
        matches = re.findall(copy_re, audit_text, re.MULTILINE)
        if len(matches) < min_copy:
            errors.append(
                f"protocol requires ≥{min_copy} copy: lines, found "
                f"{len(matches)}"
            )

    return errors


# ── upstream input scanning ────────────────────────────────────────────


def _coerce_to_dict(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if isinstance(value, dict):
        return value
    if is_dataclass(value) and not isinstance(value, type):
        try:
            return asdict(value)
        except TypeError:
            return None
    return None


def _iter_payloads(inputs: dict[str, Any]):
    for v in inputs.values():
        yield v
        for attr in ("output", "output_data"):
            if hasattr(v, attr):
                yield getattr(v, attr)


def _find_slice_id(inputs: dict[str, Any]) -> str:
    for v in _iter_payloads(inputs):
        d = _coerce_to_dict(v)
        if not d:
            continue
        for key in ("slice_id", "task_id"):
            val = d.get(key)
            if isinstance(val, str) and val.strip() and val != "unknown_slice":
                return val.strip()
        bs = d.get("beacon_state")
        if isinstance(bs, dict):
            for key in ("slice_id", "task_id"):
                val = bs.get(key)
                if isinstance(val, str) and val.strip() and val != "unknown_slice":
                    return val.strip()
        ft = d.get("files_touched")
        if isinstance(ft, list) and ft:
            first = str(ft[0])
            parts = first.split("/staged/", 1)
            if len(parts) == 2:
                tail = parts[1].split("/", 1)[0]
                if tail:
                    return tail
    return ""


def _find_task_md_path(inputs: dict[str, Any]) -> str:
    for v in _iter_payloads(inputs):
        d = _coerce_to_dict(v)
        if d and isinstance(d.get("task_md_path"), str) and d["task_md_path"].strip():
            return d["task_md_path"]
    return ""


def _default_audit_dir() -> Path:
    return Path(__file__).resolve().parents[3] / "ai-queue" / "gemma_work"


def _err(msg: str, **extra: Any) -> dict[str, Any]:
    out = {
        "ok": False,
        "verdict": "blocked",
        "reason": msg,
        "valid": False,
        "errors": [msg],
        "applied": False,
    }
    out.update(extra)
    return out
