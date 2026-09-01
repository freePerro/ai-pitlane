"""state.json schema 2 — what a node spent is recorded, not lost.

Grounded 2026-09-01. Before this, ``NodeOutput`` persisted one measurement
(``duration_seconds``); ``cli_review`` computed a dollar cost and lost it at
serialization (an attribute on a dataclass, dropped by ``asdict``); MCP
``run_cost`` summed ``cost_usd`` keys while implementer sessions wrote
``run_cost_usd`` and so reported $0.00 on a $3.21 run; and a run record did
not say which version of the graph produced it.

Each test names the mutation that turns it red:

* remove ``usage`` from the protocol dataclasses → ``asdict`` has no key;
* remove ``usage=`` from ``NodeOutput`` construction or ``to_dict`` → the
  state.json assertion fails;
* revert ``_node_cost`` to the recursive scan → the session node reports 0;
* revert ``graph_fingerprint`` to a constant → two different graphs hash alike.
"""
from __future__ import annotations

import json
from dataclasses import asdict
from types import SimpleNamespace

import pytest

from orchestrator.agents import KINDS_BY_ROLE, _REGISTRY, register
from orchestrator.agents.protocols import (
    Finding,
    FindingsReport,
    ForEachItem,
    ForEachItemResult,
    ForEachResultBatch,
    ImplementerResult,
    Reviewer,
    Scanner,
    Verdict,
)
from orchestrator.graph_schema import (
    BudgetSpec,
    Edge,
    Node,
    ProjectGraph,
    ProjectSpec,
    TriggerSpec,
)
from orchestrator.hooks import _reset_for_tests
from orchestrator.modes.graph_runtime import (
    GRAPH_RUN_STATE_SCHEMA_VERSION,
    GraphRuntime,
    _actual_cost,
    _aggregate_usage,
    _extract_usage,
    graph_fingerprint,
)

USAGE = {
    "model": "qwen3.8-27b", "provider": "local_llm", "input_tokens": 11842,
    "output_tokens": 1005, "finish_reason": "stop", "cost_usd": 0.0, "source": "server",
}


@pytest.fixture(autouse=True)
def _hooks():
    _reset_for_tests()
    yield
    _reset_for_tests()


# ── the field ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("make", [
    lambda: Verdict(verdict="accept", usage=USAGE),
    lambda: ImplementerResult(success=True, usage=USAGE),
    lambda: FindingsReport(usage=USAGE),
])
def test_usage_is_a_dataclass_field_so_asdict_keeps_it(make):
    """The whole point: an attribute set after construction never reached
    state.json. A field does. Mutation: drop the field → KeyError."""
    assert asdict(make())["usage"] == USAGE


def test_usage_defaults_to_none_on_every_role():
    assert Verdict(verdict="accept").usage is None
    assert ImplementerResult(success=True).usage is None
    assert FindingsReport().usage is None


# ── extraction precedence ────────────────────────────────────────────────


def test_extract_reads_the_dataclass_field_first():
    out = _extract_usage(Verdict(verdict="accept", usage={**USAGE, "extra": 1}))
    assert out["input_tokens"] == 11842 and out["source"] == "server"
    assert out["extra"] == 1, "extra keys ride along"


def test_extract_reads_a_dict_top_level_and_under_result():
    """``python_script`` wraps its script's dict under ``result`` — a graph
    author records by setting ``result["usage"]``."""
    assert _extract_usage({"usage": USAGE})["model"] == "qwen3.8-27b"
    assert _extract_usage({"ok": True, "result": {"usage": USAGE}})["output_tokens"] == 1005


def test_extract_derives_from_an_agent_session():
    """What claude_cli already reports: model, context_tokens, run_cost_usd."""
    res = ImplementerResult(success=True, session={
        "model": "claude-opus-5", "context_tokens": 40000, "run_cost_usd": 3.211,
    })
    out = _extract_usage(res)
    assert out == {
        "model": "claude-opus-5", "provider": "cli", "input_tokens": 40000,
        "output_tokens": None, "finish_reason": "", "cost_usd": 3.211, "source": "cli",
    }


def test_extract_reads_the_legacy_cost_attribute_last():
    v = Verdict(verdict="accept")
    v.cost_usd = 0.42  # type: ignore[attr-defined]
    out = _extract_usage(v)
    assert out["cost_usd"] == pytest.approx(0.42) and out["source"] == "cli"
    assert out["model"] is None, "nothing invented"


def test_extract_returns_none_when_nothing_was_metered():
    assert _extract_usage(None) is None
    assert _extract_usage({"ok": True}) is None
    assert _extract_usage(Verdict(verdict="accept")) is None
    assert _extract_usage(ForEachResultBatch(node_id="x")) is None


