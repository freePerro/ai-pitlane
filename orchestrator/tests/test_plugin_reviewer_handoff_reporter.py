"""Tests for the handoff_reporter reviewer plugin."""
from __future__ import annotations

from pathlib import Path
from typing import Literal

from orchestrator.agents import Finding, FindingsReport, resolve
from orchestrator.agents.plugins import reviewer_handoff_reporter  # noqa: F401

Severity = Literal["blocker", "high", "medium", "low", "nit"]


def _report(*severities: Severity, scanner_error: str | None = None) -> FindingsReport:
    return FindingsReport(
        findings=[
            Finding(
                severity=severity,
                category="cat",
                description=f"desc-{severity}",
                file="a.py",
                line="10",
            )
            for severity in severities
        ],
        scanner_kind="test_scanner",
        scope_description="scope",
        scanner_error=scanner_error,
    )


def test_handoff_reporter_resolves():
    plugin = resolve("reviewer", "handoff_reporter")
    assert plugin.kind == "handoff_reporter"


def test_handoff_reporter_blocks_on_blocker_and_emits_body():
    plugin = resolve("reviewer", "handoff_reporter")
    verdict = plugin.review(
        "HEAD123",
        Path("/tmp/task.md"),
        [_report("blocker", scanner_error="timeout")],
    )
    assert verdict.verdict == "blocked"
    assert "# Handoff Summary" in verdict.q_block_body
    assert "Scanner Errors" in verdict.q_block_body
    assert "timeout" in verdict.q_block_body


def test_handoff_reporter_redo_on_high_when_no_blocker():
    plugin = resolve("reviewer", "handoff_reporter")
    verdict = plugin.review("HEAD", Path("/tmp/task.md"), [_report("high")])
    assert verdict.verdict == "redo"


def test_handoff_reporter_accept_when_clean():
    plugin = resolve("reviewer", "handoff_reporter")
    verdict = plugin.review("HEAD", Path("/tmp/task.md"), [_report()])
    assert verdict.verdict == "accept"
    assert "- none" in verdict.q_block_body
