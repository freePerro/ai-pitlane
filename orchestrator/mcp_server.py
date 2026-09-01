"""StdIO MCP server for the ai-pitlane graph orchestrator.

This intentionally avoids an external MCP Python dependency. It implements the
small JSON-RPC surface MCP clients need for local stdio tools:
initialize, tools/list, tools/call, and ping.
"""
from __future__ import annotations
from orchestrator.mcp_tools._helpers import ToolError, _activity_for_run, _apply_graph_ops, _check_plugin_file, _check_source_for_paid_endpoint, _deep_merge, _docker_container_status, _dry_run, _edge_from_args, _error, _git_changed_files, _graph_preview, _handler_text, _http_json, _infer_repo_path, _json_handler_payload, _json_safe, _load_snapshot, _load_template, _mutation_note, _node_from_template, _node_index, _plugin_authoring_guide_payload, _plugin_class, _position_from_args, _project_bundle_path, _project_graph_path, _read_run_state, _red_team_diff_graph, _run_dir, _run_json_handler, _safe_artifact_path, _safe_name, _safe_snapshot_name, _save_graph_once, _save_graph_with_node, _save_template_payload, _snapshot_root, _substitute_params, _node_cost, _template_path, _write_run_control, handle_message

import dataclasses
import contextlib
import difflib
import importlib
import inspect
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from orchestrator import graph_dashboard
from orchestrator import graph_triggers
from orchestrator.dashboard_api import annotations as annotations_api
from orchestrator.dashboard_api import designs as designs_api
from orchestrator.dashboard_api import files as files_api
from orchestrator.dashboard_api import graph_edit
from orchestrator.dashboard_api import launch as launch_api
from orchestrator.dashboard_api import node_edit
from orchestrator.dashboard_api import repos as repos_api
from orchestrator.dashboard_api import run_monitor
from orchestrator.dashboard_api import watchdog_control
from orchestrator.graph_schema import (
    BudgetSpec,
    EnforcerSpec,
    Edge,
    GraphValidationError,
    Node,
    Position,
    ProjectGraph,
    ProjectSpec,
    TriggerSpec,
    UIHints,
    _graph_from_dict,
    graph_to_dict,
    validate_annotations,
    validate_graph,
)
from orchestrator.modes.project_registry import (
    ProjectRegistry,
)
from orchestrator.paths import PATHS

# Ensure plugin registration side effects match the dashboard/runtime process.
from orchestrator.agents import VALID_ROLES, _builtin_registry  # noqa: F401


from orchestrator.mcp_tools._constants import (
    ARTIFACT_ROOTS,
    SERVER_NAME,
    SERVER_VERSION,
    TEMPLATES_DIR,
)

PROJECT_ARCHIVE_DIR = PATHS.operations_dir / "projects_archive"
TRANSACTIONS: dict[str, dict[str, Any]] = {}
























































def tool_health(_: dict[str, Any]) -> dict[str, Any]:
    registry = ProjectRegistry()
    templates = _json_handler_payload(graph_edit.list_templates())["templates"]
    return {
        "ok": True,
        "server": SERVER_NAME,
        "workspace_root": str(PATHS.workspace_root),
        "operations_dir": str(PATHS.operations_dir),
        "active_project": registry.active_project_name(),
        "projects": registry.list_projects(),
        "templates": [t["name"] for t in templates],
        "dashboard_url": "http://127.0.0.1:9191",
    }


def tool_list_projects(_: dict[str, Any]) -> dict[str, Any]:
    registry = ProjectRegistry()
    active = registry.active_project_name()
    projects = []
    for name in registry.list_projects():
        graph = registry.load_project(name)
        projects.append({
            "name": name,
            "display_name": graph.project.display_name or name,
            "description": graph.project.description,
            "active": name == active,
            "nodes": len(graph.nodes),
            "edges": len(graph.edges),
        })
    return {"active": active, "projects": projects}


def tool_set_active_project(args: dict[str, Any]) -> dict[str, Any]:
    name = str(args.get("project") or "").strip()
    if not name:
        raise ToolError("project is required")
    ProjectRegistry().set_active_project(name)
    return {"ok": True, "active": name}


def tool_get_graph(args: dict[str, Any]) -> dict[str, Any]:
    registry = ProjectRegistry()
    project = str(args.get("project") or registry.active_project_name()).strip()
    graph = registry.load_project(project)
    return graph_to_dict(graph)


def tool_list_templates(_: dict[str, Any]) -> dict[str, Any]:
    return _json_handler_payload(graph_edit.list_templates())


def tool_save_project_as_template(args: dict[str, Any]) -> dict[str, Any]:
    registry = ProjectRegistry()
    project = str(args.get("project") or registry.active_project_name()).strip()
    name = str(args.get("name") or f"{project}_template").strip()
    graph = registry.load_project(project)
    template = _save_template_payload(
        name=name,
        display_name=str(args.get("display_name") or name.replace("_", " ").title()),
        description=str(args.get("description") or f"Saved from project {project}"),
        nodes=graph_to_dict(graph)["nodes"],
        edges=graph_to_dict(graph)["edges"],
    )
    return {"ok": True, "template": template}


def tool_apply_template(args: dict[str, Any]) -> dict[str, Any]:
    registry = ProjectRegistry()
    project = str(args.get("project") or registry.active_project_name()).strip()
    template_name = str(args.get("template") or "").strip()
    if not template_name:
        raise ToolError("template is required")
    suffix = str(args.get("suffix") or datetime.now(timezone.utc).strftime("%H%M%S")).strip()
    dx = float(args.get("offset_x", 60.0))
    dy = float(args.get("offset_y", 80.0))

    graph = registry.load_project(project)
    template = _load_template(template_name)
    existing_ids = {n.id for n in graph.nodes}
    id_map: dict[str, str] = {}
    new_nodes: list[Node] = []

    for node in template.get("nodes") or []:
        base_id = str(node["id"])
        new_id = f"{base_id}_{suffix}"
        if new_id in existing_ids:
            raise ToolError(f"template node id collision after suffixing: {new_id}")
        id_map[base_id] = new_id
        new_nodes.append(_node_from_template(node, new_id, dx, dy))

    new_edges: list[Edge] = []
    for edge in template.get("edges") or []:
        old_from = edge.get("from") or edge.get("source")
        old_to = edge.get("to") or edge.get("target")
        if old_from not in id_map or old_to not in id_map:
            continue
        new_edges.append(Edge(
            from_id=id_map[old_from],
            to_id=id_map[old_to],
            when_target=edge.get("when_target"),
            required=bool(edge.get("required", False)),
            merge_policy=edge.get("merge_policy"),
            transform=edge.get("transform"),
            metadata=edge.get("metadata") or {},
        ))

    next_graph = dataclasses.replace(
        graph,
        nodes=[*graph.nodes, *new_nodes],
        edges=[*graph.edges, *new_edges],
    )
    validate_graph(next_graph)
    registry.save_project(next_graph)
    return {
        "ok": True,
        "project": project,
        "template": template_name,
        "added_nodes": [n.id for n in new_nodes],
        "added_edges": len(new_edges),
    }


def tool_validate_graph(args: dict[str, Any]) -> dict[str, Any]:
    registry = ProjectRegistry()
    project = str(args.get("project") or registry.active_project_name()).strip()
    graph = registry.load_project(project)
    try:
        validate_graph(graph)
    except GraphValidationError as exc:
        return {"ok": False, "project": project, "error": str(exc)}
    return {"ok": True, "project": project, "nodes": len(graph.nodes), "edges": len(graph.edges)}


def tool_launch_project(args: dict[str, Any]) -> dict[str, Any]:
    registry = ProjectRegistry()
    project = str(args.get("project") or registry.active_project_name()).strip()
    if args.get("confirm") is not True:
        raise ToolError(
            "launch_project requires confirm=true",
            code="confirmation_required",
            hint="Call preview_launch first, then call launch_project with confirm=true if it looks safe.",
            suggested_tool="preview_launch",
        )
    reason = str(args.get("reason") or "mcp-tool")
    task_md = args.get("task_md")
    repo_path = args.get("repo_path")
    if task_md is not None and not isinstance(task_md, str):
        raise ToolError("task_md must be a string")
    if repo_path is not None and not isinstance(repo_path, str):
        raise ToolError("repo_path must be a string")
    # Ensure dashboard's "active project" tracks what's actually running.
    # launch_project and set_active_project were independent before; users
    # routinely forgot to flip active and the dashboard misled them.
    try:
        registry.set_active_project(project)
    except Exception:
        # Don't fail the launch if active-flip fails; surface it later.
        pass
    return _json_handler_payload(launch_api.launch(
        project=project,
        reason=reason,
        task_md=task_md,
        repo_path=repo_path,
    ))








def tool_launch_red_team_diff(args: dict[str, Any]) -> dict[str, Any]:
    repo_path = Path(str(args.get("repo_path") or PATHS.workspace_root)).expanduser()
    base_ref = str(args.get("base_ref") or "HEAD").strip() or "HEAD"
    source_project = str(args.get("source_project") or "red_team").strip()
    target_project = str(args.get("project") or "red_team_diff").strip()
    include_untracked = bool(args.get("include_untracked", True))
    limit = max(1, min(int(args.get("limit", 50)), 200))
    changed_files = _git_changed_files(
        repo_path,
        base_ref=base_ref,
        include_untracked=include_untracked,
        limit=limit,
    )
    if not changed_files:
        return {
            "ok": False,
            "project": target_project,
            "repo_path": str(repo_path.resolve()),
            "base_ref": base_ref,
            "changed_files": [],
            "error": "no changed files to scan",
        }

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output_path = str(
        args.get("output_path")
        or f"ai-queue/red_team/findings-diff-{timestamp}.md"
    )
    graph = _red_team_diff_graph(
        source_project=source_project,
        target_project=target_project,
        changed_files=changed_files,
        output_path=output_path,
    )
    preview = {
        "ok": True,
        "project": target_project,
        "source_project": source_project,
        "repo_path": str(repo_path.resolve()),
        "base_ref": base_ref,
        "changed_files": changed_files,
        "output_path": output_path,
        "requires_confirm": True,
    }
    if args.get("confirm") is not True:
        return preview

    ProjectRegistry().save_project(graph)
    response = _json_handler_payload(launch_api.launch(
        project=target_project,
        reason=str(args.get("reason") or "mcp-red-team-git-diff"),
        repo_path=str(repo_path.resolve()),
        metadata={
            "repo_path": str(repo_path.resolve()),
            "red_team_scope": "git_diff",
            "base_ref": base_ref,
            "changed_files": changed_files,
            "output_path": output_path,
        },
    ))
    return {**preview, "launch": response}


def tool_recent_runs(args: dict[str, Any]) -> dict[str, Any]:
    limit = int(args.get("limit", 10))
    return _json_handler_payload(run_monitor.list_runs(limit=limit))


def tool_get_run(args: dict[str, Any]) -> dict[str, Any]:
    run_id = str(args.get("run_id") or "").strip()
    if not run_id:
        raise ToolError("run_id is required", code="missing_run_id")
    return _json_handler_payload(run_monitor.get_run(run_id))


def tool_get_run_node_output(args: dict[str, Any]) -> dict[str, Any]:
    run_id = str(args.get("run_id") or "").strip()
    node_id = str(args.get("node_id") or "").strip()
    if not run_id or not node_id:
        raise ToolError("run_id and node_id are required", code="missing_argument")
    run = _json_handler_payload(run_monitor.get_run(run_id))
    outputs = run.get("outputs") or {}
    if node_id not in outputs:
        raise ToolError(
            f"node output {node_id!r} not found in run {run_id!r}",
            code="node_output_not_found",
            hint="Call get_run first and inspect outputs keys.",
            suggested_tool="get_run",
        )
    return {
        "run_id": run_id,
        "node_id": node_id,
        "output": outputs[node_id],
    }


def tool_compare_runs(args: dict[str, Any]) -> dict[str, Any]:
    left = str(args.get("left_run_id") or args.get("left") or "").strip()
    right = str(args.get("right_run_id") or args.get("right") or "").strip()
    if not left or not right:
        raise ToolError("left_run_id and right_run_id are required", code="missing_argument")
    return _json_handler_payload(run_monitor.compare_runs(left, right))


def tool_list_graph_snapshots(args: dict[str, Any]) -> dict[str, Any]:
    registry = ProjectRegistry()
    project = str(args.get("project") or registry.active_project_name()).strip()
    return _json_handler_payload(graph_edit.list_snapshots(project))


def tool_create_graph_snapshot(args: dict[str, Any]) -> dict[str, Any]:
    registry = ProjectRegistry()
    project = str(args.get("project") or registry.active_project_name()).strip()
    reason = str(args.get("reason") or "mcp_checkpoint")
    return _json_handler_payload(graph_edit.create_snapshot(project, {"reason": reason}))


def tool_restore_graph_snapshot(args: dict[str, Any]) -> dict[str, Any]:
    registry = ProjectRegistry()
    project = str(args.get("project") or registry.active_project_name()).strip()
    snapshot_id = str(args.get("snapshot_id") or "").strip()
    if not snapshot_id:
        raise ToolError("snapshot_id is required", code="missing_snapshot_id")
    if args.get("confirm") is not True:
        raise ToolError(
            "restore_graph_snapshot requires confirm=true",
            code="confirmation_required",
            hint="Call list_graph_snapshots first, then restore with confirm=true.",
            suggested_tool="list_graph_snapshots",
        )
    return _json_handler_payload(graph_edit.restore_snapshot(project, {"snapshot_id": snapshot_id}))


def tool_update_node_config(args: dict[str, Any]) -> dict[str, Any]:
    registry = ProjectRegistry()
    project = str(args.get("project") or registry.active_project_name()).strip()
    node_id = str(args.get("node_id") or "").strip()
    patch = args.get("config_patch")
    replace = bool(args.get("replace", False))
    if not node_id:
        raise ToolError("node_id is required", code="missing_node_id")
    if not isinstance(patch, dict):
        raise ToolError("config_patch must be an object", code="invalid_config_patch")

    def updater(node: Node) -> Node:
        config = patch if replace else _deep_merge(node.config or {}, patch)
        return dataclasses.replace(node, config=config)

    return _save_graph_with_node(project=project, node_id=node_id, update=updater)


