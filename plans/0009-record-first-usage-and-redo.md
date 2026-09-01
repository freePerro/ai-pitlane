# 0009 — Record first: usage on every node, and what a `redo` verdict does

**Status: BUILT** (2026-09-01). Both halves shipped in one change on `design-surface`;
this doc is the written record. Numbered 0009 because 0007 reserved 0008 for the
context-cliff measurement, which is now the first consumer of the records built here.

Grounded against the tree at the time of writing (tests: 1,820 passing). Where this doc
and the code disagree, the code wins.

## Why

Doug, 2026-08-31: *"do some research and find out what we could do for measurement and
feedback nodes."* The research proposed a score store, a Dagster-style `checks`
attachment, and an LLM-as-judge node. Doug: *"can you adversarially audit that."* The
audit found the foundational lie: the proposal planned to *measure* a redo loop that did
not exist — `work_order_finalizer._decide_status` mapped `redo` to `ready_for_review`
(the same status as `accept`), the picker took `pending` only, and the redo halt detector
grepped a marker nothing wrote. Doug: *"correct you need to record to have something to
measure. what are your exact suggestions?"* — then *"build and verify all 6"*.

Then, 2026-09-01: *"Do some research and make a suggestion on the redo verdict. Also
there should be tracking on how many time a redo has happened."* — *"default 1"*.

## What already existed (did not rebuild)

- **Verdict vocabulary** `accept | redo | blocked` on 15 reviewers (`protocols.Verdict`);
  `redo_scope` written by 8 of them and, until this change, read by none.
- **Bounded loops that work:** `response_validator` (`max_retries`, re-asks the model to
  reformat the audit tape — not a re-dispatch), `decision_gate` (`max_rounds`, counted
  by `decision_block.count_status_flips`, the one working round counter).
- **Cross-run memory:** `node_sessions/*.json` (agent nodes, 25 entries), two daily
  SQLite spend ledgers. **No per-run record of tokens, model or cost** except what a
  plugin volunteered inside `output_data`; `NodeOutput` persisted `duration_seconds`
  only; `latency_ms` was computed and stored by no enforcer.
- **Measurement outside the repo:** `~/llm-stack/bin/modeltest.py --freeze` (plan 0007)
  — frozen expectations with tolerances, the real regression engine, reached through
  `python_script` nodes that returned truncated stdout.
- **In-house prior art, deleted:** v1 `work_report.py` (removed in `e658a7d`) had
  `redo_ratio`, a convergence warning at 5 unaccepted attempts, accept latency, a redo
  cap. Commit `5965d84`: *"redo counting now accurate — 5.6% → 73.7%"*.
- **The standing policy** (help site, `stall_check`): re-queuing a work-order is a
  human's call because it re-spends money — written for crashed runs.

## Prior art

Two surveys, 2026-08-31 and 2026-09-01. What recurred:

- **A score is a record on the run/node**, `name + value|label + explanation + source`
  — Langfuse scores, LangSmith feedback, MLflow `Feedback`, W&B Weave scorers; OTel
  spells it `gen_ai.evaluation.result`, and standardises `gen_ai.usage.input_tokens` /
  `output_tokens` and duration histograms — **but has no cost attribute**
  ([spans](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/gen-ai/gen-ai-spans.md),
  [metrics](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/gen-ai/gen-ai-metrics.md)).
