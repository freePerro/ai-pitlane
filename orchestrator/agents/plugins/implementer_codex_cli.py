"""CodexCliImplementer — run OpenAI's Codex CLI as an implementer node.

Sprint ERG-1 S5. The framework's claim is "swap any node, run any model";
this is the second coding-agent vendor that proves it, beside
``implementer.claude_cli``.

**The difference is the commit contract, not the vendor.** Verified against
codex-cli 0.149.1 on 2026-08-25: ``codex exec --approve-for-me`` edits the
working tree and stops — it leaves changes *uncommitted*. Claude Code's CLI
commits its own work, so ``claude_cli`` treats "a new commit appeared" as
the success signal and reports failure when none did. Pointing that class
at Codex would report failure on every successful run, because the work is
sitting there staged-but-uncommitted.

So this node commits what the agent left behind. Order of preference:

1. The agent committed for itself → use its commit, unchanged.
2. The agent changed files but committed nothing → this node stages and
   commits them, and says so in the message.
3. Nothing changed at all → failure. Doing nothing is not succeeding.

Two behaviours are deliberate and easy to get wrong:

* **The exit code is not the success signal.** ``codex exec`` exits 0 on
  hard failures — observed directly on an unsupported-model error and
  again on an unknown argument. Only the working tree is trusted.
* **Only files under the repository are committed**, via ``git add -A``
  scoped to the repo root, so an agent that wandered outside cannot have
  its stray writes swept into a commit.
"""
from __future__ import annotations

import logging
import subprocess
import time
from pathlib import Path
from typing import Any

from orchestrator.agents import Implementer, ImplementerResult, register
from orchestrator.agents.node_session import (
    RESET_SESSION_SCHEMA,
    SESSION_MODE_SCHEMA,
    VALID_SESSION_MODES,
    NodeSession,
    load_session,
    parse_codex_events,
    record_run,
    save_session,
)
from orchestrator.agents.target_repo import resolve_target_repo
from orchestrator.paths import PATHS
from orchestrator.agents.node_identity import (
    INSTRUCTIONS_FILE_SCHEMA,
    INSTRUCTIONS_SCHEMA,
    prepend_instructions,
    resolve_instructions,
)
from orchestrator.paths import PATHS

logger = logging.getLogger(__name__)

_REPO_ROOT = PATHS.workspace_root
# Module-level like _REPO_ROOT, and for the same reason: PATHS is a frozen
# dataclass, so a test redirects the constant rather than the field.
_SESSION_ROOT = PATHS.node_sessions_dir

_DEFAULT_CLI_CMD: list[str] = [
    "codex",
    "exec",
    # Automatic approval inside a workspace-write sandbox. Replaced
    # --full-auto, which 0.149 removed from `exec`.
    "--approve-for-me",
    "--skip-git-repo-check",
]

_DEFAULT_PROMPT = (
    "Read the work-order at ai-queue/orchestrator_status/handoff_status.md "
    "and execute exactly the slice it describes. Change only the files it "
    "names. Do not commit; the orchestrator commits for you."
)


def _git(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True,
        timeout=30, check=False,
    )


def _head_sha(cwd: Path) -> str | None:
    proc = _git("rev-parse", "HEAD", cwd=cwd)
    return proc.stdout.strip() or None if proc.returncode == 0 else None


def _worktree_is_dirty(cwd: Path) -> bool:
    """True when anything is changed or untracked under the repo."""
    proc = _git("status", "--porcelain", cwd=cwd)
    return proc.returncode == 0 and bool(proc.stdout.strip())


