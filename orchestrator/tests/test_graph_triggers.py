"""Tests for graph_triggers — systemd unit renderer + installer (PO-4d)."""
from __future__ import annotations

import pathlib

import pytest

from orchestrator.graph_schema import (
    BudgetSpec,
    Node,
    ProjectGraph,
    ProjectSpec,
    TriggerSpec,
)
from orchestrator.graph_triggers import (
    RenderedUnit,
    install,
    render_unit_files,
)


def _graph(triggers: list[TriggerSpec], name: str = "demo") -> ProjectGraph:
    return ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name=name),
        budget=BudgetSpec(),
        nodes=[Node(id="n1", role="scanner", kind="noop")],
        edges=[],
        triggers=triggers,
    )


def test_manual_trigger_produces_no_units(tmp_path):
    """event=manual is a CLI-only graph — nothing to install."""
    graph = _graph([TriggerSpec(event="manual")])
    units = render_unit_files(graph, graph_path=tmp_path / "g.json")
    assert units == []


def test_path_trigger_emits_path_and_service_pair(tmp_path):
    """event=path_modified emits a .path file plus a .service file."""
    watched = tmp_path / "beacon.md"
    graph = _graph([TriggerSpec(event="path_modified", path=str(watched))])
    units = render_unit_files(graph, graph_path=tmp_path / "g.json",
                              python_exe="/usr/bin/python3")
    assert len(units) == 1
    unit = units[0]
    assert unit.trigger_filename == "graph-demo-0.path"
    assert unit.service_filename == "graph-demo-0.service"
    assert f"PathModified={watched}" in unit.trigger_content
    assert "Unit=graph-demo-0.service" in unit.trigger_content
    assert "[Path]" in unit.trigger_content
    assert "[Service]" in unit.service_content
    assert "Type=oneshot" in unit.service_content
    assert "/usr/bin/python3" in unit.service_content
    assert "-m orchestrator.modes.graph_runtime_cli" in unit.service_content


def test_calendar_trigger_emits_timer_and_service_pair(tmp_path):
    """event=on_calendar emits a .timer file plus a .service file."""
    graph = _graph([TriggerSpec(event="on_calendar", schedule="hourly")])
    units = render_unit_files(graph, graph_path=tmp_path / "g.json",
                              python_exe="/usr/bin/python3")
    assert len(units) == 1
    unit = units[0]
    assert unit.trigger_filename == "graph-demo-0.timer"
    assert unit.service_filename == "graph-demo-0.service"
    assert "OnCalendar=hourly" in unit.trigger_content
    assert "Persistent=true" in unit.trigger_content
    assert "WantedBy=timers.target" in unit.trigger_content


def test_path_trigger_missing_path_raises(tmp_path):
    """path_modified without a path field raises ValueError."""
    graph = _graph([TriggerSpec(event="path_modified")])
    with pytest.raises(ValueError, match="requires a 'path' field"):
        render_unit_files(graph, graph_path=tmp_path / "g.json")


def test_calendar_trigger_missing_schedule_raises(tmp_path):
    """on_calendar without schedule raises ValueError."""
    graph = _graph([TriggerSpec(event="on_calendar")])
    with pytest.raises(ValueError, match="requires 'schedule'"):
        render_unit_files(graph, graph_path=tmp_path / "g.json")


def test_unknown_event_raises(tmp_path):
    """Unknown trigger.event string raises a clear ValueError."""
    graph = _graph([TriggerSpec(event="does_not_exist")])
    with pytest.raises(ValueError, match="unknown event"):
        render_unit_files(graph, graph_path=tmp_path / "g.json")


def test_project_name_is_slugified_for_filename(tmp_path):
    """Project name with spaces/slashes becomes a safe systemd basename."""
    graph = _graph([TriggerSpec(event="path_modified", path="/tmp/x")],
                   name="my project / weird name")
    units = render_unit_files(graph, graph_path=tmp_path / "g.json")
    assert units[0].trigger_filename.startswith("graph-my-project-weird-name-0.")


def test_install_writes_files_and_returns_paths(tmp_path):
    """install() writes both units to systemd_dir and returns their paths."""
    systemd_dir = tmp_path / "systemd"
    watched = tmp_path / "beacon.md"
    graph = _graph([TriggerSpec(event="path_modified", path=str(watched))])
    written = install(graph, graph_path=tmp_path / "g.json",
                      systemd_dir=systemd_dir)
    assert len(written) == 2
    for p in written:
        assert p.exists()
        assert p.parent == systemd_dir
    assert any(p.name.endswith(".path") for p in written)
    assert any(p.name.endswith(".service") for p in written)


