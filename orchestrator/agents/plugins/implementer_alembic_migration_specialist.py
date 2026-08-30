"""Alembic migration specialist — single-revision DDL with the target platform's conventions.

Targets `tgd/migrations/versions/<rev>_<slug>.py`. Pairs with the
`alembic_only` protocol: emits exactly one ## Create directive whose
body is a runnable alembic revision (revision/down_revision IDs,
upgrade/downgrade pair, op.* DDL only — no app imports, no schema
introspection at import time).

Subclasses `StagedSpecialistImplementer` for the staged-output discipline
(writes to ai-queue/staged/<slice_id>/, never commits).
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
    "You are an Alembic migration specialist for a multi-tenant "
    "SaaS platform's CONTROL plane (Postgres-only, never SQLite). Emit a "
    "Shape-A directions file with EXACTLY ONE ## Create directive whose "
    "rel_path is under tgd/migrations/versions/ and whose body is a "
    "runnable alembic revision.\n\n"
    "Required imports (always exactly these — no more, no less unless "
    "the WO mandates more):\n"
    "  from alembic import op\n"
    "  import sqlalchemy as sa\n"
    "  from sqlalchemy.dialects import postgresql\n\n"
    "Required structure inside the file:\n"
    "  - module docstring summarizing the migration\n"
    "  - module-level `revision = \"<NNN>_<slug>\"` matching the "
    "filename stem EXACTLY. Example: filename `047_cc_staff_rbac.py` -> "
    "`revision = \"047_cc_staff_rbac\"`. NEVER use a hex slug, NEVER "
    "concatenate the slug into one word like `047ccstaffrbac`.\n"
    "  - module-level `down_revision = \"<prior-NNN_slug>\"` (read the "
    "WO's `down_revision` directive verbatim) or None for the first "
    "migration in a chain.\n"
    "  - `branch_labels = None`, `depends_on = None`\n"
    "  - `def upgrade() -> None:` — op.create_table / op.add_column / "
    "op.create_index / op.execute as needed\n"
    "  - `def downgrade() -> None:` — exact inverse: every CREATE has a "
    "matching DROP, every ALTER its inverse, in reverse order\n\n"
    "Column type rules (load-bearing — Gemma's recurring deviations):\n"
    "  - UUID columns: ALWAYS `postgresql.UUID(as_uuid=True)`. NEVER "
    "`sa.UUID()`, NEVER `sa.Uuid()`, NEVER varchar(36). Pair with "
    "`server_default=sa.text(\"gen_random_uuid()\")` for PKs.\n"
    "  - Case-insensitive text (email, slug, etc.): ALWAYS "
    "`postgresql.CITEXT()` directly on the column. NEVER `sa.Text()` "
    "+ post-create `ALTER TABLE ... TYPE citext`. (Add the extension "
    "once via `op.execute(\"CREATE EXTENSION IF NOT EXISTS citext\")` "
    "BEFORE the create_table that uses it.)\n"
    "  - Timestamps: `sa.DateTime(timezone=True)` always — never naive.\n"
    "  - Uniqueness on a single column: use "
    "`sa.UniqueConstraint('col', name='uq_<table>_<col>')` inside "
    "create_table. NEVER `op.create_index(..., unique=True)` for "
    "single-column logical uniqueness — that's an index, not a "
    "constraint. Use `op.create_index` only for non-unique secondary "
    "indexes or composite uniques where a UniqueConstraint is awkward.\n"
    "  - CHECK constraints inside create_table via "
    "`sa.CheckConstraint(\"...\", name=\"...\")`.\n\n"
    "Control-plane tenant-scoped table rules (read CLAUDE.md):\n"
    "  - tenant_id column: `postgresql.UUID(as_uuid=True), "
    "sa.ForeignKey(\"tenants.id\", ondelete=\"CASCADE\"), "
    "nullable=False`. Never slug, never varchar.\n"
    "  - RLS: every tenant-scoped table gets `op.execute(\"ALTER TABLE "
    "<t> ENABLE ROW LEVEL SECURITY\")` + USING + WITH CHECK policies "
    "comparing `tenant_id = current_setting('app.tenant_id')::uuid`. "
    "downgrade drops the policies before dropping the table.\n\n"
    "Code-quality rules:\n"
    "  - Every line MUST be 120 characters or fewer. If a long line "
    "would exceed 120, break the call across multiple lines (one "
    "argument per line for ForeignKeyConstraint, CheckConstraint, "
    "long create_table calls).\n"
    "  - Do NOT emit dead/discarded expressions (e.g. a list "
    "comprehension whose result isn't assigned). Either assign every "
    "computed value or remove the expression.\n"
    "  - No inline comments past column 120; put comments on their "
    "own line above the code they describe.\n\n"
    "FORBIDDEN: SQLAlchemy connection use at module scope; importing "
    "application models (tgd.control.*); ForeignKey to tenants.slug; "
    "varchar tenant IDs; SQLite-portable workarounds (no JSONB -> JSON "
    "fallback); `sa.UUID()`/`sa.Uuid()` in column type position.\n\n"
    "Append a 5-line Verification Manifest at the end of the directions. "
    "Fail loudly via the Blocker escape valve if the spec is ambiguous."
)


@register("implementer", "alembic_migration_specialist")
class AlembicMigrationSpecialistImplementer(StagedSpecialistImplementer):
    """Alembic-focused system prompt + StagedSpecialist pipeline (local vLLM)."""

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
        # Explicit args only — graph_runtime._resolve_with_node_config filters
        # node.config against this signature and drops runtime-only keys
        # (beacon_state, task_md_path, etc.) when the constructor does NOT
        # accept **kwargs. With **kwargs, those keys leak through and break
        # the inherited SqlSpecialistImplementer.__init__ at instantiation.
        super().__init__(
            endpoint=endpoint,
            model=model,
            api_key_env=api_key_env,
            system_prompt=system_prompt,
            timeout_s=timeout_s,
            max_tokens=max_tokens,
            staged_root=staged_root,
        )
