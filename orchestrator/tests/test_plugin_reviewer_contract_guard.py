"""Tests for the contract_guard reviewer plugin.

The plugin is exercised end-to-end in the contract-guarded-refactor graph
against ai-pitlane's MCP tool surface. These unit tests validate the same
mechanics deterministically, without an LLM or the full graph runtime:

  1. The redo path fires when an overlay drifts from the golden fixture.
  2. The accept path fires when the overlay matches.
  3. The blocked path fires when no files_touched are routed in.
  4. _derive_staged_roots walks both bare ImplementerResult and
     ForEachResultBatch upstreams (the foreach-aware fix from CQ-1 S5a).
  5. Multi-root overlay (chunked refactor) unions chunks and detects
     drift in any chunk.
"""
from __future__ import annotations

from pathlib import Path

from orchestrator.agents.plugins import reviewer_contract_guard  # noqa: F401
from orchestrator.agents.plugins.reviewer_contract_guard import (
    ContractGuardReviewer,
    _derive_staged_roots,
)
from orchestrator.agents.protocols import ImplementerResult
from orchestrator.modes.graph_runtime import NodeOutput
from orchestrator.agents.protocols import (
    ForEachItem,
    ForEachItemResult,
    ForEachResultBatch,
)


GOLDEN_SURFACE = '{"tool_count": 2, "tools": {"alpha": [], "beta": []}}\n'
DRIFTED_SURFACE = '{"tool_count": 2, "tools": {"alpha": [], "beta_v2": []}}\n'


def _build_repo(tmp_path: Path, surface: str) -> Path:
    """Create a minimal repo: SURFACE.txt + golden fixture."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "SURFACE.txt").write_text(surface, encoding="utf-8")
    contracts = repo / "ai-queue" / "contracts"
    contracts.mkdir(parents=True)
    (contracts / "surface.golden.json").write_text(GOLDEN_SURFACE, encoding="utf-8")
    return repo


def _stage(repo: Path, slice_id: str, surface: str) -> Path:
    """Pre-stage a SURFACE.txt under ai-queue/staged/<slice_id>/."""
    staged = repo / "ai-queue" / "staged" / slice_id
    staged.mkdir(parents=True)
    (staged / "SURFACE.txt").write_text(surface, encoding="utf-8")
    return staged


def _make_reviewer(repo: Path) -> ContractGuardReviewer:
    return ContractGuardReviewer(
        contract_command=["cat", "SURFACE.txt"],
        cwd=str(repo),
        fixture_path="ai-queue/contracts/surface.golden.json",
        timeout_s=10,
        auto_baseline=False,
        diff_max_bytes=4000,
    )


def _wrap(impl: ImplementerResult, node_id: str = "impl") -> NodeOutput:
    return NodeOutput(node_id=node_id, role="implementer", kind="x", output=impl)


def test_review_with_inputs_emits_redo_on_overlay_drift(tmp_path: Path) -> None:
    repo = _build_repo(tmp_path, GOLDEN_SURFACE)
    staged = _stage(repo, "drift_slice", DRIFTED_SURFACE)
    impl = ImplementerResult(success=True, files_touched=[staged / "SURFACE.txt"])

    verdict = _make_reviewer(repo).review_with_inputs(
        head_sha="HEAD",
        task_md_path=Path("/dev/null"),
        scan_results=None,
        inputs={"impl": _wrap(impl)},
    )

    assert verdict.verdict == "redo"
    assert "drift detected" in verdict.reason
    # Diff body should name both sides of the rename.
    assert '"beta"' in verdict.reason
    assert '"beta_v2"' in verdict.reason


def test_review_with_inputs_emits_accept_when_overlay_matches_golden(tmp_path: Path) -> None:
    repo = _build_repo(tmp_path, GOLDEN_SURFACE)
    staged = _stage(repo, "noop_slice", GOLDEN_SURFACE)
    impl = ImplementerResult(success=True, files_touched=[staged / "SURFACE.txt"])

    verdict = _make_reviewer(repo).review_with_inputs(
        head_sha="HEAD",
        task_md_path=Path("/dev/null"),
        scan_results=None,
        inputs={"impl": _wrap(impl)},
    )

    assert verdict.verdict == "accept"
    assert "surface matches" in verdict.reason


def test_review_with_inputs_blocked_without_files_touched(tmp_path: Path) -> None:
    repo = _build_repo(tmp_path, GOLDEN_SURFACE)
    impl = ImplementerResult(success=True, files_touched=[])

    verdict = _make_reviewer(repo).review_with_inputs(
        head_sha="HEAD",
        task_md_path=Path("/dev/null"),
        scan_results=None,
        inputs={"impl": _wrap(impl)},
    )

    assert verdict.verdict == "blocked"
    assert "no staged files to overlay" in verdict.reason


def test_derive_staged_roots_walks_foreach_result_batch(tmp_path: Path) -> None:
    """Step 6 lock-in: the foreach-aware overlay fix from S5a round 7."""
    repo = _build_repo(tmp_path, GOLDEN_SURFACE)
    staged_a = _stage(repo, "slice__chunk00", GOLDEN_SURFACE)
    staged_b = _stage(repo, "slice__chunk01", DRIFTED_SURFACE)
    impl_a = ImplementerResult(success=True, files_touched=[staged_a / "SURFACE.txt"])
    impl_b = ImplementerResult(success=True, files_touched=[staged_b / "SURFACE.txt"])

    batch = ForEachResultBatch(
        node_id="impl",
        source_batch="planner",
        results=[
            ForEachItemResult(item=ForEachItem(index=0, value=None), output=impl_a),
            ForEachItemResult(item=ForEachItem(index=1, value=None), output=impl_b),
        ],
    )
    upstream = NodeOutput(node_id="impl", role="implementer", kind="x", output=batch)

    roots = _derive_staged_roots({"impl": upstream}, repo)

    assert roots == [staged_a, staged_b]


def test_review_with_inputs_overlays_all_foreach_chunks(tmp_path: Path) -> None:
    """Drift in any chunk of a foreach fan-out trips the gate."""
    repo = _build_repo(tmp_path, GOLDEN_SURFACE)
    staged_a = _stage(repo, "slice__chunk00", GOLDEN_SURFACE)
    staged_b = _stage(repo, "slice__chunk01", DRIFTED_SURFACE)
    impl_a = ImplementerResult(success=True, files_touched=[staged_a / "SURFACE.txt"])
    impl_b = ImplementerResult(success=True, files_touched=[staged_b / "SURFACE.txt"])
    batch = ForEachResultBatch(
        node_id="impl",
        source_batch="planner",
        results=[
            ForEachItemResult(item=ForEachItem(index=0, value=None), output=impl_a),
            ForEachItemResult(item=ForEachItem(index=1, value=None), output=impl_b),
        ],
    )

    verdict = _make_reviewer(repo).review_with_inputs(
        head_sha="HEAD",
        task_md_path=Path("/dev/null"),
        scan_results=None,
        inputs={"impl": NodeOutput(node_id="impl", role="implementer", kind="x", output=batch)},
    )

    # Later root wins on path conflict — chunk01's drifted file overlays
    # chunk00's clean copy. Verdict should be redo.
    assert verdict.verdict == "redo"
    assert "overlay of 2 staged file(s)" in verdict.reason
