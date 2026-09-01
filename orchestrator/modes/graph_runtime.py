"""GraphRuntime — walks a ProjectGraph in topological order.

PO-4a: simple-chain execution (Scanner → Reviewer).
PO-4b: Router fan-out via when_target edges.
PO-4c: fan-in (multiple scanners → one reviewer) — implicit in
_gather_inputs_for, validated by tests.
PO-4d: systemd Path= triggers (separate installer).
PO-4e: CLI entrypoint (separate module)."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import inspect
import time
from collections import defaultdict
from dataclasses import asdict, dataclass, field, is_dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from orchestrator.agents import resolve
from orchestrator.agents import _REGISTRY
from orchestrator.agents.budget_eval import (
    evaluate_after,
    evaluate_before,
    load_enforcers_for_project,
)
from orchestrator.agents.protocols import BudgetExceededError, ExecutionContext
from orchestrator.agents.protocols import ForEachBatch, ForEachItem, ForEachItemResult, ForEachResultBatch
from orchestrator.graph_schema import VALID_EDGE_MERGE_POLICIES
from orchestrator.agents import declared_output_keys
from orchestrator.graph_schema import Edge, Node, ProjectGraph, TriggerSpec, graph_to_dict
from orchestrator.graph_schema import effective_config, substitute_tokens
from orchestrator.hooks import HookEvent, fire
from orchestrator.paths import PATHS

logger = logging.getLogger(__name__)

# 2 (2026-09-01): every node record carries ``usage`` (tokens, model, cost —
# null when the node metered nothing) and the run header carries
# ``graph_sha256`` and ``defaults``, so two runs can be told apart by the
# graph that produced them. Additive: a schema-1 reader sees extra keys.
GRAPH_RUN_STATE_SCHEMA_VERSION = 2

_REPO_ROOT = PATHS.workspace_root
_MODE_RUNS_DIR = PATHS.mode_runs_dir


# ── helpers for per-role _invoke branches ──────────────────────────


# Template tokens that any node's config can use to pull values from an
# upstream wo_picker (or any upstream whose output dict contains the
# named key). Substitution is plain substring replace, so suffixed forms
# like ``${slice_id}__3090`` resolve to ``<picked-slice-id>__3090``.
_CONFIG_TEMPLATE_KEYS: tuple[str, ...] = ("slice_id", "task_md_path", "repo_path")


def _collect_template_values(inputs: dict) -> dict[str, str]:
    """Walk upstream NodeOutputs and pull the first string value seen for
    each key an upstream declares it emits.

    ERG-1 S2: the key set is derived per upstream node from its plugin's
    ``output_schema()``, rather than being the fixed triple
    ``_CONFIG_TEMPLATE_KEYS``. That constant remains the fallback for any
    plugin that declares nothing, so plugins migrate one at a time and a
    graph of undeclared plugins behaves exactly as before — the same
    coexistence rule ``normalize_enforcers`` uses for budgets.

    This is what makes connecting two nodes fill the downstream one: the
    vocabulary comes from the upstream plugin instead of from a list
    someone had to think of in advance.
    """
    found: dict[str, str] = {}
    for up in inputs.values():
        payload = getattr(up, "output", None)
        if not isinstance(payload, dict):
            continue
        declared = declared_output_keys(
            getattr(up, "role", ""), getattr(up, "kind", "")
        )
        for key in (declared or _CONFIG_TEMPLATE_KEYS):
            if key in found:
                continue
            val = payload.get(key)
            if isinstance(val, str) and val:
                found[key] = val
    return found


def _substitute_config_templates(config: Any, values: dict[str, str]) -> Any:
    """Dataflow-phase token substitution.

    ERG-1 S1: the implementation now lives in ``graph_schema.substitute_tokens``
    so the graph-load phase (``${workspace}`` in ``effective_config``) and this
    execute phase share one set of semantics — in particular the rule that an
    unknown token survives untouched, which is what lets the two phases run in
    sequence without either eating the other's tokens.
    """
    return substitute_tokens(config, values)


def _read_text_safe(path: Path, limit_bytes: int = 100_000) -> str:
    """Read a text file; empty string if missing or unreadable."""
    try:
        return path.read_text(encoding="utf-8", errors="replace")[:limit_bytes]
    except OSError:
        return ""


def _recent_git_subjects(count: int) -> list[tuple[str, str]]:
    """Return the last ``count`` commits as [(sha, subject), ...].

    Empty list on git failure — callers treat git as best-effort
    context, not a hard requirement.
    """
    import subprocess
    try:
        proc = subprocess.run(
            ["git", "log", f"-{max(1, count)}", "--format=%H%x09%s"],
            cwd=_REPO_ROOT, capture_output=True, text=True,
            timeout=5, check=False,
        )
        if proc.returncode != 0:
            return []
        out: list[tuple[str, str]] = []
        for line in proc.stdout.splitlines():
            if "\t" not in line:
                continue
            sha, subj = line.split("\t", 1)
            out.append((sha.strip(), subj.strip()))
        return out
    except (OSError, subprocess.SubprocessError):
        return []


def _journalctl_tail(unit: str, lines: int) -> list[str]:
    """Return the last ``lines`` lines from journalctl --user -u <unit>."""
    import subprocess
    try:
        proc = subprocess.run(
            ["journalctl", "--user", "-u", unit, "-n", str(lines), "--no-pager"],
            capture_output=True, text=True, timeout=5, check=False,
        )
        if proc.returncode != 0:
            return []
        return [ln for ln in proc.stdout.splitlines() if ln.strip()]
    except (OSError, subprocess.SubprocessError):
        return []


def _beacon_field(beacon_path: Path, field_name: str) -> str:
    """Extract a '- field: value' line from the beacon markdown.

    Matches '- field: `value`' or '- field: value' at any indentation.
    Returns empty string when the beacon doesn't exist or the field
    isn't present — HaltDetectors handle empty state without crashing.
    """
    import re
    text = _read_text_safe(beacon_path, limit_bytes=50_000)
    if not text:
        return ""
    pattern = re.compile(
        rf"^\s*-\s*{re.escape(field_name)}\s*:\s*`?([^`\n]*?)`?\s*$",
        re.MULTILINE,
    )
    m = pattern.search(text)
    return m.group(1).strip() if m else ""


def _estimate_cost(node: Node) -> float:
    """Pre-execution cost estimate for a node.

    PO-6b.2 keeps the estimator dumb: reads
    ``node.config['estimated_cost_usd']`` (default 0.0). A plugin
    author who wants a paid node to be gated declares the cost
    up-front in the graph JSON. Real-time estimation (e.g. token
    count × provider rate) is a follow-up slice.
    """
    try:
        return float(node.config.get("estimated_cost_usd", 0.0))
    except (TypeError, ValueError):
        return 0.0


def _actual_cost(output: Any) -> float:
    """Post-execution cost observed from a plugin's return value.

    Two shapes, because two things report cost. A plugin that meters itself
    exposes ``cost_usd``; an agent node reports what its vendor charged in
    ``session["run_cost_usd"]`` — which exists because ERG-1 S6 started
    reading ``--output-format json``.

    That second source is what makes a cap in dollars possible at all. Before
    it, the only honest enforcement was by dispatch count, which is why
    ``claude_counter`` counts."""
    if output is None:
        return 0.0
    session = getattr(output, "session", None)
    if isinstance(session, dict):
        try:
            recorded = float(session.get("run_cost_usd") or 0.0)
        except (TypeError, ValueError):
            recorded = 0.0
        if recorded > 0:
            return recorded
    usage = _extract_usage(output)
    if usage:
        try:
            recorded = float(usage.get("cost_usd") or 0.0)
        except (TypeError, ValueError):
            recorded = 0.0
        if recorded > 0:
            return recorded
    try:
        return float(getattr(output, "cost_usd", 0.0))
    except (TypeError, ValueError):
        return 0.0


_USAGE_KEYS: tuple[str, ...] = (
    "model", "provider", "input_tokens", "output_tokens", "finish_reason",
    "cost_usd", "source",
)


def _normalize_usage(raw: dict) -> dict:
    """Every usage record has the seven core keys; extras ride along."""
    out: dict[str, Any] = {key: None for key in _USAGE_KEYS}
    out.update({str(k): v for k, v in raw.items()})
    for key in ("input_tokens", "output_tokens"):
        try:
            out[key] = int(out[key]) if out[key] is not None else None
        except (TypeError, ValueError):
            out[key] = None
    try:
        out["cost_usd"] = float(out["cost_usd"]) if out["cost_usd"] is not None else None
    except (TypeError, ValueError):
        out["cost_usd"] = None
    if out["finish_reason"] is None:
        out["finish_reason"] = ""
    return out


def _extract_usage(output: Any) -> dict | None:
    """The metered record a plugin's return value carries, or None.

    Precedence, most explicit first:

    1. a ``usage`` dataclass field (``Verdict``, ``ImplementerResult``,
       ``FindingsReport``) or a ``usage`` key on a dict — at the top level or
       under ``result``, which is where ``python_script`` puts its script's
       dict, so a graph-authored node can record by setting
       ``result["usage"]``;
    2. an agent node's ``session`` (model, ``context_tokens``,
       ``run_cost_usd``) — what ``claude_cli`` already reports;
    3. a bare ``cost_usd`` attribute, the pre-2026-09-01 convention.

    Nothing found means ``None``. No estimate is invented here: a record with
    ``source`` other than what the plugin said would be a second opinion
    dressed as a measurement.
    """
    if output is None:
        return None
    usage = getattr(output, "usage", None)
    if isinstance(usage, dict) and usage:
        return _normalize_usage(usage)
    if isinstance(output, dict):
        for d in (output, output.get("result")):
            if isinstance(d, dict) and isinstance(d.get("usage"), dict) and d["usage"]:
                return _normalize_usage(d["usage"])
    session = getattr(output, "session", None)
    if isinstance(session, dict) and session:
        return _normalize_usage({
            "model": session.get("model"),
            "provider": "cli",
            "input_tokens": session.get("context_tokens"),
            "output_tokens": None,
            "finish_reason": "",
            "cost_usd": session.get("run_cost_usd"),
            "source": "cli",
        })
    cost = getattr(output, "cost_usd", None)
    if isinstance(cost, (int, float)) and not isinstance(cost, bool):
        return _normalize_usage({"cost_usd": cost, "source": "cli"})
    return None


def _aggregate_usage(batch: Any) -> dict | None:
    """Fold per-item usage of a foreach batch into one record.

    Tokens and cost are summed over the items that reported them; ``items``
    says how many did, ``items_total`` how many ran, so a partial record is
    visibly partial. ``None`` when no item metered anything.
    """
    results = getattr(batch, "results", None) or []
    records = [u for u in (_extract_usage(getattr(r, "output", None)) for r in results) if u]
    if not records:
        return None
    def _sum(key: str) -> float | int | None:
        values = [u[key] for u in records if isinstance(u.get(key), (int, float))]
        return sum(values) if values else None
    models = sorted({str(u["model"]) for u in records if u.get("model")})
    providers = sorted({str(u["provider"]) for u in records if u.get("provider")})
    return _normalize_usage({
        "model": ",".join(models) if models else None,
        "provider": ",".join(providers) if providers else None,
        "input_tokens": _sum("input_tokens"),
        "output_tokens": _sum("output_tokens"),
        "finish_reason": "",
        "cost_usd": _sum("cost_usd"),
        "source": "aggregate",
        "items": len(records),
        "items_total": len(results),
    })


def graph_fingerprint(graph: ProjectGraph) -> str:
    """sha256 of what *runs*: every node's id/role/kind/config, every edge,
    the project defaults and the budget. Canvas positions, colours and
    annotations are left out — dragging a node or adding a sticky note does
    not make it a different graph, and two runs that differ only there must
    still compare (pre-commit audit, 2026-09-01)."""
    d = graph_to_dict(graph)
    canonical = json.dumps({
        "nodes": [{k: n.get(k) for k in ("id", "role", "kind", "config")} for n in d.get("nodes", [])],
        "edges": d.get("edges", []),
        "defaults": (d.get("project") or {}).get("defaults", {}),
        "budget": d.get("budget", {}),
    }, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


_SEVERITY_ORDER: dict[str, int] = {
    "blocker": 4,
    "high": 3,
    "medium": 2,
    "low": 1,
    "nit": 0,
}

_EDGE_TRANSFORM_MIN_SEVERITY: dict[str, int] = {
    "blocker_only": _SEVERITY_ORDER["blocker"],
    "high_or_above": _SEVERITY_ORDER["high"],
    "medium_or_above": _SEVERITY_ORDER["medium"],
}


def _resolve_with_node_config(node: Node) -> Any:
    """Instantiate a plugin with config keys its constructor accepts.

    Graph node config also carries runtime-only fields such as
    ``write_policy`` and ``task_md_path``. Passing those blindly into plugin
    constructors breaks otherwise-valid graphs, so we filter against the
    registered class's ``__init__`` signature unless it accepts ``**kwargs``.
    """
    key = (node.role, node.kind)
    cls = _REGISTRY.get(key)
    if cls is None:
        return resolve(node.role, node.kind)

    signature = inspect.signature(cls)
    parameters = signature.parameters
    accepts_kwargs = any(
        param.kind is inspect.Parameter.VAR_KEYWORD
        for param in parameters.values()
    )
    if accepts_kwargs:
        return resolve(node.role, node.kind, **node.config)

    accepted = {
        name for name, param in parameters.items()
        if name != "self"
        and param.kind in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        )
    }
    kwargs = {
        key: value for key, value in node.config.items()
        if key in accepted
    }
    return resolve(node.role, node.kind, **kwargs)


def _report_max_severity(report: Any) -> int:
    findings = getattr(report, "findings", None)
    if not findings:
        return -1
    level = -1
    for f in findings:
        sev = getattr(f, "severity", "")
        level = max(level, _SEVERITY_ORDER.get(str(sev), -1))
    return level


def _scan_target_from_inputs(inputs: dict[str, NodeOutput]) -> Any | None:
    """Return the first upstream output that looks like a scan target."""
    for upstream in inputs.values():
        output = upstream.output
        if output is None:
            continue
        if hasattr(output, "scan_mode") and hasattr(output, "scan_path"):
            return output
    return None


@dataclass
class NodeOutput:
    """One node's execution result."""

    node_id: str
    role: str
    kind: str
    output: Any = None
    error: str | None = None
    duration_seconds: float = 0.0
    # ``started_at`` is persisted BEFORE the plugin is invoked, so state.json
    # names the node that is executing right now; ``finished_at`` when it
    # returns. Until 2026-08-28 nothing was written between the two, so no
    # reader could ever see a node in flight — the dashboard's "running"
    # colour was unreachable and a killed run left no trace of where it died.
    started_at: str | None = None
    finished_at: str | None = None
    # What the node spent, in the shape ``Verdict.usage`` documents: model,
    # provider, input/output tokens, finish_reason, cost_usd, source. Copied
    # from the plugin's return value by ``_extract_usage``; ``None`` when the
    # node reported nothing — never a guess. Until 2026-09-01 the only
    # per-node measurement persisted was ``duration_seconds``; cli_review's
    # cost was computed and lost, and run_cost summed $0.00.
    usage: dict | None = None


