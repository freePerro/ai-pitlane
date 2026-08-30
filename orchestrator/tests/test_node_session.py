"""Per-node sessions: continuity by choice, and usage you can see.

Doug, 2026-08-25: *"the option for it to be conversational continuity or
not… we also need a way to keep track of how much context it has used and
what model it is using."*

Three things these tests hold down, in order of how easy each is to get
wrong:

1. **Continuity is opt-in and reversible.** ``stateless`` is the default and
   is what every existing node already does. ``continue`` resumes the node's
   own conversation; ``reset_session`` is the way out when one goes bad.
2. **The flags belong to a vendor, not to us.** ``--output-format json`` and
   ``--resume`` are Claude Code's; ``--json`` and ``exec resume`` are Codex's,
   and the shapes are not interchangeable — one is a flag, the other a
   subcommand that takes the prompt after it. Both nodes offer the *other*
   vendor in their ``cli_cmd`` dropdown, so appending either blindly breaks a
   working graph. The suite caught exactly that: an unconditional
   ``--output-format json`` turned a shell stand-in's ``$0`` into a flag.
3. **What cannot be measured is reported as unmeasured.** Claude reports the
   model, the context window and the cost. Codex reports none of them, and
   its token totals are cumulative rather than occupancy
   (openai/codex#17539), so context percentage comes back absent with a
   reason attached rather than as a plausible number.

The fakes here are real executables named ``claude`` and ``codex``, because
both nodes decide what to append by looking at the command — a stand-in
called ``sh`` would take the other branch and prove nothing.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from orchestrator.agents import _builtin_registry, _REGISTRY  # noqa: F401
from orchestrator.agents import implementer_claude_cli as claude_mod
from orchestrator.agents.implementer_claude_cli import ClaudeCliImplementer
from orchestrator.agents.node_session import (
    CODEX_CONTEXT_NOTE,
    NodeSession,
    load_session,
    parse_claude_result,
    parse_codex_events,
    record_run,
    save_session,
    session_path,
)
from orchestrator.agents.plugins import implementer_codex_cli as codex_mod
from orchestrator.agents.plugins.implementer_codex_cli import CodexCliImplementer

FAKE_SID = "11111111-2222-3333-4444-555555555555"


# ── the payloads, as the two CLIs actually emit them ────────────────

CLAUDE_JSON = json.dumps({
    "type": "result",
    "session_id": FAKE_SID,
    "num_turns": 1,
    "total_cost_usd": 0.0276274,
    "is_error": False,
    "result": "done",
    "usage": {
        "input_tokens": 100,
        "cache_read_input_tokens": 37000,
        "cache_creation_input_tokens": 259,
        "output_tokens": 36,
    },
    "modelUsage": {
        "claude-haiku-4-5-20251001": {
            "contextWindow": 200000,
            "canonicalModel": "claude-haiku-4-5",
        }
    },
})

CODEX_JSONL = (
    '{"type": "thread.started", "thread_id": "%s"}\n'
    '{"type": "turn.started"}\n'
    '{"type": "turn.completed", "usage": {"input_tokens": 13755, '
    '"cached_input_tokens": 5504, "cache_write_input_tokens": 0, '
    '"output_tokens": 5, "reasoning_output_tokens": 2}}\n'
) % FAKE_SID


# ── reading a vendor's output ───────────────────────────────────────


def test_claude_output_yields_model_context_and_cost():
    got = parse_claude_result(CLAUDE_JSON)
    assert got["session_id"] == FAKE_SID
    assert got["model"] == "claude-haiku-4-5"
    assert got["context_window"] == 200000
    assert got["cost_usd"] == pytest.approx(0.0276274)


def test_the_whole_prompt_counts_toward_the_context_window():
    """Cached tokens still occupy the window — counting only fresh input
    would report a nearly-full node as nearly empty."""
    assert parse_claude_result(CLAUDE_JSON)["context_tokens"] == 100 + 37000 + 259


def test_unreadable_claude_output_yields_nothing_rather_than_raising():
    """Telemetry must never be the reason a node that did its work fails."""
    for text in ("", "   ", "not json at all", "{oops", "[1,2,3]"):
        assert parse_claude_result(text) == {}


def test_claude_output_is_found_even_behind_other_lines():
    assert parse_claude_result("warning: something\n" + CLAUDE_JSON)["model"]


def test_codex_output_yields_the_thread_and_its_usage():
    got = parse_codex_events(CODEX_JSONL)
    assert got["session_id"] == FAKE_SID
    assert got["input_tokens"] == 13755
    assert got["output_tokens"] == 5 + 2
    assert got["num_turns"] == 1


def test_codex_reports_no_context_occupancy_and_says_why():
    """openai/codex#17539: turn.completed usage is cumulative, so it cannot
    answer "how full is the window". Never guess — say it is unknown."""
    got = parse_codex_events(CODEX_JSONL)
    assert "context_tokens" not in got
    assert got["context_note"] == CODEX_CONTEXT_NOTE


def test_the_codex_model_comes_from_our_argv_not_its_output():
    """Codex's JSONL carries no model field. The only honest source is what
    we asked for."""
    assert parse_codex_events(CODEX_JSONL, "gpt-5.4-codex")["model"] == "gpt-5.4-codex"
    assert "model" not in parse_codex_events(CODEX_JSONL)


def test_unreadable_codex_output_yields_nothing():
    for text in ("", "   ", "boom", '{"type": "other"}'):
        assert parse_codex_events(text) == {}


# ── folding runs into a session ─────────────────────────────────────


def test_a_recorded_run_reports_how_full_the_window_is():
    session = record_run(NodeSession(), parse_claude_result(CLAUDE_JSON))
    assert session.model == "claude-haiku-4-5"
    assert session.context_pct == pytest.approx(18.7, abs=0.1)
    assert session.runs == 1


def test_runs_accumulate_but_occupancy_is_the_latest_one():
    """Cost adds up across runs; "how full is it" is a snapshot, not a sum."""
    session = NodeSession()
    record_run(session, parse_claude_result(CLAUDE_JSON))
    record_run(session, parse_claude_result(CLAUDE_JSON))
    assert session.runs == 2
    assert session.total_cost_usd == pytest.approx(0.0552548)
    assert session.last_context_tokens == 37359


def test_a_codex_run_reports_usage_without_inventing_a_percentage():
    session = record_run(NodeSession(), parse_codex_events(CODEX_JSONL))
    assert session.total_input_tokens == 13755      # consumption, recorded
    assert session.context_pct is None              # occupancy, not claimed
    assert session.summary()["context_note"] == CODEX_CONTEXT_NOTE


def test_history_is_bounded_so_a_long_lived_node_does_not_grow_forever():
    session = NodeSession()
    for _ in range(40):
        record_run(session, parse_claude_result(CLAUDE_JSON))
    assert session.runs == 40 and len(session.history) == 25


def test_an_empty_parse_records_nothing():
    session = NodeSession()
    record_run(session, {})
    assert session.runs == 0


# ── where it is stored ──────────────────────────────────────────────


def test_a_session_survives_a_round_trip(tmp_path: Path):
    session = record_run(
        NodeSession(node_id="impl", project="p"), parse_claude_result(CLAUDE_JSON)
    )
    save_session(tmp_path, session)
    back = load_session(tmp_path, "p", "impl")
    assert back.session_id == FAKE_SID and back.model == "claude-haiku-4-5"


def test_the_same_node_id_in_two_projects_does_not_collide(tmp_path: Path):
    """Node ids are unique within a graph, not across graphs. Without the
    project in the key two unrelated graphs would share a conversation."""
    save_session(tmp_path, NodeSession(node_id="impl", project="a", session_id="A"))
    save_session(tmp_path, NodeSession(node_id="impl", project="b", session_id="B"))
    assert load_session(tmp_path, "a", "impl").session_id == "A"
    assert load_session(tmp_path, "b", "impl").session_id == "B"


def test_a_path_shaped_project_name_cannot_escape_the_store(tmp_path: Path):
    inside = session_path(tmp_path, "../../etc", "../../passwd")
    assert tmp_path in inside.parents


def test_a_corrupt_session_file_starts_fresh_and_says_so(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    """Losing continuity is a far smaller problem than failing a run — but
    it is not allowed to happen silently."""
    path = session_path(tmp_path, "p", "impl")
    path.parent.mkdir(parents=True)
    path.write_text("{ truncated")
    with caplog.at_level("WARNING"):
        session = load_session(tmp_path, "p", "impl")
    assert session.session_id is None
    assert any("unreadable" in r.message for r in caplog.records)


def test_a_missing_session_is_simply_a_new_one(tmp_path: Path):
    assert load_session(tmp_path, "p", "never-run").runs == 0


def test_an_unwritable_store_does_not_fail_the_run(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    blocked = tmp_path / "wall"
    blocked.write_text("i am a file, not a directory")
    with caplog.at_level("WARNING"):
        save_session(blocked, NodeSession(node_id="impl", project="p"))
    assert any("could not persist" in r.message for r in caplog.records)


# ── the nodes, driven through fake vendor executables ───────────────


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    for key, value in (("user.email", "t@t"), ("user.name", "t")):
        subprocess.run(["git", "-C", str(tmp_path), "config", key, value], check=True)
    (tmp_path / "seed.txt").write_text("seed\n")
    subprocess.run(["git", "-C", str(tmp_path), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-qm", "seed"], check=True)
    monkeypatch.setattr(claude_mod, "_REPO_ROOT", tmp_path)
    monkeypatch.setattr(codex_mod, "_REPO_ROOT", tmp_path)
    monkeypatch.setattr(claude_mod, "_SESSION_ROOT", tmp_path / "sessions")
    monkeypatch.setattr(codex_mod, "_SESSION_ROOT", tmp_path / "sessions")
    return tmp_path


def _fake(repo: Path, name: str, body: str) -> str:
    """An executable with a vendor's name, so the vendor guard sees it."""
    path = repo / "bin" / name
    path.parent.mkdir(exist_ok=True)
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)
    return str(path)


