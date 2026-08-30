"""Pure path → event-name classifier for the orchestrator watchdog.

The watchdog watches a small set of interesting files. When any of
them changes, `classify_path` returns a short semantic event name
(`"beacon"`, `"task"`, `"outbox"`, `"git_head"`, etc.) so the
dispatch layer can log / decide without string-matching file paths
at every callsite.

Paths can come from `watchfiles.awatch` as absolute or repo-relative
strings; the classifier normalizes to POSIX-style repo-relative form
before matching so a macOS `/private/...` prefix or a Linux
`/home/<user>/...` prefix resolves equivalently.

Plugins + future event sources extend the mapping by passing a
custom `event_sources` dict to `classify_path` — the default mapping
matches Plan O §PO-7 deliverable 1.
"""
from __future__ import annotations

from pathlib import Path, PurePosixPath

DEFAULT_EVENT_SOURCES: dict[str, str] = {
    "beacon":   "ai-queue/orchestrator_status/handoff_status.md",
    "task":     "ai-queue/codex_to_claude/current_task.md",
    "outbox":   "ai-queue/orchestrator_qa/outbox.md",
    "git_head": ".git/refs/heads/main",
    # ERG-1: a directory, not a file. Dropping any *.md here is the
    # gesture the autonomous loop is meant to start from, and no source
    # covered it — the watchdog could not see a new work-order at all.
    "work_orders": "ai-queue/work-orders",
}


def _as_repo_relative(raw: str, repo_root: Path) -> str | None:
    """Convert an absolute or relative path to a POSIX-style
    repo-relative string. Returns None if the path lies outside
    repo_root (after resolving)."""
    p = Path(raw)
    try:
        resolved = p.resolve() if p.is_absolute() else (repo_root / p).resolve()
        rel = resolved.relative_to(repo_root.resolve())
    except (OSError, ValueError):
        return None
    return str(PurePosixPath(*rel.parts))


def classify_path(
    raw_path: str,
    repo_root: Path,
    event_sources: dict[str, str] | None = None,
) -> str | None:
    """Map ``raw_path`` to an event name from ``event_sources`` (or the
    default map). Returns None when the path is not one of the watched
    sources or lies outside the repo.

    ``raw_path`` may be absolute, repo-relative, or a resolved symlink
    target — the function normalizes before comparing.
    """
    sources = event_sources or DEFAULT_EVENT_SOURCES
    rel = _as_repo_relative(raw_path, repo_root)
    if rel is None:
        return None
    # Exact file matches win, and are checked across every source first, so
    # a path that is both a named file and inside a watched directory
    # resolves deterministically to the file.
    for event_name, watched in sources.items():
        if rel == PurePosixPath(watched).as_posix():
            return event_name
    # Then directory sources: anything beneath one belongs to that event.
    for event_name, watched in sources.items():
        prefix = PurePosixPath(watched).as_posix()
        if prefix and rel.startswith(prefix + "/"):
            return event_name
    return None
