"""Continuous dispatcher — keeps the orchestrator busy.

Two modes:

1. **Legacy mode (no --project flag):** runs picker → ``gemma_staging`` →
   ``reviewer_static_checks`` in a loop. Hardcoded shape; matches the
   sprint-1x-tenant-ai pattern. Backward-compatible.

2. **Graph-aware mode (--project <name>):** loads the project graph
   from ``<orch_repo>/ai-queue/operations/projects/<name>.graph.json``,
   walks ``router_rb`` rules to pick the implementer kind per slice
   (based on the work-order's ``files_in`` paths or frontmatter tags),
   then walks ALL downstream reviewer/scanner/aggregator/reporter/
   file_output nodes from the implementer node — instead of just
   running static_checks. Lets the elaborate graph stop being decorative.

Reviewer-supplied tests are injected from the work-order's
``## Contract`` fenced python block (when present) into the staging
dir BEFORE the reviewer chain runs, in BOTH modes.

Each iteration writes its result into
``ai-queue/orchestrator_status/<slice_id>.dispatch.json`` so the
human reviewer can find what's ready.

Designed to be invoked via __main__ as a long-running script:

    .venv/bin/python -m orchestrator.agents.plugins.continuous_dispatcher \\
        --work-orders /path/to/your/work-orders \\
        --repo /path/to/your/repo \\
        [--project your-project-name] \\
        [--dry-run]

Stops when picker returns ``skipped: True`` (no eligible pending slice
with deps satisfied) — typically because everything pending is blocked
on an in-progress slice that hasn't merged yet, or because the queue
is empty.
"""
from __future__ import annotations

import argparse
import json
import logging
import re
import sys
import time
from datetime import datetime, timezone
from fnmatch import fnmatch
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------- Contract
# Inject reviewer-supplied tests from the work-order body into the staging
# dir. Same idiom in legacy + graph-aware modes.

def _inject_reviewer_tests(staging_dir: Path, work_order_path: Path) -> int:
    """Extract ``## Contract`` fenced python block from the work-order body
    and write it into the staging dir at the path implied by the file's
    docstring or the work-order slice_id. Returns bytes written, or 0 when
    no contract block found."""
    body = work_order_path.read_text(encoding="utf-8")
    m = re.search(r"##\s*Contract.*?\n```python\n(.*?)\n```", body, re.DOTALL)
    if not m:
        return 0
    test_src = m.group(1)
    # Strip the leading author comment line (`# tgd/tests/test_X.py — author: …`).
    # That line tells us the test path; if missing, we can't place the file.
    path_match = re.match(r"^#\s*(tgd/tests/test_[\w_]+\.py).*?\n", test_src)
    if not path_match:
        return 0
    rel_path = path_match.group(1)
    test_src = test_src[path_match.end():]
    target = staging_dir / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(test_src + "\n", encoding="utf-8")
    return target.stat().st_size


def _contract_preview(work_order_path: Path) -> dict[str, Any]:
    """Dry-run helper: report what _inject_reviewer_tests WOULD do
    without writing anything. Returns {would_inject: bool, rel_path,
    bytes_to_write}."""
    body = work_order_path.read_text(encoding="utf-8")
    m = re.search(r"##\s*Contract.*?\n```python\n(.*?)\n```", body, re.DOTALL)
    if not m:
        return {"would_inject": False, "reason": "no Contract block"}
    test_src = m.group(1)
    path_match = re.match(r"^#\s*(tgd/tests/test_[\w_]+\.py).*?\n", test_src)
    if not path_match:
        return {"would_inject": False, "reason": "no path comment in Contract block"}
    rel_path = path_match.group(1)
    body_only = test_src[path_match.end():]
    return {
        "would_inject": True,
        "rel_path": rel_path,
        "bytes_to_write": len((body_only + "\n").encode("utf-8")),
    }


# ---------------------------------------------------------------- dispatch.json

def _write_dispatch_status(repo_root: Path, slice_id: str, payload: dict[str, Any]) -> None:
    out_dir = repo_root / "ai-queue" / "orchestrator_status"
    out_dir.mkdir(parents=True, exist_ok=True)
    payload = {**payload, "written_at": datetime.now(timezone.utc).isoformat()}
    (out_dir / f"{slice_id}.dispatch.json").write_text(
        json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8",
    )


# ---------------------------------------------------------------- graph routing

def _orchestrator_repo_root() -> Path:
    """orchestrator/agents/plugins/continuous_dispatcher.py → orchestrator repo root."""
    return Path(__file__).resolve().parents[3]


