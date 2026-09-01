"""WorkOrderPickerPrimitive — pick the next executable slice and ground its handoff.

Scans a work-orders directory for the next eligible *.md file: status
``pending``, and every entry in ``depends_on`` already at a finished status.
Eligible slices are ordered by ``priority`` (default 100, lower first) and
then by **filename** — deterministic, and both halves are visible in a
directory listing. It sorted by mtime until 2026-08-25, which meant a git
checkout could silently reorder the queue. Flips the picked
work-order's status to in_progress (file edit only — no git ops in the
target repo), prepends a Ground-truth block (actual current contents of every
path in the work-order's files_in section) to the handoff body, and writes
that grounded body to the orchestrator's canonical handoff path so existing
implementers find it.

Staged-PR-generator shape (decided 2026-04-26 Session 56):
  - No git ops in the target repo. The orchestrator stages files; Doug
    reviews and commits by hand.
  - No worker branches. Implementers write to ai-queue/staged/<slice_id>/.
  - Status updates land as a file edit + an audit line; not a commit.

Output dict (consumed by downstream nodes as beacon_state):
    ok, slice_id, task_id, task_md_path, repo_path, handoff_path, frontmatter
On no-eligible-work-order:
    ok=True, skipped=True, reason="..."
On hard error:
    ok=False, error="..."
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from orchestrator.agents import register
from orchestrator.agents.protocols import ExecutionContext
from orchestrator.paths import PATHS
from orchestrator.redo_policy import bump_attempts
from orchestrator.work_order_log import append_status_update

logger = logging.getLogger(__name__)

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)
_FILES_IN_SECTION_RE = re.compile(
    r"##\s*files_in\s*\n(.*?)(?=\n##\s|\Z)",
    re.DOTALL | re.IGNORECASE,
)
_FILES_IN_PATH_RE = re.compile(r"^-\s*`([^`]+)`", re.MULTILINE)
_DONE_STATUSES = {"ready_for_review", "merged", "completed"}
_PENDING_STATUS = "pending"

#: Files that live in a work-orders directory without being work-orders.
#: Matched case-insensitively on the whole filename. Anything starting with
#: an underscore is also skipped — that is where the queue keeps its own
#: bookkeeping (``_orchestrator_status.md``, ``_run_summary.md``).
_NOT_WORK_ORDERS = {"readme.md", "template.md", "index.md"}

#: ``priority`` when a work-order does not set one. Sitting in the middle
#: rather than at zero so a slice can be pulled forward (``priority: 10``)
#: as easily as it can be pushed back (``priority: 900``).
_DEFAULT_PRIORITY = 100

#: The canonical work-order skeleton. One definition, used by the docs page,
#: the dashboard's "New work-order" button and the shipped TEMPLATE.md files
#: — three copies of a form is how three forms end up disagreeing.
WORK_ORDER_TEMPLATE = """---
slice_id: wo-000-short-name
status: draft
priority: 100
depends_on: []
slice_type: python
---

# WO-000 — one line saying what this changes

<!--
  Copy this file, rename it, and set `status: pending` when it is ready to
  run. The picker only takes `pending`, so a half-written work-order sitting
  here is harmless.

  Ordering: `priority` first (default 100, lower runs earlier), then
  FILENAME. Not modification time — that used to be the rule and a `git
  checkout` could silently reorder your queue.

  This file is skipped by the picker because it is called TEMPLATE.md.
-->

## Goal

One paragraph. What should be true afterwards that is not true now, and why
it is worth doing. Write it for someone who has not read the code.

## Acceptance criteria

The part that decides whether the run passed, so make every line checkable.

- A specific, observable change — name the file and the symbol.
- The command that proves it, and its expected result:
  `python3 -m pytest` passes with no failures.
- New tests covering the behaviour, not just the function existing.
- Exactly one commit.

## files_in

The picker reads the CURRENT CONTENTS of every path listed here out of the
target repo and inlines them above this text, so the agent sees real code
instead of guessing. Backticked paths, relative to the target repo. A file
that does not exist yet is fine — that is how you ask for a new one.

- `src/pkg/thing.py`
- `tests/test_thing.py`

## research_first

Optional. What to read before writing anything, and what to notice in it.
Use this to point at the existing pattern you want matched.

1. Read `src/pkg/thing.py` — note that X is already handled by Y.
2. Match the style of `tests/test_other.py`: plain pytest functions, no mocks.

## out_of_scope

No special machinery — it works because agents respect it, and because an
implementer node's standing instructions can insist that they do. Be
specific; "don't break anything" is not a constraint.

