---
slice_id: cq-s5b-redirect-smoke
sprint: codequality-1
status: complete
estimate: 1h
depends_on: []
---

# S5b — Redirect: contract `mcp_server.py` to import from `mcp_tools._helpers`

## Goal
S5a moved 49 helper definitions out of `orchestrator/mcp_server.py` into
the new module `orchestrator/mcp_tools/_helpers.py`. Both copies now exist
in the codebase. **This slice removes the originals from `mcp_server.py`
and replaces them with a single re-import line, so the MCP server file's
public tool surface stays exactly the same while the helper definitions
live in only one place.**

This is the *Contract* phase of an Expand-Contract refactor. Use the
`redirect_only` protocol: emit a single `## Redirect` section with one
`delete:` line per helper and one `add_import:` line that pulls all of
them back in.

## Acceptance criteria
- Each of the 49 named helpers is `delete:`d from
  `orchestrator/mcp_server.py`.
- Exactly one `add_import:` line is added that imports every deleted name
  from `orchestrator.mcp_tools._helpers` (so `mcp_server.py`'s namespace
  is byte-equivalent to before for the public tool surface).
- The MCP tool surface (the `TOOLS` dict registered in `mcp_server.py`)
  remains identical — verified by `gate_contract` against the golden
  fixture.
- `_helpers.py` and `mcp_tools/__init__.py` are not modified.

## files_in
- `orchestrator/mcp_server.py`

## verify steps
```bash
# After Doug commits the staged rewrite, the contract guard re-runs:
python3 -m orchestrator.dump_mcp_tool_surface | diff - ai-queue/contracts/mcp_tool_surface.golden.json
```

## Output protocol — redirect_only

Emit ONLY a `## Redirect` block. Do not emit `## Manifest`, `## Create`,
or `## Replace`. The block must contain:

- One `delete: <name> from orchestrator/mcp_server.py` line per helper
  listed below.
- Exactly one `add_import:` line that imports every deleted name from
  `orchestrator.mcp_tools._helpers`.

The 54 helpers to redirect (all module-level in `mcp_server.py`, all
already mirrored verbatim in `mcp_tools/_helpers.py`):

`ToolError`, `_activity_for_run`, `_apply_graph_ops`, `_call_tool`,
`_check_plugin_file`, `_check_source_for_paid_endpoint`, `_deep_merge`,
`_docker_container_status`, `_dry_run`, `_edge_from_args`, `_error`,
`_git_changed_files`, `_graph_diff_summary`, `_graph_preview`,
`_handler_text`, `_http_json`, `_infer_repo_path`, `_json_handler_payload`,
`_json_safe`, `_load_snapshot`, `_load_template`, `_mutation_note`,
`_node_from_op`, `_node_from_template`, `_node_index`,
`_plugin_authoring_guide_payload`, `_plugin_class`, `_position_from_args`,
`_project_bundle_path`, `_project_graph_path`, `_read_resource`,
`_read_run_state`, `_record_activity`, `_record_transaction`,
`_red_team_diff_graph`, `_resource_specs`, `_result`, `_run_dir`,
`_run_git`, `_run_json_handler`, `_safe_artifact_path`, `_safe_name`,
`_safe_snapshot_name`, `_save_graph_once`, `_save_graph_with_node`,
`_save_template_payload`, `_snapshot_root`, `_substitute_params`,
`_sum_costs`, `_template_path`, `_tool_error_result`, `_tool_specs`,
`_write_run_control`, `handle_message`.

(If the verbatim source pasted into `## Ground truth` below shows a
different set, prefer that set — the list above is provided as a
sanity check, not as the final authority.)

The expected single import line:

```
add_import: from orchestrator.mcp_tools._helpers import ToolError, _activity_for_run, _apply_graph_ops, _call_tool, _check_plugin_file, _check_source_for_paid_endpoint, _deep_merge, _docker_container_status, _dry_run, _edge_from_args, _error, _git_changed_files, _graph_diff_summary, _graph_preview, _handler_text, _http_json, _infer_repo_path, _json_handler_payload, _json_safe, _load_snapshot, _load_template, _mutation_note, _node_from_op, _node_from_template, _node_index, _plugin_authoring_guide_payload, _plugin_class, _position_from_args, _project_bundle_path, _project_graph_path, _read_resource, _read_run_state, _record_activity, _record_transaction, _red_team_diff_graph, _resource_specs, _result, _run_dir, _run_git, _run_json_handler, _safe_artifact_path, _safe_name, _safe_snapshot_name, _save_graph_once, _save_graph_with_node, _save_template_payload, _snapshot_root, _substitute_params, _sum_costs, _template_path, _tool_error_result, _tool_specs, _write_run_control, handle_message
```

(If the actual helper set differs from the list above, emit the
`add_import:` with the names you actually saw in the ground-truth block.)

Append a 5-line Verification Manifest (Delta / Assumption / Blind Spot /
Test Gap / Verify cmd) to **## Worker status updates** below.

If the names in the `## Ground truth` block do not match what
`_helpers.py` exports, or if any name resolves to something other than a
top-level def/class/assign in `mcp_server.py`, emit a Blocker per the
dispatcher's blocker escape valve and STOP. Do not invent names.






<!-- BEGIN smart_grep context_window -->

## Ground truth — context_window (verbatim source to copy into files_in)

_Auto-generated by smart_grep + inject_context. These are SOURCE LINES from a related file, provided here as authoritative ground truth. COPY THEM VERBATIM into the destination files listed in `files_in`. They are NOT the current contents of files_in — they are source code to copy from. Do not invent content outside this block._

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 76-89 — {"kind": "def", "name": "_json_safe", "references": ["Any", "Path", "bool", "dataclasses", "datetime", "dict", "float", "int", "isinstance", "k", "list", "repr", "set", "str", "tuple", "type", "v", "value"]}

```python
  76: def _json_safe(value: Any) -> Any:
  77:     if value is None or isinstance(value, (str, int, float, bool)):
  78:         return value
  79:     if isinstance(value, Path):
  80:         return str(value)
  81:     if isinstance(value, datetime):
  82:         return value.isoformat()
  83:     if dataclasses.is_dataclass(value) and not isinstance(value, type):
  84:         return _json_safe(dataclasses.asdict(value))
  85:     if isinstance(value, dict):
  86:         return {str(k): _json_safe(v) for k, v in value.items()}
  87:     if isinstance(value, (list, tuple, set)):
  88:         return [_json_safe(v) for v in value]
  89:     return repr(value)
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 92-121 — {"kind": "class", "name": "ToolError", "references": ["Any", "RuntimeError", "bool", "code", "dict", "hint", "message", "payload", "recoverable", "self", "str", "suggested_tool", "super"]}

```python
  92: class ToolError(RuntimeError):
  93:     """User-facing MCP tool error."""
  94: 
  95:     def __init__(
  96:         self,
  97:         message: str,
  98:         *,
  99:         code: str = "tool_error",
 100:         hint: str | None = None,
 101:         recoverable: bool = True,
 102:         suggested_tool: str | None = None,
 103:     ) -> None:
 104:         super().__init__(message)
 105:         self.code = code
 106:         self.hint = hint
 107:         self.recoverable = recoverable
 108:         self.suggested_tool = suggested_tool
 109: 
 110:     def to_payload(self) -> dict[str, Any]:
 111:         payload: dict[str, Any] = {
 112:             "ok": False,
 113:             "code": self.code,
 114:             "error": str(self),
 115:             "recoverable": self.recoverable,
 116:         }
 117:         if self.hint:
 118:             payload["hint"] = self.hint
 119:         if self.suggested_tool:
 120:             payload["suggested_tool"] = self.suggested_tool
 121:         return payload
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 124-129 — {"kind": "def", "name": "_json_handler_payload", "references": ["Any", "ToolError", "_", "body", "bytes", "dict", "int", "json", "payload", "result", "status", "tuple"]}

```python
 124: def _json_handler_payload(result: tuple[int, dict, bytes]) -> Any:
 125:     status, _, body = result
 126:     payload = json.loads(body.decode("utf-8"))
 127:     if status >= 400:
 128:         raise ToolError(payload.get("error") or f"HTTP-style handler failed: {status}")
 129:     return payload
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 132-133 — {"kind": "def", "name": "_template_path", "references": ["Path", "TEMPLATES_DIR", "name", "str"]}

```python
 132: def _template_path(name: str) -> Path:
 133:     return TEMPLATES_DIR / f"{name}.json"
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 136-140 — {"kind": "def", "name": "_load_template", "references": ["Any", "ToolError", "_template_path", "dict", "json", "name", "path", "str"]}

