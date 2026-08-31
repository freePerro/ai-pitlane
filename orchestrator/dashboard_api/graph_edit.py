"""PO-13 — drag-drop graph composition backend.

Three handlers that mutate a project graph:
  - save_graph_layout: bulk-update node positions + edge set
  - add_node: append a new node to the graph
  - delete_node: remove a node + any edges referencing it

Every mutation goes through ProjectRegistry.save_project which
validates against the schema + atomic-writes. Frozen dataclasses
rebuilt via ``dataclasses.replace``.
"""
from __future__ import annotations

import dataclasses
import json
import logging
import re
from datetime import datetime, timezone

from orchestrator.graph_schema import (
    ANNOTATIONS_KEY,
    Edge,
    GraphValidationError,
    Node,
    Position,
    UIHints,
    prune_members,
    _graph_from_dict,
    graph_to_dict,
    validate_graph,
)
from orchestrator.modes.project_registry import (
    ProjectNotFoundError,
    ProjectRegistry,
)
from orchestrator.paths import PATHS

logger = logging.getLogger(__name__)
_TEMPLATE_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,47}$")
_TEMPLATES_DIR = PATHS.operations_dir / "graph_templates"
_SNAPSHOTS_DIR = PATHS.operations_dir / "graph_snapshots"


def _effective_merge_policy(raw: str | None) -> str:
    """Normalize edge merge policy to runtime default when omitted."""
    return raw or "concat"


def _validate_merge_policy_consistency(edges: list[Edge]) -> str | None:
    """Return an error message when a target node mixes merge policies.

    Guardrail: fan-in to one target should use a single merge policy so
    operators get deterministic, easy-to-reason-about behavior.
    """
    by_target: dict[str, set[str]] = {}
    for e in edges:
        by_target.setdefault(e.to_id, set()).add(
            _effective_merge_policy(e.merge_policy),
        )
    for to_id, policies in by_target.items():
        if len(policies) > 1:
            joined = ", ".join(sorted(policies))
            return (
                f"target node {to_id!r} has mixed merge_policy values "
                f"({joined}); pick one policy per fan-in target"
            )
    return None


def _json(status: int, payload: dict) -> tuple[int, dict, bytes]:
    body = json.dumps(payload).encode("utf-8")
    return status, {
        "Content-Type": "application/json; charset=utf-8",
        "Content-Length": str(len(body)),
    }, body


def _template_path(name: str):
    return _TEMPLATES_DIR / f"{name}.json"


def _snapshot_dir(project_name: str):
    return _SNAPSHOTS_DIR / project_name


def _snapshot_path(project_name: str, snapshot_id: str):
    return _snapshot_dir(project_name) / f"{snapshot_id}.json"


def _safe_snapshot_id(value: str) -> str:
    return re.sub(r"[^0-9A-Za-z_.-]+", "_", value).strip("._")[:80]


def _write_snapshot(project_name: str, reason: str, graph=None) -> dict:
    """Persist a restorable copy of a project graph before mutation."""
    registry = ProjectRegistry()
    if graph is None:
        graph = registry.load_project(project_name)
    now = datetime.now(timezone.utc)
    snapshot_id = _safe_snapshot_id(
        f"{now.strftime('%Y%m%dT%H%M%S%fZ')}-{reason or 'manual'}",
    )
    payload = {
        "id": snapshot_id,
        "project": project_name,
        "reason": reason or "manual",
        "created_at": now.isoformat(),
        "graph": graph_to_dict(graph),
    }
    target_dir = _snapshot_dir(project_name)
    target_dir.mkdir(parents=True, exist_ok=True)
    _snapshot_path(project_name, snapshot_id).write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return {
        "id": snapshot_id,
        "project": project_name,
        "reason": payload["reason"],
        "created_at": payload["created_at"],
    }


