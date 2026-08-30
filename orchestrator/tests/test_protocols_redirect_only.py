"""Tests for the redirect_only protocol entry.

The protocol is data-only — no behavior of its own. These tests pin the
regex contracts that prompt_compose (sender) and response_validator
(catcher) consume:

  - applies_when condition (same as manifest_only: context_window_in_wo)
  - must_contain_re anchors on '## Redirect'
  - must_not_contain_re rejects sibling protocols' headers (Manifest,
    Replace, Create) — without this, a model could emit Manifest+Redirect
    and pass both validators
  - copy_line_re matches both `delete:` and `add_import:` lines, with
    enough specificity to reject prose

These tests are how we know the protocol contract didn't drift after
edits to the registry.
"""
from __future__ import annotations

import re

from orchestrator import protocols as P


def test_redirect_only_registered():
    proto = P.get("redirect_only")
    assert proto is not None
    assert proto["applies_when"] == "context_window_in_wo"


def test_applies_when_context_window_present():
    wo = "<!-- BEGIN smart_grep context_window -->\n...\n<!-- END smart_grep context_window -->"
    assert P.applies("redirect_only", wo) is True


def test_does_not_apply_without_context_window():
    assert P.applies("redirect_only", "no context block here") is False


def test_must_contain_re_anchors_on_redirect_header():
    proto = P.get("redirect_only")
    pat = proto["must_contain_re"]
    assert re.search(pat, "## Redirect", re.MULTILINE)
    assert re.search(pat, "## Redirect\ndelete: foo from a.py", re.MULTILINE)
    # Must not match an inline mention or a different section.
    assert not re.search(pat, "see ## Redirect later", re.MULTILINE)
    assert not re.search(pat, "## Manifest\ncopy: foo -> a.py", re.MULTILINE)


def test_must_not_contain_re_rejects_sibling_protocol_headers():
    """Without this, a model could hedge by emitting Manifest+Redirect
    blocks together and pass both validators."""
    proto = P.get("redirect_only")
    pat = proto["must_not_contain_re"]
    assert re.search(pat, "## Manifest", re.MULTILINE)
    assert re.search(pat, "## Create: foo.py", re.MULTILINE)
    assert re.search(pat, "## Replace: bar.py", re.MULTILINE)
    # Must not flag the redirect header itself.
    assert not re.search(pat, "## Redirect", re.MULTILINE)


def test_copy_line_re_matches_delete_directives():
    proto = P.get("redirect_only")
    pat = proto["copy_line_re"]
    assert re.search(pat, "delete: _json_safe from orchestrator/mcp_server.py", re.MULTILINE)
    assert re.search(pat, "delete: ToolError from a/b.py", re.MULTILINE)


def test_copy_line_re_matches_add_import_directives():
    proto = P.get("redirect_only")
    pat = proto["copy_line_re"]
    assert re.search(
        pat,
        "add_import: from orchestrator.mcp_tools._helpers import _json_safe",
        re.MULTILINE,
    )
    assert re.search(
        pat,
        "add_import: import json",
        re.MULTILINE,
    )
    assert re.search(
        pat,
        "add_import: from .mcp_tools._helpers import _json_safe, ToolError, _safe_artifact_path",
        re.MULTILINE,
    )


def test_copy_line_re_rejects_prose_and_wrong_directives():
    proto = P.get("redirect_only")
    pat = proto["copy_line_re"]
    # Plain prose
    assert not re.search(pat, "I will delete the helpers and add imports", re.MULTILINE)
    # Wrong directive verb
    assert not re.search(pat, "remove: foo from a.py", re.MULTILINE)
    # Manifest's copy: line shouldn't satisfy redirect's pattern
    assert not re.search(
        pat, "copy: _json_safe -> orchestrator/mcp_tools/_helpers.py", re.MULTILINE,
    )
    # add_import without an import statement
    assert not re.search(pat, "add_import: orchestrator.mcp_tools._helpers", re.MULTILINE)


def test_min_copy_lines_is_one():
    """The validator gates on ≥1 directive present. apply_redirect itself
    enforces the deeper structural rule (delete and add_import both required)."""
    proto = P.get("redirect_only")
    assert int(proto["min_copy_lines"]) == 1


def test_format_block_shows_both_directive_kinds():
    """The sender stitches format_block into the system prompt; both
    directive kinds must appear so the model sees both shapes."""
    proto = P.get("redirect_only")
    fb = proto["format_block"]
    assert "delete:" in fb
    assert "add_import:" in fb
    assert "## Redirect" in fb
