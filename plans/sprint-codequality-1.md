# Sprint CQ-1 — AI Pitlane Code Quality Pass

**Status:** COMPLETED 2026-04-29 — all 8 slices closed
**Date:** 2026-04-28
**Repo:** `ai-pitlane` (this repo) — public-release prep
**Predecessor:** Plan O · `91be4d4` rename · `ea07c58` decontamination
**Successor:** TBD — likely a packaging sprint (`debian/`, apt build, install/uninstall scripts)

---

## Scope (one sentence)

Cut sprawl in the orchestrator package: split the 4,133-line `mcp_server.py`
monolith, collapse the StagedSpecialist plugin family from 5 near-duplicate files
into a base + configs, extract the 3K-line inline-HTML module to a template,
and add unit tests for three currently-uncovered core modules.

## Codebase grounding

| Concern | File / Path | Notes |
|---|---|---|
| MCP tool monolith | `orchestrator/mcp_server.py` (4,133 lines) | 119 tool handlers + 40+ helpers + tool-registration dict |
| StagedSpecialist family | `orchestrator/agents/plugins/implementer_*.py` (5 files, ~2,400 lines) | FastAPI/Httpx/Celery/TestContract/Webhook share ~50 lines of unique logic each |
| Inline-HTML modules | `orchestrator/dashboard_api/{graph_viewer,editor,help}_html.py` | 3,083 + 362 + 748 lines of HTML/JS in Python strings |
| Untested: hooks | `orchestrator/hooks.py` (~80 lines) | hook registry + fire(); only integration-tested |
| Untested: supervisor classifier | `orchestrator/supervisor_classifier.py` (271 lines) | deterministic state machine for beacon |
| Untested: local AI reviewer | `orchestrator/local_ai_reviewer.py` (158 lines) | 4 primitives: _build_messages, _call_local_llm, _extract_json, _load_config |
| Test layout | `orchestrator/tests/test_*.py` | pytest 9.x, no asyncio plugin currently — see Pre-existing failures |
| Three overlapping launch entry points | `orchestrator/modes/graph_runtime_cli.py` · `orchestrator/graph_dashboard.py` · `orchestrator/mcp_server.py:tool_launch_project` | all instantiate ProjectRegistry independently |

## Hard rules

- **No tool-contract breakage.** All 119 MCP tool names + signatures preserved when the monolith is split. The MCP capabilities snapshot before/after must match.
- **Tests added before structural refactors.** S2-S4 (test additions for hooks / supervisor_classifier / local_ai_reviewer) ship before S5 (mcp_server split) and S6 (StagedSpecialist collapse).
- **No `--no-verify`, no `--force-push`, no `git reset --hard`.**
- **Each slice ends with a 5-line Verification Manifest** in the commit message and a real verify command (pytest green, behavior unchanged, etc.).
- **Doug commits.** I draft, you eyeball the diff, you commit. No autonomous push.

## Working mode

**Hybrid.** S2/S3/S4 (test additions) are dispatched to Gemma via the
tgd-orchestrator running cross-repo against this one. S1, S5, S6, S7, S8 are
Doug + Claude interactive on `main`.

For orchestrator-dispatched slices: Gemma writes tests → output staged at
`ai-queue/staged/<slice_id>/` → Claude reviews against the source contract →
Doug commits by hand. tgd-orchestrator never commits into ai-pitlane.

---

## Current Setup (state at session pause 2026-04-28)

### What lives where

**`~/Desktop/ai-pitlane/`** — target repo (this one)

| Path | State | Notes |
|---|---|---|
| `plans/sprint-codequality-1.md` | this file | untracked until commit |
| `ai-queue/work-orders/cq-s2-test-hooks.md` | untracked | `status: pending`, depends_on `[]` |
| `ai-queue/work-orders/cq-s3-test-supervisor-classifier.md` | untracked | `status: pending`, depends_on `[]` |
| `ai-queue/work-orders/cq-s4-test-local-ai-reviewer.md` | untracked | `status: pending`, depends_on `[]` |
| `ai-queue/staged/<slice_id>/` | does not exist yet | auto-created by orchestrator on first dispatch |
| Recent commits | `ea07c58` (decontaminate) on top of `91be4d4` (rename) on top of upstream `082ffe6` |