def test_extract_coerces_numbers_and_never_raises_on_junk():
    out = _extract_usage({"usage": {"input_tokens": "12", "output_tokens": "n/a", "cost_usd": "0.5"}})
    assert out["input_tokens"] == 12 and out["output_tokens"] is None
    assert out["cost_usd"] == pytest.approx(0.5) and out["finish_reason"] == ""


def test_actual_cost_sees_the_usage_field():
    """The dollar cap reads ``_actual_cost``; a metered cost in ``usage`` must
    count, and a session's ``run_cost_usd`` still wins when both exist."""
    assert _actual_cost(Verdict(verdict="accept", usage={**USAGE, "cost_usd": 0.42})) == pytest.approx(0.42)
    both = ImplementerResult(success=True, session={"run_cost_usd": 1.5}, usage={**USAGE, "cost_usd": 0.42})
    assert _actual_cost(both) == pytest.approx(1.5)
    assert _actual_cost(Verdict(verdict="accept")) == 0.0


# ── foreach fan-in ───────────────────────────────────────────────────────


def _item(i: int, output) -> ForEachItemResult:
    return ForEachItemResult(item=ForEachItem(index=i, value=f"f{i}"), output=output)


def test_aggregate_sums_items_and_says_how_many_reported():
    batch = ForEachResultBatch(node_id="fan", results=[
        _item(0, Verdict(verdict="accept", usage={**USAGE, "input_tokens": 100, "output_tokens": 10})),
        _item(1, Verdict(verdict="accept", usage={**USAGE, "input_tokens": 200, "output_tokens": 20, "model": "gemma-4-12b"})),
        _item(2, Verdict(verdict="accept")),   # metered nothing
    ])
    out = _aggregate_usage(batch)
    assert out["input_tokens"] == 300 and out["output_tokens"] == 30
    assert out["source"] == "aggregate" and out["items"] == 2 and out["items_total"] == 3
    assert out["model"] == "gemma-4-12b,qwen3.8-27b"


def test_aggregate_is_none_when_no_item_metered():
    assert _aggregate_usage(ForEachResultBatch(node_id="fan", results=[_item(0, {"ok": True})])) is None


# ── through the runtime into state.json ──────────────────────────────────


@pytest.fixture
def metered_plugins():
    @register("scanner", "usage_probe_scanner")
    class UsageScanner(Scanner):
        def scan(self, scope):
            return FindingsReport(
                findings=[Finding(severity="low", category="x", description="d")],
                scanner_kind="usage_probe_scanner",
                usage={**USAGE, "model": "scanner-model", "input_tokens": 7, "output_tokens": 3},
            )

    @register("reviewer", "usage_probe_reviewer")
    class UsageReviewer(Reviewer):
        def review(self, head_sha, task_md_path, scan_results=None):
            return Verdict(verdict="accept", reason="fine", usage=USAGE)

    @register("reviewer", "usage_silent_reviewer")
    class SilentReviewer(Reviewer):
        def review(self, head_sha, task_md_path, scan_results=None):
            return Verdict(verdict="accept", reason="metered nothing")

    yield
    for key in (("scanner", "usage_probe_scanner"), ("reviewer", "usage_probe_reviewer"),
                ("reviewer", "usage_silent_reviewer")):
        _REGISTRY.pop(key, None)
        KINDS_BY_ROLE.get(key[0], set()).discard(key[1])


def _graph(defaults: dict | None = None, reviewer_kind: str = "usage_probe_reviewer") -> ProjectGraph:
    return ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="usage-test", defaults=defaults or {}),
        budget=BudgetSpec(),
        nodes=[
            Node(id="scan", role="scanner", kind="usage_probe_scanner"),
            Node(id="rev", role="reviewer", kind=reviewer_kind),
            Node(id="quiet", role="reviewer", kind="usage_silent_reviewer"),
        ],
        edges=[Edge(from_id="scan", to_id="rev"), Edge(from_id="scan", to_id="quiet")],
        triggers=[TriggerSpec(event="manual")],
    )


def test_state_json_is_schema_2_and_carries_usage_per_node(metered_plugins, tmp_path):
    graph = _graph(defaults={"thinking": "off"})
    runtime = GraphRuntime(graph, mode_runs_dir=tmp_path)
    runtime.execute()
    data = json.loads((tmp_path / runtime.run_id / "state.json").read_text())

    assert data["schema_version"] == 2 == GRAPH_RUN_STATE_SCHEMA_VERSION
    assert data["outputs"]["rev"]["usage"]["input_tokens"] == 11842
    assert data["outputs"]["rev"]["usage"]["model"] == "qwen3.8-27b"
    assert data["outputs"]["scan"]["usage"]["model"] == "scanner-model"
    assert data["outputs"]["quiet"]["usage"] is None, "absent is not zero"


