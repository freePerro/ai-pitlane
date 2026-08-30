"""Which work-order runs next, and how you write one.

Doug, 2026-08-25: *"this should be fixed and a template made for doing work
orders"* — about the picker ordering by file modification time.

That was a real defect, not a quirk. mtime is not visible in a directory
listing, nobody sets it deliberately, and `git reset --hard`, `git checkout`,
a rebase and most editors all rewrite it. A reset was observed reordering a
queue so `wo-002` ran ahead of `wo-001`, which is how the bug was found: the
run was correct and the queue was not the one anybody had written.

The order is now `priority` then **filename** — both visible, both stable
across every git operation, and both things a person chooses.

The picker had no dedicated test before this file, despite being the node
that decides what work happens at all.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from orchestrator.agents.plugins.primitive_work_order_picker import (
    WORK_ORDER_TEMPLATE,
    _is_work_order_file,
    _pick_next_eligible,
    _priority_of,
)


def _wo(directory: Path, name: str, *, status: str = "pending",
        priority: int | None = None, depends_on: list[str] | None = None,
        mtime: float | None = None) -> Path:
    """Write one work-order, optionally back-dating its mtime."""
    lines = [f"slice_id: {Path(name).stem}", f"status: {status}"]
    if priority is not None:
        lines.append(f"priority: {priority}")
    lines.append(f"depends_on: {json.dumps(depends_on or [])}")
    path = directory / name
    path.write_text("---\n" + "\n".join(lines) + "\n---\n\n# " + name + "\n")
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def _picked(directory: Path) -> str | None:
    result = _pick_next_eligible(directory)
    return result[0].name if result else None


# ── the fix ─────────────────────────────────────────────────────────


def test_the_queue_runs_in_filename_order(tmp_path):
    _wo(tmp_path, "wo-002-second.md")
    _wo(tmp_path, "wo-001-first.md")
    assert _picked(tmp_path) == "wo-001-first.md"


def test_modification_time_no_longer_decides(tmp_path):
    """The regression this file exists for.

    `wo-002` is made to look far older than `wo-001`. Under the old rule that
    made it run first — which is exactly what a `git reset --hard` did.
    """
    old, new = time.time() - 86_400, time.time()
    _wo(tmp_path, "wo-001-first.md", mtime=new)
    _wo(tmp_path, "wo-002-second.md", mtime=old)
    assert _picked(tmp_path) == "wo-001-first.md"


def test_a_checkout_that_rewrites_every_mtime_changes_nothing(tmp_path):
    """Touching every file, in an order that would have inverted the queue."""
    _wo(tmp_path, "wo-001-first.md")
    _wo(tmp_path, "wo-002-second.md")
    before = _picked(tmp_path)
    for name in ("wo-002-second.md", "wo-001-first.md"):   # newest last
        os.utime(tmp_path / name, None)
        time.sleep(0.01)
    assert _picked(tmp_path) == before == "wo-001-first.md"


def test_priority_pulls_a_slice_forward(tmp_path):
    _wo(tmp_path, "wo-001-first.md")
    _wo(tmp_path, "wo-009-urgent.md", priority=10)
    assert _picked(tmp_path) == "wo-009-urgent.md"


def test_priority_can_also_push_one_back(tmp_path):
    """The default sits at 100 so the override works in both directions —
    a default of 0 would only ever let you defer."""
    _wo(tmp_path, "wo-001-first.md", priority=900)
    _wo(tmp_path, "wo-002-second.md")
    assert _picked(tmp_path) == "wo-002-second.md"


def test_equal_priority_falls_back_to_filename(tmp_path):
    _wo(tmp_path, "wo-002-second.md", priority=50)
    _wo(tmp_path, "wo-001-first.md", priority=50)
    assert _picked(tmp_path) == "wo-001-first.md"


def test_an_unreadable_priority_does_not_break_the_queue(tmp_path):
    """A typo is an opinion nobody can act on, so it means "no opinion"."""
    assert _priority_of({"priority": "soon"}) == 100
    assert _priority_of({"priority": None}) == 100
    assert _priority_of({}) == 100
    assert _priority_of({"priority": "7"}) == 7


# ── what is not a work-order ────────────────────────────────────────


def test_the_template_is_never_picked(tmp_path):
    """Without this, a template that says `pending` gets picked and an agent
    is asked to implement a form."""
    _wo(tmp_path, "TEMPLATE.md", status="pending")
    _wo(tmp_path, "wo-001-real.md")
    assert _picked(tmp_path) == "wo-001-real.md"


def test_the_shipped_template_would_be_skipped_even_if_it_said_pending(tmp_path):
    (tmp_path / "TEMPLATE.md").write_text(
        WORK_ORDER_TEMPLATE.replace("status: draft", "status: pending")
    )
    assert _pick_next_eligible(tmp_path) is None


@pytest.mark.parametrize("name", [
    "README.md", "readme.md", "TEMPLATE.md", "template.md", "index.md",
    "_orchestrator_status.md", "_run_summary.md",
])
def test_bookkeeping_files_are_not_work_orders(tmp_path, name):
    (tmp_path / name).write_text("---\nstatus: pending\n---\n")
    assert not _is_work_order_file(tmp_path / name)


def test_a_normal_work_order_still_counts(tmp_path):
    path = _wo(tmp_path, "wo-001-real.md")
    assert _is_work_order_file(path)


# ── the rules that were already there, now covered ──────────────────


def test_only_pending_is_eligible(tmp_path):
    for status in ("draft", "in_progress", "on_hold", "merged", "completed"):
        _wo(tmp_path, f"wo-{status}.md", status=status)
    assert _pick_next_eligible(tmp_path) is None


def test_a_slice_waits_for_its_dependency(tmp_path):
    _wo(tmp_path, "wo-001-base.md", status="in_progress")
    _wo(tmp_path, "wo-002-dependent.md", depends_on=["wo-001-base"])
    assert _pick_next_eligible(tmp_path) is None


def test_a_finished_dependency_releases_it(tmp_path):
    _wo(tmp_path, "wo-001-base.md", status="ready_for_review")
    _wo(tmp_path, "wo-002-dependent.md", depends_on=["wo-001-base"])
    assert _picked(tmp_path) == "wo-002-dependent.md"


def test_a_quoted_dependency_is_still_a_dependency(tmp_path):
    """`depends_on: ["wo-001"]` is ordinary YAML and what most people write.

    It used to parse as the string '"wo-001"', quotes and all, so it matched
    no slice_id, the dependency was never satisfied, and the slice silently
    never ran. Found by writing this file's fixtures the obvious way.
    """
    _wo(tmp_path, "wo-001-base.md", status="merged")
    (tmp_path / "wo-002-dependent.md").write_text(
        '---\nslice_id: wo-002-dependent\nstatus: pending\n'
        'depends_on: ["wo-001-base"]\n---\n\n# dependent\n'
    )
    assert _picked(tmp_path) == "wo-002-dependent.md"


def test_a_quoted_dependency_that_is_unfinished_still_blocks(tmp_path):
    """The fix must not turn every quoted dependency into a satisfied one."""
    _wo(tmp_path, "wo-001-base.md", status="in_progress")
    (tmp_path / "wo-002-dependent.md").write_text(
        '---\nslice_id: wo-002-dependent\nstatus: pending\n'
        'depends_on: ["wo-001-base"]\n---\n\n# dependent\n'
    )
    assert _pick_next_eligible(tmp_path) is None


def test_a_quoted_status_is_read_as_a_status(tmp_path):
    (tmp_path / "wo-001.md").write_text(
        '---\nslice_id: wo-001\nstatus: "pending"\ndepends_on: []\n---\n'
    )
    assert _picked(tmp_path) == "wo-001.md"


def test_an_empty_directory_is_not_an_error(tmp_path):
    assert _pick_next_eligible(tmp_path) is None


def test_a_file_without_frontmatter_is_skipped_not_fatal(tmp_path):
    (tmp_path / "notes.md").write_text("just some prose\n")
    _wo(tmp_path, "wo-001-real.md")
    assert _picked(tmp_path) == "wo-001-real.md"


# ── the template itself ─────────────────────────────────────────────


def test_the_template_is_born_draft(tmp_path):
    """Copying a template must not queue work.

    Asserted on the parsed frontmatter, not on the file text: the template's
    own comment explains how to set `status: pending`, and a substring search
    reads that sentence as the setting.
    """
    from orchestrator.agents.plugins.primitive_work_order_picker import (
        _parse_frontmatter,
    )

    assert _parse_frontmatter(WORK_ORDER_TEMPLATE)["status"] == "draft"


def test_the_template_carries_every_section_the_tooling_reads():
    for section in ("## files_in", "## Acceptance criteria", "## Goal",
                    "## out_of_scope"):
        assert section in WORK_ORDER_TEMPLATE, f"{section} missing"
    for key in ("slice_id:", "status:", "priority:", "depends_on:"):
        assert key in WORK_ORDER_TEMPLATE, f"{key} missing"


def test_the_shipped_template_files_match_the_constant():
    """Three copies of a form is how three forms end up disagreeing."""
    from orchestrator.paths import PATHS

    shipped = PATHS.workspace_root / "ai-queue" / "work-orders" / "TEMPLATE.md"
    assert shipped.is_file(), "no TEMPLATE.md ships with the queue"
    assert shipped.read_text() == WORK_ORDER_TEMPLATE


def test_the_help_page_shows_the_same_template():
    from orchestrator.dashboard_api import help_html

    page = help_html.render_help_page("reference/work-order")[2].decode()
    assert "slice_id: wo-000-short-name" in page
    assert "priority" in page


# ── the API behind the button ───────────────────────────────────────


def _api(monkeypatch, tmp_path, defaults: dict | None = None):
    """Point the API's project lookup at a graph we control."""
    import json as _json

    from orchestrator.dashboard_api import work_orders
    from orchestrator.paths import PATHS

    projects = tmp_path / "projects"
    projects.mkdir(exist_ok=True)
    graph = {
        "schema_version": 1,
        "project": {"name": "p", "display_name": "p",
                    "defaults": defaults if defaults is not None
                    else {"work_orders_dir": str(tmp_path / "queue")}},
        "budget": {"daily_usd_cap": 0.0, "mode": "hard", "enforcers": []},
        "nodes": [{"id": "n", "role": "primitive", "kind": "python_script",
                   "config": {}, "ui": {"position": {"x": 0, "y": 0}}}],
        "edges": [], "triggers": [{"event": "manual"}],
    }
    (projects / "p.graph.json").write_text(_json.dumps(graph))
    monkeypatch.setattr(PATHS.__class__, "projects_dir",
                        property(lambda self: projects), raising=False)
    return work_orders


