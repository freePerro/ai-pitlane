"""Deterministic tests for primitive_finalizer.

Cover:
  - lands files when gate_contract verdict is "accept"
  - skips when verdict is "redo" / "blocked" / missing (no error, just skip)
  - blocks when no Verdict at all in upstream (wiring bug)
  - discovers staged_root from upstream files_touched
  - explicit staged_root config overrides discovery
  - cleanup removes staging dir on success
  - cleanup=false leaves staging dir intact
  - identical pre-existing dest is a no-op (files_unchanged)
  - differing pre-existing dest is overwritten (files_overwritten)
  - copy preserves nested directory structure
  - missing staged_root errors out
  - empty staged_root errors out
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from orchestrator.agents.plugins.primitive_finalizer import FinalizerPrimitive


# ── upstream test doubles ─────────────────────────────────────────────


@dataclass
class _Verdict:
    verdict: str
    reason: str = ""


@dataclass
class _Wrap:
    output: object


@dataclass
class _ImplOut:
    files_touched: list = field(default_factory=list)
    ok: bool = True


def _accept(reason: str = "contract_guard: ok") -> _Wrap:
    return _Wrap(output=_Verdict(verdict="accept", reason=reason))


def _files_touched_wrap(paths: list[Path]) -> _Wrap:
    return _Wrap(output={"files_touched": [str(p) for p in paths], "ok": True})


# ── helpers ───────────────────────────────────────────────────────────


def _stage(staging_root: Path, slice_id: str, rel_paths: dict[str, str]) -> Path:
    """Create a staged slice dir with files at given relative paths."""
    root = staging_root / slice_id
    for rel, content in rel_paths.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
    return root


def _setup(tmp_path: Path) -> tuple[Path, Path]:
    repo = tmp_path / "repo"
    repo.mkdir()
    staging = repo / "ai-queue" / "staged"
    staging.mkdir(parents=True)
    return repo, staging


# ── happy path ────────────────────────────────────────────────────────


def test_lands_files_on_accept(tmp_path: Path):
    repo, staging = _setup(tmp_path)
    staged = _stage(staging, "s1", {"orchestrator/mcp_tools/_helpers.py": "print('hi')\n"})

    p = FinalizerPrimitive(repo_path=str(repo))
    inputs = {
        "gate_contract": _accept(),
        "imports_inferrer": _files_touched_wrap(
            [staged / "orchestrator/mcp_tools/_helpers.py"]
        ),
    }
    out = p.run(inputs, None, {})

    assert out["ok"] is True, out
    assert out["files_moved"] == 1
    assert out["files_overwritten"] == []
    assert out["files_unchanged"] == []
    landed = repo / "orchestrator/mcp_tools/_helpers.py"
    assert landed.read_text() == "print('hi')\n"
    # Cleanup removed the staging dir
    assert not staged.exists()
    assert out["cleanup_performed"] is True


def test_preserves_nested_dirs(tmp_path: Path):
    repo, staging = _setup(tmp_path)
    staged = _stage(staging, "s1", {
        "a/b/c/x.py": "x\n",
        "a/y.py": "y\n",
        "z.py": "z\n",
    })
    p = FinalizerPrimitive(repo_path=str(repo))
    out = p.run(
        {"gc": _accept(), "ii": _files_touched_wrap([staged / "z.py"])},
        None, {},
    )
    assert out["ok"], out
    assert (repo / "a/b/c/x.py").read_text() == "x\n"
    assert (repo / "a/y.py").read_text() == "y\n"
    assert (repo / "z.py").read_text() == "z\n"
    assert out["files_moved"] == 3


# ── skip semantics (gate did not accept) ──────────────────────────────


def test_skips_on_redo(tmp_path: Path):
    repo, staging = _setup(tmp_path)
    staged = _stage(staging, "s1", {"f.py": "x\n"})
    p = FinalizerPrimitive(repo_path=str(repo))
    out = p.run(
        {"gc": _Wrap(output=_Verdict(verdict="redo", reason="contract_guard: drift"))},
        None, {},
    )
    assert out["ok"] is True
    assert out["success"] is True
    assert out["files_moved"] == 0
    assert "redo" in out["skipped_reason"]
    # Staging dir untouched
    assert staged.exists()
    # Nothing landed
    assert not (repo / "f.py").exists()


def test_skips_on_blocked(tmp_path: Path):
    repo, _ = _setup(tmp_path)
    p = FinalizerPrimitive(repo_path=str(repo))
    out = p.run(
        {"gc": _Wrap(output=_Verdict(verdict="blocked", reason="contract_guard: nope"))},
        None, {},
    )
    assert out["ok"] is True
    assert "blocked" in out["skipped_reason"]


def test_blocks_when_no_verdict_in_upstream(tmp_path: Path):
    repo, _ = _setup(tmp_path)
    p = FinalizerPrimitive(repo_path=str(repo))
    out = p.run({"some_node": _Wrap(output={"foo": "bar"})}, None, {})
    assert out["ok"] is False
    assert "Verdict" in out["error"] or "verdict" in out["error"]


# ── staged_root discovery ─────────────────────────────────────────────


def test_explicit_staged_root_overrides_discovery(tmp_path: Path):
    repo, staging = _setup(tmp_path)
    staged_a = _stage(staging, "alpha", {"a.py": "A\n"})
    _stage(staging, "beta", {"b.py": "B\n"})
    p = FinalizerPrimitive(repo_path=str(repo), staged_root=str(staged_a))
    out = p.run(
        {"gc": _accept(),
         "ii": _files_touched_wrap([staging / "beta/b.py"])},
        None, {},
    )
    assert out["ok"], out
    assert (repo / "a.py").exists()
    assert not (repo / "b.py").exists()


def test_discovers_staged_root_from_files_touched(tmp_path: Path):
    repo, staging = _setup(tmp_path)
    staged = _stage(staging, "myslice", {"x.py": "x\n", "y.py": "y\n"})
    p = FinalizerPrimitive(repo_path=str(repo))
    out = p.run(
        {"gc": _accept(),
         "ii": _files_touched_wrap([staged / "x.py"])},
        None, {},
    )
    assert out["ok"], out
    assert out["staged_root"] == str(staged)
    assert (repo / "x.py").exists()
    assert (repo / "y.py").exists()


def test_blocks_when_no_files_touched_and_no_explicit_root(tmp_path: Path):
    repo, _ = _setup(tmp_path)
    p = FinalizerPrimitive(repo_path=str(repo))
    out = p.run({"gc": _accept()}, None, {})
    assert out["ok"] is False
    assert "staged_root" in out["error"]


# ── pre-existing destinations ─────────────────────────────────────────


def test_identical_dest_is_unchanged(tmp_path: Path):
    repo, staging = _setup(tmp_path)
    staged = _stage(staging, "s1", {"f.py": "same\n"})
    dest = repo / "f.py"
    dest.write_text("same\n")
    p = FinalizerPrimitive(repo_path=str(repo), cleanup=False)
    out = p.run(
        {"gc": _accept(), "ii": _files_touched_wrap([staged / "f.py"])},
        None, {},
    )
    assert out["ok"], out
    assert out["files_unchanged"] == ["f.py"]
    assert out["files_moved"] == 0
    assert out["files_overwritten"] == []


def test_differing_dest_is_overwritten(tmp_path: Path):
    repo, staging = _setup(tmp_path)
    staged = _stage(staging, "s1", {"f.py": "new\n"})
    dest = repo / "f.py"
    dest.write_text("old\n")
    p = FinalizerPrimitive(repo_path=str(repo))
    out = p.run(
        {"gc": _accept(), "ii": _files_touched_wrap([staged / "f.py"])},
        None, {},
    )
    assert out["ok"], out
    assert out["files_overwritten"] == ["f.py"]
    assert out["files_moved"] == 1
    assert dest.read_text() == "new\n"


# ── cleanup ──────────────────────────────────────────────────────────


def test_cleanup_false_leaves_staging_intact(tmp_path: Path):
    repo, staging = _setup(tmp_path)
    staged = _stage(staging, "s1", {"f.py": "x\n"})
    p = FinalizerPrimitive(repo_path=str(repo), cleanup=False)
    out = p.run(
        {"gc": _accept(), "ii": _files_touched_wrap([staged / "f.py"])},
        None, {},
    )
    assert out["ok"], out
    assert staged.exists()
    assert (staged / "f.py").exists()
    assert out["cleanup_performed"] is False


# ── error paths ──────────────────────────────────────────────────────


def test_errors_when_explicit_staged_root_missing(tmp_path: Path):
    repo, _ = _setup(tmp_path)
    p = FinalizerPrimitive(
        repo_path=str(repo),
        staged_root=str(tmp_path / "does_not_exist"),
    )
    out = p.run({"gc": _accept()}, None, {})
    assert out["ok"] is False
    assert "staged_root" in out["error"]


def test_errors_when_staged_root_empty(tmp_path: Path):
    repo, staging = _setup(tmp_path)
    empty = staging / "s1"
    empty.mkdir()
    p = FinalizerPrimitive(repo_path=str(repo), staged_root=str(empty))
    out = p.run({"gc": _accept()}, None, {})
    assert out["ok"] is False
    assert "no files" in out["error"]


def test_repo_path_required():
    import pytest
    with pytest.raises(ValueError):
        FinalizerPrimitive(repo_path="")


# ── integration: multi-implementer (consensus shape) ─────────────────


def test_picks_first_nonempty_root_when_multiple_present(tmp_path: Path):
    """When both impl_3090 and impl_5060 produced staging dirs (consensus
    accepted, byte-equal), finalizer picks the first non-empty one."""
    repo, staging = _setup(tmp_path)
    staged_3090 = _stage(staging, "s__3090", {"f.py": "same\n"})
    staged_5060 = _stage(staging, "s__5060", {"f.py": "same\n"})

    p = FinalizerPrimitive(repo_path=str(repo))
    out = p.run({
        "gc": _accept(),
        "ii_3090": _files_touched_wrap([staged_3090 / "f.py"]),
        "ii_5060": _files_touched_wrap([staged_5060 / "f.py"]),
    }, None, {})

    assert out["ok"], out
    assert out["files_moved"] == 1
    # First-discovered root wins
    assert out["staged_root"] == str(staged_3090)
    # cleanup only removed the chosen root
    assert not staged_3090.exists()
    assert staged_5060.exists()
