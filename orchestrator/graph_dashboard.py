"""Orchestrator Graph Dashboard — the new surface (port 9191).

Serves the Vue Flow graph visualizer at ``/`` plus the JSON API it
consumes. Independent of the legacy loop-status dashboard
(``dashboard.py``, port 9090) — that one keeps running for now;
this one is where Plan O's editor+visualizer+controls will accrete.

Routes (PO-10):
  - GET  /                            → graph visualizer HTML
  - GET  /api/graph/projects          → list of projects
  - GET  /api/graph?project=<n>       → one project, Vue Flow shape

Routes (PO-11):
  - GET  /api/plugins                 → registry + schemas + widget flags
  - GET  /api/plugin-widgets/<file>   → ES-module widget source
  - POST /api/graph/node/save?project=<n>  → update editable node fields

Routes (PO-12):
  - POST /api/graph/launch?project=<n> → run_launcher: transient systemd unit
  - POST /api/graph/abort              → run_launcher: stop every pitlane-run-* unit
  - GET  /api/graph/watchdog-status    → run_launcher.status(): read from disk, no daemon
  - GET  /api/runs?limit=N             → recent runs
  - GET  /api/runs/<run_id>            → one run's state.json
  - GET  /api/runs/<run_id>/nodes      → per-node status+summary (PO-14)

Routes (PO-13):
  - POST   /api/projects                          → create new project
  - POST   /api/graphs/<project>/layout           → bulk update positions + edges
  - POST   /api/graphs/<project>/nodes            → append new node
  - DELETE /api/graphs/<project>/nodes/<node_id>  → remove node + edges
  - POST   /api/graph/project/save?project=<n>    → update project/budget/triggers

Canvas annotations (plan 0005 slice B):
  - GET  /api/graphs/<p>/annotations   → notes + tier groups
  - POST /api/graphs/<p>/annotations   → replace them (extensions only)

Design docs (plan 0005):
  - GET  /design, /design/<slug>       → design surface (mermaid + markdown)
  - GET  /api/designs                  → list plans/design/*.md
  - GET  /api/designs/<slug>           → raw markdown
  - POST /api/designs/<slug>           → create or overwrite

Watchdog control (PO-18.5):
  - GET  /api/watchdog/unit-status  → systemd is-active + is-enabled
  - POST /api/watchdog/start        → systemctl --user start orchestrator-watchdog
  - POST /api/watchdog/stop         → systemctl --user stop  orchestrator-watchdog
"""
from __future__ import annotations

import argparse
import json
import logging
import socketserver
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Final
from urllib.parse import parse_qs, unquote, urlsplit

from orchestrator.dashboard_api import graph as graph_api
from orchestrator.dashboard_api import connections as connections_api
from orchestrator.dashboard_api import repositories as repositories_api
from orchestrator.dashboard_api import connections_html
from orchestrator.dashboard_api import design_html
from orchestrator.dashboard_api import annotations as annotations_api
from orchestrator.dashboard_api import designs as designs_api
from orchestrator.dashboard_api import work_orders as work_orders_api
from orchestrator.dashboard_api import graph_edit
from orchestrator.dashboard_api import graph_viewer_html
from orchestrator.dashboard_api import help_html
from orchestrator.dashboard_api import launch as launch_api
from orchestrator.dashboard_api import files as files_api
from orchestrator.dashboard_api import node_edit
from orchestrator.dashboard_api import repos as repos_api
from orchestrator.dashboard_api import run_monitor as runs_api
from orchestrator.dashboard_api import activity as activity_api
from orchestrator.dashboard_api import watchdog_control

# Single side-effect import — registers every built-in plugin into
# _REGISTRY. Both this process and the watchdog process share this
# module so the plugin list can't drift between them.
from orchestrator.agents import _builtin_registry  # noqa: F401


logger = logging.getLogger(__name__)

DEFAULT_HOST: Final[str] = "127.0.0.1"
DEFAULT_PORT: Final[int] = 9191


class ThreadingHTTPServer(socketserver.ThreadingMixIn, HTTPServer):
    """Threaded HTTPServer so one slow client cannot block others."""
    daemon_threads = True
    allow_reuse_address = True


class GraphDashboardHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:  # quiet default log
        logger.debug("%s - %s", self.address_string(), format % args)

    def do_GET(self) -> None:  # noqa: N802 — BaseHTTPRequestHandler API
        parsed = urlsplit(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        if path == "/":
            self._serve_handler_result(graph_viewer_html.render_graph_page())
        elif path == "/editor":
            self._serve_handler_result(files_api.render_editor_page())
        elif path == "/help" or path == "/help/":
            self._serve_handler_result(help_html.render_help_page(""))
        elif path.startswith("/help/"):
            slug = path[len("/help/"):].strip("/")
            self._serve_handler_result(help_html.render_help_page(slug))
        elif path == "/design" or path == "/design/":
            self._serve_handler_result(design_html.render_design_page(""))
        elif path.startswith("/design/"):
            slug = unquote(path[len("/design/"):]).strip("/")
            self._serve_handler_result(design_html.render_design_page(slug))
        elif path.endswith("/annotations") and path.startswith("/api/graphs/"):
            # /api/graphs/<project>/annotations
            project = unquote(path[len("/api/graphs/"):-len("/annotations")])
            self._serve_handler_result(annotations_api.get_annotations(project))
        elif path == "/api/designs":
            self._serve_handler_result(designs_api.list_designs())
        elif path.startswith("/api/designs/"):
            slug = unquote(path[len("/api/designs/"):]).strip("/")
            self._serve_handler_result(designs_api.read_design(slug))
        elif path == "/api/graph/projects":
            self._serve_handler_result(graph_api.list_projects())
        elif path == "/api/graph/templates":
            self._serve_handler_result(graph_edit.list_templates())
        elif path == "/api/graph/snapshots":
            project = (query.get("project", [""])[0] or "").strip()
            if not project:
                self._serve_handler_result(_json_error(
                    400, "query param 'project' is required",
                ))
            else:
                self._serve_handler_result(graph_edit.list_snapshots(project))
        elif path == "/api/graph":
            project = (query.get("project", [""])[0] or "").strip()
            if not project:
                self._serve_handler_result(_json_error(
                    400, "query param 'project' is required",
                ))
            else:
                self._serve_handler_result(graph_api.get_graph(project))
        elif path == "/api/graph/events":
            project = (query.get("project", [""])[0] or "").strip()
            if not project:
                self._serve_handler_result(_json_error(
                    400, "query param 'project' is required",
                ))
            else:
                self._stream_graph_events(project)
        elif path == "/api/plugins":
            self._serve_handler_result(node_edit.list_plugins())
        elif path == "/api/files":
            self._serve_handler_result(files_api.list_files())
        elif path.startswith("/api/files/"):
            rel = unquote(path[len("/api/files/"):])
            self._serve_handler_result(files_api.read_file(rel))
        elif path.startswith("/api/plugins/export/"):
            rel = unquote(path[len("/api/plugins/export/"):])
            self._serve_handler_result(files_api.plugin_export(rel))
        elif path.startswith("/api/plugin-widgets/"):
            filename = path[len("/api/plugin-widgets/"):]
            self._serve_handler_result(node_edit.serve_widget(filename))
        elif path == "/api/repos/discover":
            self._serve_handler_result(repos_api.discover())
        elif path == "/api/fs/ls":
            target = (query.get("path", [""])[0] or "").strip() or None
            include_files = _truthy(query.get("include_files", ["0"])[0])
            recursive = _truthy(query.get("recursive", ["0"])[0])
            self._serve_handler_result(repos_api.list_directory(
                target,
                include_files=include_files,
                recursive=recursive,
            ))
        elif path == "/api/graph/watchdog-status":
            self._serve_handler_result(launch_api.status())
        elif path == "/api/watchdog/unit-status":
            self._serve_handler_result(watchdog_control.unit_status())
        elif path == "/api/watchdog/check":
            self._serve_handler_result(watchdog_control.check_watchdog())
        elif path == "/api/watchdog/journal":
            try:
                lines = int(query.get("lines", ["80"])[0])
            except ValueError:
                lines = 80
            self._serve_handler_result(watchdog_control.journal_tail(lines))
        elif path == "/connections":
            self._serve_handler_result(connections_html.render_connections_page())
        elif path == "/api/repositories":
            self._serve_handler_result(repositories_api.list_repositories())
        elif path == "/api/repositories/github":
            try:
                limit = int(query.get("limit", ["60"])[0])
            except ValueError:
                limit = 60
            self._serve_handler_result(
                repositories_api.list_github_repositories(limit))
        elif path == "/api/connections":
            self._serve_handler_result(connections_api.list_connections())
        elif path == "/api/work-orders":
            project = (query.get("project", [""])[0] or "").strip()
            if not project:
                self._serve_handler_result(_json_error(
                    400, "query param 'project' is required",
                ))
            else:
                self._serve_handler_result(
                    work_orders_api.list_work_orders(project),
                )
        elif path == "/api/runs":
            try:
                limit = int(query.get("limit", ["20"])[0])
            except ValueError:
                limit = 20
            self._serve_handler_result(runs_api.list_runs(limit=limit))
        elif path == "/api/activity":
            try:
                limit = int(query.get("limit", ["50"])[0])
            except ValueError:
                limit = 50
            self._serve_handler_result(activity_api.list_activity(limit=limit))
        elif path == "/api/runs/compare":
            left = (query.get("left", [""])[0] or "").strip()
            right = (query.get("right", [""])[0] or "").strip()
            if not left or not right:
                self._serve_handler_result(_json_error(
                    400, "query params 'left' and 'right' are required",
                ))
            else:
                self._serve_handler_result(runs_api.compare_runs(left, right))
        elif path.startswith("/api/runs/"):
            rest = path[len("/api/runs/"):]
            run_id, _, tail = rest.partition("/")
            if tail == "stream":
                self._serve_handler_result(runs_api.stream_run(run_id))
            elif tail == "nodes":
                self._serve_handler_result(runs_api.get_run_nodes(run_id))
            else:
                self._serve_handler_result(runs_api.get_run(run_id))
        else:
            self.send_error(404, "Not Found")

    def do_POST(self) -> None:  # noqa: N802 — BaseHTTPRequestHandler API
        if self._reject_bad_origin():
            return
        parsed = urlsplit(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        if path == "/api/plugins/scaffold":
            body = self._read_json_body()
            if body is None:
                return
            self._serve_handler_result(files_api.scaffold_plugin(body))
            return
        if path == "/api/plugins/validate":
            body = self._read_json_body()
            if body is None:
                return
            self._serve_handler_result(files_api.plugin_validate(body))
            return
        if path == "/api/plugins/test":
            body = self._read_json_body()
            if body is None:
                return
            self._serve_handler_result(files_api.plugin_test(body))
            return
        if path == "/api/plugins/reload":
            self._serve_handler_result(files_api.plugin_reload())
            return
        if path == "/api/plugins/import":
            body = self._read_json_body()
            if body is None:
                return
            self._serve_handler_result(files_api.plugin_import(body))
            return
        for action in ("rename", "duplicate", "archive", "delete"):
            if path == f"/api/plugins/{action}":
                body = self._read_json_body()
                if body is None:
                    return
                self._serve_handler_result(files_api.plugin_lifecycle(action, body))
                return

        # Design docs are markdown, posted as plain text like the editor's.
        if path.startswith("/api/designs/"):
            slug = unquote(path[len("/api/designs/"):]).strip("/")
            length = int(self.headers.get("Content-Length") or 0)
            if length > 1_000_000:
                self._serve_handler_result(_json_error(413, "body too large"))
                return
            raw = self.rfile.read(length) if length > 0 else b""
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                self._serve_handler_result(_json_error(400, f"invalid UTF-8: {exc}"))
                return
            self._serve_handler_result(designs_api.write_design(slug, text))
            return

        # Monaco editor writes plain text, not JSON.
        if path.startswith("/api/files/"):
            rel = unquote(path[len("/api/files/"):])
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length > 0 else b""
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                self._serve_handler_result(_json_error(400, f"invalid UTF-8: {exc}"))
                return
            self._serve_handler_result(files_api.write_file(rel, text))
            return

        body = self._read_json_body()
        if body is None:
            return  # error already sent

        if path == "/api/graph/node/save":
            project = (query.get("project", [""])[0] or "").strip()
            if not project:
                self._serve_handler_result(_json_error(
                    400, "query param 'project' is required",
                ))
            else:
                self._serve_handler_result(node_edit.save_node(project, body))
        elif path == "/api/connections/test":
            self._serve_handler_result(
                connections_api.test_connection(str((body or {}).get("id") or "")),
            )
        elif path == "/api/connections/secret":
            self._serve_handler_result(connections_api.save_secret(body or {}))
        elif path == "/api/connections/secret/clear":
            self._serve_handler_result(connections_api.clear_secret(body or {}))
        elif path == "/api/repositories/add":
            self._serve_handler_result(repositories_api.add_repository(body or {}))
        elif path == "/api/repositories/remove":
            self._serve_handler_result(repositories_api.remove_repository(body or {}))
        elif path == "/api/repositories/test":
            self._serve_handler_result(repositories_api.test_repository(body or {}))
        elif path == "/api/repositories/clone":
            self._serve_handler_result(repositories_api.clone_repository(body or {}))
        elif path == "/api/connections/add":
            self._serve_handler_result(connections_api.add_connection(body or {}))
        elif path == "/api/connections/remove":
            self._serve_handler_result(connections_api.remove_connection(body or {}))
        elif path == "/api/connections/login":
            self._serve_handler_result(connections_api.start_login(body or {}))
        elif path == "/api/connections/models":
            self._serve_handler_result(connections_api.set_model_profile(body or {}))
        elif path == "/api/connections/models/remove":
            self._serve_handler_result(connections_api.remove_model_profile(body or {}))
        elif path == "/api/work-orders/new":
            project = (query.get("project", [""])[0] or "").strip()
            if not project:
                self._serve_handler_result(_json_error(
                    400, "query param 'project' is required",
                ))
            else:
                self._serve_handler_result(
                    work_orders_api.create_work_order(project, body),
                )
        elif path == "/api/work-orders/answer":
            project = (query.get("project", [""])[0] or "").strip()
            if not project:
                self._serve_handler_result(_json_error(
                    400, "query param 'project' is required",
                ))
            else:
                self._serve_handler_result(
                    work_orders_api.answer_work_order(project, body),
                )
        elif path == "/api/graph/project/save":
            project = (query.get("project", [""])[0] or "").strip()
            if not project:
                self._serve_handler_result(_json_error(
                    400, "query param 'project' is required",
                ))
            else:
                self._serve_handler_result(
                    graph_edit.save_project_settings(project, body),
                )
        elif path == "/api/graph/project/activate":
            project = (query.get("project", [""])[0] or "").strip()
            if not project:
                self._serve_handler_result(_json_error(
                    400, "query param 'project' is required",
                ))
            else:
                self._serve_handler_result(graph_edit.activate_project(project))
        elif path == "/api/graph/snapshots":
            project = (query.get("project", [""])[0] or "").strip()
            if not project:
                self._serve_handler_result(_json_error(
                    400, "query param 'project' is required",
                ))
            else:
                self._serve_handler_result(graph_edit.create_snapshot(project, body))
        elif path == "/api/graph/snapshots/restore":
            project = (query.get("project", [""])[0] or "").strip()
            if not project:
                self._serve_handler_result(_json_error(
                    400, "query param 'project' is required",
                ))
            else:
                self._serve_handler_result(graph_edit.restore_snapshot(project, body))
        elif path == "/api/graph/launch":
            project_raw = (query.get("project", [""])[0] or "").strip()
            launch_project = project_raw if project_raw else None
            reason = body.get("reason", "dashboard-click")
            task_md = body.get("task_md") or None
            repo_path = body.get("repo_path") or None
            if not isinstance(reason, str):
                self._serve_handler_result(_json_error(400, "reason must be a string"))
                return
            if task_md is not None and not isinstance(task_md, str):
                self._serve_handler_result(_json_error(400, "task_md must be a string"))
                return
            if repo_path is not None and not isinstance(repo_path, str):
                self._serve_handler_result(_json_error(400, "repo_path must be a string"))
                return
            self._serve_handler_result(launch_api.launch(
                project=launch_project, reason=reason,
                task_md=task_md, repo_path=repo_path,
            ))
        elif path == "/api/graph/abort":
            self._serve_handler_result(launch_api.abort())
        elif path == "/api/watchdog/start":
            self._serve_handler_result(watchdog_control.start_watchdog())
        elif path == "/api/watchdog/stop":
            self._serve_handler_result(watchdog_control.stop_watchdog())
        elif path == "/api/watchdog/reload-plugins":
            self._serve_handler_result(launch_api.reload_plugins())
        elif path == "/api/watchdog/stop-orphans":
            self._serve_handler_result(watchdog_control.stop_orphan_watchdogs())
        elif path == "/api/projects":
            self._serve_handler_result(graph_edit.create_project(body))
        elif path == "/api/graph/templates":
            self._serve_handler_result(graph_edit.save_template(body))
        elif path.endswith("/annotations") and path.startswith("/api/graphs/"):
            # /api/graphs/<project>/annotations — notes + tier groups.
            # Touches graph.extensions only; nodes and edges are untouched.
            project = unquote(path[len("/api/graphs/"):-len("/annotations")])
            self._serve_handler_result(
                annotations_api.save_annotations(project, body),
            )
        elif path.endswith("/layout") and path.startswith("/api/graphs/"):
            # /api/graphs/<project>/layout
            project = path[len("/api/graphs/"):-len("/layout")]
            self._serve_handler_result(
                graph_edit.save_graph_layout(project, body),
            )
        elif path.endswith("/nodes") and path.startswith("/api/graphs/"):
            # /api/graphs/<project>/nodes
            project = path[len("/api/graphs/"):-len("/nodes")]
            self._serve_handler_result(graph_edit.add_node(project, body))
        else:
            self.send_error(404, "Not Found")

    def do_DELETE(self) -> None:  # noqa: N802 — BaseHTTPRequestHandler API
        if self._reject_bad_origin():
            return
        parsed = urlsplit(self.path)
        path = parsed.path

        # /api/graphs/<project>/nodes/<node_id>
        prefix = "/api/graphs/"
        suffix_marker = "/nodes/"
        if path.startswith(prefix) and suffix_marker in path[len(prefix):]:
            rest = path[len(prefix):]
            project, _, node_id = rest.partition(suffix_marker)
            if project and node_id:
                self._serve_handler_result(
                    graph_edit.delete_node(project, node_id),
                )
                return
        self.send_error(404, "Not Found")

    def _read_json_body(self) -> dict | None:
        raw_length = self.headers.get("Content-Length")
        try:
            length = int(raw_length or 0)
        except (TypeError, ValueError):
            self._serve_handler_result(_json_error(400, "invalid Content-Length"))
            return None
        if length <= 0:
            return {}  # empty body is fine for parameterless POSTs (abort, etc.)
        if length > 1_000_000:
            self._serve_handler_result(_json_error(413, "body too large"))
            return None
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            self._serve_handler_result(_json_error(400, f"invalid JSON: {exc}"))
            return None
        if not isinstance(data, dict):
            self._serve_handler_result(_json_error(400, "body must be a JSON object"))
            return None
        return data

    def _reject_bad_origin(self) -> bool:
        """CSRF guardrail for powerful local-only mutating endpoints.

        Browser requests without an Origin header are allowed (same-origin form
        posts, curl, tests). If Origin is present, it must target this local
        dashboard host.
        """
        origin = self.headers.get("Origin")
        if not origin:
            return False
        allowed = {
            f"http://{self.headers.get('Host', '')}",
            f"https://{self.headers.get('Host', '')}",
        }
        if origin in allowed:
            return False
        self._serve_handler_result(_json_error(403, "origin not allowed"))
        return True

    def _serve_handler_result(
        self, result: tuple[int, dict, bytes],
    ) -> None:
        status, headers, body = result
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _stream_graph_events(self, project: str) -> None:
        """Server-Sent Events stream for graph_saved updates.

        Subscribes a closure to HookEvent.GRAPH_SAVED, writes one SSE
        event per save matching the requested project. Sends a keepalive
        comment every 15s so the connection doesn't get reaped by
        intermediaries. Unregisters on client disconnect.
        """
        import json as _json
        import queue as _queue
        from orchestrator.hooks import HookEvent, hook, unregister

        events: _queue.Queue = _queue.Queue()

        def _on_graph_saved(*, project_name: str, **_) -> None:
            if project_name == project:
                events.put({"project": project_name})

        # Register the closure (priority 0, fires after engine hooks).
        hook(HookEvent.GRAPH_SAVED)(_on_graph_saved)

        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            # Initial comment so client knows the stream is live.
            self.wfile.write(b": connected\n\n")
            self.wfile.flush()
            while True:
                try:
                    payload = events.get(timeout=15.0)
                    msg = (
                        "event: graph_saved\n"
                        f"data: {_json.dumps(payload)}\n\n"
                    ).encode("utf-8")
                    self.wfile.write(msg)
                    self.wfile.flush()
                except _queue.Empty:
                    # Keepalive comment so proxies don't drop the connection.
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            # Client went away; nothing to clean up beyond the hook.
            pass
        finally:
            unregister(HookEvent.GRAPH_SAVED, _on_graph_saved)


def _json_error(status: int, message: str) -> tuple[int, dict, bytes]:
    body = json.dumps({"error": message}).encode("utf-8")
    return status, {
        "Content-Type": "application/json; charset=utf-8",
        "Content-Length": str(len(body)),
    }, body


def _truthy(value: str) -> bool:
    return value.strip().lower() in {"1", "true", "yes", "on"}


def run(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> None:
    from orchestrator import _plugin_pack_watcher, secrets_store

    # Stored API keys become environment variables before anything runs, so
    # every agent subprocess inherits them exactly as if they had been
    # exported by hand. Names are logged; values never are.
    secrets_store.load_into_environ()
    _plugin_pack_watcher.start(source="graph_dashboard")
    server = ThreadingHTTPServer((host, port), GraphDashboardHandler)
    logger.info("Graph dashboard serving on http://%s:%d", host, port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logger.info("Graph dashboard shutting down")
    finally:
        server.server_close()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Orchestrator graph dashboard HTTP server",
    )
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument(
        "--log-level", default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
    )
    args = parser.parse_args()
    logging.basicConfig(
        level=args.log_level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    run(host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
