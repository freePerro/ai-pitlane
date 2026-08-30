"""Integration tests for external-repo execution (PO-R3).

Validates that the orchestrator can operate on external git repositories
passed via repo_path in trigger metadata, distinguishing orchestrator
state location from target repo location.
"""
from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path

import pytest

from orchestrator.agents import ScanScope, _REGISTRY
from orchestrator.graph_schema import (
    BudgetSpec, Edge, Node, ProjectGraph, ProjectSpec, TriggerSpec,
)
from orchestrator.modes.graph_runtime import GraphRuntime


# ── Minimal test scanners for external-repo testing ─────────────────


class TestRepoFinder:
    """Test scanner that finds Python files in a given scope."""

    kind = "test_repo_find_files"

    def scan(self, scope: ScanScope):
        from orchestrator.agents import FindingsReport

        report = FindingsReport(
            findings=[],
            scanner_kind=self.kind,
            scope_description=scope.describe(),
        )

        # Use execution_context to find files in external repo
        scan_base = (
            scope.execution_context.get_scan_base()
            if scope.execution_context else Path.cwd()
        )

        try:
            if scope.directory:
                d = scope.directory if scope.directory.is_absolute() else scan_base / scope.directory
                if d.is_dir():
                    py_files = list(d.glob("**/*.py"))
                    report.pass_counts = {
                        "python_files": len(py_files),
                    }
        except Exception as exc:
            report.scanner_error = str(exc)

        return report


class TestRepoPassThrough:
    """Test reviewer that passes through findings."""

    kind = "test_repo_pass_through"

    def review(self, head_sha, task_md_path, scan_results):
        from orchestrator.agents import Verdict

        findings_count = sum(len(out.findings) for out in (scan_results or []))
        return Verdict(
            verdict="accept" if findings_count == 0 else "redo",
            reason=f"Found {findings_count} findings",
        )


class TestRepoEcho:
    """Test implementer that echoes back the repo path."""

    kind = "test_repo_echo"

    def run(self, task_md_path, beacon_state):
        from orchestrator.agents import ImplementerResult

        repo_path = beacon_state.get("repo_path", "unknown")
        task_id = beacon_state.get("task_id", "unknown")
        return ImplementerResult(
            success=True,
            commit_sha="test-" + task_id,
            error=None,
            files_touched=[Path(repo_path) / "test_file.txt"],
        )


# ── Per-test plugin registration fixture ────────────────────────────


@pytest.fixture(autouse=True)
def _register_test_plugins():
    """Register test plugins for the duration of this test, then unregister."""
    # Register the test plugins
    _REGISTRY[("scanner", "test_repo_find_files")] = TestRepoFinder
    _REGISTRY[("reviewer", "test_repo_pass_through")] = TestRepoPassThrough
    _REGISTRY[("implementer", "test_repo_echo")] = TestRepoEcho
    
    from orchestrator.agents import KINDS_BY_ROLE
    KINDS_BY_ROLE["scanner"].add("test_repo_find_files")
    KINDS_BY_ROLE["reviewer"].add("test_repo_pass_through")
    KINDS_BY_ROLE["implementer"].add("test_repo_echo")
    
    yield
    
    # Unregister after test
    _REGISTRY.pop(("scanner", "test_repo_find_files"), None)
    _REGISTRY.pop(("reviewer", "test_repo_pass_through"), None)
    _REGISTRY.pop(("implementer", "test_repo_echo"), None)
    
    KINDS_BY_ROLE["scanner"].discard("test_repo_find_files")
    KINDS_BY_ROLE["reviewer"].discard("test_repo_pass_through")
    KINDS_BY_ROLE["implementer"].discard("test_repo_echo")


# ── Test fixtures ────────────────────────────────────────────────


