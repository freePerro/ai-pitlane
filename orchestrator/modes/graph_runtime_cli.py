"""CLI entrypoint for GraphRuntime (PO-4e).

Invoked by ``run_launcher`` (the dashboard's Launch button, in a transient
``systemd-run --user`` unit), by ``drain`` in-process, by the ``.service``
units ``graph_triggers.py`` renders, or by hand for a manual run:

    python -m orchestrator.modes.graph_runtime_cli path/to/graph.json

**This process loads the stored API keys itself.** A transient systemd unit
gets the user manager's environment, not the dashboard's — verified on
2026-08-30: ``FOO=1 systemd-run --user --pipe env`` prints no ``FOO``. So a
key set on ``/connections`` (``secrets_store``) reached the dashboard and the
fallback process-group path, but never a run launched under systemd. Loading
here, at the start of the run, is the one place that covers every launcher.
Shell exports still win: ``load_into_environ`` never overrides a variable
that is already set.

Exits non-zero if the run's final status is ``failed`` (topological
cycle, graph load error, etc.). Individual node failures do NOT fail
the run — they're captured in ``state.json`` per PO-4a semantics.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from orchestrator import secrets_store

# Side-effect import — every built-in plugin registers into _REGISTRY.
# Without this, load_graph_from_json() rejects every known-good project
# (fired once 2026-04-19: "kind 'deterministic_python' not registered;
# registered: []" when the watchdog spawned this subprocess).
from orchestrator.agents import _builtin_registry  # noqa: F401
from orchestrator.graph_schema import (
    TriggerSpec,
    load_graph_from_json,
)
from orchestrator.modes.graph_runtime import GraphRuntime


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="graph_runtime_cli",
        description="Execute a ProjectGraph end-to-end.",
    )
    parser.add_argument(
        "graph_json",
        type=Path,
        help="Path to the graph JSON file conforming to the Plan O schema.",
    )
    parser.add_argument(
        "--mode-runs-dir",
        type=Path,
        default=None,
        help="Override the default ai-queue/operations/mode_runs/ directory.",
    )
    args = parser.parse_args(argv)

    # Before the graph loads, so a plugin that reads its key at import or
    # at config time sees it. Names are logged by the store; values never.
    secrets_store.load_into_environ()

    if not args.graph_json.exists():
        print(f"error: graph file not found: {args.graph_json}",
              file=sys.stderr)
        return 2

    try:
        graph = load_graph_from_json(args.graph_json)
    except Exception as exc:
        print(f"error: failed to load graph: {exc}", file=sys.stderr)
        return 2

    # Trigger context from the watchdog (or the operator running this
    # by hand). Three env vars all optional: event defaults to "manual",
    # path is the file that fired the watcher, and metadata is a JSON
    # blob that propagates inline launch fields (task_md, repo_path)
    # through to implementer beacon_state.
    trigger: TriggerSpec | None = None
    env_event = os.environ.get("ORCHESTRATOR_TRIGGER_EVENT")
    env_path = os.environ.get("ORCHESTRATOR_TRIGGER_PATH")
    env_meta_raw = os.environ.get("ORCHESTRATOR_TRIGGER_METADATA")
    if env_event or env_path or env_meta_raw:
        meta: dict = {}
        if env_meta_raw:
            try:
                parsed_meta = json.loads(env_meta_raw)
                if isinstance(parsed_meta, dict):
                    meta = parsed_meta
            except json.JSONDecodeError as exc:
                print(
                    f"warning: ORCHESTRATOR_TRIGGER_METADATA not valid JSON: {exc}",
                    file=sys.stderr,
                )
        trigger = TriggerSpec(
            event=env_event or "manual",
            path=env_path,
            metadata=meta,
        )

    runtime = GraphRuntime(
        graph, trigger=trigger, mode_runs_dir=args.mode_runs_dir,
    )
    run = runtime.execute()
    print(f"run_id={run.run_id} status={run.status}")
    return 0 if run.status == "complete" else 1


if __name__ == "__main__":
    raise SystemExit(main())
