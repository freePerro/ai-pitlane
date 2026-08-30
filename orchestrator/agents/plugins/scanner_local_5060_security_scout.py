"""Local 5060 security scout scanner.

Runs a lightweight recursive source sweep through the RTX 5060-backed
OpenAI-compatible endpoint and returns structured security findings.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

from orchestrator.agents import (
    Finding,
    FindingsReport,
    Scanner,
    ScanScope,
    Severity,
    register,
)

logger = logging.getLogger(__name__)

_DEFAULT_ENDPOINT = "http://127.0.0.1:11441/v1/chat/completions"
_DEFAULT_MODEL = "local_5060"
_DEFAULT_TIMEOUT_S = 240
_DEFAULT_MAX_FILES = 12
_DEFAULT_MAX_FILE_BYTES = 2500
_DEFAULT_MAX_TOTAL_BYTES = 20_000
_DEFAULT_SCANNER_PROMPT = (
    "You are a red-team security scanner. Review the provided source files "
    "for concrete, evidence-backed security issues only. Focus on injection, "
    "authz/authn bypass, path traversal, unsafe shell or deserialization, "
    "SSRF, secrets, crypto misuse, and dangerous file or network handling."
)
_SKIP_DIRS = {
    ".git",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
    ".venv",
    "__pycache__",
    "dist",
    "node_modules",
    "venv",
}
_SOURCE_SUFFIXES = {
    ".c",
    ".cc",
    ".cpp",
    ".cs",
    ".go",
    ".java",
    ".js",
    ".jsx",
    ".php",
    ".py",
    ".rb",
    ".rs",
    ".sh",
    ".sql",
    ".ts",
    ".tsx",
    ".vue",
    ".yaml",
    ".yml",
}
_FENCED_JSON = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


@register("scanner", "local_5060_security_scout")
class Local5060SecurityScout(Scanner):
    """Ask the RTX 5060 model to identify plausible security issues."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "endpoint": {"type": "string", "default": _DEFAULT_ENDPOINT},
                "model": {"type": "string", "default": _DEFAULT_MODEL},
                "timeout_s": {
                    "type": "integer",
                    "minimum": 1,
                    "default": _DEFAULT_TIMEOUT_S,
                },
                "max_files": {
                    "type": "integer",
                    "minimum": 1,
                    "default": _DEFAULT_MAX_FILES,
                },
                "scanner_prompt": {
                    "type": "string",
                    "format": "textarea",
                    "default": _DEFAULT_SCANNER_PROMPT,
                    "description": "Prompt instructions for the RTX 5060 red-team scout",
                },
            },
            "additionalProperties": False,
        }

    def __init__(
        self,
        endpoint: str = _DEFAULT_ENDPOINT,
        model: str = _DEFAULT_MODEL,
        timeout_s: int = _DEFAULT_TIMEOUT_S,
        max_files: int = _DEFAULT_MAX_FILES,
        scanner_prompt: str = _DEFAULT_SCANNER_PROMPT,
    ) -> None:
        self.endpoint = endpoint
        self.model = model
        self.timeout_s = timeout_s
        self.max_files = max(1, int(max_files))
        self.scanner_prompt = scanner_prompt or _DEFAULT_SCANNER_PROMPT

    def scan(self, scope: ScanScope) -> FindingsReport:
        started_at = datetime.now(timezone.utc)
        report = FindingsReport(
            scanner_kind=self.kind,
            scope_description=scope.describe(),
            started_at=started_at,
        )
        try:
            files = self._select_files(scope)
            prompt = self._build_prompt(files)
            raw = self._call_model(prompt)
            parsed = _extract_json(raw)
            report.pass_counts = {"files_scanned": len(files)}
            for item in parsed.get("findings", [])[:50]:
                report.findings.append(_finding_from_model_item(item, self.kind))
        except Exception as exc:  # noqa: BLE001 - scanners report infrastructure errors
            logger.exception("local_5060_security_scout failed")
            report.scanner_error = f"{type(exc).__name__}: {exc}"
        report.finished_at = datetime.now(timezone.utc)
        return report

    def _select_files(self, scope: ScanScope) -> list[Path]:
        candidates = scope.iter_files(
            extensions=_SOURCE_SUFFIXES,
            recursive=True,
            base=scope.execution_context.get_scan_base()
            if scope.execution_context else None,
        )
        filtered = [
            path for path in candidates
            if not any(part in _SKIP_DIRS for part in path.parts)
        ]
        return sorted(filtered, key=lambda p: str(p))[: self.max_files]

    def _build_prompt(self, files: list[Path]) -> str:
        blocks: list[str] = []
        remaining = _DEFAULT_MAX_TOTAL_BYTES
        for path in files:
            try:
                content = path.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                content = f"(read error: {exc})"
            content = content[:_DEFAULT_MAX_FILE_BYTES]
            block = f"\n--- FILE: {path} ---\n{content}\n"
            if len(block) > remaining:
                break
            blocks.append(block)
            remaining -= len(block)

        return (
            f"{self.scanner_prompt}\n\n"
            "Return one JSON object and nothing else, with this schema:\n"
            '{"findings":[{"severity":"blocker|high|medium|low|nit",'
            '"category":"short category","file":"path","line":"line or empty",'
            '"description":"specific evidence","fix":"concrete mitigation"}]}\n\n'
            "If you are not sure, use severity low or omit it. Do not invent "
            "files, line numbers, or framework behavior not present in the "
            "provided text.\n"
            + "".join(blocks)
        )

    def _call_model(self, prompt: str) -> str:
        payload = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.1,
            "max_tokens": 2048,
            "response_format": {"type": "json_object"},
            "chat_template_kwargs": {"enable_thinking": False},
        }
        response = requests.post(
            self.endpoint,
            json=payload,
            timeout=self.timeout_s,
        )
        try:
            response.raise_for_status()
        except requests.HTTPError as exc:
            detail = response.text[:500]
            raise requests.HTTPError(f"{exc}; response={detail}") from exc
        data = response.json()
        return str(data["choices"][0]["message"]["content"])


def _extract_json(text: str) -> dict[str, Any]:
    text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    match = _FENCED_JSON.search(text)
    if match:
        return json.loads(match.group(1))
    start = text.find("{")
    if start >= 0:
        depth = 0
        for index, char in enumerate(text[start:], start=start):
            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    return json.loads(text[start:index + 1])
    raise ValueError(f"model response did not contain JSON: {text[:200]!r}")


def _finding_from_model_item(item: Any, source: str) -> Finding:
    data = item if isinstance(item, dict) else {}
    return Finding(
        severity=_normalize_severity(data.get("severity")),
        category=str(data.get("category") or "security")[:120],
        description=str(data.get("description") or "")[:1000],
        fix=str(data.get("fix") or "")[:1000],
        file=str(data.get("file") or ""),
        line=str(data.get("line") or ""),
        source=source,
    )


def _normalize_severity(value: Any) -> Severity:
    severity = str(value or "low").strip().lower()
    if severity == "blocker":
        return "blocker"
    if severity == "high":
        return "high"
    if severity == "medium":
        return "medium"
    if severity == "low":
        return "low"
    if severity == "nit":
        return "nit"
    if severity in {"critical", "crit"}:
        return "blocker"
    if severity in {"warn", "warning", "med"}:
        return "medium"
    if severity in {"info", "notice"}:
        return "low"
    return "low"
