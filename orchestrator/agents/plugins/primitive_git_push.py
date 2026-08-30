"""GitPushPrimitive — put a green run's commit on the remote.

Doug, 2026-08-25: *"a way for it to connect and commit to github and
different repositories"*. Committing already worked; nothing pushed.

**It pushes ``HEAD`` to a named remote branch and touches no local branch.**

    git push origin HEAD:refs/heads/<branch>

That refspec is the whole safety design. The implementer commits on whatever
branch is checked out — usually ``main`` — and the tempting alternatives are
both bad: creating and switching branches underneath a working tree the user
may have open, or pushing straight to ``main``. Pushing ``HEAD`` to a *new*
remote branch does neither. Nothing local moves, and the work arrives
somewhere a human can review it.

The consequence, stated plainly because it will surprise someone: your local
``main`` still carries the commit and now differs from ``origin/main`` until
the branch is merged. That is honest — the work exists locally and remotely,
in one place each.

Three refusals, all deliberate:

* **Never ``--force``.** There is no config for it. A force-push from an
  unattended loop is how history disappears.
* **The default branch is refused** unless ``allow_default_branch`` is set.
  Pushing an agent's commit straight to ``main`` should be a decision
  somebody typed, not a default.
* **A dirty working tree is reported, not swept up.** Uncommitted changes
  are not part of the commit being pushed, and quietly committing them is
  how unrelated work ends up in somebody's pull request.
"""
from __future__ import annotations

import logging
import re
import subprocess
from pathlib import Path
from typing import Any

from orchestrator.agents import register, with_schema_defaults
from orchestrator.paths import PATHS

logger = logging.getLogger(__name__)

_REPO_ROOT = PATHS.workspace_root
_DEFAULT_BRANCHES = {"main", "master", "trunk"}
#: git refuses much of this itself, but a clear refusal beats git's.
_BAD_BRANCH = re.compile(r"(^[-.]|\.\.|[~^:?*\[\]\\ ]|@\{|/$|\.lock$)")