def list_snapshots(project_name: str) -> tuple[int, dict, bytes]:
    """GET /api/graph/snapshots?project=<n> — project graph history."""
    try:
        rows = []
        snap_dir = _snapshot_dir(project_name)
        if snap_dir.exists():
            for path in sorted(snap_dir.glob("*.json"), reverse=True):
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                rows.append({
                    "id": data.get("id") or path.stem,
                    "project": data.get("project") or project_name,
                    "reason": data.get("reason") or "",
                    "created_at": data.get("created_at"),
                    "nodes": len((data.get("graph") or {}).get("nodes") or []),
                    "edges": len((data.get("graph") or {}).get("edges") or []),
                })
        return _json(200, {"snapshots": rows[:50]})
    except Exception as exc:
        logger.exception("list_snapshots failed")
        return _json(500, {"error": f"{type(exc).__name__}: {exc}"})


def create_snapshot(project_name: str, body: dict) -> tuple[int, dict, bytes]:
    """POST /api/graph/snapshots?project=<n> — manual graph checkpoint."""
    try:
        reason = str(body.get("reason") or "manual")
        snapshot = _write_snapshot(project_name, reason)
        return _json(200, {"ok": True, "snapshot": snapshot})
    except ProjectNotFoundError:
        return _json(404, {"error": f"project {project_name} not found"})
    except Exception as exc:
        logger.exception("create_snapshot failed")
        return _json(500, {"error": f"{type(exc).__name__}: {exc}"})


def restore_snapshot(project_name: str, body: dict) -> tuple[int, dict, bytes]:
    """POST /api/graph/snapshots/restore?project=<n> — rollback graph."""
    snapshot_id = str(body.get("snapshot_id") or "").strip()
    if not snapshot_id:
        return _json(400, {"error": "snapshot_id is required"})
    snapshot_id = _safe_snapshot_id(snapshot_id)
    path = _snapshot_path(project_name, snapshot_id)
    if not path.exists():
        return _json(404, {"error": f"snapshot {snapshot_id!r} not found"})
    registry = ProjectRegistry()
    try:
        current = registry.load_project(project_name)
        _write_snapshot(project_name, f"pre_restore_{snapshot_id}", current)
        payload = json.loads(path.read_text(encoding="utf-8"))
        graph_data = payload.get("graph")
        if not isinstance(graph_data, dict):
            return _json(400, {"error": "snapshot has no graph payload"})
        graph_data["project"] = {
            **(graph_data.get("project") or {}),
            "name": project_name,
        }
        graph = _graph_from_dict(graph_data)
        validate_graph(graph)
        registry.save_project(graph)
        return _json(200, {"ok": True, "restored": snapshot_id, "project": project_name})
    except ProjectNotFoundError:
        return _json(404, {"error": f"project {project_name} not found"})
    except (GraphValidationError, json.JSONDecodeError) as exc:
        return _json(400, {"error": str(exc)})
    except Exception as exc:
        logger.exception("restore_snapshot failed")
        return _json(500, {"error": f"{type(exc).__name__}: {exc}"})


def list_templates() -> tuple[int, dict, bytes]:
    """GET /api/graph/templates — list saved graph templates."""
    try:
        templates = []
        if _TEMPLATES_DIR.exists():
            for path in sorted(_TEMPLATES_DIR.glob("*.json")):
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                templates.append({
                    "name": data.get("name") or path.stem,
                    "display_name": data.get("display_name") or data.get("name") or path.stem,
                    "description": data.get("description") or "",
                    "created_at": data.get("created_at"),
                    "nodes": data.get("nodes") or [],
                    "edges": data.get("edges") or [],
                })
        return _json(200, {"templates": templates})
    except Exception as exc:
        logger.exception("list_templates failed")
        return _json(500, {"error": f"{type(exc).__name__}: {exc}"})


