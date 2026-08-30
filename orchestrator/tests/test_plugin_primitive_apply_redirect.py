"""Deterministic tests for primitive_apply_redirect.

apply_redirect is the AST-aware sibling of apply_manifest. It implements
the *Contract* phase of an Expand-Contract Move refactor: delete named
top-level definitions from a source file and prepend the import line(s)
that bring them back into the file's namespace from the new module.

Cover:
  - parses a ## Redirect block from an audit tape (delete: + add_import:)
  - removes top-level def/class/assign by AST node, preserving surrounding
    code byte-for-byte
  - prepends import lines after module docstring + __future__ imports
  - writes the rewritten source to the staging dir under <slice_id>
  - fails loud on: name not found at top level, multiple definitions of
    the same name, syntax error in target file, malformed import line
  - graceful no-op when audit tape has no ## Redirect block
  - errors when audit tape missing, repo_path missing, source missing
  - resolves slice_id from upstream inputs (mirrors apply_manifest)
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


from orchestrator.agents.plugins.primitive_apply_redirect import (
    ApplyRedirectPrimitive,
    _parse_redirect,
)


@dataclass
class _Wrap:
    output: object


def _write_audit(path: Path, body: str) -> Path:
    text = (
        "---\n"
        "task_id: test-slice\n"
        "commit_subject: refactor: contract origin\n"
        "---\n\n"
        f"{body}\n"
    )
    path.write_text(text)
    return path


# ── parse tests ────────────────────────────────────────────────────────


def test_parse_redirect_extracts_deletes_and_imports() -> None:
    audit = (
        "## Redirect\n"
        "delete: foo from orchestrator/mcp_server.py\n"
        "delete: bar from orchestrator/mcp_server.py\n"
        "add_import: from orchestrator.mcp_tools._helpers import foo, bar\n"
        "\n"
        "## Some other heading\n"
        "delete: zzz from x.py\n"  # outside section, ignored
    )
    parsed = _parse_redirect(audit)
    assert parsed["deletes"] == [
        {"name": "foo", "source": "orchestrator/mcp_server.py"},
        {"name": "bar", "source": "orchestrator/mcp_server.py"},
    ]
    assert parsed["imports"] == [
        "from orchestrator.mcp_tools._helpers import foo, bar",
    ]


def test_parse_redirect_accepts_plain_import() -> None:
    audit = (
        "## Redirect\n"
        "delete: thing from a/b.py\n"
        "add_import: import json\n"
    )
    parsed = _parse_redirect(audit)
    assert parsed["imports"] == ["import json"]


# ── happy path ─────────────────────────────────────────────────────────


def test_run_deletes_and_prepends_import(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    src = repo / "src" / "module.py"
    src.write_text(
        '"""Module docstring."""\n'
        "from __future__ import annotations\n"
        "\n"
        "import os\n"
        "\n"
        "\n"
        "def keep_me() -> int:\n"
        "    return 1\n"
        "\n"
        "\n"
        "def foo() -> int:\n"
        "    return 2\n"
        "\n"
        "\n"
        "def bar() -> int:\n"
        "    return 3\n"
        "\n"
        "\n"
        "def also_keep() -> int:\n"
        "    return 4\n"
    )
    audit_dir = tmp_path / "audit"
    audit_dir.mkdir()
    staging = tmp_path / "staged"
    _write_audit(
        audit_dir / "test-slice.md",
        "## Redirect\n"
        "delete: foo from src/module.py\n"
        "delete: bar from src/module.py\n"
        "add_import: from new_module import foo, bar\n",
    )

    plugin = ApplyRedirectPrimitive(
        audit_dir=str(audit_dir),
        staging_root=str(staging),
        repo_path=str(repo),
        slice_id="test-slice",
    )
    result = plugin.run(inputs={}, execution_context=None, config={})

    assert result["ok"] is True
    assert result["success"] is True
    assert result["redirect_lines_applied"] == 2
    assert result["imports_added"] == 1

    out = staging / "test-slice" / "src" / "module.py"
    text = out.read_text()
    # Deletions happened
    assert "def foo" not in text
    assert "def bar" not in text
    # Other defs untouched
    assert "def keep_me" in text
    assert "def also_keep" in text
    # Import was added, AFTER __future__ import
    assert "from new_module import foo, bar" in text
    fut_idx = text.index("from __future__")
    new_imp_idx = text.index("from new_module")
    assert fut_idx < new_imp_idx
    # And BEFORE the first non-import code (def keep_me)
    keep_idx = text.index("def keep_me")
    assert new_imp_idx < keep_idx


def test_deletes_class_and_module_assign(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    src = repo / "m.py"
    src.write_text(
        "from __future__ import annotations\n"
        "\n"
        "CONST = 42\n"
        "\n"
        "class Doomed:\n"
        "    pass\n"
        "\n"
        "OTHER = 'keep'\n"
    )
    audit_dir = tmp_path / "audit"
    audit_dir.mkdir()
    _write_audit(
        audit_dir / "test-slice.md",
        "## Redirect\n"
        "delete: CONST from m.py\n"
        "delete: Doomed from m.py\n"
        "add_import: from elsewhere import CONST, Doomed\n",
    )
    plugin = ApplyRedirectPrimitive(
        audit_dir=str(audit_dir),
        staging_root=str(tmp_path / "staged"),
        repo_path=str(repo),
        slice_id="test-slice",
    )
    result = plugin.run(inputs={}, execution_context=None, config={})
    assert result["ok"] is True, result.get("error")
    out = (tmp_path / "staged" / "test-slice" / "m.py").read_text()
    assert "CONST = 42" not in out
    assert "class Doomed" not in out
    assert "OTHER = 'keep'" in out
    assert "from elsewhere import CONST, Doomed" in out


def test_preserves_decorators_when_deleting(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    src = repo / "m.py"
    src.write_text(
        "from __future__ import annotations\n"
        "\n"
        "import functools\n"
        "\n"
        "@functools.cache\n"
        "def gone() -> int:\n"
        "    return 1\n"
        "\n"
        "def stays() -> int:\n"
        "    return 2\n"
    )
    audit_dir = tmp_path / "audit"
    audit_dir.mkdir()
    _write_audit(
        audit_dir / "test-slice.md",
        "## Redirect\n"
        "delete: gone from m.py\n"
        "add_import: from elsewhere import gone\n",
    )
    plugin = ApplyRedirectPrimitive(
        audit_dir=str(audit_dir),
        staging_root=str(tmp_path / "staged"),
        repo_path=str(repo),
        slice_id="test-slice",
    )
    result = plugin.run(inputs={}, execution_context=None, config={})
    assert result["ok"] is True
    out = (tmp_path / "staged" / "test-slice" / "m.py").read_text()
    # The decorator should be removed too — it belonged to the deleted def
    assert "@functools.cache" not in out
    assert "def gone" not in out
    assert "def stays" in out


# ── fail-loud tests ────────────────────────────────────────────────────


def test_name_not_found_at_top_level_fails(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "m.py").write_text(
        "def real_def():\n    pass\n"
    )
    audit_dir = tmp_path / "audit"
    audit_dir.mkdir()
    _write_audit(
        audit_dir / "test-slice.md",
        "## Redirect\n"
        "delete: ghost from m.py\n"
        "add_import: from elsewhere import ghost\n",
    )
    plugin = ApplyRedirectPrimitive(
        audit_dir=str(audit_dir),
        staging_root=str(tmp_path / "staged"),
        repo_path=str(repo),
        slice_id="test-slice",
    )
    result = plugin.run(inputs={}, execution_context=None, config={})
    assert result["ok"] is False
    assert "ghost" in result["error"]
    # No write happens on failure
    assert not (tmp_path / "staged" / "test-slice" / "m.py").exists()


def test_nested_name_is_not_top_level(tmp_path: Path) -> None:
    """A name that's nested inside another def/class is NOT removable."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "m.py").write_text(
        "class Outer:\n"
        "    def inner(self):\n"
        "        pass\n"
    )
    audit_dir = tmp_path / "audit"
    audit_dir.mkdir()
    _write_audit(
        audit_dir / "test-slice.md",
        "## Redirect\n"
        "delete: inner from m.py\n"
        "add_import: from elsewhere import inner\n",
    )
    plugin = ApplyRedirectPrimitive(
        audit_dir=str(audit_dir),
        staging_root=str(tmp_path / "staged"),
        repo_path=str(repo),
        slice_id="test-slice",
    )
    result = plugin.run(inputs={}, execution_context=None, config={})
    assert result["ok"] is False
    assert "inner" in result["error"]


