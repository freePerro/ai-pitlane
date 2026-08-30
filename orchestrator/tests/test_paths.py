"""Tests for centralized path resolution."""
from __future__ import annotations

import importlib
import os

import pytest

#: The overrides these tests set. Listed once so the restore fixture and the
#: tests cannot drift apart.
_PATH_ENV_VARS = (
    "ORCHESTRATOR_PACKAGE_ROOT",
    "ORCHESTRATOR_WORKSPACE_ROOT",
    "ORCHESTRATOR_STATE_ROOT",
)


@pytest.fixture(autouse=True)
def _paths_module_is_restored():
    """Put ``orchestrator.paths`` back the way it was found.

    These tests work by setting an env var and calling
    ``importlib.reload``. ``monkeypatch`` restores the *variable* afterwards
    but nothing reloaded the *module*, so ``PATHS`` kept pointing at a
    pytest tmp directory for the rest of the session — and every later test
    that read ``PATHS.workspace_root`` got a path that does not exist.

    Nothing noticed for as long as no test read it. One finally did, and it
    failed for a reason a mile from its own subject.

    The env is snapshotted and restored here rather than relying on fixture
    teardown order, so this works whichever way round the finalizers run.
    """
    saved = {var: os.environ.get(var) for var in _PATH_ENV_VARS}
    try:
        yield
    finally:
        for var, value in saved.items():
            if value is None:
                os.environ.pop(var, None)
            else:
                os.environ[var] = value
        importlib.reload(importlib.import_module("orchestrator.paths"))


def _reload_paths_module():
    import orchestrator.paths as paths

    return importlib.reload(paths)


def test_default_paths_use_workspace_checkout_layout(monkeypatch):
    monkeypatch.delenv("ORCHESTRATOR_PACKAGE_ROOT", raising=False)
    monkeypatch.delenv("ORCHESTRATOR_WORKSPACE_ROOT", raising=False)
    monkeypatch.delenv("ORCHESTRATOR_STATE_ROOT", raising=False)

    paths = _reload_paths_module()
    p = paths.PATHS

    assert p.operations_dir == p.workspace_root / "ai-queue" / "operations"
    assert p.projects_dir == p.operations_dir / "projects"
    assert p.mode_runs_dir == p.operations_dir / "mode_runs"


def test_state_root_override_retargets_writable_state(monkeypatch, tmp_path):
    state_root = (tmp_path / "state-root").resolve()
    monkeypatch.setenv("ORCHESTRATOR_STATE_ROOT", str(state_root))
    monkeypatch.delenv("ORCHESTRATOR_WORKSPACE_ROOT", raising=False)

    paths = _reload_paths_module()
    p = paths.PATHS

    assert p.state_root == state_root
    assert p.operations_dir == state_root
    assert p.projects_dir == state_root / "projects"
    assert p.current_mode_path == state_root / "current_mode.json"
    assert p.mode_runs_dir == state_root / "mode_runs"


def test_workspace_root_override_applies_when_state_root_absent(monkeypatch, tmp_path):
    workspace_root = (tmp_path / "custom-workspace").resolve()
    monkeypatch.setenv("ORCHESTRATOR_WORKSPACE_ROOT", str(workspace_root))
    monkeypatch.delenv("ORCHESTRATOR_STATE_ROOT", raising=False)

    paths = _reload_paths_module()
    p = paths.PATHS

    assert p.workspace_root == workspace_root
    assert p.ai_queue_dir == workspace_root / "ai-queue"
    assert p.operations_dir == workspace_root / "ai-queue" / "operations"


def test_package_root_override_changes_agent_dirs(monkeypatch, tmp_path):
    package_root = (tmp_path / "orchestrator-pkg").resolve()
    monkeypatch.setenv("ORCHESTRATOR_PACKAGE_ROOT", str(package_root))

    paths = _reload_paths_module()
    p = paths.PATHS

    assert p.package_root == package_root
    assert p.agents_dir == package_root / "agents"
    assert p.agent_plugins_dir == package_root / "agents" / "plugins"
    assert p.builtin_widget_dirs == (p.agents_dir, p.agent_plugins_dir)
