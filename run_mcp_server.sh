#!/bin/bash
# Launch the ai-pitlane MCP server. cwd is forced to the repo root — the
# directory this script lives in — so sys.path[0] resolves *this*
# `orchestrator` package, not another checkout's. Uses the repo's venv when
# one exists, otherwise whatever python3 is on PATH.
cd "$(dirname "$(readlink -f "$0")")" || exit 1
if [ -x .venv/bin/python ]; then
  exec .venv/bin/python -m orchestrator.mcp_server "$@"
fi
exec python3 -m orchestrator.mcp_server "$@"
