"""Dump the MCP tool surface as deterministic JSON.

Used by orchestrator's contract_guard reviewer to detect public-API drift
during a refactor that splits or relocates tool handlers.

Run from the ai-pitlane repo root:
    python -m orchestrator.dump_mcp_tool_surface

Captures only the public contract — tool name + parameter schema —
not descriptions or handler module paths. A refactor that moves a tool's
implementation between files but preserves its name and schema is NOT drift.
A refactor that drops, renames, or changes the params of any tool IS drift.
"""
from __future__ import annotations

import json
import sys

from orchestrator.mcp_server import TOOLS


def build_surface() -> dict:
    surface: dict[str, dict[str, list[str]]] = {}
    for name in sorted(TOOLS):
        _desc, schema, _func = TOOLS[name]
        props = (schema or {}).get("properties") or {}
        req = (schema or {}).get("required") or []
        surface[name] = {
            "properties": sorted(props.keys()),
            "required": sorted(req),
        }
    return {"tool_count": len(TOOLS), "tools": surface}


def main() -> int:
    sys.stdout.write(json.dumps(build_surface(), indent=2, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
