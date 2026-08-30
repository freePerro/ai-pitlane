"""StaticChecksReviewer — cheap deterministic gate over a staged-PR folder.

Sits between gemma_staging and the human reviewer. Catches the recurring
classes of Gemma-defect that don't need a model to find:

  * **ruff** on every staged ``.py`` — deprecated APIs, undefined names, bad
    imports, syntax issues. (Bucket 1: mechanical lint.)
  * **import smoke** on every staged source file in a git-worktree overlay of
    the repo — catches circular imports, missing imports, wrong module
    paths. (Bucket 3: architectural / SDK API.)
  * **pytest --collect-only** on every staged ``test_*.py`` in the same
    overlay — catches fixture references that don't exist, NOT NULL fixture
    violations, undefined names, marker typos. (Bucket 2: codebase awareness.)

Writes ``static_check.json`` next to the staged folder's ``meta.json``;
returns a structured outcome dict for downstream nodes.

Worktree approach (not hardlink + cp -al): ``git worktree add /tmp/<id>
HEAD`` gives a clean read/write copy with its own .git index, isolated from
the live repo, removable in one command. Heavier than hardlink but safer —
nothing the checks do can leak back into the real working tree.
"""
from __future__ import annotations

import json
import logging
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from orchestrator.agents import register
from orchestrator.agents.protocols import ExecutionContext

logger = logging.getLogger(__name__)