def tool_update_node(args: dict[str, Any]) -> dict[str, Any]:
    """Edit node identity, role/kind, config, metadata, and UI hints."""
    registry = ProjectRegistry()
    project = str(args.get("project") or registry.active_project_name()).strip()
    node_id = str(args.get("node_id") or "").strip()
    if not node_id:
        raise ToolError("node_id is required", code="missing_node_id")

    graph = registry.load_project(project)
    idx = _node_index(graph, node_id)
    old = graph.nodes[idx]
    new_id = str(args.get("id") or args.get("new_id") or old.id).strip()
    if not new_id:
        raise ToolError("id/new_id must be non-empty", code="invalid_node_id")
    if new_id != old.id and any(node.id == new_id for node in graph.nodes):
        raise ToolError(f"node id {new_id!r} already exists", code="node_exists")

    updates: dict[str, Any] = {"id": new_id}
    if "role" in args:
        role = str(args.get("role") or "").strip()
        if not role:
            raise ToolError("role must be non-empty", code="invalid_role")
        updates["role"] = role
    if "kind" in args:
        kind = str(args.get("kind") or "").strip()
        if not kind:
            raise ToolError("kind must be non-empty", code="invalid_kind")
        updates["kind"] = kind
    if "config" in args:
        if not isinstance(args["config"], dict):
            raise ToolError("config must be an object", code="invalid_config")
        updates["config"] = args["config"]
    if "metadata" in args:
        if not isinstance(args["metadata"], dict):
            raise ToolError("metadata must be an object", code="invalid_metadata")
        updates["metadata"] = args["metadata"]
    if any(key in args for key in ("ui", "position", "x", "y", "color", "icon", "group")):
        raw_ui = args.get("ui")
        ui_arg: dict[str, Any] = raw_ui if isinstance(raw_ui, dict) else {}
        pos_arg = (
            ui_arg.get("position")
            if isinstance(ui_arg.get("position"), dict)
            else args.get("position")
        )
        if isinstance(pos_arg, dict):
            position = Position(
                x=float(pos_arg.get("x", old.ui.position.x)),
                y=float(pos_arg.get("y", old.ui.position.y)),
            )
        elif "x" in args or "y" in args:
            position = Position(
                x=float(args.get("x", old.ui.position.x)),
                y=float(args.get("y", old.ui.position.y)),
            )
        else:
            position = old.ui.position
        updates["ui"] = UIHints(
            position=position,
            color=args.get("color", ui_arg.get("color", old.ui.color)),
            icon=args.get("icon", ui_arg.get("icon", old.ui.icon)),
            group=args.get("group", ui_arg.get("group", old.ui.group)),
        )

    new_node = dataclasses.replace(old, **updates)
    nodes = list(graph.nodes)
    nodes[idx] = new_node
    edges = [
        Edge(
            from_id=new_id if edge.from_id == old.id else edge.from_id,
            to_id=new_id if edge.to_id == old.id else edge.to_id,
            when_target=edge.when_target,
            required=edge.required,
            merge_policy=edge.merge_policy,
            transform=edge.transform,
            metadata=edge.metadata,
        )
        for edge in graph.edges
    ]
    next_graph = dataclasses.replace(graph, nodes=nodes, edges=edges)
    validate_graph(next_graph)
    _json_handler_payload(graph_edit.create_snapshot(project, {"reason": "mcp_update_node"}))
    registry.save_project(next_graph)
    return {
        "ok": True,
        "project": project,
        "previous_node_id": old.id,
        "node_id": new_node.id,
        "node": dataclasses.asdict(new_node),
        "rewired_edges": old.id != new_node.id,
    }


def tool_update_node_metadata(args: dict[str, Any]) -> dict[str, Any]:
    registry = ProjectRegistry()
    project = str(args.get("project") or registry.active_project_name()).strip()
    node_id = str(args.get("node_id") or "").strip()
    patch = args.get("metadata_patch")
    replace = bool(args.get("replace", False))
    if not node_id:
        raise ToolError("node_id is required", code="missing_node_id")
    if not isinstance(patch, dict):
        raise ToolError("metadata_patch must be an object", code="invalid_metadata_patch")

    def updater(node: Node) -> Node:
        metadata = patch if replace else _deep_merge(node.metadata or {}, patch)
        return dataclasses.replace(node, metadata=metadata)

    return _save_graph_with_node(project=project, node_id=node_id, update=updater)


def tool_update_node_ui(args: dict[str, Any]) -> dict[str, Any]:
    registry = ProjectRegistry()
    project = str(args.get("project") or registry.active_project_name()).strip()
    node_id = str(args.get("node_id") or "").strip()
    if not node_id:
        raise ToolError("node_id is required", code="missing_node_id")

    def updater(node: Node) -> Node:
        position = _position_from_args(
            args,
            default_x=node.ui.position.x,
            default_y=node.ui.position.y,
        )
        return dataclasses.replace(
            node,
            ui=UIHints(
                position=position,
                color=args.get("color", node.ui.color),
                icon=args.get("icon", node.ui.icon),
                group=args.get("group", node.ui.group),
            ),
        )

    return _save_graph_with_node(project=project, node_id=node_id, update=updater)


def tool_list_plugins(_: dict[str, Any]) -> dict[str, Any]:
    return _json_handler_payload(node_edit.list_plugins())


def tool_get_plugin_schema(args: dict[str, Any]) -> dict[str, Any]:
    role = str(args.get("role") or "").strip()
    kind = str(args.get("kind") or "").strip()
    if not role or not kind:
        raise ToolError("role and kind are required", code="missing_argument")
    plugins = _json_handler_payload(node_edit.list_plugins()).get("plugins") or []
    for plugin in plugins:
        if plugin.get("role") == role and plugin.get("kind") == kind:
            return plugin
    raise ToolError(
        f"plugin {role}/{kind} not found",
        code="plugin_not_found",
        hint="Call list_plugins to see registered role/kind pairs.",
        suggested_tool="list_plugins",
    )


def tool_add_node(args: dict[str, Any]) -> dict[str, Any]:
    registry = ProjectRegistry()
    project = str(args.get("project") or registry.active_project_name()).strip()
    node_id = str(args.get("node_id") or args.get("id") or "").strip()
    role = str(args.get("role") or "").strip()
    kind = str(args.get("kind") or "").strip()
    if not node_id or not role or not kind:
        raise ToolError("node_id, role, and kind are required", code="missing_argument")

    graph = registry.load_project(project)
    if any(node.id == node_id for node in graph.nodes):
        raise ToolError(f"node {node_id!r} already exists", code="node_exists")
    _json_handler_payload(graph_edit.create_snapshot(project, {"reason": "mcp_add_node"}))
    config = args.get("config")
    metadata = args.get("metadata")
    node_config: dict[str, Any] = config if isinstance(config, dict) else {}
    node_metadata: dict[str, Any] = metadata if isinstance(metadata, dict) else {}
    node = Node(
        id=node_id,
        role=role,
        kind=kind,
        config=node_config,
        metadata=node_metadata,
        ui=UIHints(position=_position_from_args(args)),
    )
    next_graph = dataclasses.replace(graph, nodes=[*graph.nodes, node])
    validate_graph(next_graph)
    registry.save_project(next_graph)
    return {"ok": True, "project": project, "node": dataclasses.asdict(node)}


def tool_remove_node(args: dict[str, Any]) -> dict[str, Any]:
    registry = ProjectRegistry()
    project = str(args.get("project") or registry.active_project_name()).strip()
    node_id = str(args.get("node_id") or "").strip()
    if not node_id:
        raise ToolError("node_id is required", code="missing_node_id")
    graph = registry.load_project(project)
    if not any(node.id == node_id for node in graph.nodes):
        raise ToolError(f"node {node_id!r} not found", code="node_not_found")
    _json_handler_payload(graph_edit.create_snapshot(project, {"reason": "mcp_remove_node"}))
    nodes = [node for node in graph.nodes if node.id != node_id]
    edges = [edge for edge in graph.edges if edge.from_id != node_id and edge.to_id != node_id]
    next_graph = dataclasses.replace(graph, nodes=nodes, edges=edges)
    validate_graph(next_graph)
    registry.save_project(next_graph)
    return {"ok": True, "project": project, "removed_node": node_id, "removed_edges": len(graph.edges) - len(edges)}


def tool_connect_nodes(args: dict[str, Any]) -> dict[str, Any]:
    registry = ProjectRegistry()
    project = str(args.get("project") or registry.active_project_name()).strip()
    graph = registry.load_project(project)
    edge = _edge_from_args(args)
    if not any(node.id == edge.from_id for node in graph.nodes):
        raise ToolError(f"source node {edge.from_id!r} not found", code="node_not_found")
    if not any(node.id == edge.to_id for node in graph.nodes):
        raise ToolError(f"target node {edge.to_id!r} not found", code="node_not_found")
    if any(
        existing.from_id == edge.from_id
        and existing.to_id == edge.to_id
        and existing.when_target == edge.when_target
        for existing in graph.edges
    ):
        raise ToolError("matching edge already exists", code="edge_exists")
    _json_handler_payload(graph_edit.create_snapshot(project, {"reason": "mcp_connect_nodes"}))
    next_graph = dataclasses.replace(graph, edges=[*graph.edges, edge])
    validate_graph(next_graph)
    registry.save_project(next_graph)
    return {"ok": True, "project": project, "edge": dataclasses.asdict(edge)}


def tool_disconnect_nodes(args: dict[str, Any]) -> dict[str, Any]:
    registry = ProjectRegistry()
    project = str(args.get("project") or registry.active_project_name()).strip()
    source = str(args.get("source") or args.get("from") or "").strip()
    target = str(args.get("target") or args.get("to") or "").strip()
    when_target = args.get("when_target")
    if not source or not target:
        raise ToolError("source and target are required", code="missing_edge_endpoint")
    graph = registry.load_project(project)
    next_edges = [
        edge for edge in graph.edges
        if not (
            edge.from_id == source
            and edge.to_id == target
            and (when_target is None or edge.when_target == when_target)
        )
    ]
    removed = len(graph.edges) - len(next_edges)
    if removed == 0:
        raise ToolError("matching edge not found", code="edge_not_found")
    _json_handler_payload(graph_edit.create_snapshot(project, {"reason": "mcp_disconnect_nodes"}))
    next_graph = dataclasses.replace(graph, edges=next_edges)
    validate_graph(next_graph)
    registry.save_project(next_graph)
    return {"ok": True, "project": project, "removed_edges": removed}


def tool_update_edge(args: dict[str, Any]) -> dict[str, Any]:
    registry = ProjectRegistry()
    project = str(args.get("project") or registry.active_project_name()).strip()
    source = str(args.get("source") or args.get("from") or "").strip()
    target = str(args.get("target") or args.get("to") or "").strip()
    when_target_match = args.get("when_target")
    if not source or not target:
        raise ToolError("source and target are required", code="missing_edge_endpoint")
    graph = registry.load_project(project)
    edges = list(graph.edges)
    idx = next(
        (
            i for i, edge in enumerate(edges)
            if edge.from_id == source
            and edge.to_id == target
            and (when_target_match is None or edge.when_target == when_target_match)
        ),
        None,
    )
    if idx is None:
        raise ToolError("matching edge not found", code="edge_not_found")
    old = edges[idx]
    metadata_arg = args.get("metadata")
    metadata_patch = args.get("metadata_patch")
    if metadata_arg is not None:
        if not isinstance(metadata_arg, dict):
            raise ToolError("metadata must be an object", code="invalid_metadata")
        metadata = metadata_arg
    elif metadata_patch is not None:
        if not isinstance(metadata_patch, dict):
            raise ToolError("metadata_patch must be an object", code="invalid_metadata_patch")
        metadata = _deep_merge(old.metadata or {}, metadata_patch)
    else:
        metadata = old.metadata
    new_edge = Edge(
        from_id=str(args.get("new_source") or old.from_id),
        to_id=str(args.get("new_target") or old.to_id),
        when_target=args.get("new_when_target", old.when_target),
        required=bool(args.get("required", old.required)),
        merge_policy=args.get("merge_policy", old.merge_policy),
        transform=args.get("transform", old.transform),
        metadata=metadata,
    )
    edges[idx] = new_edge
    next_graph = dataclasses.replace(graph, edges=edges)
    validate_graph(next_graph)
    _json_handler_payload(graph_edit.create_snapshot(project, {"reason": "mcp_update_edge"}))
    registry.save_project(next_graph)
    return {
        "ok": True,
        "project": project,
        "previous_edge": dataclasses.asdict(old),
        "edge": dataclasses.asdict(new_edge),
    }


def tool_update_project_settings(args: dict[str, Any]) -> dict[str, Any]:
    registry = ProjectRegistry()
    project = str(args.get("project") or registry.active_project_name()).strip()
    body: dict[str, Any] = {}
    for key in (
        "display_name",
        "description",
        "metadata",
        "beacon_config",
        "handoff_config",
        "budget",
        "triggers",
        "extensions",
    ):
        if key in args:
            body[key] = args[key]
    if "metadata_patch" in args:
        graph = registry.load_project(project)
        patch = args["metadata_patch"]
        if not isinstance(patch, dict):
            raise ToolError("metadata_patch must be an object", code="invalid_metadata_patch")
        body["metadata"] = _deep_merge(graph.project.metadata or {}, patch)
    if not body:
        raise ToolError("nothing to update", code="empty_update")
    return _json_handler_payload(graph_edit.save_project_settings(project, body))


def tool_set_scan_target(args: dict[str, Any]) -> dict[str, Any]:
    registry = ProjectRegistry()
    project = str(args.get("project") or registry.active_project_name()).strip()
    node_id = str(args.get("node_id") or "scan_target").strip()
    scan_mode = str(args.get("scan_mode") or "repo").strip()
    scan_path = str(args.get("scan_path") or PATHS.workspace_root).strip()
    label = args.get("label")
    patch: dict[str, Any] = {"scan_mode": scan_mode, "scan_path": scan_path}
    if label is not None:
        patch["label"] = str(label)
    return tool_update_node_config({
        "project": project,
        "node_id": node_id,
        "config_patch": patch,
    })


def tool_set_file_output(args: dict[str, Any]) -> dict[str, Any]:
    registry = ProjectRegistry()
    project = str(args.get("project") or registry.active_project_name()).strip()
    node_id = str(args.get("node_id") or "write_findings").strip()
    output_path = str(args.get("output_path") or "").strip()
    if not output_path:
        raise ToolError("output_path is required", code="missing_output_path")
    patch: dict[str, Any] = {"output_path": output_path}
    if args.get("title") is not None:
        patch["title"] = str(args["title"])
    return tool_update_node_config({
        "project": project,
        "node_id": node_id,
        "config_patch": patch,
    })


def tool_create_foreach_scan_pipeline(args: dict[str, Any]) -> dict[str, Any]:
    registry = ProjectRegistry()
    project = str(args.get("project") or registry.active_project_name()).strip()
    prefix = str(args.get("prefix") or "foreach").strip()
    prefix = re.sub(r"[^a-z0-9_]+", "_", prefix.lower()).strip("_") or "foreach"
    scanner_kind = str(args.get("scanner_kind") or "local_5060_security_scout")
    reviewer_kind = str(args.get("reviewer_kind") or "red_team_gemma_verifier")
    scan_path = str(args.get("scan_path") or ".")
    scan_mode = str(args.get("scan_mode") or "directory")
    output_path = args.get("output_path")
    base_x = float(args.get("x", 80.0))
    base_y = float(args.get("y", 760.0))

    graph = registry.load_project(project)
    existing = {node.id for node in graph.nodes}
    ids = {
        "target": f"{prefix}_target",
        "foreach": f"{prefix}_files",
        "scan": f"{prefix}_scan_each",
        "collect": f"{prefix}_collect",
        "review": f"{prefix}_review",
    }
    if output_path:
        ids["output"] = f"{prefix}_output"
    collisions = sorted(node_id for node_id in ids.values() if node_id in existing)
    if collisions:
        raise ToolError(f"node id collisions: {collisions}", code="node_exists")

    nodes = [
        Node(
            id=ids["target"],
            role="scanner",
            kind="scan_target",
            config={"label": "Scan Target", "scan_mode": scan_mode, "scan_path": scan_path},
            ui=UIHints(position=Position(base_x, base_y)),
        ),
        Node(
            id=ids["foreach"],
            role="primitive",
            kind="foreach",
            config={
                "item_source": "scan_target_files",
                "glob": str(args.get("glob") or "**/*"),
                "extensions": args.get("extensions") if isinstance(args.get("extensions"), list) else ["py", "js", "ts", "vue", "go", "rs"],
                "exclude": args.get("exclude") if isinstance(args.get("exclude"), list) else [".git/**", ".venv/**", "node_modules/**", "__pycache__/**", ".mypy_cache/**"],
                "max_items": int(args.get("max_items", 25)),
                "fail_empty": bool(args.get("fail_empty", False)),
                "label": "For each file",
            },
            ui=UIHints(position=Position(base_x + 300, base_y)),
        ),
        Node(
            id=ids["scan"],
            role="scanner",
            kind=scanner_kind,
            config={"max_files": 1, "foreach_error_mode": str(args.get("foreach_error_mode") or "collect_errors")},
            ui=UIHints(position=Position(base_x + 620, base_y)),
        ),
        Node(
            id=ids["collect"],
            role="primitive",
            kind="foreach_collect",
            config={"collect_as": "findings_report", "include_errors": True, "scanner_kind": "foreach_collect"},
            ui=UIHints(position=Position(base_x + 940, base_y)),
        ),
        Node(
            id=ids["review"],
            role="reviewer",
            kind=reviewer_kind,
            config={},
            ui=UIHints(position=Position(base_x + 1260, base_y)),
        ),
    ]
    edges = [
        Edge(from_id=ids["target"], to_id=ids["foreach"], required=True, merge_policy="concat", transform="none"),
        Edge(from_id=ids["foreach"], to_id=ids["scan"], required=True, merge_policy="concat", transform="none"),
        Edge(from_id=ids["scan"], to_id=ids["collect"], required=True, merge_policy="concat", transform="none"),
        Edge(from_id=ids["collect"], to_id=ids["review"], required=True, merge_policy="concat", transform="findings_only"),
    ]
    if output_path:
        nodes.append(Node(
            id=ids["output"],
            role="reviewer",
            kind="file_output",
            config={"output_path": str(output_path), "title": str(args.get("title") or "Foreach Findings")},
            ui=UIHints(position=Position(base_x + 1580, base_y)),
        ))
        edges.append(Edge(from_id=ids["review"], to_id=ids["output"], required=True, merge_policy="concat", transform="none"))

    next_graph = dataclasses.replace(graph, nodes=[*graph.nodes, *nodes], edges=[*graph.edges, *edges])
    validate_graph(next_graph)
    _json_handler_payload(graph_edit.create_snapshot(project, {"reason": "mcp_create_foreach_scan_pipeline"}))
    registry.save_project(next_graph)
    return {"ok": True, "project": project, "added_nodes": [node.id for node in nodes], "added_edges": len(edges)}


