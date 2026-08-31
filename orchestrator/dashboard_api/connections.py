"""Connections: what this orchestrator talks to, and whether it can.

Doug, 2026-08-25: *"there is no visable UI for working with the ai
connections weather it be oauth or api, ect..."*

He was right, and the gap was worse than cosmetic. Both local vLLM endpoints
were down at the time — which silently disables sixteen of the nineteen
implementers — and nothing anywhere said so. A graph would simply fail at the
node, run by run, with the reason buried in a subprocess error.

There are exactly two kinds of connection here, and they authenticate in
completely different ways:

* **CLI vendors** (``claude``, ``codex``) hold their own OAuth session in
  their own config directory. We cannot set it, read it, or refresh it — but
  both will *tell* us the state: ``claude auth status`` returns JSON,
  ``codex login status`` a line of text. So this reports, and offers to start
  the vendor's own login in a terminal.
* **HTTP endpoints** (local vLLM, OpenAI, Cerebras) authenticate with a
  bearer token named by a plugin's ``api_key_env``. Those we can set, via
  ``secrets_store``, and probe.

**No value of any secret crosses this module.** Keys are reported as set or
not set, with a length; they are written through ``secrets_store`` and never
read back out. A probe sends the key to the endpoint it belongs to and
nowhere else.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urlparse

from orchestrator import connection_store, secrets_store

logger = logging.getLogger(__name__)

_PROBE_TIMEOUT_S = 6
_CLI_TIMEOUT_S = 20

#: A dummy that exists only so local vLLM has *something* to send. Treating
#: it as a real credential would show a permanent scary "not set" on a
#: connection that needs nothing.
_PLACEHOLDER_KEY_VARS = {"LOCAL_VLLM_DUMMY"}

#: What each CLI vendor is asked, and how to read the answer. Both commands
#: are read-only; neither can log anybody out.
_CLI_VENDORS = (
    {
        "id": "claude",
        "label": "Claude Code CLI",
        "binary": "claude",
        "status_cmd": ["claude", "auth", "status"],
        "login_cmd": ["claude", "auth", "login"],
        "used_by_kinds": ("claude_cli",),
        "docs": "/help/concepts/vendors",
    },
    {
        "id": "github",
        "label": "GitHub CLI",
        "binary": "gh",
        "status_cmd": ["gh", "auth", "status"],
        "login_cmd": ["gh", "auth", "login"],
        # No node runs `gh` directly — it is what git pushes through, and
        # what primitive.github_pr uses to open a pull request.
        "used_by_kinds": ("git_push", "github_pr"),
        "docs": "/help/concepts/repositories",
    },
    {
        "id": "codex",
        "label": "Codex CLI",
        "binary": "codex",
        "status_cmd": ["codex", "login", "status"],
        "login_cmd": ["codex", "login"],
        "used_by_kinds": ("codex_cli",),
        "docs": "/help/concepts/vendors",
    },
)


def _json(status: int, payload: dict) -> tuple[int, dict, bytes]:
    body = json.dumps(payload).encode("utf-8")
    return status, {
        "Content-Type": "application/json",
        "Content-Length": str(len(body)),
    }, body


# ── discovery ────────────────────────────────────────────────────────


def _registry_endpoints() -> dict[str, dict[str, Any]]:
    """Every HTTP endpoint the registry knows, and who uses it.

    Read from ``config_schema`` defaults rather than a hand-kept list, for
    the same reason the plugin reference is generated: a list of endpoints
    maintained by hand is a list that is wrong by next week.
    """
    from orchestrator.agents import _builtin_registry  # noqa: F401
    from orchestrator.agents import _REGISTRY

    found: dict[str, dict[str, Any]] = {}
    for (role, kind), plugin in sorted(_REGISTRY.items()):
        getter = getattr(plugin, "config_schema", None)
        if not callable(getter):
            continue
        try:
            props = (getter() or {}).get("properties") or {}
        except Exception:  # noqa: BLE001 - one bad plugin must not hide the rest
            continue
        endpoint = (props.get("endpoint") or {}).get("default")
        if not endpoint:
            continue
        entry = found.setdefault(str(endpoint), {
            "endpoint": str(endpoint), "key_vars": set(), "used_by": [],
            "models": set(),
        })
        entry["used_by"].append(f"{role}.{kind}")
        key_var = (props.get("api_key_env") or {}).get("default")
        if key_var:
            entry["key_vars"].add(str(key_var))
        # The default model name is what a node will ask this endpoint for,
        # so it is the alias whose context window matters first.
        model_default = (props.get("model") or {}).get("default")
        if model_default:
            entry["models"].add(str(model_default))
    return found


def _graph_usage() -> dict[str, list[str]]:
    """Which projects actually contain a node of each kind.

    "14 plugins could use this" is trivia. "your `multivendor` project uses
    it" is why you should care that it is down.
    """
    from orchestrator.paths import PATHS

    usage: dict[str, list[str]] = {}
    projects_dir = PATHS.projects_dir
    if not projects_dir.is_dir():
        return usage
    for path in sorted(projects_dir.glob("*.graph.json")):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        name = ((raw.get("project") or {}).get("name")) or path.stem
        for node in raw.get("nodes") or []:
            kind = str(node.get("kind") or "")
            if kind:
                usage.setdefault(kind, [])
                if name not in usage[kind]:
                    usage[kind].append(name)
    return usage


def _key_state(key_vars: set[str]) -> dict[str, Any]:
    """Report the credential without ever holding it."""
    real = sorted(v for v in key_vars if v not in _PLACEHOLDER_KEY_VARS)
    placeholders = sorted(v for v in key_vars if v in _PLACEHOLDER_KEY_VARS)
    if not real:
        return {
            "key_var": placeholders[0] if placeholders else None,
            "needs_key": False,
            "set": True,
            "detail": "no credential needed",
        }
    described = [secrets_store.describe(name) for name in real]
    missing = [d["name"] for d in described if not d["set"]]
    return {
        "key_var": real[0],
        "all_key_vars": real,
        "needs_key": True,
        "set": not missing,
        "missing": missing,
        "detail": ", ".join(
            f"{d['name']}: " + (
                f"set, {d['length']} chars"
                + (" (from your shell)" if d["from_environment"] else "")
                if d["set"] else "not set"
            )
            for d in described
        ),
    }


def _cli_status(vendor: dict) -> dict[str, Any]:
    """Ask a CLI whether it is logged in. Read-only, always."""
    binary = shutil.which(vendor["binary"])
    if not binary:
        return {
            "state": "missing",
            "summary": f"{vendor['binary']} is not on PATH",
            "detail": "Install it, or point the node's cli_cmd at a full path.",
        }
    try:
        proc = subprocess.run(
            vendor["status_cmd"], capture_output=True, text=True,
            timeout=_CLI_TIMEOUT_S, check=False, stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"state": "unknown", "summary": f"could not ask: {exc}",
                "detail": " ".join(vendor["status_cmd"])}

    out = (proc.stdout or "").strip()
    err = (proc.stderr or "").strip()
    # Claude answers in JSON; Codex in a sentence. Parse what is offered and
    # never guess past it.
    if out.startswith("{"):
        try:
            data = json.loads(out)
        except ValueError:
            data = {}
        if data.get("loggedIn"):
            bits = [str(data.get("authMethod") or "signed in")]
            if data.get("subscriptionType"):
                bits.append(str(data["subscriptionType"]))
            if data.get("email"):
                bits.append(str(data["email"]))
            return {"state": "ok", "summary": "logged in",
                    "detail": " · ".join(bits)}
        if data:
            return {"state": "logged_out", "summary": "not logged in",
                    "detail": "Run the vendor's login to sign in."}
    # Codex answers on stderr, Claude on stdout. Reading only one of them
    # produced a connection that said "logged in" with nothing beside it.
    said = out or err
    lowered = f"{out}\n{err}".lower()
    if "logged in" in lowered and "not logged in" not in lowered:
        return {"state": "ok", "summary": "logged in", "detail": said[:200]}
    if proc.returncode == 0 and out:
        return {"state": "unknown", "summary": "answered, but not recognisably",
                "detail": out[:200]}
    return {"state": "logged_out", "summary": "not logged in",
            "detail": (err or out or f"exit {proc.returncode}")[:200]}


def list_connections() -> tuple[int, dict, bytes]:
    """GET /api/connections — everything this orchestrator talks to."""
    usage = _graph_usage()
    items: list[dict[str, Any]] = []

    for vendor in _CLI_VENDORS:
        status = _cli_status(vendor)
        projects: list[str] = []
        for kind in vendor["used_by_kinds"]:
            projects += [p for p in usage.get(kind, []) if p not in projects]
        items.append({
            "id": vendor["id"],
            "kind": "cli",
            "label": vendor["label"],
            "target": vendor["binary"],
            "auth": "OAuth, held by the CLI itself",
            "can_login": True,
            "login_hint": " ".join(vendor["login_cmd"]),
            "used_by": list(vendor["used_by_kinds"]),
            "projects": projects,
            "docs": vendor["docs"],
            **status,
        })

    discovered = _registry_endpoints()
    # A connection Doug added is the same shape as a discovered one, so it
    # merges into the same list rather than living in a second table. Where
    # both name the same endpoint, the added one contributes its key
    # variable — that is the point of adding it.
    for added in connection_store.list_connections():
        endpoint = added.get("endpoint") or ""
        if not endpoint:
            continue
        entry = discovered.setdefault(endpoint, {
            "endpoint": endpoint, "key_vars": set(), "used_by": [],
            "models": set(),
        })
        if added.get("api_key_env"):
            entry["key_vars"].add(str(added["api_key_env"]))
        entry["added"] = added

    for endpoint, entry in sorted(discovered.items()):
        kinds = [u.split(".", 1)[1] for u in entry["used_by"]]
        projects: list[str] = []
        for kind in kinds:
            projects += [p for p in usage.get(kind, []) if p not in projects]
        key = _key_state(entry["key_vars"])
        host = urlparse(endpoint).netloc or endpoint
        added = entry.get("added")
        items.append({
            "id": endpoint,
            "kind": "http",
            "added_by_you": bool(added),
            "connection_id": (added or {}).get("id"),
            "model": (added or {}).get("model") or "",
            "label": (added or {}).get("label") or _endpoint_label(endpoint),
            "target": endpoint,
            "auth": (f"bearer token from ${key['key_var']}"
                     if key["needs_key"] else "none (local)"),
            "can_login": False,
            "used_by": sorted(kinds),
            "projects": projects,
            "docs": "/help/concepts/vendors",
            "key": key,
            # The context window per model alias, which the token budget in
            # agents/local_llm reads before every local call.
            "model_profiles": _profiles_for(
                endpoint,
                set(entry.get("models") or ())
                | ({(added or {}).get("model")} if (added or {}).get("model") else set()),
            ),
            # Untested rather than ok: reachability is not knowable without
            # asking, and a green dot nobody earned is a lie.
            "state": "untested",
            "summary": "not tested yet",
            "detail": (
                f"{len(kinds)} plugin(s) point at {host}" if kinds
                else f"added by you · {host} · no node points here yet"
            ),
        })

    return _json(200, {
        "connections": items,
        "secrets": secrets_store.store_status(),
        "providers": list(connection_store.PROVIDERS),
        "store": str(connection_store.store_path()),
    })


def _endpoint_label(endpoint: str) -> str:
    host = (urlparse(endpoint).hostname or "").lower()
    port = urlparse(endpoint).port
    if host in ("127.0.0.1", "localhost", "::1"):
        return f"Local model server :{port}" if port else "Local model server"
    if "openai" in host:
        return "OpenAI"
    if "cerebras" in host:
        return "Cerebras"
    if "anthropic" in host:
        return "Anthropic API"
    return host or endpoint


# ── testing ──────────────────────────────────────────────────────────


def _models_url(endpoint: str) -> str:
    """The cheapest thing an OpenAI-compatible server will answer.

    ``/v1/models`` is a listing: it costs nothing, spends no tokens, and a
    401 from it is exactly the same 401 a real call would give. Probing with
    a completion would bill Doug for finding out whether a key works.
    """
    base = endpoint.split("/chat/completions", 1)[0]
    return base.rstrip("/") + "/models" if base.endswith("/v1") else base.rstrip("/") + "/v1/models"


def test_connection(connection_id: str) -> tuple[int, dict, bytes]:
    """POST /api/connections/test — ask, and report exactly what came back."""
    for vendor in _CLI_VENDORS:
        if vendor["id"] == connection_id:
            status = _cli_status(vendor)
            return _json(200, {"id": connection_id, "tested": True, **status})

    endpoints = _registry_endpoints()
    entry = endpoints.get(connection_id)
    if entry is None:
        # An added connection has no plugin pointing at it yet — testing it
        # before wiring a node is the whole reason to add it first.
        added = next((c for c in connection_store.list_connections()
                      if c.get("endpoint") == connection_id), None)
        if added is None:
            return _json(404, {"error": f"no such connection: {connection_id!r}"})
        entry = {
            "endpoint": connection_id,
            "key_vars": {added["api_key_env"]} if added.get("api_key_env") else set(),
            "used_by": [],
        }

    key_state = _key_state(entry["key_vars"])
    url = _models_url(connection_id)
    request = urllib.request.Request(url, method="GET")
    if key_state["needs_key"]:
        token = os.environ.get(key_state["key_var"])
        if not token:
            return _json(200, {
                "id": connection_id, "tested": True, "state": "no_key",
                "summary": f"${key_state['key_var']} is not set",
                "detail": "Set the key below, then test again.",
            })
        # The token goes to the endpoint that owns it, and nowhere else.
        request.add_header("Authorization", f"Bearer {token}")

    try:
        with urllib.request.urlopen(request, timeout=_PROBE_TIMEOUT_S) as response:
            payload = response.read(20_000).decode("utf-8", "replace")
        models = _model_names(payload)
        # vLLM reports max_model_len beside each model id. When it does, the
        # window is recorded as the model profile — unless somebody typed
        # one by hand, which the probe never overwrites. llama-swap serves
        # its own list and may say nothing; then the table stays as it was.
        windows = _model_windows(payload)
        try:
            updated = connection_store.record_probed_windows(connection_id, windows)
        except (connection_store.ConnectionError_, OSError) as exc:
            logger.warning("could not record probed windows: %s", exc)
            updated = []
        named = [
            f"{m} ({_fmt_window(windows[m])})" if m in windows else m
            for m in models[:4]
        ]
        return _json(200, {
            "id": connection_id, "tested": True, "state": "ok",
            "summary": "reachable, credentials accepted",
            "detail": (f"serving {', '.join(named)}"
                       + (f" (+{len(models) - 4} more)" if len(models) > 4 else "")
                       ) if models else f"HTTP 200 from {url}",
            "models": models,
            "windows": windows,
            "profiles_updated": updated,
            "model_profiles": _profiles_for(connection_id, set(entry.get("models") or ())),
        })
    except urllib.error.HTTPError as exc:
        # A refusal is information: 401 is a bad key, 404 is a server that
        # does not speak this API. Saying which saves a debugging session.
        hints = {
            401: "the key was rejected", 403: "the key lacks permission",
            404: "reachable, but no /v1/models — is this an OpenAI-compatible server?",
            429: "rate limited — the connection itself is fine",
        }
        return _json(200, {
            "id": connection_id, "tested": True,
            "state": "auth_failed" if exc.code in (401, 403) else "error",
            "summary": f"HTTP {exc.code}",
            "detail": hints.get(exc.code, exc.reason or "")[:300],
        })
    except urllib.error.URLError as exc:
        return _json(200, {
            "id": connection_id, "tested": True, "state": "unreachable",
            "summary": "nothing answered",
            "detail": f"{exc.reason} — is the server running at {url}?",
        })
    except (OSError, ValueError) as exc:
        return _json(200, {
            "id": connection_id, "tested": True, "state": "error",
            "summary": type(exc).__name__, "detail": str(exc)[:300],
        })


def _model_names(payload: str) -> list[str]:
    try:
        data = json.loads(payload)
    except ValueError:
        return []
    entries = data.get("data") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        return []
    return [str(e.get("id")) for e in entries
            if isinstance(e, dict) and e.get("id")][:20]


def _model_windows(payload: str) -> dict[str, int]:
    """``id → max_model_len`` for every model the listing sizes.

    vLLM's ``/v1/models`` carries ``max_model_len``; OpenAI's and
    llama-swap's do not. Absent is absent — nothing is guessed here.
    """
    try:
        data = json.loads(payload)
    except ValueError:
        return {}
    entries = data.get("data") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        return {}
    windows: dict[str, int] = {}
    for e in entries[:50]:
        if not isinstance(e, dict) or not e.get("id"):
            continue
        raw = e.get("max_model_len")
        try:
            window = int(raw) if raw is not None else 0
        except (TypeError, ValueError):
            continue
        if window > 0:
            windows[str(e["id"])] = window
    return windows


def _fmt_window(tokens: int) -> str:
    return f"{tokens // 1024}K ctx" if tokens >= 1024 else f"{tokens} ctx"


def _profiles_for(endpoint: str, default_models: set[str]) -> dict[str, dict[str, Any]]:
    """The model table for one connection row.

    Everything recorded for the endpoint, plus a row for each model name a
    plugin defaults to — filled from the shipped table when there is one,
    otherwise blank with ``source: none`` so the gap is visible.
    """
    try:
        stored = connection_store.model_profiles(endpoint)
    except connection_store.ConnectionError_:
        stored = {}
    # ``stored`` says whether there is a row to forget; ``source`` says who
    # set the window. They differ for a shipped alias whose thinking was
    # typed by hand.
    rows = {alias: {**profile, "stored": True} for alias, profile in stored.items()}
    for alias in sorted(a for a in default_models if a):
        if alias in rows:
            continue
        shipped = connection_store.shipped_profile(alias)
        rows[alias] = {**shipped, "stored": False} if shipped else {
            "context_window": 0, "thinking": "",
            "no_sampling_params": False, "source": "none", "stored": False,
        }
    return dict(sorted(rows.items()))


def set_model_profile(body: dict) -> tuple[int, dict, bytes]:
    """POST /api/connections/models — record a model's context window and
    quirks for one endpoint. Body ``{"endpoint", "model", "context_window"?,
    "thinking"?, "no_sampling_params"?}``; a field left out keeps its value.
    """
    body = body or {}
    endpoint = str(body.get("endpoint") or "").strip()
    model = str(body.get("model") or "").strip()
    window = body.get("context_window")
    if isinstance(window, str):
        window = window.strip().replace(",", "").replace("_", "") or None
    thinking = body.get("thinking")
    no_sampling = body.get("no_sampling_params")
    try:
        profile = connection_store.set_model_profile(
            endpoint, model,
            context_window=window if window not in (None, "") else None,
            thinking=str(thinking) if thinking is not None else None,
            no_sampling_params=bool(no_sampling) if no_sampling is not None else None,
        )
    except connection_store.ConnectionError_ as exc:
        return _json(400, {"error": str(exc)})
    except OSError as exc:
        return _json(500, {"error": f"could not write the connection store: {exc}"})
    window_note = (
        f"{profile['context_window']:,} tokens" if profile["context_window"]
        else "window unknown — the token budget stays off for it"
    )
    return _json(200, {
        "ok": True,
        "profile": profile,
        "model_profiles": _profiles_for(endpoint, set()),
        "next": f"Saved. {model}: {window_note}. Applies to the next run — no restart.",
    })


def remove_model_profile(body: dict) -> tuple[int, dict, bytes]:
    """POST /api/connections/models/remove — forget one recorded profile.
    A shipped default, if there is one for the alias, shows again."""
    body = body or {}
    endpoint = str(body.get("endpoint") or "").strip()
    model = str(body.get("model") or "").strip()
    try:
        removed = connection_store.remove_model_profile(endpoint, model)
    except connection_store.ConnectionError_ as exc:
        return _json(400, {"error": str(exc)})
    except OSError as exc:
        return _json(500, {"error": f"could not write the connection store: {exc}"})
    if not removed:
        return _json(404, {"error": f"nothing recorded for {model!r} at {endpoint}"})
    return _json(200, {
        "ok": True,
        "model_profiles": _profiles_for(endpoint, set()),
        "next": f"Forgot {model}. A shipped default, if any, applies again.",
    })


# ── credentials ──────────────────────────────────────────────────────


def save_secret(body: dict) -> tuple[int, dict, bytes]:
    """POST /api/connections/secret — store one key.

    The value is written and immediately applied to this process. It is
    never echoed back, not even masked: a masked key is still a key with
    fewer characters guessed.
    """
    name = str((body or {}).get("name") or "").strip()
    value = str((body or {}).get("value") or "")
    try:
        secrets_store.set_secret(name, value)
    except secrets_store.SecretsError as exc:
        return _json(400, {"error": str(exc)})
    except OSError as exc:
        return _json(500, {"error": f"could not write the secrets file: {exc}"})
    return _json(200, {
        "ok": True,
        "key": secrets_store.describe(name),
        "secrets": secrets_store.store_status(),
        "next": "Applied now — no restart needed. Test the connection to confirm.",
    })


def clear_secret(body: dict) -> tuple[int, dict, bytes]:
    """POST /api/connections/secret/clear — forget one key."""
    name = str((body or {}).get("name") or "").strip()
    # Asked BEFORE clearing: clearing removes the variable from this process,
    # which is also the evidence that the shell had exported it. Ask after,
    # and a key that will silently reappear on the next restart reports as
    # simply gone.
    try:
        was_exported = secrets_store.describe(name)["from_environment"]
    except Exception:  # noqa: BLE001 - a bad name is reported by clear itself
        was_exported = False
    try:
        existed = secrets_store.clear_secret(name)
    except secrets_store.SecretsError as exc:
        return _json(400, {"error": str(exc)})
    except OSError as exc:
        return _json(500, {"error": f"could not write the secrets file: {exc}"})
    return _json(200, {
        "ok": True,
        "was_stored": existed,
        "key": secrets_store.describe(name),
        "secrets": secrets_store.store_status(),
        "next": (
            f"{name} was also exported in the shell that started the "
            f"dashboard, so it will come back on restart."
            if was_exported else f"{name} is gone."
        ),
    })


def add_connection(body: dict) -> tuple[int, dict, bytes]:
    """POST /api/connections/add — record a provider, and store its key.

    The key is optional here: a local server needs none, and a paid one can
    be pasted later against the row. When given, it goes straight to
    ``secrets_store`` and is not echoed back.
    """
    body = body or {}
    try:
        entry = connection_store.add_connection(
            label=str(body.get("label") or ""),
            base_url=str(body.get("base_url") or ""),
            api_key_env=str(body.get("api_key_env") or ""),
            model=str(body.get("model") or ""),
        )
    except connection_store.ConnectionError_ as exc:
        return _json(400, {"error": str(exc)})
    except OSError as exc:
        return _json(500, {"error": f"could not write the connection store: {exc}"})

    key_value = str(body.get("key") or "")
    key_note = ""
    if key_value and entry["api_key_env"]:
        try:
            secrets_store.set_secret(entry["api_key_env"], key_value)
            key_note = f" {entry['api_key_env']} stored."
        except secrets_store.SecretsError as exc:
            # The connection is real even if the key was malformed; say so
            # rather than rolling back something the user asked for.
            key_note = f" The key was not stored: {exc}"
        except OSError as exc:
            key_note = f" The key was not stored: {exc}"

    return _json(200, {
        "ok": True,
        "connection": entry,
        "next": (
            f"Added. Press Test to check it.{key_note} "
            f"It now appears in every node's endpoint dropdown."
        ),
    })


def remove_connection(body: dict) -> tuple[int, dict, bytes]:
    """POST /api/connections/remove — forget one you added.

    The stored key is left alone on purpose: removing a row should not
    silently revoke a credential another node may still be using.
    """
    identifier = str((body or {}).get("id") or "").strip()
    try:
        removed = connection_store.remove_connection(identifier)
    except OSError as exc:
        return _json(500, {"error": f"could not write the connection store: {exc}"})
    if not removed:
        return _json(404, {"error": f"no connection called {identifier!r}"})
    return _json(200, {
        "ok": True,
        "next": "Removed. Any key it used is still stored — clear it separately.",
    })


# ── vendor login ─────────────────────────────────────────────────────

#: Terminal emulators worth trying, in order. ``x-terminal-emulator`` is the
#: Debian alternatives entry and respects the user's own choice.
_TERMINALS = (
    ("x-terminal-emulator", ["-e"]),
    ("gnome-terminal", ["--"]),
    ("konsole", ["-e"]),
    ("xfce4-terminal", ["-x"]),
    ("kitty", []),
    ("alacritty", ["-e"]),
    ("xterm", ["-e"]),
)


def start_login(body: dict) -> tuple[int, dict, bytes]:
    """POST /api/connections/login — start a vendor's own login flow.

    The flow is interactive and finishes in a browser, so this can only
    *start* it: the CLI is launched in a real terminal where it can prompt.
    If no terminal can be found we hand back the exact command rather than
    pretending something happened.
    """
    vendor_id = str((body or {}).get("id") or "").strip()
    vendor = next((v for v in _CLI_VENDORS if v["id"] == vendor_id), None)
    if vendor is None:
        return _json(404, {"error": f"no such vendor: {vendor_id!r}"})
    command = " ".join(vendor["login_cmd"])

    if not shutil.which(vendor["binary"]):
        return _json(400, {
            "error": f"{vendor['binary']} is not on PATH",
            "command": command,
        })
    if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        return _json(200, {
            "ok": False, "command": command,
            "detail": "No display, so no terminal can be opened. Run this yourself:",
        })

    for binary, args in _TERMINALS:
        path = shutil.which(binary)
        if not path:
            continue
        try:
            subprocess.Popen(
                [path, *args, *vendor["login_cmd"]],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            logger.warning("could not launch %s: %s", binary, exc)
            continue
        logger.info("started %s in %s", command, binary)
        return _json(200, {
            "ok": True, "terminal": binary, "command": command,
            "detail": (
                f"Opened {binary}. Finish signing in there, then press Test."
            ),
        })

    return _json(200, {
        "ok": False, "command": command,
        "detail": "No terminal emulator found. Run this in your own terminal:",
    })