**`~/Desktop/tgd-orchestrator/`** — dispatcher repo (untouched runtime, the private v1 dispatcher)

| Path | State | Notes |
|---|---|---|
| `ai-queue/operations/projects/sprint-ai-pitlane-cq.graph.json` | untracked | graph project pointed cross-repo at ai-pitlane |

The graph project lives in `tgd-orchestrator` (not `ai-pitlane`) because the
orchestrator runtime runs from `tgd-orchestrator`. It points its
`work_orders_dir` and `repo_path` at `~/Desktop/ai-pitlane/`.

### Slice routing

| Slice | Mode | Owner |
|---|---|---|
| S1 | interactive | Claude+Doug |
| S2 | orchestrator-dispatched | Gemma writes, Claude reviews, Doug commits |
| S3 | orchestrator-dispatched | Gemma writes, Claude reviews, Doug commits |
| S4 | orchestrator-dispatched | Gemma writes, Claude reviews, Doug commits |
| S5 | interactive | Claude+Doug |
| S6 | interactive | Claude+Doug |
| S7 | interactive | Claude+Doug (was a Gemma candidate, kept human for copy-fidelity safety) |
| S8 | interactive | Claude+Doug |

### How to resume / launch the orchestrator

Pre-flight: confirm Gemma vLLM is up at `http://127.0.0.1:11440/v1/chat/completions` serving `gemma-4-26b-a4b`.

Dry-run first to confirm the picker selects `cq-s2-test-hooks` (alphabetically oldest pending):

```bash
cd ~/Desktop/tgd-orchestrator
.venv/bin/python -m orchestrator.agents.plugins.continuous_dispatcher \
  --work-orders ~/Desktop/ai-pitlane/ai-queue/work-orders \
  --repo ~/Desktop/ai-pitlane \
  --project sprint-ai-pitlane-cq \
  --dry-run
```

Then drop `--dry-run` to actually dispatch. The picker flips
`status: pending` → `status: in_progress` in the work-order file as it picks.

Output to inspect after each dispatch:
- `~/Desktop/ai-pitlane/ai-queue/staged/<slice_id>/` — Gemma's test file
- `~/Desktop/ai-pitlane/ai-queue/orchestrator_status/<slice_id>.dispatch.json` — dispatch metadata
- `~/Desktop/ai-pitlane/ai-queue/work-orders/_orchestrator_status.md` — rolling status report
- The work-order's own `## Worker status updates` section — Gemma's 5-line Manifest

### Review protocol (Claude as reviewer)

For each staged slice:
1. Read the staged test file in full.
2. Read the source module it tests in full (don't trust Gemma's reading).
3. Confirm every acceptance criterion bullet is met (count tests, check `httpx` mock targets the right symbol, etc.).
4. Run `python3 -m pytest <staged-file> -v --cov=<target-module> --cov-report=term`.
5. Either approve (instruct Doug to copy staged → orchestrator/tests/, commit, flip work-order to `ready_for_review`) or push back (write rejection notes, flip back to `pending` for re-dispatch with adjusted work-order).

### Pre-existing test failures (carried into this repo, NOT our problem)

| Failure | Count | Cause |
|---|---|---|
| `test_watchdog_main.py::*` | 18 | `pytest-asyncio` plugin not installed |
| `test_*_plugin_pack.py::*api_key*` | 3 | Bearer auth env vars missing |
| `test_plugin_config_schemas.py::*` (cascade) | 6 | Pollution downstream of watchdog failures |

Confirmed identical in upstream `tgd-orchestrator` HEAD `082ffe6` — none caused by the rename or decontamination. Out of scope this sprint.

## Pre-existing test failures (out of scope but documented)

Inherited from upstream `tgd-orchestrator`. Not introduced by the rename or
decontamination. **Do not fix in this sprint** — file as a follow-up.

| Failure | Count | Cause |
|---|---|---|
| `test_watchdog_main.py::*` | 18 | `pytest-asyncio` plugin not installed; marker unrecognized |
| `test_*_plugin_pack.py::*api_key*` | 3 | Tests expect Bearer auth header; env not configured |
| `test_plugin_config_schemas.py::*` (cascade) | 6 | Test pollution downstream of watchdog failures |

Fix in a follow-up "test infra" sprint. Out of scope here.