def tool_preview_foreach_items(args: dict[str, Any]) -> dict[str, Any]:
    from orchestrator.agents.plugins.primitive_foreach import ForEachPrimitive
    from orchestrator.agents.protocols import ExecutionContext

    raw_config = args.get("config")
    config: dict[str, Any] = raw_config if isinstance(raw_config, dict) else dict(args)
    project = str(args.get("project") or ProjectRegistry().active_project_name()).strip()
    repo_path = args.get("repo_path")
    if repo_path:
        execution_context = ExecutionContext(
            target_repo=Path(str(repo_path)),
            orchestrator_workspace=PATHS.workspace_root,
        )
    else:
        execution_context = ExecutionContext(orchestrator_workspace=PATHS.workspace_root)

    plugin = ForEachPrimitive(**{
        key: value for key, value in config.items()
        if key in ForEachPrimitive.__init__.__code__.co_varnames
    })
    inputs: dict[str, Any] = {}
    if args.get("scan_path"):
        from orchestrator.agents.plugins.scanner_scan_target import ScanTarget
        from orchestrator.modes.graph_runtime import NodeOutput

        inputs["scan_target"] = NodeOutput(
            node_id="scan_target",
            role="scanner",
            kind="scan_target",
            output=ScanTarget(
                scan_mode=str(args.get("scan_mode") or "directory"),
                scan_path=str(args.get("scan_path") or "."),
                label="Preview Scan Target",
            ),
        )
    batch = plugin.run(inputs=inputs, execution_context=execution_context, config=config)
    return {
        "ok": True,
        "project": project,
        "count": len(batch.items),
        "source": batch.source,
        "metadata": batch.metadata,
        "items": [dataclasses.asdict(item) for item in batch.items[: int(args.get("limit", 50))]],
    }


def tool_create_project_from_template(args: dict[str, Any]) -> dict[str, Any]:
    name = _safe_name(str(args.get("name") or ""), what="project name")
    template_name = str(args.get("template") or "").strip()
    if not template_name:
        raise ToolError("template is required", code="missing_template")
    template = _load_template(template_name)
    registry = ProjectRegistry()
    if name in registry.list_projects():
        raise ToolError(
            f"project {name!r} already exists",
            code="project_exists",
            hint="Choose a new project name or call get_graph/list_projects first.",
            suggested_tool="list_projects",
        )
    nodes = [
        _node_from_template(node, str(node["id"]), 0.0, 0.0)
        for node in template.get("nodes") or []
    ]
    if not nodes:
        raise ToolError("template contains no nodes", code="empty_template")
    edges = [
        Edge(
            from_id=str(edge.get("from") or edge.get("source")),
            to_id=str(edge.get("to") or edge.get("target")),
            when_target=edge.get("when_target"),
            required=bool(edge.get("required", False)),
            merge_policy=edge.get("merge_policy"),
            transform=edge.get("transform"),
            metadata=edge.get("metadata") or {},
        )
        for edge in template.get("edges") or []
    ]
    graph = ProjectGraph(
        schema_version=1,
        project=ProjectSpec(
            name=name,
            display_name=str(args.get("display_name") or template.get("display_name") or name),
            description=str(args.get("description") or template.get("description") or ""),
            metadata={"created_from_template": template_name},
            handoff_config={
                "output_mode": "both",
                "required_handoff_mode": "hardfail",
            },
        ),
        budget=BudgetSpec(
            daily_usd_cap=0.0,
            mode="hard",
            enforcers=[EnforcerSpec(kind="litellm", config={"daily_usd_cap": 0.0, "mode": "hard"})],
        ),
        nodes=nodes,
        edges=edges,
        triggers=[TriggerSpec(event="manual", path="mcp-launch")],
        extensions={},
    )
    validate_graph(graph)
    registry.save_project(graph)
    if bool(args.get("activate", False)):
        registry.set_active_project(name)
    return {
        "ok": True,
        "project": name,
        "activated": bool(args.get("activate", False)),
        "nodes": len(nodes),
        "edges": len(edges),
    }




def tool_preview_launch(args: dict[str, Any]) -> dict[str, Any]:
    registry = ProjectRegistry()
    project = str(args.get("project") or registry.active_project_name()).strip()
    preview = _graph_preview(project)
    preview["repo_path"] = args.get("repo_path") or str(PATHS.workspace_root)
    task_md = args.get("task_md")
    preview["task"] = f"{len(task_md)} character task" if isinstance(task_md, str) and task_md else "(default task)"
    preview["requires_confirm"] = True
    return preview


def tool_system_health(args: dict[str, Any]) -> dict[str, Any]:
    dashboard_url = str(args.get("dashboard_url") or "http://127.0.0.1:9191")
    gemma_url = str(args.get("gemma_url") or "http://127.0.0.1:11440/v1/models")
    local_5060_url = str(args.get("local_5060_url") or "http://127.0.0.1:11441/v1/models")
    return {
        "dashboard": _http_json(f"{dashboard_url.rstrip('/')}/api/graph/projects"),
        "watchdog_socket": _run_json_handler(launch_api.status()),
        "watchdog_unit": _run_json_handler(watchdog_control.unit_status()),
        "watchdog_diagnostics": _run_json_handler(watchdog_control.check_watchdog()),
        "containers": {
            "local_5060": _docker_container_status("local_5060"),
            "localvllm": _docker_container_status("localvllm"),
        },
        "llm_endpoints": {
            "gemma_local": _http_json(gemma_url),
            "local_5060": _http_json(local_5060_url),
        },
    }


def tool_watchdog_status(_: dict[str, Any]) -> dict[str, Any]:
    return {
        "socket": _run_json_handler(launch_api.status()),
        "unit": _run_json_handler(watchdog_control.unit_status()),
        "diagnostics": _run_json_handler(watchdog_control.check_watchdog()),
    }


def tool_start_protocol(args: dict[str, Any]) -> dict[str, Any]:
    project = str(args.get("project") or ProjectRegistry().active_project_name()).strip()
    include_system = bool(args.get("include_system_health", False))
    payload: dict[str, Any] = {
        "ok": True,
        "project": project,
        "protocol": [
            {
                "step": "health",
                "tools": ["health", "watchdog_status", "system_health"],
                "why": "Confirm dashboard, watchdog, paths, projects, and endpoints before work starts.",
            },
            {
                "step": "gemma_preflight",
                "tools": ["gemma_pool_status", "local_5060_status", "llm_endpoint_probe"],
                "why": "Probe local model endpoints before /gemma dispatch.",
            },
            {
                "step": "orientation",
                "tools": ["list_projects", "get_graph", "find_nodes", "validate_graph"],
                "why": "Understand the active graph and catch invalid edits early.",
            },
            {
                "step": "live_run",
                "tools": ["project_activity", "recent_runs", "get_run_nodes", "run_logs"],
                "why": "Watch active project execution and inspect completed/failed nodes.",
            },
            {
                "step": "regression_diff",
                "tools": ["compare_runs", "run_diff_summary", "snapshot_diff"],
                "why": "Compare what changed when behavior regresses.",
            },
            {
                "step": "self_audit",
                "tools": ["launch_red_team_diff"],
                "why": "Run red_team against git diff HEAD before handing work back.",
            },
        ],
        "health": tool_health({}),
        "watchdog_status": tool_watchdog_status({}),
        "project_activity": tool_project_activity({"project": project, "limit": 5}),
    }
    if include_system:
        payload["system_health"] = tool_system_health({})
    return payload




def tool_project_activity(args: dict[str, Any]) -> dict[str, Any]:
    project = str(args.get("project") or ProjectRegistry().active_project_name()).strip()
    limit = max(1, min(int(args.get("limit", 10)), 50))
    rows = _json_handler_payload(run_monitor.list_runs(limit=5000)).get("runs") or []
    project_rows = [row for row in rows if row.get("project_name") == project]
    active = [row for row in project_rows if row.get("status") in {"running", "paused"}]
    recent = project_rows[:limit]
    return {
        "ok": True,
        "project": project,
        "watchdog": _run_json_handler(launch_api.status()),
        "active_runs": [_activity_for_run(row) for row in active],
        "recent_runs": [_activity_for_run(row) for row in recent],
        "poll_hint": "Call project_activity again, or get_run_nodes for a specific run_id, to watch live progress.",
    }


def tool_start_watchdog(args: dict[str, Any]) -> dict[str, Any]:
    if args.get("confirm") is not True:
        raise ToolError(
            "start_watchdog requires confirm=true",
            code="confirmation_required",
            hint="Starting the watchdog can launch/observe active projects; call watchdog_status first if unsure.",
            suggested_tool="watchdog_status",
        )
    return _json_handler_payload(watchdog_control.start_watchdog())


def tool_stop_watchdog(args: dict[str, Any]) -> dict[str, Any]:
    if args.get("confirm") is not True:
        raise ToolError(
            "stop_watchdog requires confirm=true",
            code="confirmation_required",
            hint="Stopping the watchdog can interrupt graph automation; call watchdog_status first if unsure.",
            suggested_tool="watchdog_status",
        )
    return _json_handler_payload(watchdog_control.stop_watchdog())


def tool_watchdog_journal(args: dict[str, Any]) -> dict[str, Any]:
    lines = int(args.get("lines", 80))
    return _json_handler_payload(watchdog_control.journal_tail(lines))


def tool_list_artifacts(args: dict[str, Any]) -> dict[str, Any]:
    root_name = str(args.get("root") or "all")
    suffix = str(args.get("suffix") or "").strip()
    limit = max(1, min(int(args.get("limit", 50)), 500))
    project = str(args.get("project") or "").strip()
    run_id = str(args.get("run_id") or "").strip()
    since = str(args.get("since") or "").strip()
    min_size = args.get("min_size")
    max_size = args.get("max_size")
    roots = ARTIFACT_ROOTS
    if root_name != "all":
        root_map = {
            "red_team": ARTIFACT_ROOTS[0],
            "reports": ARTIFACT_ROOTS[1],
            "runs": ARTIFACT_ROOTS[2],
        }
        if root_name not in root_map:
            raise ToolError("root must be one of all, red_team, reports, runs", code="invalid_root")
        roots = (root_map[root_name],)

    rows: list[dict[str, Any]] = []
    for root in roots:
        if not root.exists():
            continue
        for path in root.rglob("*"):
            if not path.is_file():
                continue
            if suffix and not path.name.endswith(suffix):
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            modified_at = datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat()
            path_text = str(path)
            if project and project not in path_text:
                continue
            if run_id and run_id not in path_text:
                continue
            if since and modified_at < since:
                continue
            if min_size is not None and stat.st_size < int(min_size):
                continue
            if max_size is not None and stat.st_size > int(max_size):
                continue
            rows.append({
                "path": str(path),
                "relative_path": str(path.relative_to(PATHS.workspace_root)) if path.is_relative_to(PATHS.workspace_root) else str(path),
                "size_bytes": stat.st_size,
                "modified_at": modified_at,
            })
    rows.sort(key=lambda item: item["modified_at"], reverse=True)
    return {"artifacts": rows[:limit], "filters": {"project": project or None, "run_id": run_id or None, "since": since or None}}


def tool_read_artifact(args: dict[str, Any]) -> dict[str, Any]:
    path = _safe_artifact_path(str(args.get("path") or ""))
    max_bytes = max(1, min(int(args.get("max_bytes", 200_000)), 2_000_000))
    if not path.exists() or not path.is_file():
        raise ToolError(f"artifact not found: {path}", code="artifact_not_found")
    data = path.read_bytes()[:max_bytes]
    text = data.decode("utf-8", errors="replace")
    return {
        "path": str(path),
        "size_bytes": path.stat().st_size,
        "truncated": path.stat().st_size > max_bytes,
        "text": text,
    }


def tool_delete_template(args: dict[str, Any]) -> dict[str, Any]:
    name = _safe_name(str(args.get("name") or ""), what="template name")
    path = _template_path(name)
    if not path.exists():
        raise ToolError(f"template {name!r} not found", code="template_not_found")
    path.unlink()
    return {"ok": True, "deleted": name}


def tool_rename_template(args: dict[str, Any]) -> dict[str, Any]:
    old_name = _safe_name(str(args.get("old_name") or ""), what="old template name")
    new_name = _safe_name(str(args.get("new_name") or ""), what="new template name")
    old_path = _template_path(old_name)
    new_path = _template_path(new_name)
    if not old_path.exists():
        raise ToolError(f"template {old_name!r} not found", code="template_not_found")
    if new_path.exists():
        raise ToolError(f"template {new_name!r} already exists", code="template_exists")
    data = json.loads(old_path.read_text(encoding="utf-8"))
    data["name"] = new_name
    if not data.get("display_name") or data.get("display_name") == old_name:
        data["display_name"] = new_name.replace("_", " ").title()
    new_path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    old_path.unlink()
    return {"ok": True, "old_name": old_name, "new_name": new_name, "template": data}


def tool_abort_launch(args: dict[str, Any]) -> dict[str, Any]:
    if _dry_run(args):
        return {"ok": True, "dry_run": True, "watchdog_command": {"cmd": "abort"}}
    return _json_handler_payload(launch_api.abort())


def tool_reload_plugins(args: dict[str, Any]) -> dict[str, Any]:
    if _dry_run(args):
        return {"ok": True, "dry_run": True, "watchdog_command": {"cmd": "reload_plugins"}}
    return _json_handler_payload(launch_api.reload_plugins())


def tool_stop_orphan_watchdogs(args: dict[str, Any]) -> dict[str, Any]:
    if _dry_run(args):
        return {"ok": True, "dry_run": True, "effect": "would stop orphan watchdog processes"}
    return _json_handler_payload(watchdog_control.stop_orphan_watchdogs())


def tool_watchdog_unit_status(_: dict[str, Any]) -> dict[str, Any]:
    return _json_handler_payload(watchdog_control.unit_status())


def tool_watchdog_check(_: dict[str, Any]) -> dict[str, Any]:
    return _json_handler_payload(watchdog_control.check_watchdog())


def tool_launch_status(_: dict[str, Any]) -> dict[str, Any]:
    return _json_handler_payload(launch_api.status())


def tool_scaffold_plugin(args: dict[str, Any]) -> dict[str, Any]:
    if _dry_run(args):
        role = str(args.get("role") or "")
        kind = str(args.get("kind") or "")
        return {"ok": True, "dry_run": True, "would_create": [f"plugins/{role}_{kind}.py"]}
    return _json_handler_payload(files_api.scaffold_plugin(args))


def tool_validate_plugin(args: dict[str, Any]) -> dict[str, Any]:
    return _json_handler_payload(files_api.plugin_validate(args))


