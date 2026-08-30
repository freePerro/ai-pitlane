"""Repositories and the GitHub connection behind them.

Doug, 2026-08-25: *"do we have a way for it to connect and commit to github
and different repositories with a way to handle the connection."*

Committing into another repository already worked. What was missing was
everything around it: no memory of which repositories those are, no way to
see whether one has a remote or could be pushed to, and no way to add one
without leaving the app.

**We never hold a GitHub credential.** ``gh`` does, and git reaches it
through the ``gh auth git-credential`` helper the user already has
configured. This module asks ``gh`` what it knows and reports the answer.
Storing our own token would create a second place for one to leak from, and
buy nothing the helper does not already give.

Reaching the network is always explicit. Listing repositories is a local
read — ``ahead``/``behind`` come from the last fetch, and saying so is more
honest than a number that silently ages. ``test`` does a real ``ls-remote``.
"""
from __future__ import annotations

import json
import logging
import shutil
import subprocess
from pathlib import Path
from typing import Any

from orchestrator import repo_store

logger = logging.getLogger(__name__)

_GH_TIMEOUT_S = 30
_NETWORK_TIMEOUT_S = 45
_CLONE_TIMEOUT_S = 600


def _json(status: int, payload: dict) -> tuple[int, dict, bytes]:
    body = json.dumps(payload).encode("utf-8")
    return status, {
        "Content-Type": "application/json",
        "Content-Length": str(len(body)),
    }, body


def _gh(*args: str, timeout: int = _GH_TIMEOUT_S):
    return subprocess.run(
        ["gh", *args], capture_output=True, text=True,
        timeout=timeout, check=False, stdin=subprocess.DEVNULL,
    )


def github_status() -> dict[str, Any]:
    """What ``gh`` says about itself. Read-only; cannot log anybody out.

    The token is never read — only the account, the scopes and whether git
    will be able to use it. ``gh auth status`` prints a masked token by
    design and even that is not carried through.
    """
    if not shutil.which("gh"):
        return {
            "state": "missing", "summary": "gh is not on PATH",
            "detail": "Install the GitHub CLI to push or open pull requests.",
        }
    try:
        proc = _gh("auth", "status")
    except (OSError, subprocess.SubprocessError) as exc:
        return {"state": "unknown", "summary": f"could not ask gh: {exc}",
                "detail": "gh auth status"}

    text = f"{proc.stdout}\n{proc.stderr}"
    if proc.returncode != 0 or "not logged" in text.lower():
        return {"state": "logged_out", "summary": "not logged in to GitHub",
                "detail": "Press Log in, or run: gh auth login"}

    account, scopes = None, ""
    for line in text.splitlines():
        stripped = line.strip()
        if "Logged in to" in stripped and " account " in stripped:
            account = stripped.split(" account ", 1)[1].split(" ")[0]
        if stripped.startswith("- Token scopes:"):
            scopes = stripped.split(":", 1)[1].strip()

    # A token without `repo` cannot push to a private repository, and finding
    # that out mid-run is the expensive way.
    can_write = "repo" in scopes
    return {
        "state": "ok" if can_write else "limited",
        "summary": f"logged in as {account}" if account else "logged in",
        "detail": (f"scopes: {scopes}" if scopes else "")
                  + ("" if can_write else " — no 'repo' scope, so pushing to "
                                          "a private repo will fail"),
        "account": account,
        "scopes": scopes,
        "git_helper": _git_helper_summary(),
    }


def _git_helper_summary() -> str:
    """How git will authenticate a push, in one line.

    Worth surfacing: a logged-in ``gh`` and a git that cannot reach it are
    two different problems with the same symptom.
    """
    proc = subprocess.run(
        ["git", "config", "--get-urlmatch", "credential.helper",
         "https://github.com"],
        capture_output=True, text=True, timeout=10, check=False,
    )
    helper = proc.stdout.strip()
    if not helper:
        return "git has no credential helper for github.com — pushes may prompt"
    if "gh auth" in helper:
        return "git authenticates through gh"
    # Only the program, never the arguments. A helper is a command line, and
    # a hand-rolled one can carry a token in an argument
    # (`!echo password=ghp_...`). Naming the program is enough to debug with
    # and cannot repeat a secret back.
    program = helper.lstrip("!").split()[0] if helper.split() else "?"
    return f"git credential helper: {program.rsplit('/', 1)[-1]}"


def list_repositories() -> tuple[int, dict, bytes]:
    """GET /api/repositories — the register, plus the GitHub connection."""
    described = [repo_store.describe(e) for e in repo_store.list_repositories()]
    return _json(200, {
        "github": github_status(),
        "repositories": described,
        "store": str(repo_store.store_path()),
    })


def add_repository(body: dict) -> tuple[int, dict, bytes]:
    """POST /api/repositories/add — register a checkout already on disk."""
    try:
        entry = repo_store.add_repository(
            str((body or {}).get("path") or ""),
            str((body or {}).get("label") or ""),
        )
    except repo_store.RepoError as exc:
        return _json(400, {"error": str(exc)})
    except OSError as exc:
        return _json(500, {"error": f"could not write the repository store: {exc}"})
    return _json(200, {
        "ok": True,
        "repository": repo_store.describe(entry),
        "next": "Registered. It is now offered wherever a repo_path is set.",
    })


