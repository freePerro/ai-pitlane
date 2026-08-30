"""Tests for the /design surface (plan 0005, slice A).

Every guard here is named with the input that would turn it red, per this
repo's rule that a green check proves nothing unless it can fail for the
defect it claims to cover.
"""
from __future__ import annotations

import pytest

from orchestrator.dashboard_api import design_html, designs


@pytest.fixture
def design_dir(tmp_path, monkeypatch):
    """Point the module at a scratch directory, not the real plans/design."""
    d = tmp_path / "design"
    d.mkdir()
    monkeypatch.setattr(designs, "DESIGN_DIR", d)
    return d


# ── slug safety ────────────────────────────────────────────────────────


@pytest.mark.parametrize("bad", [
    "../../etc/passwd",     # traversal
    "a/b",                  # separator
    "..",                   # parent
    "a.md",                 # dot — the suffix is ours to add, not theirs
    "Tiers",                # uppercase
    "",                     # empty
    "-leading-dash",
    "x" * 81,               # over length
])
def test_unsafe_slugs_are_rejected(bad, design_dir):
    assert designs.resolve(bad) is None
    status, _, _ = designs.read_design(bad)
    assert status == 403
    status, _, _ = designs.write_design(bad, "# nope")
    assert status == 403


def test_safe_slug_resolves_under_the_design_dir(design_dir):
    target = designs.resolve("tier-map")
    assert target is not None
    assert target == design_dir / "tier-map.md"


def test_write_then_read_round_trips(design_dir):
    body = "# Tier map\n\n```mermaid\nflowchart TD\n  A --> B\n```\n"
    status, _, _ = designs.write_design("tier-map", body)
    assert status == 200
    status, headers, raw = designs.read_design("tier-map")
    assert status == 200
    assert headers["Content-Type"].startswith("text/markdown")
    assert raw.decode() == body


def test_write_reports_created_then_updated(design_dir):
    import json
    _, _, first = designs.write_design("a-doc", "# one")
    _, _, second = designs.write_design("a-doc", "# two")
    assert json.loads(first)["created"] is True
    assert json.loads(second)["created"] is False


def test_oversized_body_is_refused(design_dir):
    status, _, raw = designs.write_design("huge", "x" * (designs._MAX_BYTES + 1))
    assert status == 413
    assert not (design_dir / "huge.md").exists()


def test_missing_doc_is_404_not_500(design_dir):
    status, _, _ = designs.read_design("never-written")
    assert status == 404


# ── listing ────────────────────────────────────────────────────────────


def test_list_is_empty_when_the_directory_does_not_exist(tmp_path, monkeypatch):
    monkeypatch.setattr(designs, "DESIGN_DIR", tmp_path / "absent")
    import json
    status, _, raw = designs.list_designs()
    assert status == 200
    assert json.loads(raw)["designs"] == []


def test_list_uses_the_h1_as_title_and_flags_diagrams(design_dir):
    import json
    designs.write_design("with-pic", "# A real title\n\n```mermaid\nflowchart TD\n A-->B\n```\n")
    designs.write_design("no-pic", "# Just prose\n\nnothing drawn here.\n")
    designs.write_design("untitled", "no heading at all\n")
    _, _, raw = designs.list_designs()
    by_slug = {d["slug"]: d for d in json.loads(raw)["designs"]}
    assert by_slug["with-pic"]["title"] == "A real title"
    assert by_slug["with-pic"]["has_diagram"] is True
    assert by_slug["no-pic"]["has_diagram"] is False
    # No H1 falls back to the stem rather than rendering a blank link.
    assert by_slug["untitled"]["title"] == "untitled"


def test_list_skips_files_no_slug_could_address(design_dir):
    """A README.md in there must not become a dead link in the sidebar."""
    import json
    (design_dir / "README.md").write_text("# readme", encoding="utf-8")
    designs.write_design("real-one", "# real")
    _, _, raw = designs.list_designs()
    slugs = {d["slug"] for d in json.loads(raw)["designs"]}
    assert slugs == {"real-one"}


# ── the page ───────────────────────────────────────────────────────────


def test_index_renders_with_sidebar_and_pinned_libraries(design_dir):
    status, headers, body = design_html.render_design_page("")
    assert status == 200
    assert headers["Content-Type"].startswith("text/html")
    text = body.decode()
    assert '<nav class="sidebar">' in text
    # Pins, not floating tags: a silent major bump must not reach the page.
    assert design_html.MARKED_URL in text
    assert design_html.MERMAID_URL in text
    assert "@latest" not in text


def test_index_explains_the_difference_from_the_canvas(design_dir):
    _, _, body = design_html.render_design_page("")
    text = body.decode()
    assert "Inert" in text and "Executable" in text


def test_document_page_renders_for_an_existing_doc(design_dir):
    designs.write_design("tier-map", "# Tier map\n")
    status, _, body = design_html.render_design_page("tier-map")
    assert status == 200
    text = body.decode()
    assert 'data-slug="tier-map"' in text
    assert 'id="editor"' in text and 'id="preview"' in text


def test_unknown_document_is_404(design_dir):
    status, _, body = design_html.render_design_page("not-here")
    assert status == 404
    assert "No such design doc" in body.decode()


def test_traversal_slug_on_the_page_is_404_not_a_read(design_dir):
    status, _, _ = design_html.render_design_page("../../../etc/passwd")
    assert status == 404


