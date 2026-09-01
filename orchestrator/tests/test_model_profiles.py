"""Model profiles: the context window each alias runs at, per endpoint.

Doug, 2026-08-31: *"is there a way to have these as settings in
ai-pitlane?"* — after the research brief on small context windows showed
the local implementer reserving 16,000 output tokens on a 32K lane.

A window is a fact about the *server*, so it is stored beside the
connection that names the server, not in a graph. Three writers, in order
of authority: the page (``manual``), the Test probe (``probe``, from
``max_model_len`` in ``/v1/models``) and the shipped table for the aliases
the reference machine serves (``shipped``). The probe never overwrites what
somebody typed.

Everything here is offline: the network is stubbed and the store is a
temporary directory.
"""
from __future__ import annotations

import json
import urllib.error

import pytest

from orchestrator import connection_store
from orchestrator.dashboard_api import connections, connections_html

LOCAL = "http://127.0.0.1:11440/v1/chat/completions"


@pytest.fixture(autouse=True)
def isolated_store(tmp_path, monkeypatch):
    monkeypatch.setenv("AI_PITLANE_CONFIG_DIR", str(tmp_path / "config"))
    for name in ("OPENAI_API_KEY", "CEREBRAS_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def _payload(result) -> dict:
    return json.loads(result[2].decode())


class _Response:
    def __init__(self, body: str):
        self._body = body.encode()

    def read(self, _n: int = -1) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


def _stub_urlopen(monkeypatch, result):
    def fake(request, timeout=None):
        if isinstance(result, Exception):
            raise result
        fake.seen = request
        return _Response(result)
    monkeypatch.setattr(connections.urllib.request, "urlopen", fake)
    return fake


# ── the store ───────────────────────────────────────────────────────


def test_shipped_defaults_cover_the_reference_machine_and_nothing_else():
    qwen = connection_store.shipped_profile("qwen3.8-27b")
    assert qwen == {"context_window": 65536, "thinking": "off",
                    "no_sampling_params": False, "source": "shipped"}
    # measured 2026-08-31 (llm-stack run 20260831-215123-sampling-check): vLLM 0.28.0 accepts
    # temperature/top_p/presence_penalty/seed/min_p for DiffusionGemma — the earlier "rejected" note did not reproduce
    assert connection_store.shipped_profile("diffusiongemma-26b")["no_sampling_params"] is False
    assert connection_store.shipped_profile("gpt-5-mini") is None


def test_a_recorded_profile_is_manual_and_beats_the_shipped_one():
    saved = connection_store.set_model_profile(LOCAL, "qwen3.8-27b", context_window=49152)
    assert saved["context_window"] == 49152 and saved["source"] == "manual"
    assert connection_store.resolve_model_profile(LOCAL, "qwen3.8-27b") == saved
    # a different endpoint still sees the shipped number
    assert connection_store.resolve_model_profile(
        "http://127.0.0.1:8000/v1/chat/completions", "qwen3.8-27b")["source"] == "shipped"


def test_a_field_left_out_keeps_its_value_starting_from_the_shipped_row():
    connection_store.set_model_profile(LOCAL, "dgemma", thinking="low")
    prof = connection_store.model_profiles(LOCAL)["dgemma"]
    assert prof["context_window"] == 32768          # from the shipped row
    assert prof["no_sampling_params"] is False       # from the shipped row (measured accepted, 2026-08-31)
    assert prof["thinking"] == "low"
    # ``source`` is the window's provenance, and nobody typed a window.
    assert prof["source"] == "shipped"


def test_typing_a_preference_does_not_freeze_a_shipped_window_against_the_probe():
    """Audit finding, 2026-08-31: promoting the whole row to ``manual`` on
    any edit meant a later probe could never correct a shipped guess."""
    connection_store.set_model_profile(LOCAL, "qwen3.8-27b", thinking="low")
    assert connection_store.record_probed_windows(LOCAL, {"qwen3.8-27b": 49152}) == ["qwen3.8-27b"]
    prof = connection_store.model_profiles(LOCAL)["qwen3.8-27b"]
    assert prof == {"context_window": 49152, "thinking": "low",
                    "no_sampling_params": False, "source": "probe"}
    # ...whereas a window that WAS typed stays put
    connection_store.set_model_profile(LOCAL, "qwen3.8-27b", context_window=40960)
    assert connection_store.record_probed_windows(LOCAL, {"qwen3.8-27b": 65536}) == []
    assert connection_store.model_profiles(LOCAL)["qwen3.8-27b"]["context_window"] == 40960


def test_the_listing_says_which_rows_can_be_forgotten():
    connection_store.set_model_profile(LOCAL, "gemma-4-26b-a4b", thinking="low")
    profiles = _local_row()["model_profiles"]
    assert profiles["gemma-4-26b-a4b"]["stored"] is True
    assert profiles["gemma-4-26b-a4b"]["source"] == "shipped"
    connection_store.remove_model_profile(LOCAL, "gemma-4-26b-a4b")
    assert _local_row()["model_profiles"]["gemma-4-26b-a4b"]["stored"] is False


@pytest.mark.parametrize("kwargs,fragment", [
    ({"thinking": "sometimes"}, "thinking must be one of"),
    ({"context_window": -1}, "not a plausible context window"),
    ({"context_window": "lots"}, "not a token count"),
])
def test_a_bad_value_is_refused_with_a_reason(kwargs, fragment):
    with pytest.raises(connection_store.ConnectionError_) as excinfo:
        connection_store.set_model_profile(LOCAL, "m", **kwargs)
    assert fragment in str(excinfo.value)


def test_an_empty_alias_or_endpoint_is_refused():
    with pytest.raises(connection_store.ConnectionError_):
        connection_store.set_model_profile(LOCAL, "   ", context_window=1)
    with pytest.raises(connection_store.ConnectionError_):
        connection_store.set_model_profile("", "m", context_window=1)


def test_removing_a_profile_lets_the_shipped_default_show_again():
    connection_store.set_model_profile(LOCAL, "ornith", context_window=16384)
    assert connection_store.remove_model_profile(LOCAL, "ornith") is True
    assert connection_store.remove_model_profile(LOCAL, "ornith") is False
    assert connection_store.resolve_model_profile(LOCAL, "ornith")["context_window"] == 32768


def test_profiles_and_connections_share_the_file_without_clobbering_each_other():
    connection_store.add_connection(label="Groq", base_url="https://api.groq.com/openai/v1",
                                    api_key_env="GROQ_API_KEY")
    connection_store.set_model_profile(LOCAL, "m", context_window=4096)
    connection_store.add_connection(label="Local", base_url="http://127.0.0.1:9000/v1")
    labels = [c["label"] for c in connection_store.list_connections()]
    assert labels == ["Groq", "Local"]
    assert connection_store.model_profiles(LOCAL)["m"]["context_window"] == 4096
    doc = json.loads(connection_store.store_path().read_text())
    assert set(doc) == {"connections", "model_profiles"}


def test_the_old_bare_list_store_still_loads_and_is_upgraded_in_place():
    path = connection_store.store_path()
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps([{"id": "old", "label": "Old", "base_url": "http://x/v1",
                                 "endpoint": "http://x/v1/chat/completions",
                                 "api_key_env": "", "model": ""}]))
    assert [c["id"] for c in connection_store.list_connections()] == ["old"]
    connection_store.set_model_profile("http://x/v1", "m", context_window=2048)
    assert [c["id"] for c in connection_store.list_connections()] == ["old"]
    assert connection_store.model_profiles("http://x/v1/chat/completions")["m"]["context_window"] == 2048