```python
 136: def _load_template(name: str) -> dict[str, Any]:
 137:     path = _template_path(name)
 138:     if not path.exists():
 139:         raise ToolError(f"template {name!r} not found")
 140:     return json.loads(path.read_text(encoding="utf-8"))
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 143-144 — {"kind": "def", "name": "_dry_run", "references": ["Any", "args", "bool", "dict", "str"]}

```python
 143: def _dry_run(args: dict[str, Any]) -> bool:
 144:     return bool(args.get("dry_run", False))
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 147-155 — {"kind": "def", "name": "_mutation_note", "references": ["Any", "TRANSACTIONS", "args", "datetime", "dict", "out", "str", "timezone", "tx"]}

```python
 147: def _mutation_note(args: dict[str, Any]) -> dict[str, Any]:
 148:     out: dict[str, Any] = {}
 149:     if args.get("commit_message"):
 150:         out["commit_message"] = str(args["commit_message"])
 151:     if args.get("transaction_id"):
 152:         tx = str(args["transaction_id"])
 153:         out["transaction_id"] = tx
 154:         TRANSACTIONS.setdefault(tx, {"created_at": datetime.now(timezone.utc).isoformat(), "effects": []})
 155:     return out
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 158-163 — {"kind": "def", "name": "_record_transaction", "references": ["Any", "TRANSACTIONS", "args", "datetime", "dict", "effect", "str", "timezone", "tx"]}

```python
 158: def _record_transaction(args: dict[str, Any], effect: dict[str, Any]) -> None:
 159:     tx = args.get("transaction_id")
 160:     if not tx:
 161:         return
 162:     TRANSACTIONS.setdefault(str(tx), {"created_at": datetime.now(timezone.utc).isoformat(), "effects": []})
 163:     TRANSACTIONS[str(tx)]["effects"].append(effect)
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 166-174 — {"kind": "def", "name": "_handler_text", "references": ["ToolError", "_", "body", "bytes", "dict", "exc", "int", "json", "payload", "result", "status", "str", "tuple"]}

```python
 166: def _handler_text(result: tuple[int, dict, bytes]) -> str:
 167:     status, _, body = result
 168:     if status >= 400:
 169:         try:
 170:             payload = json.loads(body.decode("utf-8"))
 171:             raise ToolError(payload.get("error") or f"HTTP-style handler failed: {status}")
 172:         except json.JSONDecodeError as exc:
 173:             raise ToolError(f"HTTP-style handler failed: {status}") from exc
 174:     return body.decode("utf-8", errors="replace")
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 177-183 — {"kind": "def", "name": "_run_dir", "references": ["PATHS", "Path", "ToolError", "path", "re", "run_id", "str"]}

```python
 177: def _run_dir(run_id: str) -> Path:
 178:     if not re.match(r"^graph-\d{8}T\d{6}\d{6}Z-p\d+$", run_id):
 179:         raise ToolError(f"invalid run_id format: {run_id!r}", code="invalid_run_id")
 180:     path = PATHS.mode_runs_dir / run_id
 181:     if not path.exists():
 182:         raise ToolError(f"run {run_id!r} not found", code="run_not_found")
 183:     return path
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 186-190 — {"kind": "def", "name": "_read_run_state", "references": ["Any", "ToolError", "_run_dir", "dict", "json", "path", "run_id", "str"]}

```python
 186: def _read_run_state(run_id: str) -> dict[str, Any]:
 187:     path = _run_dir(run_id) / "state.json"
 188:     if not path.exists():
 189:         raise ToolError(f"run state not found for {run_id!r}", code="run_not_found")
 190:     return json.loads(path.read_text(encoding="utf-8"))
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 193-203 — {"kind": "def", "name": "_write_run_control", "references": ["Any", "OSError", "_run_dir", "contextlib", "control_path", "data", "datetime", "dict", "json", "payload", "run_dir", "run_id", "str", "timezone"]}

```python
 193: def _write_run_control(run_id: str, payload: dict[str, Any]) -> dict[str, Any]:
 194:     run_dir = _run_dir(run_id)
 195:     control_path = run_dir / "control.json"
 196:     data: dict[str, Any] = {}
 197:     if control_path.exists():
 198:         with contextlib.suppress(OSError, json.JSONDecodeError):
 199:             data = json.loads(control_path.read_text(encoding="utf-8"))
 200:     data.update(payload)
 201:     data["updated_at"] = datetime.now(timezone.utc).isoformat()
 202:     control_path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
 203:     return {"ok": True, "run_id": run_id, "control": data}
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 206-225 — {"kind": "def", "name": "_safe_artifact_path", "references": ["ARTIFACT_ROOTS", "PATHS", "Path", "ToolError", "ValueError", "candidate", "path", "raw", "root", "str"]}

```python
 206: def _safe_artifact_path(path: str) -> Path:
 207:     raw = str(path or "").strip()
 208:     if not raw:
 209:         raise ToolError("path is required", code="missing_path")
 210:     candidate = Path(raw)
 211:     if not candidate.is_absolute():
 212:         candidate = PATHS.workspace_root / candidate
 213:     candidate = candidate.resolve()
 214:     for root in ARTIFACT_ROOTS:
 215:         try:
 216:             candidate.relative_to(root.resolve())
 217:             return candidate
 218:         except ValueError:
 219:             continue
 220:     raise ToolError(
 221:         f"artifact path is outside allowed roots: {path!r}",
 222:         code="path_not_allowed",
 223:         hint="Use list_artifacts first and pass one of its returned paths.",
 224:         suggested_tool="list_artifacts",
 225:     )
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 228-236 — {"kind": "def", "name": "_safe_name", "references": ["ToolError", "name", "re", "str", "value", "what"]}

```python
 228: def _safe_name(name: str, *, what: str = "name") -> str:
 229:     value = str(name or "").strip()
 230:     if not re.match(r"^[a-z][a-z0-9_-]{0,47}$", value):
 231:         raise ToolError(
 232:             f"invalid {what}: {name!r}",
 233:             code="invalid_name",
 234:             hint=f"{what} must start with lowercase a-z and contain lowercase letters, numbers, _ or -",
 235:         )
 236:     return value
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 239-249 — {"kind": "def", "name": "_deep_merge", "references": ["Any", "base", "dict", "isinstance", "key", "out", "patch", "str", "value"]}

```python
 239: def _deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
 240:     out = dict(base)
 241:     for key, value in patch.items():
 242:         if (
 243:             isinstance(value, dict)
 244:             and isinstance(out.get(key), dict)
 245:         ):
 246:             out[key] = _deep_merge(out[key], value)
 247:         else:
 248:             out[key] = value
 249:     return out
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 252-261 — {"kind": "def", "name": "_node_index", "references": ["ProjectGraph", "ToolError", "enumerate", "graph", "idx", "int", "node", "node_id", "str"]}

```python
 252: def _node_index(graph: ProjectGraph, node_id: str) -> int:
 253:     for idx, node in enumerate(graph.nodes):
 254:         if node.id == node_id:
 255:             return idx
 256:     raise ToolError(
 257:         f"node {node_id!r} not found",
 258:         code="node_not_found",
 259:         hint="Call get_graph first and use an exact node id.",
 260:         suggested_tool="get_graph",
 261:     )
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 264-279 — {"kind": "def", "name": "_save_graph_with_node", "references": ["Any", "Callable", "Node", "ProjectRegistry", "_json_handler_payload", "_node_index", "dataclasses", "dict", "graph", "graph_edit", "idx", "list", "next_graph", "node_id", "nodes", "project", "registry", "str", "update", "validate_graph"]}

```python
 264: def _save_graph_with_node(
 265:     *,
 266:     project: str,
 267:     node_id: str,
 268:     update: Callable[[Node], Node],
 269: ) -> dict[str, Any]:
 270:     registry = ProjectRegistry()
 271:     graph = registry.load_project(project)
 272:     idx = _node_index(graph, node_id)
 273:     _json_handler_payload(graph_edit.create_snapshot(project, {"reason": "mcp_update_node"}))
 274:     nodes = list(graph.nodes)
 275:     nodes[idx] = update(nodes[idx])
 276:     next_graph = dataclasses.replace(graph, nodes=nodes)
 277:     validate_graph(next_graph)
 278:     registry.save_project(next_graph)
 279:     return {"ok": True, "project": project, "node_id": node_id, "node": dataclasses.asdict(nodes[idx])}
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 282-289 — {"kind": "def", "name": "_position_from_args", "references": ["Any", "Position", "args", "default_x", "default_y", "dict", "float", "isinstance", "pos", "str"]}

```python
 282: def _position_from_args(args: dict[str, Any], default_x: float = 80.0, default_y: float = 80.0) -> Position:
 283:     pos = args.get("position")
 284:     if isinstance(pos, dict):
 285:         return Position(x=float(pos.get("x", default_x)), y=float(pos.get("y", default_y)))
 286:     return Position(
 287:         x=float(args.get("x", default_x)),
 288:         y=float(args.get("y", default_y)),
 289:     )
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 292-307 — {"kind": "def", "name": "_edge_from_args", "references": ["Any", "Edge", "ToolError", "args", "bool", "dict", "edge_metadata", "isinstance", "metadata", "source", "str", "target"]}

