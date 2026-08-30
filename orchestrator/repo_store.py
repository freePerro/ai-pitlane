"""Repositories this orchestrator works on, remembered between runs.

Doug, 2026-08-25: *"do we have a way for it to connect and commit to github
and different repositories with a way to handle the connection."*

Committing into another repository already worked — ``repo_path`` reaches
every node and the CLI implementers honour it. What did not exist was any
memory of *which* repositories those are. Each run meant retyping an absolute
path, and nothing anywhere could tell you whether the one you typed had a
remote, was clean, or could actually be pushed to.

This is the register. It holds paths and labels — no credentials: git
authenticates through whatever helper the machine already has, which on this
one is ``gh auth git-credential``. That is deliberate. A tool that starts
holding its own GitHub tokens is a tool with a second place for them to leak
from, and the helper is both safer and what the user already trusts.
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from orchestrator import user_config

logger = logging.getLogger(__name__)

_SLUG = re.compile(r"[^a-z0-9-]+")
_GIT_TIMEOUT_S = 15


class RepoError(ValueError):
    """A refusal to show the user, not a crash."""


def store_path() -> Path:
    """Beside the connections, for the same reason: machine-local config."""
    return user_config.config_dir() / "repositories.json"


def _load_raw() -> list[dict[str, Any]]:
    try:
        data = json.loads(store_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        logger.warning("repository store unreadable, ignoring it: %s", exc)
        return []
    entries = data.get("repositories") if isinstance(data, dict) else data
    return [e for e in entries if isinstance(e, dict)] if isinstance(entries, list) else []


def _save_raw(entries: list[dict[str, Any]]) -> None:
    path = store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps({"repositories": entries}, indent=2) + "\n", encoding="utf-8"
    )
    tmp.replace(path)


def git(repo: Path, *args: str, timeout: int = _GIT_TIMEOUT_S):
    """Run one git command in a repository. Never raises on a git failure.

    Returns the CompletedProcess so callers can read returncode and stderr —
    "why did it refuse" is usually the interesting part, and swallowing it
    would be the silent failure this codebase treats as a defect.
    """
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, timeout=timeout, check=False,
        stdin=subprocess.DEVNULL,
    )


def is_worktree(path: Path) -> bool:
    """A real git working tree — not merely a directory containing ``.git``."""
    if not path.is_dir():
        return False
    result = git(path, "rev-parse", "--is-inside-work-tree")
    return result.returncode == 0 and result.stdout.strip() == "true"


def slugify(value: str) -> str:
    return _SLUG.sub("-", (value or "").strip().lower()).strip("-")[:40]


def list_repositories() -> list[dict[str, Any]]:
    """Registered repositories, in the order they were added."""
    return _load_raw()


def add_repository(path: str, label: str = "") -> dict[str, Any]:
    """Register one. Raises RepoError with something the user can act on."""
    raw = (path or "").strip()
    if not raw:
        raise RepoError("a repository needs a path")
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        raise RepoError(f"{raw!r} is not an absolute path")
    if not candidate.exists():
        raise RepoError(f"{candidate} does not exist")
    if not is_worktree(candidate):
        raise RepoError(
            f"{candidate} is not a git working tree — run `git init` there, "
            f"or clone it from GitHub"
        )
    resolved = candidate.resolve()

    entries = _load_raw()
    if any(e.get("path") == str(resolved) for e in entries):
        raise RepoError(f"{resolved} is already registered")

    label = (label or resolved.name).strip()
    identifier = slugify(label) or "repo"
    taken = {e.get("id") for e in entries}
    if identifier in taken:
        suffix = 2
        while f"{identifier}-{suffix}" in taken:
            suffix += 1
        identifier = f"{identifier}-{suffix}"

    entry = {"id": identifier, "label": label, "path": str(resolved)}
    entries.append(entry)
    _save_raw(entries)
    logger.info("registered repository %s at %s", identifier, resolved)
    return dict(entry)


def remove_repository(identifier: str) -> bool:
    """Forget one. **Nothing on disk is touched** — this is a bookmark list,
    and deleting somebody's repository because they tidied a menu would be
    an unforgivable thing for a tool to do."""
    entries = _load_raw()
    kept = [e for e in entries if e.get("id") != identifier]
    if len(kept) == len(entries):
        return False
    _save_raw(kept)
    logger.info("unregistered repository %s (files untouched)", identifier)
    return True


def describe(entry: dict[str, Any]) -> dict[str, Any]:
    """Everything worth knowing about a repository before a run uses it.

    Deliberately read-only: no fetch, no network. ``ahead``/``behind`` come
    from the last fetch, which is why the panel offers an explicit Test that
    does reach the remote.
    """
    path = Path(str(entry.get("path", "")))
    described: dict[str, Any] = {
        **entry,
        "exists": path.is_dir(),
        "is_git": False,
        "branch": None,
        "remote": None,
        "dirty": None,
        "ahead": None,
        "behind": None,
        "has_upstream": False,
        "state": "missing",
        "summary": "the directory is gone",
    }
    if not described["exists"]:
        return described
    if not is_worktree(path):
        described.update(state="not_git", summary="not a git working tree")
        return described

    described["is_git"] = True
    branch = git(path, "rev-parse", "--abbrev-ref", "HEAD")
    described["branch"] = branch.stdout.strip() if branch.returncode == 0 else None

    remote = git(path, "remote", "get-url", "origin")
    described["remote"] = remote.stdout.strip() if remote.returncode == 0 else None

    status = git(path, "status", "--porcelain")
    if status.returncode == 0:
        described["dirty"] = bool(status.stdout.strip())
        described["dirty_files"] = len(status.stdout.strip().splitlines())

    counts = git(path, "rev-list", "--left-right", "--count", "@{u}...HEAD")
    if counts.returncode == 0 and counts.stdout.strip():
        behind, _, ahead = counts.stdout.strip().partition("\t")
        try:
            described["behind"] = int(behind)
            described["ahead"] = int(ahead)
            described["has_upstream"] = True
        except ValueError:
            pass

    if not described["remote"]:
        described.update(state="no_remote",
                         summary="no origin — commits stay on this machine")
    elif described["dirty"]:
        described.update(
            state="dirty",
            summary=f"{described.get('dirty_files', 0)} uncommitted change(s)")
    elif described["ahead"]:
        described.update(state="ahead",
                         summary=f"{described['ahead']} commit(s) not pushed")
    else:
        described.update(state="clean", summary="clean, nothing to push")
    return described


def repo_presets() -> list[dict[str, str]]:
    """Registered repositories in the shape the editor's ``x-presets`` uses,
    so ``repo_path`` becomes a choice instead of a path you retype."""
    return [
        {"label": f"{e.get('label', e.get('id'))} — {e.get('path', '')}",
         "value": str(e.get("path", ""))}
        for e in _load_raw()
    ]
