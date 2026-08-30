"""ProjectRegistry — list, load, save, activate project graphs.

One project per file at ``ai-queue/operations/projects/<name>.graph.json``.
Active project name persisted at ``ai-queue/operations/active_project.txt``.
"""
from __future__ import annotations

import logging
import os
import tempfile
from pathlib import Path

from orchestrator.graph_schema import (
    ProjectGraph,
    load_graph_from_json,
    save_graph_to_json,
)
from orchestrator.paths import PATHS

logger = logging.getLogger(__name__)

DEFAULT_PROJECTS_DIR = PATHS.projects_dir
DEFAULT_ACTIVE_PROJECT_PATH = PATHS.active_project_path
DEFAULT_PROJECT_NAME = "default"


class ProjectNotFoundError(FileNotFoundError):
    """The named project has no .graph.json file in the projects directory."""


class ProjectRegistry:
    """Manage the projects/ directory and the active_project.txt pointer.

    All mutating methods use atomic writes (tempfile + os.replace) so a
    torn write cannot leave the registry in a half-state.
    """

    def __init__(
        self,
        projects_dir: Path | None = None,
        active_project_path: Path | None = None,
    ) -> None:
        self.projects_dir = projects_dir or DEFAULT_PROJECTS_DIR
        self.active_project_path = (
            active_project_path or DEFAULT_ACTIVE_PROJECT_PATH
        )

    def list_projects(self) -> list[str]:
        """Sorted list of project names. Empty list if the projects
        directory doesn't exist."""
        if not self.projects_dir.exists():
            return []
        names = [
            file.name.removesuffix(".graph.json")
            for file in self.projects_dir.glob("*.graph.json")
        ]
        return sorted(names)

    def load_project(self, name: str) -> ProjectGraph:
        """Read + validate a project. Raises ProjectNotFoundError if the
        file doesn't exist; GraphValidationError / JSONDecodeError bubble
        up from the underlying loader."""
        target = self.projects_dir / f"{name}.graph.json"
        if not target.exists():
            raise ProjectNotFoundError(
                f"project {name!r} not found at {target}"
            )
        return load_graph_from_json(target)

    def active_project_name(self) -> str:
        """Contents of active_project.txt (stripped). Returns
        DEFAULT_PROJECT_NAME when the file is missing or empty."""
        if not self.active_project_path.exists():
            return DEFAULT_PROJECT_NAME
        try:
            content = self.active_project_path.read_text(encoding="utf-8").strip()
        except OSError:
            logger.exception(
                "active_project_name: read failed, falling back to default"
            )
            return DEFAULT_PROJECT_NAME
        return content or DEFAULT_PROJECT_NAME

    def set_active_project(self, name: str) -> None:
        """Atomic-write active_project.txt. Refuses to activate a project
        that does not exist (raises ProjectNotFoundError)."""
        target = self.projects_dir / f"{name}.graph.json"
        if not target.exists():
            raise ProjectNotFoundError(
                f"cannot activate {name!r}: no such project"
            )

        self.active_project_path.parent.mkdir(parents=True, exist_ok=True)

        temp_fd, temp_name = tempfile.mkstemp(
            dir=self.active_project_path.parent,
            prefix=".active_project.",
            suffix=".tmp",
            text=True,
        )
        try:
            with os.fdopen(temp_fd, "w", encoding="utf-8") as tmp:
                tmp.write(name)
            os.replace(temp_name, self.active_project_path)
        except Exception:
            if os.path.exists(temp_name):
                try:
                    os.unlink(temp_name)
                except OSError:
                    logger.warning(
                        "set_active_project: failed to clean up temp file %s",
                        temp_name,
                    )
            raise

    def save_project(self, graph: ProjectGraph) -> None:
        """Validate + atomic-write the graph. Path is
        projects_dir/<graph.project.name>.graph.json. Creates projects_dir
        if missing. Fires HookEvent.GRAPH_SAVED so live viewers update."""
        self.projects_dir.mkdir(parents=True, exist_ok=True)
        save_graph_to_json(
            graph,
            self.projects_dir / f"{graph.project.name}.graph.json",
        )
        from orchestrator.hooks import HookEvent, fire
        fire(HookEvent.GRAPH_SAVED, project_name=graph.project.name)

    def delete_project(self, name: str) -> None:
        """Delete a project's .graph.json file. Protects the default
        project. If the deleted project was active, reset active to
        default."""
        if name == DEFAULT_PROJECT_NAME:
            raise ValueError(
                f"cannot delete the protected default project {name!r}"
            )

        target = self.projects_dir / f"{name}.graph.json"
        if not target.exists():
            raise ProjectNotFoundError(
                f"project {name!r} not found at {target}"
            )

        was_active = self.active_project_name() == name
        target.unlink()

        if was_active and self.active_project_path.exists():
            # Unlink the dangling pointer; active_project_name() then
            # returns DEFAULT_PROJECT_NAME via its missing-file branch.
            try:
                self.active_project_path.unlink()
            except OSError:
                logger.warning(
                    "delete_project: failed to clear active pointer at %s",
                    self.active_project_path,
                )
