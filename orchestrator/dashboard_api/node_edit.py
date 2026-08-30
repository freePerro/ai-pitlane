"""PO-11 S3 — dashboard backend for editing nodes.

Three handlers:

  save_node(project, node_id, body)   → POST /api/graph/node/save
  list_plugins()                      → GET  /api/plugins
  serve_widget(filename)              → GET  /api/plugin-widgets/<file>

save_node mutates a node's editable fields in the project graph,
runs validate_graph via ProjectRegistry.save_project (which does atomic
write), then git-adds + git-commits the graph file.

list_plugins returns every registered (role, kind) with its config_schema
plus a has_widget flag (does the plugin directory contain a matching
*.widget.js?).

serve_widget returns the ES-module JS text. Path-validated to the two
plugin directories; any other path (traversal, absolute, etc.) 403s.
"""
from __future__ import annotations

import dataclasses
import json
import logging
import os
import subprocess
from pathlib import Path

from orchestrator.agents import _REGISTRY
from orchestrator.agents.schema_glossary import enrich_config_schema
from orchestrator.graph_schema import (
    Edge,
    GraphValidationError,
    Position,
    UIHints,
)
from orchestrator.modes.project_registry import (
    ProjectNotFoundError,
    ProjectRegistry,
)
from orchestrator.paths import PATHS


logger = logging.getLogger(__name__)

_REPO_ROOT = PATHS.workspace_root
_PLUGIN_DIRS = PATHS.builtin_widget_dirs


def _json(status: int, payload) -> tuple[int, dict, bytes]:
    body = json.dumps(payload).encode("utf-8")
    return status, {
        "Content-Type": "application/json; charset=utf-8",
        "Content-Length": str(len(body)),
    }, body


def _text(status: int, body: bytes, ctype: str) -> tuple[int, dict, bytes]:
    return status, {
        "Content-Type": ctype,
        "Content-Length": str(len(body)),
    }, body


# ── save_node ────────────────────────────────────────────────────────


def save_node(project_name: str, body: dict) -> tuple[int, dict, bytes]:
    """POST /api/graph/node/save — update one node's editable fields.

    Body: {node_id: str, id?: str, role?: str, kind?: str,
           config?: dict, metadata?: dict, ui?: dict}
    Only the fields present in the body are replaced; omitted fields
    keep their current values. The whole graph is re-validated before
    write, so a bad edit rejects cleanly and the file is unchanged.
    """
    node_id = body.get("node_id")
    if not node_id:
        return _json(400, {"error": "node_id required"})

    registry = ProjectRegistry()
    try:
        graph = registry.load_project(project_name)
    except ProjectNotFoundError:
        return _json(404, {"error": f"project {project_name!r} not found"})

    target_idx = next(
        (i for i, n in enumerate(graph.nodes) if n.id == node_id), None,
    )
    if target_idx is None:
        return _json(404, {"error": f"node {node_id!r} not found"})

    old_node = graph.nodes[target_idx]
    requested_id = body.get("id", old_node.id)
    if not isinstance(requested_id, str) or not requested_id.strip():
        return _json(400, {"error": "id must be a non-empty string"})
    new_id = requested_id.strip()
    if new_id != old_node.id and any(n.id == new_id for n in graph.nodes):
        return _json(400, {"error": f"node id {new_id!r} already exists"})

    replaced_fields: dict = {}
    if "id" in body:
        replaced_fields["id"] = new_id
    if "role" in body:
        if not isinstance(body["role"], str) or not body["role"].strip():
            return _json(400, {"error": "role must be a non-empty string"})
        replaced_fields["role"] = body["role"].strip()
    if "kind" in body:
        if not isinstance(body["kind"], str) or not body["kind"].strip():
            return _json(400, {"error": "kind must be a non-empty string"})
        replaced_fields["kind"] = body["kind"].strip()
    if "config" in body:
        if not isinstance(body["config"], dict):
            return _json(400, {"error": "config must be an object"})
        replaced_fields["config"] = body["config"]
    if "metadata" in body:
        if not isinstance(body["metadata"], dict):
            return _json(400, {"error": "metadata must be an object"})
        replaced_fields["metadata"] = body["metadata"]
    if "ui" in body:
        ui_dict = body["ui"]
        if not isinstance(ui_dict, dict):
            return _json(400, {"error": "ui must be an object"})
        pos_in = ui_dict.get("position", {}) or {}
        try:
            new_pos = Position(
                x=float(pos_in.get("x", old_node.ui.position.x)),
                y=float(pos_in.get("y", old_node.ui.position.y)),
            )
        except (TypeError, ValueError) as exc:
            return _json(400, {"error": f"bad ui.position: {exc}"})
        replaced_fields["ui"] = UIHints(
            position=new_pos,
            color=ui_dict.get("color", old_node.ui.color),
            icon=ui_dict.get("icon", old_node.ui.icon),
            group=ui_dict.get("group", old_node.ui.group),
        )

    if not replaced_fields:
        return _json(400, {
            "error": "nothing to update (need id, role, kind, config, metadata, or ui)",
        })

    new_node = dataclasses.replace(old_node, **replaced_fields)
    new_nodes = list(graph.nodes)
    new_nodes[target_idx] = new_node
    new_edges = list(graph.edges)
    if new_node.id != old_node.id:
        new_edges = [
            Edge(
                from_id=new_node.id if e.from_id == old_node.id else e.from_id,
                to_id=new_node.id if e.to_id == old_node.id else e.to_id,
                when_target=e.when_target,
                required=e.required,
                merge_policy=e.merge_policy,
                transform=e.transform,
                metadata=e.metadata,
            )
            for e in graph.edges
        ]
    new_graph = dataclasses.replace(graph, nodes=new_nodes, edges=new_edges)

    try:
        registry.save_project(new_graph)
    except GraphValidationError as exc:
        return _json(400, {"error": f"validation failed: {exc}"})
    except Exception as exc:
        logger.exception("save_project failed")
        return _json(500, {"error": f"{type(exc).__name__}: {exc}"})

    commit_sha = _git_commit(
        registry.projects_dir / f"{project_name}.graph.json",
        message=f"dashboard: update node {node_id} in {project_name}",
    )
    return _json(200, {
        "ok": True,
        "node_id": new_node.id,
        "previous_node_id": old_node.id,
        "project": project_name,
        "commit_sha": commit_sha,
    })


