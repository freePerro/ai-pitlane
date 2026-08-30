"""Dashboard activity-tape endpoint.

Reads the JSONL ring buffer that mcp_server.py writes on every tool call,
merges in recent graph-run lifecycle events from the run state files, and
returns a unified time-sorted feed for the dashboard side panel.

Public route: GET /api/activity?limit=50
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone

from orchestrator.paths import PATHS

_ACTIVITY_LOG = PATHS.operations_dir / "activity_log.jsonl"
_RUN_ID_RE = re.compile(r"^graph-\d{8}T\d{6}\d{6}Z-p\d+$")


def _json(status: int, payload: dict):
    body = json.dumps(payload).encode("utf-8")
    return status, {
        "Content-Type": "application/json; charset=utf-8",
        "Content-Length": str(len(body)),
    }, body


def _read_activity_lines(limit: int) -> list[dict]:
    if not _ACTIVITY_LOG.exists():
        return []
    try:
        lines = _ACTIVITY_LOG.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out: list[dict] = []
    for raw in lines[-limit:]:
        if not raw.strip():
            continue
        try:
            out.append(json.loads(raw))
        except json.JSONDecodeError:
            continue
    return out


def _read_run_events(limit: int) -> list[dict]:
    """Synthesize run-start and run-complete events from state.json files."""
    runs_dir = PATHS.mode_runs_dir
    if not runs_dir.exists():
        return []
    rows: list[dict] = []
    try:
        run_dirs = sorted(
            (d for d in runs_dir.iterdir() if d.is_dir() and _RUN_ID_RE.match(d.name)),
            key=lambda d: d.name,
            reverse=True,
        )[:limit]
    except OSError:
        return []
    for run_dir in run_dirs:
        state = run_dir / "state.json"
        if not state.exists():
            continue
        try:
            data = json.loads(state.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        run_id = data.get("run_id") or run_dir.name
        project = data.get("project_name", "?")
        status = data.get("status", "?")
        started = data.get("started_at")
        finished = data.get("finished_at")
        if started:
            rows.append({
                "ts": started,
                "type": "run_started",
                "run_id": run_id,
                "project": project,
                "status": status,
            })
        if finished:
            try:
                ts0 = datetime.fromisoformat(started.replace("Z", "+00:00")) if started else None
                ts1 = datetime.fromisoformat(finished.replace("Z", "+00:00"))
                duration_ms = (
                    int((ts1 - ts0).total_seconds() * 1000)
                    if ts0 else None
                )
            except (ValueError, AttributeError):
                duration_ms = None
            rows.append({
                "ts": finished,
                "type": "run_completed",
                "run_id": run_id,
                "project": project,
                "status": status,
                "duration_ms": duration_ms,
            })
    return rows


def list_activity(limit: int = 50):
    """GET /api/activity?limit=50 — merged tool calls + run lifecycle, newest first."""
    mcp_calls = _read_activity_lines(limit * 3)
    run_events = _read_run_events(limit)
    combined = mcp_calls + run_events
    combined.sort(key=lambda r: r.get("ts", ""), reverse=True)
    return _json(200, {
        "events": combined[:limit],
        "now": datetime.now(timezone.utc).isoformat(),
    })
