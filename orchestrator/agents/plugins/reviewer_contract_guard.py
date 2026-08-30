"""ContractGuardReviewer — golden-fixture gate for refactors.

Runs a configured shell command, captures stdout, and either:
  * captures a baseline (first run, when fixture missing + auto_baseline=true), or
  * diffs current output against the stored fixture and emits an accept/redo verdict.

This is the engine for "contract-guarded refactor" graphs. The contract command
is whatever dumps the public surface you want to preserve across a refactor:
  * MCP tool list dump
  * OpenAPI spec dump
  * AST signature dump
  * Database schema dump

Config:
  contract_command : list[str]    argv passed to subprocess.run (no shell)
  cwd              : str           working dir for the command
  fixture_path     : str           file path; relative to cwd unless absolute
  timeout_s        : int           default 60
  auto_baseline    : bool          if true, missing fixture is written from current run
  diff_max_bytes   : int           cap for diff body in verdict.reason

Verdict mapping:
  accept   — current output matches fixture (or baseline was just captured)
  redo     — current output drifts from fixture; unified diff included in reason
  blocked  — command failed, fixture missing without auto_baseline, or io error
"""
from __future__ import annotations

import difflib
import logging
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from orchestrator.agents import register
from orchestrator.agents.protocols import FindingsReport, Reviewer, Verdict

logger = logging.getLogger(__name__)

_DEFAULT_TIMEOUT_S = 60
_DEFAULT_DIFF_MAX_BYTES = 8000


