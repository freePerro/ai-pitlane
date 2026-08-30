"""WorkOrderGuardrailsPrimitive — pre-impl preflight checks.

Runs between ``work_order_picker`` and the implementer dispatch. Three
classes of catch, each can be configured/disabled independently:

1. **file_size** — sums the byte counts of every path inlined into the
   Ground Truth section (files_in + paths cited in research_first).
   Blocks if any single file > ``per_file_max_bytes`` or total >
   ``total_max_bytes``. The per-file cap exists because llama-server's
   runtime ctx (``-c 32768``) leaves ~28K tokens for prompt after the
   implementer's max_tokens budget — a single 100KB file dump is already
   >25K tokens.

2. **context_budget** — estimates total prompt tokens (system prompt +
   work-order body + Ground Truth) and compares against the implementer
   node's ``max_tokens`` plus the runtime ctx. Blocks if
   ``estimated_prompt_tokens + max_tokens > runtime_ctx_tokens``. Catches
   the exact 400 error vLLM throws on context overflow, but BEFORE the
   round-trip and before the picker mutates ``status: in_progress``.

3. **import_resolution** — scans every ``from X import Y`` line in the
   work-order's source-code blocks. Each imported module path must
   either (a) exist in the repo, (b) be a third-party package, OR (c)
   match a path the slice itself creates (in ``files_in``). Catches the
   "slice S5 imports OutlookAccount but s1 hasn't merged yet" class.

All three checks raise typed BLOCKERs with actionable detail (which
file, which budget, which import). The dispatcher records the BLOCKER
in dispatch.json + the slice gets skipped without firing the LLM.

Wire as a `primitive` node DOWNSTREAM of `work_order_picker` and
UPSTREAM of `router_rb` in the graph.

2026-04-27: built after a session where every one of these classes hit
real cost (vLLM 400, manual rewrites, redispatch cycles). Doug's call.
"""
from __future__ import annotations

import logging
import re
import sys
from pathlib import Path
from typing import Any

from orchestrator.agents import register
from orchestrator.agents.protocols import ExecutionContext

logger = logging.getLogger(__name__)


# Default thresholds — generous but enforce SOMETHING.
_DEFAULT_PER_FILE_MAX_BYTES = 80_000   # any single Ground Truth file
_DEFAULT_TOTAL_MAX_BYTES = 120_000      # all Ground Truth files combined
_DEFAULT_RUNTIME_CTX_TOKENS = 32_768    # llama-server -c flag default for our setup
_DEFAULT_PROMPT_OVERHEAD_TOKENS = 2_000  # system prompt + framing

# 4 chars ≈ 1 token is a conservative-ish heuristic for English+code.
_CHARS_PER_TOKEN_HEURISTIC = 3.5


