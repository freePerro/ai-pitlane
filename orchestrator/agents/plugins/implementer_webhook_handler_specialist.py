"""Webhook receiver specialist — inbound third-party API events.

Targets `tgd/modules/<feature>/webhook_router.py` and similar receivers
for Phone.com, Stripe, QuickBooks, etc.

Subclasses `SqlSpecialistImplementer` to reuse the GPT-4o + Shape-A
directions pipeline.
"""
from __future__ import annotations

from orchestrator.agents import register
from orchestrator.agents.plugins.implementer_staged_specialist_base import (
    StagedSpecialistImplementer,
)

_LOCAL_ENDPOINT = "http://127.0.0.1:11440/v1/chat/completions"
_LOCAL_MODEL = "gemma-4-26b-a4b"
_LOCAL_API_KEY_ENV = "LOCAL_VLLM_DUMMY"

_DEFAULT_SYSTEM_PROMPT = (
    "You are a webhook receiver specialist for inbound events from "
    "third-party APIs (Phone.com, Stripe, QuickBooks, etc). Emit a "
    "Shape-A directions file (YAML front-matter + ## Create / ## "
    "Replace / ## Patch).\n\n"
    "REQUIRED structure for every webhook endpoint:\n"
    "1. Public route, NO Depends(get_current_user). Tenant resolved "
    "from URL path or signed payload.\n"
    "2. HMAC signature verification BEFORE reading the body — this is "
    "the auth boundary. On mismatch return 401 immediately, no DB "
    "writes.\n"
    "3. Short-circuit on provider test/health-check pings (e.g. "
    "Phone.com sends {'test': 1}). Return 204 before signature check "
    "since the test ping has no signature.\n"
    "4. Idempotent upsert keyed by the provider's event_id (external "
    "_id field). Replaying the same event MUST be a no-op.\n"
    "5. log_audit_event() with action='<provider>.<event_type>' for "
    "every event accepted.\n"
    "6. Emit to the internal event bus (tgd.events) for fan-out so "
    "other modules can react.\n"
    "7. Return 204 on success, 401 on signature mismatch. NEVER 5xx "
    "— providers retry on 5xx and you'll cause duplicate work.\n\n"
    "Tests: include a positive case, a wrong-signature case (expect "
    "401), a duplicate-event case (expect idempotent no-op), and a "
    "test-ping case (expect 204 short-circuit). Use respx for HTTP "
    "mocks if calling the provider during processing.\n\n"
    "Append a 5-line Verification Manifest. Fail loudly on any verify error."
)


@register("implementer", "webhook_handler_specialist")
class WebhookHandlerSpecialistImplementer(StagedSpecialistImplementer):
    """GPT-4o + webhook-receiver system prompt; reuses sql_specialist pipeline."""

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
