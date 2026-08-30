"""Tests for the repo discovery + filesystem browse API.

Both endpoints are read-only; tests use ``tmp_path`` + ``monkeypatch`` to
isolate from the operator's real ~/Desktop.
"""
from __future__ import annotations

import json


from orchestrator.dashboard_api import repos as repos_api


# ── discover ─────────────────────────────────────────────────────────


def _seed_git_dir(parent, name):
    """Create ``parent/name/.git`` so it looks like a real repo."""
    repo = parent / name
    (repo / ".git").mkdir(parents=True)
    return repo


def test_discover_finds_depth_1_repo(tmp_path, monkeypatch):
    monkeypatch.setattr(repos_api, "_DISCOVER_ROOTS", (tmp_path,))
    _seed_git_dir(tmp_path, "alpha")
    (tmp_path / "not-a-repo").mkdir()  # ignored

    status, _, body = repos_api.discover()
    data = json.loads(body)

    assert status == 200
    names = [r["name"] for r in data["repos"]]
    assert names == ["alpha"]
    assert data["repos"][0]["path"].endswith("/alpha")


def test_discover_finds_depth_2_repo(tmp_path, monkeypatch):
    monkeypatch.setattr(repos_api, "_DISCOVER_ROOTS", (tmp_path,))
    grouping = tmp_path / "work"
    grouping.mkdir()
    _seed_git_dir(grouping, "beta")

    status, _, body = repos_api.discover()
    data = json.loads(body)

    assert status == 200
    names = [r["name"] for r in data["repos"]]
    assert names == ["work/beta"]


def test_discover_dedupes_when_a_repo_is_both_depth_1_and_2(
    tmp_path, monkeypatch,
):
    """If two _DISCOVER_ROOTS resolve to the same repo, return it once."""
    other = tmp_path / "other"
    other.mkdir()
    repo = _seed_git_dir(other, "shared")
    monkeypatch.setattr(
        repos_api, "_DISCOVER_ROOTS", (other, other),
    )

    status, _, body = repos_api.discover()
    data = json.loads(body)

    assert status == 200
    paths = [r["path"] for r in data["repos"]]
    assert paths.count(str(repo.resolve())) == 1


def test_discover_skips_missing_roots(tmp_path, monkeypatch):
    """A non-existent root in _DISCOVER_ROOTS is silently skipped."""
    real = tmp_path / "real"
    real.mkdir()
    _seed_git_dir(real, "gamma")
    monkeypatch.setattr(
        repos_api, "_DISCOVER_ROOTS",
        (real, tmp_path / "does-not-exist"),
    )

    status, _, body = repos_api.discover()
    data = json.loads(body)

    assert status == 200
    assert [r["name"] for r in data["repos"]] == ["gamma"]
    assert str(real) in data["scanned"]
    assert str(tmp_path / "does-not-exist") not in data["scanned"]


def test_discover_empty_when_no_repos(tmp_path, monkeypatch):
    monkeypatch.setattr(repos_api, "_DISCOVER_ROOTS", (tmp_path,))
    (tmp_path / "regular-dir").mkdir()

    status, _, body = repos_api.discover()
    data = json.loads(body)

    assert status == 200
    assert data["repos"] == []
    assert data["scanned"] == [str(tmp_path)]


# ── list_directory ───────────────────────────────────────────────────


def test_list_directory_returns_only_dirs(tmp_path):
    (tmp_path / "child-dir").mkdir()
    (tmp_path / "child-file.txt").write_text("hi")

    status, _, body = repos_api.list_directory(str(tmp_path))
    data = json.loads(body)

    assert status == 200
    assert [e["name"] for e in data["entries"]] == ["child-dir"]
    assert data["entries"][0]["is_git"] is False
    assert data["entries"][0]["type"] == "dir"


def test_list_directory_can_include_files(tmp_path):
    (tmp_path / "child-dir").mkdir()
    (tmp_path / "child-file.txt").write_text("hi")

    status, _, body = repos_api.list_directory(str(tmp_path), include_files=True)
    data = json.loads(body)

    assert status == 200
    by_name = {e["name"]: e for e in data["entries"]}
    assert by_name["child-dir"]["type"] == "dir"
    assert by_name["child-file.txt"]["type"] == "file"


def test_list_directory_can_recurse_with_files(tmp_path):
    nested = tmp_path / "a" / "b"
    nested.mkdir(parents=True)
    (nested / "deep.py").write_text("x")

    status, _, body = repos_api.list_directory(
        str(tmp_path), include_files=True, recursive=True,
    )
    data = json.loads(body)

    assert status == 200
    assert any(e["path"].endswith("deep.py") for e in data["entries"])


def test_list_directory_marks_git_dirs(tmp_path):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (tmp_path / "plain").mkdir()

    status, _, body = repos_api.list_directory(str(tmp_path))
    data = json.loads(body)

    assert status == 200
    by_name = {e["name"]: e for e in data["entries"]}
    assert by_name["repo"]["is_git"] is True
    assert by_name["plain"]["is_git"] is False
    assert data["is_git"] is False  # tmp_path itself is not a repo


def test_list_directory_reports_self_is_git(tmp_path):
    (tmp_path / ".git").mkdir()
    status, _, body = repos_api.list_directory(str(tmp_path))
    data = json.loads(body)

    assert status == 200
    assert data["is_git"] is True


def test_list_directory_returns_parent(tmp_path):
    child = tmp_path / "deep"
    child.mkdir()
    status, _, body = repos_api.list_directory(str(child))
    data = json.loads(body)

    assert status == 200
    assert data["parent"] == str(tmp_path)


def test_list_directory_rejects_relative_path():
    status, _, body = repos_api.list_directory("relative/path")
    data = json.loads(body)
    assert status == 400
    assert "absolute" in data["error"]


def test_list_directory_rejects_missing_param():
    status, _, body = repos_api.list_directory(None)
    data = json.loads(body)
    assert status == 400
    assert "required" in data["error"]


def test_list_directory_404_on_nonexistent(tmp_path):
    status, _, body = repos_api.list_directory(str(tmp_path / "no-such-dir"))
    assert status == 404


def test_list_directory_400_on_file_target(tmp_path):
    f = tmp_path / "file.txt"
    f.write_text("x")
    status, _, body = repos_api.list_directory(str(f))
    data = json.loads(body)
    assert status == 400
    assert "not a directory" in data["error"]


def test_list_directory_resolves_traversal(tmp_path):
    """``foo/../foo`` normalizes to ``foo`` — no error, no escape."""
    target = tmp_path / "foo"
    target.mkdir()
    weird = f"{target}/../foo"
    status, _, body = repos_api.list_directory(weird)
    data = json.loads(body)
    assert status == 200
    assert data["path"] == str(target.resolve())
