"""Canonical descriptions for config keys that recur across plugins.

Sprint ERG-1 S4. Measured before the change: 150 config properties across
the registry carried no ``description``, and 43 distinct names accounted
for them — but the top eight names alone covered 113. ``timeout_s`` appears
in 27 plugins and means the same thing in all 27.

Writing that sentence 27 times is the duplication this sprint exists to
remove, so the shared vocabulary lives here once and is applied at
schema-read time. A plugin that wants to say something more specific still
wins: ``enrich_config_schema`` only fills a description that is *missing*.

The second job is ``x-infra``. A node's config mixes two very different
things — what the node does (``protocol_id``, ``max_retries``) and the
plumbing it needs (``endpoint``, ``model``, ``api_key_env``). Marking the
plumbing lets a form collapse it under "Advanced" instead of showing a
person a vLLM URL before the field that says what the node is for. It is a
JSON Schema vendor extension, so validators ignore it.
"""
from __future__ import annotations

from typing import Any

# name -> (description, is_infrastructure)
GLOSSARY: dict[str, tuple[str, bool]] = {
    "endpoint": (
        "OpenAI-compatible chat-completions URL this node calls.",
        True,
    ),
    "vllm_url": (
        "OpenAI-compatible chat-completions URL served by vLLM.",
        True,
    ),
    "model": (
        "Model name as the endpoint serves it, not a display name.",
        True,
    ),
    "api_key_env": (
        "Name of the environment variable holding the API key. The key "
        "itself is never stored in the graph.",
        True,
    ),
    "timeout_s": (
        "Seconds to wait for one call before giving up and recording a "
        "node error.",
        True,
    ),
    "max_tokens": (
        "Upper bound on tokens generated in one response.",
        True,
    ),
    "thinking": (
        "Reasoning mode for a local model: off, or a reasoning_effort level. "
        "inherit takes the project default, then the endpoint's model "
        "profile, then off.",
        True,
    ),
    "context_window": (
        "Model context window in tokens. 0 = the profile recorded for the "
        "endpoint on /connections.",
        True,
    ),
    "context_margin_tokens": (
        "Tokens kept free in the window, because prompt sizes are estimated.",
        True,
    ),
    "on_overflow": (
        "What a local node does when its input alone exceeds the model's "
        "window.",
        True,
    ),
    "temperature": (
        "Sampling temperature. Lower is more deterministic.",
        True,
    ),
    "system_prompt": (
        "System prompt prepended to every call from this node.",
        False,
    ),
    "binary_path": (
        "Path to the external tool this node shells out to. Resolved on "
        "PATH when it is a bare name.",
        True,
    ),
    "extra_args": (
        "Additional argv entries passed to the external tool verbatim.",
        True,
    ),
    "staging_root": (
        "Directory the node writes generated output to for review, rather "
        "than editing the target repository directly.",
        True,
    ),
    "staged_root": (
        "Directory the node writes generated output to for review, rather "
        "than editing the target repository directly.",
        True,
    ),
    "repo_path": (
        "Target repository the node operates on.",
        False,
    ),
    "task_md_path": (
        "Path to the work-order markdown describing the slice.",
        False,
    ),
    "slice_id": (
        "Id of the work-order slice, normally supplied by an upstream "
        "picker rather than written here.",
        False,
    ),
    "audit_dir": (
        "Directory holding per-slice audit tapes of model responses.",
        True,
    ),
    "work_orders_dir": (
        "Directory scanned for work-order markdown files.",
        False,
    ),
    "retry_timeout_s": (
        "Seconds to wait for a retry call, when the first response fails "
        "validation.",
        True,
    ),
    "retry_max_tokens": (
        "Token ceiling for a retry call.",
        True,
    ),
    "retry_temperature": (
        "Sampling temperature for a retry call.",
        True,
    ),
    "max_commits": (
        "Most commits this node may produce for one task.",
        False,
    ),
    "report_path": (
        "Where this node writes its report artifact.",
        False,
    ),
}


def enrich_config_schema(schema: Any) -> Any:
    """Fill missing descriptions from the glossary; mark infrastructure keys.

    Returns a new schema — the plugin's own dict is never mutated, because
    ``config_schema()`` is a classmethod and several plugins return a
    literal that would then be shared across calls.

    A description already present always wins: the glossary is a floor, not
    an override.
    """
    if not isinstance(schema, dict):
        return schema
    props = schema.get("properties")
    if not isinstance(props, dict):
        return schema

    out = dict(schema)
    new_props: dict[str, Any] = {}
    for name, spec in props.items():
        if not isinstance(spec, dict):
            new_props[name] = spec
            continue
        spec = dict(spec)
        entry = GLOSSARY.get(name)
        if entry is not None:
            description, is_infra = entry
            spec.setdefault("description", description)
            if is_infra:
                spec.setdefault("x-infra", True)
        new_props[name] = spec
    out["properties"] = new_props
    return out


def undescribed_properties(schema: Any) -> list[str]:
    """Property names still lacking a description after enrichment.

    The measurement the S4 ratchet is built on: it may shrink, never grow.
    """
    enriched = enrich_config_schema(schema)
    props = enriched.get("properties") if isinstance(enriched, dict) else None
    if not isinstance(props, dict):
        return []
    return sorted(
        name
        for name, spec in props.items()
        if not (isinstance(spec, dict) and spec.get("description"))
    )
