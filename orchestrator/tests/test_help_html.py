"""Tests for the multi-page help docs."""
from __future__ import annotations

from orchestrator.dashboard_api import help_html


def test_index_renders_200_and_has_sidebar():
    status, headers, body = help_html.render_help_page("")
    assert status == 200
    assert headers["Content-Type"].startswith("text/html")
    text = body.decode()
    assert "<nav class=\"sidebar\">" in text
    # Categories appear
    for heading in ("Tutorials", "Reference", "Runbooks"):
        assert heading in text


def test_every_page_renders_200():
    # Every registered slug must render — this catches typos + orphans.
    for slug in help_html.PAGES.keys():
        status, _, body = help_html.render_help_page(slug)
        assert status == 200, f"slug {slug!r} did not render"
        text = body.decode()
        # Each page must contain its own title in <h1>
        title = help_html.PAGES[slug][0]
        if slug != "":   # index has generic title
            assert title in text, f"slug {slug!r} missing title {title!r}"


def test_unknown_slug_returns_404():
    status, _, body = help_html.render_help_page("tutorials/nonsense")
    assert status == 404
    assert "not found" in body.decode().lower()


def test_every_page_has_back_link_to_graph():
    for slug in help_html.PAGES:
        _, _, body = help_html.render_help_page(slug)
        assert "Back to graph" in body.decode()


def test_sidebar_marks_current_page_active():
    _, _, body = help_html.render_help_page("tutorials/first-run")
    text = body.decode()
    # The active link carries class="active"
    assert 'href="/help/tutorials/first-run" class="active"' in text


def test_pages_dict_has_expected_structure():
    """Every PAGES entry must be (title, category, body) and body must
    start with <h1> — otherwise the nav groups by the wrong header."""
    for slug, entry in help_html.PAGES.items():
        assert isinstance(entry, tuple) and len(entry) == 3
        title, category, body = entry
        assert title and isinstance(title, str)
        assert isinstance(category, str)
        # The index has empty category; everything else sits under one
        if slug != "":
            assert category in help_html.CATEGORIES, (
                f"slug {slug!r} category {category!r} not in allowed set"
            )
        # Content must start with an h1 — generated bodies are resolved first,
        # since a callable has no <h1> until it runs.
        assert "<h1>" in help_html._body_html(body), f"slug {slug!r} missing <h1>"


def test_no_page_is_orphaned_from_the_sidebar():
    """A page in a category the sidebar does not render is unreachable —
    it exists, and nobody can click to it."""
    used = {cat for slug, (_t, cat, _b) in help_html.PAGES.items() if slug != ""}
    orphaned = sorted(used - set(help_html.CATEGORIES))
    assert not orphaned, f"categories absent from the sidebar: {orphaned}"


# ── generated pages: the anti-drift guards ──────────────────────────
#
# The plugin reference used to open with "The 22 plugins registered at
# startup". There were 72 by the time anyone looked. Hand-maintained docs
# about a registry lose, every time — so the page is generated, and these
# tests are what keep it honest.


def _page_text(slug: str) -> str:
    status, _headers, body = help_html.render_help_page(slug)
    assert status == 200, f"{slug} did not render"
    return body.decode()


def test_the_plugin_reference_documents_every_registered_plugin():
    """Add a plugin, and it documents itself. That is the whole point."""
    from orchestrator.agents import _builtin_registry  # noqa: F401
    from orchestrator.agents import _REGISTRY

    text = _page_text("reference/plugins")
    missing = [f"{role}.{kind}" for role, kind in _REGISTRY
               if f"<code>{kind}</code>" not in text]
    assert not missing, f"plugin reference omits: {missing}"


def test_the_plugin_reference_states_the_real_count():
    """A stated number is a promise. This one is generated from the registry
    it describes, so it cannot drift the way the old '22' did."""
    from orchestrator.agents import _builtin_registry  # noqa: F401
    from orchestrator.agents import _REGISTRY

    assert f"<strong>{len(_REGISTRY)}</strong> plugins" in _page_text("reference/plugins")


def _plugin_section(text: str, kind: str) -> str:
    """Just the part of the page describing one kind.

    Scoping matters: `timeout_s` appears in 27 plugins, so a page-wide
    substring search cannot tell that one plugin lost a field. Kind names are
    unique across roles, which is what makes this slicing safe.
    """
    marker = f"<h3><code>{kind}</code></h3>"
    assert marker in text, f"{kind} has no section"
    return text.split(marker, 1)[1].split("<h3>", 1)[0]


def test_every_plugin_section_lists_that_plugins_own_config_keys():
    """Scoped per plugin, deliberately.

    An earlier version of this test checked the whole page for key names and
    was proved unable to fail: deleting `session_mode` from claude_cli left
    it green, because codex_cli declares the same key. A guard that cannot
    fail for the defect it names is not a guard.
    """
    from orchestrator.agents import _builtin_registry  # noqa: F401
    from orchestrator.agents import _REGISTRY

    text = _page_text("reference/plugins")
    missing: list[str] = []
    for (role, kind), plugin in sorted(_REGISTRY.items()):
        getter = getattr(plugin, "config_schema", None)
        schema = getter() if callable(getter) else {}
        section = _plugin_section(text, kind)
        for prop in (schema or {}).get("properties") or {}:
            if f"<code>{prop}</code>" not in section:
                missing.append(f"{role}.{kind}.{prop}")
    assert not missing, f"config keys absent from their own section: {missing}"


