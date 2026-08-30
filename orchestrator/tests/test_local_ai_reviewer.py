"""Tests for local-LLM reviewer helper primitives."""
from __future__ import annotations

import json
import socket
import urllib.error
from unittest.mock import Mock

import pytest

from orchestrator import local_ai_reviewer
from orchestrator.local_ai_reviewer import (
    _build_messages,
    _call_local_llm,
    _extract_json,
    _load_config,
)


def test_load_config_returns_empty_dict_when_file_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(local_ai_reviewer, "_CONFIG_PATH", tmp_path / "missing.json")

    assert _load_config() == {}


def test_load_config_reads_json_file(tmp_path, monkeypatch):
    config_path = tmp_path / "reviewer.json"
    config_path.write_text(
        json.dumps({"local_ai_prompt": "Prefer small, reviewable patches."}),
        encoding="utf-8",
    )
    monkeypatch.setattr(local_ai_reviewer, "_CONFIG_PATH", config_path)

    assert _load_config() == {
        "local_ai_prompt": "Prefer small, reviewable patches.",
    }


def test_load_config_invalid_json_logs_warning_and_returns_empty(
    tmp_path,
    monkeypatch,
    caplog,
):
    config_path = tmp_path / "reviewer.json"
    config_path.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(local_ai_reviewer, "_CONFIG_PATH", config_path)

    with caplog.at_level("WARNING", logger="orchestrator.local_ai_reviewer"):
        assert _load_config() == {}

    assert "reviewer config load failed" in caplog.text


def test_build_messages_with_no_inputs_uses_empty_context_placeholder():
    messages = _build_messages("")

    assert [m["role"] for m in messages] == ["system", "user"]
    assert "code-review decision engine" in messages[0]["content"]
    assert "PROJECT REVIEW PROTOCOL" not in messages[0]["content"]
    assert messages[1]["content"] == "(no scanner or test output supplied)"


def test_build_messages_includes_protocol_scanner_findings_and_test_output():
    messages = _build_messages(
        "Require tests for behavior changes.",
        test_output={
            "cmd": "pytest",
            "rc": 1,
            "stdout_tail": "failed assertion",
            "stderr_tail": "",
            "ignored": "not included",
        },
        silent_failure_scan={"ok": False, "risk": "swallowed exception"},
        adversarial_scan={
            "findings": [
                {
                    "severity": "high",
                    "file": "orchestrator/foo.py",
                    "line": 12,
                    "issue": "missing timeout",
                },
            ],
            "scanner_error": "partial scan",
        },
    )

    system, user = messages
    assert "--- PROJECT REVIEW PROTOCOL ---" in system["content"]
    assert "Require tests for behavior changes." in system["content"]
    assert "--- SCANNER FINDINGS ---" in user["content"]
    assert "[high] orchestrator/foo.py:12" in user["content"]
    assert "scanner_error: partial scan" in user["content"]
    assert "--- TEST OUTPUT ---" in user["content"]
    assert "cmd: pytest" in user["content"]
    assert "ignored" not in user["content"]
    assert "--- SILENT FAILURE SCAN ---" in user["content"]


def test_build_messages_limits_scanner_findings_to_fifty():
    findings = [
        {"severity": "low", "file": f"f{i}.py", "line": i, "issue": "issue"}
        for i in range(55)
    ]

    user = _build_messages("", adversarial_scan={"findings": findings})[1]["content"]

    assert "f49.py" in user
    assert "f50.py" not in user


class FakeResponse:
    def __init__(self, body: dict):
        self.body = json.dumps(body).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def read(self) -> bytes:
        return self.body


def test_call_local_llm_posts_chat_payload_and_returns_content(monkeypatch):
    captured: dict[str, object] = {}

    def fake_urlopen(req, timeout):
        captured["request"] = req
        captured["timeout"] = timeout
        return FakeResponse({
            "choices": [{"message": {"content": '{"verdict":"accept"}'}}],
        })

    monkeypatch.setattr(local_ai_reviewer.urllib.request, "urlopen", fake_urlopen)

    content = _call_local_llm(
        [{"role": "user", "content": "review this"}],
        endpoint="http://127.0.0.1:11440/v1/chat/completions",
        model="gemma",
        timeout_s=7,
    )

    req = captured["request"]
    assert content == '{"verdict":"accept"}'
    assert captured["timeout"] == 7
    assert req.full_url == "http://127.0.0.1:11440/v1/chat/completions"
    assert req.get_method() == "POST"
    assert req.headers["Content-type"] == "application/json"
    payload = json.loads(req.data.decode("utf-8"))
    assert payload["model"] == "gemma"
    assert payload["temperature"] == 0.1
    assert payload["max_tokens"] == 2000
    assert payload["messages"] == [{"role": "user", "content": "review this"}]


def test_call_local_llm_propagates_http_error(monkeypatch):
    error = urllib.error.HTTPError(
        url="http://local",
        code=500,
        msg="server error",
        hdrs=None,
        fp=None,
    )
    monkeypatch.setattr(
        local_ai_reviewer.urllib.request,
        "urlopen",
        Mock(side_effect=error),
    )

    with pytest.raises(urllib.error.HTTPError) as exc:
        _call_local_llm([], "http://local", "gemma", 1)

    assert exc.value.code == 500


def test_call_local_llm_propagates_timeout(monkeypatch):
    monkeypatch.setattr(
        local_ai_reviewer.urllib.request,
        "urlopen",
        Mock(side_effect=socket.timeout("timed out")),
    )

    with pytest.raises(socket.timeout):
        _call_local_llm([], "http://local", "gemma", 1)


def test_extract_json_accepts_well_formed_object():
    assert _extract_json('{"verdict": "accept", "reason": "ok"}') == {
        "verdict": "accept",
        "reason": "ok",
    }


def test_extract_json_accepts_fenced_json():
    assert _extract_json(
        '```json\n{"verdict": "redo", "redo_scope": "fix tests"}\n```',
    ) == {"verdict": "redo", "redo_scope": "fix tests"}


def test_extract_json_accepts_first_embedded_object_with_nested_values():
    assert _extract_json(
        'Here is the result: {"verdict": "blocked", "meta": {"count": 2}} trailing',
    ) == {"verdict": "blocked", "meta": {"count": 2}}


def test_extract_json_raises_for_malformed_or_missing_json():
    with pytest.raises(ValueError, match="no JSON object found"):
        _extract_json("no object here")

    with pytest.raises(json.JSONDecodeError):
        _extract_json("```json\n{broken}\n```")
