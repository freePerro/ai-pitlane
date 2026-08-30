# Sprint CQ-2 — Autonomous Dispatch Loop

**Status:** PROPOSED (awaiting Doug approval)
**Date:** 2026-04-29
**Repo:** `ai-pitlane` (this repo, v2)
**Predecessor:** CQ-1 (8/8 closed · `ccb62bb`) · v2 audit (`e72c1e3` · `d712210`)
**Successor:** TBD — likely CQ-3 foreign-codebase validation (proves the thesis on something not-self)

---

## Scope (one sentence)

Make a single slice run end-to-end unattended: drop a work-order, walk away,
return to either a green commit or a labeled halt — without Doug pacing each
step.

## Why this sprint

Every Move-pattern smoke in the predecessor work was Doug-driven. The engine
*works*; the *clock* that drives it is still a human. This is the gap between
"validated engine" and "finished orchestrator." Until the loop self-paces, the
north star (small-context-window LLM working on a project too large to fit) is
unproven — because Doug's context is the bottleneck, not the LLM's.

## Decision required up front — engine port question

CQ-2A as originally scoped assumed v1's full cgr-redirect engine was in v2.
**It isn't.** v1 was powered off and only `mcp_server.py`'s Move-pattern
deliverables were ported (`3545c24`). Missing in v2:

- `reviewer_diff_consensus`, `reviewer_contract_guard`
- `primitive_apply_redirect`, `primitive_apply_manifest`
- `primitive_prompt_compose`, `primitive_response_validator`
- `scanner_smart_grep`, `primitive_inject_context`, `primitive_imports_inferrer`
- `primitive_error_summary`
- `cgr-redirect.graph.json` and the `redirect_only` protocol surface

Two paths:

**Path A — Port engine first, then loop.** Bring v1's engine plugins into v2
(estimate +1 sprint, ~15-20h) before CQ-2A's loop work. Reproducible cgr-style
refactors return; autonomous loop runs the *real* pipeline.

**Path B — Build loop on v2's leaner set.** Use what v2 has (`gemma_staging`,
`static_checks`, `master_aggregator`, `work_order_finalizer`). Autonomous
loop demos the *general pattern* without consensus or contract-guard. Cheaper
sprint (~10-14h) but the unattended pipeline is shallower.

**Recommended: Path A.** The port unblocks both the autonomous loop AND
foreign-codebase validation (CQ-3). Without it, CQ-2A delivers a demo that
won't generalize. The slices below assume Path A and include the port as S0.

If you pick Path B, drop S0 + S2 and rescope S5 to whatever pipeline v2 has.

---

## Codebase grounding (post-CQ-1)

| Concern | File / Path | State |
|---|---|---|
| v2 plugin inventory | `orchestrator/agents/plugins/` | ~30 plugins; engine ports needed (see above) |
| v1 archive | `tgd-orchestrator` (powered off) | Source for ports; read-only reference |
| Worker-auto skill | `~/.claude/skills/worker-auto/` (external) | Self-described "future-shaped"; promotion to working = S3 |
| Watchdog | `orchestrator/watchdog/__main__.py` | OrchestratorWatchdog; PO-7b; tests now green (CQ-1 cleanup) |
| Beacon / state | `ai-queue/orchestrator_status/` (untracked) | Already in use; halt_classifier reads from here |
| HaltSignal protocol | `orchestrator/agents/protocols.py:238` | Defined but no classifier produces it yet |
| Run state | `state.json` per run | Post-mortem only; live probe = S4 |

## Hard rules

- **No tool-contract breakage.** Same as CQ-1 — 119 MCP tool names + signatures preserved.
- **Manifest discipline.** Each commit ends with the 4-section Verification Manifest. Hook-enforced.
- **Observe one slice before scaling.** Per Doug's standing rule: dispatch one autonomous run, observe, tune. Do not queue multiple unattended dispatches in this sprint.
- **Fail loud.** Autonomous halts surface visibly (notification, status flip, beacon entry) — never silent.
- **No `--no-verify`, no `--force-push`, no destructive git in autonomous mode.** Worker-auto commits to its own worktree branch only; merge is always Doug-driven.
- **Doug commits.** I draft, Doug eyeballs, Doug commits. Same as CQ-1.

## Working mode