@dataclass
class GraphRun:
    """A single end-to-end execution of a ProjectGraph."""

    run_id: str
    project_name: str
    trigger_event: str
    trigger_path: str | None = None
    started_at: str = ""
    finished_at: str | None = None
    outputs: dict[str, NodeOutput] = field(default_factory=dict)
    status: str = "running"
    # Which graph ran: sha256 of the canonical graph JSON at load, plus the
    # project defaults in force. Two runs of one project are comparable only
    # if these match; before 2026-09-01 a regression and an edit looked alike.
    graph_sha256: str = ""
    defaults: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        """JSON-serializable snapshot for state.json persistence."""
        outputs: dict[str, dict[str, Any]] = {}
        for node_id, node_out in self.outputs.items():
            payload = _serialize_output_payload(node_out.output)
            outputs[node_id] = {
                "node_id": node_out.node_id,
                "role": node_out.role,
                "kind": node_out.kind,
                "output": payload["repr"],
                "output_type": payload["type"],
                "output_data": payload["data"],
                "error": node_out.error,
                "duration_seconds": node_out.duration_seconds,
                "started_at": node_out.started_at,
                "finished_at": node_out.finished_at,
                "usage": _json_friendly(node_out.usage) if node_out.usage else None,
            }
        return {
            "schema_version": GRAPH_RUN_STATE_SCHEMA_VERSION,
            "run_id": self.run_id,
            "project_name": self.project_name,
            "graph_sha256": self.graph_sha256,
            "defaults": _json_friendly(self.defaults),
            "trigger_event": self.trigger_event,
            "trigger_path": self.trigger_path,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "outputs": outputs,
            "status": self.status,
        }


