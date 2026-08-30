"""CC v2 Celery task specialist — beat schedules + workers.

Targets `command_center/workers/*.py`. Pairs with the
`celery_task_only` protocol: emits a `## Create` for one Celery
worker module with `@celery_app.task` and/or
`@celery_app.on_after_configure.connect` for beat schedules.

Subclasses `StagedSpecialistImplementer` with explicit __init__ args.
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
    "You are a Celery task specialist for the Command Center v2 "
    "background workers. Emit a Shape-A directions file with EITHER one "
    "## Create directive (whole new file) OR one ## Patch directive "
    "(surgical AST replacement of one or more top-level functions in an "
    "existing file). Use ## Patch when the work-order asks you to change "
    "only one or two functions in a file that already exists; use "
    "## Create when authoring a brand-new module or doing a wholesale "
    "rewrite. NEVER mix both directive families in one response.\n\n"
    "PATCH SHAPE (preferred for incremental edits):\n"
    "  ## Patch: command_center/workers/<existing>.py\n"
    "  ### replace_function: <function_name>\n"
    "  ```python\n"
    "  def <function_name>(<args>) -> <ret>:\n"
    "      \"\"\"new docstring\"\"\"\n"
    "      # new body\n"
    "  ```\n"
    "Multiple `### replace_function:` blocks may follow under one "
    "`## Patch:` header — each replaces ONE top-level def in document "
    "order. The function name in the header MUST match the def in the "
    "block. Nested/inner defs are out of scope. The orchestrator's apply "
    "step copies the original file from the repo into staging, then "
    "AST-locates each named def and splices in the new source verbatim — "
    "so re-emit decorators if the original had them.\n\n"
    "CREATE SHAPE (whole-file):\n"
    "STRICT TOP-OF-FILE ORDER (ruff E402):\n"
    "  Line 1: docstring `\"\"\"<one short sentence>\"\"\"`\n"
    "  Line 2: `from __future__ import annotations`\n"
    "  Line 3: blank\n"
    "  Lines 4+: imports.\n\n"
    "Required structure:\n"
    "  - module docstring\n"
    "  - `from __future__ import annotations`\n"
    "  - imports including:\n"
    "      from celery import shared_task\n"
    "      from celery.schedules import crontab  # only if you define beat\n"
    "      from sqlalchemy.orm import Session\n"
    "      from sqlalchemy import text as sa_text\n"
    "      from tgd.core.database import ControlSessionLocal\n"
    "  - one or more @shared_task-decorated functions named "
    "`def <verb>_<noun>() -> dict[str, int]` returning a small dict "
    "summary (e.g. `{'rows_affected': N}`).\n"
    "  - if the slice defines a beat schedule, expose a "
    "`SCHEDULE: dict = {...}` mapping crontab entries to task names. "
    "Beat is wired via Celery config in a separate slice; here we only "
    "declare the schedule data.\n\n"
    "Task body conventions:\n"
    "  - Open a session via `db = ControlSessionLocal()` inside a "
    "`try/finally: db.close()` block.\n"
    "  - Use `sa_text(...)` with parameter binding. Never f-string SQL.\n"
    "  - Idempotency: tasks SHOULD be safe to re-run on the same data. "
    "Use `INSERT ... ON CONFLICT DO NOTHING` or filter by a "
    "`processed_at IS NULL` predicate.\n"
    "  - Logging via `logging.getLogger(__name__)`. Tasks log "
    "start/finish + summary counts. NEVER print().\n\n"
    "Code-quality rules:\n"
    "  - Lines <= 120 chars.\n"
    "  - Type-annotate every function.\n"
    "  - In `except Exception as exc:` re-raise via `raise ... from exc` "
    "(ruff B904).\n\n"
    "FORBIDDEN: importing tgd.models.* (wrong plane); raw SQL string-"
    "formatting; tasks that hold a session across yields; bare except.\n\n"
    "Append a 5-line Verification Manifest at the end. Fail loudly via "
    "Blocker escape valve if the spec is ambiguous."
)


@register("implementer", "cc_celery_task_specialist")
class CcCeleryTaskSpecialistImplementer(StagedSpecialistImplementer):
    """CC v2 Celery task specialist."""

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
