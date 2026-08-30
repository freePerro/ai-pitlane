"""Tests for ProjectRegistry (PO-5a)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

# Force plugin registrations so validate_graph passes at save/load time.
from orchestrator.agents import (  # noqa: F401
    implementer_claude_cli,
    reviewer_local_ai,
    supervisor_deterministic_python,
)
from orchestrator.agents.plugins import (  # noqa: F401
    implementer_gemma_local,
)
from orchestrator.graph_schema import (
    BudgetSpec,
    Edge,
    GraphValidationError,
    Node,
    ProjectGraph,
    ProjectSpec,
    TriggerSpec,
    UIHints,
)
from orchestrator.modes.project_registry import (
    DEFAULT_PROJECT_NAME,
    ProjectNotFoundError,
    ProjectRegistry,
)


@pytest.fixture(autouse=True)
def _ensure_plugins_registered():
    """Re-insert test-relevant plugins into the registry if other tests
    wiped it. Python's import cache prevents @register from re-firing."""
    from orchestrator.agents import (
        _REGISTRY,
        KINDS_BY_ROLE,
    )
    from orchestrator.agents.implementer_claude_cli import (
        ClaudeCliImplementer,
    )
    from orchestrator.agents.plugins.implementer_gemma_local import (
        GemmaLocalImplementer,
    )
    from orchestrator.agents.reviewer_local_ai import (
        LocalAIReviewer,
    )
    from orchestrator.agents.supervisor_deterministic_python import (
        DeterministicPythonSupervisor,
    )

    entries = [
        ("supervisor", "deterministic_python", DeterministicPythonSupervisor),
        ("implementer", "claude_cli", ClaudeCliImplementer),
        ("implementer", "gemma_local", GemmaLocalImplementer),
        ("reviewer", "local_ai", LocalAIReviewer),
    ]
    for role, kind, cls in entries:
        key = (role, kind)
        if key not in _REGISTRY:
            _REGISTRY[key] = cls
            KINDS_BY_ROLE.setdefault(role, set()).add(kind)
    yield


@pytest.fixture
def registry(tmp_path: Path) -> ProjectRegistry:
    return ProjectRegistry(
        projects_dir=tmp_path / "projects",
        active_project_path=tmp_path / "active_project.txt",
    )


def _make_graph(name: str = "test_proj", description: str = "") -> ProjectGraph:
    """Build a minimal valid ProjectGraph for tests. Uses real registered
    plugin kinds so validate_graph passes."""
    return ProjectGraph(
        schema_version=1,
        project=ProjectSpec(
            name=name, display_name="Test", description=description,
        ),
        budget=BudgetSpec(daily_usd_cap=0.0, mode="hard"),
        nodes=[
            Node(
                id="sup", role="supervisor", kind="deterministic_python",
                config={}, ui=UIHints(),
            ),
            Node(
                id="impl", role="implementer", kind="gemma_local",
                config={}, ui=UIHints(),
            ),
            Node(
                id="rev", role="reviewer", kind="local_ai",
                config={}, ui=UIHints(),
            ),
        ],
        edges=[
            Edge(from_id="sup", to_id="impl"),
            Edge(from_id="impl", to_id="rev"),
        ],
        triggers=[
            TriggerSpec(
                event="path_modified",
                path="ai-queue/orchestrator_status/handoff_status.md",
            ),
        ],
    )


def test_list_projects_empty_when_dir_missing(registry: ProjectRegistry):
    assert registry.list_projects() == []


def test_save_and_list_roundtrip(registry: ProjectRegistry):
    registry.save_project(_make_graph("my_project"))
    assert registry.list_projects() == ["my_project"]


def test_save_and_load_roundtrip(registry: ProjectRegistry):
    graph = _make_graph("roundtrip_proj")
    registry.save_project(graph)
    loaded = registry.load_project("roundtrip_proj")
    assert loaded.project.name == "roundtrip_proj"
    assert loaded.project.display_name == "Test"
    assert len(loaded.nodes) == 3
    assert len(loaded.edges) == 2


