"""Connections you add yourself, and the providers we know how to reach.

Doug, 2026-08-25: *"Now we need a way to add new connections to different
ai's from the connections"*

Until this, the Connections page could only show what plugins already
hardcoded — four endpoints, because four endpoints were written into
``config_schema`` defaults. There was no way to say "I also have a Groq
account" without editing a plugin.

A user connection is deliberately the *same shape* as a discovered one: a
chat-completions URL, and the name of the variable holding its bearer token.
That is why nothing downstream needed changing — the existing probe, the
existing key handling and a node's existing ``endpoint`` config all work on
it unaltered. Adding a provider is data, not code.

**No key is stored here.** This file holds a label, a URL and the *name* of
an environment variable; the value goes to ``secrets_store``, which is the
one place with the file mode to hold it.
"""
from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from orchestrator import user_config

logger = logging.getLogger(__name__)

_VALID_ENV = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
_SLUG = re.compile(r"[^a-z0-9-]+")


class ConnectionError_(ValueError):
    """A refusal to show the user, not a crash."""


#: OpenAI-compatible providers, each **verified on 2026-08-25** by requesting
#: ``<base_url>/models`` unauthenticated: a 401/403 proves the path exists and
#: speaks this API, which is stronger evidence than a docs page. A 404 would
#: have meant the URL was wrong, and none of these returned one.
#:
#: Anthropic is here on the strength of its own documentation, which gives
#: ``base_url="https://api.anthropic.com/v1/"`` with the key in the standard
#: ``authorization`` header — see the OpenAI SDK compatibility page. Note its
#: stated limits: prompt caching and ``response_format`` are ignored through
#: this layer, so it is for reach, not for the best Claude experience. The
#: ``claude_cli`` node remains the better route to Claude.
PROVIDERS: tuple[dict[str, str], ...] = (
    {"id": "openai", "label": "OpenAI",
     "base_url": "https://api.openai.com/v1",
     "api_key_env": "OPENAI_API_KEY",
     "hint": "gpt-5-mini, gpt-5"},
    {"id": "anthropic", "label": "Anthropic (OpenAI-compatible layer)",
     "base_url": "https://api.anthropic.com/v1",
     "api_key_env": "ANTHROPIC_API_KEY",
     "hint": "claude-opus-5 · no prompt caching through this layer"},
    {"id": "groq", "label": "Groq",
     "base_url": "https://api.groq.com/openai/v1",
     "api_key_env": "GROQ_API_KEY",
     "hint": "very fast, open-weight models"},
    {"id": "openrouter", "label": "OpenRouter",
     "base_url": "https://openrouter.ai/api/v1",
     "api_key_env": "OPENROUTER_API_KEY",
     "hint": "one key, many vendors"},
    {"id": "together", "label": "Together AI",
     "base_url": "https://api.together.xyz/v1",
     "api_key_env": "TOGETHER_API_KEY",
     "hint": "open-weight hosting"},
    {"id": "mistral", "label": "Mistral",
     "base_url": "https://api.mistral.ai/v1",
     "api_key_env": "MISTRAL_API_KEY",
     "hint": "mistral-large, codestral"},
    {"id": "deepseek", "label": "DeepSeek",
     "base_url": "https://api.deepseek.com/v1",
     "api_key_env": "DEEPSEEK_API_KEY",
     "hint": "deepseek-chat, deepseek-reasoner"},
    {"id": "xai", "label": "xAI",
     "base_url": "https://api.x.ai/v1",
     "api_key_env": "XAI_API_KEY",
     "hint": "grok"},
    {"id": "cerebras", "label": "Cerebras",
     "base_url": "https://api.cerebras.ai/v1",
     "api_key_env": "CEREBRAS_API_KEY",
     "hint": "already used by c_specialist"},
    {"id": "ollama", "label": "Ollama (local)",
     "base_url": "http://127.0.0.1:11434/v1",
     "api_key_env": "",
     "hint": "no key needed"},
    {"id": "lmstudio", "label": "LM Studio (local)",
     "base_url": "http://127.0.0.1:1234/v1",
     "api_key_env": "",
     "hint": "no key needed"},
    {"id": "vllm", "label": "vLLM / llama.cpp (local)",
     "base_url": "http://127.0.0.1:8000/v1",
     "api_key_env": "",
     "hint": "adjust the port to match your server"},
)


def store_path() -> Path:
    """Beside the secrets, because both are machine-local configuration.

    Not in the repo: a connection list names your providers, which is not a
    secret but is nobody else's business either, and it differs per machine.
    """
    return user_config.config_dir() / "connections.json"