def _payload(result) -> dict:
    return json.loads(result[2].decode())


def test_creating_a_work_order_writes_one_file(monkeypatch, tmp_path):
    api = _api(monkeypatch, tmp_path)
    status, _h, body = api.create_work_order("p", {"name": "add a tax table"})
    data = json.loads(body.decode())
    assert status == 200 and data["ok"]
    written = Path(data["path"])
    assert written.is_file()
    assert written.parent == tmp_path / "queue"
    assert list(written.parent.glob("*.md")) == [written]


def test_a_new_work_order_is_a_draft(monkeypatch, tmp_path):
    """Clicking a button must not queue work."""
    from orchestrator.agents.plugins.primitive_work_order_picker import (
        _parse_frontmatter,
    )

    api = _api(monkeypatch, tmp_path)
    data = _payload(api.create_work_order("p", {"name": "later"}))
    frontmatter = _parse_frontmatter(Path(data["path"]).read_text())
    assert frontmatter["status"] == "draft"
    assert _pick_next_eligible(tmp_path / "queue") is None


def test_the_slice_id_matches_the_filename(monkeypatch, tmp_path):
    api = _api(monkeypatch, tmp_path)
    data = _payload(api.create_work_order("p", {"name": "Add A Tax Table!"}))
    assert data["file"] == "wo-add-a-tax-table.md"
    assert f"slice_id: {data['slice_id']}" in Path(data["path"]).read_text()