```python
 292: def _edge_from_args(args: dict[str, Any]) -> Edge:
 293:     source = str(args.get("source") or args.get("from") or "").strip()
 294:     target = str(args.get("target") or args.get("to") or "").strip()
 295:     if not source or not target:
 296:         raise ToolError("source and target are required", code="missing_edge_endpoint")
 297:     metadata = args.get("metadata")
 298:     edge_metadata: dict[str, Any] = metadata if isinstance(metadata, dict) else {}
 299:     return Edge(
 300:         from_id=source,
 301:         to_id=target,
 302:         when_target=args.get("when_target"),
 303:         required=bool(args.get("required", False)),
 304:         merge_policy=args.get("merge_policy"),
 305:         transform=args.get("transform"),
 306:         metadata=edge_metadata,
 307:     )
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 310-313 — {"kind": "def", "name": "_run_json_handler", "references": ["Any", "_", "body", "bytes", "dict", "handler_result", "int", "json", "payload", "status", "str", "tuple"]}

```python
 310: def _run_json_handler(handler_result: tuple[int, dict, bytes]) -> dict[str, Any]:
 311:     status, _, body = handler_result
 312:     payload = json.loads(body.decode("utf-8"))
 313:     return {"ok": status < 400, "status": status, "payload": payload}
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 316-329 — {"kind": "def", "name": "_http_json", "references": ["Any", "Exception", "Request", "URLError", "body", "dict", "exc", "float", "json", "raw", "req", "resp", "str", "timeout", "type", "url", "urlopen"]}

```python
 316: def _http_json(url: str, timeout: float = 2.0) -> dict[str, Any]:
 317:     try:
 318:         req = Request(url, headers={"Accept": "application/json"})
 319:         with urlopen(req, timeout=timeout) as resp:
 320:             raw = resp.read(32768).decode("utf-8", errors="replace")
 321:             try:
 322:                 body: Any = json.loads(raw)
 323:             except json.JSONDecodeError:
 324:                 body = raw[:1000]
 325:             return {"ok": 200 <= resp.status < 400, "status": resp.status, "body": body}
 326:     except URLError as exc:
 327:         return {"ok": False, "error": str(exc)}
 328:     except Exception as exc:
 329:         return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 332-357 — {"kind": "def", "name": "_docker_container_status", "references": ["Any", "FileNotFoundError", "IndexError", "KeyError", "bool", "data", "dict", "exc", "json", "name", "proc", "state", "str", "subprocess"]}

```python
 332: def _docker_container_status(name: str) -> dict[str, Any]:
 333:     try:
 334:         proc = subprocess.run(
 335:             ["docker", "inspect", name],
 336:             capture_output=True,
 337:             text=True,
 338:             timeout=5,
 339:             check=False,
 340:         )
 341:     except (FileNotFoundError, subprocess.SubprocessError) as exc:
 342:         return {"ok": False, "error": f"docker inspect failed: {exc}"}
 343:     if proc.returncode != 0:
 344:         return {"ok": False, "error": proc.stderr.strip() or proc.stdout.strip()}
 345:     try:
 346:         data = json.loads(proc.stdout)[0]
 347:     except (json.JSONDecodeError, IndexError, KeyError) as exc:
 348:         return {"ok": False, "error": f"docker inspect parse failed: {exc}"}
 349:     state = data.get("State") or {}
 350:     return {
 351:         "ok": bool(state.get("Running")),
 352:         "name": name,
 353:         "status": state.get("Status"),
 354:         "running": bool(state.get("Running")),
 355:         "health": (state.get("Health") or {}).get("Status"),
 356:         "started_at": state.get("StartedAt"),
 357:     }
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 360-378 — {"kind": "def", "name": "_node_from_template", "references": ["Any", "Node", "Position", "UIHints", "dict", "dx", "dy", "float", "new_id", "node", "pos", "str", "ui_data"]}

```python
 360: def _node_from_template(node: dict[str, Any], new_id: str, dx: float, dy: float) -> Node:
 361:     ui_data = node.get("ui") or {}
 362:     pos = ui_data.get("position") or node.get("position") or {}
 363:     return Node(
 364:         id=new_id,
 365:         role=str(node["role"]),
 366:         kind=str(node["kind"]),
 367:         config=node.get("config") or {},
 368:         metadata=node.get("metadata") or {},
 369:         ui=UIHints(
 370:             position=Position(
 371:                 x=float(pos.get("x", 0.0)) + dx,
 372:                 y=float(pos.get("y", 0.0)) + dy,
 373:             ),
 374:             color=ui_data.get("color"),
 375:             icon=ui_data.get("icon"),
 376:             group=ui_data.get("group"),
 377:         ),
 378:     )
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 381-396 — {"kind": "def", "name": "_save_template_payload", "references": ["Any", "_json_handler_payload", "description", "dict", "display_name", "edges", "graph_edit", "list", "name", "nodes", "payload", "str"]}

```python
 381: def _save_template_payload(
 382:     *,
 383:     name: str,
 384:     display_name: str,
 385:     description: str,
 386:     nodes: list[dict[str, Any]],
 387:     edges: list[dict[str, Any]],
 388: ) -> dict[str, Any]:
 389:     payload = _json_handler_payload(graph_edit.save_template({
 390:         "name": name,
 391:         "display_name": display_name,
 392:         "description": description,
 393:         "nodes": nodes,
 394:         "edges": edges,
 395:     }))
 396:     return payload["template"]
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 399-410 — {"kind": "def", "name": "_graph_diff_summary", "references": ["Any", "ProjectGraph", "a", "after", "b", "before", "dict", "graph_to_dict", "len", "n", "sorted", "str"]}

```python
 399: def _graph_diff_summary(before: ProjectGraph, after: ProjectGraph) -> dict[str, Any]:
 400:     b = graph_to_dict(before)
 401:     a = graph_to_dict(after)
 402:     return {
 403:         "nodes_before": len(b["nodes"]),
 404:         "nodes_after": len(a["nodes"]),
 405:         "edges_before": len(b["edges"]),
 406:         "edges_after": len(a["edges"]),
 407:         "added_nodes": sorted({n["id"] for n in a["nodes"]} - {n["id"] for n in b["nodes"]}),
 408:         "removed_nodes": sorted({n["id"] for n in b["nodes"]} - {n["id"] for n in a["nodes"]}),
 409:         "changed": b != a,
 410:     }
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 413-430 — {"kind": "def", "name": "_node_from_op", "references": ["Any", "Node", "ToolError", "UIHints", "_position_from_args", "config", "dict", "isinstance", "kind", "metadata", "node_id", "op", "raw_config", "raw_metadata", "role", "str"]}

```python
 413: def _node_from_op(op: dict[str, Any]) -> Node:
 414:     node_id = str(op.get("node_id") or op.get("id") or "").strip()
 415:     role = str(op.get("role") or "").strip()
 416:     kind = str(op.get("kind") or "").strip()
 417:     if not node_id or not role or not kind:
 418:         raise ToolError("add_node op requires node_id/id, role, and kind", code="missing_argument")
 419:     raw_config = op.get("config")
 420:     raw_metadata = op.get("metadata")
 421:     config: dict[str, Any] = raw_config if isinstance(raw_config, dict) else {}
 422:     metadata: dict[str, Any] = raw_metadata if isinstance(raw_metadata, dict) else {}
 423:     return Node(
 424:         id=node_id,
 425:         role=role,
 426:         kind=kind,
 427:         config=config,
 428:         metadata=metadata,
 429:         ui=UIHints(position=_position_from_args(op)),
 430:     )
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 433-550 — {"kind": "def", "name": "_apply_graph_ops", "references": ["Any", "Edge", "ProjectGraph", "ToolError", "UIHints", "_deep_merge", "_edge_from_args", "_node_from_op", "_position_from_args", "action", "any", "before", "bool", "dataclasses", "dict", "e", "edge", "edges", "enumerate", "existing", "find_node", "graph", "i", "idx", "int", "isinstance", "key", "len", "list", "metadata", "new_id", "next", "node", "node_id", "nodes", "old", "op", "ops", "pos", "raw_ui", "raw_ui_arg", "source", "str", "target", "ui", "when_target"]}

