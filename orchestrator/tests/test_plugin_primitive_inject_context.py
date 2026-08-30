"""Deterministic tests for primitive_inject_context.

The primitive is fully synchronous, no LLM, no network. Tests cover:
  - Inserts a context block into a clean work-order before the
    "## Worker status updates" heading.
  - Replaces an existing context block instead of stacking duplicates.
  - Slices the source file by exact line range.
  - Multiple findings render in order, each with their own snippet.
  - No findings → no block written (and any existing block is removed).
  - Missing/unreadable source file → the finding is dropped, others survive.
  - Out-of-range line numbers in a finding → that finding is dropped.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import pytest

from orchestrator.agents.plugins.primitive_inject_context import (
    InjectContextPrimitive,
    _BLOCK_BEGIN,
    _BLOCK_END,
)


@dataclass
class _FakeFinding:
    file: str
    line: str
    description: str = ""
    severity: str = "low"
    category: str = "smart_grep"
    fix: str = ""
    source: str = "smart_grep"


@dataclass
class _FakeReport:
    findings: list[_FakeFinding] = field(default_factory=list)
    scanner_kind: str = "smart_grep"


@dataclass
class _FakeNodeOutput:
    """Mimics how graph_runtime wraps an upstream node's return value."""
    output: object


def _wo(tmp_path: Path, body: str = "") -> Path:
    p = tmp_path / "wo.md"
    default = (
        "---\n"
        "slice_id: test\n"
        "status: pending\n"
        "---\n\n"
        "# Test\n\nGoal here.\n\n"
        "## Worker status updates\n\n"
        "(none yet)\n"
    )
    p.write_text(body or default)
    return p


def _src(tmp_path: Path, name: str, lines: list[str]) -> Path:
    p = tmp_path / name
    p.write_text("\n".join(lines) + "\n")
    return p


def test_inserts_block_before_worker_status_heading(tmp_path: Path) -> None:
    src = _src(tmp_path, "a.py", [f"x = {i}" for i in range(1, 11)])
    wo = _wo(tmp_path)
    inputs = {
        "wo_picker": _FakeNodeOutput(output={"task_md_path": str(wo)}),
        "smart_grep": _FakeNodeOutput(
            output=_FakeReport(findings=[_FakeFinding(file=str(src), line="3-5", description="hit")])
        ),
    }
    plugin = InjectContextPrimitive()
    result = plugin.run(inputs=inputs, execution_context=None, config={})

    assert result["ok"] is True
    assert result["findings_injected"] == 1
    text = wo.read_text()
    assert _BLOCK_BEGIN in text
    assert _BLOCK_END in text
    # Block sits BEFORE "## Worker status updates", not after.
    assert text.index(_BLOCK_BEGIN) < text.index("## Worker status updates")
    # The exact lines 3-5 are in the block.
    assert "x = 3" in text and "x = 4" in text and "x = 5" in text
    # Lines outside the range are NOT.
    assert "x = 2" not in text and "x = 6" not in text


def test_replaces_existing_block_idempotently(tmp_path: Path) -> None:
    src = _src(tmp_path, "a.py", [f"x = {i}" for i in range(1, 11)])
    wo = _wo(tmp_path)
    inputs_v1 = {
        "wo_picker": _FakeNodeOutput(output={"task_md_path": str(wo)}),
        "smart_grep": _FakeNodeOutput(
            output=_FakeReport(findings=[_FakeFinding(file=str(src), line="1-2")])
        ),
    }
    InjectContextPrimitive().run(inputs=inputs_v1, execution_context=None, config={})

    inputs_v2 = {
        "wo_picker": _FakeNodeOutput(output={"task_md_path": str(wo)}),
        "smart_grep": _FakeNodeOutput(
            output=_FakeReport(findings=[_FakeFinding(file=str(src), line="7-8")])
        ),
    }
    InjectContextPrimitive().run(inputs=inputs_v2, execution_context=None, config={})

    text = wo.read_text()
    # Exactly one block, with the v2 lines.
    assert text.count(_BLOCK_BEGIN) == 1
    assert text.count(_BLOCK_END) == 1
    assert "x = 7" in text and "x = 8" in text
    assert "x = 1" not in text and "x = 2" not in text


