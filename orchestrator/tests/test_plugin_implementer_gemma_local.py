"""Tests for the GemmaLocalImplementer plugin (PO-5b, Shape A contract)."""
from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from orchestrator.agents import list_kinds, resolve

# Force plugin registration at import time:
from orchestrator.agents.plugins import (  # noqa: F401
    implementer_gemma_local,
)
from orchestrator.agents.plugins.implementer_gemma_local import (
    CreateFile,
    DirectionsParseError,
    GemmaLocalImplementer,
    ParsedDirections,
    PatchFile,
    ReplaceFile,
    _build_prompt,
    _parse_directions,
)
from orchestrator.agents.protocols import Implementer


@pytest.fixture(autouse=True)
def _ensure_plugin_registered():
    """Other tests in the suite call ``agents._reset_registry_for_tests()``
    which wipes the registry. Python's import cache prevents the
    ``@register`` decorator from re-firing on subsequent imports. Re-insert
    the plugin into the registry if cleared, so these tests are insulated
    from test-ordering side effects."""
    from orchestrator.agents import _REGISTRY, KINDS_BY_ROLE
    key = ("implementer", "gemma_local")
    if key not in _REGISTRY:
        _REGISTRY[key] = GemmaLocalImplementer
        KINDS_BY_ROLE.setdefault("implementer", set()).add("gemma_local")
    yield


@pytest.fixture
def temp_repo(tmp_path: Path) -> Path:
    """A throwaway git repo at tmp_path/repo with a configured author."""
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    subprocess.run(
        ["git", "init", "--initial-branch=main"],
        cwd=repo_root, check=True, capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=repo_root, check=True, capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test User"],
        cwd=repo_root, check=True, capture_output=True,
    )
    return repo_root


