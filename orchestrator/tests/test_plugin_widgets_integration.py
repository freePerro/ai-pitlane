"""PO-11 S5 — integration: the router_rule_based widget ships, is served
correctly, and exposes the public props/emits contract the dashboard
depends on."""
from __future__ import annotations

import json
import threading
import urllib.request

import pytest

# Side-effect imports so list_plugins sees the router plugin.
from orchestrator.agents import (  # noqa: F401
    router_rule_based,
)
from orchestrator.graph_dashboard import (
    GraphDashboardHandler,
    ThreadingHTTPServer,
)
from orchestrator.paths import PATHS


_WIDGET_PATH = PATHS.agents_dir / "router_rule_based.widget.js"


@pytest.fixture
def server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), GraphDashboardHandler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    port = srv.server_port
    yield f"http://127.0.0.1:{port}"
    srv.shutdown()
    srv.server_close()


def test_widget_file_exists_on_disk():
    assert _WIDGET_PATH.exists(), (
        f"expected widget at {_WIDGET_PATH}; plugin advertises it via config_schema"
    )


def test_widget_file_exports_default_component():
    src = _WIDGET_PATH.read_text(encoding="utf-8")
    # Minimal structural checks — we don't parse JS, but these tokens
    # are part of the public widget contract documented in plan-o.
    assert "export default" in src
    assert "update:config" in src, "widget must emit update:config per contract"
    assert "props" in src, "widget must declare props"


def test_widget_served_via_api(server: str):
    with urllib.request.urlopen(
        f"{server}/api/plugin-widgets/router_rule_based.widget.js", timeout=5,
    ) as res:
        assert res.status == 200
        assert res.headers.get("Content-Type", "").startswith(
            "application/javascript",
        )
        body = res.read().decode("utf-8")
    assert "export default" in body
    assert "update:config" in body


def test_list_plugins_shows_widget_flag(server: str):
    with urllib.request.urlopen(f"{server}/api/plugins", timeout=5) as res:
        payload = json.loads(res.read().decode())
    router_entry = next(
        p for p in payload["plugins"]
        if p["role"] == "router" and p["kind"] == "rule_based"
    )
    assert router_entry["widget"] == "router_rule_based.widget.js"