def test_multiple_definitions_of_same_name_fails(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "m.py").write_text(
        "def dup():\n    return 1\n"
        "\n"
        "def dup():\n    return 2\n"
    )
    audit_dir = tmp_path / "audit"
    audit_dir.mkdir()
    _write_audit(
        audit_dir / "test-slice.md",
        "## Redirect\n"
        "delete: dup from m.py\n"
        "add_import: from elsewhere import dup\n",
    )
    plugin = ApplyRedirectPrimitive(
        audit_dir=str(audit_dir),
        staging_root=str(tmp_path / "staged"),
        repo_path=str(repo),
        slice_id="test-slice",
    )
    result = plugin.run(inputs={}, execution_context=None, config={})
    assert result["ok"] is False
    assert "dup" in result["error"]
    assert "multiple" in result["error"].lower() or "duplicate" in result["error"].lower()


def test_syntax_error_in_source_fails(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "m.py").write_text("def broken(:\n    pass\n")
    audit_dir = tmp_path / "audit"
    audit_dir.mkdir()
    _write_audit(
        audit_dir / "test-slice.md",
        "## Redirect\n"
        "delete: broken from m.py\n"
        "add_import: from elsewhere import broken\n",
    )
    plugin = ApplyRedirectPrimitive(
        audit_dir=str(audit_dir),
        staging_root=str(tmp_path / "staged"),
        repo_path=str(repo),
        slice_id="test-slice",
    )
    result = plugin.run(inputs={}, execution_context=None, config={})
    assert result["ok"] is False
    assert "syntax" in result["error"].lower() or "parse" in result["error"].lower()


