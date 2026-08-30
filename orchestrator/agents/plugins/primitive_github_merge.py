"""GitHubMergePrimitive — merge a pull request, when you have decided to.

Doug, 2026-08-25: *"could we have a node that does the merge? incase we want
to?"*

``github_pr`` deliberately stops at opening a request, and that was the right
default. This is the opt-in step past it — and because it is the one node
that can put unreviewed work on a default branch, it is built to refuse.

**Five refusals, each on by default:**

* **A draft is not merged.** ``github_pr`` opens drafts, so wiring this
  straight onto it does nothing until you say the work is ready. That is not
  an oversight — a graph that opens a draft and immediately merges it has
  simply written "merge" in two steps.
* **Failing or pending checks stop it.** Merging while CI is still running is
  merging on a guess.
* **Conflicts stop it.** ``mergeable`` must actually say so.
* **The head commit must still be the one we pushed** (``--match-head-commit``).
  If someone pushed to the branch in between, the thing being merged is not
  the thing that was tested.
* **Approval, if you ask for it.** Off by default because a solo repository
  has nobody to approve; on, it requires ``APPROVED``.

**``--admin`` is not offered.** It exists in ``gh`` and it bypasses branch
protection. A node that can overrule the rules a repository set for itself is
a node that will, one night, when nobody is watching.

Already-merged is reported as success rather than an error, so a rerun of a
graph is not a failure.
"""
from __future__ import annotations

import json
import logging
import shutil
import subprocess
from pathlib import Path
from typing import Any

from orchestrator.agents import register, with_schema_defaults
from orchestrator.paths import PATHS

logger = logging.getLogger(__name__)

_REPO_ROOT = PATHS.workspace_root
_METHODS = {"squash": "--squash", "merge": "--merge", "rebase": "--rebase"}

#: mergeStateStatus values that mean "not now". BEHIND is included because a
#: branch behind its base has not been tested against what it will become.
_BLOCKING_STATES = {"BLOCKED", "DIRTY", "BEHIND", "UNSTABLE"}


