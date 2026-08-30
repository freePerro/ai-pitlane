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


def _load_raw() -> list[dict[str, Any]]:
    try:
        data = json.loads(store_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        logger.warning("connection store unreadable, ignoring it: %s", exc)
        return []
    entries = data.get("connections") if isinstance(data, dict) else data
    return [e for e in entries if isinstance(e, dict)] if isinstance(entries, list) else []


def _save_raw(entries: list[dict[str, Any]]) -> None:
    path = store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps({"connections": entries}, indent=2) + "\n", encoding="utf-8"
    )
    tmp.replace(path)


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
