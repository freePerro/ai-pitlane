"""Static HTML for the PO-10 read-only graph visualizer.

Single-page Vue 3 + Vue Flow app loaded from CDN (no build step,
consistent with the rest of the dashboard). It talks to two routes:

  GET /api/graph/projects        → project dropdown
  GET /api/graph?project=<name>  → graph in Vue Flow shape

Node editing happens in PO-11; this page clicks a node and shows
its config/metadata/ui as read-only pretty-printed JSON.

The 3K-line HTML body lives at templates/graph_viewer.html and is
loaded once at import time.
"""
from __future__ import annotations

import json
from pathlib import Path

from orchestrator.paths import PATHS


_TEMPLATE_PATH = Path(__file__).parent / "templates" / "graph_viewer.html"
PAGE = _TEMPLATE_PATH.read_text(encoding="utf-8")


def render_graph_page() -> tuple[int, dict, bytes]:
    """GET /graph — single-page Vue Flow app."""
    page = PAGE.replace(
        "</head>",
        (
            "<script>"
            f"window.ORCHESTRATOR_WORKSPACE_ROOT = {json.dumps(str(PATHS.workspace_root))};"
            "</script>\n</head>"
        ),
    )
    body = page.encode("utf-8")
    return 200, {
        "Content-Type": "text/html; charset=utf-8",
        "Content-Length": str(len(body)),
    }, body
