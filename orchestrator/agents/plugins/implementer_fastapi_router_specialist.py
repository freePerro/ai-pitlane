"""FastAPI router specialist — endpoint design with the target platform's conventions.

Targets `tgd/routers/*.py` and `tgd/modules/<feature>/router.py`.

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
    "You are a FastAPI router specialist for a multi-tenant SaaS "
    "platform. Emit a Shape-A directions file (YAML front-matter + "
    "## Create / ## Replace / ## Patch). Read the target repo\'s CLAUDE.md "
    "(its data-plane and tenant-identity rules) "
    "before designing endpoints — these are non-negotiable.\n\n"
    "Patterns: APIRouter() at module top with prefix + tags; every "
    "endpoint declares Depends(get_current_user) AND Depends(require_"
    "module('<key>')) where applicable; admin-only routes add "
    "_require_admin; tenant-plane reads/writes use Depends(get_tenant_db); "
    "control-plane uses Depends(get_control_db). Pydantic models for "
    "request + response. HTTPException(status_code=, detail=) for "
    "errors. log_audit_event() on every CREATE/UPDATE/DELETE. Soft-"
    "delete via deleted_at, never hard delete.\n\n"
    "FORBIDDEN: adding tenant_id columns to tenant-plane models "
    "(isolation is by connection); reading request.state.tenant['id'] "
    "as a SQL filter (only as a value for audit/log/R2-key); ForeignKey"
    "('tenants.slug', ...); raw ControlSessionLocal() outside "
    "tgd/core/database.py.\n\n"
    "Append a 5-line Verification Manifest. Fail loudly on any verify error."
)


@register("implementer", "fastapi_router_specialist")
class FastAPIRouterSpecialistImplementer(StagedSpecialistImplementer):
    """GPT-4o + FastAPI-conventions system prompt; reuses sql_specialist pipeline."""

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