@register("primitive", "github_merge")
class GitHubMergePrimitive:
    """Merge the pull request an upstream node opened, if it is safe to."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "method": {
                    "type": "string",
                    "enum": sorted(_METHODS),
                    "default": "squash",
                    "description": (
                        "How to merge. squash keeps the base branch's history "
                        "one-commit-per-slice, which is usually what you want "
                        "from an agent's work."
                    ),
                },
                "require_ready": {
                    "type": "boolean",
                    "default": True,
                    "description": (
                        "Refuse to merge a draft. github_pr opens drafts, so "
                        "leaving this on means you must mark the work ready "
                        "before it can land."
                    ),
                },
                "require_checks": {
                    "type": "boolean",
                    "default": True,
                    "description": (
                        "Refuse while any check is failing or still running. "
                        "Merging mid-CI is merging on a guess."
                    ),
                },
                "require_approval": {
                    "type": "boolean",
                    "default": False,
                    "description": (
                        "Require an approving review. Off by default because "
                        "a solo repository has nobody to approve."
                    ),
                },
                "match_head": {
                    "type": "boolean",
                    "default": True,
                    "description": (
                        "Only merge if the branch still points at the commit "
                        "we pushed. If someone pushed in between, what would "
                        "be merged is not what was tested."
                    ),
                },
                "delete_branch": {
                    "type": "boolean",
                    "default": True,
                    "description": "Delete the branch after a successful merge.",
                },
                "timeout_s": {
                    "type": "integer",
                    "minimum": 5,
                    "default": 120,
                    "description": "Kill the gh call after this many seconds.",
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
                       "description": "False when nothing was merged."},
                "merged": {"type": "boolean",
                           "description": "False when it was already merged."},
                "url": {"type": "string", "description": "The pull request."},
                "method": {"type": "string", "description": "How it was merged."},
                "refused": {
                    "type": "string",
                    "description": "Which guard stopped it, when one did.",
                },
                "error": {"type": "string", "description": "Why nothing merged."},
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
        url, repo_path, commit = "", "", ""
        for value in (inputs or {}).values():
            payload = getattr(value, "output", value)
            if not isinstance(payload, dict):
                continue
            url = url or str(payload.get("url") or "")
            repo_path = repo_path or str(payload.get("repo_path") or "")
            commit = commit or str(payload.get("commit") or "")
        if not url:
            return {"ok": False,
                    "error": "no pull request upstream — wire this after github_pr"}

        repo = Path(repo_path).expanduser() if repo_path else _REPO_ROOT
        if not (repo / ".git").exists():
            return {"ok": False, "error": f"{repo} is not a git working tree"}
        if not shutil.which("gh"):
            return {"ok": False, "error": "gh is not on PATH, so nothing can be merged"}

        timeout_s = int(config.get("timeout_s", 120) or 120)
        state, error = _pr_state(repo, url, timeout_s)
        if error:
            return {"ok": False, "url": url, "error": error}

        # Idempotent: a rerun of a graph whose PR already landed is not a
        # failure, and must not try to merge it twice.
        if state.get("state") == "MERGED":
            return {"ok": True, "merged": False, "url": url,
                    "detail": "already merged"}
        if state.get("state") == "CLOSED":
            return {"ok": False, "url": url, "refused": "closed",
                    "error": "the pull request is closed"}

        refusal = _refusal(state, config, commit)
        if refusal:
            reason, detail = refusal
            logger.info("github_merge: refusing %s — %s", url, detail)
            return {"ok": False, "url": url, "refused": reason, "error": detail}

        method = str(config.get("method") or "squash")
        if method not in _METHODS:
            return {"ok": False, "url": url,
                    "error": f"unknown merge method {method!r}"}

        argv = ["gh", "pr", "merge", url, _METHODS[method]]
        if config.get("delete_branch", True):
            argv.append("--delete-branch")
        if config.get("match_head", True) and commit:
            argv += ["--match-head-commit", commit]

        try:
            proc = subprocess.run(
                argv, cwd=repo, capture_output=True, text=True,
                timeout=timeout_s, check=False, stdin=subprocess.DEVNULL,
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "url": url,
                    "error": f"gh pr merge timed out after {timeout_s}s"}
        except (OSError, subprocess.SubprocessError) as exc:
            return {"ok": False, "url": url,
                    "error": f"gh pr merge failed: {type(exc).__name__}: {exc}"}

        if proc.returncode != 0:
            tail = f"{proc.stderr}\n{proc.stdout}".strip()[-400:]
            return {"ok": False, "url": url, "refused": "gh",
                    "error": f"gh refused the merge: {tail}"}

        logger.info("github_merge: merged %s (%s)", url, method)
        return {
            "ok": True, "merged": True, "url": url, "method": method,
            "detail": f"merged {url} with {method}"
                      + (" and deleted the branch"
                         if config.get("delete_branch", True) else ""),
        }


# ── helpers ──────────────────────────────────────────────────────────


_FIELDS = ("state,isDraft,mergeable,mergeStateStatus,reviewDecision,"
           "statusCheckRollup,headRefOid,url")


def _pr_state(repo: Path, url: str, timeout_s: int) -> tuple[dict, str]:
    try:
        proc = subprocess.run(
            ["gh", "pr", "view", url, "--json", _FIELDS],
            cwd=repo, capture_output=True, text=True,
            timeout=timeout_s, check=False, stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return {}, "timed out asking gh about the pull request"
    except (OSError, subprocess.SubprocessError) as exc:
        return {}, f"could not ask gh about the pull request: {exc}"
    if proc.returncode != 0:
        return {}, (proc.stderr or proc.stdout).strip()[-300:]
    try:
        data = json.loads(proc.stdout or "{}")
    except ValueError:
        return {}, "gh returned something that was not JSON"
    return (data if isinstance(data, dict) else {}), ""


def _failing_checks(state: dict) -> list[str]:
    """Checks that are not a pass. Pending counts — still running is not green."""
    failing = []
    for check in state.get("statusCheckRollup") or []:
        if not isinstance(check, dict):
            continue
        verdict = str(check.get("conclusion") or check.get("state") or "").upper()
        status = str(check.get("status") or "").upper()
        name = str(check.get("name") or check.get("context") or "check")
        if status and status != "COMPLETED":
            failing.append(f"{name} ({status.lower()})")
        elif verdict and verdict not in ("SUCCESS", "NEUTRAL", "SKIPPED"):
            failing.append(f"{name} ({verdict.lower()})")
    return failing


def _refusal(state: dict, config: dict, commit: str) -> tuple[str, str] | None:
    """The first guard that says no, with something the user can act on."""
    if config.get("require_ready", True) and state.get("isDraft"):
        return "draft", (
            "the pull request is a draft — mark it ready, or set "
            "require_ready: false if you meant to merge drafts"
        )
    if str(state.get("mergeable") or "").upper() == "CONFLICTING":
        return "conflict", "the branch conflicts with its base"

    merge_state = str(state.get("mergeStateStatus") or "").upper()
    if config.get("require_checks", True):
        failing = _failing_checks(state)
        if failing:
            return "checks", "not every check has passed: " + ", ".join(failing[:5])
        if merge_state in _BLOCKING_STATES:
            return "blocked", (
                f"GitHub says the merge state is {merge_state.lower()} — "
                f"branch protection, or the branch is behind its base"
            )

    if config.get("require_approval", False):
        decision = str(state.get("reviewDecision") or "").upper()
        if decision != "APPROVED":
            return "approval", (
                f"require_approval is set and the review decision is "
                f"{decision.lower() or 'none yet'}"
            )

    if config.get("match_head", True) and commit:
        head = str(state.get("headRefOid") or "")
        if head and head != commit:
            return "moved", (
                f"the branch now points at {head[:8]}, not the {commit[:8]} "
                f"this run pushed — something else was pushed to it"
            )
    return None