```python
 433: def _apply_graph_ops(graph: ProjectGraph, ops: list[dict[str, Any]]) -> ProjectGraph:
 434:     nodes = list(graph.nodes)
 435:     edges = list(graph.edges)
 436: 
 437:     def find_node(node_id: str) -> int:
 438:         for idx, node in enumerate(nodes):
 439:             if node.id == node_id:
 440:                 return idx
 441:         raise ToolError(f"node {node_id!r} not found", code="node_not_found")
 442: 
 443:     for op in ops:
 444:         if not isinstance(op, dict):
 445:             raise ToolError("each graph op must be an object", code="invalid_op")
 446:         action = str(op.get("op") or op.get("action") or "").strip()
 447:         if action == "add_node":
 448:             node = _node_from_op(op)
 449:             if any(existing.id == node.id for existing in nodes):
 450:                 raise ToolError(f"node {node.id!r} already exists", code="node_exists")
 451:             nodes.append(node)
 452:         elif action == "remove_node":
 453:             node_id = str(op.get("node_id") or op.get("id") or "").strip()
 454:             find_node(node_id)
 455:             nodes = [node for node in nodes if node.id != node_id]
 456:             edges = [edge for edge in edges if edge.from_id != node_id and edge.to_id != node_id]
 457:         elif action == "connect":
 458:             edge = _edge_from_args(op)
 459:             if not any(node.id == edge.from_id for node in nodes):
 460:                 raise ToolError(f"source node {edge.from_id!r} not found", code="node_not_found")
 461:             if not any(node.id == edge.to_id for node in nodes):
 462:                 raise ToolError(f"target node {edge.to_id!r} not found", code="node_not_found")
 463:             if any(e.from_id == edge.from_id and e.to_id == edge.to_id and e.when_target == edge.when_target for e in edges):
 464:                 raise ToolError("matching edge already exists", code="edge_exists")
 465:             edges.append(edge)
 466:         elif action == "disconnect":
 467:             source = str(op.get("source") or op.get("from") or "").strip()
 468:             target = str(op.get("target") or op.get("to") or "").strip()
 469:             when_target = op.get("when_target")
 470:             before = len(edges)
 471:             edges = [
 472:                 edge for edge in edges
 473:                 if not (
 474:                     edge.from_id == source
 475:                     and edge.to_id == target
 476:                     and (when_target is None or edge.when_target == when_target)
 477:                 )
 478:             ]
 479:             if len(edges) == before:
 480:                 raise ToolError("matching edge not found", code="edge_not_found")
 481:         elif action == "update_node":
 482:             node_id = str(op.get("node_id") or "").strip()
 483:             idx = find_node(node_id)
 484:             old = nodes[idx]
 485:             new_id = str(op.get("id") or op.get("new_id") or old.id).strip()
 486:             if new_id != old.id and any(node.id == new_id for node in nodes):
 487:                 raise ToolError(f"node id {new_id!r} already exists", code="node_exists")
 488:             ui = old.ui
 489:             if any(key in op for key in ("ui", "position", "x", "y", "color", "icon", "group")):
 490:                 raw_ui_arg = op.get("ui")
 491:                 raw_ui: dict[str, Any] = raw_ui_arg if isinstance(raw_ui_arg, dict) else {}
 492:                 pos = _position_from_args(op, old.ui.position.x, old.ui.position.y)
 493:                 ui = UIHints(
 494:                     position=pos,
 495:                     color=op.get("color", raw_ui.get("color", old.ui.color)),
 496:                     icon=op.get("icon", raw_ui.get("icon", old.ui.icon)),
 497:                     group=op.get("group", raw_ui.get("group", old.ui.group)),
 498:                 )
 499:             nodes[idx] = dataclasses.replace(
 500:                 old,
 501:                 id=new_id,
 502:                 role=str(op.get("role") or old.role),
 503:                 kind=str(op.get("kind") or old.kind),
 504:                 config=op["config"] if isinstance(op.get("config"), dict) else old.config,
 505:                 metadata=op["metadata"] if isinstance(op.get("metadata"), dict) else old.metadata,
 506:                 ui=ui,
 507:             )
 508:             if new_id != old.id:
 509:                 edges = [
 510:                     dataclasses.replace(
 511:                         edge,
 512:                         from_id=new_id if edge.from_id == old.id else edge.from_id,
 513:                         to_id=new_id if edge.to_id == old.id else edge.to_id,
 514:                     )
 515:                     for edge in edges
 516:                 ]
 517:         elif action == "update_edge":
 518:             source = str(op.get("source") or op.get("from") or "").strip()
 519:             target = str(op.get("target") or op.get("to") or "").strip()
 520:             when_target = op.get("when_target")
 521:             idx = next(
 522:                 (
 523:                     i for i, edge in enumerate(edges)
 524:                     if edge.from_id == source
 525:                     and edge.to_id == target
 526:                     and (when_target is None or edge.when_target == when_target)
 527:                 ),
 528:                 None,
 529:             )
 530:             if idx is None:
 531:                 raise ToolError("matching edge not found", code="edge_not_found")
 532:             old = edges[idx]
 533:             metadata = old.metadata
 534:             if isinstance(op.get("metadata"), dict):
 535:                 metadata = op["metadata"]
 536:             elif isinstance(op.get("metadata_patch"), dict):
 537:                 metadata = _deep_merge(old.metadata or {}, op["metadata_patch"])
 538:             edges[idx] = Edge(
 539:                 from_id=str(op.get("new_source") or old.from_id),
 540:                 to_id=str(op.get("new_target") or old.to_id),
 541:                 when_target=op.get("new_when_target", old.when_target),
 542:                 required=bool(op.get("required", old.required)),
 543:                 merge_policy=op.get("merge_policy", old.merge_policy),
 544:                 transform=op.get("transform", old.transform),
 545:                 metadata=metadata,
 546:             )
 547:         else:
 548:             raise ToolError(f"unknown graph op {action!r}", code="invalid_op")
 549: 
 550:     return dataclasses.replace(graph, nodes=nodes, edges=edges)
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 553-570 — {"kind": "def", "name": "_save_graph_once", "references": ["Any", "ProjectGraph", "ProjectRegistry", "_dry_run", "_graph_diff_summary", "_json_handler_payload", "_mutation_note", "_record_transaction", "after", "args", "before", "dict", "graph_edit", "graph_to_dict", "payload", "project", "reason", "str", "summary", "validate_graph"]}

```python
 553: def _save_graph_once(
 554:     project: str,
 555:     before: ProjectGraph,
 556:     after: ProjectGraph,
 557:     *,
 558:     reason: str,
 559:     args: dict[str, Any],
 560: ) -> dict[str, Any]:
 561:     summary = _graph_diff_summary(before, after)
 562:     validate_graph(after)
 563:     payload = {"ok": True, "project": project, "dry_run": _dry_run(args), "diff": summary, **_mutation_note(args)}
 564:     if _dry_run(args):
 565:         payload["graph"] = graph_to_dict(after)
 566:         return payload
 567:     _json_handler_payload(graph_edit.create_snapshot(project, {"reason": reason}))
 568:     ProjectRegistry().save_project(after)
 569:     _record_transaction(args, {"project": project, "reason": reason, "diff": summary})
 570:     return payload
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 739-753 — {"kind": "def", "name": "_run_git", "references": ["Path", "ToolError", "args", "list", "proc", "repo_path", "str", "subprocess"]}