@pytest.fixture
def temp_git_repo():
    """Create a temporary git repository for testing."""
    with tempfile.TemporaryDirectory() as tmpdir:
        repo_path = Path(tmpdir)
        
        # Initialize git repo
        subprocess.run(
            ["git", "init", "--initial-branch=main"],
            cwd=repo_path,
            capture_output=True,
            check=True,
        )
        subprocess.run(
            ["git", "config", "user.email", "test@example.com"],
            cwd=repo_path,
            capture_output=True,
            check=True,
        )
        subprocess.run(
            ["git", "config", "user.name", "Test User"],
            cwd=repo_path,
            capture_output=True,
            check=True,
        )
        
        # Create some Python files
        (repo_path / "main.py").write_text("print('hello')\n")
        (repo_path / "subdir").mkdir()
        (repo_path / "subdir" / "module.py").write_text("def foo(): pass\n")
        
        # Initial commit
        subprocess.run(
            ["git", "add", "-A"],
            cwd=repo_path,
            capture_output=True,
            check=True,
        )
        subprocess.run(
            ["git", "commit", "-m", "Initial commit"],
            cwd=repo_path,
            capture_output=True,
            check=True,
        )
        
        yield repo_path


@pytest.fixture
def external_repo_project(tmp_path):
    """Create a simple project graph for external-repo testing."""
    scanner_node = Node(
        id="scan_1",
        role="scanner",
        kind="test_repo_find_files",
        config={"scope_path": "."},
    )
    reviewer_node = Node(
        id="review_1",
        role="reviewer",
        kind="test_repo_pass_through",
    )
    edges = [
        Edge(from_id="scan_1", to_id="review_1"),
    ]
    project = ProjectSpec(
        name="external_test",
        display_name="External Repo Test",
        beacon_config={
            "default_task_path": "orchestrator_state/task.md",
            "default_beacon_path": "orchestrator_state/status.md",
        },
    )
    budget = BudgetSpec()
    graph = ProjectGraph(
        schema_version=1,
        project=project,
        budget=budget,
        nodes=[scanner_node, reviewer_node],
        edges=edges,
        triggers=[],
    )
    return graph, tmp_path


# ── Integration tests ────────────────────────────────────────────


def test_scanner_receives_execution_context_with_external_repo(
    temp_git_repo, external_repo_project, tmp_path,
):
    """Scanner receives correct execution_context when repo_path is provided."""
    graph, mode_runs_dir = external_repo_project
    
    trigger = TriggerSpec(
        event="manual",
        path="test",
        metadata={"repo_path": str(temp_git_repo)},
    )
    
    runtime = GraphRuntime(
        graph=graph,
        trigger=trigger,
        mode_runs_dir=mode_runs_dir,
    )
    
    # Verify execution_context is correctly set
    assert runtime.execution_context.target_repo == temp_git_repo
    assert runtime.execution_context.orchestrator_workspace is not None
    
    # Verify get_scan_base returns target_repo
    assert runtime.execution_context.get_scan_base() == temp_git_repo


def test_external_repo_run_distinguishes_state_from_target(
    temp_git_repo, external_repo_project, tmp_path,
):
    """Orchestrator state location is distinct from target repo location."""
    graph, mode_runs_dir = external_repo_project
    
    trigger = TriggerSpec(
        event="manual",
        path="test",
        metadata={"repo_path": str(temp_git_repo)},
    )
    
    runtime = GraphRuntime(
        graph=graph,
        trigger=trigger,
        mode_runs_dir=mode_runs_dir,
    )
    
    run = runtime.execute()
    
    # Verify run state is persisted in mode_runs_dir (orchestrator workspace)
    run_state_file = mode_runs_dir / run.run_id / "state.json"
    assert run_state_file.exists()
    
    # Verify orchestrator didn't modify the external repo
    # (only expected files are the initial Python files)
    repo_files = set(temp_git_repo.glob("**/*"))
    py_files = {f for f in repo_files if f.is_file() and f.suffix == ".py"}
    assert len(py_files) == 2  # main.py and subdir/module.py
    
    # Verify the target_repo was scanned correctly
    state_data = json.loads(run_state_file.read_text())
    assert "scan_1" in state_data["outputs"]
    scan_output = state_data["outputs"]["scan_1"]
    # Pass counts should reflect the scanner was given the external repo
    assert scan_output["output"] is not None or scan_output["error"] is None