_CLAUDE_BODY = """
cd "$REPO"
printf '%s\\n' "$@" > argv.txt
prev=""; RESUME=""
for a in "$@"; do
  [ "$prev" = "--resume" ] && RESUME="$a"
  prev="$a"
done
if [ -n "$RESUME" ] && [ -f "$REPO/.gone" ]; then
  echo "No conversation found with session ID: $RESUME" >&2
  exit 1
fi
echo run >> made.txt
git add -A >/dev/null 2>&1
git commit -qm "fake claude run" >/dev/null 2>&1
printf '%s\\n' "$PAYLOAD"
"""

_CODEX_BODY = """
cd "$REPO"
printf '%s\\n' "$@" > argv.txt
prev=""; RESUME=""
for a in "$@"; do
  [ "$prev" = "resume" ] && RESUME="$a"
  prev="$a"
done
if [ -n "$RESUME" ] && [ -f "$REPO/.gone" ]; then
  echo "Error: thread/resume failed: no rollout found for thread id $RESUME" >&2
  exit 1
fi
echo run >> made.txt
printf '%s' "$PAYLOAD"
"""


def _claude_node(repo: Path, monkeypatch, **cfg) -> ClaudeCliImplementer:
    monkeypatch.setenv("REPO", str(repo))
    monkeypatch.setenv("PAYLOAD", CLAUDE_JSON)
    return ClaudeCliImplementer(
        cli_cmd=[_fake(repo, "claude", _CLAUDE_BODY), "--print"],
        prompt_template="the task", timeout_s=60, **cfg,
    )