def _json_friendly(value: Any) -> Any:
    """Best-effort conversion to JSON-friendly values."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if is_dataclass(value) and not isinstance(value, type):
        return _json_friendly(asdict(value))
    if isinstance(value, dict):
        return {str(k): _json_friendly(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_friendly(v) for v in value]
    return repr(value)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _serialize_output_payload(output: Any) -> dict[str, Any]:
    """Preserve both readable and structured output forms."""
    if output is None:
        return {"type": None, "repr": None, "data": None}
    return {
        "type": type(output).__name__,
        "repr": repr(output),
        "data": _json_friendly(output),
    }


def _output_declines(output: Any) -> str | None:
    """The reason an output says "nothing to hand on", or None.

    A dict with ``skipped`` true — at the top level (``work_order_picker``)
    or under ``result`` (``python_script`` wraps its script's dict).
    """
    if not isinstance(output, dict):
        return None
    for d in (output, output.get("result")):
        if isinstance(d, dict) and d.get("skipped") is True:
            return str(d.get("reason") or "nothing to do")
    return None


def _output_declares_failure(output: Any) -> bool:
    """Did this node's own return value say it failed?

    Only unambiguous signals count. ``success`` is a boolean that means
    exactly one thing on ImplementerResult, and ``ok`` is the convention
    the primitives already use. Anything else is left alone rather than
    guessed at.
    """
    success = getattr(output, "success", None)
    if success is False:
        return True
    if isinstance(output, dict) and output.get("ok") is False:
        return True
    return False


def _failure_message(output: Any) -> str:
    """The most specific text a failed output can offer about itself."""
    error = getattr(output, "error", None)
    if isinstance(error, str) and error.strip():
        return error
    if isinstance(output, dict):
        for key in ("error", "reason"):
            value = output.get(key)
            if isinstance(value, str) and value.strip():
                return value
    return repr(output)


def _topological_order(graph: ProjectGraph) -> list[Node]:
    """Return nodes in dependency order via Kahn's algorithm.
    Raises RuntimeError if a cycle is found."""
    nodes_by_id = {n.id: n for n in graph.nodes}
    in_degree = {n.id: 0 for n in graph.nodes}
    adj: dict[str, list[str]] = defaultdict(list)
    for e in graph.edges:
        adj[e.from_id].append(e.to_id)
        in_degree[e.to_id] = in_degree.get(e.to_id, 0) + 1
    queue = [nid for nid, d in in_degree.items() if d == 0]
    ordered_ids: list[str] = []
    while queue:
        u = queue.pop(0)
        ordered_ids.append(u)
        for v in adj[u]:
            in_degree[v] -= 1
            if in_degree[v] == 0:
                queue.append(v)
    if len(ordered_ids) != len(graph.nodes):
        raise RuntimeError("graph contains a cycle")
    return [nodes_by_id[nid] for nid in ordered_ids]


class GraphRuntime:
    """Executes a ProjectGraph end-to-end. PO-4a: Scanner → Reviewer
    linear chains only. Fan-out / fan-in / Router nodes in later slices."""

    def __init__(
        self,
        graph: ProjectGraph,
        trigger: TriggerSpec | None = None,
        mode_runs_dir: Path | None = None,
    ) -> None:
        self.graph = graph
        self.trigger = trigger or TriggerSpec(event="manual")
        self.mode_runs_dir = mode_runs_dir or _MODE_RUNS_DIR
        self.run_id = self._make_run_id()
        self.run_dir = self.mode_runs_dir / self.run_id

        # PO-R3: Create ExecutionContext for external-repo support.
        # target_repo comes from trigger metadata (e.g. dashboard launch,
        # external API call). orchestrator_workspace is always PATHS.workspace_root.
        self._trigger_meta = self._normalize_trigger_metadata(self.trigger.metadata)
        repo_path = self._trigger_meta.get("repo_path")
        target_repo = Path(repo_path) if isinstance(repo_path, str) else None
        self.execution_context = ExecutionContext(
            target_repo=target_repo,
            orchestrator_workspace=PATHS.workspace_root,
        )
        self._current_foreach_item: ForEachItem | None = None

        self.run = GraphRun(
            run_id=self.run_id,
            project_name=graph.project.name,
            trigger_event=self.trigger.event,
            trigger_path=self.trigger.path,
            started_at=datetime.now(timezone.utc).isoformat(),
            graph_sha256=graph_fingerprint(graph),
            defaults=dict(graph.project.defaults or {}),
        )
        # PO-6b.2: resolve the project's budget enforcers once per run.
        # Cached on the instance so every node execution reuses the
        # same set; load_enforcers_for_project logs + skips any kind
        # that isn't registered, so a missing enforcer plugin doesn't
        # abort the run.
        self._enforcers = load_enforcers_for_project(graph)

    def _control_path(self) -> Path:
        return self.run_dir / "control.json"

    def _read_control(self) -> dict[str, Any]:
        path = self._control_path()
        if not path.exists():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("run %s: control read failed: %s", self.run_id, exc)
            return {}
        return data if isinstance(data, dict) else {}

    def _wait_if_paused(self) -> None:
        """Honor MCP pause requests between nodes.

        The runtime deliberately pauses only between nodes. Plugin execution is
        synchronous today, so mid-plugin suspension would be unsafe.
        """
        while True:
            control = self._read_control()
            if not control.get("pause"):
                if self.run.status == "paused":
                    self.run.status = "running"
                    self._persist()
                return
            if self.run.status != "paused":
                self.run.status = "paused"
                self._persist()
            time.sleep(0.5)

    def _node_cancelled(self, node_id: str) -> bool:
        control = self._read_control()
        cancel_nodes = control.get("cancel_nodes")
        return isinstance(cancel_nodes, list) and node_id in {str(item) for item in cancel_nodes}

    def _node_with_trigger_overrides(self, node: Node) -> Node:
        """Apply per-launch metadata overrides to selected node config.

        The saved graph remains unchanged. This lets MCP/dashboard launch a
        reusable graph against a specific scan target without editing project
        JSON first.
        """
        if node.role == "scanner" and node.kind == "scan_target":
            patch: dict[str, Any] = {}
            scan_mode = self._trigger_meta.get("scan_mode")
            scan_path = self._trigger_meta.get("scan_path")
            scan_label = self._trigger_meta.get("scan_label")
            if isinstance(scan_mode, str) and scan_mode.strip():
                patch["scan_mode"] = scan_mode.strip()
            if isinstance(scan_path, str) and scan_path.strip():
                patch["scan_path"] = scan_path.strip()
            if isinstance(scan_label, str) and scan_label.strip():
                patch["label"] = scan_label.strip()
            if patch:
                return replace(node, config={**node.config, **patch})
        return node

    def _normalize_trigger_metadata(self, metadata: Any) -> dict[str, Any]:
        """Best-effort metadata normalization for runtime safety.

        - `repo_path` must be a non-empty string/pathlike; invalid values are dropped.
        - `task_md` must be a string to be materialized as a task file.
        - other keys pass through unchanged.
        """
        raw = dict(metadata or {}) if isinstance(metadata, dict) else {}
        out: dict[str, Any] = {}
        for key, value in raw.items():
            if key == "repo_path":
                if isinstance(value, (str, os.PathLike)):
                    v = str(value).strip()
                    if v:
                        out[key] = v
                elif value is not None:
                    logger.warning(
                        "run %s: ignoring non-path repo_path metadata (%s)",
                        self.run_id,
                        type(value).__name__,
                    )
                continue
            if key == "task_md":
                if isinstance(value, str):
                    out[key] = value
                elif value is not None:
                    logger.warning(
                        "run %s: ignoring non-string task_md metadata (%s)",
                        self.run_id,
                        type(value).__name__,
                    )
                continue
            out[key] = value
        return out

    def _make_run_id(self) -> str:
        """Timestamped unique run id with microseconds + PID."""
        now = time.time()
        ts = time.strftime("%Y%m%dT%H%M%S", time.gmtime(now))
        micros = int((now - int(now)) * 1_000_000)
        return f"graph-{ts}{micros:06d}Z-p{os.getpid()}"

    def _get_default_task_path(self) -> Path:
        """PO-R3: Get default task path from project config or use standard default."""
        project_default = self.graph.project.beacon_config.get("default_task_path")
        if project_default:
            p = Path(project_default)
            return p if p.is_absolute() else _REPO_ROOT / p
        # Standard default in ai-queue/
        return _REPO_ROOT / "ai-queue" / "codex_to_claude" / "current_task.md"

    def _get_default_beacon_path(self) -> Path:
        """PO-R3: Get default beacon path from project config or use standard default."""
        project_default = self.graph.project.beacon_config.get("default_beacon_path")
        if project_default:
            p = Path(project_default)
            return p if p.is_absolute() else _REPO_ROOT / p
        # Standard default in ai-queue/
        return _REPO_ROOT / "ai-queue" / "orchestrator_status" / "handoff_status.md"

    def _get_required_handoff_mode(self) -> str:
        """Project-level required-handoff policy (default: hardfail)."""
        cfg = self.graph.project.handoff_config or {}
        mode = str(cfg.get("required_handoff_mode", "hardfail"))
        return mode if mode in {"hardfail", "warn"} else "hardfail"

    def _get_handoff_output_mode(self) -> str:
        """Project-level handoff output mode (default: both)."""
        cfg = self.graph.project.handoff_config or {}
        mode = str(cfg.get("output_mode", "both"))
        return mode if mode in {"write", "report", "both"} else "both"

    def _project_default_beacon_state(self) -> dict[str, Any]:
        """Project-level defaults that every node should see, not just those
        whose config schema happens to accept them.

        Only ``repo_path`` today, deliberately: it answers "which repository
        does this project act on", which is a property of the run rather than
        of any one node. Path tokens are resolved with the same
        ``${workspace}`` mapping ``effective_config`` uses, so a default of
        ``"${workspace}"`` arrives as a real path instead of the literal
        token — autoloop's default is exactly that.
        """
        defaults = self.graph.project.defaults or {}
        repo_path = defaults.get("repo_path")
        if not repo_path:
            return {}
        resolved = substitute_tokens(repo_path, {"workspace": str(_REPO_ROOT)})
        return {"repo_path": resolved} if resolved else {}

    def _write_policy_for_node(self, node: Node) -> dict[str, Any]:
        """Return a validated implementer write-policy config."""
        wp = node.config.get("write_policy", {})
        if not isinstance(wp, dict):
            raise ValueError(f"node {node.id!r}: write_policy must be an object")
        mode = str(wp.get("mode", "auto"))
        if mode not in {"auto", "disabled", "dry_run", "approval_required"}:
            raise ValueError(
                f"node {node.id!r}: write_policy.mode must be one of "
                "auto, disabled, dry_run, approval_required"
            )
        return wp

    def _write_policy_is_approved(self, node: Node, policy: dict[str, Any]) -> bool:
        """Approval can be saved on the node or supplied per launch."""
        if policy.get("approved") is True:
            return True
        if self._trigger_meta.get("write_policy_approved") is True:
            return True
        approvals = self._trigger_meta.get("write_policy_approvals")
        if not isinstance(approvals, list):
            approvals = self._trigger_meta.get("approved_write_nodes")
        if isinstance(approvals, list):
            return node.id in approvals or "*" in approvals
        return False

    def _guard_implementer_write_policy_before(self, node: Node) -> None:
        """Stop implementers before dispatch when the policy requires it."""
        if node.role != "implementer":
            return
        policy = self._write_policy_for_node(node)
        mode = str(policy.get("mode", "auto"))
        if mode == "disabled":
            raise RuntimeError(
                f"node {node.id!r}: write_policy disabled for implementer dispatch"
            )
        if mode == "approval_required" and not self._write_policy_is_approved(node, policy):
            raise RuntimeError(
                f"node {node.id!r}: write_policy approval_required but no approval was provided"
            )

    def _resolve_implementer_allowed_roots(self, node: Node) -> list[Path]:
        """Resolve implementer write-policy allowed roots.

        Relative paths are resolved against the effective target repository
        (external repo if present, otherwise workspace root).
        """
        wp = self._write_policy_for_node(node)

        allowed = wp.get("allowed_paths", ["."])
        if not isinstance(allowed, list) or not allowed:
            raise ValueError(
                f"node {node.id!r}: write_policy.allowed_paths must be a non-empty list"
            )

        base = self.execution_context.get_scan_base().resolve()
        roots: list[Path] = []
        for item in allowed:
            p = Path(str(item))
            roots.append((p if p.is_absolute() else base / p).resolve())
        return roots

    def _enforce_implementer_write_policy(self, node: Node, output: Any) -> None:
        """Enforce editable write policy for implementer outputs.

        Defaults: mode=auto, allowed_paths=['.'].
        """
        if node.role != "implementer":
            return
        wp = self._write_policy_for_node(node)

        mode = str(wp.get("mode", "auto"))
        touched = list(getattr(output, "files_touched", []) or [])
        commit_sha = getattr(output, "commit_sha", None)
        if mode == "dry_run" and (touched or commit_sha):
            details: list[str] = []
            if commit_sha:
                details.append(f"commit_sha={commit_sha}")
            if touched:
                details.append(
                    "files_touched=" + ",".join(str(path) for path in touched),
                )
            raise RuntimeError(
                f"node {node.id!r}: write_policy dry_run forbids commits or file writes"
                + (": " + "; ".join(details) if details else "")
            )
        if not touched:
            return

        allowed_roots = self._resolve_implementer_allowed_roots(node)
        base = self.execution_context.get_scan_base().resolve()
        violations: list[str] = []
        for p in touched:
            pp = p if isinstance(p, Path) else Path(str(p))
            candidate = (pp if pp.is_absolute() else base / pp).resolve()
            in_allowed = False
            for root in allowed_roots:
                try:
                    candidate.relative_to(root)
                    in_allowed = True
                    break
                except ValueError:
                    continue
            if not in_allowed:
                violations.append(str(candidate))

        if violations:
            raise RuntimeError(
                f"node {node.id!r}: implementer touched paths outside write_policy.allowed_paths: "
                + ", ".join(violations)
            )

    def _mark_in_flight(self, node: Node, started_at: str) -> None:
        """Record ``node`` as executing and persist, BEFORE the plugin runs.

        The entry has no output and no error — only ``started_at``. It is
        overwritten by the real NodeOutput when the plugin returns; if the
        process dies first, it stays, which is the point: state.json then
        says where the run was when it died instead of nothing.
        """
        self.run.outputs[node.id] = NodeOutput(
            node_id=node.id, role=node.role, kind=node.kind,
            started_at=started_at,
        )
        self._persist()

    def _persist(self) -> None:
        """Write state.json. Best-effort — log on failure, don't raise."""
        try:
            self.run_dir.mkdir(parents=True, exist_ok=True)
            (self.run_dir / "state.json").write_text(
                json.dumps(self.run.to_dict(), indent=2, default=str),
                encoding="utf-8",
            )
        except OSError as exc:
            logger.warning(
                "run %s: state persist failed: %s", self.run_id, exc,
            )

    def execute(self) -> GraphRun:
        """Walk the graph in topological order; execute each node."""
        fire(HookEvent.BEFORE_RUN, graph=self.graph, trigger=self.trigger, run=self.run)
        self._persist()

        try:
            ordered = _topological_order(self.graph)
        except RuntimeError as exc:
            self.run.status = "failed"
            self.run.finished_at = datetime.now(timezone.utc).isoformat()
            self.run.outputs["__runtime__"] = NodeOutput(
                node_id="__runtime__",
                role="runtime",
                kind="graph_runtime",
                error=f"topological-sort failed: {exc}",
            )
            self._persist()
            fire(HookEvent.AFTER_RUN, graph=self.graph, trigger=self.trigger, run=self.run)
            return self.run

        for node in ordered:
            self._wait_if_paused()
            if self._node_cancelled(node.id):
                self.run.outputs[node.id] = NodeOutput(
                    node_id=node.id,
                    role=node.role,
                    kind=node.kind,
                    error="cancelled: requested before node started",
                )
                self._persist()
                continue
            if self._should_skip(node):
                self.run.outputs[node.id] = NodeOutput(
                    node_id=node.id, role=node.role, kind=node.kind,
                    error="skipped: no active incoming edge (router chose a different branch)",
                )
                self._persist()
                continue
            declined = self._declined_by_upstream(node)
            if declined:
                self.run.outputs[node.id] = NodeOutput(
                    node_id=node.id, role=node.role, kind=node.kind,
                    error=f"skipped: {declined}",
                )
                self._persist()
                continue
            if self._should_execute_foreach(node):
                self._execute_foreach(node)
            else:
                self._execute_one(node)

        self.run.status = self._final_status()
        self.run.finished_at = datetime.now(timezone.utc).isoformat()
        self._persist()
        fire(HookEvent.AFTER_RUN, graph=self.graph, trigger=self.trigger, run=self.run)
        return self.run

    def _node_failures_so_far(self) -> list[tuple[str, str]]:
        """Failures this run has already produced, as ``(node_id, message)``.

        A halt detector runs as a node inside the graph, so by the time it
        ticks, the nodes that failed have already recorded why. Passing
        those in is what lets a detector label the failure happening around
        it rather than only what the beacon said between runs.

        Both channels count, for the reason ``_final_status`` documents:
        ``NodeOutput.error`` carries exceptions, while a plugin failing the
        way it is designed to returns a value instead.
        """
        failures: list[tuple[str, str]] = []
        for node_id, out in self.run.outputs.items():
            if out.error and not out.error.startswith("skipped:"):
                failures.append((node_id, out.error))
                continue
            if _output_declares_failure(out.output):
                failures.append((node_id, _failure_message(out.output)))
        return failures

    def _final_status(self) -> str:
        """A run is failed when a node errored *or* declared failure.

        ``NodeOutput.error`` only carries exceptions. A plugin that fails
        the way it is designed to — an Implementer returning
        ``success=False`` because the agent committed nothing, a primitive
        returning ``{"ok": False}`` — returns a value rather than raising,
        so the run used to come back ``complete`` with no commit and no
        error anywhere. For an unattended loop that is the worst failure
        mode there is: walk away, come back to "complete", and nothing
        happened.

        Verdicts are deliberately *not* consulted. ``file_output`` returns
        ``Verdict(verdict="blocked")`` on its ordinary success path, so
        treating a blocked verdict as a failed run would fail every graph
        that writes a report. That looseness is worth fixing, but in the
        plugin, not by guessing here.
        """
        for out in self.run.outputs.values():
            if out.error and not out.error.startswith("skipped:"):
                return "failed"
            if _output_declares_failure(out.output):
                return "failed"
        return "complete"

    def _foreach_batches_for(self, node: Node) -> list[tuple[str, ForEachBatch]]:
        """Active upstream foreach batches for this node."""
        batches: list[tuple[str, ForEachBatch]] = []
        for upstream_id, out in self._gather_inputs_for(node).items():
            if isinstance(out.output, ForEachBatch):
                batches.append((upstream_id, out.output))
        return batches

    def _should_execute_foreach(self, node: Node) -> bool:
        """Fan out normal nodes that consume a ForEachBatch.

        Foreach source/collector primitives execute once. Any other node
        with an active ForEachBatch input is run once per item while the
        graph itself remains a normal DAG.
        """
        if node.role == "primitive":
            return False
        if node.config.get("foreach_disabled") is True:
            return False
        return bool(self._foreach_batches_for(node))

    def _execute_foreach(self, node: Node) -> None:
        """Execute ``node`` once per upstream ForEachItem and fan results in."""
        base_inputs = self._gather_inputs_for(node)
        batches = [
            (upstream_id, out.output)
            for upstream_id, out in base_inputs.items()
            if isinstance(out.output, ForEachBatch)
        ]
        if not batches:
            self._execute_one(node)
            return

        batch_source, batch = batches[0]
        error_mode = str(node.config.get("foreach_error_mode", "collect_errors"))
        if error_mode not in {"collect_errors", "fail_fast", "fail_run"}:
            error_mode = "collect_errors"

        t0 = time.monotonic()
        started_at = _utc_now_iso()
        self._mark_in_flight(node, started_at)
        results: list[ForEachItemResult] = []
        try:
            self._validate_required_inputs(node, base_inputs)
            fire(HookEvent.BEFORE_NODE_EXECUTE, node=node, inputs=base_inputs)
            estimated_cost = _estimate_cost(node)
            decision = evaluate_before(self._enforcers, node, estimated_cost)
            if not decision.allow:
                raise BudgetExceededError(
                    decision.reason,
                    fallback_kind=decision.fallback_kind,
                )
            self._guard_implementer_write_policy_before(node)
            plugin = _resolve_with_node_config(node)
            for item in batch.items:
                item_start = time.monotonic()
                self._current_foreach_item = item
                try:
                    output = self._invoke(plugin, node, base_inputs)
                    self._enforce_implementer_write_policy(node, output)
                    duration = time.monotonic() - item_start
                    evaluate_after(
                        self._enforcers, node, _actual_cost(output),
                        int(duration * 1000),
                    )
                    results.append(ForEachItemResult(
                        item=item,
                        output=output,
                        duration_seconds=duration,
                    ))
                except Exception as exc:
                    duration = time.monotonic() - item_start
                    logger.exception(
                        "node %s foreach item %s failed: %s",
                        node.id, item.index, exc,
                    )
                    results.append(ForEachItemResult(
                        item=item,
                        error=f"{type(exc).__name__}: {exc}",
                        duration_seconds=duration,
                    ))
                    if error_mode == "fail_fast":
                        break
                finally:
                    self._current_foreach_item = None

            batch_output = ForEachResultBatch(
                node_id=node.id,
                source_batch=batch_source,
                results=results,
                error_mode=error_mode,
                metadata={"input_items": len(batch.items)},
            )
            errors = batch_output.errors
            node_error = None
            if errors and error_mode in {"fail_fast", "fail_run"}:
                node_error = f"foreach failed for {len(errors)} item(s)"
            self.run.outputs[node.id] = NodeOutput(
                node_id=node.id,
                role=node.role,
                kind=node.kind,
                output=batch_output,
                error=node_error,
                duration_seconds=time.monotonic() - t0,
                started_at=started_at,
                finished_at=_utc_now_iso(),
                usage=_aggregate_usage(batch_output),
            )
            fire(HookEvent.AFTER_NODE_EXECUTE, node=node, output=batch_output)
        except Exception as exc:
            duration = time.monotonic() - t0
            logger.exception("node %s foreach failed: %s", node.id, exc)
            self.run.outputs[node.id] = NodeOutput(
                node_id=node.id, role=node.role, kind=node.kind,
                error=f"{type(exc).__name__}: {exc}",
                duration_seconds=duration,
                started_at=started_at,
                finished_at=_utc_now_iso(),
            )
            fire(HookEvent.ON_NODE_FAILURE, node=node, exception=exc)

        self._persist()

    def _execute_one(self, node: Node) -> None:
        """Resolve + invoke plugin; record output; fire per-node hooks.

        PO-6b.2 wiring: before resolving the plugin, run every configured
        budget enforcer's ``check_before_call``. If any denies, raise
        BudgetExceededError (caught by the generic except-block below and
        recorded as a node error). After a successful plugin run, invoke
        every enforcer's ``record_after_call`` with the observed latency
        so dispatch-count / spend state is updated."""
        original_node = node
        node = self._node_with_trigger_overrides(node)
        # ERG-1 S1: fold in project-level defaults and resolve path tokens
        # before anything reads this node's config. Path tokens resolve here
        # (graph-load semantics); dataflow tokens resolve in the pass below,
        # from upstream output. Keeping the phases apart is deliberate — see
        # graph_schema.substitute_tokens.
        resolved_config = effective_config(
            node, self.graph, tokens={"workspace": str(_REPO_ROOT)}
        )
        if resolved_config != node.config:
            node = replace(node, config=resolved_config)
        inputs = self._gather_inputs_for(original_node)
        # Apply ${slice_id} / ${task_md_path} / ${repo_path} template
        # substitution from upstream wo_picker output, so graphs don't
        # need to hardcode a per-slice literal in every node.
        template_values = _collect_template_values(inputs)
        if template_values:
            new_config = _substitute_config_templates(node.config, template_values)
            if new_config is not node.config:
                node = replace(node, config=new_config)
        t0 = time.monotonic()
        started_at = _utc_now_iso()
        self._mark_in_flight(node, started_at)
        try:
            self._validate_required_inputs(node, inputs)
            fire(HookEvent.BEFORE_NODE_EXECUTE, node=node, inputs=inputs)
            estimated_cost = _estimate_cost(node)
            decision = evaluate_before(self._enforcers, node, estimated_cost)
            if not decision.allow:
                raise BudgetExceededError(
                    decision.reason,
                    fallback_kind=decision.fallback_kind,
                )
            self._guard_implementer_write_policy_before(node)

            plugin = _resolve_with_node_config(node)
            output = self._invoke(plugin, node, inputs)
            self._enforce_implementer_write_policy(node, output)
            duration = time.monotonic() - t0

            # After-call accounting: enforcers record spend/dispatches.
            # Exceptions from any single enforcer are logged + swallowed
            # by evaluate_after so one broken bookkeeper can't abort the run.
            actual_cost = _actual_cost(output)
            latency_ms = int(duration * 1000)
            evaluate_after(self._enforcers, node, actual_cost, latency_ms)

            self.run.outputs[node.id] = NodeOutput(
                node_id=node.id, role=node.role, kind=node.kind,
                output=output, duration_seconds=duration,
                started_at=started_at, finished_at=_utc_now_iso(),
                usage=_extract_usage(output),
            )
            fire(HookEvent.AFTER_NODE_EXECUTE, node=node, output=output)
        except Exception as exc:
            duration = time.monotonic() - t0
            logger.exception("node %s failed: %s", node.id, exc)
            self.run.outputs[node.id] = NodeOutput(
                node_id=node.id, role=node.role, kind=node.kind,
                error=f"{type(exc).__name__}: {exc}",
                duration_seconds=duration,
                started_at=started_at, finished_at=_utc_now_iso(),
            )
            fire(HookEvent.ON_NODE_FAILURE, node=node, exception=exc)

        self._persist()

    def _gather_inputs_for(self, node: Node) -> dict:
        """Return upstream NodeOutputs keyed by upstream node id.

        Only edges that are currently *active* contribute (PO-4b). Fan-in
        works implicitly: a reviewer with N upstream scanners receives
        N entries in the dict (PO-4c is validated by the fan-in test)."""
        upstream_ids = {
            e.from_id for e in self.graph.edges
            if e.to_id == node.id and self._edge_is_active(e)
        }
        return {
            uid: self.run.outputs[uid]
            for uid in upstream_ids
            if uid in self.run.outputs
        }

    def _incoming_edges(self, node: Node) -> list[Edge]:
        """All active incoming edges for a node."""
        return [
            e for e in self.graph.edges
            if e.to_id == node.id and self._edge_is_active(e)
        ]

    def _declined_by_upstream(self, node: Node) -> str | None:
        """Why this node must not run: a REQUIRED upstream declined.

        An upstream that returns ``{"skipped": True, ...}`` — the picker on
        an empty queue — did its job and found nothing to hand on. That is
        not success: on 2026-08-27 the implementer ran behind it on no task
        and spent $1.14. It is not failure either: the workaround (a gate
        returning ``ok: False`` on a required edge) made 8 of 20 idle wakes
        ``failed`` runs with a medium halt signal for having nothing to do.
        It is a skip, and ``skipped:`` already means exactly that to
        ``_final_status`` and to the run monitor. The skip cascades down
        required edges, so a whole lane goes quiet behind one decline — and
        a node ALL of whose upstreams were skipped is skipped too, whether
        or not its edges are required.
        """
        for edge in self._incoming_edges(node):
            if not edge.required:
                continue
            out = self.run.outputs.get(edge.from_id)
            if out is None:
                continue
            if out.error is not None:
                if out.error.startswith("skipped: upstream "):
                    return f"upstream {edge.from_id} was skipped"
                continue
            reason = _output_declines(out.output)
            if reason is not None:
                return f"upstream {edge.from_id} declined: {reason}"
        # A node fed only by skipped nodes has nothing to work on, whatever
        # the edges' `required` flags say. Seen live on the first idle wake
        # after the decline rule (graph-20260829T030416): the lane went quiet
        # behind the pick, but audit_gate hangs off the reviewers on
        # data-only edges, ran with no verdicts, fail-closed to ok=False, and
        # the run was `failed` with a halt signal for an empty queue anyway.
        incoming = [e for e in self.graph.edges if e.to_id == node.id]
        if incoming:
            upstream = [self.run.outputs.get(e.from_id) for e in incoming]
            if all(o is not None and o.error is not None
                   and o.error.startswith("skipped:") for o in upstream):
                return "every upstream was skipped"
        return None

    def _validate_required_inputs(self, node: Node, inputs: dict) -> None:
        """Enforce required upstream handoff contracts for active edges."""
        required_edges = [e for e in self._incoming_edges(node) if e.required]
        if not required_edges:
            return
        missing: list[str] = []
        errored: list[str] = []
        failed: list[str] = []
        for edge in required_edges:
            out = inputs.get(edge.from_id)
            if out is None:
                missing.append(edge.from_id)
                continue
            if out.error:
                errored.append(edge.from_id)
            elif _output_declares_failure(out.output):
                # A node that returned ``{"ok": False}`` / ``success=False``
                # failed by its own account — the same definition
                # ``_final_status`` uses to mark the run failed. Until
                # 2026-08-27 only an exception counted here, so a gate that
                # *returned* its refusal (every python_script, every
                # implementer that made no commit) could not stop a required
                # edge: a red test suite pushed and opened a pull request.
                failed.append(edge.from_id)
        if missing or errored or failed:
            details: list[str] = []
            if missing:
                details.append("missing=" + ",".join(sorted(missing)))
            if errored:
                details.append("errored=" + ",".join(sorted(errored)))
            if failed:
                details.append("failed=" + ",".join(sorted(failed)))
            msg = (
                f"required upstream handoff not satisfied for node {node.id!r}: "
                + "; ".join(details)
            )
            if self._get_required_handoff_mode() == "warn":
                logger.warning(msg)
                return
            raise RuntimeError(msg)

    def _resolve_merge_policy(self, node: Node) -> str:
        """Resolve incoming edge merge policy with a safe default.

        If any active incoming edge sets merge_policy, all configured
        values must agree. Otherwise default to 'concat'.
        """
        configured = {
            e.merge_policy for e in self._incoming_edges(node)
            if e.merge_policy is not None
        }
        if not configured:
            return "concat"
        if len(configured) > 1:
            raise ValueError(
                f"node {node.id!r}: conflicting incoming merge_policy values: "
                f"{sorted(configured)}"
            )
        policy = next(iter(configured))
        if policy not in VALID_EDGE_MERGE_POLICIES:
            raise ValueError(
                f"node {node.id!r}: unsupported merge_policy {policy!r}"
            )
        return policy

    def _active_edge_from(self, upstream_id: str, node: Node) -> Edge | None:
        """Return the active incoming edge from ``upstream_id`` into ``node``."""
        for edge in self._incoming_edges(node):
            if edge.from_id == upstream_id:
                return edge
        return None

    def _apply_reviewer_transform(self, edge: Edge | None, report: Any) -> Any | None:
        """Apply edge transform hints for reviewer fan-in.

        Supported transforms:
        - None / "none": keep report unchanged
        - "findings_only": drop reports with zero findings
        - "blocker_only": keep only blocker findings; drop report if empty
        - "high_or_above": keep high/blocker findings; drop report if empty
        - "medium_or_above": keep medium/high/blocker findings; drop report if empty
        """
        transform = edge.transform if edge is not None else None
        if transform in (None, "none"):
            return report
        if transform == "findings_only":
            findings = getattr(report, "findings", None) or []
            return report if findings else None
        if transform in _EDGE_TRANSFORM_MIN_SEVERITY:
            findings = getattr(report, "findings", None) or []
            minimum = _EDGE_TRANSFORM_MIN_SEVERITY[transform]
            filtered = [
                finding for finding in findings
                if _SEVERITY_ORDER.get(str(getattr(finding, "severity", "")), -1) >= minimum
            ]
            return replace(report, findings=filtered) if filtered else None
        return report

    def _merge_scan_results(self, node: Node, reports: list[Any]) -> list[Any]:
        """Apply incoming-edge merge policy to reviewer scan reports."""
        policy = self._resolve_merge_policy(node)
        if policy == "concat":
            return reports
        if policy == "first_non_empty":
            for rep in reports:
                if getattr(rep, "findings", None):
                    return [rep]
            return reports[:1] if reports else []
        if policy == "highest_severity":
            if not reports:
                return []
            best = max(_report_max_severity(rep) for rep in reports)
            return [rep for rep in reports if _report_max_severity(rep) == best]
        return reports

    def _edge_is_active(self, edge: Edge) -> bool:
        """An edge is active when either (a) it has no ``when_target``
        guard, or (b) its upstream is a Router whose string output
        equals ``when_target``. Errored or skipped upstreams deactivate
        the guarded edge."""
        if edge.when_target is None:
            return True
        upstream = self.run.outputs.get(edge.from_id)
        if upstream is None or upstream.error is not None:
            return False
        return upstream.output == edge.when_target

    def _should_skip(self, node: Node) -> bool:
        """Skip a node when it has incoming edges AND none are active.
        Root nodes (no incoming edges) always execute.

        Mixed gated/ungated incoming edges: when at least one incoming
        edge has ``when_target`` set, that edge is treated as the
        activation gate; ungated edges become data-only carriers and
        do not, on their own, satisfy activation. This lets a router
        actually gate downstream lanes even when those lanes also
        receive a separate data feed (e.g. wo_picker → prompt_*).
        Pure-unconditional graphs and pure-router fan-outs are unchanged.
        """
        incoming = [e for e in self.graph.edges if e.to_id == node.id]
        if not incoming:
            return False
        gated = [e for e in incoming if e.when_target is not None]
        if gated:
            return not any(self._edge_is_active(e) for e in gated)
        return not any(self._edge_is_active(e) for e in incoming)

    def _invoke(self, plugin: Any, node: Node, inputs: dict) -> Any:
        """Dispatch to role-appropriate plugin method.

        All six invocable roles are handled here. Config keys named
        per-role are read from ``node.config``; sensible defaults let
        simple graphs run without per-node configuration.

        budget_enforcer is NOT invocable as a graph node — enforcers
        run as project-level guards before/after every node via
        evaluate_before / evaluate_after. A graph that lists a
        budget_enforcer node is a configuration mistake; raise
        explicitly rather than silently skip.
        """
        if node.role == "scanner":
            from orchestrator.agents.protocols import ScanScope
            upstream_target = _scan_target_from_inputs(inputs)
            foreach_item = self._current_foreach_item
            if foreach_item and foreach_item.scan_path:
                default_mode = foreach_item.scan_mode or "file"
                default_path = foreach_item.scan_path
            elif upstream_target:
                default_mode = str(
                    getattr(upstream_target, "scan_mode", "") or "",
                )
                default_path = getattr(upstream_target, "scan_path", None)
            else:
                default_mode = ""
                default_path = None

            scan_mode = str(
                node.config.get("scan_mode") or default_mode or "",
            ).strip().lower()
            scan_path = (
                node.config.get("scan_path")
                or node.config.get("scope_path")
                or default_path
            )
            if scan_path:
                scan_path_obj = Path(str(scan_path))
                if not scan_mode:
                    scan_mode = "file"
            else:
                scan_path_obj = self.execution_context.get_scan_base()
                scan_mode = scan_mode or "repo"

            if scan_mode == "file":
                scope = ScanScope(
                    files=[scan_path_obj],
                    execution_context=self.execution_context,
                )
            elif scan_mode in {"repo", "directory"}:
                scope = ScanScope(
                    directory=scan_path_obj,
                    execution_context=self.execution_context,
                )
            elif scan_mode == "glob":
                scope = ScanScope(
                    glob=str(scan_path),
                    execution_context=self.execution_context,
                )
            else:
                raise ValueError(
                    f"scanner node {node.id!r}: scan_mode must be one of "
                    "repo, directory, file, glob"
                )
            return plugin.scan(scope)

        if node.role in {"reviewer", "aggregator", "reporter"}:
            from orchestrator.agents.protocols import FindingsReport
            head_sha = node.config.get("head_sha", "HEAD")
            task_md_path = Path(node.config.get("task_md_path", "/dev/null"))
            # Reviewer.review() expects list[FindingsReport]. Other
            # upstream output types (e.g. ImplementerResult from an
            # implementer node on the same path) would crash the
            # reviewer's message-builder, so filter to FindingsReport
            # only.
            scan_results: list[FindingsReport] = []
            for upstream_id, upstream in inputs.items():
                if not isinstance(upstream.output, FindingsReport):
                    if isinstance(upstream.output, ForEachResultBatch):
                        edge = self._active_edge_from(upstream_id, node)
                        for item_result in upstream.output.successes:
                            report = item_result.output
                            if not isinstance(report, FindingsReport):
                                continue
                            transformed = self._apply_reviewer_transform(edge, report)
                            if isinstance(transformed, FindingsReport):
                                scan_results.append(transformed)
                    continue
                edge = self._active_edge_from(upstream_id, node)
                transformed = self._apply_reviewer_transform(edge, upstream.output)
                if isinstance(transformed, FindingsReport):
                    scan_results.append(transformed)
            scan_results = self._merge_scan_results(node, scan_results)
            review_with_inputs = getattr(plugin, "review_with_inputs", None)
            if callable(review_with_inputs):
                return review_with_inputs(
                    head_sha, task_md_path, scan_results, inputs,
                )
            return plugin.review(head_sha, task_md_path, scan_results)

        if node.role == "router":
            from orchestrator.agents.protocols import Task
            task = Task(
                task_md_path=Path(node.config.get("task_md_path", "/dev/null")),
                file_paths=list(node.config.get("file_paths", [])),
                tags=list(node.config.get("tags", [])),
                extra=dict(node.config.get("extra", {})),
            )
            available = sorted({
                e.when_target for e in self.graph.edges
                if e.from_id == node.id and e.when_target is not None
            })
            if not available:
                raise ValueError(
                    f"router node {node.id!r}: no outgoing edges carry a "
                    "when_target guard — nothing to route to",
                )
            return plugin.route(task, available, node.config)

        if node.role == "supervisor":
            beacon_path = Path(node.config.get(
                "beacon_path",
                "ai-queue/orchestrator_status/handoff_status.md",
            ))
            beacon_text = _read_text_safe(
                beacon_path if beacon_path.is_absolute()
                else _REPO_ROOT / beacon_path,
            )
            git_log_count = int(node.config.get("git_log_count", 20))
            git_log_subjects = _recent_git_subjects(git_log_count)
            journalctl_unit = node.config.get("journalctl_unit", "")
            journalctl_tail = (
                _journalctl_tail(journalctl_unit, 20)
                if journalctl_unit else []
            )
            now_utc = datetime.now(timezone.utc)
            return plugin.classify(
                beacon_text, git_log_subjects, journalctl_tail,
                now_utc, node.config,
            )

        if node.role == "implementer":
            # task_md_path: trigger.metadata['task_md'] (inline body from
            # the launch button — written to a tmp file) wins over
            # explicit config, which wins over trigger_path, which wins
            # over the project's default task path (PO-R3: from beacon_config).
            #
            # Path-vs-body disambiguation: ``task_md`` is overloaded — the
            # dashboard sends an inline body string; some callers (MCP
            # ``launch_project(task_md=<path>)``) send a file path. If the
            # value is short, single-line, absolute, and points at an
            # existing file, treat it as a path reference — read the file's
            # actual contents into the temp task.md and ALSO surface the
            # path for downstream nodes via beacon_state.task_md.
            #
            # An explicit ``task_md_path`` key in trigger_meta is honored
            # first (no heuristics) so callers can be unambiguous.
            trigger_meta = dict(self._trigger_meta)
            inline_task_md = trigger_meta.get("task_md")
            explicit_task_md_path = trigger_meta.get("task_md_path")
            inline_resolved_from_path: Path | None = None
            if not explicit_task_md_path and isinstance(inline_task_md, str):
                # Heuristic: looks like a path if no embedded newlines, is
                # absolute, and the file exists. Inline markdown bodies are
                # multi-line; file paths are not.
                candidate = inline_task_md.strip()
                if (
                    candidate
                    and "\n" not in candidate
                    and len(candidate) < 4096
                    and Path(candidate).is_absolute()
                    and Path(candidate).is_file()
                ):
                    inline_resolved_from_path = Path(candidate)
            if explicit_task_md_path:
                task_md_path = Path(explicit_task_md_path)
                if not task_md_path.is_absolute():
                    task_md_path = _REPO_ROOT / task_md_path
                inline_task_md = None
            elif inline_resolved_from_path is not None:
                task_md_path = inline_resolved_from_path
                inline_task_md = None
            elif inline_task_md:
                tmp_dir = self.run_dir
                tmp_dir.mkdir(parents=True, exist_ok=True)
                task_md_path = tmp_dir / "task.md"
                task_md_path.write_text(str(inline_task_md), encoding="utf-8")
            else:
                cfg_task = node.config.get("task_md_path")
                if cfg_task:
                    task_md_path = Path(cfg_task)
                elif self.trigger.event != "manual" and self.trigger.path:
                    # File-watch trigger — trigger.path IS the file that
                    # changed (e.g. handoff_status.md). Manual launches
                    # set trigger.path to a reason string ("dashboard-
                    # click", "socket-launch") which is NOT a path; for
                    # those, fall back to the watcher's default below
                    # so we don't try to open the reason as a file.
                    task_md_path = Path(self.trigger.path)
                else:
                    task_md_path = self._get_default_task_path()
                if not task_md_path.is_absolute():
                    task_md_path = _REPO_ROOT / task_md_path
                # Friendly short-circuit: if this is a manual launch,
                # no task_md was provided, and the default fallback
                # doesn't exist, fail fast with an actionable message
                # instead of letting the implementer surface a confusing
                # "task file not found" error.
                if (
                    self.trigger.event == "manual"
                    and not inline_task_md
                    and not cfg_task
                    and not task_md_path.exists()
                ):
                    raise RuntimeError(
                        "manual launch with no task — open the dashboard's "
                        "'Launch with task & repo' panel and fill in the "
                        "Task (markdown) field, OR set node.config."
                        f"task_md_path on {node.id!r} to a file that exists. "
                        f"(Looked at default {task_md_path} — not found.)"
                    )
            # beacon_state: surface trigger metadata so implementers can
            # opt into per-launch overrides (e.g. repo_path for working
            # against an external git tree). Per-node config still wins
            # over trigger metadata so a saved graph isn't overridden.
            beacon_state = {
                "trigger_event": self.trigger.event,
                "trigger_path":  self.trigger.path,
                "handoff_output_mode": self._get_handoff_output_mode(),
                "task_id": node.config.get("task_id") or task_md_path.stem,
                # Node identity, so a plugin can keep per-node state — its
                # own conversation, its own usage tally. Implementer.run()
                # takes no context parameter, and beacon_state is already
                # the channel the runtime composes for this purpose.
                "node_id": node.id,
                "project": self.graph.project.name,
                # Which repo this project targets. It lived only in
                # trigger.metadata, so a graph whose project.defaults named a
                # repo_path fed it to node *config* — which the picker reads —
                # but never to beacon_state, which is what an implementer
                # reads. The result was a false negative: the agent did the
                # work in the target repo and the node, still watching the
                # orchestrator's own HEAD, reported "no new commits".
                # Trigger metadata still wins, because a launch-time override
                # is meant to override.
                **self._project_default_beacon_state(),
                **{k: v for k, v in trigger_meta.items() if k != "task_md"},
                **dict(node.config.get("beacon_state", {})),
            }
            write_policy = self._write_policy_for_node(node)
            policy_mode = str(write_policy.get("mode", "auto"))
            beacon_state.update({
                "write_policy_mode": policy_mode,
                "write_policy_dry_run": policy_mode == "dry_run",
                "write_policy_approved": self._write_policy_is_approved(node, write_policy),
                "write_policy_allowed_paths": list(write_policy.get("allowed_paths", ["."])),
            })
            if self._current_foreach_item is not None:
                beacon_state["foreach_item"] = _json_friendly(
                    self._current_foreach_item,
                )
            # Prompt-template upstream injection: any upstream node of
            # kind "prompt_template" emits a string that becomes this
            # implementer's system prompt. Lets a fan-out (e.g. impl_3090
            # + impl_5060) tune each LLM with its own prompt without
            # forking the implementer plugin. Multiple upstreams are
            # rejected — that's ambiguous; configure exactly one per
            # implementer.
            prompt_overrides = [
                up for up in inputs.values()
                if getattr(up, "kind", "") == "prompt_template"
                and isinstance(getattr(up, "output", None), str)
            ]
            if len(prompt_overrides) > 1:
                raise ValueError(
                    f"implementer node {node.id!r} has {len(prompt_overrides)} "
                    "upstream prompt_template nodes; expected at most one. "
                    "Wire exactly one prompt_template per implementer."
                )
            if prompt_overrides:
                beacon_state["system_prompt"] = prompt_overrides[0].output
            return plugin.run(task_md_path, beacon_state)

        if node.role == "halt_detector":
            from orchestrator.agents.protocols import SystemState
            # Best-effort snapshot. Individual HaltDetectors that need
            # richer state can config-override the fields they read.
            beacon_path = Path(node.config.get(
                "beacon_path",
                str(self._get_default_beacon_path()),
            ))
            bp = beacon_path if beacon_path.is_absolute() else _REPO_ROOT / beacon_path
            state = SystemState(
                beacon_state=_beacon_field(bp, "state") or "",
                beacon_blocker=_beacon_field(bp, "blocker") or "",
                beacon_updated_at=datetime.now(timezone.utc),
                recent_commits=_recent_git_subjects(
                    int(node.config.get("git_log_count", 20)),
                ),
                active_processes=[],
                node_failures=self._node_failures_so_far(),
            )
            return plugin.tick(state)

        if node.role == "budget_enforcer":
            raise ValueError(
                f"node {node.id!r}: budget_enforcer plugins are not invocable as "
                "graph nodes — configure them under the project's budget.enforcers "
                "block, where they run as pre/post guards on every node."
            )

        if node.role == "primitive":
            run_method = getattr(plugin, "run", None)
            if not callable(run_method):
                raise ValueError(
                    f"primitive node {node.id!r}: plugin {node.kind!r} has no run() method"
                )
            return run_method(
                inputs=inputs,
                execution_context=self.execution_context,
                config=node.config,
            )

        raise NotImplementedError(
            f"GraphRuntime does not yet handle role {node.role!r}",
        )
