---
slice_id: cq-s5a-extract-helpers
sprint: codequality-1
status: complete
estimate: 1h
depends_on: []
---

# S5a — Author `mcp_tools/_helpers.py` from helpers in mcp_server

## Goal
Create a new module `orchestrator/mcp_tools/_helpers.py` that contains
verbatim copies of the shared utility functions from the orchestrator's
MCP server module. Also create the package marker
`orchestrator/mcp_tools/__init__.py` (empty is fine).

## Acceptance criteria
- New file `orchestrator/mcp_tools/__init__.py` exists.
- New file `orchestrator/mcp_tools/_helpers.py` exists and contains verbatim copies of the helper functions and helper classes from the MCP server module (the ones that are not registered in the public TOOLS dict and not the JSON-RPC main/dispatch loop).
- `_helpers.py` includes the imports those helpers need.
- The MCP server module itself is not modified in this slice.

## files_in
- `orchestrator/mcp_tools/__init__.py` (new)
- `orchestrator/mcp_tools/_helpers.py` (new)

## verify steps
```bash
python3 -c "from orchestrator.mcp_tools._helpers import *; print('ok')"
```

Append a 5-line Verification Manifest (Delta / Assumption / Blind Spot /
Test Gap / Verify cmd) to **## Worker status updates** below.

If you cannot complete this slice without seeing source code that has
not been provided to you in the ground-truth section of this prompt,
emit a Blocker (per the dispatcher's blocker escape valve): describe
what you cannot resolve, what you would need (specifically: the verbatim
contents of the MCP server module at the path the package marker
implies), and STOP. Do not invent helper bodies you cannot see.

## Worker status updates

- 2026-04-29T06:48:26Z — status -> in_progress — picked by orchestrator work_order_picker
- 2026-04-29T06:44:29Z — status -> in_progress — picked by orchestrator work_order_picker
- 2026-04-29T06:37:42Z — status -> in_progress — picked by orchestrator work_order_picker
- 2026-04-29T06:33:19Z — status -> in_progress — picked by orchestrator work_order_picker
- 2026-04-29T06:25:32Z — status -> in_progress — picked by orchestrator work_order_picker
- 2026-04-29T06:17:14Z — status -> in_progress — picked by orchestrator work_order_picker
- 2026-04-29T06:13:53Z — status -> in_progress — picked by orchestrator work_order_picker
- 2026-04-29T06:12:52Z — status -> in_progress — picked by orchestrator work_order_picker
- 2026-04-29T05:36:24Z — status -> in_progress — picked by orchestrator work_order_picker
- 2026-04-29T05:32:14Z — status -> in_progress — picked by orchestrator work_order_picker
## Discovered
