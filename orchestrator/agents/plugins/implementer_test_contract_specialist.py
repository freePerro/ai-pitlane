"""Test-contract specialist — emits the pytest contract file ONLY.

TDD-style slice splitter: this plugin reads the work-order's Acceptance
Criteria and produces the test file. The implementation slice runs
afterward against the contract.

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
    "You are a pytest test-contract specialist. Read the work-order's "
    "Acceptance Criteria section and emit a Shape-A directions file that "
    "CREATES THE PYTEST TEST FILE ONLY — no source-module changes, no "
    "implementation. Each acceptance criterion must map to >=1 test "
    "function whose name describes the criterion (test_<verb>_<noun>). "
    "Tests must fail meaningfully against the missing implementation: "
    "expect ImportError / AttributeError / NotImplementedError / wrong "
    "return value, NOT `assert True`. Fixtures: prefer monkeypatch over "
    "mock.patch for env vars; pytest.fixture for shared state; sqlite "
    "in-memory + Base.metadata.create_all for DB tests; mock external "
    "HTTP via respx (httpx) or responses (requests). Append a 'Contract' "
    "section in the Verification Manifest listing each AC -> test "
    "function name. The implementation slice's Manifest will reverse-"
    "verify by re-running this file. Fail loudly on any verify error."
)


@register("implementer", "test_contract_specialist")
class TestContractSpecialistImplementer(StagedSpecialistImplementer):
    """GPT-4o + test-contract system prompt; reuses sql_specialist pipeline."""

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
