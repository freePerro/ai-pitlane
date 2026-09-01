"""CliReviewReviewer — fresh-context adversarial review by a CLI agent.

Why this exists (2026-08-26): the only reviewer kinds that read a real diff
needed a local vLLM that is no longer on this machine, and the CLI vendors
(Claude Code, Codex) were only registered as *implementers* — whose contract
is "a new commit appeared", the opposite of what a reviewer should do. This
node runs the same CLIs read-only, in a fresh context that never saw the
implementer's reasoning, and returns a Verdict.

Two research facts shape it:

* Anthropic's Claude Code guidance: a reviewer in a fresh context "won't be
  biased toward code it just wrote", and a reviewer prompted to find gaps
  will manufacture them unless scoped to correctness.
* Panickssery et al. 2024 (arXiv:2404.13076): LLM evaluators recognise and
  favour their own generations. Put a *different* vendor on one of the two
  review nodes — the ``cli_cmd`` presets make that a one-field change.

A Verdict never fails a node on its own (graph_runtime consults ``ok`` /
``success``, not verdicts), so pair this with a ``python_script`` gate that
turns the verdict into ``ok``. Fail-closed: no sha, no diff, a timeout, an
unparseable reply, a reply that carries two different verdicts, or a vendor
error all return ``blocked``.
"""
from __future__ import annotations

import json
import logging
import re
import subprocess
import time
from pathlib import Path
from typing import Any

from orchestrator.agents import FindingsReport, Verdict, register
from orchestrator.agents.node_session import parse_claude_result
from orchestrator.agents.protocols import Reviewer

logger = logging.getLogger(__name__)

# Read-only by construction: the tool list has no Edit/Write, the Bash
# allowlist admits only git inspection, and --setting-sources project skips
# the user's own hooks (merge gates, autofix hooks) that have no business in
# a review. --bare is NOT used: on claude 2.1.246 it also skips the
# credential store and reports "Not logged in".
#
# The deny rule closes the one write path the allowlist leaves open:
# ``git show/diff/log --output=<file>`` writes a file through a flag, not a
# redirect, so the redirect check never sees it — Anthropic's own wildcard
# table lists ``git log --output=<file> main`` as MATCHED by
# ``Bash(git log * main)``. Deny rules take precedence over allow rules
# (code.claude.com/docs/en/permissions, "Manage permissions", read 2026-08-28).
_CLAUDE_REVIEW_CMD = [
    "claude", "--print", "--output-format", "json",
    "--setting-sources", "project",
    "--tools", "Read,Grep,Glob,Bash",
    "--allowedTools",
    "Read,Grep,Glob,Bash(git show *),Bash(git diff *),Bash(git log *),Bash(git grep *)",
    "--disallowedTools", "Bash(git *--output*)",
]
# codex exec without --approve-for-me runs in its read-only sandbox.
_CODEX_REVIEW_CMD = ["codex", "exec", "--skip-git-repo-check"]

_DEFAULT_PROTOCOL = (
    "You are an ADVERSARIAL reviewer of one commit. Your default stance is "
    "refusal: try to refute the change against the work-order's acceptance "
    "criteria. Flag only gaps that affect correctness or the stated "
    "requirements — style preferences and speculative edge cases are not "
    "findings. If you tried to refute it and failed, say accept.\n"
    'Return STRICT JSON only, as the last thing you print: '
    '{"verdict": "accept"|"redo"|"blocked", "reason": "<one specific sentence>"}'
)

_JSON_RE = re.compile(r"\{[^{}]*\"verdict\"[^{}]*\}", re.DOTALL)


