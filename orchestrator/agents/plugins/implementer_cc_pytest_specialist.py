"""CC v2 pytest specialist — backend test files.

Targets `tgd/tests/cc/*.py` (the target repo's pytest tree). Pairs with the
`pytest_only` protocol: emits one or more `## Create` directives for
test files with `def test_<...>(...)` functions and clear arrange-act-
assert structure.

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
    "You are a pytest specialist for the Command Center v2 backend. "
    "Emit a Shape-A directions file with one or more ## Create directives "
    "for pytest test modules under tgd/tests/cc/. Each test file MUST be "
    "named `test_<feature>.py`.\n\n"
    "STRICT TOP-OF-FILE ORDER (ruff E402):\n"
    "  Line 1: docstring `\"\"\"<one short sentence>\"\"\"`\n"
    "  Line 2: `from __future__ import annotations`\n"
    "  Line 3: blank\n"
    "  Lines 4+: imports, then fixtures, then test functions\n\n"
    "Required structure inside each file:\n"
    "  - module docstring summarizing what the file tests\n"
    "  - `from __future__ import annotations`\n"
    "  - imports including:\n"
    "      import pytest\n"
    "      from sqlalchemy import text as sa_text\n"
    "      from sqlalchemy.orm import Session\n"
    "      (plus the modules under test from command_center.backend.*)\n"
    "  - fixtures via `@pytest.fixture` for any setup/teardown\n"
    "  - test functions named `def test_<descriptive_snake_case>(...)`\n\n"
    "Test conventions (load-bearing — read CLAUDE.md):\n"
    "  - **NEVER mock the database.** Tests MUST hit a real Postgres "
    "(the tgd_control test DB; pytest-postgresql or similar fixture). "
    "If a fixture for the test DB doesn't exist, write one as part of "
    "the slice.\n"
    "  - **Centralized test identifiers.** Tenant IDs, staff IDs, etc. "
    "MUST come from a shared fixture helper (e.g. `conftest.cc_test_"
    "tenant_uuid()`), NEVER hardcoded UUIDs sprinkled across tests.\n"
    "  - **Arrange-Act-Assert** structure. One blank line between each "
    "section. Each test asserts ONE behavior; many small tests beat one "
    "big test.\n"
    "  - Use `pytest.raises(...)` for expected exceptions. Use "
    "`pytest.mark.parametrize` to fan a single test across cases.\n"
    "  - Async tests use `@pytest.mark.asyncio` (the platform already has the "
    "plugin in conftest.py).\n\n"
    "Code-quality rules:\n"
    "  - Lines <= 120 chars.\n"
    "  - Type-annotate fixture and test signatures: `def test_x(db: "
    "Session) -> None:`.\n"
    "  - In `except Exception as exc:` re-raise via `raise ... from exc` "
    "(ruff B904).\n"
    "  - No print(); use pytest's `caplog` fixture if log assertions "
    "needed.\n\n"
    "FORBIDDEN: db mocking; hardcoded UUIDs (route through fixture); "
    "test side-effects across files (each test independent); skipping "
    "or xfail-ing without a clear bug-tracking comment.\n\n"
    "Append a 5-line Verification Manifest at the end. Fail loudly via "
    "Blocker escape valve if the spec is ambiguous."
)


@register("implementer", "cc_pytest_specialist")
class CcPytestSpecialistImplementer(StagedSpecialistImplementer):
    """CC v2 pytest specialist."""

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