def tool_test_plugin(args: dict[str, Any]) -> dict[str, Any]:
    return _json_handler_payload(files_api.plugin_test(args))


def tool_import_plugin(args: dict[str, Any]) -> dict[str, Any]:
    if _dry_run(args):
        return {"ok": True, "dry_run": True, "path": args.get("path"), "effect": "would import plugin bundle"}
    return _json_handler_payload(files_api.plugin_import(args))


def tool_export_plugin(args: dict[str, Any]) -> dict[str, Any]:
    rel = str(args.get("path") or "").strip()
    status, headers, body = files_api.plugin_export(rel)
    if status >= 400:
        return _json_handler_payload((status, headers, body))
    import base64
    return {
        "ok": True,
        "path": rel,
        "content_type": headers.get("Content-Type"),
        "filename": headers.get("Content-Disposition", ""),
        "base64": base64.b64encode(body).decode("ascii"),
    }


def tool_plugin_lifecycle(args: dict[str, Any]) -> dict[str, Any]:
    action = str(args.get("action") or "").strip()
    if action not in {"rename", "duplicate", "archive", "delete"}:
        raise ToolError("action must be rename, duplicate, archive, or delete", code="invalid_action")
    if _dry_run(args):
        return {"ok": True, "dry_run": True, "action": action, "path": args.get("path")}
    return _json_handler_payload(files_api.plugin_lifecycle(action, args))


def tool_reload_plugin_pack(_: dict[str, Any]) -> dict[str, Any]:
    return _json_handler_payload(files_api.plugin_reload())


def tool_list_files(_: dict[str, Any]) -> dict[str, Any]:
    return _json_handler_payload(files_api.list_files())


def tool_read_orchestrator_file(args: dict[str, Any]) -> dict[str, Any]:
    rel = str(args.get("rel_path") or args.get("path") or "").strip()
    text = _handler_text(files_api.read_file(rel))
    return {"path": rel, "text": text}


def tool_write_orchestrator_file(args: dict[str, Any]) -> dict[str, Any]:
    rel = str(args.get("rel_path") or args.get("path") or "").strip()
    source = args.get("source")
    if not isinstance(source, str):
        raise ToolError("source must be a string", code="invalid_source")
    if _dry_run(args):
        before = ""
        with contextlib.suppress(Exception):
            before = _handler_text(files_api.read_file(rel))
        return {
            "ok": True,
            "dry_run": True,
            "path": rel,
            "diff": "".join(difflib.unified_diff(
                before.splitlines(True),
                source.splitlines(True),
                fromfile=f"a/{rel}",
                tofile=f"b/{rel}",
            )),
            **_mutation_note(args),
        }
    return _json_handler_payload(files_api.write_file(rel, source, author="mcp"))


def _annotation_project(args: dict[str, Any]) -> str:
    project = str(args.get("project") or "").strip()
    return project or ProjectRegistry().active_project_name()


def tool_get_annotations(args: dict[str, Any]) -> dict[str, Any]:
    """Notes and tier groups drawn over a graph — never executed."""
    return _json_handler_payload(
        annotations_api.get_annotations(_annotation_project(args)))


def tool_set_annotations(args: dict[str, Any]) -> dict[str, Any]:
    project = _annotation_project(args)
    payload = {
        "notes": args.get("notes", []),
        "groups": args.get("groups", []),
    }
    if _dry_run(args):
        # Validate on a dry run too — the point of dry_run is to learn the
        # payload is wrong before it is written, not after.
        try:
            validate_annotations(payload)
        except ValueError as exc:
            raise ToolError(str(exc)) from exc
        return {
            "dry_run": True, "project": project,
            "notes": len(payload["notes"]), "groups": len(payload["groups"]),
            **_mutation_note(args),
        }
    return _json_handler_payload(annotations_api.save_annotations(project, payload))


def tool_list_design_docs(args: dict[str, Any]) -> dict[str, Any]:
    """Design docs are the inert half of this tool — see plan 0005."""
    return _json_handler_payload(designs_api.list_designs())


def tool_read_design_doc(args: dict[str, Any]) -> dict[str, Any]:
    slug = str(args.get("slug") or "").strip()
    text = _handler_text(designs_api.read_design(slug))
    return {"slug": slug, "markdown": text}


def tool_write_design_doc(args: dict[str, Any]) -> dict[str, Any]:
    slug = str(args.get("slug") or "").strip()
    markdown = str(args.get("markdown") or "")
    if _dry_run(args):
        # Resolve the slug even on a dry run, so an unusable name is
        # reported now rather than on the write the caller thinks is safe.
        target = designs_api.resolve(slug)
        if target is None:
            raise ToolError(f"slug not allowed: {slug!r}")
        return {
            "dry_run": True,
            "slug": slug,
            "path": str(target),
            "would_create": not target.exists(),
            "bytes": len(markdown.encode("utf-8")),
            **_mutation_note(args),
        }
    return _json_handler_payload(designs_api.write_design(slug, markdown))


def tool_read_widget(args: dict[str, Any]) -> dict[str, Any]:
    filename = str(args.get("filename") or "").strip()
    text = _handler_text(node_edit.serve_widget(filename))
    return {"filename": filename, "text": text}


def tool_stream_run(args: dict[str, Any]) -> dict[str, Any]:
    run_id = str(args.get("run_id") or "").strip()
    return {"run_id": run_id, "sse": _handler_text(run_monitor.stream_run(run_id))}


def tool_get_run_nodes(args: dict[str, Any]) -> dict[str, Any]:
    run_id = str(args.get("run_id") or "").strip()
    return _json_handler_payload(run_monitor.get_run_nodes(run_id))


def tool_list_runs(args: dict[str, Any]) -> dict[str, Any]:
    limit = max(1, min(int(args.get("limit", 20)), 500))
    project = str(args.get("project") or "").strip()
    status = str(args.get("status") or "").strip()
    since = str(args.get("since") or "").strip()
    rows = _json_handler_payload(run_monitor.list_runs(limit=5000)).get("runs") or []
    if project:
        rows = [row for row in rows if row.get("project_name") == project]
    if status:
        rows = [row for row in rows if row.get("status") == status]
    if since:
        rows = [row for row in rows if str(row.get("started_at") or "") >= since]
    return {"runs": rows[:limit], "filters": {"project": project or None, "status": status or None, "since": since or None}}


def tool_run_logs(args: dict[str, Any]) -> dict[str, Any]:
    run_id = str(args.get("run_id") or "").strip()
    node_id = str(args.get("node_id") or "").strip()
    run_dir = _run_dir(run_id)
    candidates = [run_dir / "stderr.log", run_dir / "stdout.log", run_dir / "runtime.log"]
    if node_id:
        candidates.extend([run_dir / f"{node_id}.log", run_dir / node_id / "stderr.log"])
    logs = []
    for path in candidates:
        if path.exists() and path.is_file():
            logs.append({"path": str(path), "text": path.read_text(encoding="utf-8", errors="replace")[-200_000:]})
    return {
        "ok": bool(logs),
        "run_id": run_id,
        "node_id": node_id or None,
        "logs": logs,
        "hint": None if logs else "No separate log files exist for this run; inspect get_run output or watchdog_journal.",
    }




def tool_run_cost(args: dict[str, Any]) -> dict[str, Any]:
    run_id = str(args.get("run_id") or "").strip()
    run = _read_run_state(run_id)
    nodes = []
    total_duration = 0.0
    total_cost = 0.0
    total_in = 0
    total_out = 0
    metered = 0
    for node_id, out in (run.get("outputs") or {}).items():
        duration = float(out.get("duration_seconds") or 0.0)
        cost, cost_source = _node_cost(out)
        usage = out.get("usage") if isinstance(out.get("usage"), dict) else None
        total_duration += duration
        total_cost += cost
        if usage:
            metered += 1
            if isinstance(usage.get("input_tokens"), (int, float)):
                total_in += int(usage["input_tokens"])
            if isinstance(usage.get("output_tokens"), (int, float)):
                total_out += int(usage["output_tokens"])
        nodes.append({
            "node_id": node_id, "duration_seconds": duration,
            "cost_usd": cost, "cost_source": cost_source, "usage": usage,
        })
    return {
        "run_id": run_id,
        "schema_version": run.get("schema_version"),
        "graph_sha256": run.get("graph_sha256"),
        "wall_time_seconds": total_duration,
        "cost_usd": total_cost,
        "input_tokens": total_in,
        "output_tokens": total_out,
        "nodes_metered": metered,
        "nodes": nodes,
    }


def tool_run_diff_summary(args: dict[str, Any]) -> dict[str, Any]:
    run_id = str(args.get("run_id") or "").strip()
    run = _read_run_state(run_id)
    project = run.get("project_name")
    rows = _json_handler_payload(run_monitor.list_runs(limit=5000)).get("runs") or []
    candidates = [
        row for row in rows
        if row.get("project_name") == project
        and row.get("status") == "complete"
        and row.get("run_id") != run_id
        and str(row.get("started_at") or "") < str(run.get("started_at") or "")
    ]
    if not candidates:
        return {"ok": False, "run_id": run_id, "project": project, "error": "no previous complete run found"}
    baseline = candidates[0]["run_id"]
    diff = _json_handler_payload(run_monitor.compare_runs(baseline, run_id))
    return {"ok": True, "baseline_run_id": baseline, "run_id": run_id, "diff": diff}


def tool_apply_graph_diff(args: dict[str, Any]) -> dict[str, Any]:
    registry = ProjectRegistry()
    project = str(args.get("project") or registry.active_project_name()).strip()
    ops = args.get("ops")
    if not isinstance(ops, list):
        raise ToolError("ops must be a list", code="invalid_ops")
    graph = registry.load_project(project)
    after = _apply_graph_ops(graph, ops)
    return _save_graph_once(project, graph, after, reason=str(args.get("commit_message") or "mcp_apply_graph_diff"), args=args)


def tool_clone_node(args: dict[str, Any]) -> dict[str, Any]:
    registry = ProjectRegistry()
    project = str(args.get("project") or registry.active_project_name()).strip()
    graph = registry.load_project(project)
    node_id = str(args.get("node_id") or "").strip()
    new_id = str(args.get("new_id") or "").strip()
    if not new_id:
        raise ToolError("new_id is required", code="missing_node_id")
    old = graph.nodes[_node_index(graph, node_id)]
    dx = float(args.get("dx", 40.0))
    dy = float(args.get("dy", 40.0))
    clone = dataclasses.replace(
        old,
        id=new_id,
        ui=dataclasses.replace(
            old.ui,
            position=Position(old.ui.position.x + dx, old.ui.position.y + dy),
        ),
    )
    after = dataclasses.replace(graph, nodes=[*graph.nodes, clone])
    return _save_graph_once(project, graph, after, reason="mcp_clone_node", args=args)


def tool_bulk_remove_nodes(args: dict[str, Any]) -> dict[str, Any]:
    node_ids = args.get("node_ids")
    if not isinstance(node_ids, list):
        raise ToolError("node_ids must be a list", code="invalid_node_ids")
    ops = [{"op": "remove_node", "node_id": str(node_id)} for node_id in node_ids]
    return tool_apply_graph_diff({**args, "ops": ops})


def tool_validate_node(args: dict[str, Any]) -> dict[str, Any]:
    project = str(args.get("project") or ProjectRegistry().active_project_name()).strip()
    graph = ProjectRegistry().load_project(project)
    node = graph.nodes[_node_index(graph, str(args.get("node_id") or ""))]
    try:
        validate_graph(graph)
    except GraphValidationError as exc:
        return {"ok": False, "project": project, "node_id": node.id, "error": str(exc)}
    schema = tool_get_plugin_schema({"role": node.role, "kind": node.kind}).get("config_schema") or {}
    missing = []
    if isinstance(schema, dict):
        raw_required = schema.get("required")
        required: list[Any] = raw_required if isinstance(raw_required, list) else []
        missing = [key for key in required if key not in node.config]
    return {"ok": not missing, "project": project, "node_id": node.id, "role": node.role, "kind": node.kind, "missing_required_config": missing}


def tool_find_nodes(args: dict[str, Any]) -> dict[str, Any]:
    project = str(args.get("project") or ProjectRegistry().active_project_name()).strip()
    graph = ProjectRegistry().load_project(project)
    role = str(args.get("role") or "").strip()
    kind = str(args.get("kind") or "").strip()
    key = str(args.get("has_config_key") or "").strip()
    rows = []
    for node in graph.nodes:
        if role and node.role != role:
            continue
        if kind and node.kind != kind:
            continue
        if key and key not in (node.config or {}):
            continue
        rows.append(dataclasses.asdict(node))
    return {"project": project, "nodes": rows}


def tool_save_graph_layout(args: dict[str, Any]) -> dict[str, Any]:
    project = str(args.get("project") or ProjectRegistry().active_project_name()).strip()
    body = {"nodes": args.get("nodes") or [], "edges": args.get("edges") or []}
    if _dry_run(args):
        return {"ok": True, "dry_run": True, "project": project, "nodes": len(body["nodes"]), "edges": len(body["edges"])}
    return _json_handler_payload(graph_edit.save_graph_layout(project, body))


def tool_create_project(args: dict[str, Any]) -> dict[str, Any]:
    if _dry_run(args):
        return {"ok": True, "dry_run": True, "name": args.get("name"), "effect": "would create project"}
    return _json_handler_payload(graph_edit.create_project(args))


def tool_discover_repos(_: dict[str, Any]) -> dict[str, Any]:
    return _json_handler_payload(repos_api.discover())


def tool_list_directory(args: dict[str, Any]) -> dict[str, Any]:
    return _json_handler_payload(repos_api.list_directory(
        str(args.get("path") or "") or None,
        include_files=bool(args.get("include_files", False)),
        recursive=bool(args.get("recursive", False)),
    ))




def tool_list_triggers(args: dict[str, Any]) -> dict[str, Any]:
    project = str(args.get("project") or ProjectRegistry().active_project_name()).strip()
    graph = ProjectRegistry().load_project(project)
    return {"project": project, "triggers": [dataclasses.asdict(trigger) for trigger in graph.triggers]}


def tool_add_trigger(args: dict[str, Any]) -> dict[str, Any]:
    project = str(args.get("project") or ProjectRegistry().active_project_name()).strip()
    kind = str(args.get("kind") or args.get("event") or "").strip()
    event = {"path": "path_modified", "timer": "on_calendar"}.get(kind, kind)
    raw_metadata = args.get("metadata")
    metadata: dict[str, Any] = raw_metadata if isinstance(raw_metadata, dict) else {}
    trigger = TriggerSpec(
        event=event,
        path=args.get("path"),
        schedule=args.get("schedule") or args.get("on_calendar"),
        metadata=metadata,
    )
    graph = ProjectRegistry().load_project(project)
    after = dataclasses.replace(graph, triggers=[*graph.triggers, trigger])
    return _save_graph_once(project, graph, after, reason="mcp_add_trigger", args=args)


def tool_install_triggers(args: dict[str, Any]) -> dict[str, Any]:
    project = str(args.get("project") or ProjectRegistry().active_project_name()).strip()
    graph = ProjectRegistry().load_project(project)
    rendered = graph_triggers.render_unit_files(graph, _project_graph_path(project))
    if _dry_run(args):
        return {"ok": True, "dry_run": True, "units": [_json_safe(unit) for unit in rendered]}
    written = graph_triggers.install(graph, _project_graph_path(project))
    return {"ok": True, "project": project, "written": [str(path) for path in written]}


def tool_uninstall_triggers(args: dict[str, Any]) -> dict[str, Any]:
    project = str(args.get("project") or ProjectRegistry().active_project_name()).strip()
    graph = ProjectRegistry().load_project(project)
    units = graph_triggers.render_unit_files(graph, _project_graph_path(project))
    paths = []
    for unit in units:
        paths.extend([
            graph_triggers.DEFAULT_SYSTEMD_USER_DIR / unit.trigger_filename,
            graph_triggers.DEFAULT_SYSTEMD_USER_DIR / unit.service_filename,
        ])
    if _dry_run(args):
        return {"ok": True, "dry_run": True, "would_remove": [str(path) for path in paths]}
    removed = []
    for path in paths:
        if path.exists():
            path.unlink()
            removed.append(str(path))
    return {"ok": True, "project": project, "removed": removed}