def test_load_nonexistent_raises(registry: ProjectRegistry):
    with pytest.raises(ProjectNotFoundError):
        registry.load_project("nope")


def test_load_invalid_json_raises(registry: ProjectRegistry):
    registry.projects_dir.mkdir(parents=True, exist_ok=True)
    (registry.projects_dir / "bad.graph.json").write_text(
        "{ this is not json }", encoding="utf-8",
    )
    with pytest.raises((json.JSONDecodeError, GraphValidationError)):
        registry.load_project("bad")


def test_active_project_defaults_when_file_missing(registry: ProjectRegistry):
    assert registry.active_project_name() == DEFAULT_PROJECT_NAME


def test_active_project_defaults_when_file_empty(registry: ProjectRegistry):
    registry.active_project_path.parent.mkdir(parents=True, exist_ok=True)
    registry.active_project_path.write_text("   \n", encoding="utf-8")
    assert registry.active_project_name() == DEFAULT_PROJECT_NAME


def test_active_project_reads_stripped_value(registry: ProjectRegistry):
    registry.active_project_path.parent.mkdir(parents=True, exist_ok=True)
    registry.active_project_path.write_text("  myproj  \n", encoding="utf-8")
    assert registry.active_project_name() == "myproj"


def test_set_active_project_rejects_nonexistent(registry: ProjectRegistry):
    with pytest.raises(ProjectNotFoundError):
        registry.set_active_project("nope")


def test_set_active_project_writes_atomically(registry: ProjectRegistry):
    registry.save_project(_make_graph("set_active"))
    registry.set_active_project("set_active")
    assert registry.active_project_name() == "set_active"
    # The atomic-write implementation must not leave a dangling tempfile
    tmpfiles = list(registry.active_project_path.parent.glob(".active_project.*"))
    assert tmpfiles == []


def test_delete_project_removes_file(registry: ProjectRegistry):
    registry.save_project(_make_graph("delete_me"))
    assert "delete_me" in registry.list_projects()
    registry.delete_project("delete_me")
    assert registry.list_projects() == []


def test_delete_default_refused(registry: ProjectRegistry):
    with pytest.raises(ValueError, match="protected default"):
        registry.delete_project(DEFAULT_PROJECT_NAME)


def test_delete_nonexistent_raises(registry: ProjectRegistry):
    with pytest.raises(ProjectNotFoundError):
        registry.delete_project("never_existed")


def test_delete_active_resets_to_default(registry: ProjectRegistry):
    registry.save_project(_make_graph("active_one"))
    registry.set_active_project("active_one")
    assert registry.active_project_name() == "active_one"

    registry.delete_project("active_one")
    assert registry.active_project_name() == DEFAULT_PROJECT_NAME


def test_list_projects_sorted(registry: ProjectRegistry):
    registry.save_project(_make_graph("zebra"))
    registry.save_project(_make_graph("alpha"))
    registry.save_project(_make_graph("beta"))
    assert registry.list_projects() == ["alpha", "beta", "zebra"]


def test_save_project_overwrites(registry: ProjectRegistry):
    registry.save_project(_make_graph("overw", description="first"))
    registry.save_project(_make_graph("overw", description="second"))
    loaded = registry.load_project("overw")
    assert loaded.project.description == "second"


def test_shipped_default_graph_json_validates(tmp_path: Path):
    """The shipped default.graph.json must load + validate against the
    current registry. This is a smoke test against the real ai-queue file,
    not the tmp_path fixture."""
    real = ProjectRegistry()  # uses repo-root defaults
    # Only run if the shipped file exists (it should after PO-5a)
    if (real.projects_dir / "default.graph.json").exists():
        graph = real.load_project("default")
        assert graph.project.name == "default"
        assert any(n.kind == "gemma_local" for n in graph.nodes)