@register("implementer", "codex_cli")
class CodexCliImplementer(Implementer):
    """Execute a slice with the Codex CLI, then commit what it produced."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "cli_cmd": {
                    "type": "array",
                    "items": {"type": "string"},
                    "default": list(_DEFAULT_CLI_CMD),
                    "description": (
                        "Command prefix used to invoke the agent. The prompt "
                        "is appended as the final argument, so any CLI with "
                        "that shape can be substituted."
                    ),
                    "x-presets": [
                        {
                            "label": "Codex — exec, auto-approve (default)",
                            "value": ["codex", "exec", "--approve-for-me",
                                      "--skip-git-repo-check"],
                        },
                        {
                            "label": "Codex — exec, no sandbox (DANGEROUS)",
                            "value": ["codex", "exec",
                                      "--dangerously-bypass-approvals-and-sandbox",
                                      "--skip-git-repo-check"],
                        },
                        {
                            "label": "Codex — exec against a local OSS model",
                            "value": ["codex", "exec", "--approve-for-me",
                                      "--oss", "--skip-git-repo-check"],
                        },
                        {
                            "label": "Claude Code — print mode",
                            "value": ["claude", "--print",
                                      "--dangerously-skip-permissions"],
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
                    "default": _DEFAULT_PROMPT,
                    "description": "Prompt text passed to the agent.",
                },
                "session_mode": dict(SESSION_MODE_SCHEMA),
                "reset_session": dict(RESET_SESSION_SCHEMA),
                "instructions": dict(INSTRUCTIONS_SCHEMA),
                "instructions_file": dict(INSTRUCTIONS_FILE_SCHEMA),
                "timeout_s": {"type": "integer", "minimum": 1, "default": 1200},
                "commit_message": {
                    "type": "string",
                    "default": "codex_cli: apply slice",
                    "description": (
                        "Message used when this node commits work the agent "
                        "left uncommitted."
                    ),
                },
                "auto_commit": {
                    "type": "boolean",
                    "default": True,
                    "description": (
                        "Commit changes the agent left behind. Off means a "
                        "run where the agent did not commit is a failure, "
                        "matching claude_cli's stricter contract."
                    ),
                },
            },
            "additionalProperties": False,
        }

    @classmethod
    def output_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "success": {"type": "boolean"},
                "commit_sha": {
                    "type": "string",
                    "description": "The commit carrying this slice's work.",
                },
                "error": {"type": "string"},
            },
        }

    def __init__(
        self,
        cli_cmd: list[str] | None = None,
        prompt_template: str = _DEFAULT_PROMPT,
        instructions: str = "",
        instructions_file: str = "",
        session_mode: str = "stateless",
        reset_session: bool = False,
        timeout_s: int = 1200,
        commit_message: str = "codex_cli: apply slice",
        auto_commit: bool = True,
    ) -> None:
        self.cli_cmd = list(cli_cmd) if cli_cmd else list(_DEFAULT_CLI_CMD)
        self.prompt_template = prompt_template
        self.timeout_s = int(timeout_s)
        self.commit_message = commit_message
        self.auto_commit = bool(auto_commit)
        self.instructions = instructions
        self.instructions_file = instructions_file
        self.session_mode = (
            session_mode if session_mode in VALID_SESSION_MODES else "stateless"
        )
        self.reset_session = bool(reset_session)

    def _run_once(self, argv: list[str], repo: Path) -> Any:
        """One subprocess call. Returns the completed process, or the
        ImplementerResult the failure has already decided."""
        t0 = time.monotonic()
        try:
            return subprocess.run(
                argv, cwd=repo, stdin=subprocess.DEVNULL, capture_output=True,
                text=True, timeout=self.timeout_s, check=False,
            )
        except subprocess.TimeoutExpired:
            elapsed = round(time.monotonic() - t0, 1)
            return ImplementerResult(
                success=False,
                error=f"subprocess timeout after {elapsed}s (limit={self.timeout_s}s)",
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return ImplementerResult(
                success=False,
                error=f"subprocess error: {type(exc).__name__}: {exc}",
            )


    def run(
        self,
        task_md_path: Path,
        beacon_state: dict[str, Any],
    ) -> ImplementerResult:
        # Where this node works. Absent, the orchestrator's own tree — what
        # every existing graph relies on. Present, an external checkout; this
        # node commits what the agent leaves behind, so it must be a git tree.
        repo, repo_error = resolve_target_repo(
            beacon_state, default=_REPO_ROOT,
            require_git=True, label="implementer.codex_cli",
        )
        if repo_error:
            logger.error("CodexCliImplementer: %s", repo_error)
            return ImplementerResult(success=False, error=repo_error)

        pre_sha = _head_sha(repo)
        if pre_sha is None:
            return ImplementerResult(
                success=False, error="could not read HEAD sha before dispatch"
            )

        # Codex has no system-prompt flag at 0.149.1, so a node's standing
        # instructions travel in the prompt under a clear header rather than
        # being silently dropped.
        instructions = resolve_instructions(
            self.instructions, self.instructions_file, repo
        )
        prompt = prepend_instructions(instructions, self.prompt_template)

        # Continuity is a different shape here, which is exactly why it could
        # not be guessed: Claude appends `--resume <id>` as a flag, Codex takes
        # a subcommand — `codex exec [OPTIONS] resume <THREAD_ID> <PROMPT>`.
        # Both verified against codex-cli 0.149.1.
        node_id = str(beacon_state.get("node_id") or "")
        project = str(beacon_state.get("project") or "")
        session = load_session(_SESSION_ROOT, project, node_id)
        if self.reset_session:
            logger.info("%s: reset_session — discarding stored thread", node_id)
            session = NodeSession(node_id=node_id, project=project)

        telemetry = _is_codex_exec(self.cli_cmd)
        if self.session_mode == "continue" and not telemetry:
            logger.warning(
                "%s: session_mode=continue needs a `codex exec` command; %r is "
                "not one, so this run is stateless.",
                node_id or "codex_cli", self.cli_cmd[0],
            )
        base = list(self.cli_cmd)
        if telemetry and "--json" not in base:
            base += ["--json"]
        resume_id = (
            session.session_id
            if telemetry and self.session_mode == "continue"
            else None
        )

        logger.info(
            "CodexCliImplementer: invoking %s (task=%s, timeout=%ds, "
            "session_mode=%s, resuming=%s)",
            self.cli_cmd[0], task_md_path, self.timeout_s,
            self.session_mode, bool(resume_id),
        )
        proc = self._run_once(_with_resume(base, resume_id) + [prompt], repo)
        recovered = False
        if resume_id and not isinstance(proc, ImplementerResult) and _thread_is_gone(
            proc, resume_id
        ):
            # Codex prunes old rollouts, and a node parked on `continue` would
            # otherwise fail forever with nobody told why. Retry fresh, loudly.
            logger.warning(
                "stored codex thread %s no longer exists; starting fresh",
                resume_id,
            )
            session.session_id = None
            resume_id, recovered = None, True
            proc = self._run_once(base + [prompt], repo)
        if isinstance(proc, ImplementerResult):
            return proc

        parsed = parse_codex_events(proc.stdout, _model_of(self.cli_cmd)) if telemetry else {}
        if parsed:
            record_run(session, parsed)
            if self.session_mode != "continue":
                session.session_id = None
            save_session(_SESSION_ROOT, session)
        summary = session.summary()
        summary["session_mode"] = self.session_mode
        summary["resumed"] = bool(resume_id)
        if recovered:
            summary["recovered_from_stale_session"] = True
        if not telemetry:
            summary["unavailable"] = (
                f"usage reporting needs `codex exec`; {self.cli_cmd[0]} is a "
                f"different command"
            )

        # The exit code is NOT trusted: codex exec exits 0 on hard failures,
        # observed on an unsupported-model error and an unknown argument.
        # What the working tree says is the only evidence that counts.
        post_sha = _head_sha(repo)
        if post_sha is None:
            return ImplementerResult(
                success=False,
                error="could not read HEAD sha after dispatch",
                session=summary,
            )

        if post_sha != pre_sha:
            return ImplementerResult(
                success=True, commit_sha=post_sha, session=summary
            )

        if not _worktree_is_dirty(repo):
            tail = (proc.stderr or proc.stdout or "").strip()[-400:]
            return ImplementerResult(
                success=False,
                error=(
                    f"agent changed nothing and committed nothing "
                    f"(rc={proc.returncode}); output_tail={tail!r}"
                ),
                session=summary,
            )

        if not self.auto_commit:
            return ImplementerResult(
                success=False,
                error="agent left uncommitted changes and auto_commit is off",
                session=summary,
            )

        add = _git("add", "-A", "--", ".", cwd=repo)
        if add.returncode != 0:
            return ImplementerResult(
                success=False,
                error=f"git add failed: {add.stderr.strip()}",
                session=summary,
            )
        commit = _git("commit", "-m", self.commit_message, cwd=repo)
        if commit.returncode != 0:
            return ImplementerResult(
                success=False,
                error=(
                    "git commit failed: "
                    f"{commit.stderr.strip() or commit.stdout.strip()}"
                ),
                session=summary,
            )
        final_sha = _head_sha(repo)
        if final_sha is None or final_sha == pre_sha:
            return ImplementerResult(
                success=False,
                error="commit reported success but HEAD did not move",
                session=summary,
            )
        logger.info("CodexCliImplementer: committed agent output as %s", final_sha)
        return ImplementerResult(
            success=True, commit_sha=final_sha, session=summary
        )


def _is_codex_exec(cmd: list[str]) -> bool:
    """Is this argv a ``codex exec`` invocation?

    ``--json`` and the ``resume`` subcommand are Codex's own; a node pointed
    at Claude or a shell stand-in must not be handed either.
    """
    if not cmd:
        return False
    if Path(str(cmd[0])).name not in ("codex", "codex.exe"):
        return False
    return "exec" in cmd[1:]


def _with_resume(base: list[str], resume_id: str | None) -> list[str]:
    """``codex exec [OPTIONS] resume <THREAD_ID> <PROMPT>``.

    The subcommand follows the options, so it appends to the command prefix
    rather than being inserted after ``exec`` — verified at 0.149.1.
    """
    return list(base) + (["resume", resume_id] if resume_id else [])


def _model_of(cmd: list[str]) -> str | None:
    """The model this node asked for, read off our own argv.

    Codex's JSONL carries no model field, so the only honest source is what
    we passed. Absent means unknown, and unknown is reported as unknown.
    """
    for i, part in enumerate(cmd[:-1]):
        if part in ("-m", "--model"):
            return str(cmd[i + 1])
    return None


def _thread_is_gone(proc: Any, thread_id: str) -> bool:
    """Did Codex refuse because the stored thread no longer exists?

    Matched on its own wording, observed at 0.149.1::

        Error: thread/resume: thread/resume failed: no rollout found for
        thread id <id> (code -32600)

    The exit code is deliberately not part of the test — this plugin already
    documents that ``codex exec`` exits 0 on hard failures, so the message is
    the only trustworthy signal.
    """
    blob = f"{getattr(proc, 'stdout', '') or ''}\n{getattr(proc, 'stderr', '') or ''}"
    return "no rollout found for thread id" in blob and thread_id in blob