```python
 739: def _run_git(args: list[str], repo_path: Path) -> str:
 740:     proc = subprocess.run(
 741:         ["git", *args],
 742:         cwd=repo_path,
 743:         capture_output=True,
 744:         text=True,
 745:         timeout=20,
 746:         check=False,
 747:     )
 748:     if proc.returncode != 0:
 749:         raise ToolError(
 750:             proc.stderr.strip() or proc.stdout.strip() or "git command failed",
 751:             code="git_failed",
 752:         )
 753:     return proc.stdout
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 756-789 — {"kind": "def", "name": "_git_changed_files", "references": ["Path", "ValueError", "_run_git", "base_ref", "bool", "diff_output", "files", "include_untracked", "int", "len", "limit", "line", "list", "out", "path", "rel", "repo", "repo_path", "seen", "set", "str", "untracked"]}

```python
 756: def _git_changed_files(
 757:     repo_path: Path,
 758:     *,
 759:     base_ref: str = "HEAD",
 760:     include_untracked: bool = True,
 761:     limit: int = 50,
 762: ) -> list[str]:
 763:     repo = repo_path.resolve()
 764:     _run_git(["rev-parse", "--show-toplevel"], repo)
 765:     diff_output = _run_git(
 766:         ["diff", "--name-only", "--diff-filter=ACMRTUXB", base_ref, "--"],
 767:         repo,
 768:     )
 769:     files = [line.strip() for line in diff_output.splitlines() if line.strip()]
 770:     if include_untracked:
 771:         untracked = _run_git(["ls-files", "--others", "--exclude-standard"], repo)
 772:         files.extend(line.strip() for line in untracked.splitlines() if line.strip())
 773: 
 774:     seen: set[str] = set()
 775:     out: list[str] = []
 776:     for rel in files:
 777:         if rel in seen:
 778:             continue
 779:         seen.add(rel)
 780:         path = (repo / rel).resolve()
 781:         try:
 782:             path.relative_to(repo)
 783:         except ValueError:
 784:             continue
 785:         if path.is_file():
 786:             out.append(rel)
 787:         if len(out) >= limit:
 788:             break
 789:     return out
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 792-851 — {"kind": "def", "name": "_red_team_diff_graph", "references": ["Node", "ProjectGraph", "ProjectRegistry", "changed_files", "dataclasses", "graph", "items", "len", "list", "next_graph", "node", "nodes", "output_path", "registry", "rel", "source_project", "str", "target_project", "validate_graph"]}

```python
 792: def _red_team_diff_graph(
 793:     *,
 794:     source_project: str,
 795:     target_project: str,
 796:     changed_files: list[str],
 797:     output_path: str,
 798: ) -> ProjectGraph:
 799:     registry = ProjectRegistry()
 800:     graph = registry.load_project(source_project)
 801:     nodes: list[Node] = []
 802:     for node in graph.nodes:
 803:         if node.id == "foreach_files":
 804:             items = [
 805:                 {
 806:                     "value": rel,
 807:                     "label": rel,
 808:                     "scan_mode": "file",
 809:                     "scan_path": rel,
 810:                     "metadata": {"source": "git diff HEAD"},
 811:                 }
 812:                 for rel in changed_files
 813:             ]
 814:             nodes.append(dataclasses.replace(
 815:                 node,
 816:                 config={
 817:                     **node.config,
 818:                     "item_source": "config_items",
 819:                     "items": items,
 820:                     "max_items": len(items),
 821:                     "label": "Git diff files",
 822:                 },
 823:             ))
 824:             continue
 825:         if node.id == "write_findings":
 826:             nodes.append(dataclasses.replace(
 827:                 node,
 828:                 config={
 829:                     **node.config,
 830:                     "output_path": output_path,
 831:                     "title": "Red Team Findings - Git Diff HEAD",
 832:                 },
 833:             ))
 834:             continue
 835:         nodes.append(node)
 836: 
 837:     next_graph = dataclasses.replace(
 838:         graph,
 839:         project=dataclasses.replace(
 840:             graph.project,
 841:             name=target_project,
 842:             display_name="Red Team - Git Diff HEAD",
 843:             description=(
 844:                 "Ephemeral MCP project generated from red_team. It scans only "
 845:                 "files changed relative to git HEAD."
 846:             ),
 847:         ),
 848:         nodes=nodes,
 849:     )
 850:     validate_graph(next_graph)
 851:     return next_graph
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 1587-1627 — {"kind": "def", "name": "_graph_preview", "references": ["Any", "GraphValidationError", "ProjectRegistry", "data", "dict", "exc", "graph", "graph_to_dict", "issues", "item", "len", "list", "node", "output_files", "project", "registry", "scan_targets", "str", "validate_graph"]}

```python
1587: def _graph_preview(project: str) -> dict[str, Any]:
1588:     registry = ProjectRegistry()
1589:     graph = registry.load_project(project)
1590:     data = graph_to_dict(graph)
1591:     issues: list[dict[str, str]] = []
1592:     try:
1593:         validate_graph(graph)
1594:     except GraphValidationError as exc:
1595:         issues.append({"level": "error", "text": str(exc)})
1596:     scan_targets = [
1597:         {
1598:             "node_id": node["id"],
1599:             "scan_mode": (node.get("config") or {}).get("scan_mode"),
1600:             "scan_path": (node.get("config") or {}).get("scan_path"),
1601:         }
1602:         for node in data["nodes"]
1603:         if node["kind"] == "scan_target"
1604:     ]
1605:     output_files = [
1606:         {
1607:             "node_id": node["id"],
1608:             "output_path": (node.get("config") or {}).get("output_path"),
1609:         }
1610:         for node in data["nodes"]
1611:         if node["kind"] == "file_output"
1612:     ]
1613:     for item in output_files:
1614:         if not item["output_path"]:
1615:             issues.append({"level": "error", "text": f"{item['node_id']} output_path is empty"})
1616:     for item in scan_targets:
1617:         if not item["scan_path"]:
1618:             issues.append({"level": "warn", "text": f"{item['node_id']} scan_path is empty"})
1619:     return {
1620:         "project": project,
1621:         "active_project": registry.active_project_name(),
1622:         "nodes": [f"{node['id']}:{node['role']}/{node['kind']}" for node in data["nodes"]],
1623:         "edges": len(data["edges"]),
1624:         "scan_targets": scan_targets,
1625:         "output_files": output_files,
1626:         "issues": issues,
1627:     }
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 1716-1739 — {"kind": "def", "name": "_activity_for_run", "references": ["Any", "Exception", "_json_handler_payload", "contextlib", "dict", "item", "node", "node_id", "nodes", "nodes_payload", "row", "run_id", "run_monitor", "status", "str", "sum"]}

```python
1716: def _activity_for_run(row: dict[str, Any]) -> dict[str, Any]:
1717:     run_id = str(row.get("run_id") or "")
1718:     item: dict[str, Any] = dict(row)
1719:     if not run_id:
1720:         return item
1721:     with contextlib.suppress(Exception):
1722:         nodes_payload = _json_handler_payload(run_monitor.get_run_nodes(run_id))
1723:         nodes = nodes_payload.get("nodes") or {}
1724:         item["nodes"] = nodes
1725:         item["node_counts"] = {
1726:             status: sum(1 for node in nodes.values() if node.get("status") == status)
1727:             for status in ("running", "complete", "failed", "skipped")
1728:         }
1729:         item["current_nodes"] = [
1730:             {"node_id": node_id, **node}
1731:             for node_id, node in nodes.items()
1732:             if node.get("status") == "running"
1733:         ]
1734:         item["failed_nodes"] = [
1735:             {"node_id": node_id, **node}
1736:             for node_id, node in nodes.items()
1737:             if node.get("status") == "failed"
1738:         ]
1739:     return item
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 2048-2057 — {"kind": "def", "name": "_sum_costs", "references": ["Any", "TypeError", "ValueError", "contextlib", "dict", "float", "isinstance", "list", "sum", "total", "v", "value"]}

```python
2048: def _sum_costs(value: Any) -> float:
2049:     if isinstance(value, dict):
2050:         total = 0.0
2051:         if "cost_usd" in value:
2052:             with contextlib.suppress(TypeError, ValueError):
2053:                 total += float(value["cost_usd"])
2054:         return total + sum(_sum_costs(v) for v in value.values())
2055:     if isinstance(value, list):
2056:         return sum(_sum_costs(v) for v in value)
2057:     return 0.0
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 2197-2198 — {"kind": "def", "name": "_project_graph_path", "references": ["PATHS", "Path", "project", "str"]}

```python
2197: def _project_graph_path(project: str) -> Path:
2198:     return PATHS.projects_dir / f"{project}.graph.json"
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 2351-2361 — {"kind": "def", "name": "_substitute_params", "references": ["Any", "dict", "isinstance", "k", "key", "list", "out", "param", "params", "re", "str", "v", "value"]}

```python
2351: def _substitute_params(value: Any, params: dict[str, Any]) -> Any:
2352:     if isinstance(value, str):
2353:         out = value
2354:         for key, param in params.items():
2355:             out = re.sub(r"\{\{\s*" + re.escape(key) + r"\s*\}\}", str(param), out)
2356:         return out
2357:     if isinstance(value, dict):
2358:         return {k: _substitute_params(v, params) for k, v in value.items()}
2359:     if isinstance(value, list):
2360:         return [_substitute_params(v, params) for v in value]
2361:     return value
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 2380-2381 — {"kind": "def", "name": "_snapshot_root", "references": ["PATHS", "Path", "project", "str"]}

