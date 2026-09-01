"""reviewer/cli_review — the fail-closed contract, proven without a vendor.

The plugin's docstring promises ``blocked`` on: no sha, no diff, a timeout,
an unparseable reply, a vendor error. Each promise gets a test that drives
the real code path with a shell stand-in for the CLI, and the claude
envelope is exercised through a fake ``claude`` script that echoes what
``--output-format json`` really prints. Nothing here calls a vendor.

The plugin ran 30 times in the last 40 gdx-dispatch runs before it had a
single test; the committed graph has depended on it since 2026-08-26.
"""
from __future__ import annotations

import dataclasses
import json
import os
import stat
import subprocess
from pathlib import Path

import pytest

from orchestrator.agents import _REGISTRY
from orchestrator.agents.plugins.reviewer_cli_review import (
    CliReviewReviewer,
    _parse_verdict,
)

STAND_IN = ["sh", "-c", 'echo \'{"verdict":"accept","reason":"stand-in"}\'', "stand-in"]


@pytest.fixture
def repo(tmp_path: Path) -> tuple[Path, str]:
    """A real git repo with one non-empty commit; returns (path, sha)."""
    r = tmp_path / "repo"
    r.mkdir()
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@x"}

    def git(*a: str) -> str:
        return subprocess.run(["git", *a], cwd=r, capture_output=True, text=True,
                              check=True, env=env).stdout.strip()
    git("init", "-q")
    (r / "app.py").write_text("def add(a, b):\n    return a + b\n")
    git("add", "app.py")
    git("commit", "-q", "-m", "add: the function under review")
    return r, git("rev-parse", "HEAD")


def _fake_claude(tmp_path: Path, envelope: dict, capture: Path | None = None) -> Path:
    """A ``claude`` on disk that prints one JSON envelope line, like
    ``--output-format json`` does, optionally saving its stdin."""
    script = tmp_path / "bin" / "claude"
    script.parent.mkdir(exist_ok=True)
    tee = f"cat > {capture} ;" if capture else "cat > /dev/null ;"
    script.write_text(f"#!/bin/sh\n{tee}\nprintf '%s\\n' '{json.dumps(envelope)}'\n")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return script


# ── registration ─────────────────────────────────────────────────────


def test_it_is_registered_as_reviewer_cli_review():
    """The committed gdx-dispatch graph names this kind on two nodes; an
    unregistered kind fails graph validation."""
    assert ("reviewer", "cli_review") in _REGISTRY
    schema = CliReviewReviewer.config_schema()
    assert schema["properties"]["cli_cmd"]["default"][0] == "claude"
    assert schema["additionalProperties"] is False


def test_the_default_claude_command_cannot_write_through_git_output():
    """``Bash(git show *)`` admits ``git show --output=<file>`` — a write
    through a flag, which the redirect check never sees. The deny rule
    wins over the allowlist."""
    cmd = CliReviewReviewer.config_schema()["properties"]["cli_cmd"]["default"]
    assert "--disallowedTools" in cmd
    assert cmd[cmd.index("--disallowedTools") + 1] == "Bash(git *--output*)"
    assert "Edit" not in cmd[cmd.index("--tools") + 1]
    assert "Write" not in cmd[cmd.index("--tools") + 1]


def test_the_dashboard_offers_no_always_accept_preset():
    """A one-click "always accepts" preset on a security gate is not a
    testing aid, it is a bypass in a dropdown."""
    presets = CliReviewReviewer.config_schema()["properties"]["cli_cmd"]["x-presets"]
    for p in presets:
        assert "accept" not in json.dumps(p["value"]), p["label"]


# ── fail-closed: every path the docstring promises ───────────────────


def test_no_repo_path_is_blocked():
    v = CliReviewReviewer(cli_cmd=STAND_IN).review("abc123", Path("/dev/null"))
    assert v.verdict == "blocked" and "repo_path" in v.reason


