# 0007 — A known state for every local model

**Status: BUILT** (2026-08-31, evening). The suite, the specs and the first full sweep
live in `~/llm-stack` (now a git repo); this repo gets the plan, a weekly regression
graph, and shipped profiles derived from the specs. The context-cliff measurement
proposed in 0006 is deferred to 0008 and depends on this.

Grounded against `~/llm-stack` at `ce2aea5` and this repo at `86a5fdc`. Where this doc
and the code disagree, the code wins.

## Why

Doug, 2026-08-31: *"i think what we need to do is have tests for each model to refine
them so we have a known state."* — *"yes go for it. on all models"*.

The trigger was an adversarial audit (`/audit`) of the 0006 proposal to measure the
context cliff. Its finding that stuck: the cliff cannot be read because the floor is
unknown. Concretely, against `~/llm-stack/logs/retest.sh` and `RESULTS.md`:

- Each model's call recipe was split across three places that can drift —
  `retest.sh` (thinking mode, `max_tokens`), `llama-swap.yaml` (window, backend
  flags, quirks) and this repo's `SHIPPED_PROFILES` (thinking, `no_sampling_params`).
  Qwen's real 8/8 ×3 baseline was `--effort low --max-tokens 8192`; the proposal
  had written "4096, exactly as the baseline".
- Ornith-1.5-35B scored **8/8 untuned** in the bake-off graph and **err/4/4 tuned**
  in the re-test — the system prompt that helped Qwen hurt Ornith, and nothing
  compared a model to its own prior state, so nobody noticed.
- Results were hand-copied into `RESULTS.md` from 64 loose reply files; no run was
  reproducible from a command, and `~/llm-stack` was not under version control.

## What was built (in `~/llm-stack`)

- **`specs/<model>.yaml`** — one per model (8), the single source of truth:
  `deployment` (image, `max_model_len`, `cmd_contains` substrings asserted against
  `llama-swap.yaml`), `recipe` (thinking / prompt / `max_tokens` / sampling /
  `no_sampling_params`), `refine.variants`, `quirks`, `expectations`, `frozen`.
- **`bin/modeltest.py <model>`** — 13 probes: `listed`, `deployment`, `tokenize`
  (`/upstream/<model>/tokenize` passes through llama-swap and returns
  `max_model_len` — the probe autofill that 0006 recorded as inert behind the
  proxy is not, at the cost of a swap), `short`, `thinking`, `sampling`,
  `over_window` (400 whose body names the limit — what this repo's
  `context_overflow` classifier depends on), `length_cap` (`finish_reason=length`
  — what `local_llm.chat`'s floor logic depends on), `code` ×N (the bake-off
  task, 8 hidden tests), **`edit` ×N** (return a 60-line file with one keyword
  parameter added — the implementer's whole-file Replace in miniature; 7 hidden
  tests plus how much of the untouched file survived), `cache`, `tools`,
  `anthropic`. Writes `logs/state/<model>/<ts>.json`, prints what moved since the
  last run, `--freeze` writes measurements back as expectations with explicit
  tolerances (task mean ±1.0, compile rate −0.2, decode ≥0.8×, cached turn ≤2×).
- **`bin/refine.py <model> --apply`** — runs the code task ×5 under each variant in
  the spec, ranks by mean → compile rate → length-capped → tokens, writes the
  winner into `recipe` and the whole table into `refined`.
- **`bin/state-all.sh`** — refine then freeze, every model in order, one resident
  at a time. **`bin/state_report.py`** → `STATE.md`.
- **`bin/profiles-from-specs.py [--write]`** — derives `SHIPPED_PROFILES` for this
  repo from the specs and diffs/rewrites `orchestrator/connection_store.py`.
- `bin/quality.py` is importable (`extract_code`, `run_pytest`, `score_reply`);
  its CLI and scoring rules are unchanged, verified on a saved 8/8 reply.

## What this repo gets

- This plan.
- `ai-queue/operations/projects/llm-stack-state.graph.json` — weekly regression:
  `probe → state_qwen → state_ornith → state_gemma12 → state_dgemma → summary`,
  each node `modeltest.py <model>` with the frozen spec (no refine, no freeze),
  summary folds `STATE.md` into `ai-queue/llm-stack/state.md`. The four
  `candidate-retire` models are measured once by the sweep and not in the weekly
  graph.
- `SHIPPED_PROFILES` regenerated from the specs after the sweep (adds the five
  small models; thinking mode per model is whatever `refine.py` chose).

## Results of the first sweep (2026-08-31 20:28–21:53, one RTX 3090)

Full record: `~/llm-stack/STATE.md`, `~/llm-stack/docs/<model>.md`, `~/llm-stack/docs/findings-notes.md`;
paper draft `~/llm-stack/docs/paper.md`. Recipes are what `refine.py` chose; scores are the
frozen run (5 samples each, hidden tests the model never saw).