@register("reviewer", "contract_guard")
class ContractGuardReviewer(Reviewer):
    """Gate a refactor against a captured contract fixture."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "contract_command": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "argv passed to subprocess.run (no shell).",
                },
                "cwd": {
                    "type": "string",
                    "description": "Working directory for the command.",
                },
                "fixture_path": {
                    "type": "string",
                    "description": "Golden-fixture file path; relative to cwd unless absolute.",
                },
                "timeout_s": {"type": "integer", "default": _DEFAULT_TIMEOUT_S},
                "auto_baseline": {
                    "type": "boolean",
                    "default": True,
                    "description": "If true, a missing fixture is written from the first run.",
                },
                "diff_max_bytes": {
                    "type": "integer",
                    "default": _DEFAULT_DIFF_MAX_BYTES,
                },
            },
            "required": ["contract_command", "cwd", "fixture_path"],
            "additionalProperties": False,
        }

    def __init__(
        self,
        contract_command: list[str],
        cwd: str,
        fixture_path: str,
        timeout_s: int = _DEFAULT_TIMEOUT_S,
        auto_baseline: bool = True,
        diff_max_bytes: int = _DEFAULT_DIFF_MAX_BYTES,
    ) -> None:
        if not contract_command:
            raise ValueError("contract_guard: contract_command must be a non-empty argv list")
        self.contract_command = list(contract_command)
        self.cwd = Path(cwd)
        fp = Path(fixture_path)
        self.fixture_path = fp if fp.is_absolute() else self.cwd / fp
        self.timeout_s = int(timeout_s)
        self.auto_baseline = bool(auto_baseline)
        self.diff_max_bytes = int(diff_max_bytes)

    def review_with_inputs(
        self,
        head_sha: str,
        task_md_path: Path,
        scan_results: list[FindingsReport] | None,
        inputs: dict[str, Any],
    ) -> Verdict:
        """Graph-runtime entry point. Discovers the upstream implementer's
        staged_root via files_touched and runs the contract probe against
        an overlay of those staged files on a scratch copy of cwd. This is
        what makes the gate actually contract-guarding — without overlay,
        the probe sees committed code, not Gemma's proposal."""
        staged_roots = _derive_staged_roots(inputs, self.cwd)
        if not staged_roots:
            return Verdict(
                verdict="blocked",
                reason=(
                    "contract_guard: no staged files to overlay (implementer "
                    "produced no files_touched). Cannot verify contract."
                ),
            )
        return self._review_with_overlay(staged_roots)

    def review(
        self,
        head_sha: str,
        task_md_path: Path,
        scan_results: list[FindingsReport] | None = None,
    ) -> Verdict:
        """Fallback when invoked without graph-runtime inputs (e.g. from
        a test harness). Probes cwd directly — useful only for capturing
        a baseline against committed code."""
        try:
            current = _run_contract(self.contract_command, self.cwd, self.timeout_s)
        except _ContractError as exc:
            return Verdict(verdict="blocked", reason=f"contract_guard: {exc}")

        if not self.fixture_path.exists():
            if not self.auto_baseline:
                return Verdict(
                    verdict="blocked",
                    reason=(
                        f"contract_guard: fixture missing at {self.fixture_path} "
                        "and auto_baseline=false"
                    ),
                )
            try:
                self.fixture_path.parent.mkdir(parents=True, exist_ok=True)
                self.fixture_path.write_text(current, encoding="utf-8")
            except OSError as exc:
                return Verdict(
                    verdict="blocked",
                    reason=f"contract_guard: failed to write baseline fixture: {exc}",
                )
            return Verdict(
                verdict="accept",
                reason=f"contract_guard: baseline captured at {self.fixture_path}",
            )

        try:
            golden = self.fixture_path.read_text(encoding="utf-8")
        except OSError as exc:
            return Verdict(
                verdict="blocked",
                reason=f"contract_guard: failed to read fixture: {exc}",
            )

        if golden == current:
            return Verdict(
                verdict="accept",
                reason=f"contract_guard: current output matches {self.fixture_path.name}",
            )

        diff_body = _unified_diff(golden, current, self.fixture_path.name, self.diff_max_bytes)
        return Verdict(
            verdict="redo",
            reason=(
                f"contract_guard: drift detected vs {self.fixture_path.name}\n"
                f"{diff_body}"
            ),
            redo_scope="contract drift — re-examine the change against the captured contract",
        )

    def _review_with_overlay(self, staged_roots: list[Path]) -> Verdict:
        """Copy cwd to a scratch dir, overlay each staged_root in order
        (later roots win on path conflict), run the probe in scratch, diff
        against golden. Multiple roots arise when an upstream implementer
        was fanned over a ForEachBatch (e.g. chunk_planner) — each chunk
        produces its own staging dir; the union is the proposal under
        test."""
        with tempfile.TemporaryDirectory(prefix="contract_guard_overlay_") as tmp:
            scratch = Path(tmp) / "repo"
            try:
                shutil.copytree(
                    self.cwd,
                    scratch,
                    symlinks=False,
                    ignore=shutil.ignore_patterns(
                        ".git", "__pycache__", ".venv", "node_modules",
                        "ai-queue", ".pytest_cache", ".ruff_cache",
                    ),
                )
            except OSError as exc:
                return Verdict(
                    verdict="blocked",
                    reason=f"contract_guard: failed to copy {self.cwd} to scratch: {exc}",
                )

            overlaid_total = 0
            for root in staged_roots:
                try:
                    overlaid_total += _apply_overlay(root, scratch)
                except OSError as exc:
                    return Verdict(
                        verdict="blocked",
                        reason=f"contract_guard: overlay failed for {root}: {exc}",
                    )
            if not overlaid_total:
                return Verdict(
                    verdict="blocked",
                    reason=f"contract_guard: staged_roots {staged_roots!r} contained no files to overlay",
                )

            try:
                current = _run_contract(self.contract_command, scratch, self.timeout_s)
            except _ContractError as exc:
                return Verdict(
                    verdict="blocked",
                    reason=f"contract_guard (overlay): {exc}",
                )

            if not self.fixture_path.exists():
                if not self.auto_baseline:
                    return Verdict(
                        verdict="blocked",
                        reason=(
                            f"contract_guard: fixture missing at {self.fixture_path} "
                            "and auto_baseline=false"
                        ),
                    )
                # Refuse auto-baseline against an overlay — the baseline
                # must be captured from committed code, not from a staged
                # proposal that may itself drift the contract.
                return Verdict(
                    verdict="blocked",
                    reason=(
                        f"contract_guard: fixture missing at {self.fixture_path}; "
                        "refusing to baseline against staged overlay. Run the "
                        "probe directly against cwd to capture a baseline first."
                    ),
                )

            try:
                golden = self.fixture_path.read_text(encoding="utf-8")
            except OSError as exc:
                return Verdict(
                    verdict="blocked",
                    reason=f"contract_guard: failed to read fixture: {exc}",
                )

            if golden == current:
                return Verdict(
                    verdict="accept",
                    reason=(
                        f"contract_guard (overlay of {overlaid_total} staged file(s)): "
                        f"surface matches {self.fixture_path.name}"
                    ),
                )

            diff_body = _unified_diff(
                golden, current, self.fixture_path.name, self.diff_max_bytes,
            )
            return Verdict(
                verdict="redo",
                reason=(
                    f"contract_guard (overlay of {overlaid_total} staged file(s)): "
                    f"drift detected vs {self.fixture_path.name}\n{diff_body}"
                ),
                redo_scope=(
                    "contract drift in staged overlay — re-examine the change "
                    "against the captured contract"
                ),
            )