def test_multiple_triggers_get_unique_indices(tmp_path):
    """Two triggers on the same graph produce indexed basenames."""
    graph = _graph([
        TriggerSpec(event="path_modified", path="/tmp/a"),
        TriggerSpec(event="on_calendar", schedule="daily"),
    ])
    units = render_unit_files(graph, graph_path=tmp_path / "g.json")
    assert len(units) == 2
    assert units[0].trigger_filename == "graph-demo-0.path"
    assert units[1].trigger_filename == "graph-demo-1.timer"


def test_rendered_unit_is_frozen():
    """RenderedUnit is an immutable dataclass."""
    u = RenderedUnit("a.path", "content", "a.service", "svc")
    with pytest.raises((AttributeError, Exception)):
        setattr(u, "trigger_filename", "other")


def test_a_generated_service_states_its_timeout_instead_of_inheriting_one():
    """Type=oneshot silently disables the start timeout.

    man systemd.service, TimeoutStartSec=: the manager default applies
    "except when Type=oneshot is used, in which case the timeout is disabled
    by default". Every unit here is oneshot, so before this the generated
    file had no limit and nothing in it said so — a wedged graph run would
    hold the unit and the coordinator lock until a human noticed.

    The value is 'infinity', which is what these units already did. The fix
    is that it is now visible and settable, not that it changed.
    """
    graph = _graph([TriggerSpec(event="on_calendar", schedule="hourly")])
    unit = render_unit_files(graph, pathlib.Path("/tmp/g.json"), python_exe="/usr/bin/python3")[0]
    assert "Type=oneshot" in unit.service_content
    assert "TimeoutStartSec=" in unit.service_content, (
        "a oneshot service with no stated timeout has no timeout at all")


def test_the_generated_timeout_is_settable():
    graph = _graph([TriggerSpec(event="on_calendar", schedule="hourly")])
    unit = render_unit_files(graph, pathlib.Path("/tmp/g.json"),
                             python_exe="/usr/bin/python3",
                             timeout_start_sec="2h")[0]
    assert "TimeoutStartSec=2h" in unit.service_content


def test_a_github_issue_trigger_is_skipped_rather_than_crashing():
    """A valid graph must not break the renderer.

    github_issue was added to the schema and never taught to this module, so
    render_unit_files raised "unknown event 'github_issue'" for any graph
    declaring one — including testbed, the graph in real use. mcp_server
    calls this in four places, so previewing or installing units for that
    project crashed outright.

    There is no unit to render: issue polling runs on an interval in the
    watchdog, not on a systemd trigger.
    """
    graph = _graph([
        TriggerSpec(event="on_calendar", schedule="hourly"),
        TriggerSpec(event="github_issue"),
    ])
    units = render_unit_files(graph, pathlib.Path("/tmp/g.json"),
                              python_exe="/usr/bin/python3")
    assert len(units) == 1, "the issue trigger should be skipped, not rendered"
    assert units[0].trigger_filename.endswith(".timer")


def test_the_real_testbed_graph_renders_without_raising():
    """The regression that motivated the fix, against the actual file."""
    from orchestrator.agents import _builtin_registry  # noqa: F401
    from orchestrator.graph_schema import load_graph_from_json

    path = pathlib.Path("ai-queue/operations/projects/testbed.graph.json")
    if not path.is_file():
        pytest.skip("testbed graph not present in this checkout")
    graph = load_graph_from_json(path)
    units = render_unit_files(graph, path, python_exe="/usr/bin/python3")
    assert units, "testbed declares a path_modified trigger, so something should render"


def test_a_reconcile_trigger_is_skipped_rather_than_crashing():
    """reconcile is the watchdog's opt-in timer, not a systemd unit.

    Same shape as the github_issue defect fixed alongside this: a trigger
    event the schema accepts but this renderer had never heard of makes
    render_unit_files raise for an otherwise-valid graph, and mcp_server
    calls it in four places.
    """
    graph = _graph([
        TriggerSpec(event="path_modified", path="/tmp/x"),
        TriggerSpec(event="reconcile"),
    ])
    units = render_unit_files(graph, pathlib.Path("/tmp/g.json"),
                              python_exe="/usr/bin/python3")
    assert len(units) == 1
    assert units[0].trigger_filename.endswith(".path")
