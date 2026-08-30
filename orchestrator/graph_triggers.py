"""Install systemd user units from a ProjectGraph's TriggerSpec list.

PO-4d: event-driven replacement for the polling daemons. A ``.path``
unit watches a file for modification; its partner ``.service`` unit
invokes the GraphRuntime CLI when the path changes. An ``on_calendar``
trigger emits a ``.timer`` + ``.service`` pair instead.

Pure renderer (``render_unit_files``) + thin writer (``install``) so
tests can assert the exact unit text without touching a live systemd.

The caller is responsible for ``systemctl --user daemon-reload`` and
``systemctl --user enable --now <unit>`` after install — those calls
are outside this module so tests and dry-runs don't mutate the host.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from orchestrator.graph_schema import ProjectGraph, TriggerSpec

DEFAULT_SYSTEMD_USER_DIR = Path.home() / ".config" / "systemd" / "user"

#: What generated .service units write for TimeoutStartSec=. "infinity"
#: preserves what these units have always done; see _service_unit for why
#: it is stated rather than inherited.
DEFAULT_TIMEOUT_START_SEC = "infinity"

_UNIT_NAME_SAFE = re.compile(r"[^a-zA-Z0-9._-]+")


@dataclass(frozen=True)
class RenderedUnit:
    """One systemd unit file pair (path-or-timer plus its service)."""

    trigger_filename: str
    trigger_content: str
    service_filename: str
    service_content: str


def _safe_slug(raw: str) -> str:
    """Reduce an arbitrary string to a systemd-filename-safe slug."""
    slug = _UNIT_NAME_SAFE.sub("-", raw.strip()).strip("-")
    return slug or "unnamed"


def _service_unit(
    project_name: str, graph_path: Path, python_exe: str,
    timeout_start_sec: str = DEFAULT_TIMEOUT_START_SEC,
) -> str:
    """Common .service unit body. Invokes the GraphRuntime CLI.

    ``timeout_start_sec`` is written out explicitly rather than left to
    systemd's default, because that default is invisible and surprising.
    ``man systemd.service`` on ``TimeoutStartSec=``: the manager default
    applies *"except when Type=oneshot is used, in which case the timeout is
    disabled by default"*. These are all ``Type=oneshot``, so until this was
    added a generated unit had **no limit at all** and nothing in the file
    said so — a wedged graph run would hold its unit, and the coordinator
    lock, until someone noticed by hand.

    It defaults to ``infinity``, which is exactly what these units already
    did. That is deliberate: a graph is arbitrary work and may legitimately
    run for hours, so inventing a cap here would start killing healthy runs
    to fix a documentation problem. The value is now visible in the unit and
    settable per install, which is the part that was actually missing.
    """
    return (
        "[Unit]\n"
        f"Description=GraphRuntime execution for project {project_name}\n"
        "\n"
        "[Service]\n"
        "Type=oneshot\n"
        f"ExecStart={python_exe} -m orchestrator.modes."
        f"graph_runtime_cli {graph_path}\n"
        "# Type=oneshot disables the start timeout by default; this states\n"
        "# the limit instead of inheriting an invisible one. Set a duration\n"
        "# (e.g. 2h) to have systemd stop a wedged run.\n"
        f"TimeoutStartSec={timeout_start_sec}\n"
    )


def _path_unit(watched_path: Path, service_name: str) -> str:
    """A .path unit that fires ``service_name`` when ``watched_path``
    is modified. ``PathModified=`` mirrors the watchfiles/inotify
    IN_CLOSE_WRITE semantics Plan O specifies."""
    return (
        "[Unit]\n"
        f"Description=Watch {watched_path} for modification\n"
        "\n"
        "[Path]\n"
        f"PathModified={watched_path}\n"
        f"Unit={service_name}\n"
        "\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )


def _timer_unit(on_calendar: str, service_name: str) -> str:
    """A .timer unit firing on a systemd calendar expression."""
    return (
        "[Unit]\n"
        f"Description=Calendar trigger for {service_name}\n"
        "\n"
        "[Timer]\n"
        f"OnCalendar={on_calendar}\n"
        f"Unit={service_name}\n"
        "Persistent=true\n"
        "\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )


def _unit_base(project_name: str, idx: int) -> str:
    """The shared basename for one trigger's unit pair."""
    return f"graph-{_safe_slug(project_name)}-{idx}"


