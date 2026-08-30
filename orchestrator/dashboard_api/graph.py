"""PO-10 — dashboard graph view (read-only).

Two handlers that serve the /graph page:
  - list_projects: GET /api/graph/projects → [{name, display_name, active}]
  - get_graph:     GET /api/graph?project=<name> → Vue Flow shape

The Vue Flow shape is the on-the-wire JSON the frontend consumes;
it differs from graph_schema.graph_to_dict (the storage shape) by
exposing Vue Flow's node/edge field names (``source``, ``target``,
``position``, ``data``) and keeping the raw ProjectGraph under
``raw`` for the side panel to display config as-is.

Editing happens in PO-11+; this module never mutates.
"""
from __future__ import annotations

import json
import logging

from orchestrator.graph_schema import graph_to_dict
from orchestrator.modes.project_registry import (
    ProjectNotFoundError,
    ProjectRegistry,
)


logger = logging.getLogger(__name__)


# Role → (background, border) colors for Vue Flow's built-in default node.
# Using inline node.style avoids needing a custom nodeTypes component,
# which — when mismatched — triggers a Vue Flow warning path that crashes
# in-browser (ReferenceError: process is not defined, 2026-04-19).
_ROLE_STYLES: dict[str, dict[str, str]] = {
    "supervisor":       {"background": "#fff3bf", "borderColor": "#f0c316"},
    "router":           {"background": "#d3f9d8", "borderColor": "#37b24d"},
    "scanner":          {"background": "#ffe3e3", "borderColor": "#e03131"},
    "reviewer":         {"background": "#d0ebff", "borderColor": "#1c7ed6"},
    "implementer":      {"background": "#e5dbff", "borderColor": "#7048e8"},
    "halt_detector":    {"background": "#dee2e6", "borderColor": "#495057"},
    "budget_enforcer":  {"background": "#fff4e6", "borderColor": "#f76707"},
}
_DEFAULT_STYLE = {"background": "#f8f9fa", "borderColor": "#adb5bd"}


def _style_for(role: str) -> dict[str, str]:
    base = dict(_ROLE_STYLES.get(role, _DEFAULT_STYLE))
    base["borderWidth"] = "2px"
    base["borderStyle"] = "solid"
    return base


def _json(status: int, payload: dict | list) -> tuple[int, dict, bytes]:
    body = json.dumps(payload).encode("utf-8")
    return status, {
        "Content-Type": "application/json; charset=utf-8",
        "Content-Length": str(len(body)),
    }, body


def list_projects() -> tuple[int, dict, bytes]:
    """GET /api/graph/projects — list every project + mark the active one."""
    registry = ProjectRegistry()
    try:
        names = registry.list_projects()
        active = registry.active_project_name()
        items = []
        for name in names:
            display_name = name
            try:
                graph = registry.load_project(name)
                display_name = graph.project.display_name or name
            except Exception:
                logger.exception("failed to read project %s for display_name", name)
            items.append({
                "name": name,
                "display_name": display_name,
                "active": name == active,
            })
        return _json(200, {"projects": items, "active": active})
    except Exception as exc:
        logger.exception("list_projects failed")
        return _json(500, {"error": f"{type(exc).__name__}: {exc}"})


def get_graph(project_name: str) -> tuple[int, dict, bytes]:
    """GET /api/graph?project=<name> — ProjectGraph in Vue Flow shape.

    Response body::

        {
          "project": {"name", "display_name"},
          "nodes":   [{"id", "type": "role_<role>", "position": {"x","y"},
                       "data": {"role", "kind", "label"}}],
          "edges":   [{"id": "<from>-><to>", "source", "target",
                       "type": "smoothstep", "label": "<when_target?>"}],
          "raw":     <storage-shape graph_to_dict output>
        }
    """
    registry = ProjectRegistry()
    try:
        graph = registry.load_project(project_name)
    except ProjectNotFoundError:
        return _json(404, {"error": f"project {project_name!r} not found"})
    except Exception as exc:
        logger.exception("load_project %s failed", project_name)
        return _json(500, {"error": f"{type(exc).__name__}: {exc}"})

    nodes_vf = []
    for node in graph.nodes:
        pos = node.ui.position
        display_label = node.id
        configured_label = node.config.get("label")
        if isinstance(configured_label, str) and configured_label.strip():
            display_label = configured_label.strip()
        nodes_vf.append({
            "id": node.id,
            "position": {"x": pos.x, "y": pos.y},
            "targetPosition": "left",
            "sourcePosition": "right",
            "style": _style_for(node.role),
            "data": {
                "role": node.role,
                "kind": node.kind,
                "label": f"{display_label}\n({node.role} · {node.kind})",
            },
        })

    edges_vf = []
    for edge in graph.edges:
        edge_id = f"{edge.from_id}->{edge.to_id}"
        if edge.when_target is not None:
            edge_id = f"{edge_id}@{edge.when_target}"
        edges_vf.append({
            "id": edge_id,
            "source": edge.from_id,
            "target": edge.to_id,
            "type": "smoothstep",
            "label": edge.when_target or "",
            "required": edge.required,
            "merge_policy": edge.merge_policy,
            "transform": edge.transform,
            "metadata": edge.metadata,
        })

    payload = {
        "project": {
            "name": graph.project.name,
            "display_name": graph.project.display_name or graph.project.name,
        },
        "nodes": nodes_vf,
        "edges": edges_vf,
        "raw": graph_to_dict(graph),
    }
    return _json(200, payload)
