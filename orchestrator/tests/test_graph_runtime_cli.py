"""Tests for graph_runtime_cli (PO-4e)."""
from __future__ import annotations

import json

import pytest

from orchestrator.agents import register
from orchestrator.agents.protocols import (
    Finding,
    FindingsReport,
    Scanner,
)
from orchestrator.modes.graph_runtime_cli import main


@pytest.fixture
def cli_stub_scanner():
    """Register a deterministic scanner for CLI graph invocation."""
    from orchestrator.agents import _REGISTRY, KINDS_BY_ROLE

    @register("scanner", "cli_stub_po4e")
    class _Scan(Scanner):
        def scan(self, scope):
            return FindingsReport(
                findings=[Finding(severity="low", category="c", description="d")],
                scanner_kind="cli_stub_po4e",
                scope_description="stub",
                pass_counts={},
            )

    yield
    _REGISTRY.pop(("scanner", "cli_stub_po4e"), None)
    KINDS_BY_ROLE.get("scanner", set()).discard("cli_stub_po4e")


def _write_graph_json(path, project_name="cli-demo"):
    path.write_text(json.dumps({
        "schema_version": 1,
        "project": {"name": project_name},
        "budget": {},
        "nodes": [{"id": "s1", "role": "scanner", "kind": "cli_stub_po4e"}],
        "edges": [],
        "triggers": [{"event": "manual"}],
    }))


def test_cli_exits_zero_on_successful_run(cli_stub_scanner, tmp_path, capsys):
    """A clean manual graph execution returns exit code 0."""
    graph_json = tmp_path / "g.json"
    _write_graph_json(graph_json)
    runs_dir = tmp_path / "runs"
    rc = main([str(graph_json), "--mode-runs-dir", str(runs_dir)])
    assert rc == 0
    captured = capsys.readouterr()
    assert "run_id=" in captured.out
    assert "status=complete" in captured.out


def test_cli_exits_two_on_missing_graph_file(tmp_path, capsys):
    """A nonexistent graph JSON exits with code 2 and a stderr message."""
    rc = main([str(tmp_path / "nope.json")])
    assert rc == 2
    assert "not found" in capsys.readouterr().err


def test_cli_exits_two_on_invalid_graph_json(tmp_path, capsys):
    """Malformed JSON exits with code 2 and stderr explanation."""
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    rc = main([str(bad)])
    assert rc == 2
    assert "failed to load graph" in capsys.readouterr().err


def test_cli_writes_state_json_to_mode_runs_dir(cli_stub_scanner, tmp_path):
    """CLI run produces a state.json under the chosen mode_runs_dir."""
    graph_json = tmp_path / "g.json"
    _write_graph_json(graph_json)
    runs_dir = tmp_path / "runs"
    main([str(graph_json), "--mode-runs-dir", str(runs_dir)])
    state_files = list(runs_dir.glob("graph-*/state.json"))
    assert len(state_files) == 1
    data = json.loads(state_files[0].read_text())
    assert data["status"] == "complete"
    assert "s1" in data["outputs"]


# ── stored API keys reach the run ────────────────────────────────────
#
# A run launched by the dashboard lives in a transient ``systemd-run
# --user`` unit, which gets the user manager's environment and not the
# dashboard's (checked 2026-08-30: ``FOO=1 systemd-run --user --pipe env``
# prints no FOO). The CLI therefore has to load the secrets store itself,
# or a key set on /connections silently never reaches a paid node.
# Mutation that turns these red: delete ``secrets_store.load_into_environ()``
# from ``main()``.


def test_a_stored_key_reaches_the_run_process(
    cli_stub_scanner, tmp_path, monkeypatch,
):
    from orchestrator import secrets_store

    monkeypatch.setenv("AI_PITLANE_CONFIG_DIR", str(tmp_path / "config"))
    secrets_store.set_secret("PROBE_API_KEY", "stored-in-secrets-env")
    # set_secret also exports into this process; drop that so the only way
    # the key can be present after main() is the CLI reading the store —
    # which is exactly the situation inside a fresh systemd unit.
    monkeypatch.delenv("PROBE_API_KEY", raising=False)

    graph_json = tmp_path / "g.json"
    _write_graph_json(graph_json)
    main([str(graph_json), "--mode-runs-dir", str(tmp_path / "runs")])

    import os
    assert os.environ.get("PROBE_API_KEY") == "stored-in-secrets-env"


def test_a_shell_export_still_wins_over_the_stored_key(
    cli_stub_scanner, tmp_path, monkeypatch,
):
    """The store fills gaps; it must not clobber what the operator exported.
    Mutation that turns this red: ``load_into_environ(override=True)``."""
    from orchestrator import secrets_store

    monkeypatch.setenv("AI_PITLANE_CONFIG_DIR", str(tmp_path / "config"))
    secrets_store.set_secret("PROBE_API_KEY", "stored")
    monkeypatch.setenv("PROBE_API_KEY", "exported")

    graph_json = tmp_path / "g.json"
    _write_graph_json(graph_json)
    main([str(graph_json), "--mode-runs-dir", str(tmp_path / "runs")])

    import os
    assert os.environ["PROBE_API_KEY"] == "exported"