def tool_trigger_history(args: dict[str, Any]) -> dict[str, Any]:
    project = str(args.get("project") or ProjectRegistry().active_project_name()).strip()
    graph = ProjectRegistry().load_project(project)
    units = graph_triggers.render_unit_files(graph, _project_graph_path(project))
    limit = max(1, min(int(args.get("limit", 50)), 500))
    rows = []
    for unit in units:
        for name in (unit.trigger_filename, unit.service_filename):
            proc = subprocess.run(
                ["journalctl", "--user", "-u", name, "-n", str(limit), "--no-pager"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            rows.append({"unit": name, "ok": proc.returncode == 0, "text": proc.stdout[-50_000:], "error": proc.stderr.strip()})
    return {"project": project, "history": rows}


def tool_get_beacon_state(args: dict[str, Any]) -> dict[str, Any]:
    project = str(args.get("project") or ProjectRegistry().active_project_name()).strip()
    graph = ProjectRegistry().load_project(project)
    cfg = graph.project.beacon_config or {}
    path = Path(str(cfg.get("default_beacon_path") or PATHS.workspace_root / "ai-queue" / "orchestrator_status" / "handoff_status.md"))
    if not path.is_absolute():
        path = PATHS.workspace_root / path
    exists = path.exists()
    return {"project": project, "beacon_config": cfg, "path": str(path), "exists": exists, "text": path.read_text(encoding="utf-8", errors="replace")[-20_000:] if exists else ""}


def tool_export_template(args: dict[str, Any]) -> dict[str, Any]:
    name = _safe_name(str(args.get("name") or ""), what="template name")
    data = _load_template(name)
    out_path_raw = args.get("path")
    if out_path_raw:
        out_path = Path(str(out_path_raw))
        if not out_path.is_absolute():
            out_path = PATHS.workspace_root / out_path
        if _dry_run(args):
            return {"ok": True, "dry_run": True, "template": data, "path": str(out_path)}
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return {"ok": True, "name": name, "path": str(out_path)}
    return {"ok": True, "name": name, "template": data}


def tool_import_template(args: dict[str, Any]) -> dict[str, Any]:
    raw_json = args.get("json")
    if isinstance(raw_json, dict):
        data = raw_json
    else:
        raw_path = str(args.get("path") or "").strip()
        if not raw_path:
            raise ToolError("path or json is required", code="missing_template")
        path = Path(raw_path)
        if not path.is_absolute():
            path = PATHS.workspace_root / path
        data = json.loads(path.read_text(encoding="utf-8"))
    name = _safe_name(str(args.get("name") or data.get("name") or ""), what="template name")
    data["name"] = name
    if _dry_run(args):
        return {"ok": True, "dry_run": True, "template": data}
    TEMPLATES_DIR.mkdir(parents=True, exist_ok=True)
    _template_path(name).write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return {"ok": True, "name": name, "template": data}


def tool_template_diff(args: dict[str, Any]) -> dict[str, Any]:
    left = str(args.get("left") or "").strip()
    right = str(args.get("right") or "").strip()
    l_text = json.dumps(_load_template(left), indent=2, sort_keys=True).splitlines(True)
    r_text = json.dumps(_load_template(right), indent=2, sort_keys=True).splitlines(True)
    return {"left": left, "right": right, "diff": "".join(difflib.unified_diff(l_text, r_text, fromfile=left, tofile=right))}


def tool_template_preview(args: dict[str, Any]) -> dict[str, Any]:
    name = str(args.get("name") or "").strip()
    data = _load_template(name)
    nodes = data.get("nodes") or []
    edges = data.get("edges") or []
    return {
        "name": name,
        "nodes": len(nodes),
        "edges": len(edges),
        "plugin_requirements": sorted({f"{n.get('role')}/{n.get('kind')}" for n in nodes}),
        "scan_targets": [n.get("config") for n in nodes if n.get("kind") == "scan_target"],
    }


def tool_template_parameters(args: dict[str, Any]) -> dict[str, Any]:
    name = str(args.get("name") or "").strip()
    data = _load_template(name)
    text = json.dumps(data)
    params = sorted(set(re.findall(r"\{\{\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*\}\}", text)))
    return {"name": name, "parameters": params}




def tool_apply_template_with_params(args: dict[str, Any]) -> dict[str, Any]:
    raw_params = args.get("params")
    params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}
    template = _substitute_params(_load_template(str(args.get("template") or "")), params)
    tmp_name = f"__mcp_tmp_{datetime.now(timezone.utc).strftime('%H%M%S%f')}"
    if _dry_run(args):
        return {"ok": True, "dry_run": True, "template": template}
    TEMPLATES_DIR.mkdir(parents=True, exist_ok=True)
    _template_path(tmp_name).write_text(json.dumps({**template, "name": tmp_name}, indent=2, sort_keys=True), encoding="utf-8")
    try:
        return tool_apply_template({**args, "template": tmp_name})
    finally:
        with contextlib.suppress(OSError):
            _template_path(tmp_name).unlink()






def tool_delete_snapshot(args: dict[str, Any]) -> dict[str, Any]:
    project = str(args.get("project") or ProjectRegistry().active_project_name()).strip()
    snapshot_id = _safe_snapshot_name(str(args.get("snapshot_id") or ""))
    path = _snapshot_root(project) / f"{snapshot_id}.json"
    if not path.exists():
        raise ToolError(f"snapshot {snapshot_id!r} not found", code="snapshot_not_found")
    if _dry_run(args):
        return {"ok": True, "dry_run": True, "would_delete": str(path)}
    path.unlink()
    return {"ok": True, "deleted": snapshot_id, "project": project}


def tool_prune_snapshots(args: dict[str, Any]) -> dict[str, Any]:
    project = str(args.get("project") or ProjectRegistry().active_project_name()).strip()
    keep_last = max(0, int(args.get("keep_last", 10)))
    paths = sorted(_snapshot_root(project).glob("*.json"), reverse=True)
    victims = paths[keep_last:]
    if _dry_run(args):
        return {"ok": True, "dry_run": True, "would_delete": [path.name for path in victims]}
    for path in victims:
        path.unlink()
    return {"ok": True, "project": project, "deleted": [path.name for path in victims]}




def tool_snapshot_diff(args: dict[str, Any]) -> dict[str, Any]:
    project = str(args.get("project") or ProjectRegistry().active_project_name()).strip()
    left = str(args.get("left_id") or args.get("left") or "").strip()
    right = str(args.get("right_id") or args.get("right") or "").strip()
    l_text = json.dumps(_load_snapshot(project, left).get("graph"), indent=2, sort_keys=True).splitlines(True)
    r_text = json.dumps(_load_snapshot(project, right).get("graph"), indent=2, sort_keys=True).splitlines(True)
    return {"project": project, "left": left, "right": right, "diff": "".join(difflib.unified_diff(l_text, r_text, fromfile=left, tofile=right))}


def tool_tag_snapshot(args: dict[str, Any]) -> dict[str, Any]:
    project = str(args.get("project") or ProjectRegistry().active_project_name()).strip()
    snapshot_id = str(args.get("snapshot_id") or "").strip()
    tag = _safe_name(str(args.get("tag") or ""), what="snapshot tag")
    path = _snapshot_root(project) / f"{_safe_snapshot_name(snapshot_id)}.json"
    if not path.exists():
        raise ToolError(f"snapshot {snapshot_id!r} not found", code="snapshot_not_found")
    data = json.loads(path.read_text(encoding="utf-8"))
    data["tag"] = tag
    if _dry_run(args):
        return {"ok": True, "dry_run": True, "snapshot": data}
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return {"ok": True, "project": project, "snapshot_id": snapshot_id, "tag": tag}


def tool_read_artifact_range(args: dict[str, Any]) -> dict[str, Any]:
    path = _safe_artifact_path(str(args.get("path") or ""))
    offset = max(0, int(args.get("offset", 0)))
    length = max(1, min(int(args.get("length", 64_000)), 1_000_000))
    data = path.read_bytes()
    chunk = data[offset:offset + length]
    return {"path": str(path), "offset": offset, "length": len(chunk), "size_bytes": len(data), "text": chunk.decode("utf-8", errors="replace")}


def tool_tail_artifact(args: dict[str, Any]) -> dict[str, Any]:
    path = _safe_artifact_path(str(args.get("path") or ""))
    lines = max(1, min(int(args.get("lines", 80)), 5000))
    text = path.read_text(encoding="utf-8", errors="replace")
    return {"path": str(path), "lines": lines, "text": "\n".join(text.splitlines()[-lines:])}


def tool_delete_artifact(args: dict[str, Any]) -> dict[str, Any]:
    path = _safe_artifact_path(str(args.get("path") or ""))
    if args.get("confirm") is not True and not _dry_run(args):
        raise ToolError("delete_artifact requires confirm=true", code="confirmation_required")
    if _dry_run(args):
        return {"ok": True, "dry_run": True, "would_delete": str(path)}
    path.unlink()
    return {"ok": True, "deleted": str(path)}




def tool_export_project(args: dict[str, Any]) -> dict[str, Any]:
    project = str(args.get("name") or args.get("project") or ProjectRegistry().active_project_name()).strip()
    graph_path = _project_graph_path(project)
    if not graph_path.exists():
        raise ToolError(f"project {project!r} not found", code="project_not_found")
    out = _project_bundle_path(args.get("path"), project)
    if _dry_run(args):
        return {"ok": True, "dry_run": True, "project": project, "path": str(out)}
    out.parent.mkdir(parents=True, exist_ok=True)
    graph = json.loads(graph_path.read_text(encoding="utf-8"))
    requirements = sorted({f"{n.get('role')}/{n.get('kind')}" for n in graph.get("nodes", [])})
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(graph_path, f"projects/{graph_path.name}")
        zf.writestr("manifest.json", json.dumps({"project": project, "plugin_requirements": requirements}, indent=2))
    return {"ok": True, "project": project, "path": str(out), "plugin_requirements": requirements}


def tool_import_project(args: dict[str, Any]) -> dict[str, Any]:
    raw = str(args.get("path") or "").strip()
    if not raw:
        raise ToolError("path is required", code="missing_path")
    path = Path(raw)
    if not path.is_absolute():
        path = PATHS.workspace_root / path
    if not path.exists():
        raise ToolError(f"project bundle not found: {path}", code="not_found")
    with zipfile.ZipFile(path) as zf:
        graph_names = [name for name in zf.namelist() if name.startswith("projects/") and name.endswith(".graph.json")]
        if not graph_names:
            raise ToolError("bundle contains no project graph", code="invalid_bundle")
        data = json.loads(zf.read(graph_names[0]).decode("utf-8"))
    name = _safe_name(str(args.get("name") or data.get("project", {}).get("name") or ""), what="project name")
    data["project"]["name"] = name
    graph = _graph_from_dict(data)
    validate_graph(graph)
    if _dry_run(args):
        return {"ok": True, "dry_run": True, "project": name, "graph": graph_to_dict(graph)}
    ProjectRegistry().save_project(graph)
    return {"ok": True, "project": name}


def tool_clone_project(args: dict[str, Any]) -> dict[str, Any]:
    src = str(args.get("src") or args.get("source") or "").strip()
    dst = _safe_name(str(args.get("dst") or args.get("name") or ""), what="project name")
    graph = ProjectRegistry().load_project(src)
    data = graph_to_dict(graph)
    data["project"]["name"] = dst
    data["project"]["metadata"] = {**(data["project"].get("metadata") or {}), "cloned_from": src}
    cloned = _graph_from_dict(data)
    validate_graph(cloned)
    if _dry_run(args):
        return {"ok": True, "dry_run": True, "project": dst, "graph": graph_to_dict(cloned)}
    ProjectRegistry().save_project(cloned)
    return {"ok": True, "src": src, "dst": dst}


def tool_archive_project(args: dict[str, Any]) -> dict[str, Any]:
    name = _safe_name(str(args.get("name") or args.get("project") or ""), what="project name")
    src = _project_graph_path(name)
    if not src.exists():
        raise ToolError(f"project {name!r} not found", code="project_not_found")
    dest = PROJECT_ARCHIVE_DIR / src.name
    if _dry_run(args):
        return {"ok": True, "dry_run": True, "from": str(src), "to": str(dest)}
    PROJECT_ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dest))
    return {"ok": True, "archived": name, "path": str(dest)}


def tool_delete_project(args: dict[str, Any]) -> dict[str, Any]:
    name = _safe_name(str(args.get("name") or args.get("project") or ""), what="project name")
    if args.get("confirm") is not True and not _dry_run(args):
        raise ToolError("delete_project requires confirm=true", code="confirmation_required")
    if _dry_run(args):
        return {"ok": True, "dry_run": True, "would_delete": str(_project_graph_path(name))}
    ProjectRegistry().delete_project(name)
    return {"ok": True, "deleted": name}




def tool_list_plugin_constants(args: dict[str, Any]) -> dict[str, Any]:
    role = str(args.get("role") or "").strip()
    kind = str(args.get("kind") or "").strip()
    cls = _plugin_class(role, kind)
    module = importlib.import_module(cls.__module__)
    constants = {
        name: value for name, value in vars(module).items()
        if name.isupper() or name.startswith("_DEFAULT_")
        if isinstance(value, (str, int, float, bool, type(None), list, dict, tuple))
    }
    return {"role": role, "kind": kind, "module": cls.__module__, "constants": _json_safe(constants)}


def tool_set_plugin_constant(args: dict[str, Any]) -> dict[str, Any]:
    role = str(args.get("role") or "").strip()
    kind = str(args.get("kind") or "").strip()
    key = str(args.get("key") or "").strip()
    if not key:
        raise ToolError("key is required", code="missing_key")
    cls = _plugin_class(role, kind)
    module = importlib.import_module(cls.__module__)
    if not hasattr(module, key):
        raise ToolError(f"constant {key!r} not found", code="constant_not_found")
    old = getattr(module, key)
    value = args.get("value")
    if _dry_run(args):
        return {"ok": True, "dry_run": True, "module": cls.__module__, "key": key, "old_value": _json_safe(old), "new_value": value}
    setattr(module, key, value)
    return {
        "ok": True,
        "runtime_only": True,
        "warning": "This change is in-process only and will reset on reload/restart.",
        "module": cls.__module__,
        "key": key,
        "old_value": _json_safe(old),
        "new_value": _json_safe(value),
    }


def tool_plugin_capabilities(args: dict[str, Any]) -> dict[str, Any]:
    role = str(args.get("role") or "").strip()
    kind = str(args.get("kind") or "").strip()
    cls = _plugin_class(role, kind)
    methods = {name for name, value in inspect.getmembers(cls) if callable(value)}
    schema = cls.config_schema() if callable(getattr(cls, "config_schema", None)) else {}
    return {
        "role": role,
        "kind": kind,
        "module": cls.__module__,
        "supports_foreach": role != "primitive",
        "supports_streaming": "stream" in methods or bool(getattr(cls, "supports_streaming", False)),
        "supports_cancellation": "cancel" in methods or bool(getattr(cls, "supports_cancellation", False)),
        "has_custom_widget": isinstance(schema, dict) and bool(schema.get("$widget")),
        "methods": sorted(methods),
    }


