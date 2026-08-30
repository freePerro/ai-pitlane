"""DiffConsensusReviewer — two-LLM agreement gate.

Restores the founding pipeline pattern: two implementers (typically one
on the 3090, one on the 5060) run the SAME slice in parallel; this
reviewer byte-diffs their staged outputs and emits:

  * accept  — every file present on both sides matches byte-for-byte
              and neither side produced files the other didn't.
  * redo    — at least one path disagreed, or one side produced a file
              the other didn't (asymmetric output).
  * blocked — fewer than two implementer outputs were routed in, or
              either implementer errored.

This is the "smart diff" of the LLM-as-Unix-pipe design: where two
specialists agree, the work is high-confidence and skips human review.
Where they disagree, that disagreement IS the audit surface — surface
those files to the human (or to a tiebreak reviewer) instead of forcing
one LLM to defer to the other.

Config:
  diff_max_bytes     : int   — cap per-file unified-diff body in rationale
  reason_max_files   : int   — cap how many disagreeing files to enumerate
"""
from __future__ import annotations

import difflib
import fnmatch
from pathlib import Path
from typing import Any

from orchestrator.agents import register
from orchestrator.agents.protocols import (
    FindingsReport,
    ImplementerResult,
    Reviewer,
    Verdict,
)

_DEFAULT_DIFF_MAX_BYTES = 4000
_DEFAULT_REASON_MAX_FILES = 10
# Always-implementer-side bookkeeping. Each implementer writes its own
# meta.json describing the dispatch (model, slice_id, generated_at, etc.)
# — these will differ by construction across implementers, so they're
# excluded from consensus diffs by default.
_DEFAULT_EXCLUDE_PATHS = ("meta.json",)


