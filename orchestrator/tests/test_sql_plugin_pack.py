"""PO-17 — SQL plugin pack tests (mocked)."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import MagicMock


from orchestrator.agents.plugins import (  # noqa: F401
    implementer_sql_specialist,
    scanner_migration_safety,
    scanner_sqlfluff,
)
from orchestrator.agents import _REGISTRY, resolve
from orchestrator.agents.plugins.scanner_sqlfluff import SqlfluffScanner
from orchestrator.agents.plugins.scanner_migration_safety import (
    MigrationSafetyScanner,
)
from orchestrator.agents.plugins.implementer_sql_specialist import (
    SqlSpecialistImplementer,
)
from orchestrator.agents.protocols import ScanScope


def test_sql_pack_registered():
    assert ("scanner", "sqlfluff") in _REGISTRY
    assert ("scanner", "migration_safety") in _REGISTRY
    assert ("implementer", "sql_specialist") in _REGISTRY


def test_sql_pack_resolves():
    assert isinstance(resolve("scanner", "sqlfluff"), SqlfluffScanner)
    assert isinstance(resolve("scanner", "migration_safety"), MigrationSafetyScanner)
    assert isinstance(
        resolve("implementer", "sql_specialist"), SqlSpecialistImplementer,
    )


def test_sqlfluff_parses_json(tmp_path: Path, monkeypatch):
    f = tmp_path / "mig.sql"
    f.write_text("SELECT 1;", encoding="utf-8")
    out = json.dumps([{
        "filepath": "/abs/mig.sql",
        "violations": [
            {"code": "L009", "description": "missing newline",
             "line_no": 3, "name": "newline-at-end"},
            {"code": "CP01", "description": "keywords must be upper",
             "line_no": 1},
        ],
    }])
    monkeypatch.setattr(subprocess, "run",
        lambda *a, **kw: MagicMock(stdout=out, stderr=""))
    report = SqlfluffScanner().scan(ScanScope(files=[f]))
    assert report.scanner_error is None
    cats = {v.category for v in report.findings}
    assert {"L009", "CP01"} <= cats


def test_sqlfluff_skips_non_sql(tmp_path: Path, monkeypatch):
    f = tmp_path / "nope.py"
    f.write_text("pass", encoding="utf-8")
    monkeypatch.setattr(subprocess, "run",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("no")))
    report = SqlfluffScanner().scan(ScanScope(files=[f]))
    assert report.findings == []


def test_migration_safety_flags_drop_table(tmp_path: Path, monkeypatch):
    import orchestrator.agents.plugins.scanner_migration_safety as ms
    monkeypatch.setattr(ms, "_REPO_ROOT", tmp_path)
    migs = tmp_path / "migs"
    migs.mkdir()
    (migs / "0001_danger.sql").write_text(
        "BEGIN;\nDROP TABLE users;\nTRUNCATE logs;\nCOMMIT;\n",
        encoding="utf-8",
    )
    report = MigrationSafetyScanner().scan(ScanScope(directory=Path("migs")))
    cats = [f.category for f in report.findings]
    assert "drop_table" in cats
    assert "truncate" in cats


def test_migration_safety_flags_add_not_null_without_default(tmp_path: Path, monkeypatch):
    import orchestrator.agents.plugins.scanner_migration_safety as ms
    monkeypatch.setattr(ms, "_REPO_ROOT", tmp_path)
    (tmp_path / "bad.sql").write_text(
        "ALTER TABLE customers ADD COLUMN foo TEXT NOT NULL;\n",
        encoding="utf-8",
    )
    report = MigrationSafetyScanner().scan(ScanScope(files=[Path("bad.sql")]))
    cats = [f.category for f in report.findings]
    assert "add_not_null_no_default" in cats


def test_migration_safety_ignores_safe_concurrent_index(tmp_path: Path, monkeypatch):
    import orchestrator.agents.plugins.scanner_migration_safety as ms
    monkeypatch.setattr(ms, "_REPO_ROOT", tmp_path)
    (tmp_path / "safe.sql").write_text(
        "CREATE INDEX CONCURRENTLY idx_x ON t (x);\n",
        encoding="utf-8",
    )
    report = MigrationSafetyScanner().scan(ScanScope(files=[Path("safe.sql")]))
    assert "create_index_blocking" not in [f.category for f in report.findings]


def test_sql_specialist_dispatch(monkeypatch):
    impl = SqlSpecialistImplementer(endpoint="https://x/sql", model="sql-m")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-sql")

    class FakeResp:
        def raise_for_status(self): pass
        def json(self): return {"choices": [{"message": {"content": "SQL DIRECTIONS"}}]}
    captured = {}
    def fake_post(url, json, headers, timeout):
        captured["body"] = json
        captured["headers"] = headers
        return FakeResp()
    monkeypatch.setattr(
        "orchestrator.agents.plugins.implementer_sql_specialist.requests.post",
        fake_post,
    )
    assert impl._dispatch("add a column") == "SQL DIRECTIONS"
    assert captured["headers"]["Authorization"] == "Bearer sk-sql"
    assert captured["body"]["model"] == "sql-m"


def test_sql_specialist_missing_task(tmp_path: Path):
    result = SqlSpecialistImplementer().run(tmp_path / "nope.md", {})
    assert result.success is False
