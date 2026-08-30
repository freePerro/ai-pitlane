"""ClaudeCliImplementer — invoke the `claude --print` CLI to execute
a bounded task and return the resulting commit SHA.

Registered as kind ``"claude_cli"``. Phase 2 wraps the existing
dispatch pattern the watcher uses (``claude --print
--dangerously-skip-permissions <prompt>``). The wrapper is thin —
config-derived prompt template, explicit-staging git-add
enforcement, SHA capture, timeout.

The class does NOT flip the main beacon itself — that's the mode's
job. The class just executes the task and reports the outcome.
"""
from __future__ import annotations

import json
import logging
import subprocess
import time
from pathlib import Path
from typing import Any

from orchestrator.agents import (
    Implementer,
    ImplementerResult,
    register,
)
from orchestrator.agents.node_identity import (
    INSTRUCTIONS_FILE_SCHEMA,
    INSTRUCTIONS_SCHEMA,
    resolve_instructions,
)
from orchestrator.agents.node_session import (
    RESET_SESSION_SCHEMA,
    SESSION_MODE_SCHEMA,
    VALID_SESSION_MODES,
    NodeSession,
    load_session,
    agent_message,
    closing_message,
    parse_claude_result,
    record_run,
    save_session,
)
from orchestrator.agents.target_repo import resolve_target_repo
from orchestrator.paths import PATHS

logger = logging.getLogger(__name__)

_REPO_ROOT = PATHS.workspace_root
# Module-level like _REPO_ROOT, and for the same reason: PATHS is a frozen
# dataclass, so a test redirects the constant rather than the field.
_SESSION_ROOT = PATHS.node_sessions_dir