**Interactive on `main`** for slices S0-S4. The autonomous demo (S5) is the
*subject* of the sprint, not the *mode* — we're building the loop, not yet
running unattended sprints inside it.

---

## Slices

### S0. Engine port from v1 → v2 (10-14h)

- **Goal:** Bring v1's cgr-redirect engine plugins into v2's plugin pack. Each plugin gets a fresh import-and-test pass, not a blind copy.
- **Plugins to port (~10):**
  - `reviewer_diff_consensus` — byte-diff two implementer outputs, vote
  - `reviewer_contract_guard` — overlay staged onto scratch, run probe, diff golden
  - `primitive_apply_redirect` — materialize redirect_only protocol output
  - `primitive_apply_manifest` — materialize Shape-A manifest output
  - `primitive_prompt_compose` — merge static body + dynamic context window
  - `primitive_response_validator` — bounded-retry validation of LLM emit shape
  - `scanner_smart_grep` — semantic find on small inputs (5060)
  - `primitive_inject_context` — splice FindingsReport into a WO
  - `primitive_imports_inferrer` — AST-walk + emit canonical import block
  - `primitive_error_summary` — cascade detection / root-cause aggregation
- **Acceptance:** every ported plugin imports clean; has at least 1 unit test (read v1's, port semantics); registers under its v1 (role, kind); appears in `_REGISTRY` after fresh `_reset_registry_for_tests()`.
- **Verify:** `pytest orchestrator/tests/ -k "consensus or contract_guard or apply_ or prompt_compose or response_validator or smart_grep or inject_context or imports_inferrer or error_summary"` — all green.
- **Out of scope:** porting the cgr-redirect graph JSON (S5 will exercise the engine; the graph follows in CQ-3).

### S1. gate_consensus `redo` short-circuit fix (1-2h)

- **Goal:** When `diff_consensus` (ported in S0) emits verdict `redo`, the run engine MUST short-circuit: no downstream gate runs, no finalizer runs, the work-order flips back to `pending`. Smoke #6 on v1 surfaced 5060's bad implementation landing despite consensus saying redo — the verdict was advisory, not load-bearing.
- **Acceptance:** new test `test_consensus_redo_short_circuits` — synthesize a graph with `diff_consensus → contract_guard → finalizer`; force diff_consensus to emit `redo`; assert finalizer never executes AND the WO file's `status:` is `pending`.
- **Files in:** `orchestrator/modes/graph_runtime.py` (touchpoint where gate verdicts are aggregated), `orchestrator/agents/plugins/reviewer_diff_consensus.py` (S0 port), new test file.
- **Verify:** the new test green AND the original cgr-redirect smoke #6 input fixture replays without 5060's output landing.

### S2. halt_classifier (4-6h)

- **Goal:** New plugin under role `halt_detector` (kind `classifier`) that reads beacon + recent gate verdicts + run state and emits a `HaltSignal` with structured `{category, severity, retryable}`. Categories from circuit-board sketch: `contract_drift`, `redo_loop`, `missing_env`, `import_error`, `container_drift`, `budget_exceeded`, `unknown`.
- **Acceptance:** unit tests for each category branch (~7 tests); HaltSignal serializable; classifier integrates with the existing supervisor_classifier without conflict.
- **Files in:** `orchestrator/agents/plugins/halt_classifier.py` (new), `orchestrator/tests/test_halt_classifier.py` (new).
- **Verify:** `pytest orchestrator/tests/test_halt_classifier.py -v` — all green; `validate_plugin halt_classifier` passes.

### S3. worker-auto promotion (3-5h)

- **Goal:** Promote the `worker-auto` skill (currently described as "future-shaped — for watcher-driven autonomous dispatch") into a real, working dispatcher. Watcher drops a WO file into `ai-queue/work-orders/` → worker-auto picks it → executes one slice in isolated worktree → on success commits to `worker/<plan-slug>` → on halt classifies via S2 + writes a structured halt summary → notifies (terminal bell, notification, status flip — pick one).
- **Acceptance:**
  - Drop a WO file matching the watch pattern; worker-auto fires within 5s.
  - Run completes and lands a commit, OR halts with a HaltSignal written to `ai-queue/orchestrator_status/`.
  - Worker-auto never touches `main` directly. Always via a `worker/<slug>` branch.
  - Notification fires on completion (success or halt).
- **Files in:** `~/.claude/skills/worker-auto/` (skill body), `orchestrator/agents/plugins/continuous_dispatcher.py` (existing — wire to skill if needed).
- **Verify:** end-to-end smoke against a no-op slice ("touch a tracked file with a comment, commit, done"). Inspection of `worker/` branch + halt path with a deliberately-broken WO.

### S4. live probe / oscilloscope (4-6h)

- **Goal:** Per-node output stream you can `tail -f` while the run is in flight. Without this, debugging an unattended halt means archaeology in `state.json`. Implementation: each node writes append-only to `ai-queue/operations/mode_runs/<run-id>/probes/<node-id>.jsonl`; new MCP tool `tail_probe(run_id, node_id, follow=True)` streams it.
- **Acceptance:**
  - Every node in `graph_runtime.py` emits at least one probe entry per execution (start, end, key state changes).
  - `tail_probe` MCP tool surfaces in `mcp_capabilities`; signature matches existing artifact tools.
  - Manual smoke: run a graph, tail a node's probe, see entries arrive in real time.
- **Files in:** `orchestrator/modes/graph_runtime.py` (probe emit), `orchestrator/mcp_tools/runs.py` or `artifacts.py` (new tool), `orchestrator/tests/test_probe_stream.py` (new).
- **Verify:** new tool appears in capabilities snapshot; probe file format documented; tail demo works.

### S5. Autonomous smoke — the sprint's subject test (2-3h)

- **Goal:** Pick one small real WO. Drop it into the watch directory. Walk away for ≥10 min. Return: either a `worker/<slug>` branch with a green commit, OR a halted run with a HaltSignal classifying the failure. No human intervention between drop and return.
- **Acceptance:**
  - The dispatch fired without a human nudge.
  - Final state is unambiguous: success with verifiable commit + manifest, OR halt with category from S2's enum.
  - Probe stream from S4 captured the run's progression (forensic-readable).
  - Doug's verdict on the result: did the loop produce something he'd accept? (This is the sprint's load-bearing question — answer recorded in the slice's commit message.)
- **Verify:** the artifact above. If success: `git show worker/<slug>` shows a commit with a Manifest that matches the WO. If halt: the halt summary is parseable and points at a real cause.

---

## Tracking

| Slice | Status | Hours | Depends on |
|---|---|---|---|
| S0 | pending | 10-14 | — |
| S1 | pending | 1-2 | S0 (consensus plugin must exist to short-circuit) |
| S2 | pending | 4-6 | — (independent of engine port) |
| S3 | pending | 3-5 | S2 (worker-auto uses HaltSignal on halt path) |
| S4 | pending | 4-6 | — (independent; lands alongside S3) |
| S5 | pending | 2-3 | S0, S1, S2, S3 (S4 optional but recommended for forensic value) |

**Estimated total: 24-36 hours** (dominant is S0; if Path B chosen, drop to ~10-14h.)

## Out of scope (parking lot for CQ-3+)

- **Foreign codebase validation** — proves the thesis on something not-self. Sprint after this one.
- **Edit-DSL implementer + patch-apply + smart_concat finalizer** — closes the chunked-output loop generically. Not load-bearing until a fan-out > 3-chunk workload hits.
- **format_validate_gate** — early shape check before consensus. Cheap; defer until a smoke surfaces a frontmatter bug.
- **codebase_index** — smart_grep accelerator. Premature without measured smart_grep latency pain.
- **slice_cache + feedback loops** — outcome-history-driven routing. Premature; routing is rule-based and fine.
- **Auto-population of failure_pattern_db** — currently static; auto-population requires gate verdicts feeding a writer. Wait for HaltSignal volume.

## Open architectural questions (surface in S0/S5, don't solve in this sprint)

1. **Where does the consensus short-circuit live?** S1's plan: in `graph_runtime.py` as a verdict-aware aggregator. Alternative: in `master_aggregator` reviewer. The first is engine-level (correct semantics for ALL runs); the second is graph-author-controlled (more flexible). Decide during S1 implementation.
2. **HaltSignal vs SupervisorClassification overlap?** Both classify run state. Don't duplicate — figure out the boundary in S2.
3. **Worker-auto branch hygiene.** Long-running autonomous use will accumulate `worker/<slug>` branches. Cleanup policy needed eventually; out of scope this sprint but flag if it bites in S5.
