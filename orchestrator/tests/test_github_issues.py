"""Issues as the way in, and the way back out.

Doug, 2026-08-25: *"It would be nice if there was a github issue filed that
we could have a trigger for it"* — and, separately, that nothing told him when
a run stopped: a halt wrote a markdown file you had to know to go and read.

Both are the same feature. An issue is where work already gets described, it
reaches a phone, other people can file one, and it already has a notification
system — so the loop can answer where the request was made instead of this
project inventing an inbox.

**An issue becomes a work-order file, and that is the whole design.** Nothing
downstream — picker, grounding, implementer, push, pull request — learns
anything about GitHub. The properties worth holding down are therefore small
and mostly about not doing damage twice:

* one work-order per issue, identified by number, so a re-poll is a no-op
* renaming an issue does not produce a second work-order
* a comment that fails to post never fails a run that did its work
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from orchestrator import github_issues
from orchestrator.agents.plugins.primitive_github_issue_report import (
    GitHubIssueReportPrimitive,
)


def _issue(number=2, title="Round prices half-up", body="because of X",
           labels=("bug",)):
    return {
        "number": number, "title": title, "body": body,
        "url": f"https://github.com/o/r/issues/{number}",
        "author": {"login": "freePerro"},
        "labels": [{"name": n} for n in labels],
    }


def _stub_gh(monkeypatch, payload, code=0, stderr=""):
    def fake(argv, **kwargs):
        fake.argv = list(argv)
        return subprocess.CompletedProcess(argv, code, payload, stderr)
    monkeypatch.setattr(github_issues.subprocess, "run", fake)
    monkeypatch.setattr(github_issues.shutil, "which", lambda _b: "/usr/bin/gh")
    return fake


# ── reading issues ──────────────────────────────────────────────────


def test_open_issues_are_read_from_gh(monkeypatch):
    _stub_gh(monkeypatch, json.dumps([_issue()]))
    assert github_issues.list_open_issues(repo="o/r")[0]["number"] == 2


def test_a_label_filter_is_passed_through(monkeypatch):
    seen = _stub_gh(monkeypatch, "[]")
    github_issues.list_open_issues(repo="o/r", label="ai-pitlane")
    assert "--label" in seen.argv and "ai-pitlane" in seen.argv


def test_only_open_issues_are_asked_for(monkeypatch):
    """A closed issue is a request that was withdrawn or already done."""
    seen = _stub_gh(monkeypatch, "[]")
    github_issues.list_open_issues(repo="o/r")
    assert seen.argv[seen.argv.index("--state") + 1] == "open"


def test_a_missing_gh_is_a_readable_refusal(monkeypatch):
    monkeypatch.setattr(github_issues.shutil, "which", lambda _b: None)
    with pytest.raises(github_issues.IssueError, match="not on PATH"):
        github_issues.list_open_issues()


def test_gh_failing_is_a_readable_refusal(monkeypatch):
    _stub_gh(monkeypatch, "", code=1, stderr="could not resolve repository")
    with pytest.raises(github_issues.IssueError, match="resolve repository"):
        github_issues.list_open_issues(repo="o/r")


def test_non_json_from_gh_is_a_readable_refusal(monkeypatch):
    _stub_gh(monkeypatch, "not json at all")
    with pytest.raises(github_issues.IssueError, match="not JSON"):
        github_issues.list_open_issues(repo="o/r")


# ── becoming a work-order ───────────────────────────────────────────


def test_an_issue_becomes_a_pending_work_order(tmp_path, monkeypatch):
    """Born pending, unlike the template: filing an issue IS the request, so
    there is nothing further to confirm."""
    _stub_gh(monkeypatch, json.dumps([_issue()]))
    result = github_issues.materialise(tmp_path, repo="o/r")
    assert len(result["created"]) == 1

    from orchestrator.agents.plugins.primitive_work_order_picker import (
        _parse_frontmatter,
    )
    written = (tmp_path / result["created"][0]).read_text()
    frontmatter = _parse_frontmatter(written)
    assert frontmatter["status"] == "pending"
    assert frontmatter["issue"] == "2"


def test_the_issue_number_travels_with_the_work_order(tmp_path, monkeypatch):
    """So a report can answer on the issue, and a PR can close it."""
    _stub_gh(monkeypatch, json.dumps([_issue(number=41)]))
    github_issues.materialise(tmp_path, repo="o/r")
    written = next(tmp_path.glob("issue-41-*.md")).read_text()
    assert "issue: 41" in written and "/issues/41" in written


def test_the_issue_body_is_the_goal(tmp_path, monkeypatch):
    _stub_gh(monkeypatch, json.dumps([_issue(body="the tax rounds twice")]))
    github_issues.materialise(tmp_path, repo="o/r")
    assert "the tax rounds twice" in next(tmp_path.glob("issue-*.md")).read_text()


def test_an_issue_with_no_body_says_so_rather_than_inventing_one(
    tmp_path, monkeypatch
):
    """Guessing what an empty issue wants is how an agent writes the wrong
    thing confidently."""
    _stub_gh(monkeypatch, json.dumps([_issue(body="")]))
    github_issues.materialise(tmp_path, repo="o/r")
    written = next(tmp_path.glob("issue-*.md")).read_text()
    assert "ask before guessing" in written


def test_polling_twice_creates_one_work_order(tmp_path, monkeypatch):
    """The poll runs every couple of minutes forever. Idempotency is the
    difference between a queue and a flood."""
    _stub_gh(monkeypatch, json.dumps([_issue()]))
    first = github_issues.materialise(tmp_path, repo="o/r")
    second = github_issues.materialise(tmp_path, repo="o/r")
    assert len(first["created"]) == 1
    assert second["created"] == [] and len(second["skipped"]) == 1
    assert len(list(tmp_path.glob("issue-*.md"))) == 1


def test_renaming_an_issue_does_not_create_a_second_work_order(
    tmp_path, monkeypatch
):
    """Identity is the number, not the title."""
    _stub_gh(monkeypatch, json.dumps([_issue(title="First title")]))
    github_issues.materialise(tmp_path, repo="o/r")
    _stub_gh(monkeypatch, json.dumps([_issue(title="Completely different now")]))
    second = github_issues.materialise(tmp_path, repo="o/r")
    assert second["created"] == []
    assert len(list(tmp_path.glob("issue-*.md"))) == 1


def test_no_issues_is_a_normal_outcome(tmp_path, monkeypatch):
    """Writing nothing is what "no new work" looks like, not an error."""
    _stub_gh(monkeypatch, "[]")
    assert github_issues.materialise(tmp_path, repo="o/r") == {
        "created": [], "skipped": [], "issues": 0}


def test_a_hostile_title_cannot_escape_the_queue_directory(tmp_path, monkeypatch):
    _stub_gh(monkeypatch, json.dumps([_issue(title="../../etc/passwd")]))
    result = github_issues.materialise(tmp_path, repo="o/r")
    written = tmp_path / result["created"][0]
    assert written.parent == tmp_path
    assert ".." not in written.name


def test_the_work_order_is_the_shape_the_picker_expects(tmp_path, monkeypatch):
    """It has to be pickable, or the whole path stops at the first node."""
    from orchestrator.agents.plugins.primitive_work_order_picker import (
        _pick_next_eligible,
    )

    _stub_gh(monkeypatch, json.dumps([_issue()]))
    github_issues.materialise(tmp_path, repo="o/r")
    picked = _pick_next_eligible(tmp_path)
    assert picked is not None and picked[0].name.startswith("issue-2-")


# ── answering on the issue ──────────────────────────────────────────


def _report(inputs, monkeypatch, posted=True, **config):
    import orchestrator.agents.plugins.primitive_github_issue_report as mod

    calls = []

    def fake(argv, **kwargs):
        calls.append(list(argv))
        return subprocess.CompletedProcess(
            argv, 0 if posted else 1, "", "" if posted else "no such issue")

    monkeypatch.setattr(github_issues.subprocess, "run", fake)
    monkeypatch.setattr(github_issues.shutil, "which", lambda _b: "/usr/bin/gh")
    result = GitHubIssueReportPrimitive().run(inputs, None, config)
    return result, calls


def test_a_run_from_an_issue_gets_a_comment(monkeypatch):
    result, calls = _report(
        {"pick": {"frontmatter": {"issue": "2"}, "repo_path": "/tmp"},
         "pr": {"url": "https://github.com/o/r/pull/5"}},
        monkeypatch)
    assert result["ok"] and result["commented"] and result["issue"] == 2
    body = calls[0][calls[0].index("--body") + 1]
    assert "/pull/5" in body


def test_a_run_that_did_not_come_from_an_issue_is_not_a_failure(monkeypatch):
    result, calls = _report({"pick": {"slice_id": "wo-001"}}, monkeypatch)
    assert result["ok"] is True and result["commented"] is False
    assert calls == []


def test_a_failure_is_reported_not_only_a_success(monkeypatch):
    """A node that comments only on success goes quiet exactly when you need
    it — silence then looks identical to the loop never having run."""
    result, calls = _report(
        {"pick": {"frontmatter": {"issue": "2"}},
         "push": {"ok": False, "error": "refusing to push to 'main'"}},
        monkeypatch)
    assert result["outcome"] == "failed"
    body = calls[0][calls[0].index("--body") + 1]
    assert "did **not** complete" in body and "refusing to push" in body
    assert "nothing was merged" in body


def test_only_on_failure_suppresses_a_success_comment(monkeypatch):
    result, calls = _report(
        {"pick": {"frontmatter": {"issue": "2"}}}, monkeypatch,
        only_on_failure=True)
    assert result["commented"] is False and calls == []


def test_a_comment_that_will_not_post_does_not_fail_the_run(monkeypatch, caplog):
    """The work already happened. Losing the comment must not lose the run."""
    with caplog.at_level("WARNING"):
        result, _calls = _report(
            {"pick": {"frontmatter": {"issue": "2"}}}, monkeypatch, posted=False)
    assert result["commented"] is False
    assert "did not post" in result["error"]
    assert any("could not comment" in r.message for r in caplog.records)


def test_the_comment_says_a_machine_wrote_it(monkeypatch):
    _result, calls = _report({"pick": {"frontmatter": {"issue": "2"}}}, monkeypatch)
    body = calls[0][calls[0].index("--body") + 1]
    assert body.startswith("**ai-pitlane**")


def test_the_issue_number_is_found_wherever_it_rides(monkeypatch):
    for inputs in (
        {"a": {"issue": 7}},
        {"a": {"frontmatter": {"issue": "7"}}},
        {"a": {"nothing": 1}, "b": {"frontmatter": {"issue": 7}}},
    ):
        result, _calls = _report(inputs, monkeypatch)
        assert result.get("issue") == 7, inputs


def test_a_non_numeric_issue_field_is_ignored(monkeypatch):
    result, calls = _report({"a": {"frontmatter": {"issue": "not-a-number"}}},
                            monkeypatch)
    assert result["commented"] is False and calls == []


def test_the_node_is_registered():
    from orchestrator.agents import _builtin_registry  # noqa: F401
    from orchestrator.agents import _REGISTRY

    assert ("primitive", "github_issue_report") in _REGISTRY


# ── a declared default has to be a real default ─────────────────────


def test_a_primitives_declared_defaults_are_actually_applied():
    """Primitives get a raw dict at call time and have no constructor, so
    nothing applies what `config_schema` declares — unlike an implementer,
    whose Python default arguments do the job. A default written only in the
    schema is prose.

    Found by a test failing on a missing comment prefix; the sweep turned up
    four plugins, all written this week, and none of the pre-existing ones.
    """
    from orchestrator.agents import _builtin_registry, _REGISTRY  # noqa: F401
    from orchestrator.agents import with_schema_defaults

    for kind in ("git_push", "github_pr", "github_merge", "github_issue_report"):
        plugin = _REGISTRY[("primitive", kind)]
        declared = {
            key: spec["default"]
            for key, spec in (plugin.config_schema()["properties"]).items()
            if isinstance(spec, dict) and "default" in spec
        }
        applied = with_schema_defaults(plugin, {})
        assert applied == declared, f"{kind} loses its declared defaults"


def test_an_explicit_value_always_beats_the_default():
    from orchestrator.agents import with_schema_defaults
    from orchestrator.agents.plugins.primitive_github_merge import (
        GitHubMergePrimitive,
    )

    applied = with_schema_defaults(GitHubMergePrimitive, {"method": "rebase"})
    assert applied["method"] == "rebase"


def test_an_explicitly_falsy_value_is_not_overwritten():
    """`require_ready: false` is a decision, not an absence. Filling it in
    would silently re-enable the guard the user turned off."""
    from orchestrator.agents import with_schema_defaults
    from orchestrator.agents.plugins.primitive_github_merge import (
        GitHubMergePrimitive,
    )

    applied = with_schema_defaults(GitHubMergePrimitive, {"require_ready": False})
    assert applied["require_ready"] is False


def test_a_plugin_with_no_schema_is_left_alone():
    from orchestrator.agents import with_schema_defaults

    assert with_schema_defaults(object(), {"a": 1}) == {"a": 1}


def test_the_push_node_uses_its_declared_branch_default(tmp_path):
    """`branch` defaults to ${slice_id}. Before the fix an empty config made
    it error "no branch name configured" instead — the declared default was
    unreachable."""
    from orchestrator.agents.plugins.primitive_git_push import GitPushPrimitive

    result = GitPushPrimitive().run({}, None, {})
    assert "still ${slice_id}" in result["error"] or "${slice_id}" in result["error"]


# ── a question is not a failure (docs/0014) ──────────────────────────


_DECISION = {
    "ok": False, "applies": True, "outcome": "needs_decision",
    "error": "needs_decision: D1 Round how? — implementer asked D1",
    "status": "needs_decision",
    "task_md_path": "/queue/issue-2-round.md",
    "questions": [{"id": "D1", "question": "Round how?",
                   "options": ["half-up", "even"], "recommended": "half-up"}],
}


def test_a_parked_question_is_posted_as_a_question(monkeypatch):
    """impl's own "no new commits" rides along in the inputs and must NOT be
    what the comment leads with."""
    from dataclasses import dataclass

    @dataclass
    class _Impl:
        success: bool
        error: str

    result, calls = _report(
        {"pick": {"frontmatter": {"issue": "2"}, "repo_path": "/tmp"},
         "impl": _Impl(False, "no new commits after dispatch; the agent said: I need a decision"),
         "decision_gate": _DECISION},
        monkeypatch)
    assert result["commented"] and result["outcome"] == "needs_decision"
    body = calls[0][calls[0].index("--body") + 1]
    assert "stopped to ask" in body
    assert "**D1** — Round how?" in body
    assert "half-up" in body and "would pick this" in body
    assert "issue-2-round.md" in body and "status: pending" in body
    assert "did **not** complete" not in body
    assert "no new commits" not in body


def test_a_blocked_second_round_says_rewrite(monkeypatch):
    result, calls = _report(
        {"pick": {"frontmatter": {"issue": "2"}},
         "decision_gate": {**_DECISION, "outcome": "blocked", "status": "blocked"}},
        monkeypatch)
    assert result["outcome"] == "needs_decision"
    body = calls[0][calls[0].index("--body") + 1]
    assert "**blocked**" in body and "rewriting" in body


def test_only_on_failure_still_posts_a_question(monkeypatch):
    result, calls = _report(
        {"pick": {"frontmatter": {"issue": "2"}}, "decision_gate": _DECISION},
        monkeypatch, only_on_failure=True)
    assert result["commented"] and len(calls) == 1


def test_a_gate_that_had_nothing_to_do_changes_nothing(monkeypatch):
    result, calls = _report(
        {"pick": {"frontmatter": {"issue": "2"}},
         "decision_gate": {"ok": True, "applies": False, "outcome": "no_decision"},
         "pr": {"url": "https://github.com/o/r/pull/5"}},
        monkeypatch)
    assert result["outcome"] == "ok"
    assert "/pull/5" in calls[0][calls[0].index("--body") + 1]
