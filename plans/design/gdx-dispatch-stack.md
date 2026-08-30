# gdx-dispatch — stack, tiers, and the loop that works on it

_Drawn 2026-08-26 against gdx_dispatch commit `9a9408d`. Docs state; code proves — re-check the repo before trusting this._

_Corrected 2026-08-28 against the committed `gdx-dispatch.graph.json` after an adversarial read found seven claims the graph contradicted: the auditor is `reviewer/cli_review` (two nodes), not a local vLLM; the gate node is `audit_gate` and is lane-aware; `tripwire` is the sixth required edge into `push`; the budget is armed (16 dispatches/day, $90/day), not zero; there is no 60s reconcile; and the first real run went Claude *blocked* / Codex *accept*._

Two drawings. The first is the **target**: what gdx_dispatch is made of, so a
work-order can name the tier it touches. The second is the **loop**: the
`gdx-dispatch` project graph that does work in it, and where the loop
deliberately stops.

## The target: gdx_dispatch's tiers

```mermaid
flowchart TD
  subgraph SURFACE["Surfaces — what a person touches"]
    SPA["Vue 3 + PrimeVue SPA<br/>gdx_dispatch/frontend"]
    MOBILE["/mobile console<br/>techs, on a phone"]
    PUBLIC["token-link pages<br/>estimates · invoices · portal"]
  end

  subgraph HTTP["HTTP tier"]
    ROUTERS["routers/<br/>FastAPI, ~1400 routes"]
  end

  subgraph DOMAIN["Domain tier"]
    SERVICES["services/"]
    CORE["core/<br/>auth · audit · payments"]
    TASKS["tasks/<br/>Celery background jobs"]
  end

  subgraph DATA["Data tier"]
    MODELS["models/ — SQLAlchemy"]
    MIGR["migrations/ — Alembic<br/>must run on SQLite AND Postgres"]
    DB[("single-tenant DB<br/>one tenant per database, forever")]
  end

  subgraph PLUG["Plugin tier"]
    PAPI["plugin_api/"]
    PHOST["plugin_host/<br/>no network egress in prod"]
    PRIV["proprietary pricing plugins<br/>git-ignored — NEVER commit"]
  end

  SPA --> ROUTERS
  MOBILE --> ROUTERS
  PUBLIC --> ROUTERS
  ROUTERS --> SERVICES
  ROUTERS --> CORE
  SERVICES --> MODELS
  CORE --> MODELS
  TASKS --> SERVICES
  MODELS --> DB
  MIGR --> DB
  ROUTERS --> PAPI
  PAPI --> PHOST
  PHOST -.-> PRIV
```

Load-bearing rules per tier, from `CLAUDE.md` and
`ARCHITECTURAL_INVARIANTS.md` (read those, not this, before touching code):