```python
2380: def _snapshot_root(project: str) -> Path:
2381:     return PATHS.operations_dir / "graph_snapshots" / project
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 2384-2388 — {"kind": "def", "name": "_safe_snapshot_name", "references": ["ToolError", "re", "snapshot_id", "str", "value"]}

```python
2384: def _safe_snapshot_name(snapshot_id: str) -> str:
2385:     value = re.sub(r"[^0-9A-Za-z_.-]+", "_", snapshot_id).strip("._")
2386:     if not value:
2387:         raise ToolError("snapshot_id is required", code="missing_snapshot_id")
2388:     return value
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 2415-2419 — {"kind": "def", "name": "_load_snapshot", "references": ["Any", "ToolError", "_safe_snapshot_name", "_snapshot_root", "dict", "json", "path", "project", "snapshot_id", "str"]}

```python
2415: def _load_snapshot(project: str, snapshot_id: str) -> dict[str, Any]:
2416:     path = _snapshot_root(project) / f"{_safe_snapshot_name(snapshot_id)}.json"
2417:     if not path.exists():
2418:         raise ToolError(f"snapshot {snapshot_id!r} not found", code="snapshot_not_found")
2419:     return json.loads(path.read_text(encoding="utf-8"))
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 2472-2479 — {"kind": "def", "name": "_project_bundle_path", "references": ["PATHS", "PROJECT_EXPORT_ROOT", "Path", "default_name", "path", "raw", "str"]}

```python
2472: def _project_bundle_path(raw: str | None, default_name: str) -> Path:
2473:     if raw:
2474:         path = Path(raw)
2475:         if not path.is_absolute():
2476:             path = PATHS.workspace_root / path
2477:         return path
2478:     PROJECT_EXPORT_ROOT.mkdir(parents=True, exist_ok=True)
2479:     return PROJECT_EXPORT_ROOT / f"{default_name}.project.zip"
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 2561-2566 — {"kind": "def", "name": "_plugin_class", "references": ["ToolError", "_REGISTRY", "cls", "kind", "role", "str", "type"]}

```python
2561: def _plugin_class(role: str, kind: str) -> type:
2562:     from orchestrator.agents import _REGISTRY
2563:     cls = _REGISTRY.get((role, kind))
2564:     if cls is None:
2565:         raise ToolError(f"plugin {role}/{kind} not found", code="plugin_not_found")
2566:     return cls
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 2687-2792 — {"kind": "def", "name": "_plugin_authoring_guide_payload", "references": ["Any", "dict", "str"]}

```python
2687: def _plugin_authoring_guide_payload() -> dict[str, Any]:
2688:     return {
2689:         "summary": (
2690:             "Use MCP to discover plugin roles, scaffold a plugin source file, "
2691:             "edit it through dashboard validators, smoke-test it, then reload "
2692:             "the plugin pack/watchdog."
2693:         ),
2694:         "workflow": [
2695:             {
2696:                 "step": "discover",
2697:                 "tools": ["list_plugins", "get_plugin_schema", "plugin_capabilities"],
2698:                 "resources": ["orchestrator://plugins"],
2699:             },
2700:             {
2701:                 "step": "scaffold",
2702:                 "tool": "scaffold_plugin",
2703:                 "example": {
2704:                     "role": "primitive",
2705:                     "kind": "work_order_picker",
2706:                     "class_name": "WorkOrderPickerPrimitive",
2707:                 },
2708:                 "creates": "plugins/<role>_<kind>.py",
2709:             },
2710:             {
2711:                 "step": "edit",
2712:                 "tools": ["read_orchestrator_file", "write_orchestrator_file"],
2713:                 "notes": "Editable paths are validated by the dashboard file API.",
2714:             },
2715:             {
2716:                 "step": "verify",
2717:                 "tools": ["validate_plugin", "test_plugin"],
2718:                 "notes": "Use dry_run on write/scaffold tools when planning changes.",
2719:             },
2720:             {
2721:                 "step": "activate",
2722:                 "tools": ["reload_plugin_pack", "reload_plugins"],
2723:                 "notes": "reload_plugin_pack refreshes this MCP process; reload_plugins asks the watchdog to refresh.",
2724:             },
2725:         ],
2726:         "roles": {
2727:             "scanner": {
2728:                 "contract": "scan(scope: ScanScope) -> FindingsReport",
2729:                 "purpose": "Inspect a repository/task and emit structured findings.",
2730:             },
2731:             "reviewer": {
2732:                 "contract": "review(head_sha: str, task_md_path: Path, scan_results: list[FindingsReport] | None) -> Verdict",
2733:                 "purpose": "Review implementation output and return approve/request_changes style verdicts.",
2734:             },
2735:             "aggregator": {
2736:                 "contract": "reviewer-compatible fan-in role",
2737:                 "purpose": "Aggregate upstream review or scan outputs into one verdict/report.",
2738:             },
2739:             "reporter": {
2740:                 "contract": "reviewer-compatible reporting role",
2741:                 "purpose": "Turn upstream handoff/review data into a durable human-readable report.",
2742:             },
2743:             "implementer": {
2744:                 "contract": "run(task_md_path: Path, beacon_state: dict[str, Any]) -> ImplementerResult",
2745:                 "purpose": "Apply a task to a checkout and report commit/result metadata.",
2746:             },
2747:             "router": {
2748:                 "contract": "route(beacon_state: dict[str, Any]) -> RouterDecision",
2749:                 "purpose": "Choose downstream paths or specialists.",
2750:             },
2751:             "supervisor": {
2752:                 "contract": "supervise(beacon_state: dict[str, Any]) -> SupervisorDecision",
2753:                 "purpose": "Coordinate or gate graph execution.",
2754:             },
2755:             "halt_detector": {
2756:                 "contract": "should_halt(beacon_state: dict[str, Any]) -> HaltDecision",
2757:                 "purpose": "Stop a graph when a terminal condition is reached.",
2758:             },
2759:             "budget_enforcer": {
2760:                 "contract": "check(beacon_state: dict[str, Any]) -> BudgetDecision",
2761:                 "purpose": "Enforce cost/time/iteration limits.",
2762:             },
2763:             "primitive": {
2764:                 "contract": "run(inputs: dict[str, Any], execution_context: ExecutionContext, config: dict) -> dict[str, Any]",
2765:                 "purpose": "Workflow and data-prep node, such as work_order_picker.",
2766:             },
2767:         },
2768:         "edge_contracts": {
2769:             "merge_policy": ["append", "latest", "first", "object_merge", "concat_text"],
2770:             "transform": ["none", "findings_only", "blocker_only", "high_or_above", "medium_or_above"],
2771:             "notes": "Use connect_nodes or update_edge to set merge_policy, transform, and explanation.",
2772:         },
2773:         "launch_metadata": {
2774:             "common_keys": ["task_md", "repo_path", "write_policy_approvals", "approved_write_nodes"],
2775:             "notes": "Metadata becomes beacon_state for plugins that need task/repo context.",
2776:         },
2777:         "write_policy": {
2778:             "location": "node.config.write_policy",
2779:             "modes": ["auto", "disabled", "dry_run", "approval_required"],
2780:             "fields": ["mode", "allowed_paths", "approval_key"],
2781:             "notes": (
2782:                 "Use allowed_paths for scoped writes and write_policy_approvals/"
2783:                 "approved_write_nodes in launch metadata for approval_required nodes."
2784:             ),
2785:         },
2786:         "useful_resources": [
2787:             "orchestrator://plugins",
2788:             "orchestrator://projects",
2789:             "orchestrator://project/<name>/graph",
2790:             "orchestrator://runs/latest",
2791:         ],
2792:     }
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 2868-2871 — {"kind": "def", "name": "_infer_repo_path", "references": ["Any", "Path", "args", "dict", "p", "str"]}