- Do not change the public signature of `thing()`.
- Do not add a dependency.
"""

_HANDOFF_REL = Path("ai-queue") / "codex_to_claude" / "current_task.md"
_GROUND_TRUTH_MAX_BYTES = 40_000  # cap any single file dump at 40KB to keep prompt tractable


@register("primitive", "work_order_picker")
class WorkOrderPickerPrimitive:
    """Pick the next pending work-order and ground its handoff. No git ops."""

    @classmethod
    def output_schema(cls) -> dict:
        """What downstream nodes can read out of this one (ERG-1 S2).

        The mirror of ``config_schema``. Declaring these is what lets a
        downstream node write ``${slice_id}`` and have it filled on
        connection, instead of the runtime carrying a hardcoded list of
        key names. Keys are the union across this plugin's return paths —
        success, skip and error — so a consumer sees everything it might
        receive.
        """
        return {
            "type": "object",
            "properties": {
                "ok": {"type": "boolean", "description": "False when the pick failed."},
                "skipped": {
                    "type": "boolean",
                    "description": "True when no work-order was eligible.",
                },
                "reason": {"type": "string", "description": "Why it skipped."},
                "error": {"type": "string", "description": "Why it failed."},
                "slice_id": {
                    "type": "string",
                    "description": "Id of the picked work-order, from its filename.",
                },
                "task_id": {"type": "string", "description": "Alias of slice_id."},
                "task_md": {
                    "type": "string",
                    "description": "Path to the picked work-order markdown.",
                },
                "task_md_path": {
                    "type": "string",
                    "description": "Alias of task_md; the canonical handoff path.",
                },
                "handoff_path": {
                    "type": "string",
                    "description": "Where the grounded handoff body was written.",
                },
                "repo_path": {
                    "type": "string",
                    "description": "Target repository the slice applies to.",
                },
                "frontmatter": {
                    "type": "object",
                    "description": "Parsed YAML frontmatter of the work-order.",
                },
            },
        }

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "work_orders_dir": {
                    "type": "string",
                    "description": "Absolute path to the work-orders directory (required)",
                },
                "repo_path": {
                    "type": "string",
                    "description": "Absolute path to the target repo, read-only — used to read files_in for ground-truth grounding (required)",
                },
            },
            "required": ["work_orders_dir", "repo_path"],
            "additionalProperties": False,
        }

    def run(
        self,
        inputs: dict[str, Any],
        execution_context: ExecutionContext,
        config: dict,
    ) -> dict[str, Any]:
        wo_dir_raw = config.get("work_orders_dir")
        repo_raw = config.get("repo_path")
        if not wo_dir_raw:
            return {"ok": False, "error": "work_orders_dir is required"}
        if not repo_raw:
            return {"ok": False, "error": "repo_path is required"}
        wo_dir = Path(wo_dir_raw)
        repo_path = Path(repo_raw)

        if not wo_dir.is_dir():
            return {"ok": False, "error": f"work_orders_dir not found: {wo_dir}"}
        if not repo_path.is_dir():
            return {"ok": False, "error": f"repo_path not found: {repo_path}"}

        try:
            picked = _pick_next_eligible(wo_dir)
        except _ParseError as exc:
            return {"ok": False, "error": f"work-order parse failed: {exc}"}

        if picked is None:
            return {
                "ok": True,
                "skipped": True,
                "reason": "no eligible work-order (none pending with deps satisfied)",
            }

        wo_path, slice_id, frontmatter = picked

        try:
            _flip_status_in_file(wo_path=wo_path, new_status="in_progress")
        except _StatusFlipError as exc:
            return {
                "ok": False,
                "error": f"status flip failed: {exc}",
                "slice_id": slice_id,
            }

        try:
            handoff_path = _write_grounded_handoff(wo_path, slice_id, repo_path)
        except OSError as exc:
            return {
                "ok": False,
                "error": f"handoff write failed: {exc}",
                "slice_id": slice_id,
            }

        return {
            "ok": True,
            "slice_id": slice_id,
            "task_id": slice_id,
            "task_md": str(wo_path),
            "task_md_path": str(wo_path),
            "handoff_path": str(handoff_path),
            "repo_path": str(repo_path),
            "frontmatter": frontmatter,
        }


# ── work-order parsing + selection ────────────────────────────────────────


class _ParseError(ValueError):
    pass


class _StatusFlipError(RuntimeError):
    pass


def _parse_frontmatter(text: str) -> dict[str, Any]:
    m = _FRONTMATTER_RE.match(text)
    if not m:
        raise _ParseError("missing frontmatter block")
    fm: dict[str, Any] = {}
    for line in m.group(1).splitlines():
        line = line.rstrip()
        if not line or line.lstrip().startswith("#"):
            continue
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        key = key.strip()
        value = value.strip()
        if value.startswith("[") and value.endswith("]"):
            inner = value[1:-1].strip()
            fm[key] = (
                [_unquote(s) for s in inner.split(",") if s.strip()]
                if inner else []
            )
        else:
            fm[key] = _unquote(value)
    return fm


def _unquote(value: str) -> str:
    """Strip one layer of matching quotes.

    `depends_on: ["wo-001"]` is ordinary YAML and what most people write.
    Without this it parsed as the string `'"wo-001"'`, quotes included, so it
    matched no slice_id and the dependency was never satisfied — the slice
    simply never ran, and nothing said why. Silent, and the worst kind: the
    queue quietly disagreeing with the file you wrote.
    """
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def _read_status(wo_path: Path) -> tuple[str, dict[str, Any]]:
    text = wo_path.read_text(encoding="utf-8")
    fm = _parse_frontmatter(text)
    status = str(fm.get("status", "")).strip()
    return status, fm


def _is_work_order_file(path: Path) -> bool:
    """Is this file a work-order at all?

    A template sitting in the queue is the obvious trap: it parses, it has
    frontmatter, and if that frontmatter says ``pending`` it gets picked and
    an agent is asked to implement a form.
    """
    name = path.name.lower()
    return (
        path.is_file()
        and not name.startswith("_")
        and name not in _NOT_WORK_ORDERS
    )


def _priority_of(frontmatter: dict[str, Any]) -> int:
    """``priority`` as an int, or the default. Never raises.

    A typo'd priority must not take the queue down — an unreadable value
    means "no opinion", which is exactly what the default expresses.
    """
    raw = frontmatter.get("priority", _DEFAULT_PRIORITY)
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        logger.warning(
            "work-order priority %r is not a number; using %d",
            raw, _DEFAULT_PRIORITY,
        )
        return _DEFAULT_PRIORITY


def _pick_next_eligible(wo_dir: Path) -> tuple[Path, str, dict[str, Any]] | None:
    """The next slice to run: lowest ``priority``, then filename.

    **This used to sort by file modification time**, which made the queue
    order depend on something nobody controls or can see. ``git reset
    --hard``, ``git checkout``, a rebase, and most editors rewrite mtimes, so
    checking out a branch could silently reorder the queue — observed on
    2026-08-25, when a reset made ``wo-002`` run ahead of ``wo-001``.

    Filename is the default key because the naming convention already
    encodes intent (``wo-001-…``, ``wo-002-…``) and, unlike mtime, it is
    visible in the directory listing and survives every git operation.
    ``priority`` is the explicit override for the case the names got wrong.
    """
    candidates: list[tuple[int, str, Path, str, dict[str, Any]]] = []
    statuses_by_slug: dict[str, str] = {}

    md_files = sorted(p for p in wo_dir.glob("*.md") if _is_work_order_file(p))

    parsed: list[tuple[Path, dict[str, Any]]] = []
    for p in md_files:
        try:
            _, fm = _read_status(p)
        except _ParseError:
            continue
        slug = str(fm.get("slice_id") or p.stem)
        statuses_by_slug[slug] = str(fm.get("status", "")).strip()
        parsed.append((p, fm))

    for p, fm in parsed:
        if str(fm.get("status", "")).strip() != _PENDING_STATUS:
            continue
        deps = fm.get("depends_on") or []
        if not isinstance(deps, list):
            deps = [str(deps)]
        all_satisfied = all(statuses_by_slug.get(str(d), "") in _DONE_STATUSES for d in deps)
        if not all_satisfied:
            continue
        slice_id = str(fm.get("slice_id") or p.stem)
        candidates.append((_priority_of(fm), p.name, p, slice_id, fm))

    if not candidates:
        return None
    # (priority, filename) — deterministic, and both halves are things a
    # person can see and change.
    candidates.sort(key=lambda t: (t[0], t[1]))
    _, _, path, slice_id, fm = candidates[0]
    return path, slice_id, fm


def _extract_files_in_paths(wo_body: str) -> list[str]:
    """Pull the path strings out of the `## files_in` section. Each path is
    enclosed in backticks on a list line. Returns paths in source order."""
    section = _FILES_IN_SECTION_RE.search(wo_body)
    if not section:
        return []
    return _FILES_IN_PATH_RE.findall(section.group(1))


def _read_ground_truth(repo_path: Path, rel_paths: list[str]) -> str:
    """For each path in files_in, read its current contents (or mark NEW)
    and emit a fenced block. The implementer model uses this as ground truth
    instead of hallucinating file content."""
    if not rel_paths:
        return ""
    blocks: list[str] = []
    for rel in rel_paths:
        clean = rel.split("(", 1)[0].strip().rstrip("/")
        if not clean:
            continue
        full = (repo_path / clean).resolve()
        try:
            full.relative_to(repo_path.resolve())
        except ValueError:
            blocks.append(f"### {rel}\n\n(skipped — path escapes repo root)")
            continue
        if full.is_dir():
            entries = sorted(p.name for p in full.iterdir() if not p.name.startswith("."))
            listing = "\n".join(f"- {e}" for e in entries) if entries else "(empty)"
            blocks.append(f"### {rel}\n\n*(directory listing)*\n\n```\n{listing}\n```")
            continue
        if not full.exists():
            blocks.append(f"### {rel}\n\n*(NEW FILE — does not exist yet; create it from scratch)*")
            continue
        try:
            data = full.read_bytes()
        except OSError as exc:
            blocks.append(f"### {rel}\n\n(read failed: {exc})")
            continue
        if len(data) > _GROUND_TRUTH_MAX_BYTES:
            text = data[:_GROUND_TRUTH_MAX_BYTES].decode("utf-8", errors="replace")
            text += f"\n\n... [truncated; original size {len(data)} bytes]"
        else:
            text = data.decode("utf-8", errors="replace")
        ext = full.suffix.lstrip(".") or "text"
        blocks.append(f"### {rel}\n\n```{ext}\n{text}\n```")
    if not blocks:
        return ""
    return "## Ground truth — current contents of files_in (verbatim)\n\n" + "\n\n".join(blocks) + "\n"


def _write_grounded_handoff(wo_path: Path, slice_id: str, repo_path: Path) -> Path:
    """Write a grounded copy of the work-order body to the canonical handoff
    path. Grounded = actual current contents of every files_in path are
    inlined before the work-order text, so the model sees real ground truth
    instead of hallucinating."""
    handoff = PATHS.workspace_root / _HANDOFF_REL
    handoff.parent.mkdir(parents=True, exist_ok=True)
    body = wo_path.read_text(encoding="utf-8")
    rel_paths = _extract_files_in_paths(body)
    ground = _read_ground_truth(repo_path, rel_paths)
    header = (
        f"<!-- slice_id: {slice_id} -->\n"
        f"<!-- source: {wo_path} -->\n"
        f"<!-- repo_path: {repo_path} -->\n"
        f"<!-- written_at: {datetime.now(timezone.utc).isoformat()} -->\n\n"
    )
    handoff.write_text(header + ground + "\n" + body, encoding="utf-8")
    return handoff


# ── status flip (file-only) ──────────────────────────────────────────────


def _flip_status_in_file(*, wo_path: Path, new_status: str) -> None:
    """Flip the work-order's status frontmatter field + append an audit line.
    File edit only — no git operations on the target repo."""
    text = wo_path.read_text(encoding="utf-8")
    if f"status: {new_status}" in text:
        return
    if "status: pending" not in text and "status: in_progress" not in text:
        raise _StatusFlipError(
            f"neither 'status: pending' nor 'status: in_progress' in work-order; cannot flip to {new_status}"
        )
    if "status: pending" in text:
        new_text = text.replace("status: pending", f"status: {new_status}", 1)
    else:
        new_text = text.replace("status: in_progress", f"status: {new_status}", 1)

    # One writer for the audit trail, appending in chronological order.
    # Both this and work_order_finalizer used to insert directly after the
    # heading, so the log ran backwards. See orchestrator.work_order_log.
    new_text = append_status_update(
        new_text,
        new_status=new_status,
        note="picked by orchestrator work_order_picker",
    )
    if new_status == "in_progress":
        # Every pick is an attempt — a reviewer redo and a crash re-dispatch
        # alike. The redo node bumps ``redo_count`` separately, so a slice
        # picked ten times with no verdict (cq-s5a, 2026-04-29) reads as a
        # crash loop, not as rework. Counter on the unit, Airflow-style.
        new_text = bump_attempts(new_text)

    wo_path.write_text(new_text, encoding="utf-8")