@register("implementer", "claude_cli")
class ClaudeCliImplementer(Implementer):
    """Execute a bounded task via the `claude` CLI and capture the
    resulting commit.

    The task markdown at ``task_md_path`` is consumed by Claude;
    Claude is expected to make a single commit (drift guard: the
    wrapper refuses to accept multi-commit runs unless explicitly
    configured).
    """

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "cli_cmd": {
                    "type": "array",
                    "items": {"type": "string"},
                    "default": [
                        "claude", "--print", "--dangerously-skip-permissions",
                    ],
                    "description": "Command prefix used to invoke Claude CLI",
                    "x-presets": [
                        {
                            "label": "Claude Code — print mode (default)",
                            "value": ["claude", "--print",
                                      "--dangerously-skip-permissions"],
                        },
                        {
                            "label": "Claude Code — print mode, Sonnet",
                            "value": ["claude", "--print",
                                      "--dangerously-skip-permissions",
                                      "--model", "sonnet"],
                        },
                        {
                            "label": "Claude Code — bare (no hooks/MCP/CLAUDE.md)",
                            "value": ["claude", "--print", "--bare",
                                      "--dangerously-skip-permissions"],
                        },
                        {
                            "label": "OpenAI Codex — exec, auto-approve",
                            "value": ["codex", "exec", "--approve-for-me",
                                      "--skip-git-repo-check"],
                        },
                        {
                            "label": "Shell stand-in (testing, no vendor)",
                            "value": ["/bin/sh", "-c"],
                        },
                    ],
                },
                "prompt_template": {
                    "type": "string",
                    "format": "textarea",
                    "default": _default_prompt_template(),
                    "description": "Prompt text passed to Claude CLI",
                },
                "session_mode": dict(SESSION_MODE_SCHEMA),
                "reset_session": dict(RESET_SESSION_SCHEMA),
                "instructions": dict(INSTRUCTIONS_SCHEMA),
                "instructions_file": dict(INSTRUCTIONS_FILE_SCHEMA),
                "timeout_s": {
                    "type": "integer",
                    "minimum": 1,
                    "default": 1200,
                },
                "max_commits": {
                    "type": "integer",
                    "minimum": 1,
                    "default": 1,
                },
            },
            "additionalProperties": False,
        }

    def __init__(
        self,
        instructions: str = "",
        instructions_file: str = "",
        session_mode: str = "stateless",
        reset_session: bool = False,
        cli_cmd: list[str] | None = None,
        prompt_template: str = "",
        timeout_s: int = 1200,
        max_commits: int = 1,
    ) -> None:
        self.cli_cmd = cli_cmd or [
            "claude", "--print", "--dangerously-skip-permissions",
        ]
        self.prompt_template = prompt_template or _default_prompt_template()
        self.timeout_s = timeout_s
        self.instructions = instructions
        self.instructions_file = instructions_file
        self.session_mode = (
            session_mode if session_mode in VALID_SESSION_MODES else "stateless"
        )
        self.reset_session = bool(reset_session)
        self.max_commits = max_commits

    def run(
        self,
        task_md_path: Path,
        beacon_state: dict[str, Any],
    ) -> ImplementerResult:
        """Invoke the CLI, wait for completion, capture the newest
        commit. Returns ImplementerResult with success flag +
        commit_sha or error."""
        # Where this node works. Absent, it is the orchestrator's own tree —
        # which is what every existing graph relies on. Present, it is an
        # external checkout, and this node commits, so it must be a git tree.
        repo, repo_error = resolve_target_repo(
            beacon_state, default=_REPO_ROOT,
            require_git=True, label="implementer.claude_cli",
        )
        if repo_error:
            logger.error("ClaudeCliImplementer: %s", repo_error)
            return ImplementerResult(success=False, error=repo_error)

        pre_sha = _git_head_sha(repo)
        if pre_sha is None:
            return ImplementerResult(
                success=False,
                error=f"could not read HEAD sha before dispatch in {repo}",
            )

        prompt = self.prompt_template
        # Per-node standing instructions. --append-system-prompt layers on top
        # of Claude Code's own system prompt AND any CLAUDE.md it loads from
        # the working directory, so node rules add to project rules instead of
        # replacing them.
        instructions = resolve_instructions(
            self.instructions, self.instructions_file, repo
        )
        # Node identity comes through beacon_state: Implementer.run() has no
        # context parameter, and that dict is the channel the runtime already
        # composes for exactly this.
        node_id = str(beacon_state.get("node_id") or "")
        project = str(beacon_state.get("project") or "")
        session = load_session(_SESSION_ROOT, project, node_id)
        if self.reset_session:
            logger.info("%s: reset_session — discarding stored conversation", node_id)
            session = NodeSession(node_id=node_id, project=project)

        # Telemetry and continuity both ride on --output-format json, and the
        # CLI's own help says that flag "only works with --print". Appending it
        # blindly breaks any node pointed at something else — claude_cli's own
        # dropdown offers Codex and a shell stand-in, and the shell case turns
        # the flag into the script's $0. So the command is checked, not assumed.
        telemetry = _is_claude_print(self.cli_cmd)
        if self.session_mode == "continue" and not telemetry:
            logger.warning(
                "%s: session_mode=continue needs a `claude --print` command; "
                "%r is not one, so this run is stateless. Other vendors resume "
                "with their own verbs and guessing one would be wrong.",
                node_id or "claude_cli", self.cli_cmd[0],
            )

        cmd = list(self.cli_cmd)
        if instructions:
            cmd += ["--append-system-prompt", instructions]
        if telemetry and "--output-format" not in cmd:
            cmd += ["--output-format", "json"]
        resume_id = (
            session.session_id
            if telemetry and self.session_mode == "continue"
            else None
        )

        logger.info(
            "ClaudeCliImplementer: invoking %s (task=%s, timeout=%ds, "
            "session_mode=%s, resuming=%s)",
            self.cli_cmd[0], task_md_path, self.timeout_s,
            self.session_mode, bool(resume_id),
        )
        proc, resumed, recovered = self._dispatch(
            cmd, prompt, resume_id, session, repo
        )
        if isinstance(proc, ImplementerResult):
            return proc

        # Telemetry is recorded whatever the outcome: a failed node is exactly
        # when you want to know which model ran and how full its context was.
        # A parse failure must never turn a run that did its work into a failed
        # one, so nothing between here and `summary` can raise.
        parsed = parse_claude_result(proc.stdout) if telemetry else {}
        if parsed:
            record_run(session, parsed)
            if self.session_mode != "continue":
                # A stateless node still reports its usage, but must not carry
                # a conversation forward.
                session.session_id = None
            save_session(_SESSION_ROOT, session)
        summary = session.summary()
        # What THIS call cost, as opposed to what the node has cost since it
        # was created. A daily cap needs the former; the Session card shows
        # the latter. Conflating them would bill every run for its history.
        summary["run_cost_usd"] = float(parsed.get("cost_usd") or 0.0)
        summary["session_mode"] = self.session_mode
        summary["resumed"] = resumed
        # The agent's closing message, whole. `error` below carries a 400-char
        # newline-collapsed excerpt for the classifier and the issue comment;
        # a structured block (see orchestrator.decision_block) needs the
        # original, and decision_gate reads it from here.
        summary["closing_message"] = closing_message(proc.stdout, parsed)
        if recovered:
            summary["recovered_from_stale_session"] = True
        if not telemetry:
            summary["unavailable"] = (
                f"context and model reporting needs `claude --print`; "
                f"{self.cli_cmd[0]} is a different command"
            )

        post_sha = _git_head_sha(repo)
        if post_sha is None:
            return ImplementerResult(
                success=False,
                error="could not read HEAD sha after dispatch",
                session=summary,
            )

        new_commits = _commits_between(pre_sha, post_sha, repo)
        if not new_commits:
            # What the AGENT said, not the telemetry around it. This string is
            # read by a human on a GitHub issue and matched by the halt
            # classifier's regexes; feeding either the tail of a JSON envelope
            # gave `ttft_ms`/`uuid`/`duration_ms` and a halt category of
            # `unknown`. Measured 2026-08-26. See node_session.agent_message.
            said = agent_message(proc.stdout, parsed)
            stderr_tail = " ".join((proc.stderr or "").strip().split())[-200:]
            return ImplementerResult(
                success=False,
                error=(
                    f"no new commits after dispatch (rc={proc.returncode}); "
                    + (f"the agent said: {said}" if said
                       else "the agent said nothing")
                    + (f"; stderr: {stderr_tail}" if stderr_tail else "")
                ),
                session=summary,
            )
        if len(new_commits) > self.max_commits:
            return ImplementerResult(
                success=False,
                commit_sha=new_commits[-1],
                error=(
                    f"{len(new_commits)} commits landed but max_commits="
                    f"{self.max_commits}; tightening required"
                ),
                files_touched=_files_in_commit_range(pre_sha, post_sha, repo),
                session=summary,
            )

        head_sha = new_commits[-1]
        return ImplementerResult(
            success=True,
            commit_sha=head_sha,
            files_touched=_files_in_commit_range(pre_sha, post_sha, repo),
            session=summary,
        )


    def _dispatch(
        self,
        cmd: list[str],
        prompt: str,
        resume_id: str | None,
        session: NodeSession,
        repo: Path,
    ) -> tuple[Any, bool, bool]:
        """Run the CLI, recovering once from a session that no longer exists.

        Claude Code deletes transcripts after ``cleanupPeriodDays`` (30 by
        default), but a node's stored session id outlives them, and resuming a
        deleted conversation fails the whole run without doing any work::

            $ claude --print --resume <gone-id> "hi"
            No conversation found with session ID: <gone-id>     # rc=1

        A node left on ``continue`` for a month would then fail every run until
        a human noticed and cleared it — a dead end. So a stale id is dropped
        and the work retried once as a fresh conversation, loudly.

        Returns ``(proc_or_result, resumed, recovered)``.
        """
        attempt = list(cmd)
        if resume_id:
            attempt += ["--resume", resume_id]
        proc = self._run_once(attempt + [prompt], repo)
        if isinstance(proc, ImplementerResult):
            return proc, bool(resume_id), False

        if resume_id and proc.returncode != 0 and _session_is_gone(proc, resume_id):
            logger.warning(
                "stored session %s no longer exists (Claude Code deletes "
                "transcripts after cleanupPeriodDays); starting fresh",
                resume_id,
            )
            session.session_id = None
            return self._run_once(cmd + [prompt], repo), False, True
        return proc, bool(resume_id), False

    def _run_once(self, argv: list[str], repo: Path) -> Any:
        """One subprocess call. Returns the completed process, or the
        ImplementerResult the failure has already decided."""
        t0 = time.monotonic()
        try:
            return subprocess.run(
                argv,
                cwd=repo,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=self.timeout_s,
                check=False,
            )
        except subprocess.TimeoutExpired:
            elapsed = round(time.monotonic() - t0, 1)
            logger.error("ClaudeCliImplementer: timeout after %.1fs", elapsed)
            return ImplementerResult(
                success=False,
                error=f"subprocess timeout after {elapsed}s (limit={self.timeout_s}s)",
            )
        except (OSError, subprocess.SubprocessError) as exc:
            logger.exception("ClaudeCliImplementer: subprocess error")
            return ImplementerResult(
                success=False,
                error=f"subprocess error: {type(exc).__name__}: {exc}",
            )