def _derive_staged_roots(inputs: dict[str, Any], cwd: Path) -> list[Path]:
    """Walk upstream node outputs for ImplementerResult(s) and infer the
    staged root(s) from each one's files_touched. Looks for the segment
    `<cwd>/ai-queue/staged/<slice>/` and returns that prefix.

    Handles two upstream shapes:
      - bare ImplementerResult (single dispatch),
      - ForEachResultBatch carrying N ImplementerResults (one per chunk
        when the implementer was fanned over a ForEachBatch — e.g.
        downstream of chunk_planner).
    Order is upstream-iteration order, then within a batch by item index;
    callers overlay later roots on top of earlier ones, so this matches
    the foreach iteration order seen by the implementer.
    """
    marker = cwd / "ai-queue" / "staged"
    marker_resolved = marker.resolve()
    roots: list[Path] = []
    seen: set[Path] = set()

    def _consider(impl_result: Any) -> None:
        files_touched = getattr(impl_result, "files_touched", None)
        if not files_touched:
            return
        for f in files_touched:
            try:
                rel = Path(f).resolve().relative_to(marker_resolved)
            except (ValueError, OSError):
                continue
            slice_dir = rel.parts[0] if rel.parts else None
            if not slice_dir:
                continue
            root = marker / slice_dir
            if root not in seen:
                seen.add(root)
                roots.append(root)
            return  # one root per implementer result is enough

    for upstream in inputs.values():
        out = getattr(upstream, "output", None)
        # ForEachResultBatch: dig into per-item ImplementerResults.
        results = getattr(out, "results", None)
        if results and hasattr(out, "source_batch"):
            for item_result in results:
                _consider(getattr(item_result, "output", None))
            continue
        _consider(out)
    return roots


def _apply_overlay(staged_root: Path, scratch: Path) -> int:
    """Copy every regular file under staged_root to scratch at the same
    relative path. Returns count of files overlaid."""
    count = 0
    for path in staged_root.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(staged_root)
        dst = scratch / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dst)
        count += 1
    return count


class _ContractError(RuntimeError):
    pass


def _run_contract(argv: list[str], cwd: Path, timeout_s: int) -> str:
    try:
        proc = subprocess.run(
            argv,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except FileNotFoundError as exc:
        raise _ContractError(f"command not found: {argv[0]} ({exc})") from exc
    except subprocess.TimeoutExpired as exc:
        raise _ContractError(f"command timed out after {timeout_s}s: {argv}") from exc
    if proc.returncode != 0:
        stderr_tail = (proc.stderr or "").strip().splitlines()[-5:]
        raise _ContractError(
            f"command exited {proc.returncode}: {' '.join(argv)} :: "
            + " | ".join(stderr_tail)
        )
    return proc.stdout


def _unified_diff(golden: str, current: str, name: str, max_bytes: int) -> str:
    diff_lines = list(
        difflib.unified_diff(
            golden.splitlines(keepends=True),
            current.splitlines(keepends=True),
            fromfile=f"{name} (golden)",
            tofile=f"{name} (current)",
            n=3,
        )
    )
    body = "".join(diff_lines)
    if len(body.encode("utf-8")) > max_bytes:
        body = body.encode("utf-8")[:max_bytes].decode("utf-8", errors="ignore")
        body += "\n... [diff truncated]"
    return body
