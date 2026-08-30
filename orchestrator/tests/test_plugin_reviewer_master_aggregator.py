"""Tests for the master_aggregator reviewer plugin."""
from __future__ import annotations

from pathlib import Path
from typing import Literal

from orchestrator.agents import Finding, FindingsReport, resolve
from orchestrator.agents.plugins import reviewer_master_aggregator  # noqa: F401

Severity = Literal["blocker", "high", "medium", "low", "nit"]


def _report(*severities: Severity) -> FindingsReport:
    return FindingsReport(
        findings=[
            Finding(severity=s, category="x", description="d")
            for s in severities
        ],
        scanner_kind="test",
        scope_description="scope",
    )


def test_master_aggregator_resolves():
    plugin = resolve("reviewer", "master_aggregator")
    assert plugin.kind == "master_aggregator"


def test_master_aggregator_blocks_on_blocker():
    plugin = resolve("reviewer", "master_aggregator")
    verdict = plugin.review("HEAD", Path("/dev/null"), [_report("blocker")])
    assert verdict.verdict == "blocked"


def test_master_aggregator_redo_on_high_medium():
    plugin = resolve("reviewer", "master_aggregator")
    verdict = plugin.review("HEAD", Path("/dev/null"), [_report("high")])
    assert verdict.verdict == "redo"


def test_master_aggregator_accept_when_clean():
    plugin = resolve("reviewer", "master_aggregator")
    verdict = plugin.review("HEAD", Path("/dev/null"), [_report()])
    assert verdict.verdict == "accept"
