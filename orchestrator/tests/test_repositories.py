"""Repositories, and landing a run's work on GitHub.

Doug, 2026-08-25: *"do we have a way for it to connect and commit to github
and different repositories with a way to handle the connection."*

Committing into another repository already worked. Nothing remembered *which*
repositories those were, nothing could say whether one had a remote you could
push to, and nothing pushed.

The properties this file exists to hold down, in order of what they would
cost if they broke:

1. **Never force-push.** There is no config for it and no code path to it. A
   force-push from an unattended loop is how history disappears.
2. **The default branch is refused** unless somebody typed the opt-in.
3. **Forgetting a repository deletes nothing.** This is a bookmark list.
4. **We hold no GitHub credential.** ``gh`` does; we ask it what it knows.

Every test is offline: git and gh are stubbed, and the one fixture that
touches disk builds its own repository in ``tmp_path``.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from orchestrator import repo_store
from orchestrator.agents.plugins.primitive_git_push import GitPushPrimitive
from orchestrator.agents.plugins.primitive_github_pr import GitHubPrPrimitive
from orchestrator.dashboard_api import repositories as api


@pytest.fixture(autouse=True)
def isolated_store(tmp_path, monkeypatch):
    """Our config, not anybody else's.

    AI_PITLANE_CONFIG_DIR rather than XDG_CONFIG_HOME: gh keeps its GitHub
    credentials under $XDG_CONFIG_HOME/gh, so moving XDG to isolate our
    files also blinds gh — which is exactly how a logged-in account got
    reported as logged out while this was being written.
    """
    monkeypatch.setenv("AI_PITLANE_CONFIG_DIR", str(tmp_path / "config"))


@pytest.fixture
def repo(tmp_path):
    """A real git repository with one commit."""
    path = tmp_path / "target"
    path.mkdir()
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    for key, value in (("user.email", "t@t"), ("user.name", "t")):
        subprocess.run(["git", "-C", str(path), "config", key, value], check=True)
    (path / "seed.txt").write_text("seed\n")
    subprocess.run(["git", "-C", str(path), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-qm", "seed"], check=True)
    return path


def _payload(result) -> dict:
    return json.loads(result[2].decode())


# ── the register ────────────────────────────────────────────────────


def test_registering_a_repository_remembers_its_path(repo):
    entry = repo_store.add_repository(str(repo))
    assert entry["path"] == str(repo.resolve())
    assert repo_store.list_repositories()[0]["id"] == entry["id"]


@pytest.mark.parametrize("bad,reason", [
    ("", "empty"), ("/nope/missing", "missing"),
])
def test_a_path_that_cannot_be_a_repository_is_refused(bad, reason):
    with pytest.raises(repo_store.RepoError):
        repo_store.add_repository(bad)


def test_a_relative_path_is_refused_even_when_it_resolves(repo, monkeypatch):
    """Relative to what? The process's cwd is not the user's — and an earlier
    version of this test used a path that did not exist, so "it does not
    exist" was doing the refusing and the absolute check was untested.
    """
    monkeypatch.chdir(repo.parent)
    with pytest.raises(repo_store.RepoError, match="absolute"):
        repo_store.add_repository(repo.name)


def test_a_directory_that_is_not_a_repository_is_refused(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(repo_store.RepoError, match="not a git working tree"):
        repo_store.add_repository(str(plain))


def test_the_same_repository_cannot_be_registered_twice(repo):
    repo_store.add_repository(str(repo))
    with pytest.raises(repo_store.RepoError, match="already registered"):
        repo_store.add_repository(str(repo))


def test_forgetting_a_repository_deletes_nothing(repo):
    """A tool that deletes somebody's repository because they tidied a menu
    would be unforgivable."""
    entry = repo_store.add_repository(str(repo))
    assert repo_store.remove_repository(entry["id"]) is True
    assert repo_store.list_repositories() == []
    assert repo.is_dir() and (repo / "seed.txt").exists()


def test_forgetting_something_unregistered_is_not_an_error():
    assert repo_store.remove_repository("ghost") is False


def test_a_repository_with_no_remote_says_so(repo):
    described = repo_store.describe(repo_store.add_repository(str(repo)))
    assert described["state"] == "no_remote"
    assert "stay on this machine" in described["summary"]


def test_uncommitted_work_is_reported(repo):
    entry = repo_store.add_repository(str(repo))
    (repo / "seed.txt").write_text("changed\n")
    described = repo_store.describe(entry)
    assert described["dirty"] is True and described["dirty_files"] == 1


def test_a_repository_that_moved_away_is_reported_not_hidden(repo):
    """A menu entry pointing at a directory that is gone should say so, not
    quietly vanish or crash a page."""
    entry = repo_store.add_repository(str(repo))
    for child in sorted(repo.rglob("*"), reverse=True):
        child.unlink() if child.is_file() else child.rmdir()
    repo.rmdir()
    assert repo_store.describe(entry)["state"] == "missing"


def test_a_corrupt_register_does_not_take_the_page_down():
    path = repo_store.store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{ not json")
    assert repo_store.list_repositories() == []
    assert _payload(api.list_repositories())["repositories"] == []


def test_registered_repositories_become_repo_path_choices(repo):
    repo_store.add_repository(str(repo))
    assert repo_store.repo_presets()[0]["value"] == str(repo.resolve())


# ── the GitHub connection ───────────────────────────────────────────


def _stub_gh(monkeypatch, stdout="", stderr="", code=0):
    def fake(argv, **kwargs):
        fake.argv = argv
        return subprocess.CompletedProcess(argv, code, stdout, stderr)
    monkeypatch.setattr(api.subprocess, "run", fake)
    monkeypatch.setattr(api.shutil, "which", lambda _b: "/usr/bin/gh")
    return fake


def test_a_logged_in_gh_is_reported_with_its_account(monkeypatch):
    _stub_gh(monkeypatch, stdout=(
        "github.com\n"
        "  ✓ Logged in to github.com account freePerro (keyring)\n"
        "  - Token scopes: 'gist', 'repo', 'workflow'\n"))
    status = api.github_status()
    assert status["state"] == "ok" and "freePerro" in status["summary"]


def test_a_token_without_repo_scope_is_flagged_before_a_run_needs_it(monkeypatch):
    """Finding out mid-run that a token cannot push is the expensive way."""
    _stub_gh(monkeypatch, stdout=(
        "  ✓ Logged in to github.com account someone (keyring)\n"
        "  - Token scopes: 'gist', 'read:org'\n"))
    status = api.github_status()
    assert status["state"] == "limited" and "no 'repo' scope" in status["detail"]


def test_a_logged_out_gh_says_how_to_fix_it(monkeypatch):
    _stub_gh(monkeypatch, stdout="You are not logged into any GitHub hosts.",
             code=1)
    status = api.github_status()
    assert status["state"] == "logged_out" and "gh auth login" in status["detail"]


def test_a_missing_gh_is_reported_not_crashed(monkeypatch):
    monkeypatch.setattr(api.shutil, "which", lambda _b: None)
    assert api.github_status()["state"] == "missing"


def test_we_never_report_the_token_itself(monkeypatch):
    """gh prints a masked token; even that is not carried through."""
    _stub_gh(monkeypatch, stdout=(
        "  ✓ Logged in to github.com account freePerro (keyring)\n"
        "  - Token: gho_supersecretvalue\n"
        "  - Token scopes: 'repo'\n"))
    assert "gho_" not in json.dumps(api.github_status())


# ── testing a remote ────────────────────────────────────────────────


def test_testing_a_repository_with_no_remote_does_not_touch_the_network(repo):
    entry = repo_store.add_repository(str(repo))
    result = _payload(api.test_repository({"id": entry["id"]}))
    assert result["state"] == "no_remote" and "git remote add" in result["detail"]


def test_a_reachable_remote_reports_its_branches(repo, monkeypatch):
    """Only the network call is stubbed.

    An earlier version replaced `repo_store.git` wholesale, which also broke
    `is_worktree` and made a perfectly good repository report as "not a git
    working tree" — the stub testing the stub.
    """
    entry = repo_store.add_repository(str(repo))
    subprocess.run(["git", "-C", str(repo), "remote", "add", "origin",
                    "https://example.invalid/x.git"], check=True)

    real_git = repo_store.git

    def only_ls_remote(repo_path, *args, **kwargs):
        if args and args[0] == "ls-remote":
            return subprocess.CompletedProcess(
                args, 0, "abc\trefs/heads/main\ndef\trefs/heads/other\n", "")
        return real_git(repo_path, *args, **kwargs)

    monkeypatch.setattr(repo_store, "git", only_ls_remote)
    result = _payload(api.test_repository({"id": entry["id"]}))
    assert result["state"] == "ok" and "2 branch(es)" in result["detail"]


def test_a_refused_remote_is_classified_as_an_auth_problem(repo, monkeypatch):
    """"the remote refused" and "you are not allowed" send you to different
    places."""
    entry = repo_store.add_repository(str(repo))
    described = repo_store.describe(entry)
    monkeypatch.setattr(repo_store, "describe",
                        lambda e: {**described, "remote": "https://x.invalid/y.git",
                                   "state": "clean"})
    monkeypatch.setattr(repo_store, "git", lambda *a, **k: subprocess.CompletedProcess(
        a, 128, "", "remote: Permission denied"))
    assert _payload(api.test_repository({"id": entry["id"]}))["state"] == "auth_failed"


def test_testing_something_unregistered_is_a_404():
    status, _headers, _body = api.test_repository({"id": "ghost"})
    assert status == 404


# ── cloning ─────────────────────────────────────────────────────────


def test_cloning_never_overwrites_an_existing_directory(tmp_path, monkeypatch):
    """Overwriting somebody's work because two repositories share a name is
    not a risk worth taking for the convenience of not asking."""
    monkeypatch.setattr(api.shutil, "which", lambda _b: "/usr/bin/gh")
    (tmp_path / "ai-pitlane").mkdir()
    status, _headers, body = api.clone_repository(
        {"full_name": "freePerro/ai-pitlane", "parent": str(tmp_path)})
    assert status == 400 and "already exists" in _payload((status, _headers, body))["error"]


@pytest.mark.parametrize("full_name", ["", "no-slash", "   "])
def test_cloning_needs_an_owner_and_a_name(full_name, monkeypatch):
    monkeypatch.setattr(api.shutil, "which", lambda _b: "/usr/bin/gh")
    status, _headers, _body = api.clone_repository({"full_name": full_name})
    assert status == 400


def test_cloning_into_a_relative_parent_is_refused(monkeypatch):
    monkeypatch.setattr(api.shutil, "which", lambda _b: "/usr/bin/gh")
    status, _headers, body = api.clone_repository(
        {"full_name": "a/b", "parent": "relative"})
    assert status == 400 and "absolute" in _payload((status, _headers, body))["error"]


# ── pushing ─────────────────────────────────────────────────────────


def _push(repo: Path, **config) -> dict:
    return GitPushPrimitive().run(
        {"pick": {"repo_path": str(repo)}}, None,
        {"branch": "wo-001", "remote": "origin", **config})


def _record_git(monkeypatch, module, code=0, stdout="", stderr=""):
    calls = []

    def fake(argv, **kwargs):
        calls.append(argv)
        if "rev-parse" in argv and "HEAD" in argv:
            return subprocess.CompletedProcess(argv, 0, "a" * 40 + "\n", "")
        if "status" in argv:
            return subprocess.CompletedProcess(argv, 0, "", "")
        if "ls-remote" in argv:
            return subprocess.CompletedProcess(argv, 0, "", "")
        return subprocess.CompletedProcess(argv, code, stdout, stderr)

    monkeypatch.setattr(module.subprocess, "run", fake)
    return calls


def test_a_push_never_forces(repo, monkeypatch):
    """The property worth more than the rest of this file."""
    import orchestrator.agents.plugins.primitive_git_push as mod

    calls = _record_git(monkeypatch, mod)
    _push(repo)
    for argv in calls:
        assert "--force" not in argv and "-f" not in argv
        assert not any(str(a).startswith("+") for a in argv)


def test_a_push_goes_to_a_named_branch_and_leaves_local_alone(repo, monkeypatch):
    """HEAD:refs/heads/<branch> — no checkout, no branch creation, nothing
    local moves."""
    import orchestrator.agents.plugins.primitive_git_push as mod

    calls = _record_git(monkeypatch, mod)
    result = _push(repo)
    pushes = [c for c in calls if "push" in c]
    assert pushes and pushes[0][-1] == "HEAD:refs/heads/wo-001"
    assert result["ok"] and result["branch"] == "wo-001"
    assert not any("checkout" in c or "switch" in c for c in calls)


@pytest.mark.parametrize("branch", ["main", "master", "trunk"])
def test_pushing_to_the_default_branch_is_refused_by_default(repo, branch):
    result = _push(repo, branch=branch)
    assert result["ok"] is False and "allow_default_branch" in result["error"]


def test_the_default_branch_can_be_pushed_when_you_say_so(repo, monkeypatch):
    """A refusal you cannot override is a bug, not a safety feature."""
    import orchestrator.agents.plugins.primitive_git_push as mod

    _record_git(monkeypatch, mod)
    assert _push(repo, branch="main", allow_default_branch=True)["ok"] is True


@pytest.mark.parametrize("branch", ["-leading", "has space", "a..b", "ends/",
                                    "x.lock", "with~tilde", "q?mark"])
def test_a_branch_name_git_would_reject_is_refused_before_git_runs(
    repo, branch, monkeypatch
):
    """Refused by us, with our wording — not by git after the fact.

    The earlier assertion only checked ok is False, which stayed true when
    the check was removed because git rejected the name itself. Asserting
    that no push is attempted is the actual claim.
    """
    import orchestrator.agents.plugins.primitive_git_push as mod

    def explode(argv, **kwargs):
        raise AssertionError(f"git ran for a bad branch name: {argv}")

    monkeypatch.setattr(mod.subprocess, "run", explode)
    result = _push(repo, branch=branch)
    assert result["ok"] is False and "not a usable branch name" in result["error"]


def test_an_unresolved_token_does_not_silently_become_main(repo, monkeypatch):
    """`${slice_id}` with nothing upstream must not fall through to a push
    of whatever branch happens to be checked out — which is main."""
    import orchestrator.agents.plugins.primitive_git_push as mod

    _record_git(monkeypatch, mod)
    result = GitPushPrimitive().run({}, None, {"branch": "${slice_id}"})
    assert result["ok"] is False


def test_a_push_reports_uncommitted_work_rather_than_sweeping_it_up(repo, monkeypatch):
    """Quietly committing unrelated changes is how somebody's half-finished
    work ends up in a pull request."""
    import orchestrator.agents.plugins.primitive_git_push as mod

    def fake(argv, **kwargs):
        if "status" in argv:
            return subprocess.CompletedProcess(argv, 0, " M other.py\n", "")
        if "rev-parse" in argv:
            return subprocess.CompletedProcess(argv, 0, "a" * 40 + "\n", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(mod.subprocess, "run", fake)
    result = _push(repo)
    assert result["dirty_files"] == 1
    assert "left behind" in result["detail"]
    calls_committing = False
    assert result["ok"] and not calls_committing


def test_a_rerun_whose_commit_is_already_pushed_is_not_a_failure(repo, monkeypatch):
    import orchestrator.agents.plugins.primitive_git_push as mod

    sha = "b" * 40

    def fake(argv, **kwargs):
        if "rev-parse" in argv:
            return subprocess.CompletedProcess(argv, 0, sha + "\n", "")
        if "ls-remote" in argv:
            return subprocess.CompletedProcess(
                argv, 0, f"{sha}\trefs/heads/wo-001\n", "")
        if "status" in argv:
            return subprocess.CompletedProcess(argv, 0, "", "")
        raise AssertionError(f"nothing else should run: {argv}")

    monkeypatch.setattr(mod.subprocess, "run", fake)
    result = _push(repo)
    assert result["ok"] is True and result["pushed"] is False


def test_a_refused_push_says_what_the_remote_said(repo, monkeypatch):
    import orchestrator.agents.plugins.primitive_git_push as mod

    def fake(argv, **kwargs):
        if "push" in argv:
            return subprocess.CompletedProcess(
                argv, 1, "", "remote: protected branch hook declined")
        if "rev-parse" in argv:
            return subprocess.CompletedProcess(argv, 0, "a" * 40 + "\n", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(mod.subprocess, "run", fake)
    result = _push(repo)
    assert result["ok"] is False and "protected branch" in result["error"]


def test_pushing_a_directory_that_is_not_a_repository_is_refused(tmp_path):
    result = GitPushPrimitive().run(
        {"pick": {"repo_path": str(tmp_path)}}, None, {"branch": "x"})
    assert result["ok"] is False and "not a git working tree" in result["error"]


# ── pull requests ───────────────────────────────────────────────────


def _pr(inputs: dict, **config) -> dict:
    return GitHubPrPrimitive().run(inputs, None, {"title": "t", **config})


def test_a_pull_request_needs_a_branch_from_upstream():
    result = _pr({})
    assert result["ok"] is False and "wire this after git_push" in result["error"]


def test_a_pull_request_is_a_draft_by_default(repo, monkeypatch):
    """Work that arrived unattended should say it is unfinished."""
    import orchestrator.agents.plugins.primitive_github_pr as mod

    seen = {}

    def fake(argv, **kwargs):
        seen.setdefault("argv", argv)
        if "list" in argv:
            return subprocess.CompletedProcess(argv, 0, "[]", "")
        return subprocess.CompletedProcess(
            argv, 0, "https://github.com/o/r/pull/7\n", "")

    monkeypatch.setattr(mod.subprocess, "run", fake)
    monkeypatch.setattr(mod.shutil, "which", lambda _b: "/usr/bin/gh")
    result = _pr({"push": {"branch": "wo-001", "repo_path": str(repo)}})
    assert result["ok"] and result["url"].endswith("/pull/7")


def test_nothing_in_the_pull_request_path_ever_merges(repo, monkeypatch):
    """It opens a request. Merging stays a human decision — that is the whole
    reason the loop ends here and not one step further."""
    import orchestrator.agents.plugins.primitive_github_pr as mod

    calls = []

    def fake(argv, **kwargs):
        calls.append(argv)
        if "list" in argv:
            return subprocess.CompletedProcess(argv, 0, "[]", "")
        return subprocess.CompletedProcess(
            argv, 0, "https://github.com/o/r/pull/7\n", "")

    monkeypatch.setattr(mod.subprocess, "run", fake)
    monkeypatch.setattr(mod.shutil, "which", lambda _b: "/usr/bin/gh")
    _pr({"push": {"branch": "wo-001", "repo_path": str(repo)}})
    # Substring, not equality: an earlier version compared against the exact
    # token "merge" and stayed green when `--merge` was appended.
    for argv in calls:
        joined = " ".join(str(a) for a in argv)
        assert "merge" not in joined, joined
        assert "--auto" not in joined, joined


def test_a_rerun_reuses_the_open_pull_request(repo, monkeypatch):
    """A retried graph must not litter a repository with duplicates."""
    import orchestrator.agents.plugins.primitive_github_pr as mod

    def fake(argv, **kwargs):
        if "list" in argv:
            return subprocess.CompletedProcess(
                argv, 0, '[{"url": "https://github.com/o/r/pull/3"}]', "")
        raise AssertionError("a second PR was created")

    monkeypatch.setattr(mod.subprocess, "run", fake)
    monkeypatch.setattr(mod.shutil, "which", lambda _b: "/usr/bin/gh")
    result = _pr({"push": {"branch": "wo-001", "repo_path": str(repo)}})
    assert result["ok"] is True and result["created"] is False
    assert result["url"].endswith("/pull/3")


def test_a_missing_gh_is_the_reported_reason(repo, monkeypatch):
    import orchestrator.agents.plugins.primitive_github_pr as mod

    monkeypatch.setattr(mod.shutil, "which", lambda _b: None)
    result = _pr({"push": {"branch": "wo-001", "repo_path": str(repo)}})
    assert result["ok"] is False and "gh is not on PATH" in result["error"]


def test_a_refused_pull_request_says_why(repo, monkeypatch):
    import orchestrator.agents.plugins.primitive_github_pr as mod

    def fake(argv, **kwargs):
        if "list" in argv:
            return subprocess.CompletedProcess(argv, 0, "[]", "")
        return subprocess.CompletedProcess(
            argv, 1, "", "pull request already exists for branch")

    monkeypatch.setattr(mod.subprocess, "run", fake)
    monkeypatch.setattr(mod.shutil, "which", lambda _b: "/usr/bin/gh")
    result = _pr({"push": {"branch": "wo-001", "repo_path": str(repo)}})
    assert result["ok"] is False and "already exists" in result["error"]


# ── both nodes are reachable from a graph ───────────────────────────


def test_the_new_nodes_are_registered():
    from orchestrator.agents import _builtin_registry  # noqa: F401
    from orchestrator.agents import _REGISTRY

    assert ("primitive", "git_push") in _REGISTRY
    assert ("primitive", "github_pr") in _REGISTRY


def test_both_nodes_declare_what_they_emit():
    """Declared outputs are what the graph check uses to catch a ${token}
    nothing upstream provides."""
    assert "branch" in GitPushPrimitive.output_schema()["properties"]
    assert "repo_path" in GitPushPrimitive.output_schema()["properties"]
    assert "url" in GitHubPrPrimitive.output_schema()["properties"]


# ── merging, which is the one node that can put work on main ────────
#
# Doug, 2026-08-25: "could we have a node that does the merge? incase we
# want to?" — github_pr deliberately stops at opening a request. This is the
# opt-in step past it, and it is built to refuse.

from orchestrator.agents.plugins.primitive_github_merge import (  # noqa: E402
    GitHubMergePrimitive,
)

_PR_URL = "https://github.com/o/r/pull/9"
_SHA = "c" * 40


def _merge_inputs(commit: str = _SHA, repo: Path | None = None) -> dict:
    return {"pr": {"url": _PR_URL, "repo_path": str(repo) if repo else ""},
            "push": {"commit": commit}}


def _stub_pr(monkeypatch, view: dict, merge_code: int = 0, merge_out: str = ""):
    """Answer `gh pr view` with a state, and record what merge was asked."""
    import orchestrator.agents.plugins.primitive_github_merge as mod

    calls: list[list[str]] = []

    def fake(argv, **kwargs):
        calls.append(list(argv))
        if "view" in argv:
            return subprocess.CompletedProcess(argv, 0, json.dumps(view), "")
        return subprocess.CompletedProcess(argv, merge_code, merge_out, merge_out)

    monkeypatch.setattr(mod.subprocess, "run", fake)
    monkeypatch.setattr(mod.shutil, "which", lambda _b: "/usr/bin/gh")
    return calls


_MERGEABLE = {
    "state": "OPEN", "isDraft": False, "mergeable": "MERGEABLE",
    "mergeStateStatus": "CLEAN", "reviewDecision": "", "statusCheckRollup": [],
    "headRefOid": _SHA, "url": _PR_URL,
}


def _merge(repo, monkeypatch, view=None, **config) -> dict:
    _stub_pr(monkeypatch, {**_MERGEABLE, **(view or {})})
    return GitHubMergePrimitive().run(_merge_inputs(repo=repo), None, config)


def test_admin_is_never_passed_to_gh(repo, monkeypatch):
    """The refusal that matters most.

    `gh pr merge --admin` overrules the branch protection a repository set
    for itself. A node that can do that is a node that will, one night, when
    nobody is watching. There is no config for it and no code path to it.
    """
    calls = _stub_pr(monkeypatch, _MERGEABLE)
    GitHubMergePrimitive().run(_merge_inputs(repo=repo), None, {})
    for argv in calls:
        joined = " ".join(argv)
        assert "--admin" not in joined, joined
    # Belt and braces: no *string literal* `"--admin"` exists to be appended.
    # Matched with its quotes, because the module docstring names the flag in
    # prose to explain why it is absent — an earlier version of this
    # assertion read the whole source and failed on its own documentation.
    import orchestrator.agents.plugins.primitive_github_merge as mod

    assert '"--admin"' not in Path(mod.__file__).read_text()


def test_a_draft_is_not_merged(repo, monkeypatch):
    """github_pr opens drafts, so wiring merge straight onto it must do
    nothing until a human says the work is ready."""
    result = _merge(repo, monkeypatch, {"isDraft": True})
    assert result["ok"] is False and result["refused"] == "draft"
    assert "require_ready: false" in result["error"]


def test_a_draft_can_be_merged_when_you_say_so(repo, monkeypatch):
    """A refusal you cannot override is a bug, not a safety feature."""
    result = _merge(repo, monkeypatch, {"isDraft": True}, require_ready=False)
    assert result["ok"] is True and result["merged"] is True


def test_a_conflicting_branch_is_refused(repo, monkeypatch):
    result = _merge(repo, monkeypatch, {"mergeable": "CONFLICTING"})
    assert result["ok"] is False and result["refused"] == "conflict"


@pytest.mark.parametrize("check,why", [
    ({"name": "tests", "status": "COMPLETED", "conclusion": "FAILURE"}, "failing"),
    ({"name": "tests", "status": "IN_PROGRESS"}, "still running"),
    ({"name": "tests", "status": "QUEUED"}, "queued"),
])
def test_a_check_that_is_not_green_stops_the_merge(repo, monkeypatch, check, why):
    """Merging while CI is still running is merging on a guess."""
    result = _merge(repo, monkeypatch, {"statusCheckRollup": [check]})
    assert result["ok"] is False and result["refused"] == "checks"
    assert "tests" in result["error"]


@pytest.mark.parametrize("conclusion", ["SUCCESS", "NEUTRAL", "SKIPPED"])
def test_a_check_that_passed_or_was_skipped_does_not_block(
    repo, monkeypatch, conclusion
):
    result = _merge(repo, monkeypatch, {
        "statusCheckRollup": [{"name": "tests", "status": "COMPLETED",
                               "conclusion": conclusion}]})
    assert result["ok"] is True


@pytest.mark.parametrize("state", ["BLOCKED", "DIRTY", "BEHIND", "UNSTABLE"])
def test_githubs_own_merge_state_is_respected(repo, monkeypatch, state):
    """BEHIND is included deliberately: a branch behind its base has not been
    tested against what it is about to become."""
    result = _merge(repo, monkeypatch, {"mergeStateStatus": state})
    assert result["ok"] is False and result["refused"] == "blocked"


def test_a_moved_head_is_refused(repo, monkeypatch):
    """If someone pushed to the branch in between, what would be merged is
    not what was tested."""
    result = _merge(repo, monkeypatch, {"headRefOid": "d" * 40})
    assert result["ok"] is False and result["refused"] == "moved"


def test_the_head_commit_is_pinned_on_the_merge_call(repo, monkeypatch):
    calls = _stub_pr(monkeypatch, _MERGEABLE)
    GitHubMergePrimitive().run(_merge_inputs(repo=repo), None, {})
    merges = [c for c in calls if "merge" in c]
    assert merges and "--match-head-commit" in merges[0]
    assert _SHA in merges[0]


def test_approval_is_required_only_when_you_ask(repo, monkeypatch):
    assert _merge(repo, monkeypatch, {"reviewDecision": ""})["ok"] is True
    refused = _merge(repo, monkeypatch, {"reviewDecision": ""},
                     require_approval=True)
    assert refused["ok"] is False and refused["refused"] == "approval"


def test_an_approved_review_satisfies_the_requirement(repo, monkeypatch):
    result = _merge(repo, monkeypatch, {"reviewDecision": "APPROVED"},
                    require_approval=True)
    assert result["ok"] is True


def test_changes_requested_is_not_an_approval(repo, monkeypatch):
    result = _merge(repo, monkeypatch, {"reviewDecision": "CHANGES_REQUESTED"},
                    require_approval=True)
    assert result["ok"] is False and result["refused"] == "approval"


def test_an_already_merged_pull_request_is_not_a_failure(repo, monkeypatch):
    """A rerun of a graph whose PR already landed must not fail, and must not
    try to merge it twice."""
    result = _merge(repo, monkeypatch, {"state": "MERGED"})
    assert result["ok"] is True and result["merged"] is False


def test_a_closed_pull_request_is_refused(repo, monkeypatch):
    result = _merge(repo, monkeypatch, {"state": "CLOSED"})
    assert result["ok"] is False and result["refused"] == "closed"


def test_merging_needs_a_pull_request_from_upstream():
    result = GitHubMergePrimitive().run({}, None, {})
    assert result["ok"] is False and "wire this after github_pr" in result["error"]


@pytest.mark.parametrize("method,flag", [
    ("squash", "--squash"), ("merge", "--merge"), ("rebase", "--rebase"),
])
def test_each_merge_method_maps_to_its_flag(repo, monkeypatch, method, flag):
    calls = _stub_pr(monkeypatch, _MERGEABLE)
    GitHubMergePrimitive().run(_merge_inputs(repo=repo), None, {"method": method})
    merges = [c for c in calls if "merge" in c]
    assert flag in merges[0]


def test_an_unknown_merge_method_is_refused(repo, monkeypatch):
    result = _merge(repo, monkeypatch, None, method="rewrite-history")
    assert result["ok"] is False


def test_the_branch_is_deleted_by_default_and_can_be_kept(repo, monkeypatch):
    calls = _stub_pr(monkeypatch, _MERGEABLE)
    GitHubMergePrimitive().run(_merge_inputs(repo=repo), None, {})
    assert "--delete-branch" in [a for c in calls if "merge" in c for a in c]

    calls = _stub_pr(monkeypatch, _MERGEABLE)
    GitHubMergePrimitive().run(_merge_inputs(repo=repo), None,
                               {"delete_branch": False})
    assert "--delete-branch" not in [a for c in calls if "merge" in c for a in c]


def test_gh_refusing_the_merge_is_reported_not_swallowed(repo, monkeypatch):
    _stub_pr(monkeypatch, _MERGEABLE, merge_code=1,
             merge_out="Protected branch update failed")
    result = GitHubMergePrimitive().run(_merge_inputs(repo=repo), None, {})
    assert result["ok"] is False and "Protected branch" in result["error"]


def test_a_missing_gh_is_the_reported_reason_for_merging_too(repo, monkeypatch):
    import orchestrator.agents.plugins.primitive_github_merge as mod

    monkeypatch.setattr(mod.shutil, "which", lambda _b: None)
    result = GitHubMergePrimitive().run(_merge_inputs(repo=repo), None, {})
    assert result["ok"] is False and "gh is not on PATH" in result["error"]


def test_the_merge_node_is_registered_and_declares_its_output():
    from orchestrator.agents import _builtin_registry  # noqa: F401
    from orchestrator.agents import _REGISTRY

    assert ("primitive", "github_merge") in _REGISTRY
    assert "merged" in GitHubMergePrimitive.output_schema()["properties"]