def remove_repository(body: dict) -> tuple[int, dict, bytes]:
    """POST /api/repositories/remove — forget one. Nothing is deleted."""
    identifier = str((body or {}).get("id") or "").strip()
    try:
        removed = repo_store.remove_repository(identifier)
    except OSError as exc:
        return _json(500, {"error": f"could not write the repository store: {exc}"})
    if not removed:
        return _json(404, {"error": f"no repository called {identifier!r}"})
    return _json(200, {
        "ok": True,
        "next": "Unregistered. Nothing on disk was touched.",
    })


def test_repository(body: dict) -> tuple[int, dict, bytes]:
    """POST /api/repositories/test — can we actually reach the remote?

    ``git ls-remote`` is the honest question: it authenticates exactly as a
    push would, without writing anything. A repository that lists fine but
    cannot be pushed is possible (branch protection), and the reply says so
    rather than promising more than it checked.
    """
    identifier = str((body or {}).get("id") or "").strip()
    entry = next((e for e in repo_store.list_repositories()
                  if e.get("id") == identifier), None)
    if entry is None:
        return _json(404, {"error": f"no repository called {identifier!r}"})

    described = repo_store.describe(entry)
    if described["state"] in ("missing", "not_git"):
        return _json(200, {"id": identifier, "tested": True,
                           "state": described["state"],
                           "summary": described["summary"], "detail": ""})
    if not described["remote"]:
        return _json(200, {
            "id": identifier, "tested": True, "state": "no_remote",
            "summary": "no origin remote",
            "detail": "Commits will stay on this machine. Add one with "
                      "`git remote add origin <url>`.",
        })

    path = Path(described["path"])
    try:
        proc = repo_store.git(path, "ls-remote", "--heads", "origin",
                              timeout=_NETWORK_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return _json(200, {"id": identifier, "tested": True, "state": "error",
                           "summary": "timed out reaching the remote",
                           "detail": described["remote"]})
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip()[-300:]
        state = "auth_failed" if any(
            marker in tail.lower()
            for marker in ("authentication", "permission denied", "403", "could not read")
        ) else "unreachable"
        return _json(200, {"id": identifier, "tested": True, "state": state,
                           "summary": "the remote refused",
                           "detail": tail})
    branches = len([ln for ln in proc.stdout.splitlines() if ln.strip()])
    return _json(200, {
        "id": identifier, "tested": True, "state": "ok",
        "summary": "remote reachable, credentials accepted",
        "detail": f"{branches} branch(es) on origin · {described['remote']}",
    })


def list_github_repositories(limit: int = 60) -> tuple[int, dict, bytes]:
    """GET /api/repositories/github — what you could clone."""
    if not shutil.which("gh"):
        return _json(400, {"error": "gh is not on PATH"})
    try:
        proc = _gh("repo", "list", "--limit", str(int(limit)), "--json",
                   "nameWithOwner,isPrivate,defaultBranchRef,updatedAt")
    except (OSError, subprocess.SubprocessError) as exc:
        return _json(500, {"error": f"gh failed: {exc}"})
    if proc.returncode != 0:
        return _json(400, {"error": (proc.stderr or proc.stdout).strip()[:300]})
    try:
        entries = json.loads(proc.stdout or "[]")
    except ValueError:
        return _json(500, {"error": "gh returned something that was not JSON"})

    registered = {e.get("path") for e in repo_store.list_repositories()}
    items = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        items.append({
            "full_name": entry.get("nameWithOwner"),
            "private": bool(entry.get("isPrivate")),
            "default_branch": (entry.get("defaultBranchRef") or {}).get("name"),
            "updated_at": entry.get("updatedAt"),
        })
    return _json(200, {"repositories": items, "registered_paths": sorted(registered)})


def clone_repository(body: dict) -> tuple[int, dict, bytes]:
    """POST /api/repositories/clone — clone from GitHub and register it.

    Refuses to clone over an existing directory. Overwriting somebody's work
    because two repositories share a name is not a risk worth taking for the
    convenience of not asking.
    """
    full_name = str((body or {}).get("full_name") or "").strip()
    parent_raw = str((body or {}).get("parent") or "").strip()
    if not full_name or "/" not in full_name:
        return _json(400, {"error": "expected an owner/name, e.g. freePerro/ai-pitlane"})
    if not shutil.which("gh"):
        return _json(400, {"error": "gh is not on PATH"})

    parent = Path(parent_raw).expanduser() if parent_raw else Path.home() / "Desktop"
    if not parent.is_absolute():
        return _json(400, {"error": f"{parent_raw!r} is not an absolute path"})
    if not parent.is_dir():
        return _json(400, {"error": f"{parent} is not a directory"})

    destination = parent / full_name.split("/", 1)[1]
    if destination.exists():
        return _json(400, {
            "error": f"{destination} already exists — register it instead, "
                     f"or clone somewhere else",
        })

    try:
        proc = _gh("repo", "clone", full_name, str(destination),
                   timeout=_CLONE_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return _json(500, {"error": "the clone timed out"})
    except (OSError, subprocess.SubprocessError) as exc:
        return _json(500, {"error": f"gh failed: {exc}"})
    if proc.returncode != 0:
        return _json(400, {"error": (proc.stderr or proc.stdout).strip()[:400]})

    try:
        entry = repo_store.add_repository(str(destination))
    except repo_store.RepoError as exc:
        # Cloned but not registered is a strange half-state; say so plainly
        # rather than reporting a clean success.
        return _json(200, {
            "ok": True, "cloned_to": str(destination),
            "next": f"Cloned, but not registered: {exc}",
        })
    logger.info("cloned %s to %s", full_name, destination)
    return _json(200, {
        "ok": True,
        "cloned_to": str(destination),
        "repository": repo_store.describe(entry),
        "next": f"Cloned to {destination} and registered.",
    })
