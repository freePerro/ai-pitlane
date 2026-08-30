"""Deterministic tests for scanner_smart_grep.

The 5060 reasons out loud — these tests bake that assumption in. We
mock requests.post and feed responses that mix prose preambles with
JSONL bodies. Validation, capping, and recursive-walk behavior are all
exercised without touching the real endpoint.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from orchestrator.agents import ScanScope
from orchestrator.agents.plugins import scanner_smart_grep
from orchestrator.agents.plugins.scanner_smart_grep import SmartGrepScanner


class _FakeResponse:
    def __init__(self, content: str) -> None:
        self._content = content

    def raise_for_status(self) -> None:
        return

    def json(self) -> dict[str, Any]:
        return {"choices": [{"message": {"content": self._content}}]}


def _patch_post(content_for_path: dict[str, str] | str):
    """Patch requests.post; return either a single response (str) for all
    calls, or per-path responses keyed by the trailing portion of the
    file path mentioned in the user message."""
    captured: list[dict[str, Any]] = []

    def fake_post(url: str, json: dict[str, Any], timeout: int) -> _FakeResponse:
        captured.append({"url": url, "json": json, "timeout": timeout})
        if isinstance(content_for_path, str):
            return _FakeResponse(content_for_path)
        user_msg = json["messages"][-1]["content"]
        for needle, body in content_for_path.items():
            if needle in user_msg:
                return _FakeResponse(body)
        return _FakeResponse("")

    return patch.object(scanner_smart_grep.requests, "post", fake_post), captured


def _write_py(p: Path, lines: int) -> Path:
    p.write_text("\n".join(f"x = {i}" for i in range(1, lines + 1)) + "\n")
    return p


def test_parses_jsonl_response_with_chain_of_thought(tmp_path: Path) -> None:
    file_a = _write_py(tmp_path / "a.py", 50)
    response = (
        "Let me think about this carefully. The query asks about x.\n"
        "Looking at line 10, I see x = 10.\n"
        f'{{"file": "{file_a}", "line_start": 10, "line_end": 10, "reason": "x assigned"}}\n'
        "Also line 20 looks relevant.\n"
        f'{{"file": "{file_a}", "line_start": 20, "line_end": 22, "reason": "block"}}\n'
        "Done."
    )
    patcher, _ = _patch_post(response)
    with patcher:
        scanner = SmartGrepScanner(query="find x assignments")
        scanner.kind = "smart_grep"
        report = scanner.scan(ScanScope(directory=tmp_path))
    assert report.scanner_error is None
    assert len(report.findings) == 2
    assert report.findings[0].line == "10"
    assert report.findings[1].line == "20-22"
    assert report.findings[0].description == "x assigned"


def test_rejects_finding_with_out_of_range_line(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    file_a = _write_py(tmp_path / "a.py", 50)
    response = "\n".join([
        f'{{"file": "{file_a}", "line_start": 999, "line_end": 1000, "reason": "bogus"}}',
        f'{{"file": "{file_a}", "line_start": 5, "line_end": 5, "reason": "real"}}',
    ])
    patcher, _ = _patch_post(response)
    with caplog.at_level("WARNING"), patcher:
        scanner = SmartGrepScanner(query="anything")
        scanner.kind = "smart_grep"
        report = scanner.scan(ScanScope(directory=tmp_path))
    assert len(report.findings) == 1
    assert report.findings[0].line == "5"
    assert any("out-of-range" in rec.message for rec in caplog.records)


def test_rejects_finding_for_unknown_file(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    file_a = _write_py(tmp_path / "a.py", 30)
    response = "\n".join([
        '{"file": "/nope/imaginary.py", "line_start": 1, "line_end": 2, "reason": "fake"}',
        f'{{"file": "{file_a}", "line_start": 3, "line_end": 3, "reason": "real"}}',
    ])
    patcher, _ = _patch_post(response)
    with caplog.at_level("WARNING"), patcher:
        scanner = SmartGrepScanner(query="anything")
        scanner.kind = "smart_grep"
        report = scanner.scan(ScanScope(directory=tmp_path))
    assert len(report.findings) == 1
    assert report.findings[0].file == str(file_a)
    assert any("unscanned file" in rec.message for rec in caplog.records)


def test_caps_findings_per_file(tmp_path: Path) -> None:
    file_a = _write_py(tmp_path / "a.py", 100)
    body_lines = [
        json.dumps(
            {
                "file": str(file_a),
                "line_start": i,
                "line_end": i,
                "reason": f"hit {i}",
            }
        )
        for i in range(1, 51)
    ]
    patcher, _ = _patch_post("\n".join(body_lines))
    with patcher:
        scanner = SmartGrepScanner(query="anything", max_findings_per_file=10)
        scanner.kind = "smart_grep"
        report = scanner.scan(ScanScope(directory=tmp_path))
    assert len(report.findings) == 10
    # Sorted by line_start ascending — first 10 should be lines 1..10.
    assert [f.line for f in report.findings] == [str(i) for i in range(1, 11)]


def test_emits_empty_findings_report_on_no_matches(tmp_path: Path) -> None:
    _write_py(tmp_path / "a.py", 20)
    prose_only = (
        "I read the file and thought hard. I see nothing matching the query. "
        "Therefore I will emit no JSON. Just this prose."
    )
    patcher, _ = _patch_post(prose_only)
    with patcher:
        scanner = SmartGrepScanner(query="find nothing relevant")
        scanner.kind = "smart_grep"
        report = scanner.scan(ScanScope(directory=tmp_path))
    assert report.scanner_error is None
    assert report.findings == []
    assert report.pass_counts == {"files_scanned": 1}


def test_walks_scan_paths_recursively(tmp_path: Path) -> None:
    nested = tmp_path / "deep" / "deeper"
    nested.mkdir(parents=True)
    file_a = _write_py(tmp_path / "a.py", 10)
    file_b = _write_py(nested / "b.py", 10)
    # README.md should be ignored — only .py files are scanned.
    (tmp_path / "README.md").write_text("not python\n")

    per_path = {
        str(file_a): json.dumps(
            {"file": str(file_a), "line_start": 1, "line_end": 1, "reason": "a"}
        ),
        str(file_b): json.dumps(
            {"file": str(file_b), "line_start": 2, "line_end": 2, "reason": "b"}
        ),
    }
    patcher, captured = _patch_post(per_path)
    with patcher:
        scanner = SmartGrepScanner(query="anything")
        scanner.kind = "smart_grep"
        report = scanner.scan(ScanScope(directory=tmp_path))

    visited = set()
    for call in captured:
        user_msg = call["json"]["messages"][-1]["content"]
        if str(file_a) in user_msg:
            visited.add("a")
        if str(file_b) in user_msg:
            visited.add("b")
    assert visited == {"a", "b"}
    assert {f.file for f in report.findings} == {str(file_a), str(file_b)}
    assert report.pass_counts == {"files_scanned": 2}
