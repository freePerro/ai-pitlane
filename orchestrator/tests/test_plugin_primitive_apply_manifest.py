"""Deterministic tests for primitive_apply_manifest.

Cover:
  - parses a ## Manifest block from an audit tape
  - resolves names against the WO's context_window block
  - writes destination files in manifest order with verbatim source
  - blocks with error when a name is unresolved (no silent skip)
  - graceful no-op when audit tape has no manifest
  - error when audit tape missing
  - error when WO file missing or has no context_window
  - supports multiple destinations, grouped per-file
  - strips inject_context's line-number prefix from extracted source
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


from orchestrator.agents.plugins.primitive_apply_manifest import (
    ApplyManifestPrimitive,
    _parse_context_window,
    _parse_manifest,
)


@dataclass
class _Wrap:
    """Mimics how graph_runtime wraps an upstream node's return value."""
    output: object


def _write_audit(path: Path, manifest_body: str) -> Path:
    text = (
        "---\n"
        "task_id: test-slice\n"
        "commit_subject: feat: extract helpers\n"
        "---\n\n"
        f"{manifest_body}\n"
    )
    path.write_text(text)
    return path


def _wo_with_block(path: Path, helpers: list[tuple[str, str]]) -> Path:
    """helpers: list of (name, source). Builds a WO with a context_window
    block containing each helper as inject_context would render it."""
    parts = [
        "---\n",
        "slice_id: test-slice\n",
        "---\n\n",
        "# Test\n\n",
        "<!-- BEGIN smart_grep context_window -->\n\n",
        "## Ground truth — context_window (verbatim source to copy into files_in)\n\n",
    ]
    line = 1
    for name, source in helpers:
        body_lines = source.splitlines()
        end = line + len(body_lines) - 1
        desc = json.dumps({"kind": "def", "name": name, "references": []})
        parts.append(f"### `/x.py` lines {line}-{end} — {desc}\n\n")
        parts.append("```python\n")
        for offset, ln in enumerate(body_lines, start=line):
            parts.append(f"{offset:4d}: {ln}\n")
        parts.append("```\n\n")
        line = end + 2
    parts.append("<!-- END smart_grep context_window -->\n\n")
    parts.append("## Worker status updates\n\n(none)\n")
    path.write_text("".join(parts))
    return path


def test_parse_manifest_extracts_copy_lines() -> None:
    audit = (
        "## Manifest\n"
        "copy: foo → out/_helpers.py\n"
        "copy: bar → out/_helpers.py\n"
        "copy: baz -> out/_other.py\n"  # ASCII arrow also accepted
        "\n"
        "## Some other heading\n"
        "copy: zzz → ignored.py\n"  # not in manifest section
    )
    parsed = _parse_manifest(audit)
    assert parsed == [
        {"name": "foo", "dest": "out/_helpers.py"},
        {"name": "bar", "dest": "out/_helpers.py"},
        {"name": "baz", "dest": "out/_other.py"},
    ]


def test_parse_context_window_extracts_helper_sources(tmp_path: Path) -> None:
    wo = _wo_with_block(
        tmp_path / "wo.md",
        [
            ("foo", "def foo():\n    return 1"),
            ("bar", "class Bar:\n    pass"),
        ],
    )
    helpers = _parse_context_window(wo.read_text())
    assert "foo" in helpers and "bar" in helpers
    assert helpers["foo"] == "def foo():\n    return 1"
    assert helpers["bar"] == "class Bar:\n    pass"


def test_run_writes_files_with_helpers_in_manifest_order(tmp_path: Path) -> None:
    audit_dir = tmp_path / "audit"
    audit_dir.mkdir()
    staging_root = tmp_path / "staged"
    wo = _wo_with_block(
        tmp_path / "wo.md",
        [
            ("foo", "def foo():\n    return 1"),
            ("bar", "def bar():\n    return 2"),
        ],
    )
    _write_audit(
        audit_dir / "test-slice.md",
        "## Manifest\n"
        "copy: bar → out/_helpers.py\n"  # bar before foo intentionally
        "copy: foo → out/_helpers.py\n",
    )

    plugin = ApplyManifestPrimitive(
        audit_dir=str(audit_dir),
        staging_root=str(staging_root),
        task_md_path=str(wo),
        slice_id="test-slice",
    )
    result = plugin.run(inputs={}, execution_context=None, config={})

    assert result["ok"] is True
    assert result["success"] is True
    assert result["manifest_lines_applied"] == 2
    out_path = staging_root / "test-slice" / "out" / "_helpers.py"
    assert out_path.exists()
    text = out_path.read_text()
    # Manifest order: bar first, then foo.
    bar_idx = text.index("def bar")
    foo_idx = text.index("def foo")
    assert bar_idx < foo_idx