def _codex_node(repo: Path, monkeypatch, **cfg) -> CodexCliImplementer:
    monkeypatch.setenv("REPO", str(repo))
    monkeypatch.setenv("PAYLOAD", CODEX_JSONL)
    return CodexCliImplementer(
        cli_cmd=[_fake(repo, "codex", _CODEX_BODY), "exec"],
        prompt_template="the task", timeout_s=60, **cfg,
    )


def _argv(repo: Path) -> list[str]:
    return (repo / "argv.txt").read_text().splitlines()


_IDENT = {"node_id": "impl", "project": "proj"}


# ── Claude: telemetry always, continuity by choice ──────────────────


def test_a_claude_node_reports_its_model_and_context_use(repo, monkeypatch):
    """The whole ask, on the default node: which model, and how full."""
    result = _claude_node(repo, monkeypatch).run(
        task_md_path=repo / "t.md", beacon_state=_IDENT
    )
    assert result.success, result.error
    assert result.session["model"] == "claude-haiku-4-5"
    assert result.session["context_pct"] == pytest.approx(18.7, abs=0.1)
    assert result.session["context_window"] == 200000


def test_a_stateless_node_starts_over_every_run(repo, monkeypatch):
    """The default, and what every node did before this existed."""
    node = _claude_node(repo, monkeypatch)
    node.run(task_md_path=repo / "t.md", beacon_state=_IDENT)
    node.run(task_md_path=repo / "t.md", beacon_state=_IDENT)
    assert "--resume" not in _argv(repo)
    assert load_session(repo / "sessions", "proj", "impl").session_id is None


def test_a_stateless_node_still_reports_what_it_spent(repo, monkeypatch):
    """Continuity and telemetry are separate choices — turning the first off
    must not silently turn the second off too."""
    node = _claude_node(repo, monkeypatch)
    node.run(task_md_path=repo / "t.md", beacon_state=_IDENT)
    node.run(task_md_path=repo / "t.md", beacon_state=_IDENT)
    stored = load_session(repo / "sessions", "proj", "impl")
    assert stored.runs == 2 and stored.total_cost_usd > 0


