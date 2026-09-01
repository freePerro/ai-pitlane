"""PO-14 — dashboard visual run monitor.

Reads GraphRuntime's per-run state.json files from
``ai-queue/operations/mode_runs/<run_id>/state.json`` and serves
both a list view (brief) and a detail view (full outputs).

The dashboard exposes a lightweight Server-Sent Event snapshot route
for clients that prefer EventSource semantics. The built-in
``BaseHTTPRequestHandler`` server does not keep chunked connections
open indefinitely, so the route emits the current state plus a retry
hint; clients reconnect to receive updates.
"""
from __future__ import annotations

import json
import logging
import re

from orchestrator.paths import PATHS

logger = logging.getLogger(__name__)

_MODE_RUNS_DIR = PATHS.mode_runs_dir

# Matches GraphRuntime._make_run_id: f"graph-{ts}{micros:06d}Z-p{pid}"
_RUN_ID_RE = re.compile(r"^graph-\d{8}T\d{6}\d{6}Z-p\d+$")


def _json(status: int, payload: dict) -> tuple[int, dict, bytes]:
    body = json.dumps(payload).encode("utf-8")
    return status, {
        "Content-Type": "application/json; charset=utf-8",
        "Content-Length": str(len(body)),
    }, body


def list_runs(limit: int = 20) -> tuple[int, dict, bytes]:
    """GET /api/runs?limit=20 — brief view of recent runs, started_at desc."""
    if not _MODE_RUNS_DIR.exists():
        return _json(200, {"runs": []})

    rows = []
    try:
        for run_dir in _MODE_RUNS_DIR.iterdir():
            if not run_dir.is_dir():
                continue
            if not _RUN_ID_RE.match(run_dir.name):
                continue
            state_file = run_dir / "state.json"
            if not state_file.exists():
                continue
            try:
                data = json.loads(state_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            rows.append({
                k: data.get(k) for k in (
                    "run_id", "project_name", "status",
                    "started_at", "finished_at", "trigger_event",
                )
            })
        rows.sort(key=lambda r: r.get("started_at") or "", reverse=True)
        return _json(200, {"runs": rows[:limit]})
    except Exception as exc:
        logger.exception("list_runs failed")
        return _json(500, {"error": f"{type(exc).__name__}: {exc}"})


def get_run(run_id: str) -> tuple[int, dict, bytes]:
    """GET /api/runs/<run_id> — full state.json including per-node outputs."""
    if not _RUN_ID_RE.match(run_id):
        return _json(400, {"error": f"invalid run_id format: {run_id!r}"})

    state_file = _MODE_RUNS_DIR / run_id / "state.json"
    if not state_file.exists():
        return _json(404, {"error": f"run {run_id!r} not found"})

    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
        return _json(200, data)
    except json.JSONDecodeError as exc:
        return _json(500, {"error": f"state.json corrupt: {exc}"})
    except OSError as exc:
        return _json(500, {"error": f"state.json read failed: {exc}"})


def compare_runs(left_run_id: str, right_run_id: str) -> tuple[int, dict, bytes]:
    """GET /api/runs/compare?left=<id>&right=<id> — compact run diff."""
    left_status, _, left_body = get_run(left_run_id)
    if left_status != 200:
        return left_status, {"Content-Type": "application/json; charset=utf-8"}, left_body
    right_status, _, right_body = get_run(right_run_id)
    if right_status != 200:
        return right_status, {"Content-Type": "application/json; charset=utf-8"}, right_body

    left = json.loads(left_body.decode("utf-8"))
    right = json.loads(right_body.decode("utf-8"))
    left_outputs = left.get("outputs") or {}
    right_outputs = right.get("outputs") or {}
    # ``run_finished`` became required on 2026-08-28 and this caller was not
    # updated: every compare (and MCP ``run_diff_summary``) raised TypeError
    # until the usage_delta test of 2026-09-01 exercised it.
    left_finished = _run_is_finished(left)
    right_finished = _run_is_finished(right)
    node_ids = sorted(set(left_outputs) | set(right_outputs))
    nodes = []
    for node_id in node_ids:
        l_out = left_outputs.get(node_id) or {}
        r_out = right_outputs.get(node_id) or {}
        l_err = l_out.get("error")
        r_err = r_out.get("error")
        l_status = _derive_node_status(l_out, l_err, run_finished=left_finished)
        r_status = _derive_node_status(r_out, r_err, run_finished=right_finished)
        l_text = _node_compare_text(l_out)
        r_text = _node_compare_text(r_out)
        changed = (
            l_status != r_status
            or l_err != r_err
            or l_out.get("output_type") != r_out.get("output_type")
            or l_text != r_text
        )
        nodes.append({
            "node_id": node_id,
            "changed": changed,
            "left_status": l_status if node_id in left_outputs else "missing",
            "right_status": r_status if node_id in right_outputs else "missing",
            "left_duration_s": l_out.get("duration_seconds"),
            "right_duration_s": r_out.get("duration_seconds"),
            "left_summary": _node_summary(l_out),
            "right_summary": _node_summary(r_out),
            "left_error": l_err,
            "right_error": r_err,
            "left_usage": _node_usage(l_out),
            "right_usage": _node_usage(r_out),
            "usage_delta": _usage_delta(_node_usage(l_out), _node_usage(r_out)),
        })
    return _json(200, {
        "left": _run_brief(left),
        "right": _run_brief(right),
        "changed_nodes": sum(1 for n in nodes if n["changed"]),
        "nodes": nodes,
    })


def get_run_nodes(run_id: str) -> tuple[int, dict, bytes]:
    """GET /api/runs/<run_id>/nodes — compact per-node status extraction.

    Shape::

        {"run_id": "...", "status": "...",
         "nodes": {"<node_id>": {"status", "role", "kind",
                                  "duration_s", "error"|null,
                                  "summary"}}}

    status values: pending | running | complete | failed | skipped.
    Frontend polls this during an active run to color the canvas live.
    Derived from state.json so GraphRuntime doesn't need per-node
    filesystem churn — existing _persist() already captures everything.
    """
    if not _RUN_ID_RE.match(run_id):
        return _json(400, {"error": f"invalid run_id format: {run_id!r}"})

    state_file = _MODE_RUNS_DIR / run_id / "state.json"
    if not state_file.exists():
        return _json(404, {"error": f"run {run_id!r} not found"})

    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return _json(500, {"error": f"state.json corrupt: {exc}"})
    except OSError as exc:
        return _json(500, {"error": f"state.json read failed: {exc}"})

    outputs = data.get("outputs") or {}
    run_finished = _run_is_finished(data)
    nodes: dict[str, dict] = {}
    for node_id, out in outputs.items():
        err = out.get("error")
        status = _derive_node_status(out, err, run_finished=run_finished)
        if status == "failed" and not err:
            # In flight when the run ended: the runtime wrote started_at and
            # never came back. Say so — a red card with no reason is a puzzle.
            err = "interrupted: the run ended before this node returned"
        nodes[node_id] = {
            "status": status,
            "role": out.get("role"),
            "kind": out.get("kind"),
            "duration_s": out.get("duration_seconds"),
            "started_at": out.get("started_at"),
            "finished_at": out.get("finished_at"),
            "error": err,
            "summary": _node_summary(out),
            "session": _node_session(out),
            "usage": _node_usage(out),
        }

    return _json(200, {
        "run_id": run_id,
        "status": data.get("status"),
        "finished": run_finished,
        "nodes": nodes,
    })


_TERMINAL_RUN_STATUSES = frozenset({"complete", "failed", "aborted"})


def _run_is_finished(data: dict) -> bool:
    """Has this run ended? ``finished_at`` is the runtime's word; a terminal
    ``status`` counts too, because a hand-marked run can carry one without
    the other (seen 2026-08-27: ``failed`` with ``finished_at: null``)."""
    return bool(data.get("finished_at")) or (
        data.get("status") in _TERMINAL_RUN_STATUSES)


def _derive_node_status(out: dict, err: str | None, *, run_finished: bool) -> str:
    """Infer a node's status from its NodeOutput shape.

    NodeOutput carries no explicit status. error → failed (or skipped, by
    the runtime's own prefix); any output → complete; a node that
    ``started_at`` and never ``finished_at`` is running while the run is
    unfinished and failed once it is over — the run died on it.

    A plugin may legitimately return ``None`` (``halt`` does). Until
    2026-08-28 that shape was reported as ``running`` forever — 192 phantom
    running nodes across 977 finished runs — because "no output" was read
    as "not done yet". Now the run's own finished-ness decides.
    """
    if err:
        if err.startswith("skipped:"):
            return "skipped"
        return "failed"
    # Structured runtime schema: output_data/output means completed node.
    if out.get("output_data") is not None or out.get("output") is not None:
        return "complete"
    # Backward compatibility for older snapshots.
    if any(out.get(k) is not None for k in (
        "findings", "verdict", "commit_info", "halt_signal",
        "classification", "router_target", "budget_decision",
    )):
        return "complete"
    if out.get("finished_at"):
        return "complete"          # returned None, and did return
    if not run_finished:
        return "running"
    if out.get("started_at"):
        return "failed"            # in flight when the run ended
    return "complete"              # pre-2026-08-28 entry: written only on return


def _node_summary(out: dict) -> str:
    """Compact one-line textual summary for a NodeOutput."""
    for k in ("verdict", "router_target", "halt_signal", "classification"):
        v = out.get(k)
        if v:
            return f"{k}={v!r}"[:120]
    if out.get("findings"):
        n = len(out["findings"])
        return f"{n} finding(s)"
    if out.get("commit_info"):
        ci = out["commit_info"]
        return f"commit {str(ci)[:60]}"
    if out.get("error"):
        return f"error: {out['error'][:100]}"
    session = _node_session_line(_node_session(out)) or _node_usage_line(_node_usage(out))
    output = out.get("output")
    if output is not None:
        base = str(output)[:120]
        return f"{base} · {session}" if session else base
    return session


def _node_usage(out: dict) -> dict | None:
    """The node's metered record — tokens, model, cost — as the runtime wrote
    it (state.json schema 2). ``None`` on older runs and on nodes that
    metered nothing; absent is not zero."""
    usage = out.get("usage")
    return usage if isinstance(usage, dict) else None


def _fmt_tokens(value: object) -> str:
    return f"{int(value):,}" if isinstance(value, (int, float)) else "?"


def _node_usage_line(usage: dict | None) -> str:
    """``model · 11,842→1,005 tok · $0.0000`` — one line from a usage record."""
    if not usage:
        return ""
    parts: list[str] = []
    if usage.get("model"):
        parts.append(str(usage["model"]))
    tokens_in, tokens_out = usage.get("input_tokens"), usage.get("output_tokens")
    if isinstance(tokens_in, (int, float)) or isinstance(tokens_out, (int, float)):
        parts.append(f"{_fmt_tokens(tokens_in)}→{_fmt_tokens(tokens_out)} tok")
    cost = usage.get("cost_usd")
    if isinstance(cost, (int, float)):
        parts.append(f"${cost:.4f}")
    if usage.get("source") == "estimate":
        parts.append("(estimated)")
    return " · ".join(parts)


def _usage_delta(left: dict | None, right: dict | None) -> dict | None:
    """right − left for the numeric usage fields, or ``None`` when either
    side has no record — a delta against nothing is not zero."""
    if not left or not right:
        return None
    delta: dict[str, float | int | None] = {}
    for key in ("input_tokens", "output_tokens", "cost_usd"):
        lv, rv = left.get(key), right.get(key)
        if isinstance(lv, (int, float)) and isinstance(rv, (int, float)):
            delta[key] = round(rv - lv, 6) if key == "cost_usd" else int(rv - lv)
        else:
            delta[key] = None
    return delta


def _node_session(out: dict) -> dict | None:
    """A node's own conversation and usage, if it reported any.

    Agent nodes attach a ``session`` dict to their result — which model ran,
    how full its context window was, what it has cost. Passed through rather
    than reformatted: the plugin already decided what it could honestly say,
    including that context occupancy is unavailable, and the API is not the
    place to make that decision a second time.
    """
    data = out.get("output_data")
    if not isinstance(data, dict):
        return None
    session = data.get("session")
    return session if isinstance(session, dict) else None


def _node_session_line(session: dict | None) -> str:
    """One line a person can read at a glance: model, fullness, cost."""
    if not session:
        return ""
    parts: list[str] = []
    if session.get("model"):
        parts.append(str(session["model"]))
    pct = session.get("context_pct")
    if isinstance(pct, (int, float)):
        window = session.get("context_window")
        parts.append(
            f"{pct}% of {int(window):,}" if window else f"{pct}% context"
        )
    elif session.get("context_note"):
        tokens = session.get("context_tokens")
        parts.append(f"{int(tokens):,} tokens" if tokens else "context n/a")
    cost = session.get("total_cost_usd")
    if isinstance(cost, (int, float)) and cost:
        parts.append(f"${cost:.4f}")
    if session.get("session_mode") == "continue":
        runs = session.get("runs")
        parts.append(f"continuing (run {runs})" if runs else "continuing")
    return " · ".join(parts)


def _run_brief(data: dict) -> dict:
    return {
        k: data.get(k) for k in (
            "run_id", "project_name", "status", "started_at", "finished_at",
        )
    }


def _node_compare_text(out: dict) -> str:
    if out.get("output_data") is not None:
        return json.dumps(out.get("output_data"), sort_keys=True, default=str)
    if out.get("output") is not None:
        return str(out.get("output"))
    return ""


def stream_run(run_id: str) -> tuple[int, dict, bytes]:
    """GET /api/runs/<run_id>/stream — Server-Sent Events for live updates.

    This is a reconnect-friendly SSE snapshot. It avoids lying with a
    501 placeholder while still fitting the current non-chunked HTTP
    handler; browsers will reconnect according to the ``retry`` value.
    """
    status, _, body = get_run(run_id)
    if status != 200:
        payload = json.loads(body.decode("utf-8"))
        event = "error"
    else:
        payload = json.loads(body.decode("utf-8"))
        event = "run"
    text = (
        "retry: 2000\n"
        f"event: {event}\n"
        f"data: {json.dumps(payload)}\n\n"
    )
    raw = text.encode("utf-8")
    return status, {
        "Content-Type": "text/event-stream; charset=utf-8",
        "Cache-Control": "no-cache",
        "Content-Length": str(len(raw)),
    }, raw
