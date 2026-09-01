"""The token budget every local-model node runs through.

Doug, 2026-08-31, after the small-context research brief: *"is there a way
to have these as settings in ai-pitlane?"*

What was wrong before this: four plugins each carried a private
``_call_vllm`` with a fixed ``max_tokens`` (16,000 on the implementers)
and ``raise_for_status()`` inside a bare ``except`` — so vLLM refusing a
request because *prompt + max_tokens* exceeded the model's window (an HTTP
400 whose body says "maximum context length") was recorded as
``ConnectionError("vLLM request failed: 400 Client Error")``,
indistinguishable from the server being down. On a 32K lane the 16,000
reservation alone made that a certainty for any task with two inlined
files.

These tests pin the arithmetic (pure, no network), the payload shape, the
precedence of window sources, and that a failure carries its reason.
"""
from __future__ import annotations

from typing import Any

import pytest

from orchestrator import connection_store
from orchestrator.agents import _builtin_registry, _REGISTRY  # noqa: F401
from orchestrator.agents import accepted_config_keys, local_llm

EP = "http://127.0.0.1:11440/v1/chat/completions"


@pytest.fixture(autouse=True)
def isolated_store(tmp_path, monkeypatch):
    """Never touch the real profile store."""
    monkeypatch.setenv("AI_PITLANE_CONFIG_DIR", str(tmp_path / "config"))


class _Resp:
    def __init__(self, payload: dict | None = None, status: int = 200, text: str = ""):
        self._payload = payload or {"choices": [{"message": {"content": "ok"}}]}
        self.status_code = status
        self.text = text

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"{self.status_code} Client Error")

    def json(self) -> dict:
        return self._payload


def _capture(monkeypatch, resp: _Resp | None = None, raise_exc: Exception | None = None):
    seen: dict[str, Any] = {}

    def fake_post(url: str, json: dict, timeout: int):
        if raise_exc is not None:
            raise raise_exc
        seen["url"], seen["json"], seen["timeout"] = url, json, timeout
        return resp or _Resp()

    monkeypatch.setattr(local_llm.requests, "post", fake_post)
    return seen


# ── sizing ──────────────────────────────────────────────────────────


def test_estimate_is_conservative_and_zero_for_nothing():
    assert local_llm.estimate_tokens("") == 0
    assert local_llm.estimate_tokens("x" * 3500) == 1000
    # Each message pays a few tokens of template framing.
    assert local_llm.estimate_messages_tokens(
        [{"role": "user", "content": "x" * 3500}]
    ) == 1004


# ── the arithmetic ──────────────────────────────────────────────────


def test_fit_takes_the_room_left_capped_at_the_ceiling():
    b = local_llm.plan_budget(prompt_tokens=15_000, window=32_768, margin=512,
                              requested=0, ceiling=16_000)
    assert b.max_tokens == 16_000 and not b.clamped
    small = local_llm.plan_budget(prompt_tokens=15_000, window=32_768, margin=512,
                                  requested=0, ceiling=2048)
    assert small.max_tokens == 2048


def test_fit_shrinks_when_the_room_is_smaller_than_the_ceiling():
    b = local_llm.plan_budget(prompt_tokens=26_000, window=32_768, margin=512,
                              requested=0, ceiling=16_000)
    assert b.max_tokens == 32_768 - 26_000 - 512


def test_an_explicit_request_that_fits_is_sent_as_is():
    b = local_llm.plan_budget(prompt_tokens=15_000, window=32_768, margin=512,
                              requested=4000, ceiling=16_000)
    assert b.max_tokens == 4000 and not b.clamped


def test_an_explicit_request_that_does_not_fit_is_clamped_not_refused():
    """The input fits; the reservation was a preference. Cut it, say so."""
    b = local_llm.plan_budget(prompt_tokens=15_000, window=32_768, margin=512,
                              requested=20_000, ceiling=16_000)
    assert b.max_tokens == 32_768 - 15_000 - 512 and b.clamped