def _load_project_graph(project_name: str | None) -> dict | None:
    """Load the project graph JSON; return None when no project specified."""
    if not project_name:
        return None
    path = (_orchestrator_repo_root() / "ai-queue" / "operations"
            / "projects" / f"{project_name}.graph.json")
    if not path.exists():
        logger.warning("project graph not found: %s", path)
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _read_work_order_frontmatter(wo_path: Path) -> dict:
    """Parse YAML-ish frontmatter (slice_id, sprint, status, depends_on, …).
    Lightweight parser — not full YAML. Handles list-style ``[a, b]`` for
    ``depends_on`` + bare scalar values."""
    body = wo_path.read_text(encoding="utf-8")
    m = re.match(r"---\s*\n(.*?)\n---\s*\n", body, re.DOTALL)
    if not m:
        return {}
    meta: dict[str, Any] = {}
    for line in m.group(1).splitlines():
        if ":" not in line:
            continue
        k, _, v = line.partition(":")
        v = v.strip()
        if v.startswith("[") and v.endswith("]"):
            inner = v[1:-1].strip()
            meta[k.strip()] = [x.strip() for x in inner.split(",") if x.strip()]
        else:
            meta[k.strip()] = v
    return meta


def _read_files_in(wo_path: Path) -> list[str]:
    """Parse the ``## files_in`` section of a work-order; return a list of
    paths. Handles ``- path`` and ``- `path` (extend)`` shapes."""
    body = wo_path.read_text(encoding="utf-8")
    m = re.search(r"##\s*files_in\s*\n(.*?)(?=\n##|\Z)", body, re.DOTALL)
    if not m:
        return []
    paths: list[str] = []
    for line in m.group(1).splitlines():
        m2 = re.match(r"^\s*-\s*`?([^`(\s]+)", line)
        if m2:
            paths.append(m2.group(1))
    return paths


def _route_implementer(graph: dict, frontmatter: dict, files_in: list[str]) -> tuple[str, str]:
    """Walk router_rb rules to pick the implementer kind for this slice.
    Returns (kind, reason) — reason is human-readable for dry-run output."""
    router_node = next(
        (n for n in graph.get("nodes", []) if n.get("kind") == "rule_based"),
        None,
    )
    if router_node is None:
        return "gemma_staging", "no router_rb node — fallback default"

    cfg = router_node.get("config", {})
    rules = cfg.get("rules", [])
    default = cfg.get("default_target", "gemma_staging")

    for rule in rules:
        match = rule.get("match", {})
        target = rule.get("target")
        mtype = match.get("type")
        mvalue = match.get("value", "")

        if mtype == "any":
            return target, "router rule: any"

        if mtype == "tag":
            for key in ("complexity", "tag"):
                fv = frontmatter.get(key)
                if fv == mvalue:
                    return target, f"router rule: tag {key}={mvalue}"
            tags = frontmatter.get("tags") or []
            if isinstance(tags, list) and mvalue in tags:
                return target, f"router rule: tag in tags list ({mvalue})"
            continue

        if mtype == "file_regex":
            try:
                pattern = re.compile(mvalue)
            except re.error:
                continue
            for f in files_in:
                if pattern.search(f):
                    return target, f"router rule: file_regex {mvalue!r} matched {f!r}"
            continue

        if mtype == "file_glob":
            for f in files_in:
                if fnmatch(f, mvalue):
                    return target, f"router rule: file_glob {mvalue!r} matched {f!r}"
            continue

    return default, "no rule matched — default_target"


def _node_config_for_kind(graph: dict, kind: str, role: str) -> dict:
    """Find the project's node config for a given (role, kind) pair.
    Returns {} when not present in the graph (caller uses plugin defaults)."""
    for node in graph.get("nodes", []):
        if node.get("kind") == kind and node.get("role") == role:
            return node.get("config", {}) or {}
    return {}


def _downstream_node_ids(graph: dict, source_node_id: str) -> list[str]:
    """Direct outgoing edges from source_node_id."""
    return [e.get("to") for e in graph.get("edges", []) if e.get("from") == source_node_id]


def _node_by_id(graph: dict, node_id: str) -> dict | None:
    return next((n for n in graph.get("nodes", []) if n.get("id") == node_id), None)


def _impl_node_for_kind(graph: dict, kind: str) -> dict | None:
    return next(
        (n for n in graph.get("nodes", [])
         if n.get("kind") == kind and n.get("role") == "implementer"),
        None,
    )