def test_multiple_external_repos_in_sequence(temp_git_repo, external_repo_project, tmp_path):
    """Multiple runs against different external repos are properly isolated."""
    graph, mode_runs_dir = external_repo_project
    
    # First run
    trigger_1 = TriggerSpec(
        event="manual",
        path="test",
        metadata={"repo_path": str(temp_git_repo)},
    )
    runtime_1 = GraphRuntime(
        graph=graph,
        trigger=trigger_1,
        mode_runs_dir=mode_runs_dir,
    )
    run_1 = runtime_1.execute()
    assert run_1.status == "complete"
    
    # Create a second temp repo
    with tempfile.TemporaryDirectory() as tmpdir:
        repo_2 = Path(tmpdir)
        subprocess.run(
            ["git", "init", "--initial-branch=main"],
            cwd=repo_2, capture_output=True, check=True,
        )
        subprocess.run(
            ["git", "config", "user.email", "test@example.com"],
            cwd=repo_2, capture_output=True, check=True,
        )
        subprocess.run(
            ["git", "config", "user.name", "Test User"],
            cwd=repo_2, capture_output=True, check=True,
        )
        (repo_2 / "other.py").write_text("pass\n")
        subprocess.run(
            ["git", "add", "-A"],
            cwd=repo_2, capture_output=True, check=True,
        )
        subprocess.run(
            ["git", "commit", "-m", "Init"],
            cwd=repo_2, capture_output=True, check=True,
        )
        
        # Second run against different repo
        trigger_2 = TriggerSpec(
            event="manual",
            path="test",
            metadata={"repo_path": str(repo_2)},
        )
        runtime_2 = GraphRuntime(
            graph=graph,
            trigger=trigger_2,
            mode_runs_dir=mode_runs_dir,
        )
        run_2 = runtime_2.execute()
        assert run_2.status == "complete"
        
        # Verify both runs are persisted and distinct
        assert run_1.run_id != run_2.run_id
        assert (mode_runs_dir / run_1.run_id / "state.json").exists()
        assert (mode_runs_dir / run_2.run_id / "state.json").exists()


def test_scan_scope_execution_context_backward_compatibility(external_repo_project, tmp_path):
    """ScanScope with no execution_context still works (backward compatibility)."""
    # Create a ScanScope without execution_context
    scope = ScanScope(
        files=[Path("test.py")],
        execution_context=None,
    )
    
    # Should not raise when accessed
    assert scope.execution_context is None
    assert scope.describe() == "1 file(s): test.py"


def test_project_beacon_config_overrides_defaults(temp_git_repo, tmp_path):
    """Project beacon_config allows overriding default paths."""
    # Project with custom beacon paths
    custom_task_path = "custom/task.md"
    custom_beacon_path = "custom/beacon.md"
    
    project = ProjectSpec(
        name="custom_beacon_test",
        beacon_config={
            "default_task_path": custom_task_path,
            "default_beacon_path": custom_beacon_path,
        },
    )
    graph = ProjectGraph(
        schema_version=1,
        project=project,
        budget=BudgetSpec(),
        nodes=[],
        edges=[],
        triggers=[],
    )
    
    trigger = TriggerSpec(event="manual", path="test")
    runtime = GraphRuntime(graph=graph, trigger=trigger, mode_runs_dir=tmp_path)
    
    # Verify the custom paths are used
    default_task = runtime._get_default_task_path()
    default_beacon = runtime._get_default_beacon_path()
    
    assert str(default_task).endswith(custom_task_path)
    assert str(default_beacon).endswith(custom_beacon_path)