def test_an_input_that_leaves_no_room_fails_before_any_call():
    with pytest.raises(local_llm.ContextBudgetError) as excinfo:
        local_llm.plan_budget(prompt_tokens=33_000, window=32_768, margin=512,
                              requested=0, model="ornith-1.5-35b")
    message = str(excinfo.value)
    assert "context_overflow" in message
    assert "ornith-1.5-35b" in message and "32,768" in message


def test_an_unknown_window_disables_the_budget_rather_than_guessing():
    b = local_llm.plan_budget(prompt_tokens=50_000, window=0, requested=0, ceiling=16_000)
    assert b.max_tokens == 16_000 and b.window == 0 and not b.clamped
    explicit = local_llm.plan_budget(prompt_tokens=50_000, window=0, requested=777)
    assert explicit.max_tokens == 777


# ── where the window comes from ─────────────────────────────────────


def test_window_precedence_node_then_profile_then_shipped_then_unknown():
    # shipped: the alias the reference machine serves
    assert local_llm.resolve_window(EP, "qwen3.8-27b") == (65_536, "shipped")
    # recorded on /connections beats shipped
    connection_store.set_model_profile(EP, "qwen3.8-27b", context_window=49_152)
    assert local_llm.resolve_window(EP, "qwen3.8-27b") == (49_152, "manual")
    # the node's own override beats everything
    assert local_llm.resolve_window(EP, "qwen3.8-27b", override=8192) == (8192, "node")
    # nothing known anywhere
    assert local_llm.resolve_window(EP, "some-other-model") == (0, "unknown")


def test_thinking_explicit_then_profile_then_off():
    assert local_llm.resolve_thinking("low", EP, "qwen3.8-27b") == "low"
    connection_store.set_model_profile(EP, "m", thinking="high")
    assert local_llm.resolve_thinking("inherit", EP, "m") == "high"
    assert local_llm.resolve_thinking("inherit", EP, "unknown-model") == "off"
    assert local_llm.resolve_thinking(None, EP, "unknown-model") == "off"


# ── the payload ─────────────────────────────────────────────────────


def test_thinking_off_and_effort_are_sent_as_chat_template_kwargs():
    off = local_llm.build_payload(model="m", messages=[], max_tokens=1,
                                  temperature=0.2, thinking="off")
    assert off["chat_template_kwargs"] == {"enable_thinking": False}
    low = local_llm.build_payload(model="m", messages=[], max_tokens=1,
                                  temperature=0.2, thinking="low")
    assert low["chat_template_kwargs"] == {"reasoning_effort": "low"}


def test_sampling_parameters_are_omitted_where_the_profile_says_so():
    """DiffusionGemma on vLLM 0.28 rejects temperature and seed outright."""
    payload = local_llm.build_payload(
        model="dgemma", messages=[], max_tokens=1, temperature=0.2,
        thinking="off", profile={"no_sampling_params": True},
    )
    assert "temperature" not in payload
    plain = local_llm.build_payload(model="m", messages=[], max_tokens=1,
                                    temperature=0.2, thinking="off")
    assert plain["temperature"] == 0.2


# ── the call ────────────────────────────────────────────────────────


def test_chat_budgets_against_the_shipped_window_and_turns_thinking_off(monkeypatch):
    seen = _capture(monkeypatch)
    result = local_llm.chat(
        endpoint=EP, model="qwen3.8-27b",
        messages=[{"role": "user", "content": "x" * 3500}],
        timeout_s=5, max_tokens=0,
    )
    assert result.content == "ok"
    assert seen["json"]["max_tokens"] == 16_000          # room > ceiling
    assert seen["json"]["chat_template_kwargs"] == {"enable_thinking": False}
    assert result.budget.window == 65_536 and result.budget.window_source == "shipped"
    assert seen["url"] == EP and seen["timeout"] == 5


def test_chat_refuses_before_posting_when_the_input_cannot_fit(monkeypatch):
    seen = _capture(monkeypatch)
    with pytest.raises(local_llm.ContextBudgetError):
        local_llm.chat(
            endpoint=EP, model="ornith-1.5-35b",
            messages=[{"role": "user", "content": "x" * 140_000}],   # ~40K tokens
            timeout_s=5, max_tokens=0,
        )
    assert "json" not in seen, "the server was called with a request that could not fit"