def _walk_reviewer_chain(
    graph: dict,
    impl_node_id: str,
    *,
    static_checks_result: dict[str, Any],
    repo_root: Path,
    slice_id: str,
    head_sha: str = "",
) -> dict[str, Any]:
    """Walk reviewer/scanner/aggregator/reporter nodes downstream of the
    implementer in topological order. Each node's output feeds the next.
    Returns a dict with per-node verdicts/findings + the final aggregated
    verdict written to file_output (when present).

    Phase-1 simplification: we run static_checks ALREADY (caller passes the
    result). We also run any node that's a direct downstream of the impl
    node and isn't static_checks. Aggregator/reporter/file_output run last.
    """
    from orchestrator.agents import _builtin_registry  # noqa: F401
    from orchestrator.agents import _REGISTRY
    from orchestrator.agents.protocols import ExecutionContext, FindingsReport, Verdict

    direct_downstream = _downstream_node_ids(graph, impl_node_id)
    extra_node_ids = [
        nid for nid in direct_downstream
        if (n := _node_by_id(graph, nid)) and n.get("kind") != "static_checks"
    ]

    findings_reports: list[FindingsReport] = []
    verdicts: dict[str, dict[str, Any]] = {
        "static_checks": {
            "ok": static_checks_result.get("ok"),
            "summary": static_checks_result.get("summary"),
            "blocking_count": static_checks_result.get("blocking_count"),
        },
    }

    for nid in extra_node_ids:
        node = _node_by_id(graph, nid)
        if node is None:
            continue
        role = node.get("role")
        kind = node.get("kind")
        cfg = node.get("config", {}) or {}
        try:
            plugin_cls = _REGISTRY.get((role, kind))
            if plugin_cls is None:
                logger.warning("graph reviewer %s/%s not in registry — skipping", role, kind)
                continue
            plugin = plugin_cls(**cfg) if cfg else plugin_cls()
        except Exception as exc:  # noqa: BLE001
            verdicts[nid] = {"error": f"{type(exc).__name__}: {exc}"}
            continue

        try:
            if role == "reviewer" or role == "aggregator" or role == "reporter":
                verdict = plugin.review(
                    head_sha=head_sha,
                    task_md_path=Path(repo_root / "ai-queue" / "staged" / slice_id),
                    scan_results=findings_reports or None,
                )
                v = (verdict.verdict if isinstance(verdict, Verdict)
                     else getattr(verdict, "verdict", str(verdict)))
                r = (verdict.reason if isinstance(verdict, Verdict)
                     else getattr(verdict, "reason", ""))
                verdicts[nid] = {"verdict": v, "reason": r, "kind": kind}
            elif role == "scanner":
                fr = plugin.scan(
                    target_paths=[repo_root / "ai-queue" / "staged" / slice_id],
                    execution_context=ExecutionContext(),
                )
                if isinstance(fr, FindingsReport):
                    findings_reports.append(fr)
                    verdicts[nid] = {
                        "scanner_kind": kind,
                        "findings_count": len(fr.findings),
                        "blockers": fr.counts_by_severity().get("blocker", 0),
                    }
        except Exception as exc:  # noqa: BLE001
            verdicts[nid] = {"error": f"{type(exc).__name__}: {exc}", "kind": kind}

    # file_output nodes — write final report
    written_files: list[str] = []
    for node in graph.get("nodes", []):
        if node.get("kind") != "file_output":
            continue
        cfg = node.get("config", {}) or {}
        out_path_str = cfg.get("output_path")
        if not out_path_str:
            continue
        out_path = Path(out_path_str)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        body = (
            f"# {cfg.get('title', 'Orchestrator Slice Report')}\n\n"
            f"- slice_id: {slice_id}\n"
            f"- written_at: {datetime.now(timezone.utc).isoformat()}\n"
            f"- node_id: {node.get('id')}\n\n"
            f"## Verdicts\n\n```json\n{json.dumps(verdicts, indent=2)}\n```\n"
        )
        out_path.write_text(body, encoding="utf-8")
        written_files.append(str(out_path))

    return {
        "verdicts": verdicts,
        "findings_reports_count": len(findings_reports),
        "file_output_written": written_files,
    }


# ---------------------------------------------------------------- main loop