def tool_llm_endpoint_probe(args: dict[str, Any]) -> dict[str, Any]:
    url = str(args.get("url") or "http://127.0.0.1:11440/v1/chat/completions").rstrip("/")
    model = str(args.get("model") or "default")
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": "Reply with exactly: ok"}],
        "max_tokens": 1,
        "temperature": 0,
    }
    try:
        req = Request(url, data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json", "Accept": "application/json"})
        with urlopen(req, timeout=float(args.get("timeout", 15))) as resp:
            raw = resp.read(65536).decode("utf-8", errors="replace")
            return {"ok": 200 <= resp.status < 400, "status": resp.status, "body": json.loads(raw)}
    except HTTPError as exc:
        return {"ok": False, "status": exc.code, "error": exc.read().decode("utf-8", errors="replace")[:2000]}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def tool_gemma_pool_status(args: dict[str, Any]) -> dict[str, Any]:
    url = str(args.get("url") or "http://127.0.0.1:11440/v1/models")
    return {"endpoint": url, "models": _http_json(url), "container": _docker_container_status("localvllm")}


def tool_local_5060_status(args: dict[str, Any]) -> dict[str, Any]:
    url = str(args.get("url") or "http://127.0.0.1:11441/v1/models")
    return {"endpoint": url, "models": _http_json(url), "container": _docker_container_status("local_5060")}


def tool_dashboard_routes(_: dict[str, Any]) -> dict[str, Any]:
    source = inspect.getsource(graph_dashboard.GraphDashboardHandler)
    routes = sorted(set(re.findall(r'path(?:\.startswith)?\s*\(\s*"([^"]+)"|path\s*==\s*"([^"]+)"', source)))
    flattened = sorted({item for pair in routes for item in pair if item})
    return {"routes": flattened}


def tool_mcp_capabilities(_: dict[str, Any]) -> dict[str, Any]:
    dashboard = tool_dashboard_routes({})["routes"]
    mapped_keywords = {
        "/api/graph/abort": "abort_launch",
        "/api/watchdog/reload-plugins": "reload_plugins",
        "/api/watchdog/stop-orphans": "stop_orphan_watchdogs",
        "/api/watchdog/unit-status": "watchdog_unit_status",
        "/api/watchdog/check": "watchdog_check",
        "/api/graph/watchdog-status": "launch_status",
        "/api/files": "list_files",
        "/api/repos/discover": "discover_repos",
        "/api/fs/ls": "list_directory",
    }
    return {
        "server": SERVER_NAME,
        "version": SERVER_VERSION,
        "tools": sorted(TOOLS),
        "tool_count": len(TOOLS),
        "dashboard_routes": dashboard,
        "known_route_mappings": mapped_keywords,
        "unmapped_dashboard_routes": [route for route in dashboard if route not in mapped_keywords],
    }




def tool_plugin_authoring_guide(_: dict[str, Any]) -> dict[str, Any]:
    return _plugin_authoring_guide_payload()


def tool_pause_run(args: dict[str, Any]) -> dict[str, Any]:
    run_id = str(args.get("run_id") or "").strip()
    if _dry_run(args):
        return {"ok": True, "dry_run": True, "run_id": run_id, "control": {"pause": True}}
    return _write_run_control(run_id, {"pause": True})


def tool_resume_run(args: dict[str, Any]) -> dict[str, Any]:
    run_id = str(args.get("run_id") or "").strip()
    if _dry_run(args):
        return {"ok": True, "dry_run": True, "run_id": run_id, "control": {"pause": False}}
    return _write_run_control(run_id, {"pause": False})


def tool_cancel_node(args: dict[str, Any]) -> dict[str, Any]:
    run_id = str(args.get("run_id") or "").strip()
    node_id = str(args.get("node_id") or "").strip()
    if not node_id:
        raise ToolError("node_id is required", code="missing_node_id")
    run = _read_run_state(run_id)
    if node_id in (run.get("outputs") or {}):
        raise ToolError("node already has an output; hard cancellation of completed/running plugins is unsupported", code="cancel_unsupported")
    if _dry_run(args):
        return {"ok": True, "dry_run": True, "run_id": run_id, "node_id": node_id, "control": {"cancel_nodes": [node_id]}}
    control_path = _run_dir(run_id) / "control.json"
    data: dict[str, Any] = {}
    if control_path.exists():
        with contextlib.suppress(OSError, json.JSONDecodeError):
            data = json.loads(control_path.read_text(encoding="utf-8"))
    cancel_nodes = sorted({*(data.get("cancel_nodes") or []), node_id})
    return _write_run_control(run_id, {"cancel_nodes": cancel_nodes})


def tool_rerun_from_node(args: dict[str, Any]) -> dict[str, Any]:
    run_id = str(args.get("run_id") or "").strip()
    node_id = str(args.get("node_id") or "").strip()
    if not node_id:
        raise ToolError("node_id is required", code="missing_node_id")
    run = _read_run_state(run_id)
    project = str(args.get("project") or run.get("project_name") or "").strip()
    graph = ProjectRegistry().load_project(project)
    if _node_index(graph, node_id) < 0:
        raise ToolError(f"node {node_id!r} not found", code="node_not_found")
    return {
        "ok": False,
        "code": "rerun_requires_runtime_rehydration",
        "recoverable": True,
        "run_id": run_id,
        "project": project,
        "node_id": node_id,
        "hint": "The control surface is present, but full NodeOutput rehydration for rerun_from_node is not safe with the current serialized state format.",
    }


# ============================================================================
# Architect-side tooling — added 2026-04-27
#
# These four tools close the orchestrator-developer experience loop:
#   read_staged          — review what an implementer dispatched
#   write_plugin_source  — author plugin code via MCP (vs direct Write)
#   validate_plugin_pack — regression check the plugin pack for known mistakes
#   validate_work_order  — lint a work-order at queue-time
# ============================================================================


_FILE_TRUNCATE_BYTES = 8192




def tool_read_staged(args: dict[str, Any]) -> dict[str, Any]:
    """Return staged files + static_check + meta + dispatch for one slice — inline.

    Closes the architect-review loop: instead of `ls + cat` against
    ai-queue/staged/<slice_id>/ + ai-queue/orchestrator_status/<slice_id>.dispatch.json,
    one tool call returns everything Doug/Claude needs to validate Gemma's output.
    """
    slice_id = str(args.get("slice_id") or "").strip()
    if not slice_id:
        raise ToolError("slice_id is required", code="missing_argument")
    repo = _infer_repo_path(args)
    staged_dir = repo / "ai-queue" / "staged" / slice_id
    status_dir = repo / "ai-queue" / "orchestrator_status"

    payload: dict[str, Any] = {
        "slice_id": slice_id,
        "staged_root": str(staged_dir),
        "exists": staged_dir.exists(),
        "files": [],
        "static_check": None,
        "meta": None,
        "dispatch": None,
    }

    # dispatch.json (always, even when staged dir absent — useful for impl_failed slices)
    dispatch_path = status_dir / f"{slice_id}.dispatch.json"
    if dispatch_path.exists():
        try:
            payload["dispatch"] = json.loads(dispatch_path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            payload["dispatch"] = {"_parse_error": f"{type(exc).__name__}: {exc}"}

    if not staged_dir.exists():
        return payload

    # static_check.json + meta.json from the staging dir root
    sc = staged_dir / "static_check.json"
    if sc.exists():
        try:
            payload["static_check"] = json.loads(sc.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            payload["static_check"] = {"_parse_error": f"{type(exc).__name__}: {exc}"}
    meta = staged_dir / "meta.json"
    if meta.exists():
        try:
            payload["meta"] = json.loads(meta.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            payload["meta"] = {"_parse_error": f"{type(exc).__name__}: {exc}"}

    # Walk the source tree under staged_dir/<rel_path>. Skip meta + static_check
    # at the root (already captured). Truncate large files.
    for root, _dirs, files in os.walk(staged_dir):
        for fn in files:
            full = Path(root) / fn
            rel_to_staged = full.relative_to(staged_dir)
            # Skip the two control files at the root
            if str(rel_to_staged) in ("static_check.json", "meta.json"):
                continue
            try:
                size = full.stat().st_size
                raw = full.read_bytes()
                truncated = size > _FILE_TRUNCATE_BYTES
                if truncated:
                    raw = raw[:_FILE_TRUNCATE_BYTES]
                try:
                    content = raw.decode("utf-8")
                except UnicodeDecodeError:
                    content = f"<binary, {size} bytes>"
                payload["files"].append({
                    "rel_path": str(rel_to_staged),
                    "bytes": size,
                    "truncated": truncated,
                    "content": content,
                })
            except Exception as exc:  # noqa: BLE001
                payload["files"].append({
                    "rel_path": str(rel_to_staged),
                    "_read_error": f"{type(exc).__name__}: {exc}",
                })
    payload["files"].sort(key=lambda x: x.get("rel_path", ""))
    return payload






def tool_validate_plugin_pack(_: dict[str, Any]) -> dict[str, Any]:
    """Regression check across all installed implementer + reviewer plugins.

    Catches the three classes of mistake observed during the phone-com
    sprint: paid-endpoint defaults (cost regression), commit-direct
    subclasses (broken staged-discipline), regex reviewers with no test
    coverage (e.g. the three_plane_check multi-line miss).
    """
    plugins_dir = Path(__file__).resolve().parent / "agents" / "plugins"
    if not plugins_dir.exists():
        raise ToolError(f"plugins dir not found: {plugins_dir}", code="not_found")
    all_findings: list[dict[str, Any]] = []
    files_scanned = 0
    for path in sorted(plugins_dir.glob("*.py")):
        if path.name.startswith("__"):
            continue
        files_scanned += 1
        all_findings.extend(_check_plugin_file(path))
    counts: dict[str, int] = {}
    for f in all_findings:
        counts[f["kind"]] = counts.get(f["kind"], 0) + 1
    severity_counts: dict[str, int] = {}
    for f in all_findings:
        sev = f.get("severity", "info")
        severity_counts[sev] = severity_counts.get(sev, 0) + 1
    return {
        "ok": severity_counts.get("high", 0) == 0 and severity_counts.get("error", 0) == 0,
        "files_scanned": files_scanned,
        "findings_count": len(all_findings),
        "kind_counts": counts,
        "severity_counts": severity_counts,
        "findings": all_findings,
    }


def tool_write_plugin_source(args: dict[str, Any]) -> dict[str, Any]:
    """Write a plugin source file + auto-reload. Refuses paid-endpoint defaults.

    Filename pattern matches the existing convention:
      role=implementer + kind=foo  → implementer_foo.py
      role=reviewer    + kind=foo  → reviewer_foo.py
      role=scanner     + kind=foo  → scanner_foo.py
      ... etc.
    """
    role = str(args.get("role") or "").strip()
    kind = str(args.get("kind") or "").strip()
    source = args.get("source")
    if not role or not kind or not isinstance(source, str) or not source:
        raise ToolError("role, kind, and source are required", code="missing_argument")
    if not re.match(r"^[a-z][a-z0-9_]*$", kind):
        raise ToolError("kind must be snake_case", code="bad_kind")
    if not re.match(r"^[a-z][a-z_]*$", role):
        raise ToolError("role must be snake_case", code="bad_role")
    dry_run = bool(args.get("dry_run"))

    # Refuse paid-endpoint defaults at write-time (unless explicitly bypassed
    # via allow_paid_endpoint=True — Doug/Claude can override for a one-off
    # plugin that genuinely needs cloud.)
    paid_hits = _check_source_for_paid_endpoint(source)
    paid_hits = [h for h in paid_hits if not h.lstrip().startswith("#")]
    if paid_hits and not bool(args.get("allow_paid_endpoint")):
        raise ToolError(
            "source contains paid-endpoint defaults — pass allow_paid_endpoint=True "
            "to override (rarely needed; local-vLLM is the canonical default)",
            code="paid_endpoint_blocked",
            hint=f"hits: {paid_hits[:3]}",
        )

    plugins_dir = Path(__file__).resolve().parent / "agents" / "plugins"
    target = plugins_dir / f"{role}_{kind}.py"
    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "would_write": str(target),
            "exists": target.exists(),
            "bytes": len(source.encode("utf-8")),
            "paid_endpoint_hits": paid_hits,
        }
    target.write_text(source, encoding="utf-8")

    # Auto-reload via the watchdog (best-effort — if watchdog isn't running
    # we still return the write success; caller can run reload_plugins manually).
    reload_result = None
    try:
        reload_result = tool_reload_plugins({})
    except Exception as exc:  # noqa: BLE001
        reload_result = {"_error": f"{type(exc).__name__}: {exc}"}
    return {
        "ok": True,
        "path": str(target),
        "bytes_written": len(source.encode("utf-8")),
        "reload": reload_result,
    }


def tool_validate_work_order(args: dict[str, Any]) -> dict[str, Any]:
    """Lint a work-order at queue-time.

    Catches malformed Contract blocks, broken depends_on chains, missing
    files_in, and the path-comment / files_in mismatch class. Returns
    {ok, findings, frontmatter, files_in, contract_preview}.
    """
    slice_id = str(args.get("slice_id") or "").strip()
    work_orders_dir = str(args.get("work_orders_dir") or "").strip()
    if not slice_id or not work_orders_dir:
        raise ToolError("slice_id and work_orders_dir are required", code="missing_argument")
    base = Path(work_orders_dir)
    matches = list(base.glob(f"{slice_id}.md")) + list(base.glob(f"{slice_id}*.md"))
    matches = [m for m in matches if m.stem == slice_id or m.stem.startswith(slice_id)]
    if not matches:
        raise ToolError(f"work-order {slice_id!r} not found in {work_orders_dir}", code="not_found")
    wo_path = matches[0]

    # Lazy import — continuous_dispatcher has the helpers we need.
    from orchestrator.agents.plugins.continuous_dispatcher import (
        _contract_preview,
        _read_files_in,
        _read_work_order_frontmatter,
    )

    findings: list[dict[str, Any]] = []
    fm = _read_work_order_frontmatter(wo_path)
    files_in = _read_files_in(wo_path)
    contract = _contract_preview(wo_path)

    # Frontmatter checks
    for required in ("slice_id", "sprint", "status"):
        if required not in fm:
            findings.append({"severity": "high", "field": required,
                             "message": f"frontmatter missing {required}"})
    if fm.get("status") not in ("pending", "in_progress", "merged", "blocked"):
        findings.append({"severity": "medium", "field": "status",
                         "message": f"unexpected status: {fm.get('status')!r} (expected pending/in_progress/merged/blocked)"})
    deps = fm.get("depends_on", [])
    if isinstance(deps, list):
        for dep in deps:
            dep_path = base / f"{dep}.md"
            if not dep_path.exists():
                findings.append({"severity": "high", "field": "depends_on",
                                 "message": f"depends_on {dep!r} → no work-order file at {dep_path.name}"})

    # files_in checks
    if not files_in:
        findings.append({"severity": "high", "field": "files_in",
                         "message": "files_in section empty or missing — the dispatcher's router can't route this slice"})

    # Contract checks
    if contract.get("would_inject"):
        cp = contract.get("rel_path")
        if cp and cp not in files_in:
            findings.append({"severity": "medium", "field": "contract",
                             "message": f"Contract path {cp!r} not in files_in — dispatcher will inject the test file but the implementer won't see it as part of the slice"})

    # Bytes-injected sanity
    if contract.get("would_inject") and contract.get("bytes_to_write", 0) < 200:
        findings.append({"severity": "low", "field": "contract",
                         "message": f"Contract block is suspiciously small ({contract.get('bytes_to_write')} bytes)"})

    severity_counts: dict[str, int] = {}
    for f in findings:
        sev = f.get("severity", "info")
        severity_counts[sev] = severity_counts.get(sev, 0) + 1

    return {
        "ok": severity_counts.get("high", 0) == 0,
        "slice_id": slice_id,
        "wo_path": str(wo_path),
        "frontmatter": fm,
        "files_in": files_in,
        "contract_preview": contract,
        "findings": findings,
        "severity_counts": severity_counts,
    }


TOOLS: dict[str, tuple[str, dict[str, Any], Callable[[dict[str, Any]], Any]]] = {
    "health": (
        "Show orchestrator MCP health, workspace paths, projects, and templates.",
        {"type": "object", "properties": {}},
        tool_health,
    ),
    "list_projects": (
        "List graph projects and identify the active project.",
        {"type": "object", "properties": {}},
        tool_list_projects,
    ),
    "set_active_project": (
        "Set the watchdog/dashboard active graph project.",
        {
            "type": "object",
            "properties": {"project": {"type": "string"}},
            "required": ["project"],
        },
        tool_set_active_project,
    ),
    "get_graph": (
        "Return the full graph JSON for a project, defaulting to active.",
        {"type": "object", "properties": {"project": {"type": "string"}}},
        tool_get_graph,
    ),
    "validate_graph": (
        "Run core graph validation for a project.",
        {"type": "object", "properties": {"project": {"type": "string"}}},
        tool_validate_graph,
    ),
    "list_templates": (
        "List saved graph templates.",
        {"type": "object", "properties": {}},
        tool_list_templates,
    ),
    "save_project_as_template": (
        "Save an existing project graph as a reusable template.",
        {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "name": {"type": "string"},
                "display_name": {"type": "string"},
                "description": {"type": "string"},
            },
            "required": ["name"],
        },
        tool_save_project_as_template,
    ),
    "apply_template": (
        "Clone a saved template into a project with fresh suffixed node IDs.",
        {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "template": {"type": "string"},
                "suffix": {"type": "string"},
                "offset_x": {"type": "number"},
                "offset_y": {"type": "number"},
            },
            "required": ["template"],
        },
        tool_apply_template,
    ),
    "launch_project": (
        "Launch a graph project through the watchdog socket. Requires confirm=true; call preview_launch first.",
        {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "reason": {"type": "string"},
                "task_md": {"type": "string"},
                "repo_path": {"type": "string"},
                "confirm": {"type": "boolean"},
            },
            "required": ["confirm"],
        },
        tool_launch_project,
    ),
    "launch_red_team_diff": (
        "Create/update a red_team_diff project scoped to git diff HEAD and optionally launch it. Requires confirm=true to launch.",
        {
            "type": "object",
            "properties": {
                "repo_path": {"type": "string"},
                "base_ref": {"type": "string", "default": "HEAD"},
                "source_project": {"type": "string", "default": "red_team"},
                "project": {"type": "string", "default": "red_team_diff"},
                "output_path": {"type": "string"},
                "include_untracked": {"type": "boolean", "default": True},
                "limit": {"type": "integer", "default": 50},
                "reason": {"type": "string"},
                "confirm": {"type": "boolean"},
            },
        },
        tool_launch_red_team_diff,
    ),
    "preview_launch": (
        "Preview launch scope, scan targets, output files, nodes, and warnings before launching.",
        {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "task_md": {"type": "string"},
                "repo_path": {"type": "string"},
            },
        },
        tool_preview_launch,
    ),
    "recent_runs": (
        "List recent graph runs.",
        {
            "type": "object",
            "properties": {"limit": {"type": "integer", "default": 10}},
        },
        tool_recent_runs,
    ),
    "get_run": (
        "Return full state.json for a run.",
        {
            "type": "object",
            "properties": {"run_id": {"type": "string"}},
            "required": ["run_id"],
        },
        tool_get_run,
    ),
    "get_run_node_output": (
        "Return one node output from a run.",
        {
            "type": "object",
            "properties": {
                "run_id": {"type": "string"},
                "node_id": {"type": "string"},
            },
            "required": ["run_id", "node_id"],
        },
        tool_get_run_node_output,
    ),
    "compare_runs": (
        "Compare two graph runs and report changed node outputs/statuses.",
        {
            "type": "object",
            "properties": {
                "left_run_id": {"type": "string"},
                "right_run_id": {"type": "string"},
            },
            "required": ["left_run_id", "right_run_id"],
        },
        tool_compare_runs,
    ),
    "list_graph_snapshots": (
        "List restorable graph snapshots for a project.",
        {"type": "object", "properties": {"project": {"type": "string"}}},
        tool_list_graph_snapshots,
    ),
    "create_graph_snapshot": (
        "Create a manual graph checkpoint for a project.",
        {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "reason": {"type": "string", "default": "mcp_checkpoint"},
            },
        },
        tool_create_graph_snapshot,
    ),
    "restore_graph_snapshot": (
        "Restore a graph snapshot. Requires confirm=true.",
        {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "snapshot_id": {"type": "string"},
                "confirm": {"type": "boolean"},
            },
            "required": ["snapshot_id", "confirm"],
        },
        tool_restore_graph_snapshot,
    ),
    "list_plugins": (
        "List registered graph plugins and their config schemas.",
        {"type": "object", "properties": {}},
        tool_list_plugins,
    ),
    "get_plugin_schema": (
        "Return one registered plugin's config schema.",
        {
            "type": "object",
            "properties": {
                "role": {"type": "string"},
                "kind": {"type": "string"},
            },
            "required": ["role", "kind"],
        },
        tool_get_plugin_schema,
    ),
    "add_node": (
        "Add a graph node to a project.",
        {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "node_id": {"type": "string"},
                "role": {"type": "string"},
                "kind": {"type": "string"},
                "config": {"type": "object"},
                "metadata": {"type": "object"},
                "position": {"type": "object"},
                "x": {"type": "number"},
                "y": {"type": "number"},
            },
            "required": ["node_id", "role", "kind"],
        },
        tool_add_node,
    ),
    "remove_node": (
        "Remove a graph node and its incident edges.",
        {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "node_id": {"type": "string"},
            },
            "required": ["node_id"],
        },
        tool_remove_node,
    ),
    "connect_nodes": (
        "Add an edge between two graph nodes.",
        {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "source": {"type": "string"},
                "target": {"type": "string"},
                "when_target": {"type": "string"},
                "required": {"type": "boolean"},
                "merge_policy": {"type": "string", "enum": ["concat", "first_non_empty", "highest_severity"]},
                "transform": {"type": "string", "enum": ["none", "findings_only", "blocker_only", "high_or_above", "medium_or_above"]},
                "metadata": {"type": "object"},
            },
            "required": ["source", "target"],
        },
        tool_connect_nodes,
    ),
    "disconnect_nodes": (
        "Remove edges between two graph nodes.",
        {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "source": {"type": "string"},
                "target": {"type": "string"},
                "when_target": {"type": "string"},
            },
            "required": ["source", "target"],
        },
        tool_disconnect_nodes,
    ),
    "update_edge": (
        "Edit an edge contract, metadata, endpoints, or routing guard.",
        {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "source": {"type": "string"},
                "target": {"type": "string"},
                "when_target": {"type": "string"},
                "new_source": {"type": "string"},
                "new_target": {"type": "string"},
                "new_when_target": {"type": "string"},
                "required": {"type": "boolean"},
                "merge_policy": {"type": "string", "enum": ["concat", "first_non_empty", "highest_severity"]},
                "transform": {"type": "string", "enum": ["none", "findings_only", "blocker_only", "high_or_above", "medium_or_above"]},
                "metadata": {"type": "object"},
                "metadata_patch": {"type": "object"},
            },
            "required": ["source", "target"],
        },
        tool_update_edge,
    ),
    "update_project_settings": (
        "Edit project settings, metadata, budget, triggers, handoff config, or extensions.",
        {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "display_name": {"type": "string"},
                "description": {"type": "string"},
                "metadata": {"type": "object"},
                "metadata_patch": {"type": "object"},
                "beacon_config": {"type": "object"},
                "handoff_config": {"type": "object"},
                "budget": {"type": "object"},
                "triggers": {"type": "array"},
                "extensions": {"type": "object"},
            },
        },
        tool_update_project_settings,
    ),
    "update_node_config": (
        "Patch or replace a node config object.",
        {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "node_id": {"type": "string"},
                "config_patch": {"type": "object"},
                "replace": {"type": "boolean", "default": False},
            },
            "required": ["node_id", "config_patch"],
        },
        tool_update_node_config,
    ),
    "update_node": (
        "Edit node id, role, kind, config, metadata, and UI hints in one call.",
        {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "node_id": {"type": "string"},
                "id": {"type": "string"},
                "new_id": {"type": "string"},
                "role": {"type": "string"},
                "kind": {"type": "string"},
                "config": {"type": "object"},
                "metadata": {"type": "object"},
                "ui": {"type": "object"},
                "position": {"type": "object"},
                "x": {"type": "number"},
                "y": {"type": "number"},
                "color": {"type": "string"},
                "icon": {"type": "string"},
                "group": {"type": "string"},
            },
            "required": ["node_id"],
        },
        tool_update_node,
    ),
    "update_node_metadata": (
        "Patch or replace a node metadata object.",
        {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "node_id": {"type": "string"},
                "metadata_patch": {"type": "object"},
                "replace": {"type": "boolean", "default": False},
            },
            "required": ["node_id", "metadata_patch"],
        },
        tool_update_node_metadata,
    ),
    "update_node_ui": (
        "Edit a node position and visual UI hints.",
        {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "node_id": {"type": "string"},
                "position": {"type": "object"},
                "x": {"type": "number"},
                "y": {"type": "number"},
                "color": {"type": "string"},
                "icon": {"type": "string"},
                "group": {"type": "string"},
            },
            "required": ["node_id"],
        },
        tool_update_node_ui,
    ),
    "set_scan_target": (
        "Set a scan_target node's scan_mode and scan_path.",
        {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "node_id": {"type": "string", "default": "scan_target"},
                "scan_mode": {"type": "string", "enum": ["repo", "directory", "file", "glob"]},
                "scan_path": {"type": "string"},
                "label": {"type": "string"},
            },
            "required": ["scan_path"],
        },
        tool_set_scan_target,
    ),
    "set_file_output": (
        "Set a file_output node's output path and optional title.",
        {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "node_id": {"type": "string", "default": "write_findings"},
                "output_path": {"type": "string"},
                "title": {"type": "string"},
            },
            "required": ["output_path"],
        },
        tool_set_file_output,
    ),
    "create_foreach_scan_pipeline": (
        "Add a DAG-safe foreach file scan pipeline to a graph.",
        {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "prefix": {"type": "string", "default": "foreach"},
                "scan_path": {"type": "string"},
                "scan_mode": {"type": "string", "enum": ["repo", "directory", "file", "glob"]},
                "scanner_kind": {"type": "string"},
                "reviewer_kind": {"type": "string"},
                "output_path": {"type": "string"},
                "glob": {"type": "string"},
                "extensions": {"type": "array"},
                "exclude": {"type": "array"},
                "max_items": {"type": "integer"},
                "foreach_error_mode": {"type": "string", "enum": ["collect_errors", "fail_fast", "fail_run"]},
                "x": {"type": "number"},
                "y": {"type": "number"},
            },
        },
        tool_create_foreach_scan_pipeline,
    ),
    "preview_foreach_items": (
        "Preview items generated by a foreach config without editing a graph.",
        {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "repo_path": {"type": "string"},
                "scan_path": {"type": "string"},
                "scan_mode": {"type": "string"},
                "config": {"type": "object"},
                "item_source": {"type": "string"},
                "items": {"type": "array"},
                "text": {"type": "string"},
                "glob": {"type": "string"},
                "extensions": {"type": "array"},
                "exclude": {"type": "array"},
                "max_items": {"type": "integer"},
                "limit": {"type": "integer"},
            },
        },
        tool_preview_foreach_items,
    ),
    "create_project_from_template": (
        "Create a new project from a saved template, optionally activating it.",
        {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "template": {"type": "string"},
                "display_name": {"type": "string"},
                "description": {"type": "string"},
                "activate": {"type": "boolean", "default": False},
            },
            "required": ["name", "template"],
        },
        tool_create_project_from_template,
    ),
    "system_health": (
        "Check dashboard, watchdog, local containers, and local LLM endpoints.",
        {
            "type": "object",
            "properties": {
                "dashboard_url": {"type": "string"},
                "gemma_url": {"type": "string"},
                "local_5060_url": {"type": "string"},
            },
        },
        tool_system_health,
    ),
    "watchdog_status": (
        "Show watchdog socket, systemd unit, and process diagnostics.",
        {"type": "object", "properties": {}},
        tool_watchdog_status,
    ),
    "start_protocol": (
        "Return the recommended MCP start protocol with current health, watchdog, and project activity.",
        {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "include_system_health": {"type": "boolean"},
            },
        },
        tool_start_protocol,
    ),
    "project_activity": (
        "Show live and recent activity for a project, including active runs and per-node status.",
        {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "limit": {"type": "integer", "default": 10},
            },
        },
        tool_project_activity,
    ),
    "start_watchdog": (
        "Start the orchestrator watchdog. Requires confirm=true.",
        {
            "type": "object",
            "properties": {"confirm": {"type": "boolean"}},
            "required": ["confirm"],
        },
        tool_start_watchdog,
    ),
    "stop_watchdog": (
        "Stop the orchestrator watchdog. Requires confirm=true.",
        {
            "type": "object",
            "properties": {"confirm": {"type": "boolean"}},
            "required": ["confirm"],
        },
        tool_stop_watchdog,
    ),
    "watchdog_journal": (
        "Read recent orchestrator-watchdog journal lines.",
        {
            "type": "object",
            "properties": {"lines": {"type": "integer", "default": 80}},
        },
        tool_watchdog_journal,
    ),
    "list_artifacts": (
        "List generated reports, Red Team findings, and run artifacts.",
        {
            "type": "object",
            "properties": {
                "root": {"type": "string", "enum": ["all", "red_team", "reports", "runs"]},
                "suffix": {"type": "string"},
                "project": {"type": "string"},
                "run_id": {"type": "string"},
                "since": {"type": "string"},
                "min_size": {"type": "integer"},
                "max_size": {"type": "integer"},
                "limit": {"type": "integer", "default": 50},
            },
        },
        tool_list_artifacts,
    ),
    "read_artifact": (
        "Read a generated artifact returned by list_artifacts.",
        {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "max_bytes": {"type": "integer", "default": 200000},
            },
            "required": ["path"],
        },
        tool_read_artifact,
    ),
    "delete_template": (
        "Delete a saved graph template.",
        {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        },
        tool_delete_template,
    ),
    "rename_template": (
        "Rename a saved graph template.",
        {
            "type": "object",
            "properties": {
                "old_name": {"type": "string"},
                "new_name": {"type": "string"},
            },
            "required": ["old_name", "new_name"],
        },
        tool_rename_template,
    ),
}


