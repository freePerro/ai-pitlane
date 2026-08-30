"""Tests for the standalone Graph Dashboard (PO-10, port 9191)."""
from __future__ import annotations

import json
import socket
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from orchestrator.dashboard_api import graph as graph_api
from orchestrator.graph_dashboard import (
    GraphDashboardHandler,
    ThreadingHTTPServer,
)
from orchestrator.graph_schema import (
    BudgetSpec,
    Edge,
    Node,
    Position,
    ProjectGraph,
    ProjectSpec,
    TriggerSpec,
    UIHints,
)
from orchestrator.modes.project_registry import (
    ProjectNotFoundError,
)


@pytest.fixture(autouse=True)
def _force_watchdog_down(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Make run-dispatch routes deterministic for this module.

    Used to point launch.py's socket at a missing file. launch.py no longer
    speaks to a daemon (plans/0003, Option E), so the deterministic thing to
    pin now is the launcher itself — otherwise these tests would create real
    systemd units as a side effect of testing HTTP routing.
    """
    from orchestrator import run_launcher

    monkeypatch.setattr(run_launcher, "launch", lambda **kw: {
        "ok": False, "error": "launcher disabled in this test module"})
    monkeypatch.setattr(run_launcher, "abort", lambda *a, **kw: {
        "ok": False, "error": "launcher disabled in this test module"})
    monkeypatch.setattr(run_launcher, "status", lambda **kw: {
        "ok": False, "error": "launcher disabled in this test module"})
    # watchdog_control still owns the daemon socket, and these routes should
    # behave as if the daemon is down.
    from orchestrator.dashboard_api import watchdog_control as wc_mod

    monkeypatch.setattr(wc_mod, "_SOCKET_PATH", tmp_path / "missing.sock")


@pytest.fixture
def server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), GraphDashboardHandler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    port = srv.server_port
    yield f"http://127.0.0.1:{port}"
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def stub_registry(monkeypatch: pytest.MonkeyPatch):
    graph = ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="demo", display_name="Demo"),
        budget=BudgetSpec(),
        nodes=[
            Node(id="a", role="supervisor", kind="deterministic_python",
                 config={}, ui=UIHints(position=Position(x=1.0, y=2.0))),
        ],
        edges=[Edge(from_id="a", to_id="a")],
        triggers=[TriggerSpec(event="manual")],
    )

    class FakeRegistry:
        def list_projects(self):
            return ["demo"]

        def load_project(self, name):
            if name != "demo":
                raise ProjectNotFoundError(name)
            return graph

        def active_project_name(self):
            return "demo"

    monkeypatch.setattr(graph_api, "ProjectRegistry", FakeRegistry)


def _get_json(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=5) as res:
        return json.loads(res.read().decode())


def test_root_serves_graph_page(server: str) -> None:
    with urllib.request.urlopen(f"{server}/", timeout=5) as res:
        assert res.status == 200
        assert res.headers.get("Content-Type", "").startswith("text/html")
        body = res.read().decode()
    assert "vue-flow-core" in body
    assert "/api/graph/projects" in body


def test_api_projects(server: str, stub_registry) -> None:
    data = _get_json(f"{server}/api/graph/projects")
    assert data["active"] == "demo"
    assert data["projects"][0]["name"] == "demo"


def test_api_graph_returns_vue_flow_shape(server: str, stub_registry) -> None:
    data = _get_json(f"{server}/api/graph?project=demo")
    assert data["project"]["name"] == "demo"
    assert data["nodes"][0]["data"]["role"] == "supervisor"
    assert "background" in data["nodes"][0]["style"]


def test_api_graph_requires_project(server: str, stub_registry) -> None:
    with pytest.raises(urllib.error.HTTPError) as exc_info:
        urllib.request.urlopen(f"{server}/api/graph", timeout=5)
    assert exc_info.value.code == 400


def test_api_graph_unknown_project_404(server: str, stub_registry) -> None:
    with pytest.raises(urllib.error.HTTPError) as exc_info:
        urllib.request.urlopen(f"{server}/api/graph?project=nope", timeout=5)
    assert exc_info.value.code == 404


def test_unknown_path_404(server: str) -> None:
    with pytest.raises(urllib.error.HTTPError) as exc_info:
        urllib.request.urlopen(f"{server}/nope", timeout=5)
    assert exc_info.value.code == 404


def test_post_invalid_content_length_returns_400(server: str) -> None:
    host_port = server.removeprefix("http://")
    host, port_s = host_port.split(":")
    port = int(port_s)
    req = (
        "POST /api/graph/abort HTTP/1.1\r\n"
        f"Host: {host}:{port}\r\n"
        "Content-Type: application/json\r\n"
        "Content-Length: not-a-number\r\n"
        "Connection: close\r\n"
        "\r\n"
    ).encode("utf-8")
    with socket.create_connection((host, port), timeout=5) as sock:
        sock.sendall(req)
        raw = b""
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                break
            raw += chunk
    assert b" 400 " in raw.split(b"\r\n", 1)[0]


# ── PO-11 routes ─────────────────────────────────────────────────────


def test_api_plugins_returns_registry(server: str) -> None:
    # Side-effect imports happened at graph_dashboard import time
    data = _get_json(f"{server}/api/plugins")
    roles = {p["role"] for p in data["plugins"]}
    assert "supervisor" in roles
    assert "router" in roles


def test_api_plugin_widget_404_when_missing(server: str) -> None:
    with pytest.raises(urllib.error.HTTPError) as exc_info:
        urllib.request.urlopen(
            f"{server}/api/plugin-widgets/missing.widget.js", timeout=5,
        )
    assert exc_info.value.code == 404


def test_api_plugin_widget_rejects_traversal(server: str) -> None:
    with pytest.raises(urllib.error.HTTPError) as exc_info:
        urllib.request.urlopen(
            f"{server}/api/plugin-widgets/..%2Fetc%2Fpasswd", timeout=5,
        )
    assert exc_info.value.code == 404


def test_node_save_requires_project(server: str) -> None:
    req = urllib.request.Request(
        f"{server}/api/graph/node/save",
        data=json.dumps({"node_id": "x"}).encode(),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with pytest.raises(urllib.error.HTTPError) as exc_info:
        urllib.request.urlopen(req, timeout=5)
    assert exc_info.value.code == 400


def test_node_save_rejects_invalid_json(server: str) -> None:
    req = urllib.request.Request(
        f"{server}/api/graph/node/save?project=demo",
        data=b"not json",
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with pytest.raises(urllib.error.HTTPError) as exc_info:
        urllib.request.urlopen(req, timeout=5)
    assert exc_info.value.code == 400


def test_project_save_requires_project(server: str) -> None:
    req = urllib.request.Request(
        f"{server}/api/graph/project/save",
        data=json.dumps({"handoff_config": {"output_mode": "both"}}).encode(),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with pytest.raises(urllib.error.HTTPError) as exc_info:
        urllib.request.urlopen(req, timeout=5)
    assert exc_info.value.code == 400


# ── PO-12 routes ─────────────────────────────────────────────────────


def test_api_runs_returns_list(server: str) -> None:
    data = _get_json(f"{server}/api/runs")
    assert "runs" in data
    assert isinstance(data["runs"], list)


def test_api_runs_respects_limit(server: str) -> None:
    data = _get_json(f"{server}/api/runs?limit=5")
    assert len(data["runs"]) <= 5


def test_api_runs_detail_invalid_id_400(server: str) -> None:
    with pytest.raises(urllib.error.HTTPError) as exc_info:
        urllib.request.urlopen(f"{server}/api/runs/not-a-run", timeout=5)
    assert exc_info.value.code == 400


def test_api_graph_launch_fails_loud_when_it_cannot_launch(server: str) -> None:
    """Was: 503 "watchdog not running".

    There is no daemon to be down any more (plans/0003, Option E), so 503 is
    unreachable and a test asserting it could never fail for a real defect.
    What still matters is that the route FAILS LOUD rather than reporting a
    launch that did not happen.
    """
    req = urllib.request.Request(
        f"{server}/api/graph/launch?project=demo",
        data=b"",
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with pytest.raises(urllib.error.HTTPError) as exc_info:
        urllib.request.urlopen(req, timeout=5)
    assert exc_info.value.code == 400
    assert b"error" in exc_info.value.read()


def test_api_graph_launch_400_when_reason_not_string(server: str) -> None:
    req = urllib.request.Request(
        f"{server}/api/graph/launch?project=demo",
        data=json.dumps({"reason": {"bad": "type"}}).encode(),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with pytest.raises(urllib.error.HTTPError) as exc_info:
        urllib.request.urlopen(req, timeout=5)
    assert exc_info.value.code == 400


def test_api_graph_abort_fails_loud_when_it_cannot_abort(server: str) -> None:
    """An abort that cannot abort must say so — never report success.

    This is the exact class of bug Option E was written to remove: the old
    socket abort returned ok/cancelled while the run kept going.
    """
    req = urllib.request.Request(
        f"{server}/api/graph/abort",
        data=b"",
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with pytest.raises(urllib.error.HTTPError) as exc_info:
        urllib.request.urlopen(req, timeout=5)
    assert exc_info.value.code == 400
    assert b"error" in exc_info.value.read()


def test_api_status_fails_loud_when_it_cannot_be_read(server: str) -> None:
    with pytest.raises(urllib.error.HTTPError) as exc_info:
        urllib.request.urlopen(f"{server}/api/graph/watchdog-status", timeout=5)
    assert exc_info.value.code == 400


def test_api_watchdog_check_endpoint(server: str) -> None:
    try:
        with urllib.request.urlopen(f"{server}/api/watchdog/check", timeout=5) as res:
            status = res.status
            data = json.loads(res.read().decode())
    except urllib.error.HTTPError as exc:
        status = exc.code
        data = json.loads(exc.read().decode())
    assert status in (200, 500)
    assert "ok" in data
    assert "systemd" in data
    assert "socket" in data
    assert "processes" in data


# ── PO-13 routes ─────────────────────────────────────────────────────


def test_create_project_requires_name(server: str) -> None:
    req = urllib.request.Request(
        f"{server}/api/projects",
        data=json.dumps({}).encode(), method="POST",
        headers={"Content-Type": "application/json"},
    )
    with pytest.raises(urllib.error.HTTPError) as exc_info:
        urllib.request.urlopen(req, timeout=5)
    assert exc_info.value.code == 400


def test_create_project_conflicts_on_existing(server: str) -> None:
    req = urllib.request.Request(
        f"{server}/api/projects",
        data=json.dumps({"name": "default"}).encode(), method="POST",
        headers={"Content-Type": "application/json"},
    )
    with pytest.raises(urllib.error.HTTPError) as exc_info:
        urllib.request.urlopen(req, timeout=5)
    assert exc_info.value.code == 409


def test_graph_layout_save_unknown_project_404(server: str) -> None:
    req = urllib.request.Request(
        f"{server}/api/graphs/does-not-exist/layout",
        data=json.dumps({"nodes": [], "edges": []}).encode(),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with pytest.raises(urllib.error.HTTPError) as exc_info:
        urllib.request.urlopen(req, timeout=5)
    assert exc_info.value.code == 404


def test_delete_node_via_DELETE_unknown_project_404(server: str) -> None:
    req = urllib.request.Request(
        f"{server}/api/graphs/does-not-exist/nodes/some_id",
        method="DELETE",
    )
    with pytest.raises(urllib.error.HTTPError) as exc_info:
        urllib.request.urlopen(req, timeout=5)
    assert exc_info.value.code == 404


# ── answering a parked work-order is a route (docs/0014) ─────────────


def test_work_order_answer_requires_project(server: str) -> None:
    req = urllib.request.Request(
        f"{server}/api/work-orders/answer",
        data=json.dumps({"file": "x.md", "answers": {}}).encode(),
        method="POST", headers={"Content-Type": "application/json"},
    )
    with pytest.raises(urllib.error.HTTPError) as exc_info:
        urllib.request.urlopen(req, timeout=5)
    assert exc_info.value.code == 400
    assert "project" in json.loads(exc_info.value.read().decode())["error"]


def test_work_order_answer_reaches_the_api(server: str, monkeypatch) -> None:
    """Route wiring, not the API: a stub answers so the test proves the
    request lands in work_orders.answer_work_order with the body intact."""
    from orchestrator.dashboard_api import work_orders as wo_api
    seen = {}

    def fake(project, body):
        seen.update(project=project, body=body)
        payload = json.dumps({"ok": True, "stub": True}).encode()
        return 200, {"Content-Type": "application/json",
                     "Content-Length": str(len(payload))}, payload

    monkeypatch.setattr(wo_api, "answer_work_order", fake)
    req = urllib.request.Request(
        f"{server}/api/work-orders/answer?project=demo",
        data=json.dumps({"file": "issue-1.md", "answers": {"D1": "a"}}).encode(),
        method="POST", headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=5) as resp:
        assert json.loads(resp.read().decode())["stub"] is True
    assert seen == {"project": "demo",
                    "body": {"file": "issue-1.md", "answers": {"D1": "a"}}}
