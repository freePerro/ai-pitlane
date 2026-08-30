"""AdversarialScanner — the two-pass red-team Scanner plugin.

Pass 1: role-2 red-team auditor (baseline).
Pass 2: winner-takes-all competition primed with pass-1 findings.

This class is a thin ABC-conforming wrapper around the existing
``tgd.tools.orchestrator.local_ai_reviewer._run_adversarial_scan``
function. Phase 1 keeps the legacy function in place so the live
reviewer path continues to work unchanged; Phase 2 (or later) can
migrate the function into this class as the sole source of truth.

Registered as kind ``"adversarial_two_pass"``.
"""
from __future__ import annotations

import logging
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from orchestrator import local_ai_reviewer as _reviewer_mod
from orchestrator.agents import (
    Finding,
    FindingsReport,
    Scanner,
    ScanScope,
    Severity,
    register,
)
from orchestrator.paths import PATHS

logger = logging.getLogger(__name__)

_DEFAULT_ENDPOINT = "http://127.0.0.1:11440/v1/chat/completions"
_DEFAULT_MODEL = "gemma-4-26b-a4b"
_DEFAULT_TIMEOUT_S = 120
_DEFAULT_MAX_BYTES = 12000

_REPO_ROOT = PATHS.workspace_root


@register("scanner", "adversarial_two_pass")
class AdversarialScanner(Scanner):
    """Two-pass adversarial code scanner (vLLM/Gemma backend).

    Per-instance configuration:
      - ``endpoint``: vLLM OpenAI-compatible chat/completions URL
      - ``model``: model name the endpoint serves
      - ``timeout_s``: per-call timeout
      - ``max_bytes``: per-file diff cap passed to the scanner
    """

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "endpoint": {
                    "type": "string",
                    "default": _DEFAULT_ENDPOINT,
                    "description": "OpenAI-compatible endpoint for the scanner model",
                },
                "model": {
                    "type": "string",
                    "default": _DEFAULT_MODEL,
                    "description": "Model name served by the endpoint",
                },
                "timeout_s": {
                    "type": "integer",
                    "minimum": 1,
                    "default": _DEFAULT_TIMEOUT_S,
                    "description": "Per-call timeout in seconds",
                },
                "max_bytes": {
                    "type": "integer",
                    "minimum": 1024,
                    "default": _DEFAULT_MAX_BYTES,
                    "description": "Max bytes of scope text sent to the model",
                },
            },
            "additionalProperties": False,
        }

    def __init__(
        self,
        endpoint: str = _DEFAULT_ENDPOINT,
        model: str = _DEFAULT_MODEL,
        timeout_s: int = _DEFAULT_TIMEOUT_S,
        max_bytes: int = _DEFAULT_MAX_BYTES,
    ) -> None:
        self.endpoint = endpoint
        self.model = model
        self.timeout_s = timeout_s
        self.max_bytes = max_bytes

    # ── ScanScope → diff text helpers ─────────────────────────────────

    def _scope_as_diff(self, scope: ScanScope) -> str:
        """Materialize a ScanScope into the diff-like text the
        legacy ``_run_adversarial_scan`` passes to the LLM.

        - ``commit_sha``: ``git show --stat --patch <sha>`` (the
          established shape the legacy function uses).
        - ``files``: each file presented as a labeled block with
          full content (single-file audit mode).
        - ``directory``: listed files under the directory, each as
          a labeled block. Caller is responsible for constraining
          the directory (scanner does NOT recursively walk).
        - ``glob``: resolves against _REPO_ROOT and uses the
          ``files`` code path.
        """
        max_bytes = self.max_bytes
        if scope.commit_sha:
            return self._diff_for_commit(scope.commit_sha, max_bytes)
        paths = self._resolve_paths(scope)
        if not paths:
            return "(empty scope — no files to scan)"
        blocks: list[str] = []
        remaining = max_bytes
        for p in paths:
            rel = self._relpath(p)
            try:
                content = p.read_text(errors="replace")
            except OSError as exc:
                blocks.append(f"File: {rel}\n(error reading: {exc})\n")
                continue
            header = f"File: {rel}\n{'=' * 60}\n"
            body = header + content + "\n"
            if len(body) > remaining:
                body = body[:remaining] + (
                    f"\n... [truncated — file is {len(content)} bytes, "
                    f"scanning first {remaining} of this scope's budget]\n"
                )
                blocks.append(body)
                break
            blocks.append(body)
            remaining -= len(body)
        return "\n".join(blocks)

    def _diff_for_commit(self, sha: str, max_bytes: int) -> str:
        try:
            r = subprocess.run(
                ["git", "show", "--stat", "--patch", sha],
                cwd=_REPO_ROOT,
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
        except (subprocess.SubprocessError, OSError) as exc:
            return f"(git show exception: {exc})"
        if r.returncode != 0:
            return f"(git show failed: rc={r.returncode})"
        out = r.stdout
        if len(out) > max_bytes:
            out = out[:max_bytes] + "\n... [truncated by adversarial scanner]\n"
        return out

    def _resolve_paths(self, scope: ScanScope) -> list[Path]:
        """Return absolute Paths from the scope's files/directory/glob.

        PO-R3: Uses execution_context.get_scan_base() if available,
        falls back to _REPO_ROOT for backward compatibility.
        """
        scan_base = (
            scope.execution_context.get_scan_base()
            if scope.execution_context else _REPO_ROOT
        )
        paths: list[Path] = []
        for p in scope.files:
            abs_p = p if p.is_absolute() else scan_base / p
            if abs_p.is_file():
                paths.append(abs_p)
        if scope.directory is not None:
            abs_dir = (
                scope.directory if scope.directory.is_absolute()
                else scan_base / scope.directory
            )
            if abs_dir.is_dir():
                for child in sorted(abs_dir.iterdir()):
                    if child.is_file():
                        paths.append(child)
        if scope.glob:
            for match in sorted(scan_base.glob(scope.glob)):
                if match.is_file():
                    paths.append(match)
        # Dedupe while preserving order
        seen: set[Path] = set()
        out: list[Path] = []
        for p in paths:
            rp = p.resolve()
            if rp not in seen:
                seen.add(rp)
                out.append(p)
        return out

    def _relpath(self, p: Path) -> str:
        try:
            return str(p.resolve().relative_to(_REPO_ROOT))
        except ValueError:
            return str(p)

    # ── Scanner interface ────────────────────────────────────────────

    def scan(self, scope: ScanScope) -> FindingsReport:
        """Run the two-pass scan against the resolved scope and
        return a FindingsReport. Never raises — on infrastructure
        error returns a report with ``scanner_error`` populated.
        """
        started_at = datetime.now(timezone.utc)
        report = FindingsReport(
            findings=[],
            scanner_kind=self.kind,
            scope_description=scope.describe(),
            started_at=started_at,
        )

        diff_text = self._scope_as_diff(scope)
        # Temporarily monkey-patch the legacy function's diff getter
        # so it sees our resolved scope instead of git-show-HEAD.
        # We save + restore to keep the live reviewer path intact.
        original = getattr(_reviewer_mod, "_get_commit_diff")
        setattr(
            _reviewer_mod,
            "_get_commit_diff",
            lambda max_bytes=self.max_bytes: diff_text[:max_bytes],
        )
        try:
            raw = getattr(_reviewer_mod, "_run_adversarial_scan")(
                self.endpoint, self.model, self.timeout_s,
            )
        finally:
            setattr(_reviewer_mod, "_get_commit_diff", original)

        if raw.get("scanner_error"):
            report.scanner_error = str(raw["scanner_error"])
        report.pass_counts = {
            "pass1": int(raw.get("pass1_count") or 0),
            "pass2": int(raw.get("pass2_count") or 0),
        }
        for raw_f in raw.get("findings") or []:
            report.findings.append(
                Finding(
                    severity=self._normalize_severity(raw_f.get("severity")),
                    category=str(raw_f.get("issue") or "other")[:120],
                    description=str(raw_f.get("issue") or "")[:400],
                    fix=str(raw_f.get("fix") or "")[:400],
                    file=str(raw_f.get("file") or ""),
                    line=str(raw_f.get("line") or ""),
                    source=self.kind,
                )
            )
        report.finished_at = datetime.now(timezone.utc)
        return report

    @staticmethod
    def _normalize_severity(value: Any) -> Severity:
        """Coerce any value to the closest valid Severity literal."""
        v = str(value or "nit").strip().lower()
        if v == "blocker":
            return "blocker"
        if v == "high":
            return "high"
        if v == "medium":
            return "medium"
        if v == "low":
            return "low"
        if v == "nit":
            return "nit"
        # Common synonyms
        if v in {"critical", "crit"}:
            return "blocker"
        if v in {"warn", "warning", "med"}:
            return "medium"
        if v in {"info", "notice"}:
            return "low"
        return "nit"
