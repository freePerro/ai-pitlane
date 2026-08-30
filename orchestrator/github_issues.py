"""GitHub issues as the way in: file one, and the loop picks it up.

Doug, 2026-08-25: *"It would be nice if there was a github issue filed that
we could have a trigger for it"*.

An issue is a better front door than a file in a directory. It is where work
already gets described, it is reachable from a phone, other people can file
one, and it already has a notification system — so the loop can answer where
the request was made instead of needing an inbox of its own.

**An issue becomes a work-order file.** That is the whole design. Everything
downstream — the picker, grounding, the implementer, push, the pull request —
already works on work-orders and needs no knowledge of GitHub. The only new
idea is a materialiser, and it is deliberately dull:

* **One work-order per issue, named for it** (``issue-42-...``), so the
  second poll finds it already exists and does nothing. Idempotency by
  filename rather than by remembering, because remembering is a thing that
  gets lost.
* **Born ``pending``**, unlike the template — filing an issue *is* the
  request, so there is nothing further to confirm.
* **The issue number travels with it**, so a pull request can close the issue
  and a report can comment back on it.

Polling, not webhooks: a webhook needs a public endpoint, and this is a
single-operator dashboard bound to 127.0.0.1.
"""
from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_GH_TIMEOUT_S = 45
_SLUG = re.compile(r"[^a-z0-9-]+")

#: Filename prefix for a materialised issue. The number in it is what makes
#: a re-poll a no-op.
ISSUE_PREFIX = "issue-"


class IssueError(RuntimeError):
    """Something the caller should report, not crash on."""


def slug(value: str) -> str:
    return _SLUG.sub("-", (value or "").strip().lower()).strip("-")[:48]


def list_open_issues(
    repo: str = "", label: str = "", limit: int = 30,
    cwd: Path | None = None,
) -> list[dict[str, Any]]:
    """Open issues, newest first. Raises IssueError with something readable.

    ``repo`` blank means "whatever repository ``cwd`` belongs to" — and
    ``cwd`` defaults to this process's working directory, which is how every
    other gh call in this codebase behaves. Callers that poll on behalf of a
    *project* pass the project's target checkout as ``cwd``, so a committed
    graph never has to spell out ``owner/name`` (2026-08-30: that field was
    the last place a private repository's name lived in a public graph).
    """
    if not shutil.which("gh"):
        raise IssueError("gh is not on PATH, so issues cannot be read")
    argv = ["gh", "issue", "list", "--state", "open",
            "--limit", str(int(limit)),
            "--json", "number,title,body,labels,url,author,createdAt"]
    if repo:
        argv += ["--repo", repo]
    if label:
        argv += ["--label", label]
    try:
        proc = subprocess.run(
            argv, capture_output=True, text=True,
            timeout=_GH_TIMEOUT_S, check=False, stdin=subprocess.DEVNULL,
            cwd=str(cwd) if cwd else None,
        )
    except subprocess.TimeoutExpired as exc:
        raise IssueError("timed out listing issues") from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise IssueError(f"could not run gh: {exc}") from exc
    if proc.returncode != 0:
        raise IssueError((proc.stderr or proc.stdout).strip()[:300])
    try:
        entries = json.loads(proc.stdout or "[]")
    except ValueError as exc:
        raise IssueError("gh returned something that was not JSON") from exc
    return [e for e in entries if isinstance(e, dict)]


def work_order_name(issue: dict[str, Any]) -> str:
    """``issue-42-add-a-tax-table.md`` — the number is the identity."""
    number = int(issue.get("number") or 0)
    return f"{ISSUE_PREFIX}{number}-{slug(str(issue.get('title') or 'untitled'))}.md"


def existing_for_issue(directory: Path, number: int) -> Path | None:
    """The work-order already made for this issue, if any.

    Matched on the number, not the title: renaming an issue must not produce
    a second work-order for the same request.
    """
    prefix = f"{ISSUE_PREFIX}{int(number)}-"
    for path in sorted(directory.glob(f"{ISSUE_PREFIX}*.md")):
        if path.name.startswith(prefix) or path.stem == f"{ISSUE_PREFIX}{number}":
            return path
    return None


def render_work_order(issue: dict[str, Any]) -> str:
    """The issue, in the shape the picker already understands."""
    number = int(issue.get("number") or 0)
    title = str(issue.get("title") or "untitled").strip()
    body = str(issue.get("body") or "").strip()
    url = str(issue.get("url") or "")
    author = ((issue.get("author") or {}) if isinstance(issue.get("author"), dict)
              else {}).get("login", "")
    labels = [str(l.get("name")) for l in (issue.get("labels") or [])
              if isinstance(l, dict) and l.get("name")]

    slice_id = Path(work_order_name(issue)).stem
    return f"""---
slice_id: {slice_id}
status: pending
priority: 100
depends_on: []
issue: {number}
issue_url: {url}
source: github-issue
---

# {title}

*Filed by @{author or 'someone'} as [issue #{number}]({url}).*
{f"Labels: {', '.join(labels)}." if labels else ""}

## Goal

{body or "_The issue has no description. Read the title and ask before guessing._"}

## Acceptance criteria

Taken from the issue above. If it does not say what "done" looks like, that
is the first thing to resolve — say so and stop rather than guessing.

- The change the issue asks for, and nothing beyond it.
- The project's own test command passes.
- Exactly one commit.

## files_in

<!--
  The issue did not name files, and guessing them would inline the wrong
  ground truth. Add backticked paths here if you know them; otherwise the
  agent reads the repository itself.
-->

## out_of_scope

- Anything the issue did not ask for. If you find a second problem, file a
  second issue rather than widening this one.
"""


def materialise(
    work_orders_dir: Path,
    repo: str = "",
    label: str = "",
    limit: int = 30,
    cwd: Path | None = None,
) -> dict[str, Any]:
    """Write a work-order for every open issue that has none yet.

    Returns ``{created: [...], skipped: [...], issues: n}``. Writing nothing
    is the normal outcome and is not an error — it is what "no new work"
    looks like.
    """
    issues = list_open_issues(repo=repo, label=label, limit=limit, cwd=cwd)
    created: list[str] = []
    skipped: list[str] = []

    work_orders_dir.mkdir(parents=True, exist_ok=True)
    for issue in issues:
        number = int(issue.get("number") or 0)
        if not number:
            continue
        already = existing_for_issue(work_orders_dir, number)
        if already is not None:
            skipped.append(already.name)
            continue
        target = work_orders_dir / work_order_name(issue)
        try:
            target.write_text(render_work_order(issue), encoding="utf-8")
        except OSError as exc:
            logger.warning("could not write %s: %s", target, exc)
            continue
        created.append(target.name)
        logger.info("materialised issue #%s as %s", number, target.name)

    return {"created": created, "skipped": skipped, "issues": len(issues)}


def comment(repo_dir: Path, issue_number: int, body: str) -> tuple[bool, str]:
    """Answer where the request was made. Returns ``(ok, detail)``.

    Never raises: a run that did its work must not be reported as failed
    because a comment did not post.
    """
    if not shutil.which("gh"):
        return False, "gh is not on PATH"
    try:
        proc = subprocess.run(
            ["gh", "issue", "comment", str(int(issue_number)), "--body", body],
            cwd=repo_dir, capture_output=True, text=True,
            timeout=_GH_TIMEOUT_S, check=False, stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError, subprocess.TimeoutExpired) as exc:
        return False, f"{type(exc).__name__}: {exc}"
    if proc.returncode != 0:
        return False, (proc.stderr or proc.stdout).strip()[-300:]
    return True, (proc.stdout or "").strip()[-200:]