```python
2868: def _infer_repo_path(args: dict[str, Any]) -> Path:
2869:     """Resolve repo_path from args or fall back to the canonical target repo."""
2870:     p = str(args.get("repo_path") or "~/Desktop/tgd-platform").strip()
2871:     return Path(p).expanduser()
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 2957-2965 — {"kind": "def", "name": "_check_source_for_paid_endpoint", "references": ["_PAID_ENDPOINT_HOSTS", "hits", "host", "line", "list", "source", "str"]}

```python
2957: def _check_source_for_paid_endpoint(source: str) -> list[str]:
2958:     hits: list[str] = []
2959:     for host in _PAID_ENDPOINT_HOSTS:
2960:         # Match host inside a quoted string (the _DEFAULT_ENDPOINT pattern).
2961:         if host in source:
2962:             for line in source.splitlines():
2963:                 if host in line and ('"' in line or "'" in line):
2964:                     hits.append(line.strip())
2965:     return hits
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 2968-3031 — {"kind": "def", "name": "_check_plugin_file", "references": ["Any", "EXEMPT_BASES", "Exception", "Path", "_check_source_for_paid_endpoint", "dict", "exc", "findings", "has_test_marker", "hit", "list", "name", "path", "src", "str", "type"]}

```python
2968: def _check_plugin_file(path: Path) -> list[dict[str, Any]]:
2969:     """Run the regression checks against one plugin file. Returns a list of
2970:     finding dicts: {file, severity, kind, message}."""
2971:     findings: list[dict[str, Any]] = []
2972:     try:
2973:         src = path.read_text(encoding="utf-8")
2974:     except Exception as exc:  # noqa: BLE001
2975:         findings.append({
2976:             "file": str(path), "severity": "error", "kind": "read_error",
2977:             "message": f"{type(exc).__name__}: {exc}",
2978:         })
2979:         return findings
2980: 
2981:     name = path.name
2982: 
2983:     # 1. Implementers: no paid endpoint defaults
2984:     if name.startswith("implementer_"):
2985:         for hit in _check_source_for_paid_endpoint(src):
2986:             # Allow if the line is in a comment (informational)
2987:             if hit.lstrip().startswith("#"):
2988:                 continue
2989:             findings.append({
2990:                 "file": str(path), "severity": "high", "kind": "paid_endpoint_default",
2991:                 "message": f"paid endpoint in defaults: {hit}",
2992:             })
2993: 
2994:         # 2. Implementers: must subclass StagedSpecialistImplementer OR be the base
2995:         #    plugin (gemma_local, gemma_staging, sql_specialist, etc — these are
2996:         #    foundational and exempt). The check: any NEW implementer added going
2997:         #    forward should subclass StagedSpecialistImplementer.
2998:         EXEMPT_BASES = {
2999:             "implementer_gemma_local.py",
3000:             "implementer_gemma_staging.py",
3001:             "implementer_local_5060.py",
3002:             "implementer_sql_specialist.py",
3003:             "implementer_vue_specialist.py",
3004:             "implementer_c_specialist.py",
3005:             "implementer_claude_cli.py",
3006:             "implementer_staged_specialist_base.py",  # base itself
3007:         }
3008:         if name not in EXEMPT_BASES:
3009:             if "StagedSpecialistImplementer" not in src:
3010:                 findings.append({
3011:                     "file": str(path), "severity": "medium", "kind": "commit_direct_risk",
3012:                     "message": "non-foundational implementer should subclass "
3013:                                "StagedSpecialistImplementer to ensure staged-output discipline",
3014:                 })
3015: 
3016:     # 3. Reviewers with regex: should have at least one inline self-test in docstring
3017:     if name.startswith("reviewer_") and "re.compile(" in src:
3018:         # Look for a >>> doctest, a `def _selftest`, or a noted unit test path
3019:         has_test_marker = (
3020:             ">>> " in src
3021:             or "def _selftest" in src
3022:             or "tests/test_" in src.lower()
3023:             or "# tested in tests/" in src.lower()
3024:         )
3025:         if not has_test_marker:
3026:             findings.append({
3027:                 "file": str(path), "severity": "low", "kind": "regex_no_test_coverage",
3028:                 "message": "reviewer has re.compile(...) rules but no docstring "
3029:                            "doctest / _selftest helper / pointer to a tests/ file",
3030:             })
3031:     return findings
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 3933-3937 — {"kind": "def", "name": "_tool_specs", "references": ["Any", "TOOLS", "_", "desc", "dict", "list", "name", "schema", "str"]}

```python
3933: def _tool_specs() -> list[dict[str, Any]]:
3934:     return [
3935:         {"name": name, "description": desc, "inputSchema": schema}
3936:         for name, (desc, schema, _) in TOOLS.items()
3937:     ]
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 3940-3999 — {"kind": "def", "name": "_resource_specs", "references": ["Any", "ProjectRegistry", "dict", "list", "name", "registry", "resources", "str"]}

```python
3940: def _resource_specs() -> list[dict[str, Any]]:
3941:     registry = ProjectRegistry()
3942:     resources = [
3943:         {
3944:             "uri": "orchestrator://projects",
3945:             "name": "Projects",
3946:             "description": "List of orchestrator graph projects.",
3947:             "mimeType": "application/json",
3948:         },
3949:         {
3950:             "uri": "orchestrator://templates",
3951:             "name": "Templates",
3952:             "description": "Saved graph templates.",
3953:             "mimeType": "application/json",
3954:         },
3955:         {
3956:             "uri": "orchestrator://runs/latest",
3957:             "name": "Latest Runs",
3958:             "description": "Recent graph runs.",
3959:             "mimeType": "application/json",
3960:         },
3961:         {
3962:             "uri": "orchestrator://activity",
3963:             "name": "Active Project Activity",
3964:             "description": "Live and recent activity for the active project.",
3965:             "mimeType": "application/json",
3966:         },
3967:         {
3968:             "uri": "orchestrator://plugins",
3969:             "name": "Plugins",
3970:             "description": "Registered graph plugin schemas.",
3971:             "mimeType": "application/json",
3972:         },
3973:         {
3974:             "uri": "orchestrator://plugin-authoring-guide",
3975:             "name": "Plugin Authoring Guide",
3976:             "description": "MCP plugin authoring workflow, role contracts, edge contracts, launch metadata, and write policies.",
3977:             "mimeType": "application/json",
3978:         },
3979:         {
3980:             "uri": "orchestrator://artifacts",
3981:             "name": "Artifacts",
3982:             "description": "Generated reports and run artifacts.",
3983:             "mimeType": "application/json",
3984:         },
3985:         {
3986:             "uri": "orchestrator://watchdog",
3987:             "name": "Watchdog",
3988:             "description": "Watchdog status and diagnostics.",
3989:             "mimeType": "application/json",
3990:         },
3991:     ]
3992:     for name in registry.list_projects():
3993:         resources.append({
3994:             "uri": f"orchestrator://project/{name}/graph",
3995:             "name": f"Project Graph: {name}",
3996:             "description": f"Full graph JSON for {name}.",
3997:             "mimeType": "application/json",
3998:         })
3999:     return resources
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 4002-4035 — {"kind": "def", "name": "_read_resource", "references": ["Any", "ProjectRegistry", "ToolError", "dict", "json", "name", "payload", "registry", "str", "tool_get_graph", "tool_list_artifacts", "tool_list_plugins", "tool_list_projects", "tool_list_templates", "tool_plugin_authoring_guide", "tool_project_activity", "tool_recent_runs", "tool_watchdog_status", "uri"]}

```python
4002: def _read_resource(uri: str) -> dict[str, Any]:
4003:     registry = ProjectRegistry()
4004:     if uri == "orchestrator://projects":
4005:         payload = tool_list_projects({})
4006:     elif uri == "orchestrator://templates":
4007:         payload = tool_list_templates({})
4008:     elif uri == "orchestrator://runs/latest":
4009:         payload = tool_recent_runs({"limit": 10})
4010:     elif uri == "orchestrator://activity":
4011:         payload = tool_project_activity({})
4012:     elif uri == "orchestrator://plugins":
4013:         payload = tool_list_plugins({})
4014:     elif uri == "orchestrator://plugin-authoring-guide":
4015:         payload = tool_plugin_authoring_guide({})
4016:     elif uri == "orchestrator://artifacts":
4017:         payload = tool_list_artifacts({"limit": 50})
4018:     elif uri == "orchestrator://watchdog":
4019:         payload = tool_watchdog_status({})
4020:     elif uri.startswith("orchestrator://project/") and uri.endswith("/graph"):
4021:         name = uri.removeprefix("orchestrator://project/").removesuffix("/graph")
4022:         payload = tool_get_graph({"project": name or registry.active_project_name()})
4023:     else:
4024:         raise ToolError(
4025:             f"unknown resource: {uri}",
4026:             code="resource_not_found",
4027:             hint="Call resources/list to see available resource URIs.",
4028:         )
4029:     return {
4030:         "contents": [{
4031:             "uri": uri,
4032:             "mimeType": "application/json",
4033:             "text": json.dumps(payload, indent=2, sort_keys=True),
4034:         }],
4035:     }
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 4038-4039 — {"kind": "def", "name": "_result", "references": ["Any", "dict", "request_id", "result", "str"]}

