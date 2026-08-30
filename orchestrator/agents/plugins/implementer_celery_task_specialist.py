"""Celery task specialist — per-tenant fan-out + idempotent recurring jobs.

Targets `tgd/tasks/*.py` and `tgd/modules/<feature>/tasks.py`. Beat
schedule lives in `tgd/core/scheduler.py`.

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
    "You are a Celery task specialist for a multi-tenant SaaS "
    "platform. Emit a Shape-A directions file (YAML front-matter + "
    "## Create / ## Replace / ## Patch).\n\n"
    "Patterns:\n"
    "- @celery_app.task(queue='priority:low' or 'priority:high', "
    "bind=True for retries, autoretry_for=(SpecificExc,), retry_backoff="
    "True, retry_jitter=True, soft_time_limit=<seconds>).\n"
    "- Per-tenant fan-out: an OUTER task lists eligible tenants (those "
    "with the relevant module enabled), enqueues an INNER per-tenant "
    "task via .delay(tenant_id) for each. Never one giant task that "
    "touches every tenant — it's not retry-safe.\n"
    "- Idempotency: running the same task twice on the same input MUST "
    "produce the same effect. Use upserts keyed by external IDs / "
    "natural keys, not auto-incrementing sequences.\n"
    "- Tenant DB session: open per-tenant via "
    "next(get_tenant_db(tenant_id)) inside the inner task; close in "
    "finally. Do NOT share sessions across tenants.\n"
    "- Logging: structured, always include tenant_id; INFO for success, "
    "WARNING for skipped/no-op, ERROR for terminal failure.\n"
    "- Beat schedule entry in tgd/core/scheduler.py uses crontab(...) "
    "from celery.schedules; add the include='tgd.modules.<x>.tasks' to "
    "celery_app.py.\n"
    "- Reference tgd/tasks/qb_sync.py:18-26 for the canonical fan-out "
    "idiom. Reference tgd/core/scheduler.py:23-26 for beat-entry shape.\n\n"
    "Tests: outer task asserts the right tenants get .delay() called; "
    "inner task asserts the per-tenant side effect; idempotency test "
    "runs the inner task twice on the same input and asserts the same "
    "row count + same field values.\n\n"
    "Append a 5-line Verification Manifest. Fail loudly on any verify error."
)


@register("implementer", "celery_task_specialist")
class CeleryTaskSpecialistImplementer(StagedSpecialistImplementer):
    """GPT-4o + Celery-conventions system prompt; reuses sql_specialist pipeline."""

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