def test_every_page_offers_a_way_back(design_dir):
    designs.write_design("tier-map", "# Tier map\n")
    for slug in ("", "tier-map"):
        _, _, body = design_html.render_design_page(slug)
        assert "Back to graph" in body.decode()


def test_new_doc_template_is_embedded_as_an_escaped_js_string():
    """A raw newline or quote leaking through breaks the whole module.

    Red proof: change ``_script`` to interpolate ``designs.template()``
    directly instead of via ``json.dumps`` and both assertions fail.
    """
    import json

    script = design_html._script()
    # The escaped literal is present verbatim...
    assert json.dumps(designs.template()) in script
    # ...and the raw multi-line form is not.
    assert designs.template() not in script
    assert "flowchart TD" in script


# ── the surface is actually reachable ──────────────────────────────────


def test_dashboard_routes_design_and_the_api():
    """Declared-but-unrouted is the defect this catches."""
    import inspect

    from orchestrator import graph_dashboard
    src = inspect.getsource(graph_dashboard)
    for route in ('"/design"', '"/design/"', '"/api/designs"', '"/api/designs/"'):
        assert route in src, f"no dispatch branch for {route}"
    assert "design_html.render_design_page" in src
    assert "designs_api.write_design" in src


def test_canvas_links_to_the_design_surface():
    """A surface with no way in is not a surface."""
    from pathlib import Path

    from orchestrator.paths import PATHS
    viewer = Path(PATHS.package_root) / "dashboard_api" / "templates" / "graph_viewer.html"
    text = viewer.read_text(encoding="utf-8")
    assert 'href="/design"' in text
    assert 'data-testid="link-design"' in text


def test_shipped_design_docs_all_render():
    """The seeded docs must survive the slug rule they are listed under."""
    import json
    status, _, raw = designs.list_designs()
    assert status == 200
    shipped = {d["slug"] for d in json.loads(raw)["designs"]}
    assert {"pitlane-architecture", "cc-v2-multilane-lanes"} <= shipped
    for slug in shipped:
        assert designs.read_design(slug)[0] == 200
        assert design_html.render_design_page(slug)[0] == 200


# ── can an AI find and use this? ───────────────────────────────────────
#
# The human path (a link in the nav, a page in /help) is covered above.
# An agent takes different routes entirely: the MCP tool list, AGENTS.md,
# and the README. Each of those is a way in, so each gets a guard.


def test_mcp_exposes_design_doc_tools():
    from orchestrator.mcp_server import TOOLS
    for name in ("list_design_docs", "read_design_doc", "write_design_doc"):
        assert name in TOOLS, f"MCP tool {name} is not registered"


def test_mcp_tool_descriptions_say_when_to_reach_for_them():
    """A tool an agent cannot tell apart from 100 others is not discoverable.

    Red proof: shorten any description to its verb and this fails.
    """
    from orchestrator.mcp_server import TOOLS
    blurbs = " ".join(TOOLS[n][0] for n in
                      ("list_design_docs", "read_design_doc", "write_design_doc"))
    assert "mermaid" in blurbs
    assert "inert" in blurbs.lower()
    # The trap the tool exists to keep an agent out of.
    assert "canvas" in blurbs.lower()


def test_mcp_read_and_write_round_trip(design_dir):
    from orchestrator.mcp_server import TOOLS
    TOOLS["write_design_doc"][2]({"slug": "mcp-doc", "markdown": "# Via MCP\n"})
    out = TOOLS["read_design_doc"][2]({"slug": "mcp-doc"})
    assert out["markdown"] == "# Via MCP\n"


def test_mcp_write_dry_run_does_not_write(design_dir):
    from orchestrator.mcp_server import TOOLS
    out = TOOLS["write_design_doc"][2](
        {"slug": "not-yet", "markdown": "# x", "dry_run": True})
    assert out["dry_run"] is True and out["would_create"] is True
    assert not (design_dir / "not-yet.md").exists()


@pytest.mark.parametrize("tool", ["read_design_doc", "write_design_doc"])
def test_mcp_tools_reject_a_traversal_slug(tool, design_dir):
    from orchestrator.mcp_server import TOOLS
    from orchestrator.mcp_tools._helpers import ToolError
    args = {"slug": "../../etc/passwd", "markdown": "# no"}
    with pytest.raises(ToolError):
        TOOLS[tool][2](args)


def test_agents_md_exists_and_briefs_on_the_design_surface():
    """AGENTS.md is what a coding agent reads before touching the repo."""
    from orchestrator.paths import PATHS
    agents = PATHS.workspace_root / "AGENTS.md"
    assert agents.is_file(), "AGENTS.md is missing — agents get no briefing"
    text = agents.read_text(encoding="utf-8")
    for needle in ("plans/design/", "write_design_doc", "mermaid",
                   "graph canvas", "when_target"):
        assert needle in text, f"AGENTS.md never mentions {needle!r}"


def test_claude_md_mirrors_agents_md_rather_than_duplicating_it():
    """Two instruction files that drift are worse than one that is current."""
    from orchestrator.paths import PATHS
    claude = PATHS.workspace_root / "CLAUDE.md"
    agents = PATHS.workspace_root / "AGENTS.md"
    assert claude.exists(), "CLAUDE.md is missing — Claude Code gets no briefing"
    assert claude.read_text(encoding="utf-8") == agents.read_text(encoding="utf-8")


def test_readme_points_at_the_design_surface():
    from orchestrator.paths import PATHS
    readme = (PATHS.workspace_root / "README.md").read_text(encoding="utf-8")
    assert "plans/design/" in readme
    assert "/design" in readme