def test_the_generated_page_marks_plumbing_on_the_field_itself():
    """Also proved unable to fail once: the assertion matched the sentence
    explaining what the pill means, so removing the pill from every field
    left it green. It now checks a field known to be infrastructure."""
    section = _plugin_section(_page_text("reference/plugins"),
                              "adversarial_two_pass")
    row = section.split("<code>endpoint</code>", 1)[1].split("</tr>", 1)[0]
    assert "plumbing" in row, "endpoint is not marked as infrastructure"


def test_a_field_about_the_job_is_not_marked_as_plumbing():
    """The distinction is only useful if it distinguishes. `endpoint` is
    plumbing; `max_bytes` is a decision about the job."""
    section = _plugin_section(_page_text("reference/plugins"),
                              "adversarial_two_pass")
    row = section.split("<code>max_bytes</code>", 1)[1].split("</tr>", 1)[0]
    assert "plumbing" not in row


def test_the_page_describes_fields_the_way_the_editor_does():
    """Both apply the glossary, so a reader sees one description, not two.

    130 fields across the registry carry no description of their own and are
    filled in from the shared glossary. The page must show that text — an
    earlier draft read the raw schema instead and rendered them
    "undescribed", disagreeing with the form the reader is filling in.

    A plugin's own description still wins where it has one (the glossary is a
    floor, not an override), which is why this looks for a field that has
    none rather than asserting on a particular key.
    """
    from orchestrator.agents import _builtin_registry  # noqa: F401
    from orchestrator.agents import _REGISTRY
    from orchestrator.agents.schema_glossary import GLOSSARY

    filled: list[tuple[str, str]] = []
    for (_role, kind), plugin in sorted(_REGISTRY.items()):
        getter = getattr(plugin, "config_schema", None)
        raw = (getter() if callable(getter) else {}) or {}
        for name, spec in (raw.get("properties") or {}).items():
            if isinstance(spec, dict) and not spec.get("description") and name in GLOSSARY:
                filled.append((kind, name))
    assert filled, "no glossary-filled field found — has the glossary gone?"

    text = _page_text("reference/plugins")
    kind, name = filled[0]
    section = _plugin_section(text, kind)
    row = section.split(f"<code>{name}</code>", 1)[1].split("</tr>", 1)[0]
    assert GLOSSARY[name][0] in row, (
        f"{kind}.{name} shows as undescribed in the docs but the editor "
        f"fills it from the glossary"
    )


def test_the_halt_reference_lists_every_category_in_the_rule_table():
    from orchestrator.agents.plugins.halt_classifier import _RULES

    text = _page_text("reference/halt")
    for category, _keywords, _severity, _retryable in _RULES:
        assert f"<code>{category}</code>" in text, f"{category} undocumented"
    # …and the one that is not in the table, because it is the absence of one.
    assert "unknown" in text


def test_the_halt_reference_agrees_about_what_may_be_retried():
    """Documenting a non-retryable category as retryable would send someone
    to re-run a thing that cannot succeed."""
    from orchestrator.agents.plugins.halt_classifier import _RULES

    text = _page_text("reference/halt")
    for category, _keywords, _severity, retryable in _RULES:
        row = text.split(f"<code>{category}</code>", 1)[1].split("</tr>", 1)[0]
        assert ("<td>yes</td>" in row) == retryable, (
            f"{category}: page and rule table disagree about retryable"
        )


def test_a_generator_that_raises_still_renders_a_page(monkeypatch):
    """A broken generator must not take the help site down — the reader gets
    the page and is told what failed."""
    def boom() -> str:
        raise RuntimeError("registry exploded")

    monkeypatch.setitem(help_html.PAGES, "reference/plugins",
                        ("Plugin reference", "Reference", boom))
    status, _headers, body = help_html.render_help_page("reference/plugins")
    text = body.decode()
    assert status == 200
    assert "could not be generated" in text
    assert "registry exploded" in text


# ── the hand-written pages ──────────────────────────────────────────


def test_concepts_is_a_real_category_in_the_sidebar():
    assert "Concepts" in _page_text("")


def test_every_internal_help_link_points_at_a_page_that_exists():
    """A dead link in documentation is worse than a missing page: it reads
    like the answer exists and you cannot find it."""
    import re

    dead: list[str] = []
    for slug in help_html.PAGES:
        text = _page_text(slug)
        for href in re.findall(r'href="/help/([a-z0-9/-]+)"', text):
            if href not in help_html.PAGES:
                dead.append(f"{slug or 'index'} -> /help/{href}")
    assert not dead, f"dead help links: {dead}"


def test_every_api_route_is_documented():
    """The routes page is hand-written, so it needs a guard the generated
    pages do not: a route added without a doc line."""
    import re
    from pathlib import Path

    from orchestrator.paths import PATHS

    source = (PATHS.workspace_root / "orchestrator" / "graph_dashboard.py")
    if not source.is_file():                     # pragma: no cover
        return
    real = set(re.findall(r'"(/api/[a-z0-9/_-]*)"', source.read_text()))
    documented = set(re.findall(r"/api/[a-z0-9/_-]+", _page_text("reference/routes")))
    missing = sorted(
        route for route in real
        if not any(route.startswith(d) or d.startswith(route) for d in documented)
    )
    assert not missing, f"undocumented API routes: {missing}"


def test_the_pages_that_explain_this_sprints_features_exist():
    """Written down because they were absent: every feature built in ERG-1
    S5b/S6/S7 was undocumented until someone looked."""
    for slug in ("concepts/sessions", "concepts/instructions",
                 "concepts/target-repo", "concepts/vendors",
                 "concepts/config", "concepts/graph",
                 "reference/work-order", "reference/halt",
                 "tutorials/target-repo", "runbooks/no-commits"):
        assert slug in help_html.PAGES, f"{slug} is missing"
        assert help_html.render_help_page(slug)[0] == 200
