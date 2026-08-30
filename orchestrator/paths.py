"""Shared path resolution for the orchestrator package.

PO-R1 starts by centralizing the locations that should not depend on
callers hand-rolling ``Path(__file__).resolve().parents[...]`` in each
module. The immediate goal is to support both source-checkout execution
and future installed layouts through one module-level API.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class OrchestratorPaths:
    """Resolved filesystem layout for the orchestrator package."""

    package_root: Path
    workspace_root: Path
    state_root: Path
    ai_queue_dir: Path
    operations_dir: Path
    projects_dir: Path
    node_sessions_dir: Path
    active_project_path: Path
    current_mode_path: Path
    mode_runs_dir: Path
    agents_dir: Path
    agent_plugins_dir: Path
    builtin_widget_dirs: tuple[Path, ...]


def _env_path(name: str) -> Path | None:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    return Path(raw).expanduser().resolve()


def _resolve_paths() -> OrchestratorPaths:
    package_root = _env_path("ORCHESTRATOR_PACKAGE_ROOT") or Path(__file__).resolve().parent
    workspace_root = _env_path("ORCHESTRATOR_WORKSPACE_ROOT") or package_root.parent
    state_root = _env_path("ORCHESTRATOR_STATE_ROOT")
    if state_root is None:
        ai_queue_dir = workspace_root / "ai-queue"
        operations_dir = ai_queue_dir / "operations"
    else:
        operations_dir = state_root
        ai_queue_dir = operations_dir.parent
    agents_dir = package_root / "agents"
    agent_plugins_dir = agents_dir / "plugins"
    return OrchestratorPaths(
        package_root=package_root,
        workspace_root=workspace_root,
        state_root=operations_dir,
        ai_queue_dir=ai_queue_dir,
        operations_dir=operations_dir,
        projects_dir=operations_dir / "projects",
        node_sessions_dir=operations_dir / "node_sessions",
        active_project_path=operations_dir / "active_project.txt",
        current_mode_path=operations_dir / "current_mode.json",
        mode_runs_dir=operations_dir / "mode_runs",
        agents_dir=agents_dir,
        agent_plugins_dir=agent_plugins_dir,
        builtin_widget_dirs=(agents_dir, agent_plugins_dir),
    )


PATHS = _resolve_paths()