def test_multiple_findings_render_in_order(tmp_path: Path) -> None:
    a = _src(tmp_path, "a.py", [f"a{i}" for i in range(1, 11)])
    b = _src(tmp_path, "b.py", [f"b{i}" for i in range(1, 11)])
    wo = _wo(tmp_path)
    inputs = {
        "wo_picker": _FakeNodeOutput(output={"task_md_path": str(wo)}),
        "smart_grep": _FakeNodeOutput(
            output=_FakeReport(findings=[
                _FakeFinding(file=str(a), line="2", description="first"),
                _FakeFinding(file=str(b), line="9-10", description="second"),
            ])
        ),
    }
    result = InjectContextPrimitive().run(inputs=inputs, execution_context=None, config={})

    assert result["findings_injected"] == 2
    text = wo.read_text()
    # Both snippets present, in order.
    a_idx = text.index("a2")
    b_idx = text.index("b10")
    assert a_idx < b_idx
    assert "first" in text and "second" in text


def test_no_findings_strips_existing_block(tmp_path: Path) -> None:
    wo = _wo(tmp_path)
    pre = wo.read_text()
    pre_with_block = (
        pre.split("## Worker status updates")[0]
        + f"{_BLOCK_BEGIN}\n## context_window\n\nstale\n{_BLOCK_END}\n\n"
        + "## Worker status updates" + pre.split("## Worker status updates")[1]
    )
    wo.write_text(pre_with_block)

    inputs = {
        "wo_picker": _FakeNodeOutput(output={"task_md_path": str(wo)}),
        "smart_grep": _FakeNodeOutput(output=_FakeReport(findings=[])),
    }
    result = InjectContextPrimitive().run(inputs=inputs, execution_context=None, config={})

    assert result["ok"] is True
    assert result["findings_injected"] == 0
    text = wo.read_text()
    assert _BLOCK_BEGIN not in text
    assert "stale" not in text
    assert "## Worker status updates" in text  # rest of file preserved