@pytest.mark.parametrize("sha", ["", "HEAD"])
def test_no_sha_is_blocked(repo, sha):
    r, _ = repo
    v = CliReviewReviewer(cli_cmd=STAND_IN, repo_path=str(r)).review(sha, Path("/dev/null"))
    assert v.verdict == "blocked" and "commit_sha" in v.reason


def test_unknown_sha_is_blocked(repo):
    r, _ = repo
    v = CliReviewReviewer(cli_cmd=STAND_IN, repo_path=str(r)).review(
        "0000000000000000000000000000000000000000", Path("/dev/null"))
    assert v.verdict == "blocked" and "git show failed" in v.reason


def test_empty_diff_is_blocked(repo):
    r, _ = repo
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@x"}
    subprocess.run(["git", "commit", "-q", "--allow-empty", "-m", "nothing"],
                   cwd=r, check=True, env=env)
    empty = subprocess.run(["git", "rev-parse", "HEAD"], cwd=r, capture_output=True,
                           text=True, check=True).stdout.strip()
    v = CliReviewReviewer(cli_cmd=STAND_IN, repo_path=str(r)).review(empty, Path("/dev/null"))
    assert v.verdict == "blocked" and "empty diff" in v.reason


def test_timeout_is_blocked_not_accepted(repo):
    r, sha = repo
    v = CliReviewReviewer(cli_cmd=["sh", "-c", "sleep 5", "slow"], repo_path=str(r),
                          timeout_s=1).review(sha, Path("/dev/null"))
    assert v.verdict == "blocked" and "timed out after 1s" in v.reason


def test_missing_vendor_binary_is_blocked(repo):
    r, sha = repo
    v = CliReviewReviewer(cli_cmd=["/nonexistent/reviewer-bin"], repo_path=str(r)).review(
        sha, Path("/dev/null"))
    assert v.verdict == "blocked" and "could not run" in v.reason


def test_nonzero_exit_with_no_output_is_blocked(repo):
    r, sha = repo
    v = CliReviewReviewer(cli_cmd=["sh", "-c", "echo boom >&2; exit 3", "x"],
                          repo_path=str(r)).review(sha, Path("/dev/null"))
    assert v.verdict == "blocked" and "exited 3" in v.reason and "boom" in v.reason


def test_reply_without_a_verdict_is_blocked(repo):
    r, sha = repo
    v = CliReviewReviewer(cli_cmd=["sh", "-c", "echo looks fine to me", "x"],
                          repo_path=str(r)).review(sha, Path("/dev/null"))
    assert v.verdict == "blocked" and "no verdict JSON" in v.reason


def test_an_unknown_verdict_word_is_blocked(repo):
    r, sha = repo
    v = CliReviewReviewer(
        cli_cmd=["sh", "-c", 'echo \'{"verdict":"approve","reason":"sure"}\'', "x"],
        repo_path=str(r)).review(sha, Path("/dev/null"))
    assert v.verdict == "blocked"


def test_a_hung_git_is_blocked_not_an_exception(repo, monkeypatch):
    """``git show -p`` has a 30s timeout; until 2026-08-28 the timeout
    escaped ``_review`` as TimeoutExpired and errored the node instead of
    returning the blocked verdict the docstring promised."""
    import orchestrator.agents.plugins.reviewer_cli_review as mod
    r, sha = repo
    real_run = mod.subprocess.run

    def hang_on_git(argv, **kw):
        if argv and argv[0] == "git":
            raise mod.subprocess.TimeoutExpired(argv, kw.get("timeout", 30))
        return real_run(argv, **kw)
    monkeypatch.setattr(mod.subprocess, "run", hang_on_git)
    v = CliReviewReviewer(cli_cmd=STAND_IN, repo_path=str(r)).review(sha, Path("/dev/null"))
    assert v.verdict == "blocked" and "git timed out" in v.reason


def test_claude_error_envelope_is_blocked(repo, tmp_path):
    r, sha = repo
    fake = _fake_claude(tmp_path, {"type": "result", "is_error": True,
                                   "result": "Not logged in"})
    v = CliReviewReviewer(cli_cmd=[str(fake)], repo_path=str(r)).review(sha, Path("/dev/null"))
    assert v.verdict == "blocked" and "Not logged in" in v.reason