_AUTOCOMMIT_ENV = "ORCHESTRATOR_GRAPH_AUTOCOMMIT"


def _autocommit_enabled() -> bool:
    """Auto-commit runs by default. Set ORCHESTRATOR_GRAPH_AUTOCOMMIT=0
    (or false/no/off) to skip it — useful in a worker worktree where an
    unrelated dirty state could make pre-commit hooks reject the save."""
    val = os.environ.get(_AUTOCOMMIT_ENV, "1").strip().lower()
    return val not in ("0", "false", "no", "off", "")


def _git_commit(target: Path, message: str) -> str:
    """Best-effort git add + commit. Returns the HEAD sha on success,
    empty string on failure OR when autocommit is disabled via env var
    (failure is logged, not raised — save_node already succeeded on disk)."""
    if not _autocommit_enabled():
        logger.info(
            "git autocommit disabled via %s; graph save on disk only",
            _AUTOCOMMIT_ENV,
        )
        return ""
    try:
        rel = target.relative_to(_REPO_ROOT)
    except ValueError:
        logger.warning("target %s outside repo %s, skipping commit",
                       target, _REPO_ROOT)
        return ""
    try:
        add = subprocess.run(
            ["git", "add", str(rel)],
            cwd=_REPO_ROOT, capture_output=True, text=True,
            timeout=10, check=False,
        )
        if add.returncode != 0:
            logger.warning("git add failed: %s", add.stderr.strip())
            return ""
        commit = subprocess.run(
            ["git", "commit", "-m", message,
             "--author", "dashboard <dashboard@local>"],
            cwd=_REPO_ROOT, capture_output=True, text=True,
            timeout=30, check=False,
        )
        if commit.returncode != 0:
            # Common: no-op commit when nothing staged changed
            logger.info("git commit skipped: %s", commit.stdout.strip())
            return ""
        sha = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=_REPO_ROOT, capture_output=True, text=True,
            timeout=10, check=False,
        )
        return sha.stdout.strip() if sha.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("git error: %s", exc)
        return ""


# ── list_plugins ─────────────────────────────────────────────────────