- **Assertions attach to the thing measured; they are not nodes** — promptfoo `assert`,
  CrewAI `guardrails`, Dagster [`@asset_check`](https://docs.dagster.io/guides/test/asset-checks)
  (`severity` WARN|ERROR, `blocking` opt-in). Only n8n and ComfyUI put a measurement node
  on the canvas, and both make it a sink.
- **Rework is a state, never terminal** — Airflow `up_for_retry`, Prefect `AwaitingRetry`,
  Gerrit "new patch set", Phabricator `Needs Revision`.
- **The attempt count lives on the unit, bumped on the backward transition** — Airflow
  [`try_number`/`max_tries`](https://airflow.apache.org/docs/apache-airflow/stable/core-concepts/tasks.html),
  Prefect `run_count`, Gerrit patch-set number, Jira `Reopen Count` via automation.
- **Two bounds, not one:** attempts (aider `max_reflections=3`, CrewAI
  `guardrail_max_retries=3`, Celery 3, Self-Refine ≤4) and dollars/time (SWE-agent
  `per_instance_cost_limit=3.0`, OpenHands `max_budget_per_run`, Claude Code
  `--max-budget-usd`).
- **Retryable vs non-retryable is declared by the failure**
  ([Temporal](https://docs.temporal.io/encyclopedia/retry-policies) `non_retryable`,
  Dagster `Failure(allow_retries=False)`) — `blocked` is that class.
- **Repetition is its own stop signal** — OpenHands
  [stuck detector](https://docs.openhands.dev/sdk/guides/agent-stuck-detector), Reflexion
  "same action and same response for more than 3 cycles".
- **At the limit, hand to a human**; nobody auto-escalates to another model.
- **Critique is the next input, kept short** — aider makes lint output the next message;
  Reflexion keeps 1–3 reflections.
- **Healthy baseline is 0–1 rounds** — Google's review study: >80 % of changes need ≤1
  iteration ([Sadowski et al. 2018](https://sback.it/publications/icse2018seip.pdf)).

**Does a second round pay?** [Olausson et al.](https://arxiv.org/abs/2306.09896): at equal
token budget, GPT-4 on APPS with 10 repair rounds on one draft scored **0.97×** of fresh
samples; feedback quality was the bottleneck (human feedback lifted repair success
33 % → 53 %). [Huang et al.](https://arxiv.org/abs/2310.01798): without an external signal,
self-correction made GPT-4 *worse* (GSM8K 95.5 → 91.5 → 89.0). One reviewer-driven round
with a concrete reason is the only regime with evidence behind it. Hence **default 1**.

## What was built

### Part 1 — record what is already measured (state.json schema 2)

- `NodeOutput.usage` — `{model, provider, input_tokens, output_tokens, finish_reason,
  cost_usd, source}` (`source ∈ server | cli | estimate | aggregate`), extracted by
  `graph_runtime._extract_usage` from a `usage` dataclass field (`Verdict`,
  `ImplementerResult`, `FindingsReport`), a dict `usage` / `result.usage` (so a
  `python_script` node can record), or an agent `session`. `None` when nothing was
  metered — never a guess. Foreach batches aggregate (`items` / `items_total`).
- Run header: `graph_sha256` (canonical graph JSON) and `defaults`, so a regression and
  an edit are distinguishable. `GRAPH_RUN_STATE_SCHEMA_VERSION = 2`; additive.
- `local_llm.chat` returns the server's `usage` (probed: llama-swap/vLLM send it) with
  `estimated_input_tokens` beside `input_tokens` — every call now grades the
  3.5-bytes/token estimator plan 0006 measured once. Four local plugins carry it.
- `cli_review`'s cost is a field (it was an attribute, dropped by `asdict` — no state.json
  ever had it). MCP `run_cost` reads `usage` → `session.run_cost_usd` → legacy scan (it
  reported $0.00 on a $3.21 run). `/api/runs/<id>/nodes` exposes `usage`; `compare_runs`
  exposes `usage_delta` — and a `TypeError` that had broken `compare_runs` and
  `run_diff_summary` since 2026-08-28 was found by the new test and fixed.
- The three `llm-stack-*` graphs return the `modeltest` record / parsed bench metrics
  instead of truncated stdout.

First live record (scratch run, `ornith-1.5-35b-nomtp`): `input_tokens 19, output 2,
source server, window_source unknown` — the alias had no profile, so budgeting was off
on that lane; and the estimator said 13 for 19. The record surfaced both on day one.

### Part 2 — the `redo` verdict (`orchestrator/redo_policy.py`, one implementation)

| verdict | effect on the work-order |
|---|---|
| `redo`, first | `status: pending`; `redo_count += 1`; reason + `redo_scope` under `## Reviewer feedback` at the **top of the body**, tagged with reviewer and judged commit |
| `redo`, at a bound | `status: blocked` for a human; the audit line names the bound: `max_redos` (default **1**; 0 = manual), `same_reason` (fingerprint of the normalised reason), `spend` (`max_redo_spend_usd` over `spent_usd`, off by default) |
| `blocked` | `status: blocked`; never re-queued |
| `accept` | counters only; landing stays the finalizer's |

Counters on the order's frontmatter, bumped on the transition: `attempts` (picker, every
pick — a crash loop shows as attempts without redos), `redo_count`, `spent_usd`,
`last_verdict`, `last_verdict_sha`, `last_redo_fingerprint`.

- `primitive.work_order_redo` — reads `audit_gate`'s `verdicts`/`reasons` or any direct
  `Verdict`; strictest wins; a required-but-missing reviewer is blocked. Wired into
  `gdx-dispatch` (`pick → redo` required; `audit_gate`, `audit_claude`, `audit_codex`,
  `impl → redo`; `redo → report`); `impl.instructions` names `## Reviewer feedback` the
  way it names `## Decisions`.
- `halt_detector_consecutive_redo` reads `redo_count` on live orders (it grepped
  `**The Delta:**`, which nothing wrote, in a section it never reached, on a status a redo
  never produced).
- `/api/work-orders` exposes the counters plus `summary` (`redo_rate`, `stuck_in_progress`,
  `convergence_warnings` ≥ 5 attempts without accept — v1's threshold). Queue card pills.
- `work_order_finalizer` accepts the shipped picker payload (`branch` optional — it never
  emitted one, so no graph could use the node) and defers `redo` to the same policy.

A re-queued order still waits for `drain` or Launch. Nothing dispatches; nothing runs
unattended. **The money consequence, chosen:** the next human `drain`/Launch dispatches
the re-queued order — one more paid implementer run and one more paid review — without
the human having read the reviewer's reason first. `max_redos: 0` makes every redo a
human's click instead.

**The node stands down when the implementer did not succeed.** The pre-commit audit
found that with `impl` at `success: False` the reviewers (required edge from `impl`)
never run, `audit_gate` fail-closes with `missing`, and the node would have written
`blocked` over `decision_gate`'s `needs_decision`, erasing the questions. No reviewer
judged the work, so there is no verdict; `decision_gate`/`halt` own the order. A
runtime-level test with the gdx edge shape pins it.

## Evidence

- 1,820 tests; `ruff` clean in `dashboard_api/` and `modes/`; repo-wide at the 25 baseline.
- Fifteen named mutations, each red then green: redo → accepted (13 failures), dropped
  `max_redos`, dropped same-reason, no `redo_count` bump, detector blind, picker not
  counting, API without summary, finalizer ignoring the policy; runtime not copying
  usage, not hashing the graph, `run_cost` forgetting sessions, cli_review not
  recording cost, local_llm ignoring `usage`, API dropping `usage`, finalizer dropping
  the reason.
- Live: a real `GraphRuntime` run against the loaded local model produced a schema-2
  record; the dashboard (restarted) serves `usage: null` on schema-1 runs, 200 on
  `compare`, and `stuck_in_progress: 2` for the real gdx queue (`wo-001`, `wo-002`,
  stranded since 2026-08-27 — the case this exists to stop).
- Dry run on a copy of `wo-001` with a synthetic redo: first pass → `pending`, feedback
  under the title; second pass, same reason → `blocked`, *"redo 2 would exceed
  max_redos 1 … a human decides whether to re-queue"*.

## Decided, and left open

- **Default `max_redos: 1`** — Doug, 2026-09-01.
- **The dollar bound reads `spent_usd` on the order**, not a per-run `run_cost` query.
- **Rejected:** a per-node `checks` attachment routed through `_final_status` — it fails
  the run only *after* the paid downstream node ran; blocking must be a node on a
  `required` edge, which is what `audit_gate` is. A score store and an LLM judge are
  deferred until the records built here show what question is actually asked.
- **Known, from the audit:** the judged commit lives only on the clone's local `main`
  when the push was refused, and the next run's `sync` resets the clone to `origin/main` —
  so the feedback names a commit the next attempt cannot `git show`. The text says so and
  treats a redo as a fresh attempt (which the evidence prefers); recording the ref, or
  keeping it through `sync`, is a separate change. Also: gdx's `path_modified` trigger
  watches the very directory the redo node writes — harmless while no `.path` unit is
  installed; the day one is, a redo re-triggers its own graph.
- **Open, Doug's:** re-queuing the two orders stranded at `in_progress` since 2026-08-27
  (crash class — no verdict was ever written); whether `redo_scope` should be required of
  a reviewer that returns `redo`; the MCP work-order lint's status list disagrees with the
  picker's `_DONE_STATUSES`; `halt_detector_consecutive_redo`'s default threshold (3)
  cannot be reached under `max_redos` 1 — it matters only for graphs that raise the cap.
