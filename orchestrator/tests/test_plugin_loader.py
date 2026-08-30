"""Tests for plugin_loader.py (PO-3b)."""
from __future__ import annotations

from unittest.mock import MagicMock

from orchestrator.agents import VALID_ROLES
from orchestrator.plugin_loader import (
    LoadedPlugin,
    LoadReport,
    _load_entry_point_plugins,
    _snapshot_registered_kinds,
    list_loaded_plugins,
    load_all_plugins,
)


def test_loadreport_empty_has_zero_counts():
    """A fresh LoadReport has zero counts."""
    report = LoadReport()
    assert report.loaded_count() == 0
    assert report.failed_count() == 0


def test_snapshot_matches_live_registry():
    """Snapshot returns only (role, kind) tuples whose role is in VALID_ROLES."""
    snapshot = _snapshot_registered_kinds()
    for role, _kind in snapshot:
        assert role in VALID_ROLES


def test_load_all_plugins_returns_loadreport():
    """load_all_plugins() returns a LoadReport instance."""
    result = load_all_plugins()
    assert isinstance(result, LoadReport)


def test_list_loaded_plugins_reflects_last_report():
    """list_loaded_plugins() returns _LAST_REPORT.loaded after a load_all_plugins() call."""
    import orchestrator.plugin_loader as loader
    mock_report = LoadReport(loaded=[LoadedPlugin("p", "directory", "m", [])])
    loader._LAST_REPORT = mock_report
    assert list_loaded_plugins() == mock_report.loaded


def test_entry_point_loader_handles_empty_group(monkeypatch):
    """Empty entry-points iterable leaves the report unchanged."""
    monkeypatch.setattr(
        "orchestrator.plugin_loader.importlib.metadata.entry_points",
        lambda group: [],
    )
    report = LoadReport()
    _load_entry_point_plugins(report)
    assert report.loaded_count() == 0
    assert report.failed_count() == 0


def test_entry_point_loader_records_successful_load(monkeypatch):
    """A successful EntryPoint.load() produces one LoadedPlugin entry."""
    mock_ep = MagicMock()
    mock_ep.name = "my_plugin"
    mock_ep.value = "fake.module"

    def _side_effect():
        from orchestrator.agents import KINDS_BY_ROLE
        KINDS_BY_ROLE["scanner"].add("ep_kind_for_test")

    mock_ep.load.side_effect = _side_effect
    monkeypatch.setattr(
        "orchestrator.plugin_loader.importlib.metadata.entry_points",
        lambda group: [mock_ep],
    )

    report = LoadReport()
    _load_entry_point_plugins(report)
    # Cleanup the registered kind so other tests don't see it.
    from orchestrator.agents import KINDS_BY_ROLE
    KINDS_BY_ROLE["scanner"].discard("ep_kind_for_test")

    assert report.loaded_count() == 1
    assert report.loaded[0].name == "my_plugin"
    assert report.loaded[0].source == "entry_point"


def test_entry_point_loader_records_failure(monkeypatch):
    """A raising EntryPoint.load() is recorded as FailedPlugin, not re-raised."""
    mock_ep = MagicMock()
    mock_ep.name = "bad_plugin"
    mock_ep.load.side_effect = ImportError("boom")
    monkeypatch.setattr(
        "orchestrator.plugin_loader.importlib.metadata.entry_points",
        lambda group: [mock_ep],
    )

    report = LoadReport()
    _load_entry_point_plugins(report)
    assert report.failed_count() == 1
    assert report.failed[0].error_type == "ImportError"
    assert "boom" in report.failed[0].error_message


def test_entry_point_loader_handles_group_unsupported(monkeypatch):
    """Loader survives TypeError from an older entry_points() implementation."""
    def _raise_type_error(group):
        raise TypeError("unsupported")

    monkeypatch.setattr(
        "orchestrator.plugin_loader.importlib.metadata.entry_points",
        _raise_type_error,
    )
    report = LoadReport()
    _load_entry_point_plugins(report)
    assert report.loaded_count() == 0
    assert report.failed_count() == 0


# ── Blind-spot closures for PO-3b ──────────────────────────────────