def test_trim_ground_truth_is_declared_but_fails_loudly_until_built(monkeypatch):
    _capture(monkeypatch)
    with pytest.raises(local_llm.ContextBudgetError) as excinfo:
        local_llm.chat(
            endpoint=EP, model="ornith-1.5-35b",
            messages=[{"role": "user", "content": "x" * 140_000}],
            timeout_s=5, on_overflow="trim_ground_truth",
        )
    assert "not implemented" in str(excinfo.value)


def test_a_400_about_context_length_is_a_budget_error_with_the_body(monkeypatch):
    """When the window was unknown the server is the one that knows."""
    body = ("This model's maximum context length is 32768 tokens. However, "
            "you requested 41000 tokens (25000 in the messages, 16000 in the completion).")
    _capture(monkeypatch, resp=_Resp(status=400, text=body))
    with pytest.raises(local_llm.ContextBudgetError) as excinfo:
        local_llm.chat(endpoint=EP, model="unknown-model",
                       messages=[{"role": "user", "content": "hi"}], timeout_s=5)
    assert "maximum context length is 32768" in str(excinfo.value)
    assert isinstance(excinfo.value, ConnectionError)   # old callers still catch it


def test_any_other_http_failure_keeps_its_body(monkeypatch):
    _capture(monkeypatch, resp=_Resp(status=500, text="CUDA out of memory"))
    with pytest.raises(local_llm.LocalLLMError) as excinfo:
        local_llm.chat(endpoint=EP, model="m",
                       messages=[{"role": "user", "content": "hi"}], timeout_s=5)
    assert "HTTP 500" in str(excinfo.value) and "CUDA out of memory" in str(excinfo.value)
    assert not isinstance(excinfo.value, local_llm.ContextBudgetError)


def test_a_transport_failure_reads_as_before(monkeypatch):
    _capture(monkeypatch, raise_exc=OSError("connection refused"))
    with pytest.raises(local_llm.LocalLLMError) as excinfo:
        local_llm.chat(endpoint=EP, model="m",
                       messages=[{"role": "user", "content": "hi"}], timeout_s=5)
    assert str(excinfo.value) == "vLLM request failed: connection refused"


# ── the settings surface ────────────────────────────────────────────


LOCAL_NODES = (
    ("implementer", "gemma_local", "max_tokens"),
    ("implementer", "gemma_staging", "max_tokens"),
    ("reviewer", "diff_aware_local_ai", "max_tokens"),
    ("primitive", "response_validator", "retry_max_tokens"),
)


@pytest.mark.parametrize("role,kind,tokens_field", LOCAL_NODES)
def test_every_local_node_exposes_the_budget_as_described_config(role, kind, tokens_field):
    props = _REGISTRY[(role, kind)].config_schema()["properties"]
    for name in ("thinking", "context_window", "context_margin_tokens", "on_overflow", tokens_field):
        assert name in props, f"{role}.{kind} lacks {name}"
        assert props[name].get("description"), f"{role}.{kind}.{name} is undescribed"
    assert props[tokens_field]["minimum"] == 0, "0 must be allowed: it means fit"
    assert props["thinking"]["enum"] == list(local_llm.THINKING_CHOICES)
    assert props["on_overflow"]["enum"] == list(local_llm.OVERFLOW_CHOICES)
    assert props["thinking"]["default"] == "inherit"


@pytest.mark.parametrize("role,kind,_", LOCAL_NODES)
def test_a_project_default_for_thinking_reaches_every_local_node(role, kind, _):
    """``effective_config`` injects a project default only where the
    plugin's constructor accepts the key. This is what makes
    ``"defaults": {"thinking": "off"}`` on the canvas a real setting."""
    accepted = accepted_config_keys(role, kind)
    assert accepted is not None
    for name in ("thinking", "context_window", "context_margin_tokens", "on_overflow"):
        assert name in accepted, f"{role}.{kind} would not receive defaults.{name}"


