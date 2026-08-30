"""Launch / abort / status handlers — no daemon, no socket.

Was: a unix-socket client that asked the watchdog to do these four things.
Now: ``orchestrator.run_launcher``, which does each of them the way it
actually needs doing (``plans/0003``, Option E, Doug 2026-08-26).

**The HTTP contract is unchanged on purpose.** Same paths, same status
codes, same response keys — ``launched``, ``nodes``, ``cancelled``,
``active_project``, ``active_runs``, ``coordinator_held_by``,
``imported``/``errors``. The dashboard's Launch button was working; the
point of this change is what happens *behind* it, and a working button must
not break on the way past.

Two things genuinely improve, and both are visible in the responses:

* **``abort`` works.** The socket version cancelled an asyncio task, which
  does not touch the child process, and then reported success. A run now
  goes into its own transient systemd unit, so stopping it kills the whole
  cgroup — including the ``claude`` process that is costing money.
* **``status`` survives a restart.** It is derived from the coordinator file
  and the run records rather than from a counter in a process's memory, so
  it is right even after the dashboard is restarted, and it can see runs it
  did not start.

The 503 "watchdog not running" case is gone, because there is nothing left
to be not-running. Failures now name what actually failed.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

from orchestrator import run_launcher
from orchestrator.paths import PATHS

logger = logging.getLogger(__name__)


def _json_response(status: int, payload: dict) -> tuple[int, dict, bytes]:
    body = json.dumps(payload).encode("utf-8")
    return status, {
        "Content-Type": "application/json; charset=utf-8",
        "Content-Length": str(len(body)),
    }, body


def _handle_error(exc: Exception) -> tuple[int, dict, bytes]:
    logger.exception("launch handler: unexpected error")
    return _json_response(500, {"error": f"{type(exc).__name__}: {exc}"})


def launch(
    project: str | None = None,
    reason: str | object = "dashboard-click",
    task_md: str | object | None = None,
    repo_path: str | object | None = None,
    metadata: dict | None = None,
) -> tuple[int, dict, bytes]:
    """Start a graph run in its own supervised unit.

    Optional ``task_md`` and ``repo_path`` are forwarded as trigger metadata
    so implementer nodes can read them from beacon_state — letting the
    operator drive the graph against an arbitrary task + repo without
    editing JSON.
    """
    if not isinstance(reason, str):
        return _json_response(400, {"error": "reason must be a string"})
    if task_md is not None and not isinstance(task_md, str):
        return _json_response(400, {"error": "task_md must be a string"})
    if repo_path is not None and not isinstance(repo_path, str):
        return _json_response(400, {"error": "repo_path must be a string"})
    if not reason.strip():
        return _json_response(400, {"error": "launch reason must be a non-empty string"})

    meta: dict = dict(metadata) if isinstance(metadata, dict) else {}
    if task_md:
        meta["task_md"] = task_md
    if repo_path:
        meta["repo_path"] = repo_path

    try:
        from orchestrator.graph_schema import load_graph_from_json
        from orchestrator.modes.project_registry import ProjectRegistry

        registry = ProjectRegistry()
        name = project or registry.active_project_name()
        if not name:
            return _json_response(400, {"error": "no project is active"})

        root = Path(PATHS.workspace_root).resolve()
        graph_path = (root / "ai-queue" / "operations" / "projects"
                      / f"{name}.graph.json")
        if not graph_path.is_file():
            return _json_response(400, {"error": f"load {name!r}: no graph at {graph_path}"})
        try:
            graph = load_graph_from_json(graph_path)
        except Exception as exc:
            # Same shape the socket used, so existing callers keep working.
            return _json_response(400, {"ok": False, "error": f"load {name!r}: {exc}"})

        report = run_launcher.launch(
            project=name, graph_path=graph_path, reason=reason,
            metadata=meta or None, repo_root=root)
    except Exception as exc:
        return _handle_error(exc)

    if report.get("ok") is not True:
        return _json_response(400, report)
    report["nodes"] = len(graph.nodes)
    return _json_response(200, report)


def abort() -> tuple[int, dict, bytes]:
    """Stop every run this dashboard started. Reports what it truly stopped."""
    try:
        report = run_launcher.abort()
    except Exception as exc:
        return _handle_error(exc)
    return _json_response(200 if report.get("ok") is True else 400, report)


def status() -> tuple[int, dict, bytes]:
    try:
        report = run_launcher.status()
    except Exception as exc:
        return _handle_error(exc)
    return _json_response(200 if report.get("ok") is True else 400, report)


def reload_plugins() -> tuple[int, dict, bytes]:
    try:
        report = run_launcher.reload_plugins()
    except Exception as exc:
        return _handle_error(exc)
    return _json_response(200 if report.get("ok") is True else 400, report)
