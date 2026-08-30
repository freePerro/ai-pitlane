"""PO-16 — frontend plugin pack tests (mocked)."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import MagicMock

from orchestrator.agents.plugins import (  # noqa: F401
    implementer_vue_specialist,
    scanner_eslint,
    scanner_vue_check,
)
from orchestrator.agents import _REGISTRY, resolve
from orchestrator.agents.plugins.scanner_eslint import ESLintScanner
from orchestrator.agents.plugins.scanner_vue_check import VueCheckScanner
from orchestrator.agents.plugins.implementer_vue_specialist import (
    VueSpecialistImplementer,
)
from orchestrator.agents.protocols import ScanScope


def test_frontend_pack_registered():
    assert ("scanner", "eslint") in _REGISTRY
    assert ("scanner", "vue_check") in _REGISTRY
    assert ("implementer", "vue_specialist") in _REGISTRY


def test_frontend_pack_resolves():
    assert isinstance(resolve("scanner", "eslint"), ESLintScanner)
    assert isinstance(resolve("scanner", "vue_check"), VueCheckScanner)
    assert isinstance(
        resolve("implementer", "vue_specialist"), VueSpecialistImplementer,
    )


def test_eslint_parses_json(tmp_path: Path, monkeypatch):
    src = tmp_path / "app.ts"
    src.write_text("x", encoding="utf-8")
    payload = json.dumps([{
        "filePath": "/abs/app.ts",
        "messages": [
            {"severity": 2, "message": "unused var",
             "line": 3, "ruleId": "no-unused-vars"},
            {"severity": 1, "message": "prefer const",
             "line": 7, "ruleId": "prefer-const"},
        ],
    }])
    monkeypatch.setattr(subprocess, "run",
        lambda *a, **kw: MagicMock(stdout=payload, stderr=""))
    report = ESLintScanner().scan(ScanScope(files=[src]))
    assert report.scanner_error is None
    by_cat = {f.category: f for f in report.findings}
    assert by_cat["no-unused-vars"].severity == "medium"
    assert by_cat["prefer-const"].severity == "low"


def test_eslint_skips_non_js(tmp_path: Path, monkeypatch):
    src = tmp_path / "nope.py"
    src.write_text("pass", encoding="utf-8")
    monkeypatch.setattr(subprocess, "run",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not run")))
    report = ESLintScanner().scan(ScanScope(files=[src]))
    assert report.findings == []


def test_eslint_bad_json_sets_scanner_error(tmp_path: Path, monkeypatch):
    src = tmp_path / "app.ts"
    src.write_text("x", encoding="utf-8")
    monkeypatch.setattr(subprocess, "run",
        lambda *a, **kw: MagicMock(stdout="not json", stderr=""))
    report = ESLintScanner().scan(ScanScope(files=[src]))
    assert "JSON parse failed" in (report.scanner_error or "")


def test_vue_check_parses_diagnostics(tmp_path: Path, monkeypatch):
    # Create the cwd so scanner doesn't bail with 'does not exist'
    import orchestrator.agents.plugins.scanner_vue_check as vc
    fake_cwd = tmp_path / "fe"
    fake_cwd.mkdir()
    monkeypatch.setattr(vc, "_REPO_ROOT", tmp_path)
    stdout = (
        "src/App.vue(10,5): error TS2322: Type 'string' is not assignable.\n"
        "ignored line\n"
        "components/Foo.vue(3,1): error TS2345: Argument mismatch.\n"
    )
    monkeypatch.setattr(subprocess, "run",
        lambda *a, **kw: MagicMock(stdout=stdout, stderr=""))
    report = VueCheckScanner(cwd="fe").scan(
        ScanScope(directory=Path("fe")),
    )
    assert report.scanner_error is None
    assert len(report.findings) == 2
    assert report.findings[0].category == "TS2322"
    assert report.findings[0].severity == "high"
    assert report.findings[1].category == "TS2345"


def test_vue_check_missing_cwd_sets_error(tmp_path: Path, monkeypatch):
    import orchestrator.agents.plugins.scanner_vue_check as vc
    monkeypatch.setattr(vc, "_REPO_ROOT", tmp_path)
    report = VueCheckScanner(cwd="nowhere").scan(ScanScope(glob="**/*.vue"))
    assert "does not exist" in (report.scanner_error or "")


def test_vue_specialist_dispatch_with_api_key(monkeypatch):
    impl = VueSpecialistImplementer(endpoint="https://x/vue", model="gpt-test")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")

    class FakeResp:
        def raise_for_status(self): pass
        def json(self): return {"choices": [{"message": {"content": "VUE DIRECTIONS"}}]}

    captured: dict = {}
    def fake_post(url, json, headers, timeout):
        captured["headers"] = headers
        captured["body"] = json
        return FakeResp()
    monkeypatch.setattr(
        "orchestrator.agents.plugins.implementer_vue_specialist.requests.post",
        fake_post,
    )
    out = impl._dispatch("build a component")
    assert out == "VUE DIRECTIONS"
    assert captured["headers"]["Authorization"] == "Bearer sk-test"
    assert captured["body"]["model"] == "gpt-test"


def test_vue_specialist_run_handles_missing_task(tmp_path: Path):
    result = VueSpecialistImplementer().run(tmp_path / "nope.md", {})
    assert result.success is False
    assert "not found" in (result.error or "")