def test_directory_loader_imports_real_plugin_file(tmp_path, monkeypatch):
    """Valid plugin file in PLUGINS_DIR loads and registers its role."""
    import sys
    from pathlib import Path

    from orchestrator.agents import _REGISTRY, KINDS_BY_ROLE

    plugin_dir = Path("orchestrator/agents/plugins")
    plugin_dir.mkdir(parents=True, exist_ok=True)
    plugin_file = plugin_dir / "test_po3b_plugin_a.py"
    plugin_file.write_text(
        'from orchestrator.agents import register\n'
        'from orchestrator.agents.protocols import Scanner\n'
        '@register("scanner", "test_po3b_scanner_a")\n'
        'class TestPo3bScannerA(Scanner):\n'
        '    def scan(self, scope):\n'
        '        raise NotImplementedError\n'
    )

    try:
        report = load_all_plugins()
        found = next((p for p in report.loaded if p.name == "test_po3b_plugin_a"), None)
        assert found is not None
        assert found.source == "directory"
        assert "scanner" in found.registered_roles
    finally:
        if plugin_file.exists():
            plugin_file.unlink()
        _REGISTRY.pop(("scanner", "test_po3b_scanner_a"), None)
        KINDS_BY_ROLE.get("scanner", set()).discard("test_po3b_scanner_a")
        sys.modules.pop("orchestrator.agents.plugins.test_po3b_plugin_a", None)


def test_directory_loader_records_syntax_error_as_failed():
    """Plugin file with a Python syntax error is recorded as FailedPlugin, not re-raised."""
    import sys
    from pathlib import Path

    plugin_dir = Path("orchestrator/agents/plugins")
    plugin_dir.mkdir(parents=True, exist_ok=True)
    plugin_file = plugin_dir / "test_po3b_broken.py"
    plugin_file.write_text("def broken(\n")

    try:
        report = load_all_plugins()
        failed = next((p for p in report.failed if p.name == "test_po3b_broken"), None)
        assert failed is not None
        assert failed.source == "directory"
        assert failed.error_type == "SyntaxError"
    finally:
        if plugin_file.exists():
            plugin_file.unlink()
        sys.modules.pop("orchestrator.agents.plugins.test_po3b_broken", None)


def test_load_all_plugins_is_idempotent():
    """Calling load_all_plugins twice returns fresh report instances with the same counts."""
    result1 = load_all_plugins()
    result2 = load_all_plugins()

    assert result1 is not result2
    assert result1.loaded_count() == result2.loaded_count()
    assert result1.failed_count() == result2.failed_count()


def test_directory_loader_captures_multiple_roles_from_single_plugin():
    """A single plugin file that registers two roles produces a LoadedPlugin with both in registered_roles."""
    import sys
    from pathlib import Path

    from orchestrator.agents import _REGISTRY, KINDS_BY_ROLE

    plugin_dir = Path("orchestrator/agents/plugins")
    plugin_dir.mkdir(parents=True, exist_ok=True)
    plugin_file = plugin_dir / "test_po3b_multirole.py"
    plugin_file.write_text(
        'from orchestrator.agents import register\n'
        'from orchestrator.agents.protocols import Scanner, Reviewer\n'
        '@register("scanner", "test_po3b_multiscanner")\n'
        'class TestPo3bMultiScanner(Scanner):\n'
        '    def scan(self, scope): raise NotImplementedError\n'
        '@register("reviewer", "test_po3b_multireviewer")\n'
        'class TestPo3bMultiReviewer(Reviewer):\n'
        '    def review(self, head_sha, task_md_path, scan_results): raise NotImplementedError\n'
    )

    try:
        report = load_all_plugins()
        found = next((p for p in report.loaded if p.name == "test_po3b_multirole"), None)
        assert found is not None
        assert "scanner" in found.registered_roles
        assert "reviewer" in found.registered_roles
    finally:
        if plugin_file.exists():
            plugin_file.unlink()
        _REGISTRY.pop(("scanner", "test_po3b_multiscanner"), None)
        _REGISTRY.pop(("reviewer", "test_po3b_multireviewer"), None)
        KINDS_BY_ROLE.get("scanner", set()).discard("test_po3b_multiscanner")
        KINDS_BY_ROLE.get("reviewer", set()).discard("test_po3b_multireviewer")
        sys.modules.pop("orchestrator.agents.plugins.test_po3b_multirole", None)
