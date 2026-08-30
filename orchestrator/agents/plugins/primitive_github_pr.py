"""GitHubPrPrimitive — open a pull request for a pushed branch.

The last step of "a green commit comes back": the work is on a branch, and
this asks for it to be reviewed.

**It never merges anything.** It opens a pull request — a request. Merging
stays a human decision, which is the entire point of ending a loop here
rather than one step further.

Two behaviours worth knowing:

* **It is safe to re-run.** An existing open PR for the same head branch is
  reported and reused rather than erroring, so a retried graph does not
  litter a repository with duplicates.
* **Draft by default.** Work that arrived unattended should announce itself
  as unfinished until somebody says otherwise.

``gh`` holds the credential; this never sees one. If ``gh`` is missing or
logged out, that is reported as the reason rather than surfacing as a
mysterious non-zero exit.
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


@register("primitive", "github_pr")
class GitHubPrPrimitive:
    """Open (or find) a pull request for the branch a push just created."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "base": {
                    "type": "string",
                    "default": "",
                    "description": (
                        "Branch to merge into. Blank uses the repository's "
                        "own default branch, which is usually what you want."
                    ),
                },
                "title": {
                    "type": "string",
                    "default": "${slice_id}",
                    "description": "Pull request title.",
                },
                "body": {
                    "type": "string",
                    "format": "textarea",
                    "default": (
                        "Opened by ai-pitlane.\n\n"
                        "Slice: ${slice_id}\n"
                        "Work-order: ${task_md_path}\n"
                    ),
                    "description": "Pull request body. ${tokens} resolve from upstream.",
                },
                "draft": {
                    "type": "boolean",
                    "default": True,
                    "description": (
                        "Open as a draft. On, because work that arrived "
                        "unattended should say it is unfinished."
                    ),
                },
                "timeout_s": {
                    "type": "integer",
                    "minimum": 5,
                    "default": 90,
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
                "ok": {"type": "boolean", "description": "False when no PR exists."},
                "url": {"type": "string", "description": "The pull request URL."},
                "created": {"type": "boolean",
                            "description": "False when one already existed."},
                "branch": {"type": "string", "description": "Head branch."},
                "error": {"type": "string", "description": "Why no PR was opened."},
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
        upstream = _upstream_dicts(inputs)

        branch = ""
        repo_path = ""
        for payload in upstream:
            branch = branch or str(payload.get("branch") or "")
            repo_path = repo_path or str(payload.get("repo_path") or "")
        if not branch:
            return {"ok": False,
                    "error": "no branch upstream — wire this after git_push"}

        repo = Path(repo_path).expanduser() if repo_path else _REPO_ROOT
        if not (repo / ".git").exists():
            return {"ok": False, "error": f"{repo} is not a git working tree"}
        if not shutil.which("gh"):
            return {"ok": False,
                    "error": "gh is not on PATH, so no pull request can be opened"}

        timeout_s = int(config.get("timeout_s", 90) or 90)

        existing = _existing_pr(repo, branch, timeout_s)
        if existing:
            logger.info("github_pr: %s already has a PR: %s", branch, existing)
            return {"ok": True, "created": False, "url": existing,
                    "branch": branch, "detail": "a pull request was already open"}

        argv = ["gh", "pr", "create", "--head", branch,
                "--title", str(config.get("title") or branch),
                "--body", str(config.get("body") or "")]
        base = str(config.get("base") or "").strip()
        if base:
            argv += ["--base", base]
        if config.get("draft", True):
            argv.append("--draft")

        try:
            proc = subprocess.run(
                argv, cwd=repo, capture_output=True, text=True,
                timeout=timeout_s, check=False, stdin=subprocess.DEVNULL,
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "branch": branch,
                    "error": f"gh pr create timed out after {timeout_s}s"}
        except (OSError, subprocess.SubprocessError) as exc:
            return {"ok": False, "branch": branch,
                    "error": f"gh pr create failed: {type(exc).__name__}: {exc}"}

        output = f"{proc.stdout}\n{proc.stderr}".strip()
        url = _first_pr_url(output)
        if proc.returncode != 0 or not url:
            return {"ok": False, "branch": branch,
                    "error": f"gh pr create refused: {output[-400:]}"}

        logger.info("github_pr: opened %s", url)
        return {"ok": True, "created": True, "url": url, "branch": branch,
                "detail": f"opened {'draft ' if config.get('draft', True) else ''}PR {url}"}


# ── helpers ──────────────────────────────────────────────────────────


def _upstream_dicts(inputs: dict[str, Any]) -> list[dict]:
    payloads = []
    for value in (inputs or {}).values():
        payload = getattr(value, "output", value)
        if isinstance(payload, dict):
            payloads.append(payload)
    return payloads


def _existing_pr(repo: Path, branch: str, timeout_s: int) -> str:
    """The URL of an open PR for this branch, or "".

    Checked first so a retried graph reuses the pull request instead of
    littering the repository with duplicates.
    """
    try:
        proc = subprocess.run(
            ["gh", "pr", "list", "--head", branch, "--state", "open",
             "--json", "url"],
            cwd=repo, capture_output=True, text=True,
            timeout=timeout_s, check=False, stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if proc.returncode != 0:
        return ""
    try:
        entries = json.loads(proc.stdout or "[]")
    except ValueError:
        return ""
    for entry in entries:
        if isinstance(entry, dict) and entry.get("url"):
            return str(entry["url"])
    return ""


def _first_pr_url(text: str) -> str:
    for token in (text or "").split():
        if token.startswith("https://") and "/pull/" in token:
            return token
    return ""