# ── helpers ──────────────────────────────────────────────────────────


def _default_prompt_template() -> str:
    """Read the `claude_prompt` field from config.json, fall back to
    a minimal prompt if that fails."""
    cfg_path = _REPO_ROOT / "ai-queue" / "orchestrator_status" / "config.json"
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        prompt = cfg.get("claude_prompt", "")
        if prompt:
            return str(prompt)
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("claude_prompt load failed: %s", exc)
    return (
        "Beacon-driven orchestrator invocation. Read "
        "ai-queue/orchestrator_status/handoff_status.md and "
        "ai-queue/codex_to_claude/current_task.md. Execute the task. "
        "Make ONE focused commit with an exact subject match. Do not "
        "use --no-verify."
    )


def _git_head_sha(repo: Path) -> str | None:
    try:
        r = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=repo, capture_output=True, text=True,
            timeout=5, check=False,
        )
        if r.returncode == 0:
            return r.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return None


def _commits_between(pre: str, post: str, repo: Path) -> list[str]:
    """Return SHAs newly-reachable from post that weren't reachable
    from pre, in oldest-first order. Empty list if no new commits."""
    if pre == post:
        return []
    try:
        r = subprocess.run(
            ["git", "rev-list", "--reverse", f"{pre}..{post}"],
            cwd=repo, capture_output=True, text=True,
            timeout=5, check=False,
        )
        if r.returncode != 0:
            return []
        return [line.strip() for line in r.stdout.splitlines() if line.strip()]
    except (OSError, subprocess.SubprocessError):
        return []


