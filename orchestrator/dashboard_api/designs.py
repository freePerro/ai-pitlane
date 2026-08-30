"""Design docs — the place to draw the plan (plan 0005, slice A).

A design doc is a markdown file in ``plans/design/`` with mermaid fences in
it. That is the whole storage format: no database, no blob, no second service.
It diffs in git, it renders on GitHub, and an agent node can write one with
the file-writing ability it already has.

This module is the file half. ``design_html`` is the page half.

Scope, and why it is drawn where it is:
  - GET  /api/designs            → list every doc, with its title
  - GET  /api/designs/<slug>     → raw markdown
  - POST /api/designs/<slug>     → create or overwrite

Safety:
  - ``<slug>`` is a bare stem matching ``_SLUG_RE`` — no separators at all,
    so traversal is rejected by shape rather than by cleanup. The resolved
    path is then re-checked against the root, because a symlinked
    ``plans/design`` would otherwise escape it.
  - Writes are atomic (tempfile + ``os.replace``) so a torn file is not
    possible.
  - **No git auto-commit**, unlike ``files.py``. Plugin source auto-commits
    because a broken plugin must be recoverable; a design doc mid-thought
    should not produce a commit per keystroke-save.
"""
from __future__ import annotations

import json
import logging
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from orchestrator.paths import PATHS

logger = logging.getLogger(__name__)

#: Where design docs live. Sibling of the numbered plan docs, deliberately:
#: they are the same kind of artifact, one prose and one picture.
DESIGN_DIR: Path = PATHS.workspace_root / "plans" / "design"

#: A slug is a bare file stem. No dots, no slashes, no ``..`` — a traversal
#: attempt fails this pattern outright rather than being sanitised into
#: something that looks safe.
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,79}$")

#: Matches ``files.py``'s ceiling, for the same reason: a design doc that
#: large is a mistake, not a document.
_MAX_BYTES = 1_000_000

_TEMPLATE = """# <title>

_What this describes, in one line._

```mermaid
flowchart TD
  A[first thing] --> B[second thing]
```

## Why it is drawn this way

Replace this. A diagram with no prose beside it is a picture, not a design.
"""


def _json_response(status: int, payload: dict | list) -> tuple[int, dict, bytes]:
    body = json.dumps(payload).encode("utf-8")
    return status, {
        "Content-Type": "application/json; charset=utf-8",
        "Content-Length": str(len(body)),
    }, body


def _text_response(
    status: int, text: str, content_type: str = "text/plain",
) -> tuple[int, dict, bytes]:
    body = text.encode("utf-8")
    return status, {
        "Content-Type": f"{content_type}; charset=utf-8",
        "Content-Length": str(len(body)),
    }, body


def resolve(slug: str) -> Path | None:
    """Absolute path for ``slug``, or None if the slug is not acceptable.

    Two checks, not one. The pattern rejects anything with a separator in
    it; the ``relative_to`` re-check catches the case the pattern cannot
    see — a symlinked ``plans/design`` pointing outside the workspace.
    """
    if not _SLUG_RE.match(slug or ""):
        return None
    root = DESIGN_DIR.resolve()
    target = (DESIGN_DIR / f"{slug}.md").resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return None
    return target


def _title_of(path: Path) -> str:
    """First markdown H1, else the stem. Read bounded, not whole-file:
    a title lives in the first line or it is not a title."""
    try:
        with path.open("r", encoding="utf-8") as fh:
            for _ in range(20):
                line = fh.readline()
                if not line:
                    break
                if line.startswith("# "):
                    return line[2:].strip() or path.stem
    except OSError as exc:
        logger.warning("design doc %s unreadable: %s", path, exc)
    return path.stem


def _has_diagram(path: Path) -> bool:
    """Whether the doc carries at least one mermaid fence.

    Shown in the index so a doc that is all prose is visibly all prose,
    rather than looking like a diagram that failed to render.
    """
    try:
        return "```mermaid" in path.read_text(encoding="utf-8")
    except OSError:
        return False


def list_designs() -> tuple[int, dict, bytes]:
    """GET /api/designs → every design doc, newest-modified first."""
    if not DESIGN_DIR.is_dir():
        return _json_response(200, {"designs": [], "dir": str(DESIGN_DIR)})
    docs: list[dict[str, Any]] = []
    for path in DESIGN_DIR.glob("*.md"):
        if not _SLUG_RE.match(path.stem):
            # A file we cannot address by slug is a file the editor could
            # never save back. Say so rather than listing a dead link.
            logger.warning(
                "design doc %s has a stem no slug can address; skipping",
                path.name,
            )
            continue
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        docs.append({
            "slug": path.stem,
            "title": _title_of(path),
            "has_diagram": _has_diagram(path),
            "modified": mtime,
        })
    docs.sort(key=lambda d: d["modified"], reverse=True)
    return _json_response(200, {"designs": docs, "dir": str(DESIGN_DIR)})


def read_design(slug: str) -> tuple[int, dict, bytes]:
    """GET /api/designs/<slug> → raw markdown."""
    target = resolve(slug)
    if target is None:
        return _json_response(403, {"error": f"slug not allowed: {slug!r}"})
    if not target.exists():
        return _json_response(404, {"error": f"no design doc {slug!r}"})
    try:
        return _text_response(200, target.read_text(encoding="utf-8"), "text/markdown")
    except OSError as exc:
        return _json_response(500, {"error": f"read failed: {exc}"})


def write_design(slug: str, content: str) -> tuple[int, dict, bytes]:
    """POST /api/designs/<slug> — create or overwrite, atomically."""
    target = resolve(slug)
    if target is None:
        return _json_response(403, {"error": f"slug not allowed: {slug!r}"})
    encoded = content.encode("utf-8")
    if len(encoded) > _MAX_BYTES:
        return _json_response(413, {
            "error": f"design doc too large: {len(encoded)} bytes > {_MAX_BYTES}",
        })
    created = not target.exists()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(target.parent), prefix=f".{target.name}.", suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(content)
            os.replace(tmp_name, target)
        except OSError:
            # Never leave a half-written temp file behind to be mistaken
            # for a doc later.
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
    except OSError as exc:
        return _json_response(500, {"error": f"write failed: {exc}"})
    logger.info("design doc %s %s", slug, "created" if created else "updated")
    return _json_response(200, {
        "ok": True,
        "slug": slug,
        "created": created,
        "path": str(target),
        "bytes": len(encoded),
    })


def template() -> str:
    """Starting content for a new doc. Public so the page and the tests
    agree on what "new" means."""
    return _TEMPLATE