@register("reviewer", "static_checks")
class StaticChecksReviewer:
    """Run ruff + import smoke + pytest --collect-only against a staging dir."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "staged_root": {
                    "type": "string",
                    "default": "",
                    "description": "Override staged root. Default <repo_path>/ai-queue/staged.",
                },
                "venv_path": {
                    "type": "string",
                    "default": ".venv",
                    "description": "Repo-relative path to the python venv used for ruff/pytest/import.",
                },
                "run_ruff": {"type": "boolean", "default": True},
                "run_import_smoke": {"type": "boolean", "default": True},
                "run_pytest_collect": {"type": "boolean", "default": True},
                "run_pytest_full": {
                    "type": "boolean",
                    "default": True,
                    "description": "Actually execute staged test files (not just --collect-only). Catches assertion bugs, fixture-runtime failures, mock setup errors that survive collection. Bumps timeout cost ~5-30s per slice but eliminates the 'collected but doesn't run' bug class.",
                },
                "auto_fix_ruff": {
                    "type": "boolean",
                    "default": True,
                    "description": "When True, run `ruff --fix --unsafe-fixes` once before the lint pass and report only what survives. Eliminates the 'every slice has 5-15 cosmetic findings I auto-fix anyway' tool-call drag.",
                },
                "ruff_select": {
                    "type": "string",
                    "default": "E,F,W,UP,B,SIM,DTZ",
                    "description": "Ruff rule selection. UP catches deprecated APIs (datetime.utcnow); DTZ catches naive datetimes; B catches bug-prone patterns.",
                },
                "ruff_ignore": {
                    "type": "string",
                    "default": "B008",
                    "description": "Ruff rules to ignore. B008 (Depends in defaults) is the FastAPI canonical pattern — flagging it produces false positives on every router slice.",
                },
                "timeout_s": {"type": "integer", "default": 60},
                "pytest_timeout_s": {
                    "type": "integer",
                    "default": 120,
                    "description": "Separate timeout for the full pytest execution pass (collect + run). Default higher than `timeout_s` because real test runs are slower than ruff/import.",
                },
                "run_vitest": {
                    "type": "boolean",
                    "default": True,
                    "description": "Run vitest against any staged Vue/JS/TS test files under <repo>/tgd/frontend/. Catches Vue component test failures the same way pytest_run catches Python ones. Symlinks node_modules from the live repo so the worktree overlay can resolve deps without a fresh `npm install`.",
                },
                "vitest_timeout_s": {
                    "type": "integer",
                    "default": 180,
                    "description": "Vitest can be slow on cold runs (jsdom startup, Vue compile). Higher default than pytest_timeout_s.",
                },
                "frontend_path": {
                    "type": "string",
                    "default": "tgd/frontend",
                    "description": "Repo-relative path to the frontend root. Vitest runs from here; node_modules is symlinked from the live repo's frontend.",
                },
            },
            "additionalProperties": False,
        }

    def __init__(
        self,
        staged_root: str = "",
        venv_path: str = ".venv",
        run_ruff: bool = True,
        run_import_smoke: bool = True,
        run_pytest_collect: bool = True,
        ruff_select: str = "E,F,W,UP,B,SIM,DTZ",
        ruff_ignore: str = "B008",
        timeout_s: int = 60,
        run_pytest_full: bool = True,
        auto_fix_ruff: bool = True,
        pytest_timeout_s: int = 120,
        run_vitest: bool = True,
        vitest_timeout_s: int = 180,
        frontend_path: str = "tgd/frontend",
    ) -> None:
        self.staged_root = staged_root
        self.venv_path = venv_path
        self.run_ruff = run_ruff
        self.run_import_smoke = run_import_smoke
        self.run_pytest_collect = run_pytest_collect
        self.run_pytest_full = run_pytest_full
        self.auto_fix_ruff = auto_fix_ruff
        self.ruff_select = ruff_select
        self.ruff_ignore = ruff_ignore
        self.timeout_s = timeout_s
        self.pytest_timeout_s = pytest_timeout_s
        self.run_vitest = run_vitest
        self.vitest_timeout_s = vitest_timeout_s
        self.frontend_path = frontend_path

    def run(
        self,
        inputs: dict[str, Any],
        execution_context: ExecutionContext,
        config: dict,
    ) -> dict[str, Any]:
        beacon = inputs.get("beacon_state") or inputs
        slice_id = beacon.get("slice_id") or beacon.get("task_id")
        repo_override = beacon.get("repo_path")
        if not slice_id:
            return {"ok": False, "error": "beacon_state.slice_id required"}
        if not repo_override:
            return {"ok": False, "error": "beacon_state.repo_path required"}

        repo_root = Path(str(repo_override))
        if not (repo_root / ".git").exists():
            return {"ok": False, "error": f"repo_path is not a git checkout: {repo_root}"}

        staged_root_cfg = str(config.get("staged_root", "")) or self.staged_root
        staged_root = Path(staged_root_cfg) if staged_root_cfg else repo_root / "ai-queue" / "staged"
        staging_dir = staged_root / slice_id
        if not staging_dir.is_dir():
            return {"ok": False, "error": f"staging dir not found: {staging_dir}"}

        run_ruff = bool(config.get("run_ruff", self.run_ruff))
        run_imp = bool(config.get("run_import_smoke", self.run_import_smoke))
        run_pytest = bool(config.get("run_pytest_collect", self.run_pytest_collect))
        run_pytest_full = bool(config.get("run_pytest_full", self.run_pytest_full))
        auto_fix_ruff = bool(config.get("auto_fix_ruff", self.auto_fix_ruff))
        run_vitest = bool(config.get("run_vitest", self.run_vitest))
        venv_rel = str(config.get("venv_path", self.venv_path))
        ruff_select = str(config.get("ruff_select", self.ruff_select))
        ruff_ignore = str(config.get("ruff_ignore", self.ruff_ignore))
        timeout_s = int(config.get("timeout_s", self.timeout_s))
        pytest_timeout_s = int(config.get("pytest_timeout_s", self.pytest_timeout_s))
        vitest_timeout_s = int(config.get("vitest_timeout_s", self.vitest_timeout_s))
        frontend_rel = str(config.get("frontend_path", self.frontend_path))

        venv_python = repo_root / venv_rel / "bin" / "python"
        venv_ruff = repo_root / venv_rel / "bin" / "ruff"
        venv_pytest = repo_root / venv_rel / "bin" / "pytest"

        staged_py = sorted(p for p in staging_dir.rglob("*.py") if p.is_file())
        findings: list[dict[str, Any]] = []

        # ── 1. Ruff (no scratch needed; reads files standalone) ─────────────
        auto_fixed_count = 0
        if run_ruff and staged_py:
            if not venv_ruff.exists():
                findings.append({
                    "kind": "ruff",
                    "severity": "warning",
                    "file": None,
                    "details": f"ruff not installed at {venv_ruff}; skipping lint pass",
                })
            else:
                # 1a. Auto-fix pass — runs `ruff --fix --unsafe-fixes` first.
                # Eliminates the "every slice has 5-15 cosmetic findings I auto-fix
                # anyway" tool-call drag. Cosmetic fixes (W292, W293, F401, etc.)
                # are deterministic and reversible (the staged files are scratch).
                # Unsafe fixes (e.g. f-string conversion) included by default —
                # the staged dir is a review folder; if a fix is wrong the human
                # diff catches it before commit.
                if auto_fix_ruff:
                    fix_cmd = [str(venv_ruff), "check", "--fix", "--unsafe-fixes",
                               "--select", ruff_select, "--ignore", ruff_ignore,
                               "--no-cache", *[str(p) for p in staged_py]]
                    fix_proc = _run(fix_cmd, cwd=repo_root, timeout=timeout_s)
                    auto_fixed_count = _count_fixed(fix_proc.stdout + fix_proc.stderr)

                # 1b. Lint pass — only what survives the auto-fix is reported.
                cmd = [str(venv_ruff), "check", "--select", ruff_select,
                       "--ignore", ruff_ignore, "--no-cache",
                       *[str(p) for p in staged_py]]
                proc = _run(cmd, cwd=repo_root, timeout=timeout_s)
                if proc.returncode != 0:
                    findings.append({
                        "kind": "ruff",
                        "severity": "error",
                        "file": None,
                        "details": (proc.stdout + proc.stderr).strip(),
                    })

        # ── Vitest target detection (Vue/JS/TS staged tests under frontend) ──
        staged_frontend_tests = sorted(
            p for p in staging_dir.rglob("*")
            if p.is_file()
            and (p.suffix in (".test.js", ".test.ts", ".spec.js", ".spec.ts")
                 or p.name.endswith((".test.js", ".test.ts", ".spec.js", ".spec.ts")))
            and frontend_rel in str(p.relative_to(staging_dir))
        )

        # ── 2 + 3 + 4. Worktree overlay for import + pytest + vitest ────────
        need_worktree = run_imp or run_pytest or (run_vitest and staged_frontend_tests)
        if need_worktree:
            scratch_path: Path | None = None
            try:
                scratch_path = _make_worktree(repo_root)
                # Overlay every SIBLING staged dir first (alphabetical order),
                # then the current slice's dir LAST so its files win on
                # conflict. This lets cross-slice imports resolve during the
                # smoke test — e.g. cc2-s13 importing from cc2-s12's staged
                # `command_center/backend/auth.py` succeeds even though s12
                # hasn't been merged yet. Without this, every slice that
                # depends on a prior staged-only slice fails import_smoke.
                for sibling in sorted(staged_root.iterdir()):
                    if not sibling.is_dir():
                        continue
                    if sibling.name == slice_id:
                        continue  # current slice — overlaid last
                    _overlay_staged_files(sibling, scratch_path)
                _overlay_staged_files(staging_dir, scratch_path)
                # Symlink node_modules from the live repo so vitest can resolve
                # deps without `npm install` (which would take ~60s and fail
                # offline). The worktree's checkout never has node_modules
                # because it's git-ignored.
                if run_vitest and staged_frontend_tests:
                    _symlink_node_modules(repo_root / frontend_rel, scratch_path / frontend_rel)

                # 2. Import smoke on staged source files (skip tests; they
                # collect later).
                if run_imp:
                    for py_file in staged_py:
                        if py_file.name.startswith("test_") or py_file.name == "__init__.py":
                            continue
                        if py_file.name == "meta.json" or py_file.suffix != ".py":
                            continue
                        rel = py_file.relative_to(staging_dir)
                        module = ".".join(rel.with_suffix("").parts)
                        if not module:
                            continue
                        # Path-based loader handles digit-leading filenames
                        # (alembic revisions like 047_foo.py) where dotted
                        # `import tgd.migrations.versions.047_foo` is a
                        # SyntaxError. Worktree root stays on sys.path so
                        # the loaded module's own siblings still resolve.
                        scratch_file = scratch_path / rel
                        loader_src = (
                            "import sys, importlib.util\n"
                            f"sys.path.insert(0, {str(scratch_path)!r})\n"
                            f"spec = importlib.util.spec_from_file_location("
                            f"'staged_smoke', {str(scratch_file)!r})\n"
                            "mod = importlib.util.module_from_spec(spec)\n"
                            "spec.loader.exec_module(mod)\n"
                        )
                        cmd = [str(venv_python), "-c", loader_src]
                        proc = _run(cmd, cwd=scratch_path, timeout=timeout_s)
                        if proc.returncode != 0:
                            findings.append({
                                "kind": "import_smoke",
                                "severity": "error",
                                "file": str(rel),
                                "module": module,
                                "details": (proc.stderr or proc.stdout).strip(),
                            })

                # 3. pytest — collect, then optionally run.
                test_rels = [
                    str(p.relative_to(staging_dir))
                    for p in staged_py
                    if p.name.startswith("test_")
                ]

                # 3a. --collect-only first. If collection fails, don't bother
                # trying the full run: the same import error will fire and the
                # collection diagnostic is cleaner.
                collect_failed = False
                if run_pytest and test_rels and venv_pytest.exists():
                    cmd = [str(venv_pytest), "--collect-only", "-q",
                           "-p", "no:cacheprovider", *test_rels]
                    proc = _run(cmd, cwd=scratch_path, timeout=timeout_s)
                    if proc.returncode != 0:
                        collect_failed = True
                        findings.append({
                            "kind": "pytest_collect",
                            "severity": "error",
                            "file": None,
                            "details": (proc.stderr + proc.stdout).strip()[-4000:],
                        })

                # 3b. Full pytest run. Catches assertion bugs, fixture-runtime
                # failures, and stream-of-consciousness comments-as-asserts that
                # survive collection. Skipped when collection already failed.
                if run_pytest_full and test_rels and venv_pytest.exists() and not collect_failed:
                    cmd = [str(venv_pytest), "-q", "-p", "no:cacheprovider",
                           "-x",  # stop on first failure — keeps output focused
                           *test_rels]
                    proc = _run(cmd, cwd=scratch_path, timeout=pytest_timeout_s)
                    if proc.returncode != 0:
                        findings.append({
                            "kind": "pytest_run",
                            "severity": "error",
                            "file": None,
                            "details": (proc.stderr + proc.stdout).strip()[-6000:],
                        })

                # ── 4. Vitest on staged frontend tests ──────────────────────
                # Mirror of pytest_run: run the actual tests, not just type-
                # check. Catches Vue component assertion failures, missing
                # mounts, props-missing, store hookup errors. Symlinked
                # node_modules above means vitest finds vue, vitest, jsdom,
                # @vitejs/plugin-vue, etc. without a fresh install.
                if run_vitest and staged_frontend_tests:
                    fe_dir = scratch_path / frontend_rel
                    npx = _which_npx(repo_root, scratch_path)
                    if not (fe_dir / "node_modules" / "vitest").exists():
                        findings.append({
                            "kind": "vitest_run",
                            "severity": "warning",
                            "file": None,
                            "details": (
                                f"vitest not resolvable in {fe_dir / 'node_modules' / 'vitest'} "
                                "— skipping; make sure tgd/frontend/node_modules is populated "
                                "in the live repo."
                            ),
                        })
                    elif npx is None:
                        findings.append({
                            "kind": "vitest_run",
                            "severity": "warning",
                            "file": None,
                            "details": "npx not found on PATH; skipping vitest pass.",
                        })
                    else:
                        # Build relative test paths from the frontend dir.
                        fe_abs = (repo_root / frontend_rel).resolve()
                        rel_tests: list[str] = []
                        for t in staged_frontend_tests:
                            t_in_scratch = scratch_path / t.relative_to(staging_dir)
                            try:
                                rel_tests.append(str(t_in_scratch.resolve().relative_to(fe_abs.parent / fe_abs.name)))
                            except ValueError:
                                # Fall back to absolute path within scratch
                                rel_tests.append(str(t_in_scratch))
                        # Default reporter works across vitest versions; "basic"
                        # was renamed in newer versions and resolves as a module
                        # path on some installs (file: not found).
                        cmd = [npx, "vitest", "run", *rel_tests]
                        proc = _run(cmd, cwd=fe_dir, timeout=vitest_timeout_s)
                        if proc.returncode != 0:
                            findings.append({
                                "kind": "vitest_run",
                                "severity": "error",
                                "file": None,
                                "details": (proc.stderr + proc.stdout).strip()[-6000:],
                            })
            finally:
                if scratch_path is not None:
                    _cleanup_worktree(repo_root, scratch_path)

        # ── Result ─────────────────────────────────────────────────────────
        blocking = sum(1 for f in findings if f["severity"] == "error")
        report = {
            "slice_id": slice_id,
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "ok": blocking == 0,
            "findings_count": len(findings),
            "blocking_count": blocking,
            "auto_fixed_count": auto_fixed_count,
            "findings": findings,
        }
        out_path = staging_dir / "static_check.json"
        out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

        return {
            "ok": blocking == 0,
            "slice_id": slice_id,
            "findings_count": len(findings),
            "blocking_count": blocking,
            "auto_fixed_count": auto_fixed_count,
            "findings_path": str(out_path),
            "summary": _summary(findings, auto_fixed_count),
        }

    def review_with_inputs(
        self,
        head_sha: str,
        task_md_path: Any,
        scan_results: list[Any],
        inputs: dict[str, Any],
    ) -> Any:
        """Adapter so static_checks works as a graph reviewer node.

        The continuous_dispatcher calls .run(inputs, ec, config) directly.
        The graph_runtime's reviewer dispatcher calls .review_with_inputs(...)
        with `inputs` shaped as {upstream_node_id: NodeOutput}. We walk that
        for a dict-shaped upstream output carrying slice_id + repo_path
        (typically wo_picker), synthesize a beacon_state, and reuse run()."""
        from orchestrator.agents.protocols import Verdict

        beacon: dict[str, Any] = {}
        for upstream in inputs.values():
            out = getattr(upstream, "output_data", None) or getattr(upstream, "output", None)
            if isinstance(out, dict) and out.get("slice_id") and out.get("repo_path"):
                beacon = {
                    "slice_id": out["slice_id"],
                    "task_id": out.get("task_id") or out["slice_id"],
                    "repo_path": out["repo_path"],
                }
                break
        if not beacon:
            return Verdict(
                verdict="blocked",
                reason="static_checks: no upstream dict with slice_id+repo_path found",
            )

        result = self.run(
            inputs={"beacon_state": beacon},
            execution_context=None,  # type: ignore[arg-type]
            config={},
        )
        if not result.get("ok"):
            err = result.get("error")
            if err:
                return Verdict(verdict="blocked", reason=f"static_checks: {err}")
            return Verdict(
                verdict="redo",
                reason=f"static_checks: {result.get('blocking_count', 0)} blocking — {result.get('summary', '')}",
                redo_scope="static_checks failures — see findings JSON",
            )
        return Verdict(
            verdict="accept",
            reason=f"static_checks: {result.get('summary', 'ok')}",
        )


# ── helpers ─────────────────────────────────────────────────────────────


def _check_env() -> dict[str, str]:
    """Subprocess env with sane defaults for at-import-time gates that
    target code may enforce (JWT signing key, etc.). These are NOT real
    secrets — they exist so module imports don't blow up in the
    static-check sandbox. If your target repo needs additional dummy
    env vars at import time, extend via plugin config."""
    import os

    env = os.environ.copy()
    env.setdefault("JWT_SECRET", "static_check_dummy_jwt_secret_32bytes_or_more_xx")
    return env


def _run(cmd: list[str], *, cwd: Path, timeout: int) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False,
            env=_check_env(),
        )
    except subprocess.TimeoutExpired as exc:
        # Re-shape timeout into a CompletedProcess so the caller's branch
        # logic doesn't have to special-case it.
        return subprocess.CompletedProcess(
            args=cmd,
            returncode=124,
            stdout=str(exc.stdout or "")[-2000:],
            stderr=f"timeout after {timeout}s",
        )


def _make_worktree(repo_root: Path) -> Path:
    """Create an isolated git worktree at HEAD. Caller must clean up."""
    scratch = Path(tempfile.mkdtemp(prefix="staged-check-"))
    # mkdtemp creates the dir; git worktree add wants it to NOT exist.
    scratch.rmdir()
    proc = subprocess.run(
        ["git", "worktree", "add", "--detach", str(scratch), "HEAD"],
        cwd=repo_root, capture_output=True, text=True, check=False, timeout=30,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git worktree add failed: {proc.stderr.strip()}")
    return scratch


def _cleanup_worktree(repo_root: Path, scratch: Path) -> None:
    subprocess.run(
        ["git", "worktree", "remove", "--force", str(scratch)],
        cwd=repo_root, capture_output=True, text=True, check=False, timeout=30,
    )
    if scratch.exists():
        # Belt-and-suspenders if worktree remove failed
        shutil.rmtree(scratch, ignore_errors=True)


def _symlink_node_modules(live_frontend: Path, scratch_frontend: Path) -> None:
    """Make the worktree's frontend dir share the live repo's node_modules.

    git worktree gives us a clean checkout; node_modules is .gitignore'd so it
    never ends up in the worktree. Without it, vitest can't resolve any of
    its own deps. Symlinking is fast (no copy), read-only enough (we don't
    write to node_modules from tests), and avoids a 60s `npm install` per
    review.
    """
    live_nm = live_frontend / "node_modules"
    if not live_nm.is_dir():
        return  # frontend has no installed deps; vitest pass will surface that
    scratch_frontend.mkdir(parents=True, exist_ok=True)
    target = scratch_frontend / "node_modules"
    if target.exists() or target.is_symlink():
        try:
            target.unlink()
        except IsADirectoryError:
            shutil.rmtree(target, ignore_errors=True)
    target.symlink_to(live_nm.resolve())


def _which_npx(repo_root: Path, scratch: Path) -> str | None:
    """Locate npx — prefer a repo-pinned binary (rare) over PATH."""
    import shutil as _sh

    return _sh.which("npx")


def _overlay_staged_files(staging_dir: Path, scratch: Path) -> None:
    """Copy every staged file (except meta/static_check sidecars) over its
    counterpart in the scratch worktree."""
    skip_names = {"meta.json", "static_check.json"}
    for src in staging_dir.rglob("*"):
        if not src.is_file():
            continue
        if src.name in skip_names:
            continue
        rel = src.relative_to(staging_dir)
        dst = scratch / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


def _summary(findings: list[dict[str, Any]], auto_fixed: int = 0) -> str:
    head = f"auto-fixed={auto_fixed}, " if auto_fixed else ""
    if not findings:
        return f"{head}clean".lstrip(", ")
    by_kind: dict[str, int] = {}
    for f in findings:
        by_kind[f["kind"]] = by_kind.get(f["kind"], 0) + 1
    parts: list[str] = []
    for kind in ("ruff", "import_smoke", "pytest_collect", "pytest_run", "vitest_run"):
        if kind in by_kind:
            parts.append(f"{kind}={by_kind[kind]}")
    return head + ", ".join(parts)


def _count_fixed(stdout_stderr: str) -> int:
    """Parse `ruff --fix` output for the count of applied fixes.

    Ruff prints lines like ``Found 25 errors (24 fixed, 1 remaining).``
    when fixes apply. Returns 0 when no match — auto-fix produced nothing
    or output shape changed."""
    import re

    m = re.search(r"\((\d+) fixed", stdout_stderr)
    return int(m.group(1)) if m else 0