@register("reviewer", "cli_review")
class CliReviewReviewer(Reviewer):
    """Fresh-context adversarial review of a commit by a CLI agent (read-only)."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "cli_cmd": {
                    "type": "array",
                    "items": {"type": "string"},
                    "default": list(_CLAUDE_REVIEW_CMD),
                    "description": (
                        "Command prefix. The prompt is fed on stdin for claude "
                        "and appended as the last argument otherwise. Pick a "
                        "DIFFERENT vendor from the implementer on at least one "
                        "review node: LLM judges favour their own output."
                    ),
                    "x-presets": [
                        {"label": "Claude Code — read-only reviewer (default)",
                         "value": list(_CLAUDE_REVIEW_CMD)},
                        {"label": "Claude Code — read-only reviewer, Sonnet",
                         "value": list(_CLAUDE_REVIEW_CMD) + ["--model", "sonnet"]},
                        {"label": "OpenAI Codex — exec, read-only sandbox",
                         "value": list(_CODEX_REVIEW_CMD)},
                    ],
                },
                "review_protocol": {
                    "type": "string",
                    "format": "textarea",
                    "default": _DEFAULT_PROTOCOL,
                    "description": "System-style instructions handed to the reviewer "
                                   "above the work-order and the diff.",
                },
                "repo_path": {
                    "type": "string",
                    "description": "Repository holding the commit (normally the "
                                   "project default). The CLI runs with this as cwd "
                                   "so it can read surrounding code.",
                },
                "timeout_s": {
                    "type": "integer", "minimum": 30, "default": 600,
                    "description": "Kill the review after this many seconds; a "
                                   "timeout is a blocked verdict, not a pass.",
                },
                "max_diff_bytes": {
                    "type": "integer", "minimum": 1000, "default": 60000,
                    "description": "Cap on inlined diff body. The reviewer can read "
                                   "the rest from the repo itself.",
                },
            },
            "additionalProperties": False,
        }

    def __init__(
        self,
        cli_cmd: list[str] | None = None,
        review_protocol: str = _DEFAULT_PROTOCOL,
        repo_path: str | None = None,
        timeout_s: int = 600,
        max_diff_bytes: int = 60000,
    ) -> None:
        self.cli_cmd = list(cli_cmd) if cli_cmd else list(_CLAUDE_REVIEW_CMD)
        self.review_protocol = review_protocol or _DEFAULT_PROTOCOL
        self.repo_path = Path(repo_path) if repo_path else None
        self.timeout_s = int(timeout_s)
        self.max_diff_bytes = int(max_diff_bytes)

    # ── entry points ─────────────────────────────────────────────────────

    def review(
        self,
        head_sha: str,
        task_md_path: Path,
        scan_results: list[FindingsReport] | None = None,
    ) -> Verdict:
        return self._review(head_sha, task_md_path)

    def review_with_inputs(
        self,
        head_sha: str,
        task_md_path: Path,
        scan_results: list[FindingsReport] | None,
        inputs: dict[str, Any],
    ) -> Verdict:
        """Preferred by the runtime. ``${commit_sha}`` cannot resolve from an
        implementer's dataclass output, so the sha is taken from upstream
        outputs here: the first one carrying a truthy ``commit_sha``."""
        sha = head_sha if head_sha and head_sha != "HEAD" else ""
        task = task_md_path
        for up in (inputs or {}).values():
            out = getattr(up, "output", None)
            candidate = _field(out, "commit_sha")
            if candidate and not sha:
                sha = str(candidate)
            tmd = _field(out, "task_md_path")
            if tmd and (not task or str(task) == "/dev/null"):
                task = Path(str(tmd))
        return self._review(sha, task)

    # ── the work ─────────────────────────────────────────────────────────

    def _review(self, sha: str, task_md_path: Path | None) -> Verdict:
        if not self.repo_path:
            return _blocked("cli_review: repo_path is not set")
        if not sha or sha == "HEAD":
            return _blocked("cli_review: no commit_sha received from the implementer")
        try:
            stat = _git(self.repo_path, "show", "--stat", "--format=%h %s%n%b", sha)
            diff = _git(self.repo_path, "show", "-p", "--no-color", "--format=", sha)
        except RuntimeError as exc:
            return _blocked(f"cli_review: git show failed at {sha[:10]}: {exc}")
        if not diff.strip():
            return _blocked("cli_review: empty diff at the commit")

        task_body = ""
        if task_md_path and str(task_md_path) != "/dev/null":
            try:
                task_body = Path(task_md_path).read_text(encoding="utf-8")
            except OSError as exc:
                task_body = f"(work-order unreadable: {exc})"

        body = diff[: self.max_diff_bytes]
        truncated = len(diff) > self.max_diff_bytes
        prompt = (
            f"{self.review_protocol}\n\n"
            f"The repository is your working directory; read any file you need "
            f"for context, but change nothing.\n\n"
            f"## Work-order\n{task_body or '(none supplied)'}\n\n"
            f"## Commit {sha}\n{stat}\n\n"
            f"## Diff{' (truncated — read the rest with git show)' if truncated else ''}\n"
            f"{body}\n"
        )

        t0 = time.monotonic()
        is_claude = Path(self.cli_cmd[0]).name == "claude"
        argv = list(self.cli_cmd) if is_claude else list(self.cli_cmd) + [prompt]
        try:
            proc = subprocess.run(
                argv, cwd=self.repo_path, input=prompt if is_claude else None,
                stdin=None if is_claude else subprocess.DEVNULL,
                capture_output=True, text=True, timeout=self.timeout_s, check=False,
            )
        except subprocess.TimeoutExpired:
            return _blocked(f"cli_review: reviewer timed out after {self.timeout_s}s")
        except (OSError, subprocess.SubprocessError) as exc:
            return _blocked(f"cli_review: could not run {argv[0]}: {exc}")
        elapsed = round(time.monotonic() - t0, 1)

        text, cost = proc.stdout or "", 0.0
        if is_claude:
            meta = parse_claude_result(text)
            payload = _last_json_object(text) or {}
            if payload.get("is_error"):
                return _blocked(f"cli_review: claude reported an error: "
                                f"{str(payload.get('result'))[:200]}")
            text = str(payload.get("result") or "")
            cost = float(payload.get("total_cost_usd") or 0.0)
            model = meta.get("model") or next(iter(payload.get("modelUsage") or {}), "")
        else:
            model = argv[0]
        if proc.returncode != 0 and not text.strip():
            return _blocked(f"cli_review: {argv[0]} exited {proc.returncode}: "
                            f"{(proc.stderr or '').strip()[-300:]}")

        data = _parse_verdict(text)
        if data is None:
            return _blocked(f"cli_review: no verdict JSON in the reply: {text.strip()[-240:]}")
        verdict = str(data.get("verdict", "blocked")).strip().lower()
        if verdict not in ("accept", "redo", "blocked"):
            verdict = "blocked"
        reason = str(data.get("reason") or "").strip() or "(no reason given)"
        out = Verdict(
            verdict=verdict,
            reason=f"[{model or argv[0]}, {elapsed}s] {reason}",
            usage={
                "model": model or argv[0],
                "provider": "claude-cli" if is_claude else f"{argv[0]}-cli",
                "input_tokens": None,
                "output_tokens": None,
                "finish_reason": "",
                "cost_usd": cost,
                "source": "cli",
            },
        )
        # graph_runtime._actual_cost reads ``cost_usd`` so a dollar cap can see
        # this node; codex reports no cost through exec, so it stays 0.0. Kept
        # beside the ``usage`` field for older callers; the field is what
        # reaches state.json (an attribute set here never did — ``asdict``).
        out.cost_usd = cost  # type: ignore[attr-defined]
        return out


# ── helpers ──────────────────────────────────────────────────────────────

def _blocked(reason: str) -> Verdict:
    logger.warning(reason)
    return Verdict(verdict="blocked", reason=reason)


def _field(obj: Any, name: str) -> Any:
    if obj is None:
        return None
    if isinstance(obj, dict):
        return obj.get(name)
    return getattr(obj, name, None)


def _git(repo: Path, *args: str) -> str:
    """``git`` in the target repo; every way it can fail is a RuntimeError,
    which ``_review`` turns into a blocked verdict. Until 2026-08-28 a hung
    ``git show -p`` raised TimeoutExpired past the caller and the node
    errored instead — the docstring's "a timeout is blocked" was only true
    for the reviewer CLI."""
    try:
        p = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True,
                           timeout=30, check=False)
    except subprocess.TimeoutExpired:
        raise RuntimeError("git timed out after 30s") from None
    except OSError as exc:
        raise RuntimeError(f"git could not run: {exc}") from None
    if p.returncode != 0:
        raise RuntimeError(p.stderr.strip()[:200])
    return p.stdout


_VERDICT_WORD_RE = re.compile(r'"verdict"\s*:\s*"(accept|redo|blocked)"', re.I)
_REASON_RE = re.compile(r'"reason"\s*:\s*"(.*?)"\s*}', re.S)


def _parse_verdict(text: str) -> dict | None:
    """The verdict object, however the model wrapped it — or None when the
    reply carries more than one answer.

    Strict JSON first. Then ``strict=False`` (raw newlines inside the reason
    string — a real reviewer wrote a two-line sentence and the first real run
    turned its *accept* into *blocked*). Then a regex that only needs the
    ``"verdict": "<word>"`` pair, so an unescaped quote in the prose cannot
    hide the decision.

    Fail-closed, both ways. A text with no verdict word is ``None``. So is a
    text whose verdict fragments DISAGREE: two parseable objects saying
    different things, or — when nothing parses — the protocol's own template
    echoed back (it contains ``"verdict": "accept"``) beside a malformed
    real answer. Until 2026-08-28 the first case took the last object and
    the second took the FIRST word, so a reviewer quoting what it would not
    say, or quoting the template, was read as *accept*.
    """
    parsed: list[dict] = []
    for candidate in _JSON_RE.findall(text):
        for strict in (True, False):
            try:
                obj = json.loads(candidate, strict=strict)
            except ValueError:
                continue
            if isinstance(obj, dict) and "verdict" in obj:
                parsed.append(obj)
            break
    if parsed:
        if len({str(o.get("verdict", "")).strip().lower() for o in parsed}) > 1:
            return None
        return parsed[-1]
    found = list(_VERDICT_WORD_RE.finditer(text))
    if not found or len({m.group(1).lower() for m in found}) > 1:
        return None
    m = found[-1]
    r = _REASON_RE.search(text[m.start():])
    return {"verdict": m.group(1).lower(),
            "reason": (r.group(1).strip() if r else text[m.end():m.end() + 300].strip())}


def _last_json_object(text: str) -> dict | None:
    for line in reversed((text or "").strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    return obj
            except ValueError:
                continue
    return None