_ANY_OBJECT: dict[str, Any] = {"type": "object", "properties": {}, "additionalProperties": True}
_DRY_RUN_PROPS = {
    "dry_run": {"type": "boolean"},
    "commit_message": {"type": "string"},
    "transaction_id": {"type": "string"},
}


def _schema(props: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": required or []}


_PLUGIN_ROLE_ENUM = list(VALID_ROLES)
_SCAFFOLD_PLUGIN_SCHEMA = _schema({
    "role": {
        "type": "string",
        "enum": _PLUGIN_ROLE_ENUM,
        "description": (
            "Plugin role to scaffold. Use primitive for workflow/data-prep "
            "nodes such as work_order_picker."
        ),
    },
    "kind": {
        "type": "string",
        "description": "snake_case plugin kind, e.g. work_order_picker.",
    },
    "class_name": {
        "type": "string",
        "description": "Optional PascalCase class name.",
    },
    "create_widget": {
        "type": "boolean",
        "description": "Also create a Vue config widget next to the plugin.",
    },
    **_DRY_RUN_PROPS,
}, ["role", "kind"])


TOOLS.update({
    "abort_launch": ("Abort active watchdog graph runs.", _schema({"dry_run": {"type": "boolean"}}), tool_abort_launch),
    "reload_plugins": ("Ask the watchdog to hot-reload plugin-pack modules.", _schema({"dry_run": {"type": "boolean"}}), tool_reload_plugins),
    "stop_orphan_watchdogs": ("Stop duplicate manual watchdog processes.", _schema({"dry_run": {"type": "boolean"}}), tool_stop_orphan_watchdogs),
    "watchdog_unit_status": ("Return systemd unit status for orchestrator-watchdog.", _schema({}), tool_watchdog_unit_status),
    "watchdog_check": ("Probe watchdog socket reachability and diagnostics.", _schema({}), tool_watchdog_check),
    "launch_status": ("Return watchdog launch status and active run count.", _schema({}), tool_launch_status),
    "scaffold_plugin": (
        "Scaffold a plugin source file and optional widget. Supports scanner, reviewer, aggregator, reporter, implementer, router, supervisor, halt_detector, budget_enforcer, and primitive roles.",
        _SCAFFOLD_PLUGIN_SCHEMA,
        tool_scaffold_plugin,
    ),
    "validate_plugin": ("Validate plugin syntax/import/schema compliance.", _ANY_OBJECT, tool_validate_plugin),
    "test_plugin": ("Run plugin smoke validation.", _ANY_OBJECT, tool_test_plugin),
    "import_plugin": ("Import a local plugin bundle.", _ANY_OBJECT, tool_import_plugin),
    "export_plugin": ("Export a plugin bundle as base64 zip.", _schema({"path": {"type": "string"}}, ["path"]), tool_export_plugin),
    "plugin_lifecycle": ("Rename, duplicate, archive, or delete a plugin-pack file.", _ANY_OBJECT, tool_plugin_lifecycle),
    "reload_plugin_pack": ("Reload plugin-pack modules in the MCP process.", _schema({}), tool_reload_plugin_pack),
    "list_files": ("List dashboard-editable orchestrator files.", _schema({}), tool_list_files),
    "read_orchestrator_file": ("Read an editable orchestrator file through dashboard validators.", _schema({"rel_path": {"type": "string"}, "path": {"type": "string"}}), tool_read_orchestrator_file),
    "write_orchestrator_file": ("Write an editable orchestrator file through dashboard validators.", _schema({"rel_path": {"type": "string"}, "path": {"type": "string"}, "source": {"type": "string"}, **_DRY_RUN_PROPS}, ["source"]), tool_write_orchestrator_file),
    "get_annotations": (
        "Read the notes and tier groups drawn over a graph. These live in "
        "graph.extensions and are NEVER executed — they cannot become nodes. "
        "Also returns the graph's node ids, which is what a group's members "
        "are drawn from.",
        _schema({"project": {"type": "string"}}), tool_get_annotations),
    "set_annotations": (
        "Replace a graph's notes and tier groups. A note is "
        "{id, text, x, y, width?, color?, for?}; set `for` to the node or "
        "group id the note describes and it docks there, reachable from a "
        "note badge on that card instead of floating loose — prefer that "
        "for anything about ONE node. Leave `for` off only for notes about "
        "the graph as a whole; those become the Design note panel. A group "
        "is {id, label, members: "
        "[node_id], color?} and carries NO geometry — its rectangle is "
        "computed from its members, so a tier cannot drift from the nodes it "
        "names. Use this to label an existing graph; never add a node for "
        "that, because every node is executable and WILL be dispatched.",
        _schema({"project": {"type": "string"}, "notes": {"type": "array"},
                 "groups": {"type": "array"}, **_DRY_RUN_PROPS}),
        tool_set_annotations),
    "list_design_docs": (
        "List design docs — inert architecture/tier drawings in plans/design/. "
        "These are markdown + mermaid, NOT executable graph nodes; nothing here "
        "runs or costs money. Use them to describe how something works, or to "
        "plan something that does not exist yet.",
        _schema({}), tool_list_design_docs),
    "read_design_doc": (
        "Read one design doc as raw markdown. Slug is the filename stem, e.g. "
        "'pitlane-architecture'.",
        _schema({"slug": {"type": "string"}}, ["slug"]), tool_read_design_doc),
    "write_design_doc": (
        "Create or overwrite a design doc. Body is markdown; fence diagrams "
        "with ```mermaid and they render at /design/<slug>. Slug must match "
        "^[a-z0-9][a-z0-9-]{0,79}$. Prefer this over drawing on the graph "
        "canvas: every canvas node is executable and WILL be dispatched.",
        _schema({"slug": {"type": "string"}, "markdown": {"type": "string"},
                 **_DRY_RUN_PROPS}, ["slug", "markdown"]),
        tool_write_design_doc),
    "read_widget": ("Read a plugin config widget by filename.", _schema({"filename": {"type": "string"}}, ["filename"]), tool_read_widget),
    "stream_run": ("Return the run SSE snapshot payload.", _schema({"run_id": {"type": "string"}}, ["run_id"]), tool_stream_run),
    "get_run_nodes": ("Return compact per-node run status.", _schema({"run_id": {"type": "string"}}, ["run_id"]), tool_get_run_nodes),
    "list_runs": ("List recent runs with project/status/since filters.", _schema({"project": {"type": "string"}, "status": {"type": "string"}, "since": {"type": "string"}, "limit": {"type": "integer"}}), tool_list_runs),
    "run_logs": ("Read per-run or per-node log files when present.", _schema({"run_id": {"type": "string"}, "node_id": {"type": "string"}}, ["run_id"]), tool_run_logs),
    "run_cost": ("Roll up one run: wall time, tokens and dollars from each node's usage record (state.json schema 2); older runs fall back to session.run_cost_usd, then any cost_usd field. Reach for it before comparing two runs or raising a cap.", _schema({"run_id": {"type": "string"}}, ["run_id"]), tool_run_cost),
    "run_diff_summary": ("Compare a run to the previous complete run for the same project.", _schema({"run_id": {"type": "string"}}, ["run_id"]), tool_run_diff_summary),
    "apply_graph_diff": ("Apply a transactional multi-op graph patch.", _schema({"project": {"type": "string"}, "ops": {"type": "array"}, **_DRY_RUN_PROPS}, ["ops"]), tool_apply_graph_diff),
    "clone_node": ("Clone one node with config and UI carried over.", _schema({"project": {"type": "string"}, "node_id": {"type": "string"}, "new_id": {"type": "string"}, "dx": {"type": "number"}, "dy": {"type": "number"}, **_DRY_RUN_PROPS}, ["node_id", "new_id"]), tool_clone_node),
    "bulk_remove_nodes": ("Remove multiple nodes in one graph save.", _schema({"project": {"type": "string"}, "node_ids": {"type": "array"}, **_DRY_RUN_PROPS}, ["node_ids"]), tool_bulk_remove_nodes),
    "validate_node": ("Validate one node's plugin/config presence.", _schema({"project": {"type": "string"}, "node_id": {"type": "string"}}, ["node_id"]), tool_validate_node),
    "find_nodes": ("Find graph nodes by role, kind, or config key.", _schema({"project": {"type": "string"}, "role": {"type": "string"}, "kind": {"type": "string"}, "has_config_key": {"type": "string"}}), tool_find_nodes),
    "save_graph_layout": ("Bulk-save graph node positions and edges.", _schema({"project": {"type": "string"}, "nodes": {"type": "array"}, "edges": {"type": "array"}, **_DRY_RUN_PROPS}), tool_save_graph_layout),
    "create_project": ("Create a blank project.", _schema({"name": {"type": "string"}, "display_name": {"type": "string"}, "description": {"type": "string"}, **_DRY_RUN_PROPS}, ["name"]), tool_create_project),
    "discover_repos": ("Discover git repositories under known workspace roots.", _schema({}), tool_discover_repos),
    "list_directory": ("List a workspace/managed directory.", _schema({"path": {"type": "string"}, "include_files": {"type": "boolean"}, "recursive": {"type": "boolean"}}), tool_list_directory),
    "pause_run": ("Pause a run between nodes via control.json.", _schema({"run_id": {"type": "string"}, "dry_run": {"type": "boolean"}}, ["run_id"]), tool_pause_run),
    "resume_run": ("Resume a paused run via control.json.", _schema({"run_id": {"type": "string"}, "dry_run": {"type": "boolean"}}, ["run_id"]), tool_resume_run),
    "cancel_node": ("Best-effort cancel a not-yet-started node.", _schema({"run_id": {"type": "string"}, "node_id": {"type": "string"}, "dry_run": {"type": "boolean"}}, ["run_id", "node_id"]), tool_cancel_node),
    "rerun_from_node": ("Prepare a rerun from a node; reports unsupported rehydration when unsafe.", _schema({"run_id": {"type": "string"}, "node_id": {"type": "string"}, "project": {"type": "string"}}, ["run_id", "node_id"]), tool_rerun_from_node),
    "list_triggers": ("List project triggers.", _schema({"project": {"type": "string"}}), tool_list_triggers),
    "add_trigger": ("Add a path/timer/manual trigger.", _schema({"project": {"type": "string"}, "kind": {"type": "string"}, "event": {"type": "string"}, "path": {"type": "string"}, "schedule": {"type": "string"}, "metadata": {"type": "object"}, **_DRY_RUN_PROPS}), tool_add_trigger),
    "install_triggers": ("Render and install systemd user trigger units.", _schema({"project": {"type": "string"}, "dry_run": {"type": "boolean"}}), tool_install_triggers),
    "uninstall_triggers": ("Remove rendered systemd user trigger units.", _schema({"project": {"type": "string"}, "dry_run": {"type": "boolean"}}), tool_uninstall_triggers),
    "trigger_history": ("Read recent journal entries for project trigger units.", _schema({"project": {"type": "string"}, "limit": {"type": "integer"}}), tool_trigger_history),
    "get_beacon_state": ("Read configured beacon status file state.", _schema({"project": {"type": "string"}}), tool_get_beacon_state),
    "export_template": ("Export a template payload or write it to a path.", _schema({"name": {"type": "string"}, "path": {"type": "string"}, **_DRY_RUN_PROPS}, ["name"]), tool_export_template),
    "import_template": ("Import a template from a path or JSON object.", _ANY_OBJECT, tool_import_template),
    "template_diff": ("Diff two saved templates.", _schema({"left": {"type": "string"}, "right": {"type": "string"}}, ["left", "right"]), tool_template_diff),
    "template_preview": ("Summarize a template without applying it.", _schema({"name": {"type": "string"}}, ["name"]), tool_template_preview),
    "template_parameters": ("List {{parameter}} placeholders in a template.", _schema({"name": {"type": "string"}}, ["name"]), tool_template_parameters),
    "apply_template_with_params": ("Apply a template after placeholder substitution.", _ANY_OBJECT, tool_apply_template_with_params),
    "delete_snapshot": ("Delete one graph snapshot.", _schema({"project": {"type": "string"}, "snapshot_id": {"type": "string"}, **_DRY_RUN_PROPS}, ["snapshot_id"]), tool_delete_snapshot),
    "prune_snapshots": ("Delete old graph snapshots, keeping the newest N.", _schema({"project": {"type": "string"}, "keep_last": {"type": "integer"}, **_DRY_RUN_PROPS}), tool_prune_snapshots),
    "snapshot_diff": ("Diff two graph snapshots.", _schema({"project": {"type": "string"}, "left_id": {"type": "string"}, "right_id": {"type": "string"}}, ["left_id", "right_id"]), tool_snapshot_diff),
    "tag_snapshot": ("Add a tag field to a graph snapshot.", _schema({"project": {"type": "string"}, "snapshot_id": {"type": "string"}, "tag": {"type": "string"}, **_DRY_RUN_PROPS}, ["snapshot_id", "tag"]), tool_tag_snapshot),
    "read_artifact_range": ("Read a byte range from an artifact.", _schema({"path": {"type": "string"}, "offset": {"type": "integer"}, "length": {"type": "integer"}}, ["path"]), tool_read_artifact_range),
    "tail_artifact": ("Read the last N lines of an artifact.", _schema({"path": {"type": "string"}, "lines": {"type": "integer"}}, ["path"]), tool_tail_artifact),
    "delete_artifact": ("Delete an allowed artifact. Requires confirm=true.", _schema({"path": {"type": "string"}, "confirm": {"type": "boolean"}, "dry_run": {"type": "boolean"}}, ["path"]), tool_delete_artifact),
    "export_project": ("Export a project graph bundle.", _schema({"project": {"type": "string"}, "name": {"type": "string"}, "path": {"type": "string"}, **_DRY_RUN_PROPS}), tool_export_project),
    "import_project": ("Import a project graph bundle.", _schema({"path": {"type": "string"}, "name": {"type": "string"}, **_DRY_RUN_PROPS}, ["path"]), tool_import_project),
    "clone_project": ("Clone a project graph under a new name.", _schema({"src": {"type": "string"}, "dst": {"type": "string"}, "name": {"type": "string"}, **_DRY_RUN_PROPS}, ["src"]), tool_clone_project),
    "archive_project": ("Move a project graph into the archive directory.", _schema({"project": {"type": "string"}, "name": {"type": "string"}, **_DRY_RUN_PROPS}), tool_archive_project),
    "delete_project": ("Delete a project graph. Requires confirm=true.", _schema({"project": {"type": "string"}, "name": {"type": "string"}, "confirm": {"type": "boolean"}, "dry_run": {"type": "boolean"}}), tool_delete_project),
    "list_plugin_constants": ("List module-level constants for a plugin.", _schema({"role": {"type": "string"}, "kind": {"type": "string"}}, ["role", "kind"]), tool_list_plugin_constants),
    "set_plugin_constant": ("Set a plugin module constant for this MCP process only.", _schema({"role": {"type": "string"}, "kind": {"type": "string"}, "key": {"type": "string"}, "value": {}, "dry_run": {"type": "boolean"}}, ["role", "kind", "key", "value"]), tool_set_plugin_constant),
    "plugin_capabilities": ("Report inferred plugin capabilities.", _schema({"role": {"type": "string"}, "kind": {"type": "string"}}, ["role", "kind"]), tool_plugin_capabilities),
    "llm_endpoint_probe": ("Generate one token against an OpenAI-compatible endpoint.", _schema({"url": {"type": "string"}, "model": {"type": "string"}, "timeout": {"type": "number"}}), tool_llm_endpoint_probe),
    "gemma_pool_status": ("Check Gemma/localvllm model endpoint and container.", _schema({"url": {"type": "string"}}), tool_gemma_pool_status),
    "local_5060_status": ("Check local_5060 model endpoint and container.", _schema({"url": {"type": "string"}}), tool_local_5060_status),
    "dashboard_routes": ("List dashboard HTTP routes discovered from the handler.", _schema({}), tool_dashboard_routes),
    "mcp_capabilities": ("List MCP tools and known dashboard route mappings.", _schema({}), tool_mcp_capabilities),
    "plugin_authoring_guide": (
        "Return the MCP plugin authoring workflow, role contracts, edge contracts, launch metadata, and write policies.",
        _schema({}),
        tool_plugin_authoring_guide,
    ),
    "read_staged": (
        "Return staged files + static_check + meta + dispatch.json for one slice — inline. Closes the architect-review loop in one call.",
        _schema({"slice_id": {"type": "string"}, "repo_path": {"type": "string"}}, ["slice_id"]),
        tool_read_staged,
    ),
    "write_plugin_source": (
        "Write a plugin source file to orchestrator/agents/plugins/ + auto-reload. Refuses paid-endpoint defaults unless allow_paid_endpoint=True.",
        _schema({
            "role": {"type": "string"},
            "kind": {"type": "string"},
            "source": {"type": "string"},
            "allow_paid_endpoint": {"type": "boolean"},
            **_DRY_RUN_PROPS,
        }, ["role", "kind", "source"]),
        tool_write_plugin_source,
    ),
    "validate_plugin_pack": (
        "Regression check across all installed implementer + reviewer plugins: paid-endpoint defaults, commit-direct subclasses, regex reviewers without test coverage. Catches the cost / staging / regex-coverage classes of mistake.",
        _schema({}),
        tool_validate_plugin_pack,
    ),
    "validate_work_order": (
        "Lint a work-order: frontmatter completeness, depends_on chain integrity, files_in non-empty, Contract block extracts cleanly, contract path matches files_in.",
        _schema({"slice_id": {"type": "string"}, "work_orders_dir": {"type": "string"}}, ["slice_id", "work_orders_dir"]),
        tool_validate_work_order,
    ),
})






















def main() -> int:
    from orchestrator import _plugin_pack_watcher
    _plugin_pack_watcher.start(source="mcp_server")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            print(json.dumps(_error(None, -32700, f"parse error: {exc}")), flush=True)
            continue
        response = handle_message(msg)
        if response is not None:
            print(json.dumps(response), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
