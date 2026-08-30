"""Repo discovery + filesystem browse handlers for the launch picker.

Two read-only endpoints that back the dashboard's repo-path picker:

  GET /api/repos/discover   → scans a small set of well-known parent
    directories two levels deep for ``.git`` dirs and returns the list.
    Fast first-fit for "I keep my repos in ~/Desktop". Empty list is
    valid (operator types a path manually).

  GET /api/fs/ls?path=...   → lists child directories, and optionally files,
    of an absolute path with an ``is_git`` marker. Powers browse/list views.

Both reject relative paths and non-existent targets with a clear 400.
``..`` traversal is normalized away (``Path.resolve``); symlinks are
followed. There is no allow-list — this is a single-operator local
dashboard bound to 127.0.0.1, same trust model as the rest of /api/.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

logger = logging.getLogger(__name__)

# Where to hunt for git repos when /api/repos/discover is hit. Each
# entry is scanned two levels deep — enough to find both a flat layout
# (``~/Desktop/myrepo``) and a one-deep grouping (``~/repos/work/myrepo``).
# Missing dirs are silently skipped.
_DISCOVER_ROOTS: tuple[Path, ...] = (
    Path.home() / "Desktop",
    Path.home() / "repos",
    Path.home() / "code",
    Path.home() / "src",
)

# Ceiling on how many entries any single response returns. Discover and
# ls both honor this — a runaway directory shouldn't blow up the dashboard.
_MAX_ENTRIES = 500


def _json(status: int, payload: dict) -> tuple[int, dict, bytes]:
    body = json.dumps(payload).encode("utf-8")
    return status, {
        "Content-Type": "application/json; charset=utf-8",
        "Content-Length": str(len(body)),
    }, body


def _is_git_repo(path: Path) -> bool:
    """True if ``path/.git`` exists (file or dir — both are valid git refs)."""
    try:
        return (path / ".git").exists()
    except OSError:
        return False


def discover() -> tuple[int, dict, bytes]:
    """GET /api/repos/discover — scan well-known parent dirs depth-2.

    Returns ``{"repos": [{name, path, parent}, ...], "scanned": [...]}``
    where ``scanned`` is the list of parents actually inspected (so the
    UI can hint at where it looked when the list comes back empty).
    """
    repos: list[dict] = []
    scanned: list[str] = []
    seen: set[str] = set()
    for root in _DISCOVER_ROOTS:
        if not root.is_dir():
            continue
        scanned.append(str(root))
        try:
            children = sorted(root.iterdir())
        except OSError as exc:
            logger.warning("discover: cannot read %s: %s", root, exc)
            continue
        for child in children:
            if len(repos) >= _MAX_ENTRIES:
                break
            if not child.is_dir():
                continue
            # Depth 1 — child itself is a repo
            if _is_git_repo(child):
                key = str(child.resolve())
                if key not in seen:
                    seen.add(key)
                    repos.append({
                        "name": child.name,
                        "path": key,
                        "parent": str(root),
                    })
                continue
            # Depth 2 — child is a grouping dir, look one deeper
            try:
                grandkids = sorted(child.iterdir())
            except OSError:
                continue
            for gk in grandkids:
                if len(repos) >= _MAX_ENTRIES:
                    break
                if gk.is_dir() and _is_git_repo(gk):
                    key = str(gk.resolve())
                    if key not in seen:
                        seen.add(key)
                        repos.append({
                            "name": f"{child.name}/{gk.name}",
                            "path": key,
                            "parent": str(root),
                        })
    repos.sort(key=lambda r: r["name"].lower())
    return _json(200, {"repos": repos, "scanned": scanned})


def list_directory(
    path_str: str | None,
    *,
    include_files: bool = False,
    recursive: bool = False,
) -> tuple[int, dict, bytes]:
    """GET /api/fs/ls?path=<abs> — list immediate child dirs of ``path``.

    Returns ``{"path": resolved, "parent": str|null, "entries": [...]}``
    where each entry is ``{name, path, type, is_git}``. Files are included
    only when requested.
    """
    if not path_str:
        return _json(400, {"error": "query param 'path' is required"})

    try:
        target = Path(path_str).expanduser()
    except (OSError, ValueError) as exc:
        return _json(400, {"error": f"invalid path: {exc}"})

    if not target.is_absolute():
        return _json(400, {"error": "path must be absolute"})

    try:
        resolved = target.resolve()
    except (OSError, RuntimeError) as exc:
        return _json(400, {"error": f"could not resolve path: {exc}"})

    if not resolved.exists():
        return _json(404, {"error": f"no such path: {resolved}"})
    if not resolved.is_dir():
        return _json(400, {"error": f"not a directory: {resolved}"})

    entries: list[dict] = []
    try:
        iterator = resolved.rglob("*") if recursive else resolved.iterdir()
        children = sorted(iterator, key=lambda p: str(p).lower())
    except OSError as exc:
        return _json(500, {"error": f"cannot read directory: {exc}"})

    for child in children:
        if len(entries) >= _MAX_ENTRIES:
            break
        try:
            is_dir = child.is_dir()
            if not is_dir and not include_files:
                continue
        except OSError:
            continue
        if child.name == ".git" or ".git" in child.parts:
            continue
        entries.append({
            "name": child.name,
            "path": str(child),
            "type": "dir" if is_dir else "file",
            "is_git": _is_git_repo(child) if is_dir else False,
        })

    parent: str | None = (
        str(resolved.parent) if resolved.parent != resolved else None
    )
    return _json(200, {
        "path": str(resolved),
        "parent": parent,
        "entries": entries,
        "is_git": _is_git_repo(resolved),
    })