def _offer_user_connections(schema: dict) -> dict:
    """Add the user's own connections as ``x-presets`` on endpoint/model.

    ``x-presets`` fills a field without restricting it — the same convention
    ``cli_cmd`` uses — so a hand-typed URL still works. A plugin that already
    ships presets keeps them and gains these after.
    """
    properties = (schema or {}).get("properties")
    if not isinstance(properties, dict) or "endpoint" not in properties:
        return schema
    try:
        from orchestrator import connection_store

        presets = connection_store.endpoint_presets()
    except Exception:  # noqa: BLE001 — a bad store must not blank the palette
        return schema
    if not presets:
        return schema

    field = properties.get("endpoint")
    if not isinstance(field, dict):
        return schema
    existing = list(field.get("x-presets") or [])
    known = {p.get("value") for p in existing if isinstance(p, dict)}
    for preset in presets:
        if preset["value"] not in known:
            existing.append({"label": preset["label"], "value": preset["value"]})
    field["x-presets"] = existing

    # Models too, when a connection named one — otherwise you pick the right
    # endpoint and are still left guessing the model string.
    models = [p for p in presets if p.get("model")]
    model_field = properties.get("model")
    if models and isinstance(model_field, dict):
        entries = list(model_field.get("x-presets") or [])
        seen = {p.get("value") for p in entries if isinstance(p, dict)}
        for preset in models:
            if preset["model"] not in seen:
                entries.append({
                    "label": f"{preset['model']} ({preset['label'].split(' — ')[0]})",
                    "value": preset["model"],
                })
        model_field["x-presets"] = entries
    return schema


def _offer_registered_repos(schema: dict) -> dict:
    """Registered repositories become choices on any ``repo_path`` field.

    The same reason connections are offered on ``endpoint``: a path you have
    to retype is a path you get wrong.
    """
    properties = (schema or {}).get("properties")
    if not isinstance(properties, dict):
        return schema
    field = properties.get("repo_path")
    if not isinstance(field, dict):
        return schema
    try:
        from orchestrator import repo_store

        presets = repo_store.repo_presets()
    except Exception:  # noqa: BLE001 — a bad store must not blank the palette
        return schema
    if not presets:
        return schema
    entries = list(field.get("x-presets") or [])
    known = {p.get("value") for p in entries if isinstance(p, dict)}
    for preset in presets:
        if preset["value"] not in known:
            entries.append(preset)
    field["x-presets"] = entries
    return schema


def list_plugins() -> tuple[int, dict, bytes]:
    """GET /api/plugins — every registered (role, kind) + schema + widget flag."""
    items = []
    for (role, kind), cls in sorted(_REGISTRY.items()):
        schema_getter = getattr(cls, "config_schema", None)
        schema = schema_getter() if callable(schema_getter) else {}
        # ERG-1 S4: fill missing descriptions from the shared glossary and
        # mark infrastructure keys, so a form can collapse plumbing under
        # "Advanced" instead of showing a vLLM URL above the field that
        # says what the node is for.
        schema = enrich_config_schema(schema)
        # A connection you added on the Connections page becomes a choice
        # here. Without this the page would let you record a provider and
        # then leave you to paste its URL into every node by hand, which is
        # the difference between a feature and a form.
        schema = _offer_user_connections(schema)
        schema = _offer_registered_repos(schema)
        widget_name = schema.get("$widget") if isinstance(schema, dict) else None
        has_widget = bool(widget_name and _find_widget(widget_name))
        output_getter = getattr(cls, "output_schema", None)
        try:
            output_schema = output_getter() if callable(output_getter) else {}
        except Exception:  # noqa: BLE001 — a broken plugin must not blank the list
            output_schema = {}
        items.append({
            "role": role,
            "kind": kind,
            "class": f"{cls.__module__}.{cls.__name__}",
            "config_schema": schema,
            # ERG-1 S2: what this plugin declares it emits, so an editor can
            # offer ${...} completion and refuse an unresolvable wire.
            "output_schema": output_schema if isinstance(output_schema, dict) else {},
            "widget": widget_name if has_widget else None,
        })
    return _json(200, {"plugins": items})


# ── serve_widget ─────────────────────────────────────────────────────


def _find_widget(filename: str) -> Path | None:
    """Resolve a plugin-widget filename to a real path inside one of
    the plugin dirs. Rejects traversal / absolute / non-widget.js."""
    if not filename or "/" in filename or "\\" in filename:
        return None
    if not filename.endswith(".widget.js"):
        return None
    if ".." in filename:
        return None
    for root in _PLUGIN_DIRS:
        candidate = (root / filename).resolve()
        # Resolved path must be a direct child of an allowed plugin dir.
        try:
            if candidate.parent == root.resolve() and candidate.exists():
                return candidate
        except OSError:
            continue
    return None


def serve_widget(filename: str) -> tuple[int, dict, bytes]:
    """GET /api/plugin-widgets/<filename> — returns the JS file."""
    target = _find_widget(filename)
    if target is None:
        return _json(404, {"error": f"widget {filename!r} not found"})
    try:
        body = target.read_bytes()
    except OSError as exc:
        return _json(500, {"error": f"read failed: {exc}"})
    return _text(200, body, "application/javascript; charset=utf-8")
