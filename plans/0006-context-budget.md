# 0006 — Model profiles and the token budget for local nodes

**Status: BUILT** (2026-08-31). Steps 1–3 of the small-context brief; the
measurement graph and the ground-truth trimming are **PROPOSED** below.

Grounded against `cc126b8` plus this change. Where this doc and the code
disagree, the code wins.

## Why

Doug, 2026-08-31: *"lets do some research into problems with working with
ai with small context windows"*, then *"is there a way to have these as
settings in ai-pitlane?"*

The research brief (claude.ai artifact `343d4dbb…`, "Context Rot on a
3090") found, reading this repo against `~/llm-stack/config/llama-swap.yaml`:

- On the reference machine the local windows are **65,536** (Qwen3.8-27B)
  and **32,768** (Ornith-1.5-35B, DiffusionGemma-26B) — set by KV-cache
  memory on a 24 GB card, not by the checkpoints (Qwen3.8-27B is natively
  262K). The Qwen lane fits 1.05 full-length requests: single-flight.
- `implementer.gemma_local` and `gemma_staging` defaulted to
  `max_tokens: 16000`. vLLM validates *prompt + max_tokens ≤ max-model-len*
  up front, so on a 32K lane half the window was reserved before any input
  was counted; the picker inlines up to 40 KB per `files_in` entry with no
  total cap, so the second file overflowed.
- The overflow is an HTTP 400 whose *body* says "This model's maximum
  context length is 32768 tokens…". Each of the four local plugins had its
  own `_call_vllm` doing `raise_for_status()` inside a bare `except` that
  re-raised `ConnectionError("vLLM request failed: …")` — the body, and
  the reason, were gone. A budget failure was recorded as the server being
  down.
- The literature (SWE-agent ablations, OpenHands condenser, "Context as a
  Tool") says *less* context wins in coding agents; the cheapest reliable
  win is budgeting and masking, not a bigger prompt.

## What already exists (do not rebuild)

- **Three settings layers**, resolved by `graph_schema.effective_config()`:
  node `config` → `project.defaults` → the plugin constructor default. A
  project default is injected only where the plugin's constructor accepts
  the key (`accepted_config_keys`).
- **The inspector draws forms from `config_schema()`** — `enum` becomes a
  dropdown, `integer` a number field. New properties need a `description`
  or the glossary ratchet (`test_schema_glossary.py`, baseline 21) trips.
- **`/connections`** (`connection_store.py`, `dashboard_api/connections.py`)
  already identifies every HTTP endpoint by its chat-completions URL,
  discovers them from plugin defaults, lets Doug add more, and has a Test
  probe that reads `/v1/models`.
- **`halt_classifier._RULES`** turns a blocker string into a labelled halt;
  the help site generates the category table from it.

## Prior art

- Anthropic, *Effective context engineering for AI agents* (Sep 2025):
  smallest set of high-signal tokens; compaction keeps decisions, drops tool
  output.
- Manus, *Context engineering lessons* (Jul 2025): stable prefix for the KV
  cache; mask tools, don't remove; file system as restorable context.
- SWE-agent (Yang et al. 2024, Table 3): 100-line viewer 18.0% vs whole
  file 12.7%; last-5 observations 18.0% vs full history 15.0%.
- "Context as a Tool" (Dec 2025): milestone compression 57.6% vs
  append-only 49.8% on SWE-bench Verified with Qwen2.5-Coder-32B.
- llama.cpp discussion #23470 (Aug 2026): q8_0 KV ≤4/500 answer flips;
  q4_0 3/500 on Qwen3.8-27B but 375/500 on Qwen2.5-7B.
- aider's repo map: tree-sitter signatures ranked by PageRank into a
  1K-token budget — the shape for the trimming step below.

## What was built

**`orchestrator/agents/local_llm.py`** — the one client. `chat()` resolves
the model profile once, estimates the prompt (3.5 bytes/token; measured
3.4–4.0 on this repo through the Qwen tokenizer), plans `max_tokens`
(`0` = fit: room after prompt and margin, capped at the plugin's ceiling
and **never below a floor** — 4,096 for code replies per the 2026-08-30
rule, 256 for the reviewer's one-line verdict; an explicit value that does
not fit is clamped down to the room while the room is above the floor and
refused below it; an input that leaves less than the floor raises
`ContextBudgetError` *before* the call), applies `thinking` (`off` →
`enable_thinking: false`; a level → `reasoning_effort`), omits sampling
parameters where the profile says the endpoint rejects them, keeps the body
of an HTTP failure — an over-length 400 from a server whose window was
unknown also becomes `ContextBudgetError` — and refuses a reply the server
cut at `max_tokens` (`finish_reason: length`) as `OutputTruncatedError`
instead of handing half a file to the directions parser, which silently
drops an unterminated section and applies the rest. The floor and the
`finish_reason` check came from the pre-commit audit: without them "fit"
would have turned the old loud 400 on a 32K lane into a silent partial
commit reported as success. All three errors subclass `ConnectionError`
so existing callers keep catching them, and all three carry
`context_overflow` for the halt classifier.

**`connection_store.model_profiles`** — `{endpoint: {alias: {context_window,
thinking, no_sampling_params, source}}}` in `connections.json`, beside the
connection list (the loader still accepts the old bare list). `source` says
who set the window: `manual` (the page), `probe` (Test read
`max_model_len` from `/v1/models`) or `shipped` (the aliases the reference
machine serves, in `SHIPPED_PROFILES`). A probe never overwrites a manual
value.

**`/connections`** — a model table under every HTTP endpoint: alias, window,
thinking, "no sampling params", source, Save / Forget, plus a row to add an
alias. Test now records windows and says so. Routes `POST
/api/connections/models` and `/models/remove`, documented in
`/help/reference/routes`; the concept text is on `/help/concepts/vendors`.

**The four local plugins** (`gemma_local`, `gemma_staging`,
`diff_aware_local_ai`, `response_validator`) declare `max_tokens` (or
`retry_max_tokens`) with `minimum: 0`, plus `thinking`, `context_window`,
`context_margin_tokens`, `on_overflow`, all described (also in the
glossary), and post only through `local_llm.chat`. The old fixed defaults
become the per-plugin *ceilings* (16,000 / 16,000 / 2,048 / 8,000), so on a
known window behaviour is unchanged when there is room and correct when
there is not.

**`halt_classifier`** — new `context_overflow` category, placed above
`budget_exceeded` because "ContextBudgetError" contains "budget" and a
prompt that does not fit is not a spending problem.

**Project defaults need nothing new:** `"defaults": {"thinking": "off"}` on
the canvas now reaches every local node, because the plugins accept the
key. That is the setting to touch day to day.

## Verification

- 1,733 tests pass (1,682 before; 51 added in `test_local_llm.py`,
  `test_model_profiles.py`, `test_halt_classifier.py`). `ruff check
  orchestrator/dashboard_api orchestrator/modes` unchanged (the one finding
  in `connection_store.py`, an unused `import os`, predates this change).
- Live, against the dashboard unit on this machine: `/api/connections`
  lists `model_profiles` on the `:11440` row with the shipped
  `gemma-4-26b-a4b` window; a profile round-trips through
  `/api/connections/models` and `/models/remove`; the page renders the
  table.
- **Live against llama-swap + vLLM, 2026-08-31 pm** (the stack was down
  because the machine rebooted 06:06 and llama-swap was hand-started; it is
  now the systemd user unit `llama-swap.service`, enabled at boot like
  `ai-pitlane.service`):
  - llama-swap's `/v1/models` carries **no `max_model_len`** — the probe
    correctly recorded nothing (`windows: {}`); behind the proxy, windows
    come from shipped/typed profiles only. Autofill would work only against
    a bare vLLM port.
  - `chat()` on `qwen3.8-27b`: shipped 65,536 window resolved, fit →
    16,000, `enable_thinking: false` accepted, clean reply,
    `finish_reason: stop`; cold start 53 s.
  - `finish_reason=length` (max_tokens 16) → `OutputTruncatedError` live.
  - Floor refusal fired before any call on a ~63K-token prompt.
  - `thinking: low` (`reasoning_effort`) accepted; correct answer.
  - The **syv-ai fork's over-length 400 wording differs from stock vLLM**:
    "max_tokens=N cannot be greater than max_model_len=max_total_tokens=M".
    Found live, fixed live: `max_model_len`/`max_total_tokens` added to
    `_OVERFLOW_MARKERS` and `max_model_len` to the halt patterns; retested →
    `ContextBudgetError`, halt `context_overflow`.
  - `diffusiongemma-26b` exercised with `temperature=0.2` supplied — the
    profile's `no_sampling_params` dropped it and the call succeeded.
  - **End-to-end through the real node**: `implementer.gemma_local` with
    default config (alias `gemma-4-26b-a4b`, `max_tokens: 0`) ran a real
    work-order against a throwaway git repo and produced a correct commit;
    the same node with `max_tokens: 16` hit `finish_reason=length`, failed
    with `OutputTruncatedError`, committed nothing, left the tree clean,
    and the error string classifies as `context_overflow`.
  - The e2e run exposed a stack bug *outside this repo*: **every llama-swap
    alias 404'd on completions** — llama-swap swapped the right container
    in but forwarded the alias name, and the vLLM inside only accepts its
    served name, so `gemma-4-26b-a4b` (the plugins' default, aliased "so
    ai-pitlane works unchanged") had never actually worked. Fixed in
    `~/llm-stack/config/llama-swap.yaml` (backup `.bak-2026-08-31`):
    `useModelName: "<canonical id>"` on all 8 entries; verified live on the
    qwen aliases. The other entries use the identical mechanism but were
    not individually smoke-tested.

## Not built — proposed, in order

1. **Measure the cliff.** `llm-stack-ctx-bakeoff`: extend `bench.py`'s
   `--long` (600× "quick brown fox" — the *easy*, shuffled-noise case) with
   `--pad N --pad-source <dir>` using real source files, run the code task at
   4/8/16/32/48K on `qwen` / `ornith` / `gemma-4-12b`, score 8/8. Puts an
   *effective* window beside the hard one in the profile.
2. **`on_overflow: trim_ground_truth`.** Declared, fails loudly. Needs the
   picker to cap the *total* ground truth (not 40 KB per file) and emit
   signatures for `files_in` entries that are not in `files_out` (stdlib
   `ast`; tree-sitter would be a third dependency, which is a decision).
3. **Search/replace blocks** instead of whole-file Replace — aider's
   answer to the same hunk-header problem that made this repo drop Patch;
   output proportional to the change, not the file.
4. **Ask last.** `_build_prompt` leads with the format contract and trails
   with the 40 KB dump; the U-curve wants ground truth first, task and a
   one-line goal restatement last. Cheap; measure with (1).
5. **Wiring-check warning** when a local node's endpoint has no profile for
   its model: "window unknown — budget off".
6. **The other 18 chat/completions clients.** `implementer_staged_specialist_base.py`
   (the `cc_*` family), the `*_specialist` implementers, `reviewer_security_focused`,
   `reviewer_red_team_report_writer`, `scanner_smart_grep`, `implementer_local_5060`,
   `scanner_local_5060_security_scout`, and the non-plugin `agents/reviewer_local_ai.py`
   / `local_ai_reviewer.py` still post on their own with fixed `max_tokens`. Most
   are paid endpoints with large windows; the two `local_5060` kinds share the
   exposure this plan fixed. Move them through `local_llm.chat` one family at a
   time, the staged-specialist base first.