def _render_one(
    graph: ProjectGraph,
    trigger: TriggerSpec,
    idx: int,
    graph_path: Path,
    python_exe: str,
    timeout_start_sec: str = DEFAULT_TIMEOUT_START_SEC,
) -> RenderedUnit | None:
    """Render one trigger's unit pair. Returns None when a trigger has no
    systemd representation — ``manual`` (CLI-only) and ``github_issue``
    (polled, not scheduled).

    **``github_issue`` used to raise here.** It was added to the schema with
    the issue-trigger feature and never taught to this renderer, so any graph
    declaring one — including ``testbed``, the graph actually in use — made
    ``render_unit_files`` fail with *"unknown event 'github_issue'"*. That is
    reachable: ``mcp_server`` calls this in four places, so previewing or
    installing units for that project crashed rather than skipping a trigger
    it has no unit for.

    Returning None is right because there is nothing to install: issue
    polling is done by the watchdog on an interval, not by systemd. Note the
    consequence for ``plans/0002`` Option 2 — if the watchdog is retired,
    **nothing polls GitHub issues**, and no unit here fills that gap.
    """
    if trigger.event in ("manual", "github_issue", "reconcile"):
        return None

    base = _unit_base(graph.project.name, idx)
    service_filename = f"{base}.service"
    service_body = _service_unit(graph.project.name, graph_path, python_exe,
                                 timeout_start_sec)

    if trigger.event == "path_modified":
        if not trigger.path:
            raise ValueError(
                f"trigger[{idx}] event=path_modified requires a 'path' field",
            )
        return RenderedUnit(
            trigger_filename=f"{base}.path",
            trigger_content=_path_unit(Path(trigger.path).expanduser(), service_filename),
            service_filename=service_filename,
            service_content=service_body,
        )

    if trigger.event == "on_calendar":
        if not trigger.schedule:
            raise ValueError(
                f"trigger[{idx}] event=on_calendar requires "
                "'schedule' (systemd calendar expression)",
            )
        return RenderedUnit(
            trigger_filename=f"{base}.timer",
            trigger_content=_timer_unit(trigger.schedule, service_filename),
            service_filename=service_filename,
            service_content=service_body,
        )

    raise ValueError(f"trigger[{idx}]: unknown event {trigger.event!r}")


def render_unit_files(
    graph: ProjectGraph,
    graph_path: Path,
    python_exe: str | None = None,
    timeout_start_sec: str = DEFAULT_TIMEOUT_START_SEC,
) -> list[RenderedUnit]:
    """Render the systemd unit text for every non-manual trigger.

    ``graph_path`` is the on-disk location of the graph JSON that
    the CLI will read. ``python_exe`` defaults to the current
    interpreter (``sys.executable``)."""
    import sys
    py = python_exe or sys.executable
    out: list[RenderedUnit] = []
    for idx, trigger in enumerate(graph.triggers):
        rendered = _render_one(graph, trigger, idx, graph_path, py,
                               timeout_start_sec)
        if rendered is not None:
            out.append(rendered)
    return out


def install(
    graph: ProjectGraph,
    graph_path: Path,
    systemd_dir: Path | None = None,
    python_exe: str | None = None,
) -> list[Path]:
    """Write the rendered units into ``systemd_dir`` (defaults to the
    user systemd directory). Returns the list of files written. Does
    NOT run ``systemctl`` — the caller reloads and enables.
    """
    target = systemd_dir or DEFAULT_SYSTEMD_USER_DIR
    target.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for unit in render_unit_files(graph, graph_path, python_exe):
        trigger_path = target / unit.trigger_filename
        service_path = target / unit.service_filename
        trigger_path.write_text(unit.trigger_content, encoding="utf-8")
        service_path.write_text(unit.service_content, encoding="utf-8")
        os.chmod(trigger_path, 0o644)
        os.chmod(service_path, 0o644)
        written.append(trigger_path)
        written.append(service_path)
    return written