@register("primitive", "git_push")
class GitPushPrimitive:
    """Push the current commit to a branch on the remote."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "branch": {
                    "type": "string",
                    "default": "${slice_id}",
                    "description": (
                        "Remote branch to create or update. ${slice_id} "
                        "resolves from the work-order picker, so each slice "
                        "gets its own branch."
                    ),
                },
                "remote": {
                    "type": "string",
                    "default": "origin",
                    "description": "Which remote to push to.",
                },
                "allow_default_branch": {
                    "type": "boolean",
                    "default": False,
                    "description": (
                        "Permit pushing to main/master/trunk. Off, because an "
                        "agent's commit landing on the default branch "
                        "unattended should be something you chose."
                    ),
                },
                "skip_if_no_new_commits": {
                    "type": "boolean",
                    "default": True,
                    "description": (
                        "Report ok and do nothing when the remote already has "
                        "this commit, instead of failing a rerun."
                    ),
                },
                "timeout_s": {
                    "type": "integer",
                    "minimum": 5,
                    "default": 120,
                    "description": "Kill the push after this many seconds.",
                },
            },
            "additionalProperties": False,
        }

    @classmethod
    def output_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "ok": {"type": "boolean",
                       "description": "False when nothing was pushed."},
                "branch": {"type": "string",
                           "description": "The remote branch that now holds the commit."},
                "remote": {"type": "string", "description": "Remote pushed to."},
                "repo_path": {
                    "type": "string",
                    "description": (
                        "The repository that was pushed, so a downstream "
                        "github_pr knows where to open the request."
                    ),
                },
                "commit": {"type": "string", "description": "The sha that was pushed."},
                "pushed": {"type": "boolean",
                           "description": "False when the remote already had it."},
                "error": {"type": "string", "description": "Why nothing was pushed."},
            },
        }

    def run(
        self,
        inputs: dict[str, Any],
        execution_context: Any,
        config: dict,
    ) -> dict[str, Any]:
        # A primitive gets a raw dict, so nothing has applied what
        # config_schema declares. Without this the defaults are prose.
        config = with_schema_defaults(type(self), config)
        repo, error = _resolve_repo(inputs, execution_context)
        if error:
            return {"ok": False, "error": error}

        remote = str(config.get("remote") or "origin").strip()
        timeout_s = int(config.get("timeout_s", 120) or 120)

        branch = str(config.get("branch") or "").strip()
        if not branch:
            return {"ok": False, "error": "no branch name configured"}
        if "${" in branch:
            # An unresolved token means nothing wired into this node emits it.
            # The tempting fallback — use the checked-out branch — is exactly
            # the accident worth preventing: that branch is usually main, and
            # a graph would push there without anyone having asked. Refuse,
            # and name the wiring that is missing.
            return {
                "ok": False,
                "error": (
                    f"branch is still {branch!r} — nothing wired into this "
                    f"node emits that value. Connect the work-order picker to "
                    f"it, or set a literal branch name."
                ),
            }

        if _BAD_BRANCH.search(branch):
            return {"ok": False, "error": f"{branch!r} is not a usable branch name"}
        if branch in _DEFAULT_BRANCHES and not config.get("allow_default_branch"):
            return {
                "ok": False,
                "error": (
                    f"refusing to push to {branch!r}: set allow_default_branch "
                    f"if that is really what you want"
                ),
            }

        head = _git(repo, "rev-parse", "HEAD")
        if head.returncode != 0:
            return {"ok": False, "error": f"could not read HEAD in {repo}"}
        commit = head.stdout.strip()

        status = _git(repo, "status", "--porcelain")
        dirty = len([ln for ln in status.stdout.splitlines() if ln.strip()])

        if config.get("skip_if_no_new_commits", True):
            existing = _git(repo, "ls-remote", "--heads", remote,
                            f"refs/heads/{branch}", timeout=timeout_s)
            if existing.returncode == 0 and existing.stdout.strip().startswith(commit):
                return {
                    "ok": True, "pushed": False, "branch": branch,
                    "remote": remote, "commit": commit, "repo_path": str(repo),
                    "detail": f"{remote}/{branch} already has {commit[:8]}",
                    "dirty_files": dirty,
                }

        try:
            proc = _git(repo, "push", remote, f"HEAD:refs/heads/{branch}",
                        timeout=timeout_s)
        except subprocess.TimeoutExpired:
            return {"ok": False, "branch": branch, "remote": remote,
                    "error": f"push timed out after {timeout_s}s"}
        if proc.returncode != 0:
            tail = (proc.stderr or proc.stdout or "").strip()[-400:]
            return {"ok": False, "branch": branch, "remote": remote,
                    "commit": commit, "error": f"push refused: {tail}"}

        logger.info("git_push: %s -> %s/%s", commit[:8], remote, branch)
        return {
            "ok": True, "pushed": True, "branch": branch, "remote": remote,
            "commit": commit, "repo_path": str(repo), "dirty_files": dirty,
            "detail": (
                f"pushed {commit[:8]} to {remote}/{branch}"
                + (f" · {dirty} uncommitted file(s) left behind, as they should be"
                   if dirty else "")
            ),
        }


# ── helpers ──────────────────────────────────────────────────────────


def _git(repo: Path, *args: str, timeout: int = 30):
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, timeout=timeout, check=False,
        stdin=subprocess.DEVNULL,
    )


def _resolve_repo(inputs: dict, execution_context: Any) -> tuple[Path, str | None]:
    """Which repository to push. Same precedence the implementers use.

    A primitive gets no ``beacon_state``, so ``repo_path`` is read from
    upstream output — the picker emits it — then from the execution context,
    then the platform repo.
    """
    for value in (inputs or {}).values():
        payload = getattr(value, "output", value)
        if isinstance(payload, dict) and payload.get("repo_path"):
            candidate = Path(str(payload["repo_path"])).expanduser()
            break
    else:
        target = getattr(execution_context, "target_repo", None)
        candidate = Path(str(target)) if target else _REPO_ROOT

    if not candidate.is_absolute():
        return candidate, f"repo_path {candidate} is not absolute"
    if not (candidate / ".git").exists():
        return candidate, f"{candidate} is not a git working tree"
    return candidate, None
