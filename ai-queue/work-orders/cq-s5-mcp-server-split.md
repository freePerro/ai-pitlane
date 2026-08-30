---
slice_id: cq-s5-mcp-server-split
sprint: codequality-1
status: complete  # superseded by cq-s5a-extract-helpers + cq-s5b-redirect-smoke (Move pattern)
estimate: 4-6h
depends_on: [cq-s5a-extract-helpers]
---

# S5 — Split `orchestrator/mcp_server.py` into domain modules

## Goal
Break the 4,221-line `orchestrator/mcp_server.py` into a new subpackage
`orchestrator/mcp_tools/` with one module per domain. After the split,
`mcp_server.py` retains only `main()`, the JSON-RPC loop, and the
tool-name → handler dispatch (~500 lines, ≤600 hard cap).

The 119-tool public MCP surface MUST be preserved exactly: every tool
name, every handler signature, every import path that external callers
rely on.

## Contract
- path: `ai-queue/contracts/mcp_tool_surface.golden.json`
- shape: 119 tools, 1097 lines, captured by `orchestrator/dump_mcp_tool_surface.py`
- rule: post-split surface must diff empty against the golden. Any drop, rename, or signature change is a redo.

## Acceptance criteria
- All 119 tool names + handler signatures preserved (golden-fixture diff = empty).
- Subpackage layout, one module per domain:
  - `orchestrator/mcp_tools/graph.py`
  - `orchestrator/mcp_tools/nodes.py`
  - `orchestrator/mcp_tools/runs.py`
  - `orchestrator/mcp_tools/snapshots.py`
  - `orchestrator/mcp_tools/plugins.py`
  - `orchestrator/mcp_tools/templates.py`
  - `orchestrator/mcp_tools/triggers.py`
  - `orchestrator/mcp_tools/watchdog.py`
  - `orchestrator/mcp_tools/artifacts.py`
  - `orchestrator/mcp_tools/_helpers.py` (the 40+ shared utility funcs)
  - `orchestrator/mcp_tools/_registry.py` (the tool-name → handler dict)
- `orchestrator/mcp_server.py` ≤ 600 lines after split.
- `from orchestrator.mcp_server import TOOLS` still works (the probe relies on it).
- Existing `orchestrator/tests/test_mcp_control_surface.py` still green.
- No new third-party dependencies.

## files_in
- `orchestrator/mcp_server.py` (rewrite — collapse to main + dispatch)
- `orchestrator/mcp_tools/__init__.py` (new)
- `orchestrator/mcp_tools/graph.py` (new)
- `orchestrator/mcp_tools/nodes.py` (new)
- `orchestrator/mcp_tools/runs.py` (new)
- `orchestrator/mcp_tools/snapshots.py` (new)
- `orchestrator/mcp_tools/plugins.py` (new)
- `orchestrator/mcp_tools/templates.py` (new)
- `orchestrator/mcp_tools/triggers.py` (new)
- `orchestrator/mcp_tools/watchdog.py` (new)
- `orchestrator/mcp_tools/artifacts.py` (new)
- `orchestrator/mcp_tools/_helpers.py` (new)
- `orchestrator/mcp_tools/_registry.py` (new)

## do_not_touch
- `orchestrator/dump_mcp_tool_surface.py` (the contract probe)
- `ai-queue/contracts/mcp_tool_surface.golden.json` (the contract)
- Anything outside `orchestrator/mcp_server.py` and `orchestrator/mcp_tools/`

## research_first
1. Read `orchestrator/mcp_server.py` in full. Note the `TOOLS` dict
   shape and every tool the probe will check.
2. Read `orchestrator/dump_mcp_tool_surface.py` to confirm what the
   probe imports and how it enumerates tools — your split must keep
   that import path working.
3. Read `ai-queue/contracts/mcp_tool_surface.golden.json` so you know
   the exact 119 names + signatures you must preserve.
4. Group tools by domain prefix (graph_*, run_*, plugin_*, etc.) when
   choosing which module each handler moves to.

## verify steps
```bash
# 1. Surface preservation
python3 -m orchestrator.dump_mcp_tool_surface > /tmp/post_split.json
diff <(python3 -m json.tool ai-queue/contracts/mcp_tool_surface.golden.json) \
     <(python3 -m json.tool /tmp/post_split.json)
# Expect: empty diff.

# 2. Existing tests
python3 -m pytest orchestrator/tests/test_mcp_control_surface.py -v

# 3. Line cap
wc -l orchestrator/mcp_server.py
# Expect: ≤ 600
```

Append a 5-line Verification Manifest (Delta / Assumption / Blind Spot /
Test Gap / Verify cmd) to **## Worker status updates** below. Blind Spot
must contain "I don't know" or "haven't checked" or "not tested".

If any acceptance criterion cannot be met without breaking the contract,
append a D-item to ## Discovered (id, risk, owner=doug, due=next-session,
next-command) and STOP. Do not silently weaken the contract.

## Worker status updates

- 2026-04-29T04:53:39Z — status -> in_progress — picked by orchestrator work_order_picker
- 2026-04-29T04:53:06Z — status -> in_progress — picked by orchestrator work_order_picker
- 2026-04-29T04:50:48Z — status -> in_progress — picked by orchestrator work_order_picker
## Discovered