def _load_doc() -> dict[str, Any]:
    """The whole store: ``{"connections": [...], "model_profiles": {...}}``.

    A bare list (the pre-2026-08-31 format) still loads. Anything unreadable
    is treated as empty and said so; a corrupt store must not take the page
    down.
    """
    try:
        data = json.loads(store_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"connections": [], "model_profiles": {}}
    except (OSError, ValueError) as exc:
        logger.warning("connection store unreadable, ignoring it: %s", exc)
        return {"connections": [], "model_profiles": {}}
    if isinstance(data, list):
        data = {"connections": data}
    if not isinstance(data, dict):
        return {"connections": [], "model_profiles": {}}
    entries = data.get("connections")
    profiles = data.get("model_profiles")
    return {
        **data,
        "connections": (
            [e for e in entries if isinstance(e, dict)]
            if isinstance(entries, list) else []
        ),
        "model_profiles": profiles if isinstance(profiles, dict) else {},
    }


def _save_doc(doc: dict[str, Any]) -> None:
    path = store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _load_raw() -> list[dict[str, Any]]:
    return _load_doc()["connections"]


def _save_raw(entries: list[dict[str, Any]]) -> None:
    """Replace the connection list; everything else in the store survives."""
    doc = _load_doc()
    doc["connections"] = entries
    _save_doc(doc)


def chat_url(base_url: str) -> str:
    """The chat-completions URL for a base.

    Stored as the connection's identity so a user connection is
    indistinguishable from a discovered one everywhere downstream — the
    probe, the key lookup and a node's ``endpoint`` config all take this
    exact string.
    """
    base = base_url.strip().rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    return f"{base}/chat/completions"


def slugify(value: str) -> str:
    return _SLUG.sub("-", (value or "").strip().lower()).strip("-")[:40]


def list_connections() -> list[dict[str, Any]]:
    """Every connection the user has added, oldest first."""
    return _load_raw()