def test_a_continuing_node_resumes_its_own_conversation(repo, monkeypatch):
    node = _claude_node(repo, monkeypatch, session_mode="continue")
    first = node.run(task_md_path=repo / "t.md", beacon_state=_IDENT)
    assert first.session["resumed"] is False
    second = node.run(task_md_path=repo / "t.md", beacon_state=_IDENT)
    argv = _argv(repo)
    assert "--resume" in argv and FAKE_SID in argv
    assert second.session["resumed"] is True
    # The prompt still arrives last, where the CLI expects it.
    assert argv[-1] == "the task"


def test_two_nodes_keep_two_conversations(repo, monkeypatch):
    """The point of per-node sessions: a node's memory is its own."""
    node = _claude_node(repo, monkeypatch, session_mode="continue")
    node.run(task_md_path=repo / "t.md", beacon_state={"node_id": "a", "project": "p"})
    node.run(task_md_path=repo / "t.md", beacon_state={"node_id": "b", "project": "p"})
    store = repo / "sessions"
    assert load_session(store, "p", "a").session_id == FAKE_SID
    assert load_session(store, "p", "b").session_id == FAKE_SID
    assert session_path(store, "p", "a") != session_path(store, "p", "b")


def test_reset_session_is_the_way_out_of_a_bad_conversation(repo, monkeypatch):
    node = _claude_node(repo, monkeypatch, session_mode="continue")
    node.run(task_md_path=repo / "t.md", beacon_state=_IDENT)
    reset = _claude_node(
        repo, monkeypatch, session_mode="continue", reset_session=True
    )
    reset.run(task_md_path=repo / "t.md", beacon_state=_IDENT)
    assert "--resume" not in _argv(repo)


def test_a_deleted_conversation_recovers_instead_of_failing_forever(
    repo, monkeypatch, caplog
):
    """Claude Code deletes transcripts after cleanupPeriodDays but the stored
    id outlives them, and `--resume <gone-id>` fails the run without doing any
    work. A node parked on `continue` would then fail every run until a human
    noticed — a dead end. It retries fresh instead, loudly."""
    node = _claude_node(repo, monkeypatch, session_mode="continue")
    node.run(task_md_path=repo / "t.md", beacon_state=_IDENT)
    (repo / ".gone").write_text("")
    with caplog.at_level("WARNING"):
        result = node.run(task_md_path=repo / "t.md", beacon_state=_IDENT)
    assert result.success, result.error
    assert result.session["recovered_from_stale_session"] is True
    assert "--resume" not in _argv(repo)
    assert any("no longer exists" in r.message for r in caplog.records)


# ── the vendor guard ────────────────────────────────────────────────


def test_a_non_claude_command_gets_none_of_claudes_flags(repo, monkeypatch):
    """claude_cli's own dropdown offers Codex and a shell stand-in. Appending
    `--output-format json` to those breaks them — for the shell case it lands
    in $0. This is the regression the vendor-neutral suite caught."""
    node = ClaudeCliImplementer(
        cli_cmd=[
            "/bin/sh", "-c",
            f'cd "{repo}" && printf %s "$0" > prompt.txt && echo x > f.txt '
            f'&& git add -A && git commit -qm sh',
        ],
        prompt_template="THE-PROMPT", timeout_s=60, session_mode="continue",
    )
    result = node.run(task_md_path=repo / "t.md", beacon_state=_IDENT)
    assert result.success, result.error
    assert (repo / "prompt.txt").read_text() == "THE-PROMPT"


def test_an_unmeasurable_command_says_so_rather_than_reporting_zero(
    repo, monkeypatch, caplog
):
    node = ClaudeCliImplementer(
        cli_cmd=["/bin/sh", "-c",
                 f'cd "{repo}" && echo x > f.txt && git add -A && git commit -qm sh'],
        prompt_template="p", timeout_s=60, session_mode="continue",
    )
    with caplog.at_level("WARNING"):
        result = node.run(task_md_path=repo / "t.md", beacon_state=_IDENT)
    assert "unavailable" in result.session
    assert any("stateless" in r.message for r in caplog.records)


def test_claude_without_print_gets_no_output_format(repo, monkeypatch):
    """The CLI's own help: --output-format "only works with --print"."""
    monkeypatch.setenv("REPO", str(repo))
    monkeypatch.setenv("PAYLOAD", CLAUDE_JSON)
    node = ClaudeCliImplementer(
        cli_cmd=[_fake(repo, "claude", _CLAUDE_BODY)],
        prompt_template="the task", timeout_s=60,
    )
    node.run(task_md_path=repo / "t.md", beacon_state=_IDENT)
    assert "--output-format" not in _argv(repo)


