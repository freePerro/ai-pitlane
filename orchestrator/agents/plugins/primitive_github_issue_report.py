"""GitHubIssueReportPrimitive — answer where the request was made.

Doug asked what was missing, and one answer was that nothing tells you when a
run stopped: a halt wrote a markdown file you had to know to go and read.
"Come back to a labelled halt" only works if you come back *and look in the
right place*.

Once an issue is the way in, it is also the way out. GitHub already notifies
the person who filed it, on whatever device they read notifications on, so
the loop can reply there instead of this project inventing an inbox.

**It reports whatever happened, including nothing good.** A node that only
comments on success is a node that goes quiet exactly when you need it — so
a halt, a refused push and an empty run all get a comment, and the comment
says which.

Never fails the run. A comment that did not post must not turn work that
landed into a failure.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from orchestrator import github_issues
from orchestrator.agents import register, with_schema_defaults
from orchestrator.paths import PATHS

logger = logging.getLogger(__name__)

_REPO_ROOT = PATHS.workspace_root


@register("primitive", "github_issue_report")
class GitHubIssueReportPrimitive:
    """Comment the run's outcome back on the issue that started it."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "prefix": {
                    "type": "string",
                    "default": "**ai-pitlane**",
                    "description": (
                        "Opens every comment, so a reader can tell at a "
                        "glance that a machine wrote it."
                    ),
                },
                "only_on_failure": {
                    "type": "boolean",
                    "default": False,
                    "description": (
                        "Comment only when something went wrong. Off, "
                        "because silence on success is indistinguishable "
                        "from the loop never having run."
                    ),
                },
                "timeout_s": {
                    "type": "integer", "minimum": 5, "default": 60,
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
                       "description": "False only when the comment could not post."},
                "commented": {"type": "boolean",
                              "description": "False when there was no issue to answer."},
                "issue": {"type": "integer", "description": "Issue commented on."},
                "outcome": {"type": "string",
                            "description": "What the comment reported: ok or failed."},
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
        payloads = []
        for value in (inputs or {}).values():
            payload = getattr(value, "output", value)
            payloads.append(payload)

        issue_number = _find_issue(payloads)
        if not issue_number:
            # Not every run comes from an issue. That is not a failure — the
            # node simply has nobody to answer.
            return {"ok": True, "commented": False,
                    "detail": "this run did not come from a GitHub issue"}

        repo_path = ""
        for payload in payloads:
            if isinstance(payload, dict) and payload.get("repo_path"):
                repo_path = str(payload["repo_path"])
                break
        repo_dir = Path(repo_path).expanduser() if repo_path else _REPO_ROOT

        decision = _decision(payloads)
        failed = _failures(payloads)
        if config.get("only_on_failure", False) and not failed and not decision:
            return {"ok": True, "commented": False, "issue": issue_number,
                    "detail": "only_on_failure is set and nothing failed"}

        body = (_compose_decision(decision, str(config.get("prefix") or ""))
                if decision else
                _compose(payloads, failed, str(config.get("prefix") or "")))
        posted, detail = github_issues.comment(repo_dir, issue_number, body)
        if not posted:
            # Logged, not raised: the work already happened.
            logger.warning("could not comment on issue #%s: %s",
                           issue_number, detail)
            return {"ok": False, "commented": False, "issue": issue_number,
                    "error": f"the comment did not post: {detail}"}
        return {
            "ok": True, "commented": True, "issue": issue_number,
            "outcome": ("needs_decision" if decision
                        else "failed" if failed else "ok"),
            "detail": f"commented on issue #{issue_number}",
        }


# ── helpers ──────────────────────────────────────────────────────────


def _find_issue(payloads: list[Any]) -> int:
    """The issue number, from anything upstream carrying one.

    The picker passes a work-order's frontmatter through, which is where the
    materialiser put it.
    """
    for payload in payloads:
        if not isinstance(payload, dict):
            continue
        for source in (payload, payload.get("frontmatter") or {}):
            if not isinstance(source, dict):
                continue
            raw = source.get("issue")
            try:
                number = int(str(raw).strip())
            except (TypeError, ValueError):
                continue
            if number > 0:
                return number
    return 0


