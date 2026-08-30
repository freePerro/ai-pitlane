# AI Pitlane MCP Server

This repo includes a stdio MCP server that lets an AI client operate the
graph runtime through tools and resources instead of the dashboard UI.

## Run Manually

From the repo root — the working directory matters, because `sys.path[0]`
is what makes `orchestrator` resolve to *this* checkout:

```bash
./run_mcp_server.sh                          # cds to its own directory first
# or
.venv/bin/python -m orchestrator.mcp_server
```

The server speaks line-delimited JSON-RPC over stdin/stdout.

## Client Config

Use this MCP server entry in clients that accept JSON MCP config, with
`/path/to/ai-pitlane` replaced by the absolute path of your checkout (JSON
cannot expand `$PWD`, so this is a template, not a drop-in):

```json
{
  "mcpServers": {
    "ai-pitlane": {
      "command": "/path/to/ai-pitlane/.venv/bin/python",
      "args": ["-m", "orchestrator.mcp_server"],
      "cwd": "/path/to/ai-pitlane"
    }
  }
}
```

The same template is at `infra/mcp/ai-pitlane.mcp.json`. Render it for
this checkout with:

```bash
sed "s|/path/to/ai-pitlane|$PWD|g" infra/mcp/ai-pitlane.mcp.json
```

Register with Claude Code (run from the repo root):

```bash
claude mcp add -s user ai-pitlane -- "$PWD/.venv/bin/python" -m orchestrator.mcp_server
```

## Tools

Most mutating tools accept the shared optional fields `dry_run`,
`commit_message`, and `transaction_id`. `dry_run` returns the intended effect
without writing where the underlying operation can be previewed safely. Runtime
commands report the watchdog/control command they would send. `transaction_id`
groups effects in the MCP process for observability; it is not persisted across
MCP server restarts.

Project and graph:

- `health` — workspace, active project, projects, templates, dashboard URL.
- `list_projects` — list graph projects with node/edge counts.
- `set_active_project` — set the active graph project.
- `get_graph` — return full graph JSON for a project.
- `validate_graph` — run core graph validation.
- `add_node` — add a graph node.
- `remove_node` — remove a graph node and its incident edges.
- `connect_nodes` — add an edge between two graph nodes.
- `disconnect_nodes` — remove an edge between two graph nodes.
- `update_node` — edit node id, role, kind, config, metadata, and UI hints.
- `update_node_config` — patch or replace any node config.
- `update_node_metadata` — patch or replace node metadata.
- `update_node_ui` — edit node position, color, icon, and group.
- `update_edge` — edit edge contract fields, metadata, endpoints, or guards.
- `update_project_settings` — edit project metadata, handoff config, budget,
  triggers, and extensions.
- `set_scan_target` — convenience setter for `scan_target` nodes.
- `set_file_output` — convenience setter for `file_output` nodes.
- `list_graph_snapshots` — list graph checkpoints.
- `create_graph_snapshot` — create a manual graph checkpoint.
- `restore_graph_snapshot` — restore a checkpoint. Requires `confirm: true`.
- `list_plugins` — list registered plugins and config schemas.
- `get_plugin_schema` — return one role/kind schema.
- `create_foreach_scan_pipeline` — add a DAG-safe foreach file scan pipeline.
- `preview_foreach_items` — preview foreach items without editing a graph.
- `create_project` — create a blank project.
- `save_graph_layout` — bulk-save node positions and edges.
- `apply_graph_diff` — apply a transactional multi-op graph patch.
- `clone_node` — duplicate one node with config/UI carried over.
- `bulk_remove_nodes` — remove several nodes in one graph save.
- `validate_node` — validate a node's plugin and required config fields.
- `find_nodes` — query nodes by role, kind, or config key.
- `export_project`, `import_project`, `clone_project`, `archive_project`,
  `delete_project` — project portability and lifecycle helpers.

Templates:

- `list_templates` — list saved graph templates.
- `save_project_as_template` — save a project graph as a reusable template.
- `apply_template` — clone a saved template into a project with fresh node IDs.
- `create_project_from_template` — create a new project from a saved template.
- `delete_template` — delete a saved graph template.
- `rename_template` — rename a saved graph template.
- `export_template`, `import_template` — move template JSON in/out.
- `template_diff` — diff two saved templates.
- `template_preview` — summarize a template without applying it.
- `template_parameters` — list `{{param}}` placeholders.
- `apply_template_with_params` — substitute parameters, then apply.

Runs and launch:

- `preview_launch` — inspect project, scan targets, output files, warnings,
  and task/repo before launch.
- `launch_project` — launch through the watchdog socket. Requires `confirm: true`.
- `recent_runs` — list recent graph runs.
- `list_runs` — list runs with project/status/since filters.
- `get_run` — return full state for one run.
- `get_run_node_output` — return one node's output from a run.
- `get_run_nodes` — return compact all-node status for one run.
- `stream_run` — return the dashboard SSE snapshot for a run.
- `run_logs` — read per-run or per-node log files when present.
- `run_cost` — roll up node durations and emitted `cost_usd` fields.
- `run_diff_summary` — compare against the previous complete project run.
- `compare_runs` — compare two graph runs and changed node outputs.
- `abort_launch`, `launch_status`, `pause_run`, `resume_run`,
  `cancel_node`, `rerun_from_node` — runtime control helpers. Pause/resume and
  pre-node cancellation use per-run `control.json`; hard mid-plugin
  cancellation is not supported by synchronous plugins.

Artifacts:

- `list_artifacts` — list generated reports, Red Team findings, and run
  artifacts; supports project, run_id, since, and size filters.
- `read_artifact` — read an artifact returned by `list_artifacts`.
- `read_artifact_range` — read a byte range from a large artifact.
- `tail_artifact` — read the last N lines of an artifact.
- `delete_artifact` — delete an artifact. Requires `confirm: true`.

Plugin authoring and files:

- `scaffold_plugin`, `validate_plugin`, `test_plugin`, `import_plugin`,
  `export_plugin`, `plugin_lifecycle`, `reload_plugin_pack` — MCP access to
  the dashboard plugin authoring loop.
- `list_files`, `read_orchestrator_file`, `write_orchestrator_file` — file
  access through dashboard validators.
- `read_widget` — inspect a plugin widget module.
- `list_plugin_constants`, `set_plugin_constant`, `plugin_capabilities` —
  inspect plugin schemas/capabilities and make runtime-only constant overrides.

Triggers and filesystem:

- `list_triggers`, `add_trigger`, `install_triggers`, `uninstall_triggers`,
  `trigger_history`, `get_beacon_state` — manage project trigger config and
  rendered systemd units.
- `discover_repos`, `list_directory` — browse allowed workspace/repo paths.

Watchdog and health:

- `system_health` — checks dashboard API, watchdog socket/unit/diagnostics,
  `local_5060` and `localvllm` containers, and local LLM `/v1/models`
  endpoints.
- `watchdog_status` — watchdog socket, systemd unit, and process diagnostics.
- `watchdog_unit_status`, `watchdog_check`, `reload_plugins`,
  `stop_orphan_watchdogs` — direct watchdog control/diagnostic wrappers.
- `start_watchdog` — start the watchdog. Requires `confirm: true`.
- `stop_watchdog` — stop the watchdog. Requires `confirm: true`.
- `watchdog_journal` — read recent watchdog journal lines.
- `llm_endpoint_probe`, `gemma_pool_status`, `local_5060_status` — model
  endpoint diagnostics.
- `dashboard_routes`, `mcp_capabilities` — self-document route/tool coverage.

Snapshots:

- `delete_snapshot`, `prune_snapshots`, `snapshot_diff`, `tag_snapshot` —
  graph checkpoint cleanup and comparison helpers.

## Resources

The server also exposes MCP resources:

- `orchestrator://projects`
- `orchestrator://templates`
- `orchestrator://runs/latest`
- `orchestrator://plugins`
- `orchestrator://artifacts`
- `orchestrator://watchdog`
- `orchestrator://project/<name>/graph`

## Template Storage

Saved templates live in:

```text
ai-queue/operations/graph_templates/
```

Graph snapshots live in:

```text
ai-queue/operations/graph_snapshots/
```