def test_state_json_names_the_graph_that_ran(metered_plugins, tmp_path):
    graph = _graph(defaults={"thinking": "off"})
    runtime = GraphRuntime(graph, mode_runs_dir=tmp_path)
    runtime.execute()
    data = json.loads((tmp_path / runtime.run_id / "state.json").read_text())

    assert data["graph_sha256"] == graph_fingerprint(graph)
    assert len(data["graph_sha256"]) == 64 and int(data["graph_sha256"], 16) >= 0
    assert data["defaults"] == {"thinking": "off"}


def test_graph_fingerprint_is_stable_and_sensitive():
    a, b = _graph(), _graph()
    assert graph_fingerprint(a) == graph_fingerprint(b), "same graph, same hash"
    edited = _graph(defaults={"thinking": "off"})
    assert graph_fingerprint(edited) != graph_fingerprint(a), "a default changed"
    renamed = ProjectGraph(
        schema_version=1, project=a.project, budget=a.budget,
        nodes=[Node(id="scan", role="scanner", kind="usage_probe_scanner", config={"x": 1})] + a.nodes[1:],
        edges=a.edges, triggers=a.triggers,
    )
    assert graph_fingerprint(renamed) != graph_fingerprint(a), "a node config changed"
    # dragging a node or adding a sticky note is not a different graph (audit, 2026-09-01)
    from orchestrator.graph_schema import Position, UIHints
    moved = ProjectGraph(
        schema_version=1, project=a.project, budget=a.budget,
        nodes=[Node(id=n.id, role=n.role, kind=n.kind, config=n.config,
                    ui=UIHints(position=Position(x=999, y=999), color="pink")) for n in a.nodes],
        edges=a.edges, triggers=a.triggers,
        extensions={"annotations": {"notes": [{"id": "n1", "text": "hi", "x": 1, "y": 2}], "groups": []}},
    )
    assert graph_fingerprint(moved) == graph_fingerprint(a), "canvas position and notes do not count"


def test_a_python_script_node_records_usage_through_result(tmp_path):
    """A graph-authored node has a way in: ``result["usage"]``. Runs the real
    primitive in its subprocess, so this also proves the dict path end to end."""
    from orchestrator.agents.plugins import primitive_python_script  # noqa: F401 — registers the kind

    graph = ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="usage-script"),
        budget=BudgetSpec(),
        nodes=[Node(id="measure", role="primitive", kind="python_script", config={
            "code": "result = {'ok': True, 'usage': {'model': 'm', 'provider': 'python', "
                    "'input_tokens': 5, 'output_tokens': 6, 'finish_reason': 'stop', "
                    "'cost_usd': 0.0, 'source': 'server'}}",
        })],
        edges=[],
        triggers=[TriggerSpec(event="manual")],
    )
    runtime = GraphRuntime(graph, mode_runs_dir=tmp_path)
    runtime.execute()
    data = json.loads((tmp_path / runtime.run_id / "state.json").read_text())
    assert data["status"] == "complete", data["outputs"]["measure"].get("error")
    assert data["outputs"]["measure"]["usage"]["input_tokens"] == 5
    assert data["outputs"]["measure"]["usage"]["provider"] == "python"


# ── MCP run_cost reads all three generations of record ──────────────────


def test_run_cost_reads_usage_then_session_then_legacy_scan(tmp_path, monkeypatch):
    """The $0.00-on-a-$3.21-run bug: sessions write ``run_cost_usd``; the old
    scan looked for ``cost_usd``. Mutation: make ``_node_cost`` return
    ``_sum_costs`` only → the ``impl`` node reports 0 and the total drops."""
    from orchestrator import mcp_server
    from orchestrator.mcp_tools import _helpers

    run_id = "graph-20260901T010101000000Z-p1"
    (tmp_path / run_id).mkdir()
    (tmp_path / run_id / "state.json").write_text(json.dumps({
        "schema_version": 2, "run_id": run_id, "project_name": "p", "status": "complete",
        "graph_sha256": "ab" * 32,
        "outputs": {
            "review": {"duration_seconds": 4.0, "output_data": {"verdict": "accept"},
                       "usage": {**USAGE, "cost_usd": 0.0123, "input_tokens": 100, "output_tokens": 10}},
            "impl": {"duration_seconds": 60.0, "usage": None,
                     "output_data": {"success": True, "session": {"model": "claude-opus-5", "run_cost_usd": 3.211,
                                                                  "total_cost_usd": 17.327}}},
            "old": {"duration_seconds": 1.0,
                    "output_data": {"nested": {"cost_usd": 0.5}}},
            "plain": {"duration_seconds": 0.5, "output_data": {"ok": True}},
        },
    }))
    monkeypatch.setattr(_helpers, "PATHS", SimpleNamespace(mode_runs_dir=tmp_path, workspace_root=tmp_path))

    out = mcp_server.tool_run_cost({"run_id": run_id})
    by_id = {n["node_id"]: n for n in out["nodes"]}
    assert by_id["review"]["cost_usd"] == pytest.approx(0.0123) and by_id["review"]["cost_source"] == "usage"
    assert by_id["impl"]["cost_usd"] == pytest.approx(3.211) and by_id["impl"]["cost_source"] == "session"
    assert by_id["old"]["cost_usd"] == pytest.approx(0.5) and by_id["old"]["cost_source"] == "scan"
    assert by_id["plain"]["cost_usd"] == 0.0
    assert out["cost_usd"] == pytest.approx(0.0123 + 3.211 + 0.5)
    assert out["input_tokens"] == 100 and out["output_tokens"] == 10 and out["nodes_metered"] == 1
    assert out["wall_time_seconds"] == pytest.approx(65.5)
    assert out["graph_sha256"] == "ab" * 32 and out["schema_version"] == 2