# ── the happy path, and what reaches the reviewer ────────────────────


def test_a_well_formed_reply_becomes_a_verdict(repo):
    r, sha = repo
    v = CliReviewReviewer(cli_cmd=STAND_IN, repo_path=str(r)).review(sha, Path("/dev/null"))
    assert v.verdict == "accept"
    assert v.reason.startswith("[sh, ") and v.reason.endswith("s] stand-in")
    assert getattr(v, "cost_usd", None) == 0.0, "no cost is reported for a non-claude CLI"


def test_claude_envelope_yields_verdict_model_and_cost(repo, tmp_path):
    r, sha = repo
    inner = json.dumps({"verdict": "redo", "reason": "returns a+b for strings too"})
    fake = _fake_claude(tmp_path, {
        "type": "result", "is_error": False, "result": inner,
        "total_cost_usd": 0.0123, "modelUsage": {"claude-haiku-4-5": {"inputTokens": 1}},
    })
    v = CliReviewReviewer(cli_cmd=[str(fake)], repo_path=str(r)).review(sha, Path("/dev/null"))
    assert v.verdict == "redo"
    assert v.reason.startswith("[claude-haiku-4-5, ")
    assert v.reason.endswith("returns a+b for strings too")
    assert getattr(v, "cost_usd") == pytest.approx(0.0123), (
        "graph_runtime._actual_cost reads cost_usd; a dollar cap must see this node")


def test_the_reviewer_is_handed_the_diff_and_the_work_order(repo, tmp_path):
    r, sha = repo
    task = tmp_path / "wo-001.md"
    task.write_text("---\nstatus: in_progress\n---\nAcceptance: add() exists\n")
    captured = tmp_path / "prompt.txt"
    fake = _fake_claude(tmp_path, {"type": "result", "is_error": False,
                                   "result": '{"verdict":"accept","reason":"ok"}'},
                        capture=captured)
    CliReviewReviewer(cli_cmd=[str(fake)], repo_path=str(r)).review(sha, task)
    prompt = captured.read_text()
    assert "Acceptance: add() exists" in prompt
    assert "+def add(a, b):" in prompt, "the diff body is inlined"
    assert sha in prompt
    assert "change nothing" in prompt


def test_a_long_diff_is_truncated_and_says_so(repo, tmp_path):
    r, sha = repo
    captured = tmp_path / "prompt.txt"
    fake = _fake_claude(tmp_path, {"type": "result", "is_error": False,
                                   "result": '{"verdict":"accept","reason":"ok"}'},
                        capture=captured)
    CliReviewReviewer(cli_cmd=[str(fake)], repo_path=str(r), max_diff_bytes=40).review(
        sha, Path("/dev/null"))
    assert "truncated" in captured.read_text()


def test_sha_and_task_come_from_upstream_when_the_runtime_passes_head(repo, tmp_path):
    """``${commit_sha}`` cannot resolve from an implementer's dataclass, so the
    runtime hands HEAD and the plugin takes the sha off upstream outputs."""
    from types import SimpleNamespace
    r, sha = repo
    task = tmp_path / "wo-002.md"
    task.write_text("Acceptance: upstream task\n")
    captured = tmp_path / "prompt.txt"
    fake = _fake_claude(tmp_path, {"type": "result", "is_error": False,
                                   "result": '{"verdict":"accept","reason":"ok"}'},
                        capture=captured)
    upstream = {"impl": SimpleNamespace(output=SimpleNamespace(
        commit_sha=sha, task_md_path=str(task)))}
    v = CliReviewReviewer(cli_cmd=[str(fake)], repo_path=str(r)).review_with_inputs(
        "HEAD", Path("/dev/null"), None, upstream)
    assert v.verdict == "accept"
    prompt = captured.read_text()
    assert sha in prompt and "Acceptance: upstream task" in prompt


