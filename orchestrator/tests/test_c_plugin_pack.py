"""PO-15 — C-language plugin pack tests.

Three plugins:
  scanner.clang_tidy, scanner.cppcheck, implementer.c_specialist

All external calls (subprocess, requests) are mocked — these tests
don't require clang-tidy / cppcheck / network to be installed.
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import MagicMock

# Side-effect imports register the plugins into _REGISTRY.
from orchestrator.agents.plugins import (  # noqa: F401
    implementer_c_specialist,
    scanner_clang_tidy,
    scanner_cppcheck,
)
from orchestrator.agents import _REGISTRY, resolve
from orchestrator.agents.plugins.scanner_clang_tidy import (
    ClangTidyScanner,
)
from orchestrator.agents.plugins.scanner_cppcheck import (
    CppcheckScanner,
)
from orchestrator.agents.plugins.implementer_c_specialist import (
    CSpecialistImplementer,
)
from orchestrator.agents.protocols import ScanScope


# ── registry resolution ──────────────────────────────────────────────


def test_all_three_pack_plugins_registered():
    assert ("scanner", "clang_tidy") in _REGISTRY
    assert ("scanner", "cppcheck") in _REGISTRY
    assert ("implementer", "c_specialist") in _REGISTRY


def test_pack_resolve_via_public_api():
    assert isinstance(resolve("scanner", "clang_tidy"), ClangTidyScanner)
    assert isinstance(resolve("scanner", "cppcheck"), CppcheckScanner)
    assert isinstance(
        resolve("implementer", "c_specialist"), CSpecialistImplementer,
    )


# ── config_schema shape ──────────────────────────────────────────────


def test_clang_tidy_config_schema_has_binary_path():
    schema = ClangTidyScanner.config_schema()
    assert schema["type"] == "object"
    assert "binary_path" in schema["properties"]
    assert schema["additionalProperties"] is False


def test_cppcheck_config_schema_has_enable():
    schema = CppcheckScanner.config_schema()
    assert "enable" in schema["properties"]


def test_c_specialist_schema_has_endpoint_and_api_key_env():
    schema = CSpecialistImplementer.config_schema()
    props = schema["properties"]
    assert "endpoint" in props
    assert "api_key_env" in props
    assert "model" in props


# ── clang_tidy scan behavior ──────────────────────────────────────────


def test_clang_tidy_parses_diagnostics(tmp_path: Path, monkeypatch):
    src = tmp_path / "foo.c"
    src.write_text("int main(){return 0;}\n", encoding="utf-8")

    fake_stdout = (
        "/abs/foo.c:3:12: warning: use of magic number [readability-magic-numbers]\n"
        "/abs/foo.c:5:1: error: implicit function declaration [clang-diagnostic-implicit]\n"
        "ignored line without colon pattern\n"
    )
    fake = MagicMock(stdout=fake_stdout, stderr="")
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **kw: fake,
    )

    scanner = ClangTidyScanner()
    report = scanner.scan(ScanScope(files=[src]))
    assert report.scanner_error is None
    assert len(report.findings) == 2
    assert report.findings[0].severity == "medium"   # warning
    assert report.findings[0].category == "readability-magic-numbers"
    assert report.findings[1].severity == "high"     # error
    assert report.findings[1].line == "5"


def test_clang_tidy_skips_non_c_files(tmp_path: Path, monkeypatch):
    py = tmp_path / "nope.py"
    py.write_text("print()", encoding="utf-8")
    monkeypatch.setattr(subprocess, "run",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not run")))
    scanner = ClangTidyScanner()
    report = scanner.scan(ScanScope(files=[py]))
    assert report.findings == []


def test_clang_tidy_binary_missing_sets_scanner_error(tmp_path: Path, monkeypatch):
    src = tmp_path / "foo.c"
    src.write_text("int main(){return 0;}\n", encoding="utf-8")
    monkeypatch.setattr(subprocess, "run",
        lambda *a, **kw: (_ for _ in ()).throw(FileNotFoundError()))
    scanner = ClangTidyScanner(binary_path="no-such-tool")
    report = scanner.scan(ScanScope(files=[src]))
    assert "binary not found" in (report.scanner_error or "")


# ── cppcheck scan behavior ────────────────────────────────────────────


def test_cppcheck_parses_xml(tmp_path: Path, monkeypatch):
    src = tmp_path / "foo.c"
    src.write_text("int main(){return 0;}\n", encoding="utf-8")
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<results version="2">\n'
        '  <errors>\n'
        '    <error id="memleak" severity="error" msg="memory leak">\n'
        '      <location file="/abs/foo.c" line="42"/>\n'
        '    </error>\n'
        '    <error id="unusedVariable" severity="style" msg="x unused">\n'
        '      <location file="/abs/foo.c" line="7"/>\n'
        '    </error>\n'
        '  </errors>\n'
        '</results>'
    )
    monkeypatch.setattr(subprocess, "run",
        lambda *a, **kw: MagicMock(stdout="", stderr=xml))
    report = CppcheckScanner().scan(ScanScope(files=[src]))
    assert report.scanner_error is None
    assert len(report.findings) == 2
    by_cat = {f.category: f for f in report.findings}
    assert by_cat["memleak"].severity == "high"
    assert by_cat["unusedVariable"].severity == "low"
    assert by_cat["memleak"].line == "42"


def test_cppcheck_handles_empty_xml_gracefully(tmp_path: Path, monkeypatch):
    src = tmp_path / "foo.c"
    src.write_text("", encoding="utf-8")
    monkeypatch.setattr(subprocess, "run",
        lambda *a, **kw: MagicMock(stdout="", stderr=""))
    report = CppcheckScanner().scan(ScanScope(files=[src]))
    assert report.scanner_error is None
    assert report.findings == []


# ── c_specialist implementer ──────────────────────────────────────────


def test_c_specialist_builds_request_with_api_key(monkeypatch):
    impl = CSpecialistImplementer(model="test-m", endpoint="https://x/test")
    monkeypatch.setenv("CEREBRAS_API_KEY", "secret123")

    captured: dict = {}

    class FakeResp:
        def raise_for_status(self): pass
        def json(self):
            return {"choices": [{"message": {"content": "DIRECTIONS TEXT"}}]}

    def fake_post(url, json, headers, timeout):
        captured["url"] = url
        captured["headers"] = headers
        captured["body"] = json
        return FakeResp()

    monkeypatch.setattr(
        "orchestrator.agents.plugins.implementer_c_specialist.requests.post",
        fake_post,
    )

    result_text = impl._dispatch("do the thing")
    assert result_text == "DIRECTIONS TEXT"
    assert captured["url"] == "https://x/test"
    assert captured["headers"]["Authorization"] == "Bearer secret123"
    assert captured["body"]["model"] == "test-m"
    assert captured["body"]["messages"][0]["role"] == "system"


def test_c_specialist_returns_failure_when_task_missing(tmp_path: Path):
    impl = CSpecialistImplementer()
    result = impl.run(tmp_path / "does_not_exist.md", {})
    assert result.success is False
    assert "not found" in (result.error or "")


def test_c_specialist_returns_failure_on_dispatch_error(tmp_path: Path, monkeypatch):
    task = tmp_path / "task.md"
    task.write_text("do stuff", encoding="utf-8")

    def raise_post(*a, **kw):
        raise RuntimeError("connection refused")

    monkeypatch.setattr(
        "orchestrator.agents.plugins.implementer_c_specialist.requests.post",
        raise_post,
    )
    impl = CSpecialistImplementer()
    result = impl.run(task, {"task_id": "t1"})
    assert result.success is False
    assert "connection refused" in (result.error or "")