- **Every mutation** calls `log_audit_event()` (invariant #1). Soft-delete
  only, on tables carrying `deleted_at` (#2). Money mutations record the
  acting user.
- **Migrations** run on both SQLite and Postgres; literal `%` escaped as `%%`.
- **Plugins**: `type: list` screens return a bare JSON array; manifest
  handling warns-and-strips, never raises.
- **Domain**: no customer sales tax (MN construction contract), billed labor
  from attested hours only, no new QuickBooks syncs.
- The checked-in `openapi.json` is stale — read the routers.

## The loop: project `gdx-dispatch`

The testbed shape, pointed at gdx_dispatch, with the merge step deliberately
absent.

```mermaid
flowchart LR
  subgraph INTAKE["Intake"]
    SUP[sup<br/>supervisor] --> SYNC[sync<br/>reset the CLONE<br/>to origin/main] --> PICK[pick<br/>work_order_picker<br/>queue lives in the primary] --> HW[have_work<br/>empty queue = free stop] --> RT{{route<br/>slice_type}} --> LP[lane_prep<br/>writes the lane's rules]
  end
  subgraph WORK["Work"]
    IMPL[impl<br/>claude_cli<br/>one commit, never push]
  end
  subgraph GATE["Gate — all six required into push"]
    IMG[image<br/>docker-app:pitlane built<br/>from the clone when deps change]
    CHK[checks<br/>lane-targeted tests<br/>in that image]
    GRD[guards<br/>11 deterministic invariants]
    SEC[security<br/>diff-scoped bandit]
    AC[audit_claude<br/>fresh-context read-only review]
    AX[audit_codex<br/>same review, other vendor]
    AG[audit_gate<br/>lane-aware: both for backend · migration,<br/>Claude alone elsewhere]
    TW[tripwire<br/>primary HEAD unmoved —<br/>the clone was the only place written]
  end
  subgraph LAND["Landing"]
    PUSH[push<br/>git_push wo/slice_id]
    PR[pr<br/>github_pr — DRAFT]
    PD[pr_describe<br/>title + body a reviewer can use]
    FIN[finalize<br/>order → ready_for_review]
  end
  subgraph TEL["Telemetry"]
    HALT[halt<br/>classifier]
    DG[decision_gate<br/>asks the human<br/>parks the order]
    REP[report<br/>file_output]
    RI[report_issue<br/>comment on the issue]
  end
  LP --> IMPL
  SYNC --> TW
  RT -->|backend · migration only| AX
  IMPL --> IMG --> CHK
  IMPL --> SEC
  IMPL --> AC
  IMPL --> AX
  AC --> AG
  AX --> AG
  IMPL --> GRD
  CHK -->|green, required| PUSH
  AG -->|accept, required| PUSH
  SEC -->|clean, required| PUSH
  GRD -->|clean, required| PUSH
  TW -->|unmoved, required| PUSH
  PUSH --> PR --> RI
  PR --> PD
  PR --> FIN
  IMPL -.->|stopped with a decision block| DG
  DG --> HALT
  DG --> RI
  CHK --> HALT --> REP
  AG --> HALT
  SEC --> HALT
  GRD --> HALT
  AG --> REP
  SEC --> REP
  GRD --> REP
  CHK --> REP
  PR -.-> X["merge: NOT A NODE.<br/>main needs --admin, which<br/>github_merge refuses to offer.<br/>/gdxship owns merge→release→walk"]
```

## Rung 2 — lanes (2026-08-27)

One queue, one implementer, one gate set, all lane-aware. `route` emits the
work-order's `slice_type`; `lane_prep` writes that lane's short standing
instructions for `impl` to read at dispatch; `checks` picks the lane's test
strategy; `audit_codex` is dispatched only for the money-adjacent lanes.

| lane | implementer rules | checks | AI reviewers |
| --- | --- | --- | --- |
| backend | audit-call, soft-delete, thin routers, named consumer | pytest on tests naming the touched modules; FULL split suite when a money/core path changed | Claude + Codex |
| migration | both DBs, `%%`, existing-row statement, real downgrade | its tests + every `test_migration_*.py` | Claude + Codex |
| frontend | real endpoints (mounted!), registered components, light/dark, phone | vitest on the touched components' specs | Claude |
| plugin | bare-array lists, warn-and-strip manifests, no egress | plugin tests | Claude |
| docs | status line on line 3, never delete, cite PR/file:line | nothing to run | Claude |

Why not five chains: the cc-v2 five-lane graph's un-gated edges fired every
lane on every order and the last writer destroyed the routed lane's output.
Here the only gated edges are `route → audit_codex`; everything else is one
path. An unknown `slice_type` fails `lane_prep` before any paid dispatch.

### Decisions go to a human, not to a guess

`decision_gate` (Doug, 2026-08-27): when the implementer ends with a
```` ```decision ```` block, the questions are written into the work-order,
the order is parked at `needs_decision`, and the run fails with a structural
sentinel that the classifier and the issue comment recognise. Answer in the
dashboard's Work queue (or `POST /api/work-orders/answer`); the order flips
back to `pending`. A second round blocks rather than re-asks.

## Recorded failure classes → what now stops them

Built 2026-08-26 from the repo's own failure record (memory index, CLAUDE.md
sharp edges, the failure-pattern tracker, UNFINISHED_WORK.md). Every gate
below was counterfactual-tested at build time — the check fired on a
fabricated violation and cleared real history — but no artifact of those
runs was kept, so take it as a claim, not evidence.

| # | failure class (with a receipt) | mechanism |
| --- | --- | --- |
| 1 | **Working-tree collision** — loop pointed at the live checkout; an implementer would commit on the open feature branch and sweep 45 uncommitted files into its PR | dedicated clone `gdx-pitlane` is the target; the queue stays in the primary repo. `sync` refuses a dirty clone |
| 2 | **Stale base** — container-drift (4 tracker hits); local main was 2 commits behind origin at build time | `sync` fetches + hard-resets the clone to origin/main before every pick |
| 3 | **Silent writes** — payments router shipped 7 mutation routes, 0 gates, green sweep | `guards`: AST check — new mutation route must call `log_audit_event`/`_sync`/`audit_or_rollback` or carry `# audit-delegated:` / `# audit-exempt:` |
| 4 | **Migration portability** — SQLite+PG, `%` → `%%` | `guards`: blocks unescaped `%` in added migration lines |
| 5 | **Private identifiers in a public repo** | `guards`: blocks them in diff or commit message. Real finding: recent *main* squash commits already carry the prod domain via PR-body walk stamps |
| 6 | **Fake-done tests** — mocked transports (19 green tests hid an undeliverable send), source-text-presence tests | `guards` warns on source-reading tests; `cli_review` protocol names both shapes as refusal grounds |
| 7 | **Dead UI / orphan endpoints** — send endpoint no UI called, buttons wired to stubs, void with no caller | `cli_review` protocol: every new endpoint needs a named consumer, every control a real endpoint |
| 8 | **Doc rot** — 14 of 52 plans pointed at rebuilding shipped work | `cli_review` protocol: plan status line updates in the same commit |
| 9 | **Money changes without row/rollback statements** | `cli_review` protocol: existing-row silence is a block |
| 10 | **Parallel rebuilds** — 6 of 17 endpoints were fakes of shipped features | `cli_review` protocol: redo naming what to grep for |
| 11 | **Skipped test matrix** | `checks` runs the docker-app suite on every slice, before any push |
| 12 | **Runaway spend** | budget enforcers, zero until armed |

What the loop **cannot** catch, on purpose: browser-only defects (jsdom
applies no media queries — only a real walk proves layout), prod behavior,
and lint-ratchet drift. Those stay in the human merge bar, which is why the
PR is a draft.

## The practices, and where each is enforced

Researched 2026-08-26. Four sources actually read (not just found); each
practice below is wired into a node, not written on a wall. A fifth search —
studies on security of AI-generated code — returned nothing usable twice, so
nothing is claimed about it.

Sources:

- SmartBear, "Best Practices for Code Review" (Cisco study) —
  smartbear.com/learn/code-review/best-practices-for-peer-code-review/
  (fetched 2026-08-26): 200-400 LOC per review yields 70-90% defect
  discovery; defect density drops sharply past 500 LOC/hour; checklists
  catch omissions, the hardest defect class.
- Google Engineering Practices, "Small CLs" —
  google.github.io/eng-practices/review/developer/small-cls.html (fetched
  2026-08-26): one self-contained change; ~100 lines reasonable, 1000 too
  large; a CL that changes logic carries its tests; refactorings ship
  separately from behavior changes.
- GitClear, "AI Copilot Code Quality, 2025" (211M changed lines) —
  gitclear.com/ai_assistant_code_quality_2025_research (fetched 2026-08-26):
  code clones up 4x under AI assistants; copy/paste rose 8.3%→12.3%
  (2021-2024) while refactored/moved lines fell 25%→<10% — duplication
  instead of reuse is the dominant measured regression.
- Anthropic, "Best practices for Claude Code" —
  anthropic.com/engineering/claude-code-best-practices (fetched 2026-08-26):
  give the agent a check it can run and close the loop on it; show evidence,
  not assertions; fresh-context adversarial review ("Claude won't be biased
  toward code it just wrote"); writer/reviewer and test-first splits; and the
  reviewer-overreach warning — a reviewer prompted to find gaps will
  manufacture them, so scope it to correctness only.

| practice | source | enforced by |
| --- | --- | --- |
| diffs sized for review: warn >400, block >800 effective lines (generated files excluded; `allow_large_diff` escape) | SmartBear + Google | `guards` #5 |
| logic change carries its tests (`no_tests_ok` escape for docs-only) | Google | `guards` #6 |
| test-first: write the failing test, show the failing run, then the passing run | Anthropic + repo's own counterfactual rule | `impl` prompt step 2 |
| reuse over duplication: grep before writing; repeated ≥5-line added block flagged | GitClear | `impl` step 1 + `guards` #7 warn + `cli_review` redo |
| one self-contained change; refactors are separate slices | Google | `impl` step 3 + `cli_review` redo |
| closed verification loop: a check the agent runs itself, with evidence in the output | Anthropic | `checks` node + `impl` instructions |
| fresh-context adversarial review, scoped to correctness (no manufactured gaps) | Anthropic | `audit_claude`/`audit_codex` nodes + the reviewer-discipline clause |
| review checklists beat memory (omissions are the hardest defects) | SmartBear | the `guards` checklist itself + audit protocol |
| grounded context, not guessed: real file contents inlined into the task | Anthropic (specific context) | `pick`'s files_in grounding |
| clean sessions beat polluted ones | Anthropic | `impl` session_mode=stateless |

Calibration against this repo's own history (20 recent main commits): the
tests-gate false-fires on 0/20; the size gate would have flagged 9/20 —
those are whole-feature squash merges, and the loop's unit is a slice, which
is the point. Every gate was also counterfactual-fired on a synthetic
violation before it was trusted.

## How AI-written code fails, and the node that catches each way

Second research pass, 2026-08-26, on AI-specific error classes — matched
against this repo's own record of AI-caused defects. Four more sources read:

- Tambon et al., "Bugs in Large Language Models Generated Code: An Empirical
  Study" (arXiv:2403.08937, 2024; 333 bugs from three code LLMs): ten
  patterns — Misinterpretation, Syntax Error, Silly Mistake, Prompt-biased
  code, Missing Corner Case, Wrong Input Type, **Hallucinated Object**, Wrong
  Attribute, Incomplete Generation, **Non-Prompted Consideration**.
- Spracklen et al., "We Have a Package for You!" (USENIX Security 2025,
  arXiv:2406.10279; 576k generated samples): **≥5.2% of packages recommended
  by commercial models do not exist** (21.7% for open models; 205k unique
  fake names) — the "slopsquatting" supply-chain hole.
- Panickssery et al., "LLM Evaluators Recognize and Favor Their Own
  Generations" (arXiv:2404.13076, 2024): an LLM grading its own output scores
  it higher than humans do — **a single-vendor reviewer is a weaker check
  than it looks**.
- METR, "Measuring the Impact of Early-2025 AI on Experienced Open-Source
  Developer Productivity" (metr.org, July 2025 RCT, 16 devs / 246 tasks):
  developers were **19% slower with AI while believing they were 20%
  faster** — feeling done is not evidence of being done.

And this repo's own AI-error record (memory + CLAUDE.md): 19 green tests that
mocked the transport and hid an undeliverable send; a save that 405'd for
three months behind a dialog saying "Updated"; tests deleted or skipped to get
green (e2e green-by-skip, 14 GDPR tests silently skipping); an audit that
scored an endpoint FIXED from a decorator in an unmounted router; a commission
feature built in core against a recorded decision; docs that pointed readers
at rebuilding shipped work.

| AI failure shape | evidence | catches it |
| --- | --- | --- |
| hallucinated package / API (Hallucinated Object) | USENIX 2025 ≥5.2%; this repo's stale `openapi.json` | `guards` #9 blocks imports absent from stdlib, repo, requirements.txt, uv.lock, package.json |
| changes nobody asked for (Non-Prompted Consideration; scope drift) | Tambon; this repo's out_of_scope rule and the commission-in-core incident | `guards` #8 warns on files outside `files_in`; both AI audits judge scope against the work-order |
| red test made to disappear (deleted, skipped, xfailed) | this repo: green-by-skip, silently-skipping suites | `guards` #10 blocks (`test_removal_ok` escape) |
| silent fallback / swallowed exception ("fakes success without the work") | this repo's highest defect class (equipment 405) | `guards` #11 warns; audit protocol names it as a refusal ground |
| misinterpretation, missing corner case, wrong attribute | Tambon's largest categories | `audit_claude` + `audit_codex`, fresh context, protocol carries the taxonomy |
| the judge favours its own author | Panickssery 2024 | two reviewers from different vendors; `audit_gate` needs both for backend and migration slices, Claude alone elsewhere — first real run (`034250`): Claude *blocked* (its reply's JSON was unparseable), Codex *accept* |
| feeling done ≠ being done | METR 2025; this repo's "evidence, not assurance" rule | `impl` must paste the failing and passing test runs; every gate's `ok` is machine-read, never self-reported |
| insecure constructs in generated code | (no usable study retrieved — twice; not claimed) | `security` runs bandit on the touched files anyway: HIGH blocks, MEDIUM warns |

The AI reviewers are a new plugin, `reviewer/cli_review`
(`ai-pitlane/orchestrator/agents/plugins/reviewer_cli_review.py`): the same
Claude Code / Codex CLIs the implementer uses, but read-only by construction
(no Edit/Write tools, a git-only Bash allowlist, the user's hooks skipped) and
in a fresh context. Both vendors were invoked for real against a real commit
through the plugin before it was wired in. Claude reports its dollar cost, so
the `daily_spend` enforcer sees it; `claude_counter` now watches both
`claude_cli` and `cli_review`, so the zero cap blocks every AI dispatch.

### The audit gate, and why it is a python_script

Every commit gets an adversarial review of its actual diff against the
work-order and the repo invariants, and **only an explicit `accept` opens the
gate** — redo, blocked, an unparseable reply, and an unreachable backend all
block the push. Two verified runtime facts forced the shape:

1. **A reviewer node's verdict cannot gate anything.**
   `graph_runtime._final_status` consults `success`/`ok`, never verdicts —
   `file_output` returns `Verdict(blocked)` on its ordinary success path, so a
   blocked verdict is a *successful* node and a `required` edge from a
   reviewer never blocks. `audit_gate` is the `python_script` whose `ok` *is* the
   verdicts' conjunction, which the runtime does respect.
2. **`${commit_sha}` cannot resolve from `claude_cli`.**
   `_collect_template_values` only reads dict payloads; `claude_cli` returns
   an `ImplementerResult` dataclass. `cli_review` takes the sha off its
   upstream outputs instead (`review_with_inputs`: the first one carrying a
   truthy `commit_sha`); `audit_gate` reads the verdicts by node id.

The auditors are `audit_claude` and `audit_codex`, both `reviewer/cli_review`:
the same Claude Code / Codex CLIs the implementer uses, run read-only in a
fresh context with the work-order, the commit stat and the diff. `audit_codex`
is dispatched only for backend and migration slices (its edges from `route`
carry `when_target`); `audit_gate` requires both verdicts on those lanes and
Claude's alone on the others. A reviewer that errors, times out, or returns
no verdict is *blocked*, and a required-but-absent reviewer blocks too —
nothing lands un-audited. (This paragraph used to describe a local vLLM
auditor that was never a node in this graph.)

### Three ways in, one path through

1. **Drop a file** in `<repo>/ai-queue/work-orders/` (copy `TEMPLATE.md`, set
   `status: pending`). The path watch fires. There is no periodic reconcile —
   the graph declares only `manual`, `path_modified` and `github_issue`
   triggers — so a change the watch misses waits for the next trigger.
2. **File a GitHub issue** labelled `orchestrator`. Label-gated on purpose:
   this repo files debt as issues, and an unlabelled trigger would enqueue
   the whole backlog. The issue number rides the work-order and the outcome
   is commented back.
3. **▶ Launch** from the dashboard (manual trigger).

### Where the loop stops, and why

`github_pr` opens a **draft**. There is no `github_merge` node and none may be
added: gdx_dispatch's main is merge-protected and the sanctioned path is an
`--admin` merge after enumerating every check by name — a thing the
orchestrator's merge node refuses to be able to do. The full merge bar (lint
ratchet vs baseline, ~15 known cross-file flakes re-run in isolation, browser
walk in light+dark on desktop+mobile) is a human's. The loop's gate is the
docker-app pytest split suite — necessary, not sufficient.

### Budget: armed, and capped

`litellm daily_usd_cap=0` (no API-key spend at all), `claude_counter
max_dispatches_per_day=16` watching both `claude_cli` and `cli_review` (every
AI dispatch, either vendor), and `daily_spend max_usd_per_day=90` as the
dollar ceiling. It was zero until 2026-08-27 (`ebc29a1`); Doug raised it.
Nothing in the graph raises caps.

### Known sharp edges of this loop

- The gate needs the `docker-app` image built locally; without it the checks
  node fails with the runner's own message, and nothing is pushed.
- A red gate can be a pre-existing flake, not the slice — `suite_tail` is in
  the run report; re-run the named failures in isolation before blaming.
- `repo_path` reaches every node from `project.defaults`. If a run reports
  "no new commits after dispatch" while the target repo has the commit, the
  wiring lost `repo_path` — see that runbook.
- The repo-side plan lives at `docs/design/ai-pitlane-orchestrator-loop.md`
  in gdx_dispatch and carries the status line.
