"""Tests for the diff_consensus reviewer plugin.

The reviewer compares two implementer staged outputs byte-for-byte and
emits accept/redo/blocked. These tests cover the four shapes of input:
  - both succeed and agree on every file → accept
  - both succeed but disagree on file content → redo + diff body
  - both succeed but one produced a file the other didn't → redo + asymmetry
  - one (or both) errored, or only one upstream wired → blocked
"""
from __future__ import annotations

from pathlib import Path

from orchestrator.agents.plugins import reviewer_diff_consensus  # noqa: F401
from orchestrator.agents.plugins.reviewer_diff_consensus import (
    DiffConsensusReviewer,
)
from orchestrator.agents.protocols import ImplementerResult
from orchestrator.modes.graph_runtime import NodeOutput


def _stage(tmp_path: Path, slice_id: str, files: dict[str, str]) -> Path:
    """Create ai-queue/staged/<slice_id>/ with the given relative files."""
    root = tmp_path / "ai-queue" / "staged" / slice_id
    root.mkdir(parents=True)
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return root


def _impl(root: Path, files: list[str], success: bool = True, error: str | None = None) -> ImplementerResult:
    return ImplementerResult(
        success=success,
        error=error,
        files_touched=[root / f for f in files],
    )


def _wrap(impl: ImplementerResult, node_id: str) -> NodeOutput:
    return NodeOutput(node_id=node_id, role="implementer", kind="vllm_staging", output=impl)


def test_accept_when_both_implementers_agree(tmp_path: Path) -> None:
    body = "# helper module\n\ndef foo() -> int:\n    return 1\n"
    root_a = _stage(tmp_path, "slice_3090", {"orchestrator/_helpers.py": body})
    root_b = _stage(tmp_path, "slice_5060", {"orchestrator/_helpers.py": body})

    verdict = DiffConsensusReviewer().review_with_inputs(
        head_sha="HEAD",
        task_md_path=Path("/dev/null"),
        scan_results=None,
        inputs={
            "impl_3090": _wrap(_impl(root_a, ["orchestrator/_helpers.py"]), "impl_3090"),
            "impl_5060": _wrap(_impl(root_b, ["orchestrator/_helpers.py"]), "impl_5060"),
        },
    )

    assert verdict.verdict == "accept"
    assert "agree on 1 file" in verdict.reason
    assert "impl_3090" in verdict.reason
    assert "impl_5060" in verdict.reason


def test_redo_when_implementers_disagree_on_file_content(tmp_path: Path) -> None:
    root_a = _stage(tmp_path, "slice_3090", {
        "orchestrator/_helpers.py": "def foo() -> int:\n    return 1\n",
    })
    root_b = _stage(tmp_path, "slice_5060", {
        "orchestrator/_helpers.py": "def foo() -> int:\n    return 2\n",
    })

    verdict = DiffConsensusReviewer().review_with_inputs(
        head_sha="HEAD",
        task_md_path=Path("/dev/null"),
        scan_results=None,
        inputs={
            "impl_3090": _wrap(_impl(root_a, ["orchestrator/_helpers.py"]), "impl_3090"),
            "impl_5060": _wrap(_impl(root_b, ["orchestrator/_helpers.py"]), "impl_5060"),
        },
    )

    assert verdict.verdict == "redo"
    assert "disagree" in verdict.reason
    assert "files differing in content: 1" in verdict.reason
    # Diff body should show both sides.
    assert "return 1" in verdict.reason
    assert "return 2" in verdict.reason
    assert verdict.redo_scope.startswith("two-LLM disagreement")


def test_redo_when_one_side_produces_extra_file(tmp_path: Path) -> None:
    body = "def foo() -> int:\n    return 1\n"
    root_a = _stage(tmp_path, "slice_3090", {
        "orchestrator/_helpers.py": body,
        "orchestrator/__init__.py": "",
    })
    root_b = _stage(tmp_path, "slice_5060", {
        "orchestrator/_helpers.py": body,
    })

    verdict = DiffConsensusReviewer().review_with_inputs(
        head_sha="HEAD",
        task_md_path=Path("/dev/null"),
        scan_results=None,
        inputs={
            "impl_3090": _wrap(_impl(root_a, ["orchestrator/_helpers.py"]), "impl_3090"),
            "impl_5060": _wrap(_impl(root_b, ["orchestrator/_helpers.py"]), "impl_5060"),
        },
    )

    assert verdict.verdict == "redo"
    assert "files only in impl_3090: 1" in verdict.reason
    assert "files only in impl_5060: 0" in verdict.reason
    assert "orchestrator/__init__.py" in verdict.reason