def run_continuous(
    work_orders_dir: str,
    repo_path: str,
    *,
    project_name: str | None = None,
    dry_run: bool = False,
    max_iterations: int = 50,
    sleep_between_s: int = 2,
    poll_when_empty: bool = False,
    poll_interval_s: int = 30,
    max_idle_polls: int = 60,
) -> dict[str, Any]:
    """Pick → impl → review in a loop. Returns a summary dict.

    When ``project_name`` is set: uses graph-aware routing + walks the
    reviewer chain. Otherwise falls back to gemma_staging + static_checks.

    When ``dry_run`` is True: skips the LLM call, prints the routing
    decision + Contract injection preview, does NOT write staged files
    or dispatch.json.

    When ``poll_when_empty`` is True: loop keeps the dispatcher alive
    after the queue drains; sleeps ``poll_interval_s`` and re-polls.
    Exits after ``max_idle_polls`` consecutive empty polls.
    """
    from orchestrator.agents import _builtin_registry  # noqa: F401
    from orchestrator.agents import _REGISTRY
    from orchestrator.agents.protocols import ExecutionContext

    summary: dict[str, Any] = {
        "started_at": datetime.now(timezone.utc).isoformat(),
        "mode": "graph-aware" if project_name else "legacy",
        "dry_run": dry_run,
        "project_name": project_name,
        "completed_slices": [],
        "blocked_slices": [],
        "errors": [],
    }
    repo_root = Path(repo_path)

    graph = _load_project_graph(project_name)
    if project_name and graph is None:
        summary["errors"].append({"phase": "graph_load",
                                   "error": f"project graph not found: {project_name}"})
        summary["finished_at"] = datetime.now(timezone.utc).isoformat()
        return summary

    picker = _REGISTRY[("primitive", "work_order_picker")]()
    # In legacy mode we hardcode the impl + reviewer instances.
    legacy_impl = _REGISTRY[("implementer", "gemma_staging")]() if not project_name else None
    legacy_reviewer = _REGISTRY[("reviewer", "static_checks")]() if not project_name else None

    idle_polls = 0
    for iteration in range(max_iterations):
        pick = picker.run(
            inputs={},
            execution_context=ExecutionContext(),
            config={
                "work_orders_dir": work_orders_dir,
                "repo_path": repo_path,
            },
        )

        if not pick.get("ok"):
            summary["errors"].append({
                "iteration": iteration,
                "phase": "picker",
                "error": pick.get("error"),
            })
            break

        if pick.get("skipped"):
            summary["last_pick_skipped_reason"] = pick.get("reason", "no eligible work-order")
            if poll_when_empty:
                idle_polls += 1
                if idle_polls >= max_idle_polls:
                    summary["exit_reason"] = f"max_idle_polls={max_idle_polls} reached"
                    break
                logger.info("[idle %d/%d] no eligible work; sleeping %ds",
                            idle_polls, max_idle_polls, poll_interval_s)
                time.sleep(poll_interval_s)
                continue
            break

        idle_polls = 0
        slice_id = pick["slice_id"]
        wo_path = Path(pick["task_md"])
        logger.info("[%s] picked", slice_id)

        # ---------------------- routing
        impl_kind = "gemma_staging"
        route_reason = "legacy default"
        impl_node_id: str | None = None
        impl_node_cfg: dict = {}
        if graph is not None:
            frontmatter = _read_work_order_frontmatter(wo_path)
            files_in = _read_files_in(wo_path)
            impl_kind, route_reason = _route_implementer(graph, frontmatter, files_in)
            node = _impl_node_for_kind(graph, impl_kind)
            if node is not None:
                impl_node_id = node.get("id")
                impl_node_cfg = node.get("config", {}) or {}
            logger.info("[%s] routed to %s (%s)", slice_id, impl_kind, route_reason)

        # ---------------------- dry-run: report + skip LLM
        if dry_run:
            preview = _contract_preview(wo_path)
            summary["completed_slices"].append({
                "slice_id": slice_id,
                "dry_run": True,
                "implementer_kind": impl_kind,
                "route_reason": route_reason,
                "impl_node_id": impl_node_id,
                "impl_node_config_keys": sorted(impl_node_cfg.keys()),
                "contract_preview": preview,
                "files_in": _read_files_in(wo_path),
            })
            time.sleep(sleep_between_s)
            continue

        # ---------------------- impl
        if graph is not None:
            impl_cls = _REGISTRY.get(("implementer", impl_kind))
            if impl_cls is None:
                summary["errors"].append({
                    "slice_id": slice_id,
                    "phase": "impl_lookup",
                    "error": f"implementer kind {impl_kind!r} not registered",
                })
                continue
            try:
                impl = impl_cls(**impl_node_cfg) if impl_node_cfg else impl_cls()
            except TypeError:
                # Fallback: some plugins reject ** unpacking of unknown keys
                impl = impl_cls()
        else:
            impl = legacy_impl

        impl_result = impl.run(
            task_md_path=Path(pick["handoff_path"]),
            beacon_state=pick,
        )
        impl_payload = {
            "slice_id": slice_id,
            "impl_success": impl_result.success,
            "impl_error": impl_result.error,
            "files_count": len(impl_result.files_touched),
            "implementer_kind": impl_kind,
            "route_reason": route_reason,
        }

        if not impl_result.success:
            _write_dispatch_status(repo_root, slice_id, {**impl_payload, "stage": "impl_failed"})
            summary["errors"].append({"slice_id": slice_id, "phase": "impl", "error": impl_result.error})
            time.sleep(sleep_between_s)
            continue

        if str(impl_result.error or "").startswith("BLOCKER"):
            _write_dispatch_status(repo_root, slice_id, {**impl_payload, "stage": "blocker_filed"})
            summary["blocked_slices"].append({
                "slice_id": slice_id,
                "blocker": impl_result.error,
            })
            time.sleep(sleep_between_s)
            continue

        # ---------------------- inject Contract
        staged_root = repo_root / "ai-queue" / "staged"
        staging_dir = staged_root / slice_id
        injected_bytes = _inject_reviewer_tests(staging_dir, wo_path)
        impl_payload["reviewer_tests_injected_bytes"] = injected_bytes

        # ---------------------- static_checks (always runs in both modes)
        if graph is not None:
            sc_cfg = _node_config_for_kind(graph, "static_checks", "reviewer")
            sc_cls = _REGISTRY.get(("reviewer", "static_checks"))
            sc_plugin = sc_cls(**sc_cfg) if sc_cfg else sc_cls()
        else:
            sc_plugin = legacy_reviewer
        rev_result = sc_plugin.run(
            inputs={"beacon_state": pick},
            execution_context=ExecutionContext(),
            config={},
        )
        rev_payload = {
            **impl_payload,
            "review_ok": rev_result.get("ok"),
            "review_summary": rev_result.get("summary"),
            "review_blocking_count": rev_result.get("blocking_count"),
            "auto_fixed_count": rev_result.get("auto_fixed_count"),
            "stage": "reviewed",
        }

        # ---------------------- graph reviewer chain (graph-aware mode only)
        if graph is not None and impl_node_id is not None:
            try:
                chain_result = _walk_reviewer_chain(
                    graph, impl_node_id,
                    static_checks_result=rev_result,
                    repo_root=repo_root,
                    slice_id=slice_id,
                )
                rev_payload["graph_chain"] = chain_result
            except Exception as exc:  # noqa: BLE001
                logger.exception("graph reviewer chain failed for %s", slice_id)
                rev_payload["graph_chain_error"] = f"{type(exc).__name__}: {exc}"

        _write_dispatch_status(repo_root, slice_id, rev_payload)
        summary["completed_slices"].append({
            "slice_id": slice_id,
            "review_ok": rev_result.get("ok"),
            "review_summary": rev_result.get("summary"),
            "implementer_kind": impl_kind,
        })
        time.sleep(sleep_between_s)

    summary["finished_at"] = datetime.now(timezone.utc).isoformat()
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Continuous dispatcher loop")
    parser.add_argument("--work-orders", required=True)
    parser.add_argument("--repo", required=True)
    parser.add_argument(
        "--project",
        default=None,
        help="Project name; loads <orch>/ai-queue/operations/projects/<name>.graph.json "
             "for graph-aware routing + reviewer chain. Omit for legacy "
             "(gemma_staging + static_checks) mode.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run picker + routing + Contract injection preview without firing the LLM. "
             "Cheap iteration mode. NEVER writes staged files or dispatch.json.",
    )
    parser.add_argument("--max-iterations", type=int, default=50)
    parser.add_argument("--sleep", type=int, default=2)
    parser.add_argument("--poll", action="store_true",
                        help="Stay alive when queue is empty; poll for new work-orders")
    parser.add_argument("--poll-interval", type=int, default=30)
    parser.add_argument("--max-idle-polls", type=int, default=60)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    summary = run_continuous(
        work_orders_dir=args.work_orders,
        repo_path=args.repo,
        project_name=args.project,
        dry_run=args.dry_run,
        max_iterations=args.max_iterations,
        sleep_between_s=args.sleep,
        poll_when_empty=args.poll,
        poll_interval_s=args.poll_interval,
        max_idle_polls=args.max_idle_polls,
    )
    print(json.dumps(summary, indent=2))
    return 0 if not summary["errors"] else 1


if __name__ == "__main__":
    sys.exit(main())