def test_a_probe_fills_gaps_and_never_overwrites_a_hand_typed_window():
    connection_store.set_model_profile(LOCAL, "typed", context_window=4096)
    changed = connection_store.record_probed_windows(
        LOCAL, {"typed": 65536, "qwen3.8-27b": 49152, "fresh": 8192, "bad": 0})
    assert changed == ["qwen3.8-27b", "fresh"]
    rows = connection_store.model_profiles(LOCAL)
    assert rows["typed"]["context_window"] == 4096 and rows["typed"]["source"] == "manual"
    assert rows["qwen3.8-27b"] == {"context_window": 49152, "thinking": "off",
                                   "no_sampling_params": False, "source": "probe"}
    assert rows["fresh"]["source"] == "probe"
    assert "bad" not in rows
    # a second identical probe changes nothing; a different one updates
    assert connection_store.record_probed_windows(LOCAL, {"fresh": 8192}) == []
    assert connection_store.record_probed_windows(LOCAL, {"fresh": 16384}) == ["fresh"]


# ── the API ─────────────────────────────────────────────────────────


def _local_row() -> dict:
    rows = _payload(connections.list_connections())["connections"]
    return next(c for c in rows if c["id"] == LOCAL)


def test_the_local_endpoint_lists_the_plugins_default_model_with_its_shipped_window():
    """``gemma-4-26b-a4b`` is what the local implementers ask for by default,
    so it is the alias whose window matters first — and it ships."""
    row = _local_row()
    profiles = row["model_profiles"]
    assert profiles["gemma-4-26b-a4b"]["context_window"] == 65536
    assert profiles["gemma-4-26b-a4b"]["source"] == "shipped"


