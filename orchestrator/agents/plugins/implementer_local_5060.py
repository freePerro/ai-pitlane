"""local_5060 implementer alias for the RTX 5060-backed llama.cpp server."""
from __future__ import annotations

from orchestrator.agents import register
from orchestrator.agents.plugins.implementer_gemma_local import GemmaLocalImplementer


@register("implementer", "local_5060")
class Local5060Implementer(GemmaLocalImplementer):
    """Use the small local model pinned to the RTX 5060."""

    @classmethod
    def config_schema(cls) -> dict:
        schema = super().config_schema()
        schema["properties"]["vllm_url"]["default"] = (
            "http://127.0.0.1:11441/v1/chat/completions"
        )
        schema["properties"]["vllm_url"]["description"] = (
            "OpenAI-compatible endpoint for the RTX 5060 llama.cpp server"
        )
        schema["properties"]["model"]["default"] = "local_5060"
        schema["properties"]["model"]["description"] = (
            "Model alias served by the RTX 5060 local server"
        )
        schema["properties"]["max_tokens"]["default"] = 4096
        return schema

    def __init__(
        self,
        vllm_url: str = "http://127.0.0.1:11441/v1/chat/completions",
        model: str = "local_5060",
        timeout_s: int = 600,
        max_tokens: int = 4096,
        temperature: float = 0.2,
    ) -> None:
        super().__init__(
            vllm_url=vllm_url,
            model=model,
            timeout_s=timeout_s,
            max_tokens=max_tokens,
            temperature=temperature,
        )