def _files_in_commit_range(pre: str, post: str, repo: Path) -> list[Path]:
    try:
        r = subprocess.run(
            ["git", "diff", "--name-only", f"{pre}..{post}"],
            cwd=repo, capture_output=True, text=True,
            timeout=5, check=False,
        )
        if r.returncode != 0:
            return []
        return [Path(line.strip()) for line in r.stdout.splitlines() if line.strip()]
    except (OSError, subprocess.SubprocessError):
        return []


def _is_claude_print(cmd: list[str]) -> bool:
    """Is this argv a ``claude --print`` invocation?

    ``--output-format`` and ``--resume`` are Claude Code's own flags, and the
    CLI's help states --output-format "only works with --print". Any other
    command — Codex, a shell stand-in, a wrapper script — is left alone.
    """
    if not cmd:
        return False
    if Path(str(cmd[0])).name not in ("claude", "claude.exe"):
        return False
    return any(part in ("--print", "-p") for part in cmd[1:])


def _session_is_gone(proc: Any, session_id: str) -> bool:
    """Did the CLI refuse because the stored conversation no longer exists?

    Matched on the CLI's own wording, observed at 2.1.241:
    ``No conversation found with session ID: <id>``. Narrow on purpose — a
    broad match would swallow unrelated failures and throw away a session that
    is perfectly good.
    """
    blob = f"{getattr(proc, 'stdout', '') or ''}\n{getattr(proc, 'stderr', '') or ''}"
    return "No conversation found" in blob and session_id in blob
