"""FinalizerPrimitive — lands a staged CGR proposal at its real destination.

The last node in a contract-guarded refactor (CGR) graph. Runs after
``gate_contract``; only fires when the gate's verdict is ``accept``.
Walks the upstream implementer's staging dir, copies each file to
``<repo_path>/<rel_path>``, and (optionally) removes the staging dir.

With the finalizer in place a CGR slice runs end-to-end unattended:
the staged file lands in the real repo, ready for human review + commit.
When the gate did not accept, the finalizer no-ops with a
``skipped_reason`` — the upstream gate is the source of truth, the
finalizer never overrides it.

Inputs (config or upstream):
  - ``repo_path``     : abs destination repo root. Required.
  - ``staging_root``  : where slice staging dirs live
                        (default ``<repo_path>/ai-queue/staged``).
  - ``staged_root``   : explicit single staging dir; overrides discovery.
  - ``cleanup``       : rm the staging dir after success (default true).

Output (dict):
  {
      "ok": bool,
      "success": bool,
      "error": str | None,
      "files_moved": int,
      "files_overwritten": [rel_path, ...],
      "files_unchanged":  [rel_path, ...],
      "staged_root": str | None,
      "cleanup_performed": bool,
      "skipped_reason": str | None,
  }
"""
from __future__ import annotations

import logging
import shutil
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any

from orchestrator.agents import register

logger = logging.getLogger(__name__)


