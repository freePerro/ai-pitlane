"""Module-level constants shared by mcp_server and mcp_tools._helpers.

Lives at the bottom of the dependency graph: imports only ``orchestrator.paths``.
Both ``orchestrator.mcp_server`` and ``orchestrator.mcp_tools._helpers``
import these constants from here, breaking what would otherwise be a circular
module-load dependency once mcp_server depends on _helpers (S5b redirect).
"""
from __future__ import annotations


from orchestrator.paths import PATHS

SERVER_NAME = "ai-pitlane"
SERVER_VERSION = "0.1.0"
PROTOCOL_VERSION = "2024-11-05"
TEMPLATES_DIR = PATHS.operations_dir / "graph_templates"
ARTIFACT_ROOTS = (
    PATHS.workspace_root / "ai-queue" / "red_team",
    PATHS.workspace_root / "ai-queue" / "reports",
    PATHS.operations_dir / "mode_runs",
)
PROJECT_EXPORT_ROOT = PATHS.operations_dir / "project_bundles"

_PAID_ENDPOINT_HOSTS = (
    "api.openai.com",
    "api.anthropic.com",
    "api.cerebras.ai",
    "api.groq.com",
    "generativelanguage.googleapis.com",
)

_ACTIVITY_LOG_PATH = PATHS.operations_dir / "activity_log.jsonl"
_ACTIVITY_LOG_MAX_LINES = 1000

_ACTIVITY_LOG_SKIP = {
    "health", "launch_status", "watchdog_status", "recent_runs",
    "list_projects", "list_plugins", "get_graph", "preview_launch",
    "validate_graph", "mcp_capabilities", "dashboard_routes",
    "watchdog_journal", "stream_run", "get_run", "get_run_nodes",
    "list_runs", "list_directory", "list_files", "read_artifact",
    "read_artifact_range", "tail_artifact", "list_artifacts",
}
