"""Smart-grep scanner — semantic input filter for big projects.

Uses the local 5060 vLLM endpoint as a "find by meaning" gate over .py
files. The 5060 reasons-out-loud; we lean into that by parsing JSONL
(one finding per line) and ignoring prose. Bash analog:
``cat file.py | grep '^{' | jq`` instead of forcing a single top-level
JSON object.

Per the design spec (memory: design_smart_grep.md), this is the input
filter that lets a small-context LLM see only relevant lines instead of
whole files. After this lands, downstream implementers' ``files_in``
lists carry ``(file, line_range)`` tuples, shrinking task bodies ~10x.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

from orchestrator.agents import (
    Finding,
    FindingsReport,
    Scanner,
    ScanScope,
    register,
)

logger = logging.getLogger(__name__)

_DEFAULT_VLLM_URL = "http://127.0.0.1:11441/v1/chat/completions"
_DEFAULT_MODEL = "local_5060"
_DEFAULT_TIMEOUT_S = 120
_DEFAULT_MAX_TOKENS = 4000
_DEFAULT_TEMPERATURE = 0.0
_DEFAULT_MAX_FINDINGS_PER_FILE = 20
# The 5060's llama.cpp server runs with n_ctx=8192 even though n_ctx_train
# is 131072. Empirically, ~22KB of user message ≈ 8K tokens. Stay well
# under that ceiling; system prompt + query + "File: " preamble eat ~1KB.
_SINGLE_SHOT_BUDGET_CHARS = 18_000
_CHUNK_BUDGET_CHARS = 18_000

_DEFAULT_SYSTEM_PROMPT = (
    "You are a code search specialist. Read the input file and find every "
    "line range matching the user's query. Output ONE JSON object with this "
    'exact shape: {"findings": [{"file": "<path>", "line_start": N, '
    '"line_end": N, "reason": "<one short sentence>"}, ...]}. '
    "If nothing matches, output {\"findings\": []}. "
    "Do not add prose, preamble, or commentary outside the JSON."
)


@dataclass
class _Chunk:
    path: Path
    line_offset: int  # 1-based starting line of this chunk in the source file
    body: str  # numbered text passed to the model
    total_lines: int  # total lines in the source file


@register("scanner", "smart_grep")
class SmartGrepScanner(Scanner):
    """LLM-driven find-by-meaning over .py files."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Natural-language description of what to find.",
                },
                "vllm_url": {"type": "string", "default": _DEFAULT_VLLM_URL},
                "model": {"type": "string", "default": _DEFAULT_MODEL},
                "timeout_s": {"type": "integer", "default": _DEFAULT_TIMEOUT_S},
                "max_tokens": {"type": "integer", "default": _DEFAULT_MAX_TOKENS},
                "temperature": {"type": "number", "default": _DEFAULT_TEMPERATURE},
                "system_prompt": {
                    "type": "string",
                    "description": "Override default system prompt.",
                },
                "max_findings_per_file": {
                    "type": "integer",
                    "default": _DEFAULT_MAX_FINDINGS_PER_FILE,
                },
            },
            "required": ["query"],
            "additionalProperties": False,
        }

    def __init__(
        self,
        query: str,
        vllm_url: str = _DEFAULT_VLLM_URL,
        model: str = _DEFAULT_MODEL,
        timeout_s: int = _DEFAULT_TIMEOUT_S,
        max_tokens: int = _DEFAULT_MAX_TOKENS,
        temperature: float = _DEFAULT_TEMPERATURE,
        system_prompt: str | None = None,
        max_findings_per_file: int = _DEFAULT_MAX_FINDINGS_PER_FILE,
    ) -> None:
        if not query or not query.strip():
            raise ValueError("smart_grep requires a non-empty query")
        self.query = query.strip()
        self.vllm_url = vllm_url
        self.model = model
        self.timeout_s = int(timeout_s)
        self.max_tokens = int(max_tokens)
        self.temperature = float(temperature)
        self.system_prompt = system_prompt or _DEFAULT_SYSTEM_PROMPT
        self.max_findings_per_file = max(1, int(max_findings_per_file))

    def scan(self, scope: ScanScope) -> FindingsReport:
        started_at = datetime.now(timezone.utc)
        report = FindingsReport(
            scanner_kind=self.kind or "smart_grep",
            scope_description=self.query,
            started_at=started_at,
        )
        try:
            files = scope.iter_files(extensions={".py"}, recursive=True)
            scanned_keys = {self._path_key(p) for p in files}
            for path in files:
                per_file: list[Finding] = []
                for chunk in self._chunks_for(path):
                    raw = self._call_model(chunk)
                    for item in _parse_jsonl(raw):
                        finding = self._validate(item, chunk, scanned_keys)
                        if finding is not None:
                            per_file.append(finding)
                per_file.sort(key=lambda f: _line_start(f.line))
                report.findings.extend(per_file[: self.max_findings_per_file])
            report.pass_counts = {"files_scanned": len(files)}
        except Exception as exc:  # noqa: BLE001 — scanners report infra errors
            logger.exception("smart_grep scan failed")
            report.scanner_error = f"{type(exc).__name__}: {exc}"
        report.finished_at = datetime.now(timezone.utc)
        return report

    def _chunks_for(self, path: Path) -> list[_Chunk]:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            logger.warning("smart_grep could not read %s: %s", path, exc)
            return []
        lines = text.splitlines()
        total = len(lines)
        if not lines:
            return []
        numbered = [f"{i + 1:4d}: {line}" for i, line in enumerate(lines)]
        full_body = "\n".join(numbered)
        if len(full_body) <= _SINGLE_SHOT_BUDGET_CHARS:
            return [_Chunk(path=path, line_offset=1, body=full_body, total_lines=total)]
        # Char-budget chunking: pack as many whole lines as fit within
        # _CHUNK_BUDGET_CHARS without splitting a line. Density-aware so
        # one dense slice never blows the model's context window.
        chunks: list[_Chunk] = []
        cur: list[str] = []
        cur_chars = 0
        cur_start = 1  # 1-based line of first line in current chunk
        for i, line in enumerate(numbered, start=1):
            projected = cur_chars + len(line) + (1 if cur else 0)
            if cur and projected > _CHUNK_BUDGET_CHARS:
                chunks.append(
                    _Chunk(
                        path=path,
                        line_offset=cur_start,
                        body="\n".join(cur),
                        total_lines=total,
                    )
                )
                cur = []
                cur_chars = 0
                cur_start = i
            cur.append(line)
            cur_chars += len(line) + (1 if len(cur) > 1 else 0)
        if cur:
            chunks.append(
                _Chunk(
                    path=path,
                    line_offset=cur_start,
                    body="\n".join(cur),
                    total_lines=total,
                )
            )
        return chunks

    def _call_model(self, chunk: _Chunk) -> str:
        user_msg = (
            f"Query: {self.query}\n\n"
            f"File: {chunk.path}\n\n"
            f"{chunk.body}"
        )
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": self.system_prompt},
                {"role": "user", "content": user_msg},
            ],
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "response_format": {"type": "json_object"},
            "chat_template_kwargs": {"enable_thinking": False},
        }
        response = requests.post(self.vllm_url, json=payload, timeout=self.timeout_s)
        response.raise_for_status()
        data = response.json()
        return str(data["choices"][0]["message"]["content"])

    def _validate(
        self,
        item: dict[str, Any],
        chunk: _Chunk,
        scanned_keys: set[str],
    ) -> Finding | None:
        file_str = str(item.get("file") or "").strip()
        if not file_str:
            logger.warning("smart_grep dropped finding with empty file: %r", item)
            return None
        if (
            file_str != str(chunk.path)
            and self._path_key(Path(file_str)) not in scanned_keys
        ):
            logger.warning(
                "smart_grep dropped finding for unscanned file %r", file_str
            )
            return None
        try:
            line_start = int(item["line_start"])
            line_end = int(item["line_end"])
        except (KeyError, TypeError, ValueError):
            logger.warning("smart_grep dropped finding with bad line range: %r", item)
            return None
        if line_start < 1 or line_end < line_start or line_end > chunk.total_lines:
            logger.warning(
                "smart_grep dropped out-of-range finding %d-%d (file has %d lines): %r",
                line_start,
                line_end,
                chunk.total_lines,
                item,
            )
            return None
        reason = str(item.get("reason") or "").strip()[:500]
        line_label = (
            f"{line_start}-{line_end}" if line_end != line_start else str(line_start)
        )
        return Finding(
            severity="low",
            category="smart_grep",
            description=reason or self.query,
            fix="",
            file=str(chunk.path),
            line=line_label,
            source=self.kind or "smart_grep",
        )

    @staticmethod
    def _path_key(path: Path) -> str:
        try:
            return str(path.resolve())
        except OSError:
            return str(path)


def _parse_jsonl(text: str) -> list[dict[str, Any]]:
    """Extract finding-shaped dicts from the model's response.

    Preferred shape (with response_format=json_object): a single JSON
    object ``{"findings": [...]}``. Fallback: scan line-by-line for
    JSON objects (tolerates prose preambles when thinking-mode leaks)."""
    text = text.strip()
    # Preferred: single-object form.
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            findings = obj.get("findings")
            if isinstance(findings, list):
                return [f for f in findings if isinstance(f, dict)]
            # The model may have emitted a single finding directly.
            if "file" in obj and "line_start" in obj:
                return [obj]
    except json.JSONDecodeError:
        pass
    # Fallback: line-by-line JSONL.
    out: list[dict[str, Any]] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line.startswith("{"):
            continue
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError:
            logger.debug("smart_grep skipped non-JSON line: %r", line[:120])
            continue
        if isinstance(parsed, dict):
            if "findings" in parsed and isinstance(parsed["findings"], list):
                out.extend(f for f in parsed["findings"] if isinstance(f, dict))
            elif "file" in parsed:
                out.append(parsed)
    return out


def _line_start(line_label: str) -> int:
    try:
        return int(line_label.split("-", 1)[0])
    except (ValueError, AttributeError):
        return 0