def test_run_blocks_when_manifest_names_unresolved(tmp_path: Path) -> None:
    audit_dir = tmp_path / "audit"
    audit_dir.mkdir()
    staging_root = tmp_path / "staged"
    wo = _wo_with_block(tmp_path / "wo.md", [("foo", "def foo(): pass")])
    _write_audit(
        audit_dir / "test-slice.md",
        "## Manifest\n"
        "copy: foo → out/_helpers.py\n"
        "copy: ghost → out/_helpers.py\n",  # not in WO
    )

    plugin = ApplyManifestPrimitive(
        audit_dir=str(audit_dir),
        staging_root=str(staging_root),
        task_md_path=str(wo),
        slice_id="test-slice",
    )
    result = plugin.run(inputs={}, execution_context=None, config={})
    assert result["ok"] is False
    assert result["success"] is False
    assert "ghost" in result["error"]
    # No partial writes — silence is the failure mode we're avoiding.
    assert not (staging_root / "test-slice" / "out" / "_helpers.py").exists()


def test_no_manifest_in_audit_is_graceful_noop(tmp_path: Path) -> None:
    audit_dir = tmp_path / "audit"
    audit_dir.mkdir()
    wo = _wo_with_block(tmp_path / "wo.md", [("foo", "def foo(): pass")])
    _write_audit(
        audit_dir / "test-slice.md",
        "## Create: out/__init__.py\n```python\n```\n",
    )

    plugin = ApplyManifestPrimitive(
        audit_dir=str(audit_dir),
        staging_root=str(tmp_path / "staged"),
        task_md_path=str(wo),
        slice_id="test-slice",
    )
    result = plugin.run(inputs={}, execution_context=None, config={})
    assert result["ok"] is True
    assert result["success"] is True
    assert result["manifest_lines_applied"] == 0
    assert "no manifest" in result["skipped_reason"]
    assert result["files_touched"] == []


def test_audit_tape_missing_is_error(tmp_path: Path) -> None:
    audit_dir = tmp_path / "audit"
    audit_dir.mkdir()
    wo = _wo_with_block(tmp_path / "wo.md", [("foo", "def foo(): pass")])
    plugin = ApplyManifestPrimitive(
        audit_dir=str(audit_dir),
        staging_root=str(tmp_path / "staged"),
        task_md_path=str(wo),
        slice_id="test-slice",
    )
    result = plugin.run(inputs={}, execution_context=None, config={})
    assert result["ok"] is False
    assert "audit tape not found" in result["error"]


def test_wo_missing_context_window_is_error(tmp_path: Path) -> None:
    audit_dir = tmp_path / "audit"
    audit_dir.mkdir()
    _write_audit(
        audit_dir / "test-slice.md",
        "## Manifest\ncopy: foo → out/_helpers.py\n",
    )
    wo = tmp_path / "wo.md"
    wo.write_text("---\nslice_id: test-slice\n---\n\nNo block here.\n")
    plugin = ApplyManifestPrimitive(
        audit_dir=str(audit_dir),
        staging_root=str(tmp_path / "staged"),
        task_md_path=str(wo),
        slice_id="test-slice",
    )
    result = plugin.run(inputs={}, execution_context=None, config={})
    assert result["ok"] is False
    assert "context_window" in result["error"]


def test_multiple_destinations_grouped_per_file(tmp_path: Path) -> None:
    audit_dir = tmp_path / "audit"
    audit_dir.mkdir()
    staging_root = tmp_path / "staged"
    wo = _wo_with_block(
        tmp_path / "wo.md",
        [
            ("foo", "def foo(): pass"),
            ("bar", "def bar(): pass"),
            ("baz", "def baz(): pass"),
        ],
    )
    _write_audit(
        audit_dir / "test-slice.md",
        "## Manifest\n"
        "copy: foo → a/_helpers.py\n"
        "copy: bar → b/_other.py\n"
        "copy: baz → a/_helpers.py\n",
    )
    plugin = ApplyManifestPrimitive(
        audit_dir=str(audit_dir),
        staging_root=str(staging_root),
        task_md_path=str(wo),
        slice_id="test-slice",
    )
    result = plugin.run(inputs={}, execution_context=None, config={})

    assert result["ok"] is True
    a_text = (staging_root / "test-slice" / "a" / "_helpers.py").read_text()
    b_text = (staging_root / "test-slice" / "b" / "_other.py").read_text()
    assert "foo" in a_text and "baz" in a_text
    assert "bar" in b_text
    # foo before baz (manifest order within destination)
    assert a_text.index("def foo") < a_text.index("def baz")


def test_resolves_slice_id_from_upstream_inputs(tmp_path: Path) -> None:
    audit_dir = tmp_path / "audit"
    audit_dir.mkdir()
    staging_root = tmp_path / "staged"
    wo = _wo_with_block(tmp_path / "wo.md", [("foo", "def foo(): pass")])
    _write_audit(
        audit_dir / "from-input.md",
        "## Manifest\ncopy: foo → out/_helpers.py\n",
    )

    inputs = {
        "impl": _Wrap(output={
            "files_touched": [str(staging_root / "from-input" / "out" / "__init__.py")],
            "task_md_path": str(wo),
        }),
    }
    plugin = ApplyManifestPrimitive(
        audit_dir=str(audit_dir),
        staging_root=str(staging_root),
    )
    result = plugin.run(inputs=inputs, execution_context=None, config={})
    assert result["ok"] is True
    assert (staging_root / "from-input" / "out" / "_helpers.py").exists()