def _decision(payloads: list[Any]) -> dict[str, Any] | None:
    """decision_gate's output when it parked the order on questions.

    A question is not a failure to report as one: the implementer's own
    "no new commits" is *explained* by it, and listing both would tell the
    reader the run broke when it stopped exactly as designed.
    """
    for payload in payloads:
        if (isinstance(payload, dict)
                and payload.get("outcome") in ("needs_decision", "blocked")
                and payload.get("questions")):
            return payload
    return None


def _compose_decision(decision: dict[str, Any], prefix: str) -> str:
    lines = [prefix] if prefix else []
    if decision.get("outcome") == "blocked":
        lines.append("This work-order has been **blocked**: it came back with "
                     "questions a second time, which means it needs rewriting, "
                     "not another round of answers.\n")
    else:
        lines.append("This run stopped to ask. Nothing was committed; the "
                     "work-order is parked until these are answered.\n")
    for q in decision.get("questions") or []:
        if not isinstance(q, dict):
            continue
        lines.append(f"**{q.get('id', '?')}** — {str(q.get('question', '')).strip()}")
        for opt in q.get("options") or []:
            pick = " *(the implementer would pick this)*" \
                if opt == q.get("recommended") else ""
            lines.append(f"- {opt}{pick}")
        if q.get("recommended") and q.get("recommended") not in (q.get("options") or []):
            lines.append(f"- implementer's pick: {q['recommended']}")
        lines.append("")
    status = decision.get("status") or "needs_decision"
    name = Path(str(decision.get("task_md_path") or "")).name or "the work-order"
    lines.append(
        f"Answer in the dashboard's Work queue, or edit `## Decisions` in "
        f"`{name}` and set `status: pending`. It is `status: {status}` now."
    )
    return "\n".join(lines).strip()


def _failures(payloads: list[Any]) -> list[str]:
    """Everything upstream that said it failed, in its own words."""
    failed: list[str] = []
    for payload in payloads:
        if isinstance(payload, dict):
            if payload.get("ok") is False:
                failed.append(str(payload.get("error") or "a step reported ok=false"))
            continue
        if getattr(payload, "success", None) is False:
            failed.append(str(getattr(payload, "error", "") or "a step failed"))
        reason = getattr(payload, "reason", None)
        category = getattr(payload, "category", None)
        if category:
            failed.append(f"halt [{category}] {reason or ''}".strip())
    return failed


def _compose(payloads: list[Any], failed: list[str], prefix: str) -> str:
    """The comment. Short, and specific about what to do next."""
    lines = [prefix] if prefix else []

    if failed:
        lines.append("This run did **not** complete.\n")
        for reason in failed[:4]:
            lines.append(f"- {reason[:400]}")
        lines.append("\nThe work-order is still in the queue; nothing was merged.")
    else:
        lines.append("This run completed.\n")

    for payload in payloads:
        if not isinstance(payload, dict):
            continue
        if payload.get("url") and "/pull/" in str(payload["url"]):
            lines.append(f"- Pull request: {payload['url']}")
        if payload.get("branch"):
            lines.append(f"- Branch: `{payload['branch']}`")
        if payload.get("commit"):
            lines.append(f"- Commit: `{str(payload['commit'])[:8]}`")
        session = payload.get("session")
        if isinstance(session, dict) and session.get("model"):
            cost = session.get("run_cost_usd")
            lines.append(
                f"- Model: `{session['model']}`"
                + (f" · ${float(cost):.2f}" if cost else ""))

    for payload in payloads:
        if hasattr(payload, "commit_sha") and getattr(payload, "commit_sha", None):
            lines.append(f"- Commit: `{str(payload.commit_sha)[:8]}`")
        session = getattr(payload, "session", None)
        if isinstance(session, dict) and session.get("model"):
            cost = session.get("run_cost_usd")
            lines.append(
                f"- Model: `{session['model']}`"
                + (f" · ${float(cost):.2f}" if cost else ""))

    return "\n".join(lines).strip()