def test_creating_twice_never_overwrites(monkeypatch, tmp_path):
    """A collision means someone already started this one."""
    api = _api(monkeypatch, tmp_path)
    first = _payload(api.create_work_order("p", {"name": "same"}))
    Path(first["path"]).write_text("--- mine ---")
    second = _payload(api.create_work_order("p", {"name": "same"}))
    assert second["path"] != first["path"]
    assert Path(first["path"]).read_text() == "--- mine ---"


def test_an_unnamed_work_order_still_gets_a_usable_name(monkeypatch, tmp_path):
    api = _api(monkeypatch, tmp_path)
    assert _payload(api.create_work_order("p", {}))["file"] == "wo-untitled.md"


def test_a_project_with_no_queue_says_so_instead_of_inventing_one(
    monkeypatch, tmp_path
):
    """Creating a directory nobody configured is worse than refusing."""
    api = _api(monkeypatch, tmp_path, defaults={})
    status, _h, body = api.create_work_order("p", {"name": "x"})
    assert status == 400
    assert "work_orders_dir" in json.loads(body.decode())["error"]
    assert not (tmp_path / "queue").exists()


def test_an_unknown_project_is_a_400_not_a_crash(monkeypatch, tmp_path):
    api = _api(monkeypatch, tmp_path)
    status, _h, body = api.create_work_order("nope", {"name": "x"})
    assert status == 400 and "no such project" in json.loads(body.decode())["error"]