```python
4038: def _result(request_id: Any, result: Any) -> dict[str, Any]:
4039:     return {"jsonrpc": "2.0", "id": request_id, "result": result}
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 4042-4046 — {"kind": "def", "name": "_error", "references": ["Any", "code", "data", "dict", "err", "int", "message", "request_id", "str"]}

```python
4042: def _error(request_id: Any, code: int, message: str, data: Any | None = None) -> dict[str, Any]:
4043:     err: dict[str, Any] = {"code": code, "message": message}
4044:     if data is not None:
4045:         err["data"] = data
4046:     return {"jsonrpc": "2.0", "id": request_id, "error": err}
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 4056-4097 — {"kind": "def", "name": "_record_activity", "references": ["Any", "Exception", "OSError", "_ACTIVITY_LOG_MAX_LINES", "_ACTIVITY_LOG_PATH", "_ACTIVITY_LOG_SKIP", "args", "bool", "datetime", "dict", "duration_ms", "entry", "error", "f", "float", "int", "isinstance", "json", "k", "len", "lines", "name", "ok", "round", "str", "summary", "tail", "timezone", "v"]}

```python
4056: def _record_activity(
4057:     name: str,
4058:     args: dict[str, Any],
4059:     duration_ms: float,
4060:     ok: bool,
4061:     error: str | None = None,
4062: ) -> None:
4063:     """Append one JSONL entry to the activity log; trim if oversized.
4064: 
4065:     Best-effort: a failure to log must never affect tool dispatch.
4066:     """
4067:     if name in _ACTIVITY_LOG_SKIP:
4068:         return
4069:     try:
4070:         _ACTIVITY_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
4071:         # Summarize args — keep top-level scalar fields for context, drop big payloads.
4072:         summary: dict[str, Any] = {}
4073:         for k, v in (args or {}).items():
4074:             if isinstance(v, (str, int, float, bool)) or v is None:
4075:                 summary[k] = v if not isinstance(v, str) or len(v) <= 80 else v[:77] + "..."
4076:         entry = {
4077:             "ts": datetime.now(timezone.utc).isoformat(),
4078:             "type": "mcp_call",
4079:             "tool": name,
4080:             "args": summary,
4081:             "duration_ms": round(duration_ms, 2),
4082:             "ok": ok,
4083:         }
4084:         if error:
4085:             entry["error"] = error[:200]
4086:         with _ACTIVITY_LOG_PATH.open("a", encoding="utf-8") as f:
4087:             f.write(json.dumps(entry) + "\n")
4088:         # Soft trim: when the file grows past 2x max, rewrite to the most-recent N.
4089:         try:
4090:             if _ACTIVITY_LOG_PATH.stat().st_size > _ACTIVITY_LOG_MAX_LINES * 600:
4091:                 lines = _ACTIVITY_LOG_PATH.read_text(encoding="utf-8").splitlines()
4092:                 tail = lines[-_ACTIVITY_LOG_MAX_LINES:]
4093:                 _ACTIVITY_LOG_PATH.write_text("\n".join(tail) + "\n", encoding="utf-8")
4094:         except OSError:
4095:             pass
4096:     except Exception:
4097:         pass
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 4100-4129 — {"kind": "def", "name": "_call_tool", "references": ["Any", "Exception", "TOOLS", "ToolError", "_", "_record_activity", "args", "data", "dict", "e", "err_msg", "func", "json", "name", "ok", "started", "str", "time", "type"]}

```python
4100: def _call_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
4101:     if name not in TOOLS:
4102:         raise ToolError(f"unknown tool: {name}")
4103:     _, _, func = TOOLS[name]
4104:     started = time.monotonic()
4105:     err_msg: str | None = None
4106:     ok = True
4107:     try:
4108:         data = func(args or {})
4109:     except ToolError as e:
4110:         ok = False
4111:         err_msg = str(e)
4112:         raise
4113:     except Exception as e:
4114:         ok = False
4115:         err_msg = f"{type(e).__name__}: {e}"
4116:         raise
4117:     finally:
4118:         _record_activity(
4119:             name, args or {},
4120:             (time.monotonic() - started) * 1000,
4121:             ok, err_msg,
4122:         )
4123:     return {
4124:         "content": [{
4125:             "type": "text",
4126:             "text": json.dumps(data, indent=2, sort_keys=True),
4127:         }],
4128:         "isError": False,
4129:     }
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 4132-4139 — {"kind": "def", "name": "_tool_error_result", "references": ["Any", "ToolError", "dict", "exc", "json", "str"]}

```python
4132: def _tool_error_result(exc: ToolError) -> dict[str, Any]:
4133:     return {
4134:         "content": [{
4135:             "type": "text",
4136:             "text": json.dumps(exc.to_payload(), indent=2, sort_keys=True),
4137:         }],
4138:         "isError": True,
4139:     }
```

### `~/Desktop/tgd-orchestrator/orchestrator/mcp_server.py` lines 4142-4185 — {"kind": "def", "name": "handle_message", "references": ["Any", "Exception", "FileNotFoundError", "GraphValidationError", "PROTOCOL_VERSION", "ProjectNotFoundError", "SERVER_NAME", "SERVER_VERSION", "ToolError", "_call_tool", "_error", "_read_resource", "_resource_specs", "_result", "_tool_error_result", "_tool_specs", "dict", "exc", "method", "msg", "params", "request_id", "str", "sys", "traceback", "type"]}

```python
4142: def handle_message(msg: dict[str, Any]) -> dict[str, Any] | None:
4143:     method = msg.get("method")
4144:     request_id = msg.get("id")
4145:     params = msg.get("params") or {}
4146: 
4147:     # Notifications have no id and should not receive responses.
4148:     if request_id is None and method and method.startswith("notifications/"):
4149:         return None
4150: 
4151:     try:
4152:         if method == "initialize":
4153:             return _result(request_id, {
4154:                 "protocolVersion": params.get("protocolVersion") or PROTOCOL_VERSION,
4155:                 "capabilities": {"tools": {}, "resources": {}},
4156:                 "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
4157:             })
4158:         if method == "ping":
4159:             return _result(request_id, {})
4160:         if method == "tools/list":
4161:             return _result(request_id, {"tools": _tool_specs()})
4162:         if method == "tools/call":
4163:             return _result(request_id, _call_tool(
4164:                 str(params.get("name") or ""),
4165:                 params.get("arguments") or {},
4166:             ))
4167:         if method == "resources/list":
4168:             return _result(request_id, {"resources": _resource_specs()})
4169:         if method == "resources/read":
4170:             return _result(request_id, _read_resource(str(params.get("uri") or "")))
4171:         return _error(request_id, -32601, f"method not found: {method}")
4172:     except ToolError as exc:
4173:         return _result(request_id, _tool_error_result(exc))
4174:     except (ProjectNotFoundError, GraphValidationError, FileNotFoundError) as exc:
4175:         return _result(request_id, _tool_error_result(ToolError(
4176:             str(exc),
4177:             code=type(exc).__name__,
4178:             suggested_tool="list_projects",
4179:         )))
4180:     except Exception as exc:  # keep stderr useful while returning MCP-shaped error.
4181:         traceback.print_exc(file=sys.stderr)
4182:         return _result(request_id, {
4183:             "content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}],
4184:             "isError": True,
4185:         })
```

<!-- END smart_grep context_window -->

## Worker status updates

- 2026-04-29T21:45:31Z — status -> in_progress — picked by orchestrator work_order_picker
- 2026-04-29T21:35:23Z — status -> in_progress — picked by orchestrator work_order_picker
- 2026-04-29T21:04:29Z — status -> in_progress — picked by orchestrator work_order_picker
- 2026-04-29T20:58:43Z — status -> in_progress — picked by orchestrator work_order_picker
- 2026-04-29T20:56:10Z — status -> in_progress — picked by orchestrator work_order_picker
- 2026-04-29T20:11:05Z — status -> in_progress — picked by orchestrator work_order_picker
- 2026-04-29T19:55:16Z — status -> in_progress — picked by orchestrator work_order_picker
(none yet)
