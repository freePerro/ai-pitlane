"""Dashboard plugin editor file API tests."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from orchestrator.agents import _builtin_registry  # noqa: F401
from orchestrator.dashboard_api import files


def _json_body(body: bytes) -> dict:
    return json.loads(body.decode("utf-8"))


def _write_scaffold_plugin(editable_root: Path) -> Path:
    target = editable_root / "plugins" / "scanner_demo_scaffold.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        '"""Dashboard-scaffolded scanner plugin: demo_scaffold."""\n'
        "from __future__ import annotations\n\n"
        "from orchestrator.agents import register\n"
        "from orchestrator.agents.protocols import FindingsReport, Scanner, ScanScope\n\n"
        '@register("scanner", "demo_scaffold")\n'
        "class DemoScaffoldScanner(Scanner):\n"
        '    """Safe scaffold for scanner:demo_scaffold. Replace the placeholder logic."""\n\n'
        "    @classmethod\n"
        "    def config_schema(cls):\n"
        '        return {"type": "object", "properties": {}}\n\n'
        "    def scan(self, scope: ScanScope) -> FindingsReport:\n"
        "        report = FindingsReport(scanner_kind=self.kind, scope_description=scope.describe())\n"
        '        report.scanner_error = "not implemented yet"\n'
        "        return report\n",
        encoding="utf-8",
    )
    return target


def _scaffold_editable_entry(target: Path, editable_root: Path) -> dict:
    return {
        "path": target.relative_to(editable_root).as_posix(),
        "name": target.name,
        "kind": "source",
        "role": "scanner",
        "plugin_kind": "demo_scaffold",
        "lifecycle": files._plugin_lifecycle_state(
            target, "scanner", "demo_scaffold",
        ),
    }


def test_list_files_includes_builtin_plugins_plugin_pack_and_widgets():
    status, _, body = files.list_files()
    assert status == 200
    paths = {item["path"] for item in _json_body(body)["files"]}

    assert "implementer_claude_cli.py" in paths
    assert "plugins/implementer_gemma_local.py" in paths
    assert "router_rule_based.widget.js" in paths


def test_read_file_accepts_nested_plugin_path():
    status, _, body = files.read_file("plugins/implementer_gemma_local.py")
    assert status == 200
    assert b"class GemmaLocalImplementer" in body


def test_read_file_rejects_non_plugin_agent_file():
    status, _, body = files.read_file("protocols.py")
    assert status == 403
    assert "not an editable plugin" in _json_body(body)["error"]


def test_write_file_succeeds_when_git_commit_skips(
    tmp_path: Path, monkeypatch,
):
    root = tmp_path / "repo"
    editable_root = root / "orchestrator" / "agents"
    target = editable_root / "plugins" / "demo_plugin.py"
    target.parent.mkdir(parents=True)
    target.write_text("old", encoding="utf-8")

    monkeypatch.setattr(files, "_REPO_ROOT", root)
    monkeypatch.setattr(files, "_EDITABLE_ROOT", editable_root)
    monkeypatch.setattr(files, "_editable_files", lambda: {
        "plugins/demo_plugin.py": {
            "path": "plugins/demo_plugin.py",
            "name": "demo_plugin.py",
            "kind": "source",
            "role": "implementer",
            "plugin_kind": "demo",
        },
    })

    def fake_run(cmd, **kwargs):
        class Proc:
            stdout = ""
            stderr = ""
            returncode = 0

        proc = Proc()
        if cmd[:2] == ["git", "commit"]:
            proc.returncode = 1
            proc.stdout = "nothing to commit"
        return proc

    monkeypatch.setattr(files.subprocess, "run", fake_run)

    status, _, body = files.write_file("plugins/demo_plugin.py", "new")
    payload = _json_body(body)

    assert status == 200
    assert payload["ok"] is True
    assert "warning" in payload
    assert target.read_text(encoding="utf-8") == "new"


def test_scaffold_plugin_creates_source_and_widget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    root = tmp_path / "repo"
    editable_root = root / "orchestrator" / "agents"
    editable_root.mkdir(parents=True)

    monkeypatch.setattr(files, "_REPO_ROOT", root)
    monkeypatch.setattr(files, "_EDITABLE_ROOT", editable_root)
    monkeypatch.setattr(files, "_best_effort_commit", lambda *a, **kw: ("", ""))

    imported = []
    monkeypatch.setattr(
        files.importlib,
        "import_module",
        lambda name: imported.append(name) or object(),
    )

    status, _, body = files.scaffold_plugin({
        "role": "scanner",
        "kind": "demo_scan",
        "class_name": "DemoScanScanner",
        "create_widget": True,
    })
    payload = _json_body(body)

    assert status == 201
    assert payload["ok"] is True
    assert payload["path"] == "plugins/scanner_demo_scan.py"
    assert payload["widget"] == "plugins/scanner_demo_scan.widget.js"
    assert imported == ["orchestrator.agents.plugins.scanner_demo_scan"]

    source = editable_root / "plugins" / "scanner_demo_scan.py"
    widget = editable_root / "plugins" / "scanner_demo_scan.widget.js"
    assert '@register("scanner", "demo_scan")' in source.read_text(encoding="utf-8")
    assert '"$widget": "scanner_demo_scan.widget.js"' in source.read_text(encoding="utf-8")
    assert "defineComponent" in widget.read_text(encoding="utf-8")


def test_scaffold_plugin_rejects_bad_kind():
    status, _, body = files.scaffold_plugin({
        "role": "scanner",
        "kind": "../bad",
    })
    assert status == 400
    assert "kind must be snake_case" in _json_body(body)["error"]


def test_list_files_marks_scaffold_only_plugin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    editable_root = tmp_path / "repo" / "orchestrator" / "agents"
    target = _write_scaffold_plugin(editable_root)
    entry = _scaffold_editable_entry(target, editable_root)

    monkeypatch.setattr(files, "_EDITABLE_ROOT", editable_root)
    monkeypatch.setattr(files, "_editable_files", lambda: {entry["path"]: entry})

    status, _, body = files.list_files()
    assert status == 200
    rows = _json_body(body)["files"]
    entry = next((row for row in rows if row["path"] == "plugins/scanner_demo_scaffold.py"), None)
    assert entry is not None
    assert entry["lifecycle"]["scaffold_only"] is True


def test_validate_plugin_reports_scaffold_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    editable_root = tmp_path / "repo" / "orchestrator" / "agents"
    target = _write_scaffold_plugin(editable_root)
    entry = _scaffold_editable_entry(target, editable_root)

    monkeypatch.setattr(files, "_EDITABLE_ROOT", editable_root)
    monkeypatch.setattr(files, "_editable_files", lambda: {entry["path"]: entry})

    status, _, body = files.plugin_validate({"path": "plugins/scanner_demo_scaffold.py"})
    payload = _json_body(body)
    assert status in (200, 400)
    assert payload["scaffold_only"] is True
    assert any(check["name"] == "syntax" for check in payload["checks"])


def test_duplicate_plugin_creates_new_kind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    root = tmp_path / "repo"
    editable_root = root / "orchestrator" / "agents"
    target = editable_root / "plugins" / "scanner_demo.py"
    target.parent.mkdir(parents=True)
    target.write_text(
        'from orchestrator.agents import register\n'
        'from orchestrator.agents.protocols import Scanner\n'
        '@register("scanner", "demo")\n'
        'class DemoScanner(Scanner):\n'
        '    @classmethod\n'
        '    def config_schema(cls): return {"type": "object", "properties": {}}\n'
        '    def scan(self, scope): raise NotImplementedError\n',
        encoding="utf-8",
    )

    monkeypatch.setattr(files, "_REPO_ROOT", root)
    monkeypatch.setattr(files, "_EDITABLE_ROOT", editable_root)
    monkeypatch.setattr(files, "_best_effort_commit", lambda *a, **kw: ("", ""))
    monkeypatch.setattr(files, "_reload_plugin_pack", lambda: {"ok": True, "imported": [], "errors": []})
    monkeypatch.setattr(files, "_editable_files", lambda: {
        "plugins/scanner_demo.py": {
            "path": "plugins/scanner_demo.py",
            "name": "scanner_demo.py",
            "kind": "source",
            "role": "scanner",
            "plugin_kind": "demo",
            "lifecycle": {"editable_lifecycle": True, "scaffold_only": False},
        },
    })

    status, _, body = files.plugin_lifecycle("duplicate", {
        "path": "plugins/scanner_demo.py",
        "new_kind": "demo_copy",
        "class_name": "DemoCopyScanner",
    })
    payload = _json_body(body)

    assert status == 200
    assert payload["path"] == "plugins/scanner_demo_copy.py"
    copied = editable_root / "plugins" / "scanner_demo_copy.py"
    text = copied.read_text(encoding="utf-8")
    assert '@register("scanner", "demo_copy")' in text
    assert "class DemoCopyScanner" in text


def test_plugin_export_returns_zip_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    editable_root = tmp_path / "repo" / "orchestrator" / "agents"
    target = _write_scaffold_plugin(editable_root)
    entry = _scaffold_editable_entry(target, editable_root)

    monkeypatch.setattr(files, "_EDITABLE_ROOT", editable_root)
    monkeypatch.setattr(files, "_editable_files", lambda: {entry["path"]: entry})

    status, headers, body = files.plugin_export("plugins/scanner_demo_scaffold.py")
    assert status == 200
    assert headers["Content-Type"] == "application/zip"
    assert body.startswith(b"PK")
