"""Tests for error_summary aggregation + response_validator retry path."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from orchestrator.agents.plugins.primitive_error_summary import (
    ErrorSummaryPrimitive,
)
from orchestrator.agents.plugins import primitive_response_validator
from orchestrator.agents.plugins.primitive_response_validator import (
    ResponseValidatorPrimitive,
)


@dataclass
class _Wrap:
    output: object


def _wo_with_block(p: Path) -> Path:
    p.write_text(
        "---\nslice_id: t\n---\n\n"
        "<!-- BEGIN smart_grep context_window -->\n"
        "## Ground truth — context_window\n"
        "### `/x.py` lines 1-1 — {\"name\": \"foo\"}\n"
        "```python\n   1: def foo(): pass\n```\n"
        "<!-- END smart_grep context_window -->\n\n"
        "## Worker status updates\n"
    )
    return p


# ── error_summary ───────────────────────────────────────────────────────


def test_summary_classifies_mixed_inputs(tmp_path: Path) -> None:
    inputs = {
        "scan_helpers": _Wrap(output={"findings": [{}, {}, {}], "ok": True}),
        "impl_3090": _Wrap(output={"success": True, "files_touched": ["/x"]}),
        "validator_3090": _Wrap(output={
            "verdict": "blocked",
            "reason": "protocol manifest_only violated: missing required pattern",
            "errors": ["missing required pattern"],
        }),
        "apply_manifest_3090": _Wrap(output={
            "success": True,
            "ok": True,
            "skipped_reason": "no manifest in audit tape",
        }),
    }
    plugin = ErrorSummaryPrimitive(
        output_path=str(tmp_path / "summary.md"),
        title="Test summary",
    )
    result = plugin.run(inputs=inputs, execution_context=None, config={})
    assert result["ok"] is True
    assert result["successes"] == 2  # scan_helpers, impl_3090
    assert result["failures"] == 1   # validator_3090
    assert result["skipped"] == 1    # apply_manifest_3090

    text = (tmp_path / "summary.md").read_text()
    assert "# Test summary" in text
    assert "## Failures" in text
    assert "validator_3090" in text
    assert "missing required pattern" in text


def test_summary_detects_cascade(tmp_path: Path) -> None:
    """A downstream failure that mentions an upstream node id is marked
    as a cascade, not a root cause."""
    inputs = {
        "impl_5060": _Wrap(output={
            "success": False,
            "error": "ConnectionError 400",
        }),
        "validator_5060": _Wrap(output={
            "verdict": "blocked",
            "reason": "audit tape not found for slice impl_5060",
            "errors": ["missing audit"],
        }),
        "apply_manifest_5060": _Wrap(output={
            "success": False,
            "error": "audit tape not found",
            "ok": False,
        }),
    }
    plugin = ErrorSummaryPrimitive(output_path=str(tmp_path / "s.md"))
    result = plugin.run(inputs=inputs, execution_context=None, config={})
    # All three failed, but validator_5060 should be marked cascade-of impl_5060.
    assert result["failures"] == 3
    # Root cause should be impl_5060 (it's the only failure NOT mentioning another node id).
    assert "impl_5060" in result["root_causes"]
    assert result["cascade_count"] >= 1
    text = (tmp_path / "s.md").read_text()
    assert "(cascade of `impl_5060`)" in text


def test_summary_all_pass(tmp_path: Path) -> None:
    inputs = {
        "scan": _Wrap(output={"findings": [{}], "ok": True}),
        "impl": _Wrap(output={"success": True, "files_touched": ["/a", "/b"]}),
    }
    plugin = ErrorSummaryPrimitive(output_path=str(tmp_path / "s.md"))
    result = plugin.run(inputs=inputs, execution_context=None, config={})
    assert result["failures"] == 0
    text = (tmp_path / "s.md").read_text()
    assert "all checks passed" in text


def test_summary_handles_string_outputs(tmp_path: Path) -> None:
    """prompt_template / prompt_compose return strings, not dicts."""
    inputs = {
        "prompt_3090": _Wrap(output="You are an implementer..."),
    }
    plugin = ErrorSummaryPrimitive(output_path=str(tmp_path / "s.md"))
    result = plugin.run(inputs=inputs, execution_context=None, config={})
    assert result["successes"] == 1


# ── response_validator retry path ───────────────────────────────────────


class _FakeVLLMResponse:
    def __init__(self, content: str) -> None:
        self._content = content

    def raise_for_status(self) -> None:
        return

    def json(self) -> dict[str, Any]:
        return {"choices": [{"message": {"content": self._content}}]}


def _audit(p: Path, body: str) -> Path:
    p.write_text(
        "---\ntask_id: t\ncommit_subject: feat: ...\n---\n\n" + body
    )
    return p


def test_retry_flips_invalid_to_valid(tmp_path: Path) -> None:
    """On first read the audit lacks Manifest. The retry call returns a
    valid Manifest. The validator should overwrite the audit and accept."""
    audit_dir = tmp_path / "audit"
    audit_dir.mkdir()
    wo = _wo_with_block(tmp_path / "wo.md")
    audit_path = _audit(audit_dir / "t.md", "## Create: x.py\n```python\nbody\n```\n")

    valid_manifest_response = (
        "---\ntask_id: t\ncommit_subject: feat: ...\n---\n\n"
        "## Manifest\ncopy: foo → out/_helpers.py\n"
    )

    def fake_post(url, json, timeout):  # noqa
        return _FakeVLLMResponse(valid_manifest_response)

    plugin = ResponseValidatorPrimitive(
        protocol_id="manifest_only",
        audit_dir=str(audit_dir),
        slice_id="t",
        task_md_path=str(wo),
        max_retries=1,
        vllm_url="http://x/v1/chat/completions",
        model="local",
        retry_system_prompt="PROTOCOL: manifest_only ...",
    )
    with patch.object(primitive_response_validator.requests, "post", fake_post):
        result = plugin.run(inputs={}, execution_context=None, config={})

    assert result["verdict"] == "accept"
    assert result["valid"] is True
    assert result["retries_used"] == 1
    # Audit was overwritten with the valid response.
    assert "## Manifest" in audit_path.read_text()
    # Pre-retry copy preserved for forensics.
    pre_retry = audit_dir / "t.pre_retry_1.md"
    assert pre_retry.exists()
    assert "## Create" in pre_retry.read_text()


def test_retry_exhausted_blocks(tmp_path: Path) -> None:
    """If the retry response is also invalid, the validator should block
    after the budget is spent."""
    audit_dir = tmp_path / "audit"
    audit_dir.mkdir()
    wo = _wo_with_block(tmp_path / "wo.md")
    _audit(audit_dir / "t.md", "## Create: x.py\n```python\nb\n```\n")

    # Retry response is ALSO invalid (no Manifest).
    invalid_response = (
        "---\ntask_id: t\ncommit_subject: feat: ...\n---\n\n"
        "## Replace: y.py\n```python\nbody\n```\n"
    )

    def fake_post(url, json, timeout):  # noqa
        return _FakeVLLMResponse(invalid_response)

    plugin = ResponseValidatorPrimitive(
        protocol_id="manifest_only",
        audit_dir=str(audit_dir),
        slice_id="t",
        task_md_path=str(wo),
        max_retries=1,
        vllm_url="http://x/v1/chat/completions",
        model="local",
    )
    with patch.object(primitive_response_validator.requests, "post", fake_post):
        result = plugin.run(inputs={}, execution_context=None, config={})

    assert result["verdict"] == "blocked"
    assert result["retries_used"] == 1
    assert "after 1 retry" in result["reason"]


def test_retry_disabled_blocks_immediately(tmp_path: Path) -> None:
    """max_retries=0: blocks on first invalid audit without calling vLLM."""
    audit_dir = tmp_path / "audit"
    audit_dir.mkdir()
    wo = _wo_with_block(tmp_path / "wo.md")
    _audit(audit_dir / "t.md", "## Create: x.py\n```python\nb\n```\n")

    plugin = ResponseValidatorPrimitive(
        protocol_id="manifest_only",
        audit_dir=str(audit_dir),
        slice_id="t",
        task_md_path=str(wo),
        max_retries=0,
    )
    # Patch to detect any unexpected post call.
    call_count = {"n": 0}

    def fake_post(url, json, timeout):  # noqa
        call_count["n"] += 1
        return _FakeVLLMResponse("")

    with patch.object(primitive_response_validator.requests, "post", fake_post):
        result = plugin.run(inputs={}, execution_context=None, config={})

    assert result["verdict"] == "blocked"
    assert result.get("retries_used", 0) == 0
    assert call_count["n"] == 0  # never called vLLM


def test_retry_requires_vllm_url() -> None:
    """Constructor should refuse max_retries>0 without vllm_url."""
    with pytest.raises(ValueError, match="vllm_url required"):
        ResponseValidatorPrimitive(
            protocol_id="manifest_only",
            max_retries=1,
        )