@pytest.fixture
def mock_plugin_repo(
    temp_repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> Path:
    """Point the plugin's _REPO_ROOT at the throwaway git repo."""
    monkeypatch.setattr(
        "orchestrator.agents.plugins.implementer_gemma_local._REPO_ROOT",
        temp_repo,
    )
    return temp_repo


def _mock_vllm(content: str) -> dict:
    """Build a fake OpenAI-compatible chat/completions response."""
    return {"choices": [{"message": {"content": content}}]}


# ── registration ─────────────────────────────────────────────────────


def test_registered_as_implementer_gemma_local():
    assert "gemma_local" in list_kinds("implementer")


def test_resolve_returns_implementer_instance():
    assert isinstance(resolve("implementer", "gemma_local"), Implementer)


# ── _parse_directions ────────────────────────────────────────────────


def test_parse_directions_happy_path():
    content = """---
task_id: 123
commit_subject: feat(po): add file
---

## Create: new_file.py
```python
print("hello")
```
"""
    parsed = _parse_directions(content)
    assert isinstance(parsed, ParsedDirections)
    assert parsed.task_id == "123"
    assert parsed.commit_subject == "feat(po): add file"
    assert len(parsed.changes) == 1
    assert isinstance(parsed.changes[0], CreateFile)
    assert parsed.changes[0].path.name == "new_file.py"
    assert 'print("hello")' in parsed.changes[0].content


def test_parse_directions_missing_commit_subject_raises():
    content = """---
task_id: 123
---

## Create: a.py
```python
pass
```
"""
    with pytest.raises(DirectionsParseError, match="commit_subject"):
        _parse_directions(content)


def test_parse_directions_rejects_absolute_path():
    content = """---
task_id: 123
commit_subject: x
---

## Create: /etc/passwd
```python
pass
```
"""
    with pytest.raises(DirectionsParseError, match="absolute path rejected"):
        _parse_directions(content)


def test_parse_directions_rejects_parent_traversal():
    content = """---
task_id: 123
commit_subject: x
---

## Create: ../secret.py
```python
pass
```
"""
    with pytest.raises(DirectionsParseError, match="parent traversal"):
        _parse_directions(content)


def test_parse_directions_multiple_sections_in_order():
    content = """---
task_id: 123
commit_subject: x
---

## Create: create.py
```python
print(1)
```

## Replace: replace.py
```python
print(2)
```

## Patch: patch.py
```diff
--- a/patch.py
+++ b/patch.py
@@ -1,1 +1,1 @@
-old
+new
```
"""
    parsed = _parse_directions(content)
    assert len(parsed.changes) == 3
    assert isinstance(parsed.changes[0], CreateFile)
    assert isinstance(parsed.changes[1], ReplaceFile)
    assert isinstance(parsed.changes[2], PatchFile)
    assert parsed.changes[0].path.name == "create.py"
    assert parsed.changes[1].path.name == "replace.py"
    assert parsed.changes[2].path.name == "patch.py"


def test_parse_directions_no_sections_raises():
    content = """---
task_id: 123
commit_subject: x
---

(no changes)
"""
    with pytest.raises(DirectionsParseError, match="no changes"):
        _parse_directions(content)


def test_parse_directions_no_frontmatter_raises():
    content = """## Create: a.py
```python
pass
```
"""
    with pytest.raises(DirectionsParseError, match="missing front-matter"):
        _parse_directions(content)


# ── _build_prompt ────────────────────────────────────────────────────


def test_build_prompt_includes_task_body_and_output_path(tmp_path: Path):
    out_path = tmp_path / "out.md"
    prompt = _build_prompt("Do things", out_path)
    assert "Do things" in prompt
    assert str(out_path) in prompt
    assert "## Create:" in prompt
    assert "## Patch:" in prompt


# ── run() end-to-end with mocked vLLM ────────────────────────────────


def test_run_happy_path_commits_and_returns_sha(
    temp_repo: Path, mock_plugin_repo: Path,
):
    task_path = temp_repo / "task.md"
    task_path.write_text("Create a new file.")

    directions_content = """---
task_id: task-uuid
commit_subject: feat(po): add new file
---

## Create: new_file.py
```python
print("new")
```
"""
    impl = GemmaLocalImplementer()

    with patch(
        "orchestrator.agents.plugins.implementer_gemma_local.requests.post",
    ) as mock_post:
        mock_post.return_value.status_code = 200
        mock_post.return_value.json.return_value = _mock_vllm(directions_content)
        mock_post.return_value.raise_for_status = lambda: None

        result = impl.run(task_path, {"task_id": "task-uuid"})

    assert result.success is True, f"error was: {result.error}"
    assert result.commit_sha is not None
    assert len(result.commit_sha) == 40  # full git SHA
    assert (temp_repo / "new_file.py").exists()
    assert (temp_repo / "new_file.py").read_text() == 'print("new")'
    assert any(p.name == "new_file.py" for p in result.files_touched)

    # Directions file persisted as audit artifact
    directions_file = temp_repo / "ai-queue" / "gemma_work" / "task-uuid.md"
    assert directions_file.exists()
    assert "feat(po): add new file" in directions_file.read_text()


def test_run_vllm_error_returns_failure(
    temp_repo: Path, mock_plugin_repo: Path,
):
    task_path = temp_repo / "task.md"
    task_path.write_text("task")
    impl = GemmaLocalImplementer()

    with patch(
        "orchestrator.agents.plugins.implementer_gemma_local.requests.post",
    ) as mock_post:
        mock_post.side_effect = Exception("connection refused")
        result = impl.run(task_path, {"task_id": "123"})

    assert result.success is False
    assert result.commit_sha is None
    assert "ConnectionError" in (result.error or "") or "vLLM" in (result.error or "")


def test_run_parse_error_returns_failure_without_commit(
    temp_repo: Path, mock_plugin_repo: Path,
):
    task_path = temp_repo / "task.md"
    task_path.write_text("task")
    impl = GemmaLocalImplementer()

    # Front-matter present but no sections — triggers "no changes"
    bad_content = """---
task_id: 123
commit_subject: x
---

nothing here
"""
    with patch(
        "orchestrator.agents.plugins.implementer_gemma_local.requests.post",
    ) as mock_post:
        mock_post.return_value.status_code = 200
        mock_post.return_value.json.return_value = _mock_vllm(bad_content)
        mock_post.return_value.raise_for_status = lambda: None

        result = impl.run(task_path, {"task_id": "123"})

    assert result.success is False
    assert "parse error" in (result.error or "")
    # No commit was made — git log should be empty
    log = subprocess.run(
        ["git", "log", "--oneline"],
        cwd=temp_repo, capture_output=True, text=True, check=False,
    )
    assert log.stdout.strip() == ""


def test_run_apply_error_rolls_back_tracked_file(
    temp_repo: Path, mock_plugin_repo: Path,
):
    # Setup: an existing tracked file
    target = temp_repo / "target.py"
    target.write_text("original line\n")
    subprocess.run(
        ["git", "add", "target.py"],
        cwd=temp_repo, check=True, capture_output=True,
    )
    subprocess.run(
        ["git", "commit", "-m", "init"],
        cwd=temp_repo, check=True, capture_output=True,
    )

    task_path = temp_repo / "task.md"
    task_path.write_text("task")

    # Patch targeting lines that don't exist — git apply --check rejects
    bad_patch = """---
task_id: 123
commit_subject: fix
---

## Patch: target.py
```diff
--- a/target.py
+++ b/target.py
@@ -100,1 +100,1 @@
-nonexistent
+new
```
"""
    impl = GemmaLocalImplementer()
    with patch(
        "orchestrator.agents.plugins.implementer_gemma_local.requests.post",
    ) as mock_post:
        mock_post.return_value.status_code = 200
        mock_post.return_value.json.return_value = _mock_vllm(bad_patch)
        mock_post.return_value.raise_for_status = lambda: None

        result = impl.run(task_path, {"task_id": "123"})

    assert result.success is False
    assert "apply error" in (result.error or "")
    # Working tree unchanged — target.py still has original content
    assert target.read_text() == "original line\n"


def test_run_rollback_deletes_untracked_created_file(
    temp_repo: Path, mock_plugin_repo: Path,
):
    """When apply fails AFTER a Create succeeded, rollback must delete
    the untracked file (not just git-checkout, which is a no-op for
    untracked files)."""
    # One initial commit so the repo has HEAD
    (temp_repo / "README").write_text("readme\n")
    subprocess.run(
        ["git", "add", "README"],
        cwd=temp_repo, check=True, capture_output=True,
    )
    subprocess.run(
        ["git", "commit", "-m", "init"],
        cwd=temp_repo, check=True, capture_output=True,
    )

    task_path = temp_repo / "task.md"
    task_path.write_text("task")

    # Create succeeds; Patch fails (line 100 doesn't exist in README).
    # Rollback should delete the newly-created untracked file.
    mixed_directions = """---
task_id: 123
commit_subject: feat: x
---

## Create: new_thing.py
```python
print("x")
```

## Patch: README
```diff
--- a/README
+++ b/README
@@ -100,1 +100,1 @@
-nonexistent
+new
```
"""
    impl = GemmaLocalImplementer()
    with patch(
        "orchestrator.agents.plugins.implementer_gemma_local.requests.post",
    ) as mock_post:
        mock_post.return_value.status_code = 200
        mock_post.return_value.json.return_value = _mock_vllm(mixed_directions)
        mock_post.return_value.raise_for_status = lambda: None

        result = impl.run(task_path, {"task_id": "123"})

    assert result.success is False
    assert "apply error" in (result.error or "")
    # The Create's file was rolled back (deleted)
    assert not (temp_repo / "new_thing.py").exists()
    # README was never modified
    assert (temp_repo / "README").read_text() == "readme\n"


def test_run_task_md_not_found_returns_failure(
    temp_repo: Path, mock_plugin_repo: Path,
):
    impl = GemmaLocalImplementer()
    result = impl.run(temp_repo / "nope.md", {"task_id": "x"})
    assert result.success is False
    assert "not found" in (result.error or "")