@register("primitive", "work_order_guardrails")
class WorkOrderGuardrailsPrimitive:
    """Pre-impl preflight: file-size, context-budget, import-resolution."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "check_file_size": {"type": "boolean", "default": True},
                "check_context_budget": {"type": "boolean", "default": True},
                "check_import_resolution": {"type": "boolean", "default": True},
                "per_file_max_bytes": {
                    "type": "integer",
                    "default": _DEFAULT_PER_FILE_MAX_BYTES,
                    "description": "Block if any Ground Truth file exceeds this. Default 80KB.",
                },
                "total_max_bytes": {
                    "type": "integer",
                    "default": _DEFAULT_TOTAL_MAX_BYTES,
                    "description": "Block if total Ground Truth bytes (all files combined) exceeds this. Default 120KB.",
                },
                "runtime_ctx_tokens": {
                    "type": "integer",
                    "default": _DEFAULT_RUNTIME_CTX_TOKENS,
                    "description": "llama-server runtime context window. Should match `-c` flag. Default 32768.",
                },
                "prompt_overhead_tokens": {
                    "type": "integer",
                    "default": _DEFAULT_PROMPT_OVERHEAD_TOKENS,
                    "description": "Token slack for system prompt + framing. Default 2000.",
                },
            },
            "additionalProperties": False,
        }

    def __init__(
        self,
        check_file_size: bool = True,
        check_context_budget: bool = True,
        check_import_resolution: bool = True,
        per_file_max_bytes: int = _DEFAULT_PER_FILE_MAX_BYTES,
        total_max_bytes: int = _DEFAULT_TOTAL_MAX_BYTES,
        runtime_ctx_tokens: int = _DEFAULT_RUNTIME_CTX_TOKENS,
        prompt_overhead_tokens: int = _DEFAULT_PROMPT_OVERHEAD_TOKENS,
    ) -> None:
        self.check_file_size = check_file_size
        self.check_context_budget = check_context_budget
        self.check_import_resolution = check_import_resolution
        self.per_file_max_bytes = per_file_max_bytes
        self.total_max_bytes = total_max_bytes
        self.runtime_ctx_tokens = runtime_ctx_tokens
        self.prompt_overhead_tokens = prompt_overhead_tokens

    def run(
        self,
        inputs: dict[str, Any],
        execution_context: ExecutionContext,
        config: dict,
    ) -> dict[str, Any]:
        # Allow per-call overrides via config patch
        check_file_size = bool(config.get("check_file_size", self.check_file_size))
        check_context_budget = bool(config.get("check_context_budget", self.check_context_budget))
        check_import_resolution = bool(config.get("check_import_resolution", self.check_import_resolution))
        per_file_max = int(config.get("per_file_max_bytes", self.per_file_max_bytes))
        total_max = int(config.get("total_max_bytes", self.total_max_bytes))
        runtime_ctx = int(config.get("runtime_ctx_tokens", self.runtime_ctx_tokens))
        prompt_overhead = int(config.get("prompt_overhead_tokens", self.prompt_overhead_tokens))
        impl_max_tokens = int(config.get("impl_max_tokens", 16000))

        # Find slice info from upstream picker output
        pick = _find_picker_output(inputs)
        if pick is None or not pick.get("ok") or pick.get("skipped"):
            # Nothing to guard
            return {"ok": True, "skipped": True, "reason": "no slice picked upstream"}

        slice_id = pick.get("slice_id")
        wo_path_str = pick.get("task_md") or pick.get("task_md_path")
        repo_path_str = pick.get("repo_path")
        if not slice_id or not wo_path_str or not repo_path_str:
            return {
                "ok": False,
                "error": f"upstream picker missing required keys for slice_id={slice_id}",
            }

        wo_path = Path(wo_path_str)
        repo_path = Path(repo_path_str)
        try:
            body = wo_path.read_text(encoding="utf-8")
        except OSError as exc:
            return {"ok": False, "error": f"cannot read work-order {wo_path}: {exc}"}

        findings: list[dict] = []

        # ── 1. file_size ────────────────────────────────────────────
        files_in_paths = _extract_files_in_paths(body)
        research_paths = _extract_research_paths(body, repo_path)
        all_paths = list(dict.fromkeys(files_in_paths + research_paths))

        per_file_sizes: dict[str, int] = {}
        total_bytes = 0
        for rel in all_paths:
            full = (repo_path / rel.split("(", 1)[0].strip().rstrip("/")).resolve()
            try:
                if not full.is_file():
                    continue
                size = full.stat().st_size
            except OSError:
                continue
            per_file_sizes[rel] = size
            total_bytes += size

        if check_file_size:
            for rel, size in per_file_sizes.items():
                if size > per_file_max:
                    findings.append({
                        "kind": "file_size",
                        "severity": "blocker",
                        "detail": (
                            f"{rel} is {size:,} bytes — exceeds per-file cap "
                            f"{per_file_max:,}. Refactor: emit a NEW module file "
                            f"under tgd/modules/<area>/ instead of patching the monster."
                        ),
                    })
            if total_bytes > total_max:
                findings.append({
                    "kind": "file_size",
                    "severity": "blocker",
                    "detail": (
                        f"Ground Truth total = {total_bytes:,} bytes across "
                        f"{len(per_file_sizes)} file(s) — exceeds total cap "
                        f"{total_max:,}. Drop large research_first refs or split "
                        f"the slice."
                    ),
                })

        # ── 2. context_budget ───────────────────────────────────────
        if check_context_budget:
            # Rough estimate: prompt = system_overhead + body + ground_truth_text
            estimated_chars = (
                len(body) + total_bytes + (prompt_overhead * 4)
            )
            estimated_tokens = int(estimated_chars / _CHARS_PER_TOKEN_HEURISTIC)
            budget_remaining = runtime_ctx - estimated_tokens - impl_max_tokens
            if budget_remaining < 0:
                findings.append({
                    "kind": "context_budget",
                    "severity": "blocker",
                    "detail": (
                        f"estimated prompt ~{estimated_tokens:,} tokens + "
                        f"impl_max_tokens {impl_max_tokens:,} = "
                        f"{estimated_tokens + impl_max_tokens:,} > "
                        f"runtime_ctx {runtime_ctx:,}. Shrink the work-order or "
                        f"drop large files from research_first."
                    ),
                })

        # ── 3. import_resolution ────────────────────────────────────
        if check_import_resolution:
            owned_paths = set(_normalize_paths(files_in_paths))
            for line, line_no in _extract_python_imports(body):
                # `from tgd.something import X` → check tgd/something.py
                # or tgd/something/__init__.py exists
                m = re.match(r"\s*from\s+([\w.]+)\s+import\s+", line)
                if not m:
                    continue
                module = m.group(1)
                # Skip third-party + stdlib roots — only check repo-local imports.
                if not module.startswith("tgd."):
                    continue
                if _module_resolves(repo_path, module, owned_paths):
                    continue
                findings.append({
                    "kind": "import_resolution",
                    "severity": "blocker",
                    "detail": (
                        f"line {line_no}: `{line.strip()}` imports `{module}` — "
                        f"path does not exist in repo and slice does not create it. "
                        f"Either add the providing slice to depends_on, or fix the import."
                    ),
                })

        # ── verdict ─────────────────────────────────────────────────
        if findings:
            blocker_lines = [f"  - {f['kind']}: {f['detail']}" for f in findings]
            blocker_text = (
                f"BLOCKER: {len(findings)} guardrail finding(s) for slice "
                f"{slice_id}:\n" + "\n".join(blocker_lines)
            )
            logger.warning("[%s] guardrails BLOCKED: %d finding(s)", slice_id, len(findings))
            return {
                "ok": False,
                "blocked": True,
                "blocker": blocker_text,
                "slice_id": slice_id,
                "findings": findings,
                "stats": {
                    "per_file_sizes": per_file_sizes,
                    "total_bytes": total_bytes,
                },
            }

        return {
            "ok": True,
            "slice_id": slice_id,
            "stats": {
                "per_file_sizes": per_file_sizes,
                "total_bytes": total_bytes,
                "files_checked": len(per_file_sizes),
            },
        }


# ── helpers (some lifted from primitive_work_order_picker) ─────────────


def _find_picker_output(inputs: dict[str, Any]) -> dict | None:
    """Inputs from the dispatcher are keyed by upstream node_id. We don't
    know the picker's id at runtime, so scan for a payload with the picker's
    distinctive keys."""
    for value in inputs.values():
        candidate = value
        if hasattr(candidate, "output"):
            candidate = candidate.output  # ExecutionContext-style wrapper
        if not isinstance(candidate, dict):
            continue
        if {"slice_id", "task_md", "repo_path"}.issubset(candidate.keys()):
            return candidate
    # Fallback: maybe inputs IS the picker output directly
    if isinstance(inputs, dict) and {"slice_id", "task_md", "repo_path"}.issubset(inputs.keys()):
        return inputs
    return None


_FILES_IN_BLOCK_RE = re.compile(r"##\s*files_in\s*\n(.*?)(?=\n##\s|\Z)", re.IGNORECASE | re.DOTALL)
_LIST_ITEM_RE = re.compile(r"[-*]\s*`?([^`\n]+?)`?(?:\s+\(.*?\))?\s*$", re.MULTILINE)


def _extract_files_in_paths(body: str) -> list[str]:
    m = _FILES_IN_BLOCK_RE.search(body)
    if not m:
        return []
    paths: list[str] = []
    for line_match in _LIST_ITEM_RE.finditer(m.group(1)):
        token = line_match.group(1).strip()
        if token and not token.startswith("#"):
            paths.append(token)
    return paths


_RESEARCH_BLOCK_RE = re.compile(r"##\s*research_first\s*\n(.*?)(?=\n##\s|\Z)", re.IGNORECASE | re.DOTALL)
_BACKTICK_PATH_RE = re.compile(r"`([^`\n]+?\.\w+)(?::\d+)?`")


def _extract_research_paths(body: str, repo_path: Path) -> list[str]:
    m = _RESEARCH_BLOCK_RE.search(body)
    if not m:
        return []
    paths: list[str] = []
    for found in _BACKTICK_PATH_RE.finditer(m.group(1)):
        rel = found.group(1).split("(", 1)[0].strip()
        # Only keep what looks like a repo-relative path
        if rel.startswith("/") or "://" in rel:
            continue
        full = (repo_path / rel).resolve()
        try:
            full.relative_to(repo_path.resolve())
        except ValueError:
            continue
        if full.exists() or rel.startswith("tgd/"):
            paths.append(rel)
    return paths


_PYTHON_BLOCK_RE = re.compile(r"```python\n(.*?)```", re.DOTALL)
_FROM_IMPORT_RE = re.compile(r"^\s*from\s+[\w.]+\s+import\s+", re.MULTILINE)


def _extract_python_imports(body: str) -> list[tuple[str, int]]:
    """Return (line, source_line_number) for each `from X import Y` in any
    python code block."""
    results: list[tuple[str, int]] = []
    for block in _PYTHON_BLOCK_RE.finditer(body):
        block_start_line = body[: block.start()].count("\n")
        for ln_idx, line in enumerate(block.group(1).splitlines(), start=1):
            if _FROM_IMPORT_RE.match(line):
                results.append((line, block_start_line + ln_idx))
    return results


def _normalize_paths(paths: list[str]) -> list[str]:
    """Strip annotation suffixes like ' (CREATE)' or ' (PATCH)'."""
    out = []
    for p in paths:
        clean = p.split("(", 1)[0].strip().rstrip("/")
        if clean:
            out.append(clean)
    return out


def _module_resolves(repo_path: Path, module: str, owned_paths: set[str]) -> bool:
    """Does `module` (a dotted path like tgd.modules.outlook.models) resolve
    to either an existing file in repo OR a path the slice itself creates?
    """
    parts = module.split(".")
    # Possible files
    candidate_paths = [
        repo_path / Path(*parts).with_suffix(".py"),
        repo_path / Path(*parts) / "__init__.py",
    ]
    for c in candidate_paths:
        if c.exists():
            return True
    # Does the slice create this path?
    expected_rels = {
        "/".join(parts) + ".py",
        "/".join(parts) + "/__init__.py",
    }
    if owned_paths & expected_rels:
        return True
    # Stdlib / third-party? Try import (cheap-ish for already-loaded modules)
    if module.split(".", 1)[0] in sys.builtin_module_names:
        return True
    return False