def test_no_upstream_sha_stays_blocked():
    """review_with_inputs must not fall back to HEAD — that would review
    whatever happened to be checked out, not what the implementer did."""
    v = CliReviewReviewer(cli_cmd=STAND_IN, repo_path="/tmp").review_with_inputs(
        "HEAD", Path("/dev/null"), None, {"impl": object()})
    assert v.verdict == "blocked" and "commit_sha" in v.reason


# ── the parser ───────────────────────────────────────────────────────


def test_two_parseable_verdicts_that_disagree_are_blocked():
    """A reviewer that ends by quoting what it would NOT say used to be read
    as saying it (last object won). Disagreement is no answer."""
    text = ('{"verdict": "blocked", "reason": "the migration drops a column"} '
            'To be clear, I did NOT return {"verdict": "accept", "reason": "fine"}.')
    assert _parse_verdict(text) is None


def test_the_same_verdict_twice_is_still_that_verdict():
    text = ('First pass: {"verdict": "redo", "reason": "missing test"}\n'
            'Final: {"verdict": "redo", "reason": "missing test for add()"}')
    got = _parse_verdict(text)
    assert got is not None and got["verdict"] == "redo"
    assert got["reason"] == "missing test for add()", "the last one is the answer"


def test_an_echoed_template_beside_a_malformed_answer_is_blocked():
    """The protocol hands the model the string ``"verdict": "accept"`` inside
    its own template. Echo the template, botch the real JSON, and the old
    first-word fallback said accept."""
    template = '{"verdict": "accept"|"redo"|"blocked", "reason": "<one specific sentence>"}'
    text = f'You asked for {template}. Mine: {{"verdict": "blocked", "reason": "it "breaks" json"}}'
    assert _parse_verdict(text) is None


def test_an_echoed_template_beside_a_real_answer_is_the_real_answer():
    template = '{"verdict": "accept"|"redo"|"blocked", "reason": "<one specific sentence>"}'
    text = f'Format: {template}\n{{"verdict": "redo", "reason": "off by one"}}'
    got = _parse_verdict(text)
    assert got is not None and got["verdict"] == "redo"


def test_parser_survives_a_raw_newline_inside_the_reason():
    text = '{"verdict": "accept",\n "reason": "first line\nsecond line"}'
    got = _parse_verdict(text)
    assert got is not None and got["verdict"] == "accept"


def test_parser_falls_back_to_the_verdict_pair_when_prose_breaks_the_json():
    text = 'Verdict: {"verdict": "blocked", "reason": "the "quoted" word broke json"}'
    got = _parse_verdict(text)
    assert got is not None and got["verdict"] == "blocked"


def test_parser_returns_none_when_there_is_no_verdict_at_all():
    assert _parse_verdict("I accept that this looks correct.") is None


def test_the_cost_is_a_field_that_survives_serialization(repo, tmp_path):
    """2026-09-01: ``cost_usd`` was set as an attribute after construction and
    vanished under ``asdict`` — no state.json ever carried it, and MCP run_cost
    summed $0.00. The runtime copies the ``usage`` *field* onto the node
    record. Mutation: drop ``usage=`` from the Verdict → ``asdict`` gives None."""
    r, sha = repo
    inner = json.dumps({"verdict": "accept", "reason": "fine"})
    fake = _fake_claude(tmp_path, {
        "type": "result", "is_error": False, "result": inner,
        "total_cost_usd": 0.0123, "modelUsage": {"claude-haiku-4-5": {"inputTokens": 1}},
    })
    v = CliReviewReviewer(cli_cmd=[str(fake)], repo_path=str(r)).review(sha, Path("/dev/null"))
    usage = dataclasses.asdict(v)["usage"]
    assert usage["cost_usd"] == pytest.approx(0.0123)
    assert usage["model"] == "claude-haiku-4-5"
    assert usage["provider"] == "claude-cli" and usage["source"] == "cli"
    assert getattr(v, "cost_usd") == pytest.approx(0.0123), "the attribute stays for older readers"
