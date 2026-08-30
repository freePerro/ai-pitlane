"""PO-18 — security plugin pack tests (mocked)."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import MagicMock


from orchestrator.agents.plugins import (  # noqa: F401
    reviewer_security_focused,
    scanner_bandit_sast,
    scanner_pip_audit_cves,
    scanner_semgrep,
)
from orchestrator.agents import _REGISTRY, resolve
from orchestrator.agents.plugins.scanner_bandit_sast import (
    BanditSASTScanner,
)
from orchestrator.agents.plugins.scanner_pip_audit_cves import (
    PipAuditCVEScanner,
)
from orchestrator.agents.plugins.scanner_semgrep import (
    SemgrepScanner,
)
from orchestrator.agents.plugins.reviewer_security_focused import (
    SecurityFocusedReviewer,
)
from orchestrator.agents.protocols import ScanScope


def test_security_pack_registered():
    assert ("scanner", "bandit_sast") in _REGISTRY
    assert ("scanner", "pip_audit_cves") in _REGISTRY
    assert ("scanner", "semgrep") in _REGISTRY
    assert ("reviewer", "security_focused") in _REGISTRY


def test_security_pack_resolves():
    assert isinstance(resolve("scanner", "bandit_sast"), BanditSASTScanner)
    assert isinstance(resolve("scanner", "pip_audit_cves"), PipAuditCVEScanner)
    assert isinstance(resolve("scanner", "semgrep"), SemgrepScanner)
    assert isinstance(
        resolve("reviewer", "security_focused"), SecurityFocusedReviewer,
    )


# ── bandit ──────────────────────────────────────────────────────────


def test_bandit_parses_json(tmp_path: Path, monkeypatch):
    src = tmp_path / "s.py"
    src.write_text("import os", encoding="utf-8")
    out = json.dumps({
        "results": [
            {"filename": "/abs/s.py", "issue_severity": "HIGH",
             "issue_text": "subprocess with shell=True",
             "line_number": 10, "test_id": "B602"},
            {"filename": "/abs/s.py", "issue_severity": "LOW",
             "issue_text": "assert used in test",
             "line_number": 3, "test_id": "B101"},
        ],
    })
    monkeypatch.setattr(subprocess, "run",
        lambda *a, **kw: MagicMock(stdout=out, stderr=""))
    report = BanditSASTScanner().scan(ScanScope(files=[src]))
    assert report.scanner_error is None
    assert len(report.findings) == 2
    sev_by_cat = {f.category: f.severity for f in report.findings}
    assert sev_by_cat["B602"] == "high"
    assert sev_by_cat["B101"] == "low"


def test_bandit_skips_non_python(tmp_path: Path, monkeypatch):
    src = tmp_path / "nope.ts"
    src.write_text("x", encoding="utf-8")
    monkeypatch.setattr(subprocess, "run",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("no")))
    report = BanditSASTScanner().scan(ScanScope(files=[src]))
    assert report.findings == []


# ── pip-audit ────────────────────────────────────────────────────────


def test_pip_audit_parses_cves(monkeypatch, tmp_path: Path):
    out = json.dumps([{
        "name": "requests", "version": "2.0.0",
        "vulns": [{
            "id": "GHSA-xxxx", "fix_versions": ["2.32.0"],
            "description": "CRLF injection in redirect handling",
        }],
    }])
    monkeypatch.setattr(subprocess, "run",
        lambda *a, **kw: MagicMock(stdout=out, stderr=""))
    report = PipAuditCVEScanner().scan(
        ScanScope(directory=tmp_path),  # any non-empty scope
    )
    assert report.scanner_error is None
    assert len(report.findings) == 1
    f = report.findings[0]
    assert f.category == "GHSA-xxxx"
    assert "requests==2.0.0" in f.description
    assert "2.32.0" in f.fix


def test_pip_audit_binary_missing(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(subprocess, "run",
        lambda *a, **kw: (_ for _ in ()).throw(FileNotFoundError()))
    report = PipAuditCVEScanner(binary_path="no-such").scan(
        ScanScope(directory=tmp_path),
    )
    assert "binary not found" in (report.scanner_error or "")


# ── semgrep ─────────────────────────────────────────────────────────


def test_semgrep_parses_matches(tmp_path: Path, monkeypatch):
    src = tmp_path / "x.py"
    src.write_text("pass", encoding="utf-8")
    out = json.dumps({
        "results": [{
            "check_id": "python.lang.security.audit.dangerous-exec",
            "path": "/abs/x.py",
            "start": {"line": 7},
            "extra": {"message": "avoid exec", "severity": "ERROR"},
        }],
    })
    monkeypatch.setattr(subprocess, "run",
        lambda *a, **kw: MagicMock(stdout=out, stderr=""))
    report = SemgrepScanner().scan(ScanScope(files=[src]))
    assert report.scanner_error is None
    assert len(report.findings) == 1
    assert report.findings[0].severity == "high"
    assert report.findings[0].line == "7"


# ── security reviewer ────────────────────────────────────────────────


def test_security_reviewer_parses_accept_verdict(tmp_path: Path, monkeypatch):
    task = tmp_path / "task.md"
    task.write_text("fix auth", encoding="utf-8")

    class FakeResp:
        def raise_for_status(self): pass
        def json(self):
            return {"choices": [{"message": {
                "content": json.dumps({
                    "verdict": "accept",
                    "reason": "no security issues observed",
                    "redo_scope": "",
                }),
            }}]}
    monkeypatch.setattr(
        "orchestrator.agents.plugins.reviewer_security_focused.requests.post",
        lambda *a, **kw: FakeResp(),
    )
    monkeypatch.setattr(
        "orchestrator.agents.plugins.reviewer_security_focused.subprocess.run",
        lambda *a, **kw: MagicMock(stdout="diff --git a/x b/x", stderr=""),
    )
    verdict = SecurityFocusedReviewer().review(
        head_sha="abc1234", task_md_path=task,
    )
    assert verdict.verdict == "accept"
    assert "no security" in verdict.reason


def test_security_reviewer_blocks_on_nonjson(tmp_path: Path, monkeypatch):
    task = tmp_path / "task.md"
    task.write_text("x", encoding="utf-8")

    class FakeResp:
        def raise_for_status(self): pass
        def json(self):
            return {"choices": [{"message": {"content": "not json"}}]}
    monkeypatch.setattr(
        "orchestrator.agents.plugins.reviewer_security_focused.requests.post",
        lambda *a, **kw: FakeResp(),
    )
    monkeypatch.setattr(
        "orchestrator.agents.plugins.reviewer_security_focused.subprocess.run",
        lambda *a, **kw: MagicMock(stdout="", stderr=""),
    )
    verdict = SecurityFocusedReviewer().review(
        head_sha="abc1234", task_md_path=task,
    )
    assert verdict.verdict == "blocked"
    assert "non-JSON" in verdict.reason


def test_security_reviewer_blocks_on_dispatch_failure(tmp_path: Path, monkeypatch):
    task = tmp_path / "task.md"
    task.write_text("x", encoding="utf-8")
    def raise_post(*a, **kw):
        raise RuntimeError("connection refused")
    monkeypatch.setattr(
        "orchestrator.agents.plugins.reviewer_security_focused.requests.post",
        raise_post,
    )
    verdict = SecurityFocusedReviewer().review(
        head_sha="abc1234", task_md_path=task,
    )
    assert verdict.verdict == "blocked"
    assert "connection refused" in verdict.reason