def add_connection(
    *,
    label: str,
    base_url: str,
    api_key_env: str = "",
    model: str = "",
) -> dict[str, Any]:
    """Record one connection. Returns it. Raises ConnectionError_ on refusal."""
    label = (label or "").strip()
    if not label:
        raise ConnectionError_("a connection needs a name")

    base_url = (base_url or "").strip()
    parsed = urlparse(base_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ConnectionError_(
            f"{base_url!r} is not an http(s) URL — paste the base URL, "
            f"e.g. https://api.groq.com/openai/v1"
        )

    api_key_env = (api_key_env or "").strip().upper()
    if api_key_env and not _VALID_ENV.match(api_key_env):
        raise ConnectionError_(
            f"{api_key_env!r} is not a valid environment variable name"
        )

    endpoint = chat_url(base_url)
    entries = _load_raw()
    if any(e.get("endpoint") == endpoint for e in entries):
        raise ConnectionError_(f"a connection to {endpoint} already exists")

    identifier = slugify(label) or "connection"
    taken = {e.get("id") for e in entries}
    if identifier in taken:
        suffix = 2
        while f"{identifier}-{suffix}" in taken:
            suffix += 1
        identifier = f"{identifier}-{suffix}"

    entry = {
        "id": identifier,
        "label": label,
        "base_url": base_url.rstrip("/"),
        "endpoint": endpoint,
        "api_key_env": api_key_env,
        "model": (model or "").strip(),
    }
    entries.append(entry)
    _save_raw(entries)
    logger.info("added connection %s -> %s", identifier, endpoint)
    return dict(entry)


def remove_connection(identifier: str) -> bool:
    """Forget one connection. The key, if any, is left alone deliberately —
    removing a connection should not silently revoke a credential another
    node may still be using."""
    entries = _load_raw()
    kept = [e for e in entries if e.get("id") != identifier]
    if len(kept) == len(entries):
        return False
    _save_raw(kept)
    logger.info("removed connection %s", identifier)
    return True


def endpoint_presets() -> list[dict[str, str]]:
    """User connections, in the shape the node editor's ``x-presets`` uses.

    This is what makes an added connection *usable*: every plugin with an
    ``endpoint`` field offers it in a dropdown, so pointing a node at a new
    provider is a selection rather than a URL you have to remember.
    """
    presets: list[dict[str, str]] = []
    for entry in _load_raw():
        presets.append({
            "label": f"{entry.get('label', entry.get('id'))} — {entry.get('endpoint', '')}",
            "value": entry.get("endpoint", ""),
            "api_key_env": entry.get("api_key_env", ""),
            "model": entry.get("model", ""),
        })
    return presets


# ── model profiles ───────────────────────────────────────────────────
#
# Doug, 2026-08-31, after the small-context research brief: *"is there a
# way to have these as settings in ai-pitlane?"*
#
# A model's context window is a fact about the *server* — on a 24 GB card
# it is set by KV-cache memory, not by the checkpoint — so it belongs with
# the endpoint, not in a graph. A profile is keyed by the same
# chat-completions URL a connection uses as its identity, then by the model
# alias the server answers to. ``orchestrator.agents.local_llm`` reads it to
# plan a token budget before every local call.
#
# ``source`` says who set ``context_window``: ``manual`` (the page),
# ``probe`` (the Test button read ``max_model_len`` from ``/v1/models``) or
# ``shipped`` (below). A probe never overwrites a manual value.

PROFILE_THINKING: tuple[str, ...] = ("", "off", "low", "medium", "high")
PROFILE_SOURCES: tuple[str, ...] = ("manual", "probe", "shipped")
_MAX_WINDOW = 10_000_000

#: Aliases the reference machine serves (llama-swap on 127.0.0.1:11440,
#: 2026-08-30). These are defaults, not facts about *your* server: anything
#: recorded on /connections, or probed from it, wins. ``gemma-4-26b-a4b`` is
#: here because it is the plugins' default model name and, on that machine,
#: an alias of Qwen3.8-27B at a 64K window.
SHIPPED_PROFILES: dict[str, dict[str, Any]] = {
    "diffusiongemma-26b": {"context_window": 32768, "thinking": "off"},
    "dgemma": {"context_window": 32768, "thinking": "off"},
    "diffusiongemma": {"context_window": 32768, "thinking": "off"},
    "gemma-4-12b": {"context_window": 65536, "thinking": "off"},
    "gemma12b": {"context_window": 65536, "thinking": "off"},
    "ornith-1.5-35b": {"context_window": 32768, "thinking": "off"},
    "tiel": {"context_window": 32768, "thinking": "off"},
    "ornith": {"context_window": 32768, "thinking": "off"},
    "ornith-1.5-9b": {"context_window": 65536, "thinking": "off"},
    "ornith9b": {"context_window": 65536, "thinking": "off"},
    "tiel9b": {"context_window": 65536, "thinking": "off"},
    "qwen3.5-4b-awq": {"context_window": 131072, "thinking": "off"},
    "qwen4b-awq": {"context_window": 131072, "thinking": "off"},
    "qwen3.5-4b": {"context_window": 131072, "thinking": "off"},
    "qwen4b": {"context_window": 131072, "thinking": "off"},
    "qwen3.8-27b": {"context_window": 65536, "thinking": "off"},
    "qwen": {"context_window": 65536, "thinking": "off"},
    "gemma-4-26b-a4b": {"context_window": 65536, "thinking": "off"},
    "qwen3.8-9b-distill": {"context_window": 65536},
    "qwen9b": {"context_window": 65536},
}


def _profile_key(endpoint: str) -> str:
    endpoint = (endpoint or "").strip()
    if not endpoint:
        raise ConnectionError_("a model profile needs an endpoint")
    return chat_url(endpoint)


def _model_alias(model: str) -> str:
    alias = (model or "").strip()
    if not alias or len(alias) > 200 or any(ch in alias for ch in "\r\n\t"):
        raise ConnectionError_(f"{model!r} is not a model name the server would answer to")
    return alias


def _clean_profile(raw: Any) -> dict[str, Any]:
    """Only the fields we know, with the types we expect."""
    raw = raw if isinstance(raw, dict) else {}
    window = raw.get("context_window", 0)
    try:
        window = int(window or 0)
    except (TypeError, ValueError):
        window = 0
    thinking = str(raw.get("thinking") or "").strip().lower()
    source = str(raw.get("source") or "").strip().lower()
    return {
        "context_window": max(0, min(window, _MAX_WINDOW)),
        "thinking": thinking if thinking in PROFILE_THINKING else "",
        "no_sampling_params": bool(raw.get("no_sampling_params")),
        "source": source if source in PROFILE_SOURCES else "manual",
    }


def shipped_profile(model: str) -> dict[str, Any] | None:
    """The shipped default for an alias, marked as such, or None."""
    base = SHIPPED_PROFILES.get((model or "").strip().lower())
    if base is None:
        return None
    return _clean_profile({**base, "source": "shipped"})


def model_profiles(endpoint: str) -> dict[str, dict[str, Any]]:
    """Profiles recorded for one endpoint, alias → profile."""
    stored = _load_doc()["model_profiles"].get(_profile_key(endpoint))
    if not isinstance(stored, dict):
        return {}
    return {
        str(alias): _clean_profile(profile)
        for alias, profile in stored.items()
        if isinstance(profile, dict)
    }


def all_model_profiles() -> dict[str, dict[str, dict[str, Any]]]:
    return {
        endpoint: {
            str(alias): _clean_profile(profile)
            for alias, profile in (profiles or {}).items()
            if isinstance(profile, dict)
        }
        for endpoint, profiles in _load_doc()["model_profiles"].items()
        if isinstance(profiles, dict)
    }


def resolve_model_profile(endpoint: str, model: str) -> dict[str, Any] | None:
    """What is in force for this endpoint + alias: recorded, else shipped."""
    if not endpoint or not model:
        return None
    try:
        recorded = model_profiles(endpoint).get(model.strip())
    except ConnectionError_:
        recorded = None
    if recorded is not None:
        return recorded
    return shipped_profile(model)


def set_model_profile(
    endpoint: str,
    model: str,
    *,
    context_window: int | None = None,
    thinking: str | None = None,
    no_sampling_params: bool | None = None,
    source: str = "manual",
) -> dict[str, Any]:
    """Record or update one profile. Fields left ``None`` keep their value
    (starting from the shipped default when nothing was recorded yet)."""
    key = _profile_key(endpoint)
    alias = _model_alias(model)
    if source not in PROFILE_SOURCES:
        raise ConnectionError_(f"unknown profile source {source!r}")

    doc = _load_doc()
    per_endpoint = doc["model_profiles"].setdefault(key, {})
    current = per_endpoint.get(alias)
    profile = _clean_profile(current) if isinstance(current, dict) else (
        shipped_profile(alias) or _clean_profile({"source": source})
    )

    if context_window is not None:
        try:
            window = int(context_window)
        except (TypeError, ValueError):
            raise ConnectionError_(f"{context_window!r} is not a token count") from None
        if window < 0 or window > _MAX_WINDOW:
            raise ConnectionError_(f"{context_window!r} is not a plausible context window")
        profile["context_window"] = window
        profile["source"] = source
    if thinking is not None:
        chosen = str(thinking).strip().lower()
        if chosen not in PROFILE_THINKING:
            raise ConnectionError_(
                f"thinking must be one of {', '.join(t or 'blank' for t in PROFILE_THINKING)}"
            )
        profile["thinking"] = chosen
    if no_sampling_params is not None:
        profile["no_sampling_params"] = bool(no_sampling_params)
    # ``source`` is the provenance of the *window* only. Typing a thinking
    # preference on a shipped alias must not turn the shipped 65,536 into
    # "set by you" — a later probe would then refuse to correct it forever.

    per_endpoint[alias] = profile
    _save_doc(doc)
    logger.info("model profile %s @ %s = %s", alias, key, profile)
    return dict(profile)


def remove_model_profile(endpoint: str, model: str) -> bool:
    key = _profile_key(endpoint)
    doc = _load_doc()
    per_endpoint = doc["model_profiles"].get(key)
    if not isinstance(per_endpoint, dict) or model not in per_endpoint:
        return False
    del per_endpoint[model]
    if not per_endpoint:
        del doc["model_profiles"][key]
    _save_doc(doc)
    return True


def record_probed_windows(endpoint: str, windows: dict[str, int]) -> list[str]:
    """Fill ``context_window`` from what the server reported.

    Writes only where nothing was set by hand: an absent profile, a shipped
    default, or an earlier probe. Returns the aliases it changed.
    """
    if not windows:
        return []
    key = _profile_key(endpoint)
    doc = _load_doc()
    per_endpoint = doc["model_profiles"].setdefault(key, {})
    changed: list[str] = []
    for alias, window in windows.items():
        try:
            alias = _model_alias(str(alias))
            window = int(window)
        except (ConnectionError_, TypeError, ValueError):
            continue
        if window <= 0 or window > _MAX_WINDOW:
            continue
        current = per_endpoint.get(alias)
        profile = _clean_profile(current) if isinstance(current, dict) else (
            shipped_profile(alias) or _clean_profile({"source": "probe"})
        )
        if profile["source"] == "manual" and profile["context_window"] > 0:
            continue
        if profile["context_window"] == window and profile["source"] == "probe":
            continue
        profile["context_window"] = window
        profile["source"] = "probe"
        per_endpoint[alias] = profile
        changed.append(alias)
    if changed:
        _save_doc(doc)
        logger.info("probe recorded context windows at %s: %s", key, changed)
    elif not per_endpoint:
        del doc["model_profiles"][key]
    return changed
