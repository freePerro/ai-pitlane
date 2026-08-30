# cc-v2-multilane — lanes, and the gates that were missing

**Status: FIXED 2026-08-26.** 70 edges → 81, of which 16 are gated. Guarded by
`test_multilane_routing.py` (15 tests) and by a new routing check inside
`check_graph_wiring()`. The history below is kept because the trap is general,
not because the graph is still broken.

_Drawn against `ai-queue/operations/projects/cc-v2-multilane.graph.json`: 25
nodes, 81 edges. Re-check the graph before trusting this._

## What the graph does

One work-order arrives, `frontmatter_router` projects its `slice_type` to a
string, and exactly one lane fires.

```mermaid
flowchart LR
  WO[wo_picker] --> RT{{route_by_slice_type}}
  RT -->|alembic| PA[prompt_alembic] --> IA[impl_alembic] --> VA[validator_alembic]
  RT -->|python_module| PP[prompt_pymod] --> IP[impl_pymod] --> VP[validator_pymod]
  RT -->|fastapi_router| PF[prompt_fastapi] --> IF[impl_fastapi] --> VF[validator_fastapi]
  RT -->|pytest| PT[prompt_pytest] --> IT[impl_pytest] --> VT[validator_pytest]
  RT -->|celery_task| PC[prompt_celery] --> IC[impl_celery] --> VC[validator_celery]
  VA & VP & VF & VT & VC --> SC[static_checks] --> OUT[out_status]
```

The five `slice_type` values are grounded in the 41 real work-orders under
`tgd-platform/ai-queue/work-orders/cc-v2`: 16 `fastapi_router`, 12 `alembic`,
7 `celery_task`, 4 `python_module`, 2 `pytest`.

## What it used to do

**All 70 edges carried `when_target: null`.** The router computed a lane name
and nothing consumed it, so every lane fired on every work-order — and the run
reported `complete`.

Not a prediction. Three real runs on 2026-05-01
(`operations/mode_runs/graph-20260501T22*/state.json`) each show the router
emitting one lane name and all five implementers returning `success=True`.

```mermaid
flowchart LR
  WO[wo_picker] --> RT{{route_by_slice_type<br/>emits 'alembic'}}
  RT -.->|no gate| PA[prompt_alembic] --> IA[impl_alembic]
  RT -.->|no gate| PP[prompt_pymod] --> IP[impl_pymod]
  RT -.->|no gate| PF[prompt_fastapi] --> IF[impl_fastapi]
  RT -.->|no gate| PT[prompt_pytest] --> IT[impl_pytest]
  RT -.->|no gate| PC[prompt_celery] --> IC[impl_celery]
  IA & IP & IF & IT --> X["ai-queue/staged/&lt;slice&gt;/"]
  IC --> X
  X --> LOSS["last writer wins —<br/>rmtree() before write"]
```

Because `implementer_staged_specialist_base.py:147` does
`shutil.rmtree(staging_dir)` before writing, the last lane in topological order
**destroyed** the routed lane's output. In `gdx_dispatch/ai-queue/staged/`, 16
of 37 `cc2-*` artifacts carry `specialist_kind:
CcCeleryTaskSpecialistImplementer` for `fastapi` / `pytest` / `alembic` slices.
Those artifacts are still wrong; this fix stops new ones being made.

## Why the obvious fix was wrong

The five `route → prompt_*` edges each carried a `metadata.description` saying
*"Gate: only fire alembic lane when slice_type == 'alembic'"*. Setting
`when_target` on just those five does **not** work.

The runtime gate is **per node, not per lane**. `_should_skip` skips a node only
when it has at least one gated incoming edge and none are active.
`impl_alembic` had none — its inputs were `wo_picker →` and `prompt_alembic →`,
both ungated — so it ran, then failed `_validate_required_inputs` on the skipped
prompt. Measured: the run goes from `complete` to **`failed`**, every time.

```mermaid
flowchart TD
  subgraph WRONG["5 gates — run FAILS"]
    R1{{router}} -->|gated| P1[prompt_pymod<br/>skipped ✓]
    W1[wo_picker] --> I1[impl_pymod<br/>RUNS ✗]
    P1 --> I1
  end
  subgraph RIGHT["16 gates — run COMPLETES"]
    R2{{router}} -->|gated| P2[prompt_pymod<br/>skipped ✓]
    R2 -->|gated| I2[impl_pymod<br/>skipped ✓]
    R2 -->|gated| V2[validator_pymod<br/>skipped ✓]
    W2[wo_picker] --> I2
  end
```

## The fix

**16 gated edges from the router**, not 5 — three per lane (`prompt_*`,
`impl_*`, `validator_*`) plus `alembic_sanity`, which is alembic-lane-exclusive
and used to run on every slice, reporting *"no staged alembic migrations to
check"*.

| gate | edges |
|---|---|
| `alembic` | `prompt_` `impl_` `validator_` + `alembic_sanity` |
| `python_module` · `fastapi_router` · `pytest` · `celery_task` | `prompt_` `impl_` `validator_` each |

The shared reviewers — `static_checks`, `sql_schema_match`, `error_summary`,
`out_status`, `halt_redo` — are deliberately **left ungated**. They are joins,
fed by every lane, and gating them would be the opposite mistake.

## How it is held

Two guards, both proved able to fail by mutating the shipped graph:

1. **`check_graph_wiring()` now checks routing.** A node is a router if its role
   is `router` or its plugin class sets `routes = True` — read from the
   registry, so a new routing primitive is covered by setting one attribute
   rather than by editing the schema. It reports two shapes: a router whose
   outgoing edges carry no gate at all, and a node reachable from a router by
   exactly one gate that carries no gate of its own. Mutating the graph back to
   zero gates turns `test_every_shipped_graph_is_wired_cleanly` red.
2. **`test_multilane_routing.py`** loads the real shipped graph, stubs every
   executable plugin, and runs it once per `slice_type`. With 5 gates it
   reports `required upstream handoff not satisfied for node 'impl_celery'` and
   status `failed`; with 0 gates every lane comes back `'ran'`.

**Two sibling graphs still carry the same shape** and the new check names them:
`sprint-1x-tenant-ai` (3 outgoing, 0 gated) and
`sprint-phone-com-integration` (6, 0). Both use `role: router`, which the
runtime already refuses loudly, and both live in `examples-tgd/` — which is
gitignored, so a fix there cannot be version-controlled. Left deliberately;
see the carried-debt list in `AGENTS.md`.