def save_template(body: dict) -> tuple[int, dict, bytes]:
    """POST /api/graph/templates — save nodes/edges as a reusable template."""
    name = str(body.get("name") or "").strip()
    if not _TEMPLATE_NAME_RE.match(name):
        return _json(400, {
            "error": "name must start with a lowercase letter and contain lowercase letters, numbers, _ or -",
        })
    nodes = body.get("nodes")
    edges = body.get("edges")
    if not isinstance(nodes, list) or not nodes:
        return _json(400, {"error": "nodes must be a non-empty list"})
    if not isinstance(edges, list):
        return _json(400, {"error": "edges must be a list"})
    payload = {
        "name": name,
        "display_name": str(body.get("display_name") or name),
        "description": str(body.get("description") or ""),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "nodes": nodes,
        "edges": edges,
    }
    try:
        _TEMPLATES_DIR.mkdir(parents=True, exist_ok=True)
        _template_path(name).write_text(
            json.dumps(payload, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        return _json(200, {"ok": True, "template": payload})
    except Exception as exc:
        logger.exception("save_template failed")
        return _json(500, {"error": f"{type(exc).__name__}: {exc}"})


def save_graph_layout(
    project_name: str, body: dict,
) -> tuple[int, dict, bytes]:
    """POST /api/graphs/<project>/layout — bulk-update positions + edges."""
    registry = ProjectRegistry()
    try:
        graph = registry.load_project(project_name)
        _write_snapshot(project_name, "layout_save", graph)
        nodes_by_id = {n.id: n for n in graph.nodes}

        new_nodes = []
        for node_data in body.get("nodes", []):
            node_id = node_data["id"]
            if node_id not in nodes_by_id:
                return _json(400, {"error": f"unknown node id {node_id}"})
            old = nodes_by_id[node_id]
            pos_data = node_data["position"]
            new_pos = Position(
                x=float(pos_data["x"]), y=float(pos_data["y"]),
            )
            new_ui = dataclasses.replace(old.ui, position=new_pos)
            new_nodes.append(dataclasses.replace(old, ui=new_ui))

        new_edges = []
        for edge_data in body.get("edges", []):
            new_edges.append(Edge(
                from_id=edge_data["source"],
                to_id=edge_data["target"],
                when_target=edge_data.get("when_target"),
                required=bool(edge_data.get("required", False)),
                merge_policy=edge_data.get("merge_policy"),
                transform=edge_data.get("transform"),
                metadata=edge_data.get("metadata", {}),
            ))

        merge_policy_error = _validate_merge_policy_consistency(new_edges)
        if merge_policy_error:
            return _json(400, {"error": merge_policy_error})

        new_graph = dataclasses.replace(graph, nodes=new_nodes, edges=new_edges)
        registry.save_project(new_graph)
        return _json(200, {
            "ok": True, "project": project_name,
            "nodes": len(new_nodes), "edges": len(new_edges),
        })
    except ProjectNotFoundError:
        return _json(404, {"error": f"project {project_name} not found"})
    except GraphValidationError as exc:
        return _json(400, {"error": str(exc)})
    except Exception as exc:
        logger.exception("save_graph_layout failed")
        return _json(500, {"error": f"{type(exc).__name__}: {exc}"})


def add_node(project_name: str, body: dict) -> tuple[int, dict, bytes]:
    """POST /api/graphs/<project>/nodes — append a new node."""
    registry = ProjectRegistry()
    try:
        graph = registry.load_project(project_name)
        _write_snapshot(project_name, "add_node", graph)
        new_id = body["id"]
        if any(n.id == new_id for n in graph.nodes):
            return _json(400, {"error": f"node id {new_id!r} already exists"})
        pos = body.get("position") or (body.get("ui") or {}).get("position") or {"x": 0.0, "y": 0.0}
        ui_data = body.get("ui") or {}
        new_node = Node(
            id=new_id,
            role=body["role"],
            kind=body["kind"],
            config=body.get("config", {}),
            ui=UIHints(
                position=Position(x=float(pos["x"]), y=float(pos["y"])),
                color=ui_data.get("color"),
                icon=ui_data.get("icon"),
                group=ui_data.get("group"),
            ),
            metadata=body.get("metadata", {}),
        )
        new_graph = dataclasses.replace(
            graph, nodes=list(graph.nodes) + [new_node],
        )
        registry.save_project(new_graph)
        return _json(200, {"ok": True, "id": new_node.id})
    except ProjectNotFoundError:
        return _json(404, {"error": f"project {project_name} not found"})
    except KeyError as exc:
        return _json(400, {"error": f"missing required field: {exc}"})
    except GraphValidationError as exc:
        return _json(400, {"error": str(exc)})
    except Exception as exc:
        logger.exception("add_node failed")
        return _json(500, {"error": f"{type(exc).__name__}: {exc}"})


def create_project(body: dict) -> tuple[int, dict, bytes]:
    """POST /api/projects — create a new project from a name.

    Body: {name, display_name?, description?}. Name is validated by
    ProjectRegistry.save_project (PROJECT_NAME_PATTERN); conflicts
    with an existing project return 409. Seeds with one placeholder
    supervisor node so validate_graph passes (min-1-node rule) —
    operator replaces it by dragging kinds from the palette.
    """
    from orchestrator.graph_schema import (
        BudgetSpec, EnforcerSpec, Node, Position, ProjectGraph, ProjectSpec,
        TriggerSpec, UIHints,
    )
    name = (body.get("name") or "").strip()
    if not name:
        return _json(400, {"error": "name required"})

    registry = ProjectRegistry()
    if name in registry.list_projects():
        return _json(409, {"error": f"project {name!r} already exists"})

    seed_node = Node(
        id="sup_1",
        role="supervisor",
        kind="deterministic_python",
        config={},
        ui=UIHints(position=Position(x=60.0, y=60.0)),
    )
    # Per Plan O §9.5 breaking change #1: every new project starts with
    # paid-API caps at zero. Operator raises caps explicitly per-project
    # before any paid dispatches can happen.
    zero_cost_budget = BudgetSpec(
        enforcers=[
            EnforcerSpec(kind="litellm", config={
                "daily_usd_cap": 0.0, "mode": "hard",
            }),
            EnforcerSpec(kind="claude_counter", config={
                "max_dispatches_per_day": 0,
            }),
        ],
    )
    graph = ProjectGraph(
        schema_version=1,
        project=ProjectSpec(
            name=name,
            display_name=(body.get("display_name") or name).strip(),
            description=(body.get("description") or "").strip(),
        ),
        budget=zero_cost_budget,
        nodes=[seed_node],
        edges=[],
        triggers=[TriggerSpec(event="manual")],
    )
    try:
        registry.save_project(graph)
    except GraphValidationError as exc:
        return _json(400, {"error": f"validation failed: {exc}"})
    except Exception as exc:
        logger.exception("create_project failed")
        return _json(500, {"error": f"{type(exc).__name__}: {exc}"})
    return _json(201, {"ok": True, "name": name})


def save_project_settings(project_name: str, body: dict) -> tuple[int, dict, bytes]:
    """POST /api/graph/project/save — update editable project settings.

    Editable fields:
    - display_name: str
    - description: str
    - metadata: dict
    - beacon_config: dict
    - handoff_config: dict
    - defaults: dict — project-wide node config (repo_path, thinking, …);
      injected per node only where the plugin's constructor accepts the key
    - budget: dict
    - triggers: list
    - extensions: dict
    """
    registry = ProjectRegistry()
    try:
        graph = registry.load_project(project_name)
        _write_snapshot(project_name, "project_settings", graph)

        updates: dict = {}
        if "display_name" in body:
            updates["display_name"] = str(body.get("display_name") or "")
        if "description" in body:
            updates["description"] = str(body.get("description") or "")
        if "metadata" in body:
            if not isinstance(body["metadata"], dict):
                return _json(400, {"error": "metadata must be an object"})
            updates["metadata"] = body["metadata"]
        if "beacon_config" in body:
            if not isinstance(body["beacon_config"], dict):
                return _json(400, {"error": "beacon_config must be an object"})
            updates["beacon_config"] = body["beacon_config"]
        if "handoff_config" in body:
            if not isinstance(body["handoff_config"], dict):
                return _json(400, {"error": "handoff_config must be an object"})
            updates["handoff_config"] = body["handoff_config"]
        if "defaults" in body:
            # The rest of the shape (non-empty string keys) is
            # validate_graph's job, so a bad key comes back as a 400 with
            # the validator's own words rather than a second wording here.
            if not isinstance(body["defaults"], dict):
                return _json(400, {"error": "defaults must be an object"})
            updates["defaults"] = body["defaults"]

        graph_data = graph_to_dict(graph)
        if updates:
            graph_data["project"] = {
                **graph_data["project"],
                **updates,
            }
        if "budget" in body:
            if not isinstance(body["budget"], dict):
                return _json(400, {"error": "budget must be an object"})
            graph_data["budget"] = body["budget"]
        if "triggers" in body:
            if not isinstance(body["triggers"], list):
                return _json(400, {"error": "triggers must be a list"})
            graph_data["triggers"] = body["triggers"]
        if "extensions" in body:
            if not isinstance(body["extensions"], dict):
                return _json(400, {"error": "extensions must be an object"})
            graph_data["extensions"] = body["extensions"]

        if not updates and not any(k in body for k in ("budget", "triggers", "extensions")):
            return _json(400, {"error": "nothing to update"})

        new_graph = _graph_from_dict(graph_data)
        validate_graph(new_graph)
        registry.save_project(new_graph)
        return _json(200, {"ok": True, "project": project_name})
    except ProjectNotFoundError:
        return _json(404, {"error": f"project {project_name} not found"})
    except GraphValidationError as exc:
        return _json(400, {"error": str(exc)})
    except Exception as exc:
        logger.exception("save_project_settings failed")
        return _json(500, {"error": f"{type(exc).__name__}: {exc}"})


def activate_project(project_name: str) -> tuple[int, dict, bytes]:
    """POST /api/graph/project/activate — set the watchdog active project."""
    registry = ProjectRegistry()
    try:
        registry.set_active_project(project_name)
        return _json(200, {"ok": True, "active": project_name})
    except ProjectNotFoundError:
        return _json(404, {"error": f"project {project_name} not found"})
    except Exception as exc:
        logger.exception("activate_project failed")
        return _json(500, {"error": f"{type(exc).__name__}: {exc}"})


def delete_node(
    project_name: str, node_id: str,
) -> tuple[int, dict, bytes]:
    """DELETE /api/graphs/<project>/nodes/<node_id> — also filters
    out any edges that reference this node."""
    registry = ProjectRegistry()
    try:
        graph = registry.load_project(project_name)
        _write_snapshot(project_name, "delete_node", graph)
        if not any(n.id == node_id for n in graph.nodes):
            return _json(404, {"error": f"node {node_id!r} not found"})

        new_nodes = [n for n in graph.nodes if n.id != node_id]
        new_edges = [
            e for e in graph.edges
            if e.from_id != node_id and e.to_id != node_id
        ]
        removed_edges = len(graph.edges) - len(new_edges)

        # A tier group naming this node would otherwise keep pointing at a
        # node that no longer exists. Prune here rather than letting the
        # drawing rot until someone next saves annotations.
        extensions = dict(graph.extensions or {})
        pruned_members: list[str] = []
        if ANNOTATIONS_KEY in extensions:
            cleaned, pruned_members = prune_members(
                extensions[ANNOTATIONS_KEY], {n.id for n in new_nodes},
            )
            extensions[ANNOTATIONS_KEY] = cleaned

        new_graph = dataclasses.replace(
            graph, nodes=new_nodes, edges=new_edges, extensions=extensions,
        )
        registry.save_project(new_graph)
        return _json(200, {
            "ok": True,
            "removed_edges": removed_edges,
            "pruned_group_members": sorted(set(pruned_members)),
        })
    except ProjectNotFoundError:
        return _json(404, {"error": f"project {project_name} not found"})
    except GraphValidationError as exc:
        return _json(400, {"error": str(exc)})
    except Exception as exc:
        logger.exception("delete_node failed")
        return _json(500, {"error": f"{type(exc).__name__}: {exc}"})
