"""Work-queue endpoints: see what is queued, and add one from the template.

A work-order is just a markdown file, which is the right shape — it lives
with the repo it changes, and git reviews it. But "just a file" means the
only way to add one was to know the format, know where the directory is, and
type the frontmatter correctly. This makes the common case a button.

Two rules this module keeps:

* **It writes exactly one file, where the project already says work-orders
  live** — the project's ``work_orders_dir`` default, or the picker node's
  own config. It never invents a location and never creates one outside the
  configured directory.
* **A new work-order is born ``draft``**, never ``pending``. Clicking a
  button must not queue work; you say when it is ready by editing the file.
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

from orchestrator.agents.plugins.primitive_work_order_picker import (
    WORK_ORDER_TEMPLATE,
    _is_work_order_file,
    _priority_of,
    _read_status,
)
from orchestrator.decision_block import (
    NEEDED_HEADING,
    flip_status,
    parse_answers_section,
    parse_needed_section,
    render_answers_section,
    upsert_section,
)
from orchestrator.work_order_log import append_status_update

NEEDS_DECISION = "needs_decision"

logger = logging.getLogger(__name__)

_SLUG_OK = re.compile(r"[^a-z0-9-]+")
_MAX_SLUG = 60


def _json(status: int, payload: dict) -> tuple[int, dict, bytes]:
    body = json.dumps(payload).encode("utf-8")
    return status, {
        "Content-Type": "application/json",
        "Content-Length": str(len(body)),
    }, body


def slugify(name: str) -> str:
    """A filename-safe slug, or "" if nothing usable survives."""
    slug = _SLUG_OK.sub("-", (name or "").strip().lower()).strip("-")
    return slug[:_MAX_SLUG].strip("-")


def _work_orders_dir(project_name: str) -> tuple[Path | None, str | None]:
    """Where this project keeps its queue. Returns (dir, error).

    Read from the graph rather than guessed: the project's
    ``work_orders_dir`` default, else a ``work_order_picker`` node's own
    config. A project with neither has no queue, and saying so is better
    than creating a directory nobody asked for.
    """
    # Side-effect import: validate_graph rejects an unregistered (role, kind),
    # so every built-in plugin must be imported before a graph will load. The
    # dashboard does this at startup; doing it here too means this module
    # works when called directly, which is how its tests call it.
    from orchestrator.agents import _builtin_registry  # noqa: F401
    from orchestrator.graph_schema import load_graph_from_json, substitute_tokens
    from orchestrator.paths import PATHS

    path = PATHS.projects_dir / f"{project_name}.graph.json"
    if not path.is_file():
        return None, f"no such project: {project_name!r}"
    try:
        graph = load_graph_from_json(path)
    except Exception as exc:  # noqa: BLE001 - a broken graph is the caller's answer
        return None, f"{project_name}: graph did not load: {exc}"

    configured = (graph.project.defaults or {}).get("work_orders_dir")
    if not configured:
        for node in graph.nodes:
            if node.kind == "work_order_picker":
                configured = (node.config or {}).get("work_orders_dir")
                if configured:
                    break
    if not configured:
        return None, (
            f"{project_name} has no work_orders_dir — set it in the project's "
            f"defaults, or on its work_order_picker node"
        )

    resolved = substitute_tokens(
        str(configured), {"workspace": str(PATHS.workspace_root)}
    )
    if "${" in resolved:
        return None, f"work_orders_dir still has an unresolved token: {resolved}"
    directory = Path(resolved).expanduser()
    if not directory.is_absolute():
        return None, f"work_orders_dir must be absolute, got {resolved!r}"
    return directory, None


def list_work_orders(project_name: str) -> tuple[int, dict, bytes]:
    """GET /api/work-orders?project=<name> — the queue, in the order it runs.

    Same ordering the picker uses, so what you read here is what will
    happen: priority, then filename.
    """
    directory, error = _work_orders_dir(project_name)
    if error:
        return _json(400, {"error": error})
    if not directory.is_dir():
        return _json(200, {
            "dir": str(directory), "exists": False, "work_orders": [],
        })

    entries: list[dict[str, Any]] = []
    for path in sorted(p for p in directory.glob("*.md") if _is_work_order_file(p)):
        try:
            _status, frontmatter = _read_status(path)
        except Exception:  # noqa: BLE001 - an unparseable file is still worth showing
            entries.append({
                "file": path.name, "slice_id": path.stem, "status": "unparseable",
                "priority": None, "depends_on": [], "eligible": False,
            })
            continue
        status = str(frontmatter.get("status", "")).strip()
        deps = frontmatter.get("depends_on") or []
        if not isinstance(deps, list):
            deps = [str(deps)]
        attempts = _int_or_zero(frontmatter.get("attempts"))
        redo_count = _int_or_zero(frontmatter.get("redo_count"))
        last_verdict = str(frontmatter.get("last_verdict") or "").strip() or None
        entry: dict[str, Any] = {
            "file": path.name,
            "slice_id": str(frontmatter.get("slice_id") or path.stem),
            "status": status,
            "priority": _priority_of(frontmatter),
            "depends_on": [str(d) for d in deps],
            "eligible": status == "pending",
            # The rework counters the picker and the redo node keep on the
            # order itself (2026-09-01). attempts counts every pick; redo_count
            # only reviewer redos — the gap between them is crash re-dispatch.
            "attempts": attempts,
            "redo_count": redo_count,
            "spent_usd": _float_or_zero(frontmatter.get("spent_usd")),
            "last_verdict": last_verdict,
            # v1's leading indicator, back: many attempts and still no accept
            # is a spiral in progress, whatever the redo counter says.
            "convergence_warning": (
                attempts >= CONVERGENCE_ATTEMPTS
                and last_verdict != "accept"
                and status in ("pending", "in_progress")   # still spinning, not parked
            ),
        }
        if status == NEEDS_DECISION:
            # The questions ride along so the dashboard can render the form
            # without a second request or a markdown parser of its own.
            body = path.read_text(encoding="utf-8")
            entry["questions"] = [q.to_dict() for q in parse_needed_section(body)]
            entry["answers"] = parse_answers_section(body)
        entries.append(entry)
    entries.sort(key=lambda e: (e["priority"] if e["priority"] is not None else 10**9,
                                e["file"]))
    return _json(200, {
        "dir": str(directory), "exists": True, "work_orders": entries,
        "summary": _rework_summary(entries),
    })


#: Attempts at which an order with no accept is flagged — v1's
#: ``CONVERGENCE_THRESHOLD`` (work_report.py, 2026-04-17), unchanged.
CONVERGENCE_ATTEMPTS = 5


def _int_or_zero(value: Any) -> int:
    try:
        return int(str(value if value is not None else 0).strip().strip("\"'"))
    except ValueError:
        return 0


def _float_or_zero(value: Any) -> float:
    try:
        return float(str(value if value is not None else 0).strip().strip("\"'"))
    except ValueError:
        return 0.0


def _rework_summary(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """The queue's rework picture in one object — the Jira/DORA shape.

    ``redo_rate`` is orders sent back at least once over orders that have a
    verdict at all; an order nobody has reviewed is not a first-time-right.
    ``stuck_in_progress`` is the strand this work exists to stop.
    """
    judged = [e for e in entries if e.get("last_verdict")]
    with_redo = [e for e in entries if (e.get("redo_count") or 0) >= 1]
    return {
        "orders": len(entries),
        "judged": len(judged),
        "with_redo": len(with_redo),
        "redo_rate": round(len(with_redo) / len(judged), 3) if judged else 0.0,
        "redos_total": sum(int(e.get("redo_count") or 0) for e in entries),
        "attempts_total": sum(int(e.get("attempts") or 0) for e in entries),
        "spent_usd": round(sum(float(e.get("spent_usd") or 0.0) for e in entries), 4),
        "blocked": sum(1 for e in entries if e.get("status") == "blocked"),
        "stuck_in_progress": sum(1 for e in entries if e.get("status") == "in_progress"),
        "convergence_warnings": [e["slice_id"] for e in entries if e.get("convergence_warning")],
    }


def create_work_order(project_name: str, body: dict) -> tuple[int, dict, bytes]:
    """POST /api/work-orders/new?project=<name> — one file from the template.

    Body: ``{"name": "add a tax table"}`` (optional). The file is created
    with ``status: draft``; nothing is queued until a human edits it.
    """
    directory, error = _work_orders_dir(project_name)
    if error:
        return _json(400, {"error": error})

    raw_name = str((body or {}).get("name") or "").strip()
    slug = slugify(raw_name) or "untitled"
    stem = slug if slug.startswith("wo-") else f"wo-{slug}"

    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return _json(500, {"error": f"could not create {directory}: {exc}"})

    # Never overwrite. A collision means someone already started this one.
    target = directory / f"{stem}.md"
    suffix = 2
    while target.exists():
        target = directory / f"{stem}-{suffix}.md"
        suffix += 1

    content = WORK_ORDER_TEMPLATE.replace(
        "slice_id: wo-000-short-name", f"slice_id: {target.stem}"
    )
    if raw_name:
        content = content.replace(
            "# WO-000 — one line saying what this changes",
            f"# {target.stem} — {raw_name}",
        )
    try:
        target.write_text(content, encoding="utf-8")
    except OSError as exc:
        return _json(500, {"error": f"could not write {target}: {exc}"})

    logger.info("created work-order %s for project %s", target, project_name)
    return _json(200, {
        "ok": True,
        "path": str(target),
        "file": target.name,
        "slice_id": target.stem,
        "status": "draft",
        "next": (
            f"Edit {target.name}, then set status: pending to queue it."
        ),
    })


def answer_work_order(project_name: str, body: dict) -> tuple[int, dict, bytes]:
    """POST /api/work-orders/answer?project=<name> — answer a parked order.

    Body: ``{"file": "issue-42-….md", "answers": {"D1": "…", "D2": "…"}}``.
    Writes the ``## Decisions`` section, flips ``status: pending`` and appends
    an audit line — the same three edits a human makes by hand, so the file
    ends up in one shape whichever way it was answered.

    Refuses anything not at ``needs_decision`` (an ``in_progress`` order is
    being worked on right now; a ``pending`` one has nothing to answer), and
    refuses a partial answer: every question the gate wrote must have one,
    or the implementer will stop again for the one that was skipped.
    """
    directory, error = _work_orders_dir(project_name)
    if error:
        return _json(400, {"error": error})

    name = str((body or {}).get("file") or "").strip()
    if not name or name != Path(name).name or not name.endswith(".md"):
        return _json(400, {"error": "body.file must be a work-order filename"})
    path = directory / name
    if not path.is_file() or not _is_work_order_file(path):
        return _json(404, {"error": f"no such work-order: {name}"})

    raw_answers = (body or {}).get("answers")
    if not isinstance(raw_answers, dict):
        return _json(400, {"error": "body.answers must be an object of id -> answer"})

    try:
        status, _frontmatter = _read_status(path)
        text = path.read_text(encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        return _json(400, {"error": f"{name} did not parse: {exc}"})
    if status != NEEDS_DECISION:
        return _json(409, {"error": (
            f"{name} is status: {status or '(none)'}, not {NEEDS_DECISION}; "
            "there is nothing to answer"
        )})

    questions = parse_needed_section(text)
    if not questions:
        return _json(409, {"error": (
            f"{name} is {NEEDS_DECISION} but has no '{NEEDED_HEADING}' section "
            "the dashboard can read; answer it in the file"
        )})
    answers: dict[str, str] = {}
    missing: list[str] = []
    for q in questions:
        value = " ".join(str(raw_answers.get(q.id) or "").split())
        if value:
            answers[q.id] = value
        else:
            missing.append(q.id)
    if missing:
        return _json(400, {"error": "unanswered: " + ", ".join(missing),
                           "missing": missing})

    text = upsert_section(text, render_answers_section(answers))
    try:
        text = flip_status(text, "pending")
    except ValueError as exc:
        return _json(400, {"error": str(exc)})
    text = append_status_update(
        text, new_status="pending",
        note="answered via dashboard: " + ", ".join(answers),
    )
    try:
        path.write_text(text, encoding="utf-8")
    except OSError as exc:
        return _json(500, {"error": f"could not write {path}: {exc}"})

    logger.info("answered %s for project %s: %s", path, project_name, ", ".join(answers))
    return _json(200, {
        "ok": True,
        "file": path.name,
        "path": str(path),
        "status": "pending",
        "answered": sorted(answers),
        "next": "Queued. The next pass will re-read the order with your answers.",
    })