def test_a_command_that_already_asks_for_json_is_not_given_it_twice(
    repo, monkeypatch
):
    monkeypatch.setenv("REPO", str(repo))
    monkeypatch.setenv("PAYLOAD", CLAUDE_JSON)
    node = ClaudeCliImplementer(
        cli_cmd=[_fake(repo, "claude", _CLAUDE_BODY), "--print",
                 "--output-format", "json"],
        prompt_template="the task", timeout_s=60,
    )
    node.run(task_md_path=repo / "t.md", beacon_state=_IDENT)
    assert _argv(repo).count("--output-format") == 1


# ── Codex: a different shape entirely ───────────────────────────────


def test_a_codex_node_reports_usage_and_names_what_it_cannot_measure(
    repo, monkeypatch
):
    result = _codex_node(repo, monkeypatch).run(
        task_md_path=repo / "t.md", beacon_state=_IDENT
    )
    assert result.success, result.error
    assert result.session["context_pct"] is None
    assert result.session["context_note"] == CODEX_CONTEXT_NOTE
    assert load_session(repo / "sessions", "proj", "impl").total_input_tokens == 13755


def test_codex_continuity_uses_a_subcommand_not_a_flag(repo, monkeypatch):
    """`codex exec [OPTIONS] resume <THREAD_ID> <PROMPT>` — the prompt comes
    after the id, so this is not a shape you can guess from Claude's."""
    node = _codex_node(repo, monkeypatch, session_mode="continue")
    node.run(task_md_path=repo / "t.md", beacon_state=_IDENT)
    node.run(task_md_path=repo / "t.md", beacon_state=_IDENT)
    argv = _argv(repo)
    assert argv[argv.index("resume") + 1] == FAKE_SID
    assert argv[-1].endswith("the task")


def test_a_deleted_codex_thread_recovers_too(repo, monkeypatch, caplog):
    node = _codex_node(repo, monkeypatch, session_mode="continue")
    node.run(task_md_path=repo / "t.md", beacon_state=_IDENT)
    (repo / ".gone").write_text("")
    with caplog.at_level("WARNING"):
        result = node.run(task_md_path=repo / "t.md", beacon_state=_IDENT)
    assert result.success, result.error
    assert result.session["recovered_from_stale_session"] is True
    assert "resume" not in _argv(repo)


def test_a_non_codex_command_gets_none_of_codexs_flags(repo, monkeypatch):
    node = CodexCliImplementer(
        cli_cmd=["/bin/sh", "-c", f'cd "{repo}" && echo x > f.txt'],
        prompt_template="p", timeout_s=60,
    )
    result = node.run(task_md_path=repo / "t.md", beacon_state=_IDENT)
    assert result.success, result.error
    assert "unavailable" in result.session