def test_a_relative_work_orders_dir_is_refused(monkeypatch, tmp_path):
    api = _api(monkeypatch, tmp_path, defaults={"work_orders_dir": "queue"})
    status, _h, body = api.create_work_order("p", {"name": "x"})
    assert status == 400 and "absolute" in json.loads(body.decode())["error"]


def test_the_listing_is_in_the_order_the_picker_will_run(monkeypatch, tmp_path):
    """What you read must be what will happen, or the list is decoration."""
    api = _api(monkeypatch, tmp_path)
    queue = tmp_path / "queue"
    queue.mkdir()
    _wo(queue, "wo-002-second.md")
    _wo(queue, "wo-001-first.md")
    _wo(queue, "wo-003-urgent.md", priority=5)
    files = [w["file"] for w in _payload(api.list_work_orders("p"))["work_orders"]]
    assert files == ["wo-003-urgent.md", "wo-001-first.md", "wo-002-second.md"]
    assert files[0] == _picked(queue)


def test_the_listing_hides_what_the_picker_hides(monkeypatch, tmp_path):
    api = _api(monkeypatch, tmp_path)
    queue = tmp_path / "queue"
    queue.mkdir()
    (queue / "TEMPLATE.md").write_text(WORK_ORDER_TEMPLATE)
    (queue / "_run_summary.md").write_text("---\nstatus: pending\n---\n")
    _wo(queue, "wo-001-real.md")
    files = [w["file"] for w in _payload(api.list_work_orders("p"))["work_orders"]]
    assert files == ["wo-001-real.md"]


def test_the_listing_marks_which_are_eligible(monkeypatch, tmp_path):
    api = _api(monkeypatch, tmp_path)
    queue = tmp_path / "queue"
    queue.mkdir()
    _wo(queue, "wo-001-ready.md")
    _wo(queue, "wo-002-parked.md", status="on_hold")
    by_file = {w["file"]: w for w in _payload(api.list_work_orders("p"))["work_orders"]}
    assert by_file["wo-001-ready.md"]["eligible"] is True
    assert by_file["wo-002-parked.md"]["eligible"] is False


def test_an_unparseable_file_is_shown_not_hidden(monkeypatch, tmp_path):
    """Hiding a broken work-order is how someone spends an afternoon
    wondering why their slice never runs."""
    api = _api(monkeypatch, tmp_path)
    queue = tmp_path / "queue"
    queue.mkdir()
    (queue / "wo-broken.md").write_text("no frontmatter here\n")
    entry = _payload(api.list_work_orders("p"))["work_orders"][0]
    assert entry["file"] == "wo-broken.md" and entry["status"] == "unparseable"
    assert entry["eligible"] is False


def test_a_missing_queue_directory_is_reported_not_created(monkeypatch, tmp_path):
    api = _api(monkeypatch, tmp_path)
    data = _payload(api.list_work_orders("p"))
    assert data["exists"] is False and data["work_orders"] == []
    assert not (tmp_path / "queue").exists()


@pytest.mark.parametrize("raw,expected", [
    ("Add a Tax Table", "add-a-tax-table"),
    ("  spaces  ", "spaces"),
    ("../../etc/passwd", "etc-passwd"),
    ("!!!", ""),
    ("a" * 200, "a" * 60),
])
def test_slugify_cannot_escape_the_directory(raw, expected):
    from orchestrator.dashboard_api.work_orders import slugify

    assert slugify(raw) == expected
