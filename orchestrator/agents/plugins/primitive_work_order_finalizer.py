"""WorkOrderFinalizerPrimitive — close the loop on a slice run.

Runs after the implementer + reviewer. Reads upstream beacon to find:
  - slice_id, task_md_path, repo_path, branch (from work_order_picker)
  - commit_sha (from the implementer)
  - reviewer verdict

Then:
  1. Writes a Verification Manifest stub into the work-order's Manifest section,
     including diff stat, reviewer verdict, and placeholders for human review.
  2. Flips the work-order's frontmatter status (ready_for_review / blocked).
  3. Stages + commits the work-order update on the worker branch.
  4. Pushes the branch (best-effort).

Input shape: orchestrator wraps each upstream node's output. We read
`upstream.output` (raw return value) and `upstream.output_data` (dict
serialization) and accept either. ``inputs`` itself is keyed by upstream
node_id.
"""
from __future__ import annotations

import logging
import re
import subprocess
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any

from orchestrator.agents import register
from orchestrator import redo_policy
from orchestrator.work_order_log import append_status_update
from orchestrator.agents.protocols import ExecutionContext

logger = logging.getLogger(__name__)


@register("primitive", "work_order_finalizer")
class WorkOrderFinalizerPrimitive:
    """Close the loop: Manifest, status flip, commit, push."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "push": {
                    "type": "boolean",
                    "default": True,
                    "description": "Whether to git push the worker branch (best-effort)",
                },
                "max_redos": {
                    "type": "integer", "default": 1, "minimum": 0,
                    "description": (
                        "How many reviewer redos may re-queue this work-order before it is "
                        "blocked for a human. Same policy as primitive.work_order_redo."
                    ),
                },
                "max_redo_spend_usd": {
                    "type": "number", "default": 0.0, "minimum": 0,
                    "description": "Dollar ceiling over the order's accumulated spent_usd; 0 = off.",
                },
                "remote": {
                    "type": "string",
                    "default": "origin",
                    "description": "Remote name to push the worker branch to",
                },
            },
            "additionalProperties": False,
        }

    def run(
        self,
        inputs: dict[str, Any],
        execution_context: ExecutionContext,
        config: dict,
    ) -> dict[str, Any]:
        push = bool(config.get("push", True))
        remote = str(config.get("remote", "origin"))

        ctx = _gather_context(inputs)
        if ctx.error:
            # Surface what we DID see so the issue is debuggable.
            keys = sorted(inputs.keys())
            shapes = {k: _shape_of(inputs[k]) for k in keys}
            return {
                "ok": False,
                "error": ctx.error,
                "inputs_keys": keys,
                "inputs_shapes": shapes,
            }

        decision = _policy_decision(ctx, config)
        final_status = decision.new_status or _decide_status(
            ctx.impl_success, ctx.impl_error, ctx.verdict,
        )

        try:
            _write_manifest_and_status(
                wo_path=Path(ctx.task_md_path),
                slice_id=ctx.slice_id,
                repo_path=Path(ctx.repo_path),
                branch=ctx.branch,
                commit_sha=ctx.commit_sha,
                files_touched=ctx.files_touched,
                impl_success=ctx.impl_success,
                impl_error=ctx.impl_error,
                verdict=ctx.verdict,
                reason=ctx.reason,
                new_status=final_status,
                decision=decision,
                run_cost_usd=_run_cost(inputs),
            )
        except _GitError as exc:
            return {
                "ok": False,
                "error": f"finalize commit failed: {exc}",
                "slice_id": ctx.slice_id,
                "branch": ctx.branch,
            }

        push_result = "skipped"
        if push and ctx.branch:
            try:
                _push_branch(Path(ctx.repo_path), remote, ctx.branch)
                push_result = "pushed"
            except _GitError as exc:
                logger.warning("push failed for %s: %s", ctx.branch, exc)
                push_result = f"failed: {exc}"

        return {
            "ok": True,
            "slice_id": ctx.slice_id,
            "branch": ctx.branch,
            "commit_sha": ctx.commit_sha,
            "status": final_status,
            "verdict": ctx.verdict,
            "reason": ctx.reason,
            "redo_action": decision.action,
            "redo_bound": decision.bound,
            "redo_count": decision.redo_count,
            "push_result": push_result,
            "files_touched": ctx.files_touched,
        }


# ── input gathering ──────────────────────────────────────────────────────


class _Ctx:
    __slots__ = (
        "error",
        "slice_id",
        "task_md_path",
        "repo_path",
        "branch",
        "commit_sha",
        "files_touched",
        "impl_success",
        "impl_error",
        "verdict",
        "reason",
    )

    def __init__(self) -> None:
        self.error: str | None = None
        self.slice_id: str = ""
        self.task_md_path: str = ""
        self.repo_path: str = ""
        self.branch: str = ""
        self.commit_sha: str = ""
        self.files_touched: list[str] = []
        self.impl_success: bool = False
        self.impl_error: str = ""
        self.verdict: str = "unknown"
        self.reason: str = ""


def _shape_of(v: Any) -> str:
    if v is None:
        return "None"
    parts = [type(v).__name__]
    if hasattr(v, "output"):
        out = getattr(v, "output")
        parts.append(f"output={type(out).__name__}")
    if hasattr(v, "output_data"):
        od = getattr(v, "output_data")
        parts.append(f"output_data={type(od).__name__}")
    return " ".join(parts)


def _coerce_to_dict(value: Any) -> dict[str, Any] | None:
    """Coerce a node output into a dict for key lookups. Handles dataclasses,
    plain dicts, and arbitrary objects with attributes."""
    if value is None:
        return None
    if isinstance(value, dict):
        return value
    if is_dataclass(value) and not isinstance(value, type):
        try:
            return asdict(value)
        except TypeError:
            pass
    # Fallback: pull attributes that aren't private/callable.
    out: dict[str, Any] = {}
    for attr in dir(value):
        if attr.startswith("_"):
            continue
        try:
            v = getattr(value, attr)
        except AttributeError:
            continue
        if callable(v):
            continue
        out[attr] = v
    return out or None


def _payloads_in(inputs: dict[str, Any]) -> list[dict[str, Any]]:
    """Yield every dict-shaped payload reachable from inputs.

    For each upstream value, try (in order): the value itself if it's a dict,
    its `.output` attribute coerced, its `.output_data` attribute coerced.
    """
    out: list[dict[str, Any]] = []
    for v in inputs.values():
        if isinstance(v, dict):
            out.append(v)
        if hasattr(v, "output_data"):
            od = _coerce_to_dict(getattr(v, "output_data"))
            if od is not None:
                out.append(od)
        if hasattr(v, "output"):
            o = _coerce_to_dict(getattr(v, "output"))
            if o is not None:
                out.append(o)
    return out


def _gather_context(inputs: dict[str, Any]) -> _Ctx:
    ctx = _Ctx()
    payloads = _payloads_in(inputs)

    # Find the picker payload — has slice_id + task_md_path + repo_path.
    # ``branch`` is optional (2026-09-01): the shipped picker never emits one,
    # which is why no graph could use this node until now; without a branch
    # the push step is skipped, everything else works.
    picker = next(
        (p for p in payloads if "slice_id" in p and "task_md_path" in p and "repo_path" in p),
        None,
    )
    if picker is None:
        ctx.error = "no upstream wo_picker output found in inputs"
        return ctx
    ctx.slice_id = str(picker.get("slice_id") or "")
    ctx.task_md_path = str(picker.get("task_md_path") or picker.get("task_md") or "")
    ctx.repo_path = str(picker.get("repo_path") or "")
    ctx.branch = str(picker.get("branch") or "")

    # Find the implementer payload — has commit_sha + success.
    impl = next(
        (p for p in payloads if "commit_sha" in p or "files_touched" in p),
        None,
    ) or {}
    ctx.commit_sha = str(impl.get("commit_sha") or "")
    ctx.impl_success = bool(impl.get("success", bool(ctx.commit_sha)))
    ctx.impl_error = str(impl.get("error") or "")
    ft = impl.get("files_touched") or []
    if isinstance(ft, list):
        ctx.files_touched = [str(p) for p in ft]

    # Find the reviewer payload — has verdict.
    rev = next(
        (p for p in payloads if "verdict" in p and p.get("verdict") in ("accept", "redo", "blocked", "unknown")),
        None,
    ) or {}
    ctx.verdict = str(rev.get("verdict") or "unknown").lower()
    ctx.reason = str(rev.get("reason") or "")

    return ctx


# ── status decision ─────────────────────────────────────────────────────


def _decide_status(impl_success: bool, impl_error: str, verdict: str) -> str:
    """Status for the verdicts the redo policy does not own (accept, unknown).

    Until 2026-09-01 ``redo`` fell through here to ``ready_for_review`` — the
    same terminal status as ``accept``. It is now decided by
    :func:`orchestrator.redo_policy.decide` (see ``_policy_decision``)."""
    if not impl_success:
        return "blocked"
    if verdict == "blocked":
        return "blocked"
    return "ready_for_review"


def _policy_decision(ctx: "_Ctx", config: dict) -> redo_policy.RedoDecision:
    """The redo policy's verdict on this outcome, read against the order's
    own counters. ``none`` when the policy has nothing to say."""
    if not ctx.impl_success or ctx.verdict not in ("redo", "blocked"):
        return redo_policy.RedoDecision(ctx.verdict or "none", "none")
    try:
        fields = redo_policy.read_frontmatter_fields(Path(ctx.task_md_path).read_text(encoding="utf-8"))
    except OSError:
        fields = {}
    return redo_policy.decide(
        ctx.verdict, ctx.reason, fields=fields,
        max_redos=int(config.get("max_redos", redo_policy.DEFAULT_MAX_REDOS)),
        max_spend_usd=float(config.get("max_redo_spend_usd", 0.0) or 0.0),
    )


def _run_cost(inputs: dict[str, Any]) -> float:
    total = 0.0
    for v in (inputs or {}).values():
        p = getattr(v, "output", v)
        usage = p.get("usage") if isinstance(p, dict) else getattr(p, "usage", None)
        session = p.get("session") if isinstance(p, dict) else getattr(p, "session", None)
        if isinstance(usage, dict) and isinstance(usage.get("cost_usd"), (int, float)):
            total += float(usage["cost_usd"])
        elif isinstance(session, dict) and isinstance(session.get("run_cost_usd"), (int, float)):
            total += float(session["run_cost_usd"])
    return total


# ── work-order rewrite + commit ─────────────────────────────────────────


class _GitError(RuntimeError):
    pass


def _write_manifest_and_status(
    *,
    wo_path: Path,
    slice_id: str,
    repo_path: Path,
    branch: str,
    commit_sha: str,
    files_touched: list[str],
    impl_success: bool,
    impl_error: str,
    verdict: str,
    reason: str,
    new_status: str,
    decision: redo_policy.RedoDecision | None = None,
    run_cost_usd: float = 0.0,
) -> None:
    if not wo_path.exists():
        raise _GitError(f"work-order not found: {wo_path}")

    text = wo_path.read_text(encoding="utf-8")
    if decision is not None and decision.action in ("requeued", "blocked"):
        # The policy flips the status, bumps the counters, writes the
        # ## Reviewer feedback section and its own audit line.
        text = redo_policy.apply(
            text, decision, reviewer="reviewer", reason=reason,
            commit_sha=commit_sha, run_cost_usd=run_cost_usd,
        )
    else:
        text = _flip_frontmatter_status(text, new_status)
        text = _append_status_update_line(text, new_status, slice_id, verdict, reason)
    text = _write_manifest_section(
        text,
        slice_id=slice_id,
        commit_sha=commit_sha,
        files_touched=files_touched,
        impl_success=impl_success,
        impl_error=impl_error,
        verdict=verdict,
        reason=reason,
    )
    wo_path.write_text(text, encoding="utf-8")

    rel = (
        wo_path.relative_to(repo_path)
        if str(wo_path).startswith(str(repo_path))
        else wo_path
    )
    add = _git(repo_path, "add", str(rel))
    if add.returncode != 0:
        raise _GitError(f"git add {rel}: {add.stderr.strip()}")
    commit = _git(
        repo_path,
        "commit",
        "-m",
        f"worker({slice_id}): finalize status={new_status}",
    )
    if commit.returncode != 0 and "nothing to commit" not in (commit.stdout + commit.stderr).lower():
        raise _GitError(f"git commit: {commit.stderr.strip()}")


def _flip_frontmatter_status(text: str, new_status: str) -> str:
    return re.sub(
        r"^(status:\s*)\S+\s*$",
        rf"\1{new_status}",
        text,
        count=1,
        flags=re.MULTILINE,
    )


_REASON_IN_NOTE_MAX = 240


def _append_status_update_line(
    text: str, new_status: str, slice_id: str, verdict: str, reason: str = "",
) -> str:
    """Append the finalizer's outcome line.

    ``slice_id`` is accepted and unused; it predates this function and is
    kept so the call sites do not have to change in the same commit that
    fixes the ordering.

    The reviewer's ``reason`` rides along (2026-09-01). Plan 0004 made
    ``## Worker status updates`` the durable record of a slice, but until now
    only the verdict *label* landed there — the reason went to the Manifest,
    where the next dispatch and the redo-loop detector never look. One line,
    whitespace collapsed, capped, so the log stays one entry per event. It
    sits inside the parentheses after a semicolon because the log line's own
    field separator is " — " and a reason must not look like a fourth field.
    """
    flat = " ".join(str(reason or "").split())
    if len(flat) > _REASON_IN_NOTE_MAX:
        flat = flat[: _REASON_IN_NOTE_MAX - 1] + "…"
    detail = f"reviewer verdict: {verdict}" + (f"; reason: {flat}" if flat else "")
    return append_status_update(
        text, new_status=new_status, note=f"finalized by orchestrator ({detail})",
    )


def _write_manifest_section(
    text: str,
    *,
    slice_id: str,
    commit_sha: str,
    files_touched: list[str],
    impl_success: bool,
    impl_error: str,
    verdict: str,
    reason: str,
) -> str:
    files_block = "\n".join(f"  - `{f}`" for f in files_touched) or "  (none)"
    impl_block = (
        f"  Success: {impl_success}\n  Commit: `{commit_sha or 'none'}`"
        if impl_success
        else f"  Success: False\n  Error: {impl_error or '(unspecified)'}"
    )
    manifest_body = (
        f"\n- **Delta:** {len(files_touched)} files touched on branch `worker/{slice_id}`.\n"
        f"{files_block}\n"
        f"- **Implementer:**\n{impl_block}\n"
        f"- **Reviewer:** verdict=`{verdict}` — {reason}\n"
        f"- **Assumption:** Worker followed the work-order's acceptance criteria as written; "
        f"architect should diff to confirm scope match.\n"
        f"- **Blind Spot:** I haven't run the verify steps from the work-order on a live PG — "
        f"those need an architect or lab tenant to exercise.\n"
        f"- **Test Gap:** No end-to-end run of `pave_tenant_db.py` against a real tenant DB; "
        f"that gate moves before merge to main.\n"
    )

    if "## Verification Manifest" in text:
        return re.sub(
            r"(## Verification Manifest\s*\n)(\(Worker fills before commit\)\s*\n)?",
            r"\1" + manifest_body + "\n",
            text,
            count=1,
        )
    return text + f"\n\n## Verification Manifest\n{manifest_body}\n"


# ── git plumbing ─────────────────────────────────────────────────────────


def _git(repo: Path, *args: str, timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _push_branch(repo: Path, remote: str, branch: str) -> None:
    p = _git(repo, "push", "-u", remote, branch, timeout=120)
    if p.returncode != 0:
        raise _GitError(p.stderr.strip() or p.stdout.strip())