def test_missing_source_file_drops_finding_keeps_others(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    real = _src(tmp_path, "real.py", [f"r{i}" for i in range(1, 6)])
    wo = _wo(tmp_path)
    inputs = {
        "wo_picker": _FakeNodeOutput(output={"task_md_path": str(wo)}),
        "smart_grep": _FakeNodeOutput(
            output=_FakeReport(findings=[
                _FakeFinding(file="/nope/missing.py", line="1-2"),
                _FakeFinding(file=str(real), line="2-3"),
            ])
        ),
    }
    with caplog.at_level("WARNING"):
        result = InjectContextPrimitive().run(inputs=inputs, execution_context=None, config={})

    assert result["findings_injected"] == 1
    text = wo.read_text()
    assert "r2" in text and "r3" in text
    assert any("could not read" in rec.message for rec in caplog.records)


def test_out_of_range_line_drops_finding(tmp_path: Path) -> None:
    src = _src(tmp_path, "a.py", [f"x{i}" for i in range(1, 6)])  # 5 lines
    wo = _wo(tmp_path)
    inputs = {
        "wo_picker": _FakeNodeOutput(output={"task_md_path": str(wo)}),
        "smart_grep": _FakeNodeOutput(
            output=_FakeReport(findings=[
                _FakeFinding(file=str(src), line="100-200"),  # past EOF
                _FakeFinding(file=str(src), line="2-3"),
            ])
        ),
    }
    result = InjectContextPrimitive().run(inputs=inputs, execution_context=None, config={})

    assert result["findings_injected"] == 1
    text = wo.read_text()
    assert "x2" in text and "x3" in text


def test_appends_block_when_no_worker_status_heading(tmp_path: Path) -> None:
    src = _src(tmp_path, "a.py", ["one", "two", "three"])
    wo = tmp_path / "minimal.md"
    wo.write_text("# Just a title\n\nSome body.\n")
    inputs = {
        "wo_picker": _FakeNodeOutput(output={"task_md_path": str(wo)}),
        "smart_grep": _FakeNodeOutput(
            output=_FakeReport(findings=[_FakeFinding(file=str(src), line="1-2")])
        ),
    }
    result = InjectContextPrimitive().run(inputs=inputs, execution_context=None, config={})

    assert result["ok"] is True
    assert result["findings_injected"] == 1
    text = wo.read_text()
    assert text.index("Some body.") < text.index(_BLOCK_BEGIN)
    assert "one" in text and "two" in text


def test_inline_substring_does_not_anchor_splice(tmp_path: Path) -> None:
    """Regression: cq-s5a-smoke run wrote the BEGIN marker mid-sentence
    because '## Worker status updates' appeared inside bold inline prose
    BEFORE the actual heading. The splicer must require the marker to
    start a line."""
    src = _src(tmp_path, "a.py", [f"y{i}" for i in range(1, 6)])
    wo = tmp_path / "wo.md"
    wo.write_text(
        "# Title\n\n"
        "Append a Manifest to **## Worker status updates** below.\n"
        "Some more prose here.\n\n"
        "## Worker status updates\n\n"
        "(none)\n"
    )
    inputs = {
        "wo_picker": _FakeNodeOutput(output={"task_md_path": str(wo)}),
        "smart_grep": _FakeNodeOutput(
            output=_FakeReport(findings=[_FakeFinding(file=str(src), line="1-2")])
        ),
    }
    result = InjectContextPrimitive().run(inputs=inputs, execution_context=None, config={})

    assert result["ok"] is True
    text = wo.read_text()
    # The bold inline reference must NOT be split by the BEGIN marker.
    assert "**## Worker status updates**" in text
    # The actual heading must still exist on its own line, AFTER the block.
    assert text.count("## Worker status updates") == 2  # one inline, one heading
    block_pos = text.index(_BLOCK_BEGIN)
    inline_pos = text.index("**## Worker status updates**")
    heading_pos = text.index("\n## Worker status updates\n")
    # Block lands AFTER the inline reference and BEFORE the real heading.
    assert inline_pos < block_pos < heading_pos


def test_uses_fix_field_when_populated_skips_disk_read(tmp_path: Path) -> None:
    """python_helpers shape: source carried in Finding.fix, line is start-only.
    inject_context should render fix verbatim and not touch disk."""
    wo = _wo(tmp_path)
    verbatim = "def _helper(x):\n    return x + 1\n    # tail comment"
    inputs = {
        "wo_picker": _FakeNodeOutput(output={"task_md_path": str(wo)}),
        "py_helpers": _FakeNodeOutput(
            output=_FakeReport(findings=[
                _FakeFinding(
                    file="/imaginary/never_read.py",  # would fail disk read
                    line="42",
                    description="helper extracted via AST",
                    fix=verbatim,
                ),
            ])
        ),
    }
    result = InjectContextPrimitive().run(inputs=inputs, execution_context=None, config={})

    assert result["ok"] is True
    assert result["findings_injected"] == 1
    text = wo.read_text()
    # All three verbatim lines present, numbered starting at 42.
    assert "  42: def _helper(x):" in text
    assert "  43:     return x + 1" in text
    assert "  44:     # tail comment" in text
    # Header reflects computed end line.
    assert "lines 42-44" in text


def test_fix_field_truncated_at_max_lines_per_finding(tmp_path: Path) -> None:
    wo = _wo(tmp_path)
    long_fix = "\n".join(f"line_{i}" for i in range(1, 21))  # 20 lines
    inputs = {
        "wo_picker": _FakeNodeOutput(output={"task_md_path": str(wo)}),
        "py_helpers": _FakeNodeOutput(
            output=_FakeReport(findings=[
                _FakeFinding(file="/x.py", line="1", fix=long_fix),
            ])
        ),
    }
    plugin = InjectContextPrimitive(max_lines_per_finding=5)
    result = plugin.run(inputs=inputs, execution_context=None, config={})

    assert result["findings_injected"] == 1
    text = wo.read_text()
    assert "line_5" in text
    assert "line_6" not in text
    assert "lines 1-5" in text


def test_missing_task_md_path_returns_skipped(tmp_path: Path) -> None:
    src = _src(tmp_path, "a.py", ["x"])
    inputs = {
        "smart_grep": _FakeNodeOutput(
            output=_FakeReport(findings=[_FakeFinding(file=str(src), line="1")])
        ),
    }
    result = InjectContextPrimitive().run(inputs=inputs, execution_context=None, config={})

    assert result["ok"] is False
    assert "no task_md_path" in result["skipped_reason"]