def test_an_alias_nobody_knows_shows_as_unknown_rather_than_guessed(monkeypatch):
    connection_store.add_connection(label="Box", base_url="http://127.0.0.1:9001/v1",
                                    model="mystery-7b")
    rows = _payload(connections.list_connections())["connections"]
    box = next(c for c in rows if c["id"] == "http://127.0.0.1:9001/v1/chat/completions")
    assert box["model_profiles"]["mystery-7b"] == {
        "context_window": 0, "thinking": "", "no_sampling_params": False,
        "source": "none", "stored": False,
    }


def test_the_probe_records_max_model_len_and_says_so(monkeypatch):
    _stub_urlopen(monkeypatch, json.dumps({"data": [
        {"id": "qwen3.8-27b", "max_model_len": 65536},
        {"id": "ornith-1.5-35b", "max_model_len": 32768},
        {"id": "nameless"},
    ]}))
    result = _payload(connections.test_connection(LOCAL))
    assert result["state"] == "ok"
    assert result["windows"] == {"qwen3.8-27b": 65536, "ornith-1.5-35b": 32768}
    assert set(result["profiles_updated"]) == {"qwen3.8-27b", "ornith-1.5-35b"}
    assert "qwen3.8-27b (64K ctx)" in result["detail"]
    assert result["model_profiles"]["ornith-1.5-35b"]["source"] == "probe"
    assert connection_store.model_profiles(LOCAL)["qwen3.8-27b"]["source"] == "probe"


def test_the_probe_leaves_a_typed_window_alone(monkeypatch):
    connection_store.set_model_profile(LOCAL, "qwen3.8-27b", context_window=49152)
    _stub_urlopen(monkeypatch, json.dumps({"data": [
        {"id": "qwen3.8-27b", "max_model_len": 65536},
    ]}))
    result = _payload(connections.test_connection(LOCAL))
    assert result["profiles_updated"] == []
    assert connection_store.model_profiles(LOCAL)["qwen3.8-27b"]["context_window"] == 49152


def test_a_listing_without_sizes_records_nothing(monkeypatch):
    """llama-swap serves its own model list; OpenAI's has no sizes either."""
    _stub_urlopen(monkeypatch, json.dumps({"data": [{"id": "qwen3.8-27b"}]}))
    result = _payload(connections.test_connection(LOCAL))
    assert result["windows"] == {} and result["profiles_updated"] == []
    assert connection_store.model_profiles(LOCAL) == {}


def test_an_unreachable_server_still_reports_as_before(monkeypatch):
    _stub_urlopen(monkeypatch, urllib.error.URLError("[Errno 111] Connection refused"))
    assert _payload(connections.test_connection(LOCAL))["state"] == "unreachable"


def test_saving_a_profile_through_the_api_round_trips():
    result = _payload(connections.set_model_profile({
        "endpoint": LOCAL, "model": "ornith-1.5-35b",
        "context_window": "32,768", "thinking": "off", "no_sampling_params": False,
    }))
    assert result["ok"] and result["profile"]["context_window"] == 32768
    assert "32,768 tokens" in result["next"]
    assert result["model_profiles"]["ornith-1.5-35b"]["source"] == "manual"


def test_a_bad_profile_through_the_api_is_a_400_with_the_reason():
    result = connections.set_model_profile({"endpoint": LOCAL, "model": "m",
                                            "thinking": "maybe"})
    assert result[0] == 400 and "thinking must be one of" in _payload(result)["error"]


def test_a_window_of_zero_is_allowed_and_says_the_budget_is_off():
    result = _payload(connections.set_model_profile({
        "endpoint": LOCAL, "model": "m", "context_window": 0,
    }))
    assert result["ok"] and "budget stays off" in result["next"]


def test_forgetting_a_profile_through_the_api():
    connection_store.set_model_profile(LOCAL, "m", context_window=1024)
    gone = connections.remove_model_profile({"endpoint": LOCAL, "model": "m"})
    assert gone[0] == 200 and "m" not in _payload(gone)["model_profiles"]
    again = connections.remove_model_profile({"endpoint": LOCAL, "model": "m"})
    assert again[0] == 404


# ── the page ────────────────────────────────────────────────────────


def test_the_page_draws_the_model_table_and_posts_to_the_documented_routes():
    html = connections_html.render_connections_page()[2].decode()
    assert "Model profiles" in html
    assert "/api/connections/models" in html
    assert "/api/connections/models/remove" in html
    assert "never overwrites what you typed" in html