@register("reviewer", "diff_consensus")
class DiffConsensusReviewer(Reviewer):
    """Two-implementer consensus gate."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "diff_max_bytes": {
                    "type": "integer",
                    "default": _DEFAULT_DIFF_MAX_BYTES,
                    "description": "Cap per-file unified-diff body in rationale.",
                },
                "reason_max_files": {
                    "type": "integer",
                    "default": _DEFAULT_REASON_MAX_FILES,
                    "description": "Cap how many disagreeing files to enumerate.",
                },
                "exclude_paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Glob patterns (fnmatch, relative to staged root) to "
                        "exclude from the diff. Defaults to ['meta.json'] — "
                        "always-implementer-side bookkeeping. Graphs add "
                        "WO-specific exclusions (e.g. '**/__init__.py' when "
                        "the file is just a package marker)."
                    ),
                },
            },
            "additionalProperties": False,
        }

    def __init__(
        self,
        diff_max_bytes: int = _DEFAULT_DIFF_MAX_BYTES,
        reason_max_files: int = _DEFAULT_REASON_MAX_FILES,
        exclude_paths: list[str] | None = None,
    ) -> None:
        self.diff_max_bytes = int(diff_max_bytes)
        self.reason_max_files = int(reason_max_files)
        self.exclude_paths = (
            list(exclude_paths) if exclude_paths is not None
            else list(_DEFAULT_EXCLUDE_PATHS)
        )

    def review(
        self,
        head_sha: str,
        task_md_path: Path,
        scan_results: list[FindingsReport] | None = None,
    ) -> Verdict:
        """Fallback for non-graph-runtime callers. Consensus requires two
        upstream implementer outputs; without graph inputs there's nothing
        to compare. Always blocks."""
        return Verdict(
            verdict="blocked",
            reason=(
                "diff_consensus: review() requires graph-runtime inputs "
                "(two upstream implementers). Use review_with_inputs."
            ),
        )

    def review_with_inputs(
        self,
        head_sha: str,
        task_md_path: Path,
        scan_results: list[FindingsReport] | None,
        inputs: dict[str, Any],
    ) -> Verdict:
        impls = _collect_implementer_results(inputs)

        if len(impls) < 2:
            return Verdict(
                verdict="blocked",
                reason=(
                    f"diff_consensus: need 2 implementer outputs, got "
                    f"{len(impls)}. Wire two implementer nodes upstream."
                ),
            )

        node_a, impl_a = impls[0]
        node_b, impl_b = impls[1]

        if not impl_a.success or not impl_b.success:
            errs = []
            if not impl_a.success:
                errs.append(f"{node_a}: {impl_a.error or 'unknown error'}")
            if not impl_b.success:
                errs.append(f"{node_b}: {impl_b.error or 'unknown error'}")
            return Verdict(
                verdict="blocked",
                reason=f"diff_consensus: implementer error — {' | '.join(errs)}",
            )

        root_a = _staged_root(impl_a)
        root_b = _staged_root(impl_b)
        if root_a is None or root_b is None:
            return Verdict(
                verdict="blocked",
                reason=(
                    f"diff_consensus: cannot derive staged_root for "
                    f"{node_a if root_a is None else node_b} "
                    "(no files_touched under ai-queue/staged)"
                ),
            )

        files_a = _relative_files(root_a, self.exclude_paths)
        files_b = _relative_files(root_b, self.exclude_paths)

        only_a = sorted(files_a.keys() - files_b.keys())
        only_b = sorted(files_b.keys() - files_a.keys())
        both = sorted(files_a.keys() & files_b.keys())

        differing: list[tuple[str, str]] = []
        for rel in both:
            try:
                bytes_a = (root_a / rel).read_bytes()
                bytes_b = (root_b / rel).read_bytes()
            except OSError as exc:
                return Verdict(
                    verdict="blocked",
                    reason=f"diff_consensus: read failed for {rel}: {exc}",
                )
            if bytes_a == bytes_b:
                continue
            try:
                text_a = bytes_a.decode("utf-8")
                text_b = bytes_b.decode("utf-8")
                diff_body = _unified_diff(
                    text_a, text_b, rel, node_a, node_b, self.diff_max_bytes,
                )
            except UnicodeDecodeError:
                diff_body = (
                    f"<binary file differs: {len(bytes_a)} vs {len(bytes_b)} bytes>"
                )
            differing.append((rel, diff_body))

        if not only_a and not only_b and not differing:
            return Verdict(
                verdict="accept",
                reason=(
                    f"diff_consensus: {node_a} and {node_b} agree on "
                    f"{len(both)} file(s)"
                ),
            )

        return Verdict(
            verdict="redo",
            reason=_format_disagreement(
                node_a, node_b, only_a, only_b, differing, self.reason_max_files,
            ),
            redo_scope=(
                f"two-LLM disagreement between {node_a} and {node_b} — surface "
                "diverging files for human tiebreak or single-implementer fallback"
            ),
        )


def _collect_implementer_results(
    inputs: dict[str, Any],
) -> list[tuple[str, ImplementerResult]]:
    """Walk upstream NodeOutputs and return (node_id, ImplementerResult)
    pairs in upstream-iteration order. Skips non-implementer outputs and
    foreach batches (consensus is over single dispatches per implementer)."""
    out: list[tuple[str, ImplementerResult]] = []
    for upstream in inputs.values():
        node_id = getattr(upstream, "node_id", None) or "<unknown>"
        result = getattr(upstream, "output", None)
        if isinstance(result, ImplementerResult):
            out.append((str(node_id), result))
    return out


def _staged_root(impl: ImplementerResult) -> Path | None:
    """Infer staged_root from files_touched. Looks for the segment
    .../ai-queue/staged/<slice>/ and returns that prefix."""
    if not impl.files_touched:
        return None
    for f in impl.files_touched:
        path = Path(f).resolve()
        parts = path.parts
        for i in range(len(parts) - 2):
            if parts[i] == "ai-queue" and parts[i + 1] == "staged":
                return Path(*parts[: i + 3])
    return None


def _relative_files(root: Path, exclude_paths: list[str] | None = None) -> dict[str, Path]:
    """Return {relative_path: absolute_path} for every regular file under
    root. Paths matching any glob in ``exclude_paths`` (fnmatch syntax,
    relative to root) are skipped."""
    out: dict[str, Path] = {}
    if not root.is_dir():
        return out
    patterns = list(exclude_paths or ())
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel = str(path.relative_to(root))
        if any(fnmatch.fnmatch(rel, pat) for pat in patterns):
            continue
        out[rel] = path
    return out


def _unified_diff(
    text_a: str,
    text_b: str,
    rel: str,
    node_a: str,
    node_b: str,
    max_bytes: int,
) -> str:
    diff_lines = list(
        difflib.unified_diff(
            text_a.splitlines(keepends=True),
            text_b.splitlines(keepends=True),
            fromfile=f"{node_a}:{rel}",
            tofile=f"{node_b}:{rel}",
            n=3,
        )
    )
    body = "".join(diff_lines)
    if len(body.encode("utf-8")) > max_bytes:
        body = body.encode("utf-8")[:max_bytes].decode("utf-8", errors="ignore")
        body += "\n... [diff truncated]"
    return body


def _format_disagreement(
    node_a: str,
    node_b: str,
    only_a: list[str],
    only_b: list[str],
    differing: list[tuple[str, str]],
    max_files: int,
) -> str:
    parts: list[str] = [
        f"diff_consensus: {node_a} and {node_b} disagree",
        f"  files only in {node_a}: {len(only_a)}",
        f"  files only in {node_b}: {len(only_b)}",
        f"  files differing in content: {len(differing)}",
    ]
    if only_a:
        parts.append(f"\nOnly in {node_a}:")
        for rel in only_a[:max_files]:
            parts.append(f"  + {rel}")
        if len(only_a) > max_files:
            parts.append(f"  ... and {len(only_a) - max_files} more")
    if only_b:
        parts.append(f"\nOnly in {node_b}:")
        for rel in only_b[:max_files]:
            parts.append(f"  + {rel}")
        if len(only_b) > max_files:
            parts.append(f"  ... and {len(only_b) - max_files} more")
    for rel, diff_body in differing[:max_files]:
        parts.append(f"\n--- diff: {rel} ---\n{diff_body}")
    if len(differing) > max_files:
        parts.append(f"\n... and {len(differing) - max_files} more diffs")
    return "\n".join(parts)