def test_blocked_when_one_implementer_errored(tmp_path: Path) -> None:
    root_a = _stage(tmp_path, "slice_3090", {"x.py": "ok\n"})
    impl_a = _impl(root_a, ["x.py"])
    impl_b = _impl(root_a, [], success=False, error="vllm timeout after 600s")

    verdict = DiffConsensusReviewer().review_with_inputs(
        head_sha="HEAD",
        task_md_path=Path("/dev/null"),
        scan_results=None,
        inputs={
            "impl_3090": _wrap(impl_a, "impl_3090"),
            "impl_5060": _wrap(impl_b, "impl_5060"),
        },
    )

    assert verdict.verdict == "blocked"
    assert "implementer error" in verdict.reason
    assert "vllm timeout" in verdict.reason


def test_blocked_when_only_one_upstream_implementer(tmp_path: Path) -> None:
    root_a = _stage(tmp_path, "slice_3090", {"x.py": "ok\n"})

    verdict = DiffConsensusReviewer().review_with_inputs(
        head_sha="HEAD",
        task_md_path=Path("/dev/null"),
        scan_results=None,
        inputs={"impl_3090": _wrap(_impl(root_a, ["x.py"]), "impl_3090")},
    )

    assert verdict.verdict == "blocked"
    assert "need 2 implementer outputs" in verdict.reason


def test_exclude_paths_default_skips_meta_json(tmp_path: Path) -> None:
    """meta.json is implementer-side bookkeeping (model, slice_id, generated_at);
    it differs by construction across implementers and must be excluded by
    default — otherwise the consensus gate can never accept."""
    body = "def foo() -> int:\n    return 1\n"
    root_a = _stage(tmp_path, "slice_3090", {
        "_helpers.py": body,
        "meta.json": '{"model": "gemma-26b", "slice_id": "s__3090"}',
    })
    root_b = _stage(tmp_path, "slice_5060", {
        "_helpers.py": body,
        "meta.json": '{"model": "local_5060", "slice_id": "s__5060"}',
    })
    verdict = DiffConsensusReviewer().review_with_inputs(
        head_sha="HEAD", task_md_path=Path("/dev/null"), scan_results=None,
        inputs={
            "impl_3090": _wrap(_impl(root_a, ["_helpers.py"]), "impl_3090"),
            "impl_5060": _wrap(_impl(root_b, ["_helpers.py"]), "impl_5060"),
        },
    )
    assert verdict.verdict == "accept", verdict.reason
    assert "agree on 1 file" in verdict.reason  # meta.json excluded


def test_exclude_paths_supports_glob_patterns(tmp_path: Path) -> None:
    """Graphs add WO-specific exclusions (e.g. '**/__init__.py' when the
    file is just a package marker and trivial differences are tolerable)."""
    body = "def foo() -> int:\n    return 1\n"
    root_a = _stage(tmp_path, "slice_3090", {
        "pkg/_helpers.py": body,
        "pkg/__init__.py": "",
    })
    root_b = _stage(tmp_path, "slice_5060", {
        "pkg/_helpers.py": body,
        "pkg/__init__.py": "# Empty package marker\n",
    })
    verdict = DiffConsensusReviewer(
        exclude_paths=["meta.json", "**/__init__.py"],
    ).review_with_inputs(
        head_sha="HEAD", task_md_path=Path("/dev/null"), scan_results=None,
        inputs={
            "impl_3090": _wrap(_impl(root_a, ["pkg/_helpers.py"]), "impl_3090"),
            "impl_5060": _wrap(_impl(root_b, ["pkg/_helpers.py"]), "impl_5060"),
        },
    )
    assert verdict.verdict == "accept", verdict.reason


def test_exclude_paths_empty_list_keeps_all(tmp_path: Path) -> None:
    """An explicit empty list overrides the default — useful for tests
    that need to exercise the underlying diff machinery on bookkeeping
    files. Confirms exclude_paths=[] is honored, not coerced to default."""
    root_a = _stage(tmp_path, "slice_3090", {"meta.json": "A"})
    root_b = _stage(tmp_path, "slice_5060", {"meta.json": "B"})
    verdict = DiffConsensusReviewer(exclude_paths=[]).review_with_inputs(
        head_sha="HEAD", task_md_path=Path("/dev/null"), scan_results=None,
        inputs={
            "impl_3090": _wrap(_impl(root_a, ["meta.json"]), "impl_3090"),
            "impl_5060": _wrap(_impl(root_b, ["meta.json"]), "impl_5060"),
        },
    )
    assert verdict.verdict == "redo"


def test_vllm_staging_kind_resolves_via_alias() -> None:
    """The staging implementer is registered under both gemma_staging
    (historical) and vllm_staging (neutral) — verify both resolve to
    the same plugin class. The class's ``.kind`` attribute reflects
    only the last decorator applied; what matters operationally is that
    both names route to the same implementation."""
    from orchestrator.agents import resolve
    from orchestrator.agents.plugins import implementer_gemma_staging  # noqa: F401

    a = resolve("implementer", "gemma_staging")
    b = resolve("implementer", "vllm_staging")
    assert type(a) is type(b)
    assert type(a).__name__ == "GemmaStagingImplementer"
