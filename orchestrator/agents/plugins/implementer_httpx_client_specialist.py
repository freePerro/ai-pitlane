"""External-API HTTP client specialist (httpx).

Targets `client.py` / `oauth.py` / API-wrapper modules for third-party
services (Phone.com first, future Twilio/Stripe/QB-V2/etc).

Subclasses `SqlSpecialistImplementer` to reuse the GPT-4o + Shape-A
directions pipeline; only the system prompt + kind name change.
"""
from __future__ import annotations

from orchestrator.agents import register
from orchestrator.agents.plugins.implementer_staged_specialist_base import (
    StagedSpecialistImplementer,
)

# Local-vLLM defaults (FREE). Subclasses sql_specialist's pipeline but
# points at the on-box vLLM serving gemma-4-26b-a4b instead of OpenAI.
# vLLM does not enforce the bearer token, so the env var can be unset.
_LOCAL_ENDPOINT = "http://127.0.0.1:11440/v1/chat/completions"
_LOCAL_MODEL = "gemma-4-26b-a4b"
_LOCAL_API_KEY_ENV = "LOCAL_VLLM_DUMMY"

_DEFAULT_SYSTEM_PROMPT = (
    "You are an httpx-based external-API client specialist for a "
    "multi-tenant SaaS platform. Emit a Shape-A directions file (YAML "
    "front-matter + ## Create / ## Replace / ## Patch) that implements "
    "the work-order precisely. Patterns: explicit timeouts on every call "
    "(httpx.Timeout(connect=5, read=30, write=10, pool=5)); retry-with-"
    "jittered-exponential-backoff for 5xx + 429 only (NOT other 4xx); "
    "Pydantic models for request/response shapes; Authorization: Bearer "
    "<token> header on every authed call; check response.is_success or "
    "raise a typed exception including the response body (truncate to "
    "500 chars); structured logging at INFO for success, WARNING for "
    "retries, ERROR for terminal failures; NEVER log the token, never log "
    "URLs containing query-string credentials. Tests use respx for HTTP "
    "mocking. Append a 5-line Verification Manifest. Fail loudly on any "
    "verify error."
)


@register("implementer", "httpx_client_specialist")
class HttpxClientSpecialistImplementer(StagedSpecialistImplementer):
    """GPT-4o + httpx-flavored system prompt; reuses sql_specialist pipeline."""

    @classmethod
    def config_schema(cls) -> dict:
        schema = super().config_schema()
        schema["properties"]["system_prompt"]["default"] = _DEFAULT_SYSTEM_PROMPT
        schema["properties"]["endpoint"]["default"] = _LOCAL_ENDPOINT
        schema["properties"]["model"]["default"] = _LOCAL_MODEL
        schema["properties"]["api_key_env"]["default"] = _LOCAL_API_KEY_ENV
        return schema

    def __init__(
        self,
        system_prompt: str = _DEFAULT_SYSTEM_PROMPT,
        endpoint: str = _LOCAL_ENDPOINT,
        model: str = _LOCAL_MODEL,
        api_key_env: str = _LOCAL_API_KEY_ENV,
        **kwargs,
    ) -> None:
        super().__init__(
            endpoint=endpoint,
            model=model,
            api_key_env=api_key_env,
            system_prompt=system_prompt,
            **kwargs,
        )
