"""Plugin discovery for the AI Pitlane framework.

Scans agents/plugins/*.py AND Python entry points in the
'orchestrator.plugins' group. Returns a unified LoadReport."""
from __future__ import annotations

import importlib
import importlib.metadata
import logging
import traceback
from dataclasses import dataclass, field
from pathlib import Path

from orchestrator.agents import KINDS_BY_ROLE

logger = logging.getLogger(__name__)

PLUGINS_DIR = Path(__file__).resolve().parent / "agents" / "plugins"
ENTRY_POINT_GROUP = "orchestrator.plugins"


@dataclass(frozen=True)
class LoadedPlugin:
    """One plugin module that loaded successfully."""
    name: str
    source: str                      # "directory" | "entry_point"
    module_path: str
    registered_roles: list[str]


@dataclass(frozen=True)
class FailedPlugin:
    """One plugin module that failed to load."""
    name: str
    source: str
    error_type: str
    error_message: str


@dataclass
class LoadReport:
    """Summary of load_all_plugins() — safe to serialize to JSON."""
    loaded: list[LoadedPlugin] = field(default_factory=list)
    failed: list[FailedPlugin] = field(default_factory=list)

    def loaded_count(self) -> int:
        """Return count of successfully loaded plugins."""
        return len(self.loaded)

    def failed_count(self) -> int:
        """Return count of failed plugin loads."""
        return len(self.failed)


# Populated by load_all_plugins(); read by list_loaded_plugins().
_LAST_REPORT: LoadReport | None = None


def _snapshot_registered_kinds() -> set[tuple[str, str]]:
    """Return the current set of (role, kind) tuples in the agents registry."""
    return {(role, kind) for role, kinds in KINDS_BY_ROLE.items() for kind in kinds}


def _load_directory_plugins(report: LoadReport) -> None:
    """Import every *.py under PLUGINS_DIR (except __init__ and _*)."""
    if not PLUGINS_DIR.exists():
        return

    for file in PLUGINS_DIR.glob("*.py"):
        if file.name == "__init__.py" or file.name.startswith("_"):
            continue

        name = file.stem
        module_path = f"orchestrator.agents.plugins.{name}"
        before_snapshot = _snapshot_registered_kinds()

        try:
            importlib.import_module(module_path)
            after_snapshot = _snapshot_registered_kinds()
            diff = after_snapshot - before_snapshot
            roles = sorted({role for role, _kind in diff})
            report.loaded.append(LoadedPlugin(
                name=name,
                source="directory",
                module_path=module_path,
                registered_roles=roles,
            ))
        except Exception as exc:
            logger.warning(
                "plugin %s failed to load: %s\n%s",
                name, exc, traceback.format_exc(),
            )
            report.failed.append(FailedPlugin(
                name=name,
                source="directory",
                error_type=type(exc).__name__,
                error_message=str(exc)[:500],
            ))


def _load_entry_point_plugins(report: LoadReport) -> None:
    """Discover + load plugins declared in Python entry points."""
    try:
        eps = importlib.metadata.entry_points(group=ENTRY_POINT_GROUP)
    except TypeError:
        # `group=` kwarg unsupported on very old Python stdlib
        return
    except Exception as exc:
        logger.warning("entry_points() call failed: %s", exc)
        return

    for ep in eps:
        before_snapshot = _snapshot_registered_kinds()
        try:
            ep.load()
            after_snapshot = _snapshot_registered_kinds()
            diff = after_snapshot - before_snapshot
            roles = sorted({role for role, _kind in diff})
            report.loaded.append(LoadedPlugin(
                name=ep.name,
                source="entry_point",
                module_path=ep.value,
                registered_roles=roles,
            ))
        except Exception as exc:
            logger.warning(
                "plugin %s failed to load: %s\n%s",
                ep.name, exc, traceback.format_exc(),
            )
            report.failed.append(FailedPlugin(
                name=ep.name,
                source="entry_point",
                error_type=type(exc).__name__,
                error_message=str(exc)[:500],
            ))


def load_all_plugins() -> LoadReport:
    """Discover all plugins — directory scan first, then entry points."""
    global _LAST_REPORT
    report = LoadReport()
    _load_directory_plugins(report)
    _load_entry_point_plugins(report)
    _LAST_REPORT = report
    return report


def list_loaded_plugins() -> list[LoadedPlugin]:
    """Return the list of plugins from the most recent load_all_plugins()."""
    return _LAST_REPORT.loaded if _LAST_REPORT else []
