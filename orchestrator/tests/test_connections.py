"""Connections: what we talk to, whether it answers, and where keys live.

Doug, 2026-08-25: *"there is no visable UI for working with the ai
connections weather it be oauth or api, ect..."*

The gap was not cosmetic. Both local vLLM endpoints were refusing connections
at the time — which silently disables sixteen of the nineteen implementers —
and nothing said so. A graph would fail at the node, run after run, with the
reason buried in a subprocess error.

Two properties matter more than the rest, and most of this file is about
them:

1. **No secret ever comes back out.** A key is written through
   ``secrets_store`` and reported as set-or-not with a length. No handler
   returns a value, so nothing above them can leak one into a browser, a log
   or a screenshot.
2. **Nothing is green until it answered.** A connection starts ``untested``,
   not ``ok``. A dot nobody earned is worse than no dot.

Every test here is offline: the network is stubbed, and so is anything that
would spawn a terminal.
"""
from __future__ import annotations

import json
import os
import stat
import urllib.error
from pathlib import Path

import pytest

from orchestrator import secrets_store
from orchestrator.dashboard_api import connections


SECRET = "sk-not-a-real-key-8b41c0ffee"


@pytest.fixture(autouse=True)
def isolated_store(tmp_path, monkeypatch):
    """Never touch the real store. Every test gets its own config home.

    AI_PITLANE_CONFIG_DIR, not XDG_CONFIG_HOME: `gh` keeps its GitHub
    credentials under $XDG_CONFIG_HOME/gh, so moving XDG to isolate our
    files also blinds gh — which showed up as a logged-in account being
    reported as logged out.
    """
    monkeypatch.setenv("AI_PITLANE_CONFIG_DIR", str(tmp_path / "config"))
    for name in ("PROBE_API_KEY", "OPENAI_API_KEY", "CEREBRAS_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def _payload(result) -> dict:
    return json.loads(result[2].decode())


# ── the store ───────────────────────────────────────────────────────


def test_a_stored_key_is_not_readable_by_anyone_else():
    secrets_store.set_secret("PROBE_API_KEY", SECRET)
    path = secrets_store.secrets_path()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_the_store_lives_outside_the_repository():
    """No .gitignore rule should ever stand between a key and a commit."""
    from orchestrator.paths import PATHS

    assert PATHS.workspace_root not in secrets_store.secrets_path().parents


def test_a_stored_key_is_applied_to_this_process_immediately():
    """Otherwise the panel would work only after a restart, which is exactly
    the friction it exists to remove."""
    secrets_store.set_secret("PROBE_API_KEY", SECRET)
    assert os.environ["PROBE_API_KEY"] == SECRET


def test_describe_reports_a_key_without_revealing_it():
    secrets_store.set_secret("PROBE_API_KEY", SECRET)
    described = secrets_store.describe("PROBE_API_KEY")
    assert described["set"] is True
    assert described["length"] == len(SECRET)
    assert SECRET not in json.dumps(described)


def test_a_shell_export_is_distinguished_from_a_stored_key(monkeypatch):
    """They behave differently on clear, so the panel has to tell them apart."""
    monkeypatch.setenv("PROBE_API_KEY", "from-the-shell")
    described = secrets_store.describe("PROBE_API_KEY")
    assert described["from_environment"] is True and described["stored_here"] is False


def test_a_shell_export_wins_over_a_stored_one_by_default(monkeypatch):
    secrets_store.set_secret("PROBE_API_KEY", SECRET)
    monkeypatch.setenv("PROBE_API_KEY", "exported")
    secrets_store.load_into_environ()
    assert os.environ["PROBE_API_KEY"] == "exported"


def test_loading_applies_stored_keys_to_the_environment(monkeypatch):
    secrets_store.set_secret("PROBE_API_KEY", SECRET)
    monkeypatch.delenv("PROBE_API_KEY", raising=False)
    assert secrets_store.load_into_environ() == ["PROBE_API_KEY"]
    assert os.environ["PROBE_API_KEY"] == SECRET


@pytest.mark.parametrize("name", [
    "lower_case", "HAS SPACE", "A=B", "9LEADING", "", "WITH\nNEWLINE",
])
def test_a_name_that_could_forge_a_line_is_refused(name):
    """The file is line-based. A name carrying '=' or a newline could write a
    second entry — a forged credential."""
    with pytest.raises(secrets_store.SecretsError):
        secrets_store.set_secret(name, "value")


@pytest.mark.parametrize("value", ["", "   ", "line\nother=x", "carriage\rreturn"])
def test_a_value_the_format_cannot_hold_is_refused(value):
    with pytest.raises(secrets_store.SecretsError):
        secrets_store.set_secret("PROBE_API_KEY", value)


def test_clearing_forgets_it_here_and_in_the_process():
    secrets_store.set_secret("PROBE_API_KEY", SECRET)
    assert secrets_store.clear_secret("PROBE_API_KEY") is True
    assert "PROBE_API_KEY" not in os.environ
    assert secrets_store.describe("PROBE_API_KEY")["set"] is False


def test_clearing_something_that_was_never_stored_is_not_an_error():
    assert secrets_store.clear_secret("PROBE_API_KEY") is False


def test_two_keys_coexist_and_a_rewrite_keeps_the_other():
    secrets_store.set_secret("PROBE_API_KEY", SECRET)
    secrets_store.set_secret("OTHER_API_KEY", "second")
    secrets_store.set_secret("PROBE_API_KEY", "rewritten")
    assert secrets_store.store_status()["count"] == 2
    assert os.environ["OTHER_API_KEY"] == "second"


def test_an_insecure_store_is_reported_as_insecure():
    """Saying "mode 644, fix it" beats a green tick over a readable key."""
    secrets_store.set_secret("PROBE_API_KEY", SECRET)
    os.chmod(secrets_store.secrets_path(), 0o644)
    assert secrets_store.store_status()["secure"] is False


def test_a_corrupt_store_does_not_take_the_page_down():
    path = secrets_store.secrets_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("this is not: a pairs file\n\x00\n")
    assert secrets_store.load_into_environ() == []
    assert secrets_store.store_status()["exists"] is True


# ── discovery ───────────────────────────────────────────────────────


def test_both_cli_vendors_are_listed():
    ids = {c["id"] for c in _payload(connections.list_connections())["connections"]}
    assert {"claude", "codex"} <= ids


def test_endpoints_come_from_the_registry_not_a_hand_kept_list():
    """A list of endpoints maintained by hand is wrong by next week."""
    from orchestrator.agents import _builtin_registry  # noqa: F401
    from orchestrator.agents import _REGISTRY

    expected = set()
    for (_role, _kind), plugin in _REGISTRY.items():
        getter = getattr(plugin, "config_schema", None)
        if not callable(getter):
            continue
        endpoint = ((getter() or {}).get("properties") or {}).get("endpoint", {})
        if isinstance(endpoint, dict) and endpoint.get("default"):
            expected.add(str(endpoint["default"]))

    listed = {c["id"] for c in _payload(connections.list_connections())["connections"]}
    assert expected <= listed, f"missing: {expected - listed}"


def test_nothing_is_green_before_it_has_answered():
    """A dot nobody earned is a lie. HTTP connections start untested."""
    http = [c for c in _payload(connections.list_connections())["connections"]
            if c["kind"] == "http"]
    assert http and all(c["state"] == "untested" for c in http)


def test_a_local_endpoint_is_not_shown_as_missing_a_credential():
    """LOCAL_VLLM_DUMMY is a placeholder so vLLM has something to send.
    Treating it as a real key would show a permanent scary warning on a
    connection that needs nothing."""
    local = [c for c in _payload(connections.list_connections())["connections"]
             if c["kind"] == "http" and "127.0.0.1" in c["id"]]
    assert local
    assert all(c["key"]["needs_key"] is False for c in local)


def test_a_paid_endpoint_names_the_variable_that_would_fix_it():
    remote = [c for c in _payload(connections.list_connections())["connections"]
              if c["kind"] == "http" and "openai" in c["id"]]
    assert remote and remote[0]["key"]["needs_key"] is True
    assert remote[0]["key"]["key_var"] == "OPENAI_API_KEY"


def test_each_connection_says_which_projects_depend_on_it():
    """"14 plugins could use this" is trivia. "your multivendor project uses
    it" is why a red dot matters."""
    listed = _payload(connections.list_connections())["connections"]
    claude = next(c for c in listed if c["id"] == "claude")
    assert claude["projects"], "no project was linked to the claude_cli node"


# ── probing ─────────────────────────────────────────────────────────


class _Response:
    def __init__(self, payload: str):
        self._payload = payload.encode()

    def read(self, _n=None):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _stub_urlopen(monkeypatch, result):
    def fake(request, timeout=None):
        if isinstance(result, Exception):
            raise result
        fake.seen = request
        return _Response(result)
    monkeypatch.setattr(connections.urllib.request, "urlopen", fake)
    return fake


def test_a_reachable_endpoint_reports_what_it_serves(monkeypatch):
    _stub_urlopen(monkeypatch, json.dumps({"data": [{"id": "gpt-5-mini"}]}))
    monkeypatch.setenv("OPENAI_API_KEY", SECRET)
    result = _payload(connections.test_connection(
        "https://api.openai.com/v1/chat/completions"))
    assert result["state"] == "ok" and "gpt-5-mini" in result["detail"]


def test_a_refused_connection_says_what_to_start(monkeypatch):
    _stub_urlopen(monkeypatch, urllib.error.URLError("[Errno 111] Connection refused"))
    result = _payload(connections.test_connection(
        "http://127.0.0.1:11440/v1/chat/completions"))
    assert result["state"] == "unreachable"
    assert "/v1/models" in result["detail"]


@pytest.mark.parametrize("code,expected", [
    (401, "auth_failed"), (403, "auth_failed"), (404, "error"), (429, "error"),
])
def test_an_http_refusal_is_classified_not_lumped_together(
    monkeypatch, code, expected
):
    """401 is a bad key and 404 is the wrong kind of server. Saying which
    saves a debugging session."""
    _stub_urlopen(monkeypatch, urllib.error.HTTPError(
        "u", code, "why", {}, None))
    monkeypatch.setenv("OPENAI_API_KEY", SECRET)
    result = _payload(connections.test_connection(
        "https://api.openai.com/v1/chat/completions"))
    assert result["state"] == expected


def test_testing_without_a_key_does_not_call_the_network(monkeypatch):
    """No point spending a round trip to be told what we already know."""
    def explode(*a, **k):
        raise AssertionError("the network was called with no key set")
    monkeypatch.setattr(connections.urllib.request, "urlopen", explode)
    result = _payload(connections.test_connection(
        "https://api.openai.com/v1/chat/completions"))
    assert result["state"] == "no_key" and "OPENAI_API_KEY" in result["summary"]


def test_the_probe_asks_for_a_model_list_not_a_completion(monkeypatch):
    """Probing with a completion would bill Doug for finding out whether a
    key works."""
    seen = _stub_urlopen(monkeypatch, json.dumps({"data": []}))
    monkeypatch.setenv("OPENAI_API_KEY", SECRET)
    connections.test_connection("https://api.openai.com/v1/chat/completions")
    assert seen.seen.full_url.endswith("/v1/models")
    assert seen.seen.get_method() == "GET"


def test_the_key_is_sent_only_to_the_endpoint_that_owns_it(monkeypatch):
    seen = _stub_urlopen(monkeypatch, json.dumps({"data": []}))
    monkeypatch.setenv("OPENAI_API_KEY", SECRET)
    connections.test_connection("https://api.openai.com/v1/chat/completions")
    assert seen.seen.get_header("Authorization") == f"Bearer {SECRET}"
    assert "api.openai.com" in seen.seen.full_url


def test_an_unknown_connection_is_a_404_not_a_crash():
    status, _headers, _body = connections.test_connection("nope://whatever")
    assert status == 404


# ── the API never leaks a value ─────────────────────────────────────


def test_no_response_anywhere_contains_the_key(monkeypatch):
    """The headline property. If this ever fails, a key is one screenshot
    away from being public."""
    monkeypatch.setenv("OPENAI_API_KEY", SECRET)
    secrets_store.set_secret("PROBE_API_KEY", SECRET)
    _stub_urlopen(monkeypatch, json.dumps({"data": [{"id": "m"}]}))

    responses = [
        connections.list_connections(),
        connections.test_connection("https://api.openai.com/v1/chat/completions"),
        connections.save_secret({"name": "PROBE_API_KEY", "value": SECRET}),
        connections.clear_secret({"name": "PROBE_API_KEY"}),
    ]
    for status, _headers, body in responses:
        assert SECRET not in body.decode(), "a secret value reached a response"


def test_saving_a_key_reports_only_its_shape():
    result = _payload(connections.save_secret(
        {"name": "PROBE_API_KEY", "value": SECRET}))
    assert result["ok"] and result["key"]["length"] == len(SECRET)
    assert SECRET not in json.dumps(result)


def test_saving_a_bad_name_is_a_400_with_a_reason():
    status, _headers, body = connections.save_secret(
        {"name": "lower case", "value": SECRET})
    assert status == 400 and "valid environment variable name" in _payload(
        (status, _headers, body))["error"]


def test_clearing_warns_when_the_shell_will_bring_it_back(monkeypatch):
    """Clearing a stored key that is *also* exported looks like it did
    nothing. Say why instead."""
    monkeypatch.setenv("PROBE_API_KEY", "exported")
    result = _payload(connections.clear_secret({"name": "PROBE_API_KEY"}))
    assert "will come back on restart" in result["next"]


# ── vendor login ────────────────────────────────────────────────────


def test_login_for_an_unknown_vendor_is_a_404():
    status, _headers, _body = connections.start_login({"id": "netscape"})
    assert status == 404


def test_login_without_a_display_spawns_nothing(monkeypatch):
    """It cannot open a terminal, so it must not pretend it did — and must
    not try.

    The first version of this test only checked the reply, and was proved
    unable to fail: deleting the display check left it green, because
    `shutil.which` was stubbed to resolve every binary and something was
    launched anyway. Asserting that nothing is spawned is the actual claim.
    """
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr(connections.shutil, "which", lambda _b: f"/usr/bin/{_b}")

    def explode(*args, **kwargs):
        raise AssertionError(f"a process was launched with no display: {args}")

    monkeypatch.setattr(connections.subprocess, "Popen", explode)
    result = _payload(connections.start_login({"id": "claude"}))
    assert result["ok"] is False and result["command"] == "claude auth login"
    assert "Run this yourself" in result["detail"]


def test_login_with_no_terminal_emulator_hands_back_the_command(monkeypatch):
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(connections.shutil, "which",
                        lambda b: "/usr/bin/claude" if b == "claude" else None)
    result = _payload(connections.start_login({"id": "claude"}))
    assert result["ok"] is False and "claude auth login" in result["command"]


def test_login_launches_the_vendors_own_command(monkeypatch):
    """We never handle the credential — the vendor's CLI does, in a terminal
    where it can prompt."""
    launched = {}

    def fake_popen(argv, **kwargs):
        launched["argv"] = argv
        return object()

    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(connections.shutil, "which", lambda b: f"/usr/bin/{b}")
    monkeypatch.setattr(connections.subprocess, "Popen", fake_popen)
    result = _payload(connections.start_login({"id": "codex"}))
    assert result["ok"] is True
    assert launched["argv"][-2:] == ["codex", "login"]


def test_a_missing_cli_is_reported_rather_than_launched(monkeypatch):
    monkeypatch.setattr(connections.shutil, "which", lambda _b: None)
    status, _headers, body = connections.start_login({"id": "claude"})
    assert status == 400 and "not on PATH" in _payload((status, _headers, body))["error"]


# ── the page ────────────────────────────────────────────────────────


def test_the_page_renders_and_has_a_way_back():
    from orchestrator.dashboard_api import connections_html

    status, headers, body = connections_html.render_connections_page()
    text = body.decode()
    assert status == 200 and headers["Content-Type"].startswith("text/html")
    assert 'href="/"' in text and "test-all" in text


def test_every_key_field_on_the_page_is_masked():
    """Not even a masked key is displayed — but what the user types has to
    be masked while they type it."""
    import re

    from orchestrator.dashboard_api import connections_html

    text = connections_html.render_connections_page()[2].decode()
    key_inputs = re.findall(r"el\('input',\s*\{([^}]*?)\}", text, re.S)
    masked = [f for f in key_inputs if "'add-key'" in f or "paste ${conn" in f]
    assert masked, "no key input found — has the form changed shape?"
    for field in masked:
        assert "type:'password'" in field.replace(" ", ""), field[:120]


def test_the_page_never_reads_a_key_out_of_a_response():
    """The API does not return values (proved separately); this is the other
    half — the page has no code that would render one if it did.

    Written as a search for *reads*, not a bare substring: an earlier version
    tripped over `key.value = ''`, which is the line that CLEARS the field
    after sending.
    """
    from orchestrator.dashboard_api import connections_html

    text = connections_html.render_connections_page()[2].decode()
    for leak in ("conn.key.value", "data.key.value", "data.value",
                 ".value = data", ".value = conn", "value: conn.key"):
        assert leak not in text, f"the page reads a key back: {leak}"


def test_a_typed_key_is_cleared_from_the_form_after_sending():
    """A key left sitting in a form is a key on screen for the next person
    at this machine."""
    from orchestrator.dashboard_api import connections_html

    text = connections_html.render_connections_page()[2].decode()
    # Two places accept a key: the field under an existing connection, and
    # the one in the add form. Both must blank it once it has been sent.
    assert "input.value = ''" in text, "the per-connection field is not cleared"
    assert "key.value = ''" in text, "the add form's key field is not cleared"


def test_the_graph_page_links_to_connections():
    """A feature nobody can find does not exist."""
    from orchestrator.paths import PATHS

    template = (PATHS.package_root / "dashboard_api" / "templates"
                / "graph_viewer.html")
    assert 'href="/connections"' in template.read_text()


# ── connections you add yourself ────────────────────────────────────
#
# Doug, 2026-08-25: "Now we need a way to add new connections to different
# ai's from the connections". Until this the page could only show what
# plugins hardcoded — four endpoints, because four were written into
# config_schema defaults.


from orchestrator import connection_store  # noqa: E402


def test_an_added_connection_is_the_same_shape_as_a_discovered_one():
    """Why nothing downstream needed changing: the probe, the key handling
    and a node's `endpoint` config all take this exact string."""
    entry = connection_store.add_connection(
        label="Groq", base_url="https://api.groq.com/openai/v1",
        api_key_env="GROQ_API_KEY")
    assert entry["endpoint"] == "https://api.groq.com/openai/v1/chat/completions"


def test_the_base_url_is_what_you_paste_not_the_full_path():
    """A base URL is what a provider's docs give you. Making the user append
    /chat/completions is a paper cut with a wrong answer."""
    entry = connection_store.add_connection(
        label="A", base_url="https://api.example.com/v1/")
    assert entry["endpoint"].endswith("/v1/chat/completions")


def test_pasting_the_full_path_anyway_is_not_doubled_up():
    entry = connection_store.add_connection(
        label="B", base_url="https://api.example.com/v1/chat/completions")
    assert entry["endpoint"].count("/chat/completions") == 1


@pytest.mark.parametrize("bad", [
    "", "   ", "api.example.com", "ftp://api.example.com/v1",
    "file:///etc/passwd", "javascript:alert(1)",
])
def test_a_url_that_is_not_http_is_refused(bad):
    with pytest.raises(connection_store.ConnectionError_):
        connection_store.add_connection(label="X", base_url=bad)


def test_a_connection_needs_a_name():
    with pytest.raises(connection_store.ConnectionError_):
        connection_store.add_connection(label="  ", base_url="https://a.example/v1")


def test_a_bad_key_variable_name_is_refused():
    with pytest.raises(connection_store.ConnectionError_):
        connection_store.add_connection(
            label="X", base_url="https://a.example/v1", api_key_env="not a name")


def test_the_same_endpoint_cannot_be_added_twice():
    connection_store.add_connection(label="One", base_url="https://a.example/v1")
    with pytest.raises(connection_store.ConnectionError_):
        connection_store.add_connection(label="Two", base_url="https://a.example/v1")


def test_two_connections_with_the_same_name_get_distinct_ids():
    a = connection_store.add_connection(label="Local", base_url="http://127.0.0.1:1/v1")
    b = connection_store.add_connection(label="Local", base_url="http://127.0.0.1:2/v1")
    assert a["id"] != b["id"]


def test_no_key_value_is_ever_written_to_the_connection_store():
    """The store holds a label, a URL and the NAME of a variable. The value
    belongs in secrets_store, which is the one file with the mode for it."""
    connections.add_connection({
        "label": "Groq", "base_url": "https://api.groq.com/openai/v1",
        "api_key_env": "GROQ_API_KEY", "key": SECRET,
    })
    assert SECRET not in connection_store.store_path().read_text()
    assert secrets_store.describe("GROQ_API_KEY")["set"] is True


def test_adding_with_a_key_stores_it_and_says_so():
    result = _payload(connections.add_connection({
        "label": "Groq", "base_url": "https://api.groq.com/openai/v1",
        "api_key_env": "GROQ_API_KEY", "key": SECRET,
    }))
    assert result["ok"] and "GROQ_API_KEY stored" in result["next"]
    assert SECRET not in json.dumps(result)


def test_a_malformed_key_does_not_lose_the_connection():
    """The connection is real even if the key was mistyped. Rolling it back
    would throw away something the user asked for."""
    result = _payload(connections.add_connection({
        "label": "Groq", "base_url": "https://api.groq.com/openai/v1",
        "api_key_env": "GROQ_API_KEY", "key": "has\na newline",
    }))
    assert result["ok"] is True
    assert "not stored" in result["next"]
    assert connection_store.list_connections()


def test_an_added_connection_appears_in_the_listing():
    connections.add_connection({
        "label": "Groq", "base_url": "https://api.groq.com/openai/v1",
        "api_key_env": "GROQ_API_KEY"})
    listed = _payload(connections.list_connections())["connections"]
    mine = [c for c in listed if c.get("added_by_you")]
    assert len(mine) == 1
    assert mine[0]["label"] == "Groq" and mine[0]["state"] == "untested"
    assert mine[0]["key"]["key_var"] == "GROQ_API_KEY"


def test_an_added_connection_can_be_tested_before_any_node_uses_it(monkeypatch):
    """Testing it first is the whole reason to add it before wiring a node."""
    connection_store.add_connection(
        label="Groq", base_url="https://api.groq.com/openai/v1",
        api_key_env="GROQ_API_KEY")
    monkeypatch.setenv("GROQ_API_KEY", SECRET)
    _stub_urlopen(monkeypatch, json.dumps({"data": [{"id": "llama-3.3-70b"}]}))
    result = _payload(connections.test_connection(
        "https://api.groq.com/openai/v1/chat/completions"))
    assert result["state"] == "ok" and "llama-3.3-70b" in result["detail"]


def test_removing_a_connection_keeps_its_key():
    """Removing a row must not silently revoke a credential another node may
    still be using."""
    connections.add_connection({
        "label": "Groq", "base_url": "https://api.groq.com/openai/v1",
        "api_key_env": "GROQ_API_KEY", "key": SECRET})
    identifier = connection_store.list_connections()[0]["id"]
    assert _payload(connections.remove_connection({"id": identifier}))["ok"]
    assert connection_store.list_connections() == []
    assert secrets_store.describe("GROQ_API_KEY")["set"] is True


def test_removing_something_that_is_not_there_is_a_404():
    status, _headers, _body = connections.remove_connection({"id": "ghost"})
    assert status == 404


def test_a_corrupt_connection_store_does_not_take_the_page_down():
    path = connection_store.store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{ not json")
    assert connection_store.list_connections() == []
    assert _payload(connections.list_connections())["connections"]


# ── the provider catalogue ──────────────────────────────────────────


def test_every_provider_has_a_usable_base_url():
    """These were verified against each provider's own API. A wrong base URL
    makes the picker worse than no picker — it looks right and fails."""
    for provider in connection_store.PROVIDERS:
        assert provider["base_url"].startswith("http")
        assert provider["base_url"].rstrip("/").endswith("/v1") or "/v1/" in provider["base_url"]
        assert provider["label"] and provider["id"]


def test_a_provider_names_the_conventional_variable_or_none():
    for provider in connection_store.PROVIDERS:
        name = provider["api_key_env"]
        assert name == "" or name.isupper()


def test_local_providers_ask_for_no_key():
    """Requiring a key for Ollama would be a permanent false alarm."""
    for provider in connection_store.PROVIDERS:
        if "127.0.0.1" in provider["base_url"]:
            assert provider["api_key_env"] == ""


def test_the_catalogue_reaches_the_page():
    payload = _payload(connections.list_connections())
    assert len(payload["providers"]) == len(connection_store.PROVIDERS)


# ── an added connection has to be usable ────────────────────────────


def test_an_added_connection_is_offered_on_every_endpoint_field():
    """The difference between a feature and a form: recording a provider is
    useless if you must then paste its URL into every node by hand."""
    from orchestrator.agents import _builtin_registry  # noqa: F401
    from orchestrator.dashboard_api import node_edit

    connection_store.add_connection(
        label="Groq", base_url="https://api.groq.com/openai/v1",
        api_key_env="GROQ_API_KEY", model="llama-3.3-70b-versatile")
    plugins = json.loads(node_edit.list_plugins()[2])["plugins"]

    offering = [
        p for p in plugins
        if any("Groq" in preset.get("label", "")
               for preset in ((p["config_schema"].get("properties") or {})
                              .get("endpoint", {}) or {}).get("x-presets", []))
    ]
    with_endpoint = [p for p in plugins
                     if "endpoint" in (p["config_schema"].get("properties") or {})]
    assert offering and len(offering) == len(with_endpoint)


def test_the_default_model_is_offered_too():
    """Picking the right endpoint and still guessing the model string is
    half a feature."""
    from orchestrator.agents import _builtin_registry  # noqa: F401
    from orchestrator.dashboard_api import node_edit

    connection_store.add_connection(
        label="Groq", base_url="https://api.groq.com/openai/v1",
        model="llama-3.3-70b-versatile")
    plugins = json.loads(node_edit.list_plugins()[2])["plugins"]
    scanner = next(p for p in plugins if p["kind"] == "adversarial_two_pass")
    presets = (scanner["config_schema"]["properties"]["model"] or {}).get("x-presets", [])
    assert any(p["value"] == "llama-3.3-70b-versatile" for p in presets)


def test_a_plugin_with_no_endpoint_field_is_left_alone():
    from orchestrator.agents import _builtin_registry  # noqa: F401
    from orchestrator.dashboard_api import node_edit

    connection_store.add_connection(label="Groq",
                                    base_url="https://api.groq.com/openai/v1")
    plugins = json.loads(node_edit.list_plugins()[2])["plugins"]
    without = [p for p in plugins
               if "endpoint" not in (p["config_schema"].get("properties") or {})]
    assert without
    assert "Groq" not in json.dumps([p["config_schema"] for p in without])


def test_presets_fill_a_field_without_restricting_it():
    """x-presets, not enum: a hand-typed URL for something nobody
    anticipated still has to work."""
    from orchestrator.agents import _builtin_registry  # noqa: F401
    from orchestrator.dashboard_api import node_edit

    connection_store.add_connection(label="Groq",
                                    base_url="https://api.groq.com/openai/v1")
    plugins = json.loads(node_edit.list_plugins()[2])["plugins"]
    scanner = next(p for p in plugins if p["kind"] == "adversarial_two_pass")
    assert "enum" not in scanner["config_schema"]["properties"]["endpoint"]