def test_run_cost_is_zero_not_an_error_on_a_schema_1_record(tmp_path, monkeypatch):
    from orchestrator import mcp_server
    from orchestrator.mcp_tools import _helpers

    run_id = "graph-20260830T134547487561Z-p3051319"
    (tmp_path / run_id).mkdir()
    (tmp_path / run_id / "state.json").write_text(json.dumps({
        "schema_version": 1, "run_id": run_id, "project_name": "p", "status": "complete",
        "outputs": {"probe": {"duration_seconds": 2.0, "output_data": {"ok": True}}},
    }))
    monkeypatch.setattr(_helpers, "PATHS", SimpleNamespace(mode_runs_dir=tmp_path, workspace_root=tmp_path))
    out = mcp_server.tool_run_cost({"run_id": run_id})
    assert out["cost_usd"] == 0.0 and out["nodes_metered"] == 0 and out["graph_sha256"] is None


# ── the shipped measurement graphs return numbers ────────────────────────


@pytest.mark.parametrize("name,prefix,key", [
    ("llm-stack-state", "state_", 'result["record"]'),
    ("llm-stack-bakeoff", "bench_", 'result["metrics"]'),
    ("llm-stack-small-bakeoff", "bench_", 'result["metrics"]'),
])
def test_measurement_graph_nodes_return_structured_records(name, prefix, key):
    """Item 4 (2026-09-01): every ``state_*`` / ``bench_*`` node hands the
    runtime a record or a metrics dict, not only a truncated report string."""
    from orchestrator.paths import PATHS
    raw = json.loads((PATHS.projects_dir / f"{name}.graph.json").read_text(encoding="utf-8"))
    nodes = [n for n in raw["nodes"] if n["id"].startswith(prefix)]
    assert nodes, f"{name}: no {prefix}* nodes"
    for node in nodes:
        code = node["config"]["code"]
        assert key in code, f"{name}:{node['id']} does not set {key}"
        compile(code, f"{name}:{node['id']}", "exec")


def test_bench_report_parser_turns_lines_into_metrics():
    """The parser embedded in every bench node, run on a report in bench.py's
    exact print format (including the n/a and None cases it must skip)."""
    from orchestrator.paths import PATHS
    raw = json.loads((PATHS.projects_dir / "llm-stack-bakeoff.graph.json").read_text(encoding="utf-8"))
    code = next(n for n in raw["nodes"] if n["id"] == "bench_qwen")["config"]["code"]
    parser = code[code.index("# The numbers, not just the text"):]
    report = (
        "short   : ttft=0.31s total=0.40s tokens=8 -> 'ok'\n"
        "code    : ttft=1.20s total=9.8s tokens=1005 decode=184.5 tok/s prompt=812\n"
        "  first 300 chars: def parse_door_size(...)\n"
        "long    : prompt=5210 ttft=n/a s (prefill≈4300 tok/s) decode=None tok/s\n"
        "cached  : second turn ttft=0.09s (prefix cache)\n"
        "tools   : OK -> [{}]\n"
        "anthropic: FAIL -> ''\n"
    )
    ns: dict = {"result": {"report": report}}
    exec(parser, ns)  # noqa: S102 — the graph's own node code, under test
    m = ns["result"]["metrics"]
    assert m["code_decode"] == 184.5 and m["code_prompt"] == 812 and m["code_tokens"] == 1005
    assert m["long_prefill_tok_s"] == 4300 and "long_ttft" not in m and "long_decode" not in m
    assert m["cached_ttft"] == 0.09 and m["tools_ok"] is True and m["anthropic_ok"] is False