| model | status | recipe | code /8 (samples) | edit /7 (samples) | preserved | decode tok/s |
|---|---|---|---|---|---|---|
| qwen3.8-27b | keep | off / tuned / 4096 | **8.0** (8,8,8,8,8) | **7.0** (7,7,7,7,7) | 0.967 | 185 |
| ornith-1.5-35b | keep | off / tuned / 4096 | 4.4 (0,8,4,4,6) | **7.0** (7,7,7,7,7) | 0.922 | 215 |
| gemma-4-12b | keep | off / tuned / 8192 | 6.4 (8,0,8,8,8) | **7.0** (7,7,7,7,7) | 0.920 | 78 |
| diffusiongemma-26b | bench-only | off / tuned / 2048 | 3.6 (4,0,8,6,0) | **7.0** (7,7,7,7,7) | 0.947 | 407 |
| ornith-1.5-9b | candidate-retire | off / tuned / 4096 | 3.2 (2,4,4,0,6) | 6.8 (7,7,6,7,7) | 0.943 | 44 |
| qwen3.8-9b-distill | candidate-retire | default / tuned / 8192 | 1.2 (2,4,0,0,0) | 5.4 (5,6,6,5,5) | 0.910 | 45 |
| qwen3.5-4b | candidate-retire | off / tuned / 4096 | 1.6 (0,0,8,0,0) | **7.0** (7,7,7,7,7) | 0.955 | 76 |
| qwen3.5-4b-awq | candidate-retire | off / tuned / 4096 | 1.8 (3,6,0,0,0) | **7.0** (7,7,7,7,7) | 0.942 | 170 |

What the sweep found that the 2026-08-30 numbers had missed:

- **The write-a-function task is noisy at temperature 0.2; the whole-file edit task is not.**
  Ornith went 8,8,8,6,0 → 0,8,4,4,6 between two runs of the same recipe; Gemma-4-12B
  scored 8.0 / 6.0 / 6.4 across three identical-prompt runs; DiffusionGemma 8,8,8,8,8 →
  4,0,8,6,0. Meanwhile six of eight models scored 7/7 ×5 on the edit task. Freeze tolerance
  is now `max(1.0, 2×SE)`; recipe selection treats variants within that floor as ties.
- **At temperature 0, Qwen and Gemma are byte-deterministic (five identical replies each,
  8/8); Ornith is not** (five different replies, 4,0,8,8,8). Ornith is the MoE + MTP
  speculative path; the isolation run without MTP is `ornith-1.5-35b-nomtp` in
  `llama-swap.yaml`.
- **`reasoning_effort` exists only in the Qwen3.8-27B template.** On Gemma-4 and every
  Qwen3-style template it is a no-op, so "thinking=low" meant "identical prompt" (Gemma) or
  "default-effort thinking" (Ornith, the small Qwens). The `deployment` probe now reads the
  chat template and fails a recipe that claims an effort level the template cannot honour.
- **Qwen3.8-27B: thinking off scores the same as effort=low at 40 % of the tokens** (8/8 ×5
  at 1,005 tokens vs 2,502). The shipped profile stays `thinking: off`.
- **DiffusionGemma accepts sampling parameters** (all five return 200; the 2026-08-30
  "rejected" note did not reproduce) — `no_sampling_params` flipped to false in the
  shipped profile and `test_model_profiles.py`. For this model `max_tokens` behaves like a
  generation target: 2048 → 8/8 ×5, 4096 → 8,4,8,0,0 with the same prompt.
- The four small models earn their `candidate-retire` label with numbers (code 1.2–3.2/8),
  though three of them still return a correct whole-file edit 7/7 ×5.

## Rules learned

- A model's recipe is a measurement, not a habit: run `refine.py` before freezing.
- Freeze only from a run whose recipe is the spec's; `--override` runs are for
  looking, not for freezing.
- After any `llama-swap.yaml` edit, vLLM image bump, new quant or driver update:
  `modeltest.py <model>`; the `deployment` and `tokenize` probes catch config drift
  before anything else runs.

## Not built — next

1. **0008 — measure the cliff**, on top of this: pad sizes as one more probe
   family with the zero-pad cell taken from the same run, n=5, criterion relative
   to the model's own frozen mean, top size = `max_model_len − max_tokens − margin`.
2. A test in this repo asserting `SHIPPED_PROFILES` equals what
   `profiles-from-specs.py` implies (couples the repos through a checked-in copy of
   the specs' profile view; decision pending).
3. `refine.py` for the edit task as well as the code task (today the recipe is
   chosen on the code task and the edit task is measured with it).