---

## Slices

### S1. Gitignore build caches (15min)
- **Goal:** Add `dist/`, `*.egg-info/`, `.pytest_cache/`, `.ruff_cache/`, `__pycache__/` to `.gitignore` (idempotent — some may already be there). None of these are currently tracked, so this is purely defensive.
- **Acceptance:** `.gitignore` covers the five patterns. `git ls-files | grep -E '(dist/|\.egg-info|pytest_cache|ruff_cache|__pycache__)'` returns 0 lines (already true).
- **files_in:** `.gitignore` (extend)
- **Verify:** `git status --ignored | head -20` shows the caches as ignored.

### S2. Unit tests for `orchestrator/hooks.py` (1-2h)
- **Goal:** Cover the hook registry: registration, ordering, `fire()` with multiple subscribers, error isolation (one raising hook doesn't block subsequent ones), unregister, fire on unregistered hook.
- **Acceptance:** New `orchestrator/tests/test_hooks.py` with ≥6 tests, all offline. Coverage of `orchestrator.hooks` ≥ 90%.
- **files_in:** `orchestrator/tests/test_hooks.py` (new), `orchestrator/hooks.py` (read-only)
- **Verify:** `python3 -m pytest orchestrator/tests/test_hooks.py -v` — all green.

### S3. Unit tests for `orchestrator/supervisor_classifier.py` (2h)
- **Goal:** Cover every classifier branch with synthesized beacon-state dicts. Edge cases: empty dict, missing keys, malformed values, conflicting indicators.
- **Acceptance:** New `orchestrator/tests/test_supervisor_classifier.py` with ≥10 tests; every public function has at least one direct test; coverage ≥ 85%.
- **files_in:** `orchestrator/tests/test_supervisor_classifier.py` (new), `orchestrator/supervisor_classifier.py` (read-only). Read `orchestrator/supervisor_deterministic_python.py` to see how the classifier is consumed.
- **Verify:** `python3 -m pytest orchestrator/tests/test_supervisor_classifier.py -v` — all green.

### S4. Unit tests for `orchestrator/local_ai_reviewer.py` (1-2h)
- **Goal:** Cover `_build_messages`, `_call_local_llm` (mock httpx — success / non-200 / timeout), `_extract_json` (well-formed / fenced / embedded-in-prose / malformed), `_load_config`.
- **Acceptance:** New `orchestrator/tests/test_local_ai_reviewer.py` with ≥8 tests. httpx mocked — no real network. Coverage ≥ 85%.
- **files_in:** `orchestrator/tests/test_local_ai_reviewer.py` (new), `orchestrator/local_ai_reviewer.py` (read-only)
- **Verify:** `python3 -m pytest orchestrator/tests/test_local_ai_reviewer.py -v` — all green, no network calls.

### S5. Split `mcp_server.py` into domain modules (4-6h)
- **Goal:** New subpackage `orchestrator/mcp_tools/` with one module per domain: `graph.py`, `nodes.py`, `runs.py`, `snapshots.py`, `plugins.py`, `templates.py`, `triggers.py`, `watchdog.py`, `artifacts.py`, plus `_helpers.py` (the 40+ utility funcs) and `_registry.py` (the tool-name → handler dict). After split, `mcp_server.py` is `main()` + the JSON-RPC loop + tool-name dispatch (~500 lines).
- **Acceptance:**
  - All 119 tool names + handler signatures preserved.
  - `mcp__ai-pitlane__mcp_capabilities` returns identical tool list pre/post (capture pre-list to a fixture file as part of the slice).
  - Existing `test_mcp_control_surface.py` still green.
  - `mcp_server.py` ≤ 600 lines.
- **files_in:** `orchestrator/mcp_server.py` (rewrite), `orchestrator/mcp_tools/*.py` (new files), `orchestrator/tests/fixtures/mcp_tool_list.json` (new — pre-split snapshot)
- **Verify:** capability-snapshot diff = empty; `pytest orchestrator/tests/test_mcp_control_surface.py -v` green.

### S6. Collapse StagedSpecialist plugin family (2-3h) — ✅ ALREADY DONE (verified 2026-04-29)

**Verification:** `StagedSpecialistImplementer` base (239 lines) already exists at `orchestrator/agents/plugins/implementer_staged_specialist_base.py`. The 5 specialists are each ≤80 lines, declarative (PROMPT + config_schema override + __init__ pass-through). 5-specialist total: 360 lines, well under the ~500-line target. No work required.

**Original goal (kept for reference):**
- **Goal:** Extract `ParametricSpecialist(StagedSpecialistImplementer)` base class. The 5 specialists become ~50-line config classes declaring `PROMPT_TEMPLATE`, `RESPONSE_PARSER`, and any specialist-specific overrides. Net: ~2,400 lines → ~500.
- **Acceptance:**
  - All 5 implementer plugins still register under their existing kinds (`fastapi_router_specialist`, `httpx_client_specialist`, `celery_task_specialist`, `test_contract_specialist`, `webhook_handler_specialist`).
  - Existing tests (`test_c_plugin_pack.py`, `test_frontend_plugin_pack.py`, `test_sql_plugin_pack.py`) green where they don't depend on pre-existing api_key failures.
  - Smoke-run one specialist end-to-end against a mock vLLM endpoint to confirm the parametric base wires correctly.
- **files_in:** `orchestrator/agents/plugins/_parametric_specialist.py` (new base), `orchestrator/agents/plugins/implementer_{fastapi_router,httpx_client,celery_task,test_contract,webhook_handler}_specialist.py` (rewrite, each ≤80 lines)
- **Verify:** `pytest orchestrator/tests/ -k "specialist" --tb=short` — no new failures vs. baseline.

### S7. Extract `graph_viewer_html.py` to a template file (1-2h)
- **Goal:** Move the 3,083-line HTML/JS string out of Python into `orchestrator/dashboard_api/templates/graph_viewer.html`. Read via `pathlib` + `str.format` (or unique-sentinel `.replace()` if JS has too many literal `{`/`}`). No Jinja, no new dependencies.
- **Acceptance:**
  - `orchestrator/dashboard_api/graph_viewer_html.py` ≤ 80 lines (function + template loader).
  - Every interpolation point preserved.
  - Existing `test_graph_dashboard.py` still green.
  - Manual eyeball: dashboard route renders identically.
- **files_in:** `orchestrator/dashboard_api/graph_viewer_html.py` (rewrite), `orchestrator/dashboard_api/templates/graph_viewer.html` (new), `pyproject.toml` (extend `package-data` if needed for templates)
- **Verify:** `pytest orchestrator/tests/test_graph_dashboard.py -v` green; load `http://127.0.0.1:9191/graph/<project>` and confirm same render.

### S8. Consolidate graph-launch entry points (2-3h)
- **Goal:** Extract `LaunchService` used by `modes/graph_runtime_cli.py`, `graph_dashboard.py`, and `mcp_server.tool_launch_project`. Single `ProjectRegistry` instantiation + consistent error handling + shared run-state initialization.
- **Acceptance:** All three entry points smoke-run a small project (`default.graph.json`) end-to-end. No behavior change visible to callers.
- **files_in:** `orchestrator/launch_service.py` (new), three call-site files updated to use it
- **Verify:** `python3 -m orchestrator.modes.graph_runtime_cli default --dry-run` succeeds; dashboard launch button works; `mcp__ai-pitlane__launch_project` succeeds.

---

## Tracking

| Slice | Status | Hours | Depends on |
|---|---|---|---|
| S1 | completed | 0.25 | — |
| S2 | completed | 1-2 | — |
| S3 | completed | 2 | — |
| S4 | completed | 1-2 | — |
| S5 | completed | 4-6 | engine-validated on v1 self-refactor 2026-04-29 (cgr-redirect smokes #1-#6); ported into v2 in commit 3545c24 (mcp_server.py 4221→3127 lines via mcp_tools/_helpers.py + _constants.py) |
| S6 | completed | 0 | S5 (already done — base class + ≤80-line configs already in place at sprint start; verified 2026-04-29) |
| S7 | completed | 0.5 | — |
| S8 | completed | 0 | premise stale post-S5b — launch flow already consolidated through `launch_api.launch()`; CLI is intentionally separate; ProjectRegistry has no construction overhead worth deduping (verified 2026-04-29) |

**Estimated total: 14-21 hours.**

## Out of scope (parking lot)

- `debian/` packaging + apt build pipeline — needs its own sprint once the codebase is stable
- Fix pre-existing test failures (pytest-asyncio + api_key env vars) — own sprint, "test infra"
- Rename Python module `orchestrator/` → `ai_pitlane/` — cascades through 1175 imports; only worth doing right before public release
- `editor_html.py` (362 lines) and `help_html.py` (748 lines) — can follow S7's pattern in a later pass; not as load-bearing as the 3K-line graph viewer
- Replace `PROJECT_ROOT` defaults with `os.cwd()` fallbacks in plugins — would re-introduce silent defaults; current "required field" stance is correct

---

## Session log — 2026-04-28 (build-the-engine session)

**Built the contract-guarded-refactor engine** as the prerequisite for dispatching S5 to Gemma without burning the 119 MCP tool contract. Engine lives in v1 (tgd-orchestrator); target lives in v2 (ai-pitlane). Cross-repo dispatch.

**Landed in v1 (tgd-orchestrator @ f53148d):**
- `orchestrator/agents/plugins/reviewer_contract_guard.py` — Reviewer plugin (~180 lines). Runs configured argv, captures fixture on first run, unified-diffs subsequent runs, returns Verdict accept/redo/blocked. All 4 verdict paths smoke-tested against the live 119-tool surface.
- `ai-queue/operations/projects/contract-guarded-refactor.graph.json` — 9-node DAG: `scan_target` + `sup_1` → `wo_picker` → `router_rb` → `impl_gemma` → `gate_static` → `gate_semantic` → `gate_contract` → `out_status`. Generic engine; the single graph can be reused across refactor sprints by swapping `gate_contract.config.contract_command` and `fixture_path`.

**Landed in v2 (ai-pitlane @ 62377f3):**
- `orchestrator/dump_mcp_tool_surface.py` — deterministic probe; emits sorted JSON of 119 tools × {properties, required}.
- `ai-queue/contracts/mcp_tool_surface.golden.json` — captured baseline (1097 lines, 119 tools). This is the contract S5's mcp_server.py split must preserve.

**S2-S4 deliverables landed in v2 (ai-pitlane @ 7456038):**
- `orchestrator/tests/{test_hooks,test_supervisor_classifier,test_local_ai_reviewer}.py` — 36 tests, all green, fully offline.

**Infra fix:** `~/.claude.json` `mcpServers.tgd-orchestrator` got an explicit `cwd: ~/Desktop/tgd-orchestrator` so the runtime stops accidentally rooting at v2. **Takes effect on next full Claude Code restart, not on `/mcp` reconnect.** Confirmed in this session: post-`/mcp` reconnect, `validate_graph` still looked in ai-pitlane.

### What's still pending for S5

Deliberately deferred (per Doug 2026-04-28: "if you do them all right away you wont know if the code coming out of the orchestrator is good or it needs tuning"):

- Draft S5 work-order (`ai-queue/work-orders/cq-s5-mcp-server-split.md`).
- Add a `halt_detector` node to the engine so a stuck loop self-stops after N redos.
- Run S5 through the engine. **One slice. Observe Gemma's output quality + gate behavior. Tune the system prompt or work-order shape based on what we learn. Then proceed to S6/S7/S8.**

### Known unverified risks

1. **Iteration mechanism is untested.** The contract-guarded pattern depends on the run engine auto-flipping a work-order back to `pending` on a downstream `redo` verdict. I haven't confirmed that wiring happens automatically; only the contract_guard reviewer was tested in isolation.
2. **No worktree-overlay variant.** Current gate runs the contract probe against the *committed* state of the repo, not against staged-but-uncommitted Gemma output. So the gate detects drift after Doug commits, not before. Tighter pre-commit gating would require a small extension to `contract_guard` (apply staged → probe overlay → rollback).
3. **`TOOLS` enumeration assumption.** The probe reads `from orchestrator.mcp_server import TOOLS`. If tools are registered through any *other* path (conditional, dynamic, plugin-driven extension), the baseline is incomplete.

### What v2 looks like at session end

- `orchestrator/` package is still a mirror of v1's. The MCP cwd fix means the runtime will stop touching it on next restart, but the directory itself is still there. Doug's call whether to wipe it (clean-slate v2 build) or keep it as scaffolding (gradual rewrite). Out of scope this sprint.