def test_the_four_plugins_share_one_client():
    """No fifth private ``_call_vllm``: every local node must post through
    ``local_llm.chat`` or its budget is a promise, not a fact."""
    from pathlib import Path
    from orchestrator.paths import PATHS
    plugins = PATHS.workspace_root / "orchestrator" / "agents" / "plugins"
    for name in ("implementer_gemma_local.py", "implementer_gemma_staging.py",
                 "reviewer_diff_aware_local_ai.py", "primitive_response_validator.py"):
        source = Path(plugins / name).read_text(encoding="utf-8")
        assert "requests.post(" not in source, f"{name} posts on its own"
        assert "_llm.chat(" in source, f"{name} does not use local_llm.chat"


# ── the floor: "fits" is not "works" ─────────────────────────────────
# Audit finding, 2026-08-31: without a floor, "fit" shrank max_tokens
# toward zero as the prompt grew, the server cut the reply mid-file, the
# directions parser dropped the unterminated section and applied the rest,
# and the run reported success. The old fixed 16,000 at least failed loudly.


def test_fit_refuses_a_reply_shorter_than_the_floor():
    """~29K prompt on a 32K lane: the old code hit vLLM's 400; a floorless
    'fit' would send max_tokens ≈ 3,256 and truncate a two-file Replace."""
    with pytest.raises(local_llm.ContextBudgetError) as excinfo:
        local_llm.plan_budget(prompt_tokens=29_000, window=32_768, margin=512,
                              requested=0, ceiling=16_000, floor=4096, model="ornith-1.5-35b")
    assert "3,256 for the reply" in str(excinfo.value)
    assert "4,096-token floor" in str(excinfo.value)


def test_fit_just_above_the_floor_is_allowed():
    b = local_llm.plan_budget(prompt_tokens=28_000, window=32_768, margin=512,
                              requested=0, ceiling=16_000, floor=4000)
    assert b.max_tokens == 4256


def test_an_explicit_request_is_clamped_only_down_to_the_floor():
    """Above the floor the reservation was a preference and is cut;
    below it the call is refused — a clamp to 900 tokens is a truncation
    with extra steps."""
    with pytest.raises(local_llm.ContextBudgetError):
        local_llm.plan_budget(prompt_tokens=31_000, window=32_768, margin=512,
                              requested=16_000, ceiling=16_000, floor=4096)


def test_a_one_line_verdict_may_use_a_smaller_floor():
    b = local_llm.plan_budget(prompt_tokens=31_000, window=32_768, margin=512,
                              requested=0, ceiling=2048, floor=256)
    assert b.max_tokens == 1256


def test_the_floor_never_exceeds_the_ceiling():
    b = local_llm.plan_budget(prompt_tokens=1000, window=32_768, margin=512,
                              requested=0, ceiling=2048, floor=99_999)
    assert b.max_tokens == 2048


def test_a_reply_the_server_cut_off_is_refused_not_applied_in_part(monkeypatch):
    seen = _capture(monkeypatch, resp=_Resp(payload={"choices": [{
        "message": {"content": "## Replace: a.py\n```python\nhalf a fi"},
        "finish_reason": "length",
    }]}))
    with pytest.raises(local_llm.OutputTruncatedError) as excinfo:
        local_llm.chat(endpoint=EP, model="qwen3.8-27b",
                       messages=[{"role": "user", "content": "task"}], timeout_s=5)
    assert "context_overflow" in str(excinfo.value) and "finish_reason=length" in str(excinfo.value)
    assert seen["json"]["max_tokens"] == 16_000       # the budget itself was fine


def test_a_reply_that_stopped_naturally_is_returned_with_its_reason(monkeypatch):
    _capture(monkeypatch, resp=_Resp(payload={"choices": [{
        "message": {"content": "done"}, "finish_reason": "stop",
    }]}))
    result = local_llm.chat(endpoint=EP, model="qwen3.8-27b",
                            messages=[{"role": "user", "content": "task"}], timeout_s=5)
    assert result.content == "done" and result.finish_reason == "stop"


def test_a_5xx_that_mentions_context_is_not_a_budget_error(monkeypatch):
    _capture(monkeypatch, resp=_Resp(status=500, text="context length plugin crashed"))
    with pytest.raises(local_llm.LocalLLMError) as excinfo:
        local_llm.chat(endpoint=EP, model="m",
                       messages=[{"role": "user", "content": "hi"}], timeout_s=5)
    assert not isinstance(excinfo.value, local_llm.ContextBudgetError)