@register("primitive", "finalizer")
class FinalizerPrimitive:
    """Move staged files to their real destinations after gate_contract accepts."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "repo_path": {"type": "string"},
                "staging_root": {"type": "string"},
                "staged_root": {"type": "string"},
                "cleanup": {"type": "boolean", "default": True},
            },
            "required": ["repo_path"],
            "additionalProperties": False,
        }

    def __init__(
        self,
        repo_path: str,
        staging_root: str | None = None,
        staged_root: str | None = None,
        cleanup: bool = True,
    ) -> None:
        if not repo_path:
            raise ValueError("finalizer: repo_path is required")
        self.repo_path = Path(repo_path)
        self.staging_root = Path(staging_root) if staging_root else (
            self.repo_path / "ai-queue" / "staged"
        )
        self.staged_root_override = Path(staged_root) if staged_root else None
        self.cleanup = bool(cleanup)

    def run(
        self,
        inputs: dict[str, Any],
        execution_context: Any,
        config: dict[str, Any],
    ) -> dict[str, Any]:
        verdict = _find_contract_verdict(inputs)
        if verdict is None:
            return _err(
                "could not find a contract_guard Verdict in upstream inputs; "
                "wire gate_contract -> finalizer"
            )
        if verdict != "accept":
            return _skip(
                f"gate_contract verdict was {verdict!r}; finalizer only "
                "fires on 'accept'"
            )

        if self.staged_root_override:
            staged_root = self.staged_root_override
        else:
            roots = _derive_staged_roots(inputs, self.staging_root)
            if not roots:
                return _err(
                    "no staged_root in upstream files_touched; wire "
                    "imports_inferrer (or apply_manifest) -> finalizer"
                )
            # Consensus gate has already vetted byte-equality across
            # implementer staging dirs; pick the first non-empty one.
            staged_root = _first_nonempty(roots) or roots[0]

        if not staged_root.exists() or not staged_root.is_dir():
            return _err(f"staged_root does not exist: {staged_root}")

        files = [p for p in staged_root.rglob("*") if p.is_file()]
        if not files:
            return _err(f"staged_root has no files: {staged_root}")

        moved: list[str] = []
        overwritten: list[str] = []
        unchanged: list[str] = []
        for src in files:
            rel = src.relative_to(staged_root)
            dst = self.repo_path / rel
            try:
                if dst.exists():
                    if _bytes_equal(src, dst):
                        unchanged.append(str(rel))
                        continue
                    overwritten.append(str(rel))
                else:
                    dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                moved.append(str(rel))
            except OSError as exc:
                return _err(
                    f"copy failed: {src} -> {dst}: {exc}",
                    files_moved=len(moved),
                    files_overwritten=overwritten,
                    files_unchanged=unchanged,
                    staged_root=str(staged_root),
                )

        cleanup_performed = False
        if self.cleanup:
            try:
                shutil.rmtree(staged_root)
                cleanup_performed = True
            except OSError as exc:
                # Files already landed; surface the cleanup failure but
                # don't fail the run — the artifact moved successfully.
                logger.warning("finalizer: cleanup failed for %s: %s", staged_root, exc)

        return {
            "ok": True,
            "success": True,
            "error": None,
            "files_moved": len(moved),
            "files_overwritten": overwritten,
            "files_unchanged": unchanged,
            "staged_root": str(staged_root),
            "cleanup_performed": cleanup_performed,
            "skipped_reason": None,
        }


# ── upstream parsing ──────────────────────────────────────────────────


def _coerce_to_dict(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if isinstance(value, dict):
        return value
    if is_dataclass(value) and not isinstance(value, type):
        try:
            return asdict(value)
        except TypeError:
            return None
    return None


def _iter_outputs(inputs: dict[str, Any]):
    """Yield each upstream node's primary output payload — the raw value
    plus its ``output``/``output_data`` attrs if the runtime wrapped it."""
    for v in inputs.values():
        yield v
        for attr in ("output", "output_data"):
            if hasattr(v, attr):
                yield getattr(v, attr)


def _find_contract_verdict(inputs: dict[str, Any]) -> str | None:
    """Walk upstream payloads and return the verdict label of the first
    contract_guard-shaped Verdict found (a Verdict whose reason mentions
    'contract_guard' or whose plain shape is a Verdict). Falls back to
    any Verdict if no contract-tagged one is present — graph wiring is
    the contract that gate_contract sits upstream."""
    fallback: str | None = None
    for v in _iter_outputs(inputs):
        verdict = getattr(v, "verdict", None)
        reason = getattr(v, "reason", None)
        if not isinstance(verdict, str):
            continue
        if isinstance(reason, str) and "contract_guard" in reason:
            return verdict
        if fallback is None:
            fallback = verdict
    return fallback


def _derive_staged_roots(inputs: dict[str, Any], staging_root: Path) -> list[Path]:
    """Look at every upstream payload's ``files_touched`` and infer the
    slice staging dir (``<staging_root>/<slice_id>/``). De-duplicates
    while preserving order."""
    try:
        marker = staging_root.resolve()
    except OSError:
        marker = staging_root
    seen: set[Path] = set()
    roots: list[Path] = []
    for v in _iter_outputs(inputs):
        d = _coerce_to_dict(v)
        if not d:
            ft = getattr(v, "files_touched", None)
            if not ft:
                continue
        else:
            ft = d.get("files_touched")
        if not isinstance(ft, (list, tuple)) or not ft:
            continue
        for entry in ft:
            try:
                p = Path(str(entry)).resolve()
                rel = p.relative_to(marker)
            except (ValueError, OSError):
                continue
            if not rel.parts:
                continue
            root = staging_root / rel.parts[0]
            if root not in seen:
                seen.add(root)
                roots.append(root)
            break
    return roots


def _first_nonempty(roots: list[Path]) -> Path | None:
    for r in roots:
        if r.exists() and any(p.is_file() for p in r.rglob("*")):
            return r
    return None


def _bytes_equal(a: Path, b: Path) -> bool:
    try:
        return a.read_bytes() == b.read_bytes()
    except OSError:
        return False


def _err(msg: str, **extra: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        "ok": False,
        "success": False,
        "error": msg,
        "files_moved": 0,
        "files_overwritten": [],
        "files_unchanged": [],
        "staged_root": None,
        "cleanup_performed": False,
        "skipped_reason": None,
    }
    out.update(extra)
    return out


def _skip(reason: str) -> dict[str, Any]:
    return {
        "ok": True,
        "success": True,
        "error": None,
        "files_moved": 0,
        "files_overwritten": [],
        "files_unchanged": [],
        "staged_root": None,
        "cleanup_performed": False,
        "skipped_reason": reason,
    }
