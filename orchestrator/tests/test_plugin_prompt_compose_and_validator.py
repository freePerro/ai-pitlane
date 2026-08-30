"""Deterministic tests for prompt_compose (sender) + response_validator
(catcher). Pair around manifest_only protocol.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from orchestrator import protocols as proto_mod
from orchestrator.agents.plugins.primitive_prompt_compose import (
    PromptComposePrimitive,
)
from orchestrator.agents.plugins.primitive_response_validator import (
    ResponseValidatorPrimitive,
)


def _wo_with_block(p: Path) -> Path:
    p.write_text(
        "---\nslice_id: test\n---\n\n"
        "# Test\n\n"
        "<!-- BEGIN smart_grep context_window -->\n"
        "## Ground truth — context_window\n"
        "### `/x.py` lines 1-2 — {\"name\": \"foo\"}\n"
        "```python\n   1: def foo(): pass\n```\n"
        "<!-- END smart_grep context_window -->\n\n"
        "## Worker status updates\n"
    )
    return p


def _wo_without_block(p: Path) -> Path:
    p.write_text("---\nslice_id: test\n---\n\n# No block here\n")
    return p


def _audit(p: Path, body: str) -> Path:
    p.write_text(
        "---\ntask_id: test\ncommit_subject: feat: ...\n---\n\n" + body
    )
    return p


# ── prompt_compose (sender) ─────────────────────────────────────────────


def test_compose_activates_protocol_when_block_present(tmp_path: Path) -> None:
    wo = _wo_with_block(tmp_path / "wo.md")
    plugin = PromptComposePrimitive(
        protocol_id="manifest_only",
        task_md_path=str(wo),
    )
    out = plugin.run(inputs={}, execution_context=None, config={})
    assert "PROTOCOL: manifest_only" in out
    assert "## Manifest" in out
    assert "copy: <helper_name>" in out
    # FORMAT block shows ONLY the Manifest example — Manifest must
    # appear before any rules-text discussion of legacy shapes, and
    # there must be NO fenced "```python" example block (which would
    # imply a full-content directive).
    format_idx = out.index("FORMAT:")
    manifest_idx = out.index("## Manifest", format_idx)
    assert manifest_idx > format_idx
    assert "```python" not in out  # no Create/Replace example bodies


def test_compose_uses_default_when_block_absent(tmp_path: Path) -> None:
    wo = _wo_without_block(tmp_path / "wo.md")
    plugin = PromptComposePrimitive(
        protocol_id="manifest_only",
        task_md_path=str(wo),
        default_prompt="just be helpful",
    )
    out = plugin.run(inputs={}, execution_context=None, config={})
    assert out == "just be helpful"
    assert "## Manifest" not in out


def test_compose_rejects_unknown_protocol() -> None:
    with pytest.raises(ValueError, match="unknown protocol_id"):
        PromptComposePrimitive(protocol_id="does_not_exist")


def test_compose_rejects_empty_protocol_id() -> None:
    with pytest.raises(ValueError, match="non-empty"):
        PromptComposePrimitive(protocol_id="")


# ── response_validator (catcher) ────────────────────────────────────────


def test_validator_accepts_valid_manifest(tmp_path: Path) -> None:
    wo = _wo_with_block(tmp_path / "wo.md")
    audit_dir = tmp_path / "audit"
    audit_dir.mkdir()
    _audit(
        audit_dir / "test.md",
        "## Manifest\ncopy: foo → out/_helpers.py\n",
    )
    plugin = ResponseValidatorPrimitive(
        protocol_id="manifest_only",
        audit_dir=str(audit_dir),
        slice_id="test",
        task_md_path=str(wo),
    )
    result = plugin.run(inputs={}, execution_context=None, config={})
    assert result["verdict"] == "accept"
    assert result["valid"] is True
    assert result["applied"] is True
    assert result["errors"] == []


def test_validator_blocks_when_manifest_missing(tmp_path: Path) -> None:
    wo = _wo_with_block(tmp_path / "wo.md")
    audit_dir = tmp_path / "audit"
    audit_dir.mkdir()
    _audit(
        audit_dir / "test.md",
        "## Create: out/_helpers.py\n```python\ndef foo(): pass\n```\n",
    )
    plugin = ResponseValidatorPrimitive(
        protocol_id="manifest_only",
        audit_dir=str(audit_dir),
        slice_id="test",
        task_md_path=str(wo),
    )
    result = plugin.run(inputs={}, execution_context=None, config={})
    assert result["verdict"] == "blocked"
    assert result["valid"] is False
    assert any("missing required pattern" in e for e in result["errors"])


def test_validator_blocks_on_forbidden_replace(tmp_path: Path) -> None:
    wo = _wo_with_block(tmp_path / "wo.md")
    audit_dir = tmp_path / "audit"
    audit_dir.mkdir()
    _audit(
        audit_dir / "test.md",
        "## Manifest\ncopy: foo → out/_helpers.py\n\n"
        "## Replace: existing.py\n```python\nbody\n```\n",
    )
    plugin = ResponseValidatorPrimitive(
        protocol_id="manifest_only",
        audit_dir=str(audit_dir),
        slice_id="test",
        task_md_path=str(wo),
    )
    result = plugin.run(inputs={}, execution_context=None, config={})
    assert result["verdict"] == "blocked"
    assert any("forbidden pattern" in e for e in result["errors"])


def test_validator_passes_through_when_protocol_does_not_apply(tmp_path: Path) -> None:
    wo = _wo_without_block(tmp_path / "wo.md")
    audit_dir = tmp_path / "audit"
    audit_dir.mkdir()
    # No audit file at all — validator should NOT block, because
    # the protocol doesn't apply to this WO.
    plugin = ResponseValidatorPrimitive(
        protocol_id="manifest_only",
        audit_dir=str(audit_dir),
        slice_id="test",
        task_md_path=str(wo),
    )
    result = plugin.run(inputs={}, execution_context=None, config={})
    assert result["verdict"] == "accept"
    assert result["applied"] is False


def test_validator_blocks_when_audit_missing_but_protocol_applies(tmp_path: Path) -> None:
    wo = _wo_with_block(tmp_path / "wo.md")
    audit_dir = tmp_path / "audit"
    audit_dir.mkdir()
    plugin = ResponseValidatorPrimitive(
        protocol_id="manifest_only",
        audit_dir=str(audit_dir),
        slice_id="test",
        task_md_path=str(wo),
    )
    result = plugin.run(inputs={}, execution_context=None, config={})
    assert result["verdict"] == "blocked"
    assert "audit tape not found" in result["reason"]


def test_validator_blocks_when_no_copy_lines(tmp_path: Path) -> None:
    """Manifest heading present but no copy: lines under it."""
    wo = _wo_with_block(tmp_path / "wo.md")
    audit_dir = tmp_path / "audit"
    audit_dir.mkdir()
    _audit(audit_dir / "test.md", "## Manifest\n(empty)\n")
    plugin = ResponseValidatorPrimitive(
        protocol_id="manifest_only",
        audit_dir=str(audit_dir),
        slice_id="test",
        task_md_path=str(wo),
    )
    result = plugin.run(inputs={}, execution_context=None, config={})
    assert result["verdict"] == "blocked"
    assert any("copy:" in e for e in result["errors"])


# ── protocol module sanity ──────────────────────────────────────────────


def test_protocol_applies_helper(tmp_path: Path) -> None:
    wo_with = _wo_with_block(tmp_path / "a.md").read_text()
    wo_without = _wo_without_block(tmp_path / "b.md").read_text()
    assert proto_mod.applies("manifest_only", wo_with) is True
    assert proto_mod.applies("manifest_only", wo_without) is False
    assert proto_mod.applies("does_not_exist", wo_with) is False