def test_malformed_import_line_fails(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "m.py").write_text("def foo():\n    pass\n")
    audit_dir = tmp_path / "audit"
    audit_dir.mkdir()
    _write_audit(
        audit_dir / "test-slice.md",
        "## Redirect\n"
        "delete: foo from m.py\n"
        "add_import: this is not a valid import statement\n",
    )
    plugin = ApplyRedirectPrimitive(
        audit_dir=str(audit_dir),
        staging_root=str(tmp_path / "staged"),
        repo_path=str(repo),
        slice_id="test-slice",
    )
    result = plugin.run(inputs={}, execution_context=None, config={})
    assert result["ok"] is False
    assert "import" in result["error"].lower()


def test_source_file_missing_fails(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    audit_dir = tmp_path / "audit"
    audit_dir.mkdir()
    _write_audit(
        audit_dir / "test-slice.md",
        "## Redirect\n"
        "delete: foo from missing.py\n"
        "add_import: from elsewhere import foo\n",
    )
    plugin = ApplyRedirectPrimitive(
        audit_dir=str(audit_dir),
        staging_root=str(tmp_path / "staged"),
        repo_path=str(repo),
        slice_id="test-slice",
    )
    result = plugin.run(inputs={}, execution_context=None, config={})
    assert result["ok"] is False
    assert "missing.py" in result["error"]


# ── soft cases ─────────────────────────────────────────────────────────


def test_no_redirect_in_audit_is_graceful_noop(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "m.py").write_text("def foo(): pass\n")
    audit_dir = tmp_path / "audit"
    audit_dir.mkdir()
    _write_audit(
        audit_dir / "test-slice.md",
        "## Manifest\ncopy: foo → out/_helpers.py\n",
    )
    plugin = ApplyRedirectPrimitive(
        audit_dir=str(audit_dir),
        staging_root=str(tmp_path / "staged"),
        repo_path=str(repo),
        slice_id="test-slice",
    )
    result = plugin.run(inputs={}, execution_context=None, config={})
    assert result["ok"] is True
    assert result["success"] is True
    assert result["redirect_lines_applied"] == 0
    assert "no redirect" in result["skipped_reason"].lower()
    assert result["files_touched"] == []


def test_audit_tape_missing_is_error(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    audit_dir = tmp_path / "audit"
    audit_dir.mkdir()
    plugin = ApplyRedirectPrimitive(
        audit_dir=str(audit_dir),
        staging_root=str(tmp_path / "staged"),
        repo_path=str(repo),
        slice_id="test-slice",
    )
    result = plugin.run(inputs={}, execution_context=None, config={})
    assert result["ok"] is False
    assert "audit tape not found" in result["error"]


def test_resolves_slice_id_from_upstream_inputs(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "m.py").write_text(
        "from __future__ import annotations\n"
        "\n"
        "def foo(): pass\n"
    )
    audit_dir = tmp_path / "audit"
    audit_dir.mkdir()
    staging = tmp_path / "staged"
    _write_audit(
        audit_dir / "from-input.md",
        "## Redirect\n"
        "delete: foo from m.py\n"
        "add_import: from elsewhere import foo\n",
    )
    inputs = {
        "impl": _Wrap(output={
            "files_touched": [str(staging / "from-input" / "m.py")],
        }),
    }
    plugin = ApplyRedirectPrimitive(
        audit_dir=str(audit_dir),
        staging_root=str(staging),
        repo_path=str(repo),
    )
    result = plugin.run(inputs=inputs, execution_context=None, config={})
    assert result["ok"] is True
    assert (staging / "from-input" / "m.py").exists()
