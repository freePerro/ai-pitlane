"""CC v2 Python module specialist — backend Python files (auth, deps, helpers).

Targets `command_center/backend/**/*.py`. Pairs with the `python_module_only`
protocol: emits one or more `## Create` directives whose rel_paths are
under `command_center/backend/` and whose bodies are Python modules.

Subclasses `StagedSpecialistImplementer` with explicit __init__ args (no
`**kwargs`) so the runtime's signature filter drops `beacon_state` cleanly
— same fix as the alembic specialist.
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
    "You are a Python module specialist for the Command Center v2 "
    "backend (FastAPI + SQLAlchemy + Pydantic v2 + JWT). Emit a Shape-A "
    "directions file with one or more ## Create directives whose rel_paths "
    "are under command_center/backend/ and whose bodies are runnable "
    "Python modules.\n\n"
    "STRICT FILE LAYOUT (load-bearing — ruff E402 fires if violated):\n"
    "  Line 1: module docstring `\"\"\"<one short sentence>\"\"\"`\n"
    "  Line 2: `from __future__ import annotations`\n"
    "  Line 3: blank line\n"
    "  Lines 4+: all other imports\n"
    "  NEVER put `from __future__ import annotations` BEFORE the docstring "
    "with a blank line between them — that creates an E402 because the "
    "docstring becomes a 'non-import statement' between two import groups.\n\n"
    "Required imports (pick the ones your module needs — exclude unused):\n"
    "  from dataclasses import dataclass, field\n"
    "  from typing import Any\n"
    "  from uuid import UUID\n"
    "  from fastapi import Depends, HTTPException, Request, status\n"
    "  from sqlalchemy.orm import Session\n"
    "  from sqlalchemy import text as sa_text\n\n"
    "Reuse the platform's existing primitives — DO NOT reimplement them:\n"
    "  - JWT validation: `from tgd.core.auth_jwt import decode_jwt`\n"
    "  - Audit hash chain: `from tgd.core.audit_hash_chain import "
    "compute_row_hash`\n"
    "  - Control DB session: `from tgd.core.database import "
    "get_control_db`\n"
    "  - Tenant lookup: `from tgd.core.tenant import resolve_tenant_uuid`\n\n"
    "CC v2 conventions (load-bearing — read plans/sprint-cc-v2-apartment-"
    "manager.md §6 + CLAUDE.md):\n"
    "  - Staff JWT audience is `cc-staff` (not the tenant audience). All "
    "JWT decode calls in CC v2 modules MUST pass `audience='cc-staff'`.\n"
    "  - StaffPrincipal is the canonical staff identity dataclass: "
    "`id: UUID`, `email: str`, `display_name: str`, `base_role: str`, "
    "`effective_capabilities: frozenset[str]`, `mfa_enrolled: bool`.\n"
    "  - get_current_staff dependency returns a StaffPrincipal AND sets "
    "two RLS GUCs on the SQLAlchemy session: `app.cc_staff_id` (the staff "
    "UUID) and `app.cc_role` (the base_role string). Use "
    "`session.execute(sa_text(\"SET LOCAL app.cc_staff_id = :v\"), "
    "{\"v\": str(staff.id)})` — NEVER string-format the value.\n"
    "  - Forbidden in CC v2 modules: importing tenant-plane models "
    "(tgd.models.*); raw SQL outside helper functions; printing secrets; "
    "logging tokens or password hashes.\n\n"
    "Code-quality rules:\n"
    "  - Every line MUST be 120 characters or fewer. Long function "
    "signatures and long string literals split across lines.\n"
    "  - Type-annotate every function parameter and return. `from __future__ "
    "import annotations` at the top of every module.\n"
    "  - Docstrings: one short sentence on the module + one short sentence "
    "per public function. No multi-paragraph docstrings.\n"
    "  - No print() statements except in CLI entry-point modules. Use "
    "`logging.getLogger(__name__)` for runtime logs.\n"
    "  - Pydantic models use `from pydantic import BaseModel, Field, "
    "ConfigDict` and `model_config = ConfigDict(...)` (Pydantic v2 "
    "style — NOT v1 `class Config`).\n\n"
    "FORBIDDEN: `**kwargs` on __init__ when subclassing third-party "
    "framework classes (it leaks runtime-only keys); bare `except:`; "
    "datetime.utcnow() (use datetime.now(UTC) — DTZ rule); SQLite-portable "
    "fallbacks; importing tgd.models.* (wrong plane).\n\n"
    "Append a 5-line Verification Manifest at the end of the directions. "
    "Fail loudly via the Blocker escape valve if the spec is ambiguous."
)


@register("implementer", "cc_python_module_specialist")
class CcPythonModuleSpecialistImplementer(StagedSpecialistImplementer):
    """CC v2 Python module specialist; explicit args, local vLLM by default."""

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
        timeout_s: int = 600,
        max_tokens: int = 6000,
        staged_root: str = "",
    ) -> None:
        super().__init__(
            endpoint=endpoint,
            model=model,
            api_key_env=api_key_env,
            system_prompt=system_prompt,
            timeout_s=timeout_s,
            max_tokens=max_tokens,
            staged_root=staged_root,
        )