def test_the_codex_node_still_commits_what_the_agent_left(repo, monkeypatch):
    """Its whole reason for existing must survive the new plumbing: codex
    does not commit, so the node does."""
    result = _codex_node(repo, monkeypatch).run(
        task_md_path=repo / "t.md", beacon_state=_IDENT
    )
    subject = subprocess.run(
        ["git", "-C", str(repo), "log", "-1", "--format=%s"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert result.commit_sha and subject == "codex_cli: apply slice"


# ── a node with no identity still runs ──────────────────────────────


def test_a_node_the_runtime_did_not_name_still_works(repo, monkeypatch):
    """beacon_state is assembled by the runtime; direct callers and older
    graphs pass nothing. That must degrade, not fail."""
    result = _claude_node(repo, monkeypatch).run(
        task_md_path=repo / "t.md", beacon_state={}
    )
    assert result.success, result.error
    assert result.session["model"] == "claude-haiku-4-5"


# ── what the editor shows ───────────────────────────────────────────


def test_both_agent_nodes_offer_the_choice_in_their_schema():
    for role, kind in (("implementer", "claude_cli"), ("implementer", "codex_cli")):
        props = _REGISTRY[(role, kind)].config_schema()["properties"]
        assert props["session_mode"]["enum"] == ["stateless", "continue"]
        assert props["session_mode"]["default"] == "stateless"
        assert props["reset_session"]["default"] is False


def test_the_runtime_tells_a_node_who_it_is():
    """Implementer.run() has no context parameter; beacon_state is the
    channel the runtime already composes, and node identity rides it."""
    source = Path(claude_mod.__file__).parent.parent / "modes" / "graph_runtime.py"
    text = source.read_text()
    assert '"node_id": node.id,' in text
    assert '"project": self.graph.project.name,' in text


# ── the runtime end of the wire ─────────────────────────────────────


def test_the_runtime_gives_each_node_its_own_session(repo, monkeypatch, tmp_path):
    """The identity has to come from the *runtime*, not from a hand-written
    beacon_state.

    ``Implementer.run()`` takes only ``task_md_path`` and ``beacon_state``,
    so a node cannot know its own id unless the runtime tells it. Every other
    test here supplies that dict by hand, which proves the plugin end of the
    wire and nothing about the runtime end — and a red-proof caught exactly
    that: deleting ``"node_id": node.id`` from the runtime left them all
    green. This one executes a real graph, and fails if the runtime stops
    naming its nodes.
    """
    from orchestrator.graph_schema import (
        BudgetSpec, Edge, Node, Position, ProjectGraph, ProjectSpec,
        TriggerSpec, UIHints,
    )
    from orchestrator.modes import graph_runtime as gr

    monkeypatch.setenv("REPO", str(repo))
    monkeypatch.setenv("PAYLOAD", CLAUDE_JSON)
    monkeypatch.setattr(gr, "load_enforcers_for_project", lambda g: [])
    cli = [_fake(repo, "claude", _CLAUDE_BODY), "--print"]

    def _node(node_id: str) -> Node:
        return Node(
            id=node_id, role="implementer", kind="claude_cli",
            config={"cli_cmd": cli, "prompt_template": f"work for {node_id}",
                    "timeout_s": 60, "session_mode": "continue"},
            ui=UIHints(position=Position()),
        )

    graph = ProjectGraph(
        schema_version=1,
        project=ProjectSpec(name="twograph", display_name="two"),
        budget=BudgetSpec(),
        nodes=[_node("alpha"), _node("beta")],
        edges=[Edge(from_id="alpha", to_id="beta")],
        triggers=[TriggerSpec(event="manual")],
    )
    run = gr.GraphRuntime(
        graph=graph,
        trigger=TriggerSpec(event="manual", metadata={"task_md": "do a thing\nplease"}),
        mode_runs_dir=tmp_path / "runs",
    ).execute()

    store = repo / "sessions"
    for node_id in ("alpha", "beta"):
        stored = load_session(store, "twograph", node_id)
        assert stored.node_id == node_id, f"{node_id} was not told its own id"
        assert stored.project == "twograph"
        assert stored.session_id == FAKE_SID
    assert session_path(store, "twograph", "alpha").exists()
    assert session_path(store, "twograph", "beta").exists()
    # …and it has to leave the run, not just the plugin: state.json is what
    # the dashboard and any later reader actually see.
    state = json.loads(
        next((tmp_path / "runs").rglob("state.json")).read_text()
    )
    reported = [
        node["output_data"]["session"]
        for node in state["outputs"].values()
        if isinstance(node.get("output_data"), dict)
    ]
    assert reported, f"no node reported a session in {list(state['outputs'])}"
    assert all(r["model"] == "claude-haiku-4-5" for r in reported)
    assert all(r["context_pct"] == pytest.approx(18.7, abs=0.1) for r in reported)
    assert run is not None


# ── what the dashboard is handed ────────────────────────────────────


def test_the_api_hands_the_session_to_the_frontend():
    """A number in state.json is not "keeping track" — it has to reach the
    panel a person is looking at."""
    from orchestrator.dashboard_api.run_monitor import _node_session

    out = {"output_data": {"success": True, "session": {"model": "m"}}}
    assert _node_session(out) == {"model": "m"}
    for empty in ({}, {"output_data": None}, {"output_data": {"session": 3}},
                  {"output_data": "a string"}):
        assert _node_session(empty) is None


def test_the_one_line_summary_says_model_and_fullness():
    from orchestrator.dashboard_api.run_monitor import _node_session_line

    line = _node_session_line({
        "model": "claude-haiku-4-5", "context_pct": 18.7,
        "context_window": 200000, "total_cost_usd": 0.0276,
        "session_mode": "continue", "runs": 3,
    })
    assert "claude-haiku-4-5" in line
    assert "18.7% of 200,000" in line
    assert "$0.0276" in line
    assert "continuing (run 3)" in line


def test_an_unmeasurable_context_is_not_drawn_as_zero():
    """The failure this avoids: a node whose vendor cannot report occupancy
    rendering as 0% — which reads as "plenty of room" rather than "unknown"."""
    from orchestrator.dashboard_api.run_monitor import _node_session_line

    line = _node_session_line({
        "model": "gpt-5.4-codex", "context_pct": None,
        "context_note": CODEX_CONTEXT_NOTE, "context_tokens": 13755,
    })
    assert "0%" not in line
    assert "13,755 tokens" in line


def test_a_node_with_no_session_summarises_exactly_as_before():
    """Additive: an existing node's summary line must not change."""
    from orchestrator.dashboard_api.run_monitor import _node_summary

    assert _node_summary({"output": "ImplementerResult(...)"}) == "ImplementerResult(...)"
    assert _node_summary({}) == ""


def test_a_run_reports_what_it_cost_separately_from_the_lifetime_total(
    repo, monkeypatch
):
    """The budget cap meters `run_cost_usd`; the Session card shows the
    lifetime `total_cost_usd`. Conflating them would bill every run for its
    own history — and reporting neither leaves the cap metering zero
    forever, which is how `daily_usd_cap` stayed decorative.
    """
    node = _claude_node(repo, monkeypatch)
    first = node.run(task_md_path=repo / "t.md", beacon_state=_IDENT)
    second = node.run(task_md_path=repo / "t.md", beacon_state=_IDENT)

    per_run = pytest.approx(0.0276274)
    assert first.session["run_cost_usd"] == per_run
    assert second.session["run_cost_usd"] == per_run          # not doubled
    assert second.session["total_cost_usd"] == pytest.approx(0.055255, abs=1e-5)


def test_the_runtime_meters_what_the_node_reported(repo, monkeypatch):
    """End to end: the number the enforcer sees is the number the vendor
    charged for this call."""
    from orchestrator.modes.graph_runtime import _actual_cost

    result = _claude_node(repo, monkeypatch).run(
        task_md_path=repo / "t.md", beacon_state=_IDENT)
    assert _actual_cost(result) == pytest.approx(0.0276274)


# ── occupancy is only reported when it is occupancy ─────────────────


def test_a_multi_turn_run_reports_no_context_percentage():
    """The defect a live run exposed: 112.7% of a 1,000,000 window.

    `usage` in the result payload is summed across every turn, so for a
    51-turn run it is consumption, not the size of the final prompt. A
    single-turn run makes the two identical, which is why this stood from
    S6 until a long run gave it away — having already written
    CODEX_CONTEXT_NOTE about exactly this shape, reporting a percentage that
    can exceed 100 was the sharper of the two errors.
    """
    payload = json.dumps({
        "session_id": "x", "num_turns": 51, "total_cost_usd": 1.38,
        "usage": {"input_tokens": 1_127_469, "output_tokens": 10},
        "modelUsage": {"claude-opus-5": {"contextWindow": 1_000_000,
                                         "canonicalModel": "claude-opus-5"}},
    })
    session = record_run(NodeSession(), parse_claude_result(payload))
    assert session.context_pct is None
    assert "not derivable" in session.summary()["context_note"]


def test_a_single_turn_run_still_reports_real_occupancy():
    """One turn spent exactly one prompt, so the total IS that prompt."""
    payload = json.dumps({
        "session_id": "x", "num_turns": 1, "total_cost_usd": 0.02,
        "usage": {"input_tokens": 137_000, "output_tokens": 10},
        "modelUsage": {"m": {"contextWindow": 1_000_000, "canonicalModel": "m"}},
    })
    session = record_run(NodeSession(), parse_claude_result(payload))
    assert session.context_pct == pytest.approx(13.7)
    assert session.summary()["context_note"] is None


def test_unknown_occupancy_is_absent_rather_than_zero():
    """None and 0.0 are different claims and the second one is a lie — a run
    whose occupancy cannot be derived is not a run that used nothing. A bar
    at 0% reads as "plenty of room".

    ``last_context_tokens`` is deliberately non-zero: with it at 0 a separate
    guard returns None anyway, and the note check this test is about would go
    unexercised.
    """
    session = NodeSession(context_window=200_000, last_context_tokens=50_000,
                          context_note="cannot tell")
    assert session.context_pct is None


def test_a_percentage_over_one_hundred_is_refused_at_the_last_step():
    """Belt and braces, tested directly.

    `parse_claude_result` already refuses to set occupancy when usage exceeds
    the window, so this clamp is normally unreachable — which means the only
    way to know it works is to reach it deliberately. A ratio over 100 means
    the inputs disagreed, and passing it on repeats their mistake with more
    confidence than either of them had.
    """
    session = NodeSession(context_window=200_000, last_context_tokens=5_000_000)
    assert session.context_pct is None


def test_no_percentage_can_ever_exceed_one_hundred():
    """The property that would have caught this at the time."""
    for turns in (1, 2, 51):
        payload = json.dumps({
            "session_id": "x", "num_turns": turns, "total_cost_usd": 1.0,
            "usage": {"input_tokens": 5_000_000, "output_tokens": 1},
            "modelUsage": {"m": {"contextWindow": 200_000, "canonicalModel": "m"}},
        })
        session = record_run(NodeSession(), parse_claude_result(payload))
        pct = session.context_pct
        assert pct is None or pct <= 100.0, f"{turns} turns reported {pct}%"


# ── agent_message: the agent's words, not the telemetry ──────────────


def _real_envelope(message: str) -> str:
    """The field set `claude --print --output-format json` really returns.

    Probed live on 2026-08-26. The shape matters: ``result`` sits EARLY and
    the instrumentation sits LATE, which is why taking a tail of stdout
    yielded pure telemetry. A short toy envelope hides the bug — the first
    version of these tests used one and passed against the old code.
    """
    import json as _json
    return _json.dumps({
        "is_error": False, "duration_api_ms": 1588, "num_turns": 1,
        "stop_reason": "end_turn", "session_id": "f2e31fd6-2fe6",
        "total_cost_usd": 0.247101, "result": message,
        "usage": {"input_tokens": 2, "cache_creation_input_tokens": 23455,
                  "cache_read_input_tokens": 18122, "output_tokens": 7},
        "modelUsage": {"claude-opus-5[1m]": {"inputTokens": 2,
                                             "outputTokens": 7,
                                             "cacheReadInputTokens": 18122}},
        "permission_denials": [], "terminal_reason": "completed",
        "fast_mode_state": "off",
        "subagent_stats": {"spawned": 0, "requested": {"background": 0}},
        "subtype": "success", "api_error_status": None,
        "ttft_ms": 1677, "ttft_stream_ms": 1077, "time_to_request_ms": 108,
        "type": "result", "duration_ms": 1727,
        "uuid": "2928daff-c694-43b6-a7ce-87ec85aaff95",
    })


def test_agent_message_returns_what_the_agent_said():
    from orchestrator.agents.node_session import agent_message

    said = "The work is already committed at 1044630; I made no commit."
    assert agent_message(_real_envelope(said)) == said


def test_agent_message_excludes_the_telemetry_that_leaked_to_github():
    """The exact strings that reached a human on issue #2."""
    from orchestrator.agents.node_session import agent_message

    out = agent_message(_real_envelope("I stopped because the tests fail."))
    for noise in ("ttft_ms", "uuid", "duration_ms", "cache_read_input_tokens",
                  "modelUsage", "subagent_stats"):
        assert noise not in out, f"{noise} reached a user-facing message"


def test_agent_message_falls_back_to_the_tail_for_plain_output():
    """A node with a custom cli_cmd may emit no JSON at all."""
    from orchestrator.agents.node_session import agent_message

    assert agent_message("plain cli output, no json here") == (
        "plain cli output, no json here")


def test_agent_message_collapses_newlines():
    """It lands in one-line errors and markdown bullets; a raw newline breaks both."""
    from orchestrator.agents.node_session import agent_message

    assert "\n" not in agent_message(_real_envelope("line one\nline two"))


def test_agent_message_is_empty_when_there_is_nothing_to_say():
    from orchestrator.agents.node_session import agent_message

    assert agent_message("") == ""


def test_agent_message_is_capped():
    from orchestrator.agents.node_session import AGENT_MESSAGE_MAX, agent_message

    assert len(agent_message(_real_envelope("x" * 5000))) <= AGENT_MESSAGE_MAX


def test_the_halt_classifier_recovers_once_it_is_fed_prose():
    """Why this fix is worth making, as a measurement.

    The classifier matches REGEXES AGAINST PROSE. Handed the tail of a JSON
    envelope it returned `unknown` for everything — an import error and a
    rate limit became indistinguishable, and `transient` is the only
    retryable category, so a genuinely retryable failure was labelled
    non-retryable.
    """
    from orchestrator.agents.node_session import agent_message
    from orchestrator.agents.plugins.halt_classifier import classify_blocker

    cases = {
        "ModuleNotFoundError: No module named 'reportlab'": "import_error",
        "The API returned 429 rate limit exceeded; I stopped.": "transient",
    }
    for message, expected in cases.items():
        envelope = _real_envelope(message)

        old_style = f"no new commits after dispatch (rc=0); stdout_tail={envelope[-200:]!r}"
        assert classify_blocker(old_style)[0] == "unknown", (
            "this test only means something if the OLD form really was unclassifiable")

        new_style = f"no new commits after dispatch (rc=0); the agent said: {agent_message(envelope)}"
        assert classify_blocker(new_style)[0] == expected


def test_already_satisfied_is_still_unclassified_and_that_is_expected():
    """Honest boundary: this fix makes the message readable, not the taxonomy complete.

    There is no `already_satisfied` category, so an agent reporting that the
    work was already done still lands on `unknown`. Adding that category is
    plan 0004's option A, deliberately not smuggled in here.
    """
    from orchestrator.agents.node_session import agent_message
    from orchestrator.agents.plugins.halt_classifier import classify_blocker

    envelope = _real_envelope("The work is already committed at 1044630.")
    blocker = f"no new commits after dispatch (rc=0); the agent said: {agent_message(envelope)}"
    assert classify_blocker(blocker)[0] == "unknown"