def test_the_profile_is_loaded_once_per_call(monkeypatch):
    _capture(monkeypatch)
    calls = []
    real = connection_store.resolve_model_profile

    def counting(endpoint, model):
        calls.append(model)
        return real(endpoint, model)

    monkeypatch.setattr(connection_store, "resolve_model_profile", counting)
    local_llm.chat(endpoint=EP, model="qwen3.8-27b",
                   messages=[{"role": "user", "content": "hi"}], timeout_s=5)
    assert calls == ["qwen3.8-27b"]


def test_the_forks_400_wording_is_a_budget_error_and_a_context_overflow_halt(monkeypatch):
    """Observed live 2026-08-31 against the syv-ai vLLM 0.27.1 fork behind
    llama-swap: its over-length 400 says "max_tokens=N cannot be greater
    than max_model_len=max_total_tokens=M" — none of the stock-vLLM
    wording. Without the max_model_len marker it was classified as a
    generic LocalLLMError and the halt classifier called it unknown."""
    body = ('{"error":{"message":"max_tokens=150000 cannot be greater than '
            'max_model_len=max_total_tokens=65536. Please request fewer '
            'output tokens."}}')
    _capture(monkeypatch, resp=_Resp(status=400, text=body))
    with pytest.raises(local_llm.ContextBudgetError) as excinfo:
        local_llm.chat(endpoint=EP, model="unknown-model",
                       messages=[{"role": "user", "content": "hi"}], timeout_s=5)
    from orchestrator.agents.plugins.halt_classifier import classify_blocker
    category, _severity, retryable = classify_blocker(str(excinfo.value))
    assert category == "context_overflow" and retryable is False


# ── usage: the server's numbers, or an estimate that says so ────────────


def test_usage_comes_from_the_server_when_the_reply_carries_it(monkeypatch):
    """Probed 2026-09-01 against llama-swap: vLLM returns ``usage`` with
    prompt/completion/total tokens and ``completion_tokens_details``.
    Mutation: stop reading ``data["usage"]`` → source flips to 'estimate'."""
    _capture(monkeypatch, resp=_Resp(payload={
        "model": "ornith-1.5-35b-nomtp",
        "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 15, "completion_tokens": 8, "total_tokens": 23,
                  "completion_tokens_details": {"reasoning_tokens": 8}},
    }))
    result = local_llm.chat(endpoint=EP, model="ornith-1.5-35b",
                            messages=[{"role": "user", "content": "Reply with exactly: ok"}],
                            timeout_s=5)
    u = result.usage
    assert u["source"] == "server" and u["input_tokens"] == 15 and u["output_tokens"] == 8
    assert u["model"] == "ornith-1.5-35b-nomtp", "what answered, not what was asked for"
    assert u["reasoning_tokens"] == 8
    assert u["cost_usd"] == 0.0 and u["provider"] == "local_llm" and u["endpoint"] == EP
    assert u["finish_reason"] == "stop"
    # the budget decision rides along, so every record grades the estimator
    assert u["estimated_input_tokens"] == result.budget.prompt_tokens
    assert u["window"] == result.budget.window
    assert u["max_tokens"] == result.budget.max_tokens
    assert u["window_source"] == result.budget.window_source


def test_usage_says_estimate_when_the_server_sent_none(monkeypatch):
    """A reply without ``usage`` still gets a record — labelled as the
    3.5-bytes/token guess, never passed off as a measurement."""
    text = "done " * 50
    _capture(monkeypatch, resp=_Resp(payload={
        "choices": [{"message": {"content": text}, "finish_reason": "stop"}],
    }))
    result = local_llm.chat(endpoint=EP, model="qwen3.8-27b",
                            messages=[{"role": "user", "content": "task"}], timeout_s=5)
    u = result.usage
    assert u["source"] == "estimate"
    assert u["input_tokens"] == result.budget.prompt_tokens == u["estimated_input_tokens"]
    assert u["output_tokens"] == local_llm.estimate_tokens(text) > 0
    assert u["model"] == "qwen3.8-27b" and "reasoning_tokens" not in u
