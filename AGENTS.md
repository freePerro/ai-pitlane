# AGENTS.md — briefing for any agent working in ai-pitlane

Read this before touching anything.

This is the portable instructions file: Codex, Cursor and CI agents read
`AGENTS.md`, and `CLAUDE.md` is a **symlink** to it so Claude Code reads the
same bytes. Two instruction files that drift are worse than one that is
current; a symlink cannot drift. A test asserts they are identical.

Grounded 2026-08-26 against `af74754` + the plan docs in `plans/`. Where this
file and the code disagree, **the code wins** — say so and fix this file.

---

## What this repo is

A framework for running graphs of AI agents. A node is
`{id, role, kind, config}`; an edge says what feeds what. The point is that
the backend behind any node is a field you can change — Claude, Codex, a local
model — so swapping vendors never touches an edge.

- **Python 3.11+**, two runtime dependencies: `watchfiles`, `requests`.
  Adding a third is a decision, not a convenience.
- **The dashboard is stdlib.** `graph_dashboard.py` is a
  `BaseHTTPRequestHandler` with a long `if path == ...` chain. No framework,
  no bundler, no `node_modules`. Front-end libraries load from jsdelivr,
  pinned to exact versions.

```
orchestrator/graph_schema.py         ProjectGraph · Node · Edge · validate_graph()
orchestrator/modes/graph_runtime.py  execution order, gating, budgets
orchestrator/agents/__init__.py      the registry — 8 roles, 81 kinds
orchestrator/agents/plugins/         one file per plugin
orchestrator/dashboard_api/          one module per surface, each returning
                                     (status, headers, bytes)
orchestrator/mcp_server.py           122 MCP tools — the programmatic interface
orchestrator/drain.py                the one-shot "run one slice and exit"
orchestrator/run_launcher.py         launches a run without the watchdog
orchestrator/watchdog/               the daemon being retired (see below)
ai-queue/operations/projects/        the graphs themselves, as JSON
ai-queue/operations/mode_runs/       what actually happened, per run
plans/                               numbered plan docs — the written record
plans/design/                        architecture and tier drawings
deploy/systemd/                      timer units — rendered, NOT installed
examples-tgd/                        gitignored; fixes there are not version-controlled
```

## Commands

```bash
python3 -m pytest orchestrator/tests -q                  # 1491 tests, ~32s
ruff check orchestrator/dashboard_api orchestrator/modes  # both clean
python3 -m orchestrator.graph_dashboard --port 9191      # the dashboard
./run_mcp_server.sh                                      # the MCP server (stdio)
python3 -m orchestrator.drain --dry-run                  # what would run, without running it
```

**Restart the dashboard after editing `dashboard_api/templates/graph_viewer.html`.**
`graph_viewer_html.PAGE` reads the template once, at import; a running
`:9191` keeps serving the copy it started with, so a reload in the browser
shows nothing changed. On Doug's machine the dashboard is a systemd *user*
unit since 2026-08-31 — `systemctl --user restart ai-pitlane` (logs:
`journalctl --user -u ai-pitlane -f`); do not start it by hand there, the
port is taken. Elsewhere, kill the `graph_dashboard --port 9191` process and
start it again. Learned the slow way on 2026-08-28, when a note-badge change
was "fixed" twice before anyone restarted the server.

**`ruff check orchestrator` is already red — 25 findings, none of them yours.**
20 are in `orchestrator/tests/`, 3 at the package top level and 2 in
`agents/plugins/`: 9×`F811`, 9×`F401`, 3×`F821`, 3×`E741`, 1×`F841`. Do not
treat that as something you broke, and do not fix it as a drive-by — file it.
`dashboard_api/` and `modes/` are clean; keep them that way.

---

## Nothing here runs unattended, and that is deliberate

Before you "helpfully" enable anything, read this. Plan `0002` settled it.

- **No systemd unit is installed.** `deploy/systemd/` renders a `.service` /
  `.timer` pair and `graph_triggers.py` renders `.path` units; **none of them
  are on any machine.** Verified 2026-09-01: `~/.config/systemd/user/` holds the
  dashboard unit (`ai-pitlane.service`), the legacy watchdog unit (present, not
  enabled) and unrelated units — **no ai-pitlane `.timer` or `.path` unit**.
- **No graph declares a `reconcile` trigger**, so the per-project opt-in that
  gates timer-driven dispatch is off everywhere.
- **Both paid-dispatch paths are therefore off.** Work runs when a human types
  `drain`, or presses Launch in the dashboard.
- **Most graphs cap spend at `$0.00` with `mode: hard`.** `autoloop`,
  `multivendor` and `testbed` sit at `$5.00`. Raising a cap spends real money.

Installing a timer, adding a `reconcile` trigger, or raising a budget cap are
**Doug's decisions**, not yours. Propose them; do not make them.

## The watchdog is being retired, and is half-gone

Do not build new work onto it. Plan `0002` holds the ledger, `0003` the
replacement.

| job | replacement | state |
|---|---|---|
| reconcile the queue | `ai-pitlane-drain.timer` | done |
| poll GitHub issues | `ai-pitlane-poll-issues.timer` | done |
| launch / abort a run | `run_launcher.py` + `dashboard_api/launch.py` | **done** (plan `0003`, Option E) |
| watch files | `.path` units from `graph_triggers.py` | rendered, never installed; `PathModified=` is not recursive |
| debounce, single-flight | coordinator lock + `Type=oneshot` | done by construction |

The watchdog is **deliberately not deleted** — `watchdog_control` still
starts and stops it, and removing it is its own change so there is never a
window where Launch is broken.

**There is no crash recovery.** `graph_runtime` has no resume path. An
interrupted run stays `status: running` forever; `drain --reap` marks it
failed but **requeues nothing**, so a stranded work-order still needs a human.
That is known and filed, not an oversight to fix in passing.

---

## Where to draw a diagram — the thing agents get wrong

**Do not draw architecture on the graph canvas.** Every node must be a
registered `(role, kind)` pair; `validate_graph()` rejects anything else, and
the runtime dispatches whatever survives. There is no note kind, no label,
nothing inert. An orphan node has in-degree 0 under Kahn's algorithm, so it
executes *early* and costs whatever its backend costs.

This has already happened: plan `0002` records a `claude_cli` node added to
`cc-v2-multilane` with **zero of the graph's 70 edges touching it**, which sat
third of 26 in execution order — a paid call with empty config, feeding
nothing, that looked like decoration.

**Draw it in a design doc instead.** A design doc is a markdown file in
`plans/design/` with ` ```mermaid ` fences in it. Nothing there runs.

| MCP tool | use |
|---|---|
| `list_design_docs` | what drawings exist |
| `read_design_doc` | `{slug}` → raw markdown |
| `write_design_doc` | `{slug, markdown}` → create or overwrite; accepts `dry_run` |

Slug is the filename stem, `^[a-z0-9][a-z0-9-]{0,79}$`. Rendered for humans at
`/design/<slug>`; the concept page is `/help/concepts/design`; plan `0005` is
the record. Without MCP, just write the file — that is the whole storage
format.

**Date every drawing and say what it was drawn against.** Prose drifts from
code. *Docs state; code proves.*

### Labelling a graph you already have

A design doc describes a system. To label *this* graph — name a tier, leave a
note next to the node it explains — use **annotations**, which live in
`graph.extensions["annotations"]` and are read and written with
`get_annotations` / `set_annotations`.

They are not nodes and cannot become nodes. `_topological_order()` walks
`graph.nodes`; an annotation is not skipped at run time, it is structurally
unreachable.

- A **note** is `{id, text, x, y, width?, color?}`.
- A **group** is `{id, label, members: [node_id], color?}` and carries **no
  geometry** — its rectangle is computed from its members, so a tier cannot
  drift from the nodes it names. Sending `x`/`y`/`width`/`height` on a group is
  rejected rather than ignored.
- Colours are named (`yellow` `blue` `green` `pink` `grey`), not hex.
- A group naming a deleted node is *pruned*, never an error — a cosmetic
  mistake must not make a project fail to load.

Never add a node to label something. Every node is executable and will be
dispatched.

---

## Traps that have already cost someone a day

**`when_target` gating is per *node*, not per *lane*.** An edge with
`when_target: null` is **always active**. A node skips only if it has at least
one gated incoming edge and none are active — so gating a router's first hop
does *not* gate the rest of that lane; the downstream nodes run anyway and
then trip `_validate_required_inputs` on the skipped one. A three-node lane
needs three gated edges from the router. `cc-v2-multilane` needed sixteen and
had none; it fired all five lanes on every work-order and still reported
`complete`. See `plans/design/cc-v2-multilane-lanes.md`.

`check_graph_wiring()` now catches this — both a router with no gates at all,
and a node reachable by exactly one gate that carries none of its own. **A
routing plugin must declare itself**: `role: router` counts by contract, and a
primitive sets `routes = True` on the class. If you write a routing primitive
and skip that attribute, it goes back to being silent.

**Staged specialists `rmtree()` the staging directory before writing.** If two
implementers run for one slice, the last one in topological order destroys the
first one's output — and the run still reports `complete`.

**A local model's window is set by the server, not the checkpoint — and
`max_tokens` comes off the top.** On a 24 GB card Qwen3.8-27B runs at 64K
and the 35B-class models at 32K (KV cache), while the old fixed
`max_tokens: 16000` reserved half of a 32K window before any input was
counted; vLLM refuses *prompt + max_tokens > window* with a 400 that the
old per-plugin `_call_vllm` recorded as `ConnectionError`. Since 2026-08-31
every local node (`gemma_local`, `gemma_staging`, `diff_aware_local_ai`,
`response_validator`) calls through `orchestrator/agents/local_llm.py`,
which budgets against the **model profile** recorded for the endpoint on
`/connections` (`connection_store.model_profiles`), and fails *before* the
call with a `context_overflow` halt when the input cannot fit **with a
usable reply** — "fit" has a floor (4,096 tokens for code) and a reply the
server cuts at `max_tokens` is refused, because `_parse_directions` drops an
unterminated section silently and would otherwise apply the rest.
`max_tokens: 0` means fit. Do not add a fifth private `_call_vllm`; do not hardcode a
window in a plugin — put it in the profile, or in the node's
`context_window` if it is truly per node. The setting to reach for is the
project default: `"defaults": {"thinking": "off"}` reaches every local node.

**`${slice_id}`, `${task_md_path}` and `${repo_path}` resolve from upstream
output** at execute time, on every string leaf of a node's config. Before
hardcoding an absolute path into a node, check whether an upstream plugin
declares that key in `output_schema()`.

**`${workspace}` resolves at graph-load time and points at *this* repo** — not
at the target repo a graph is working on. The two token phases are deliberate;
each pass ignores what it does not know.

**A run can report `complete` with nothing done.** `_final_status` consults
`NodeOutput.error` *and* plugins that declare failure by returning a value —
but verdicts are deliberately not consulted, because `file_output` returns
`verdict: blocked` on its ordinary success path.

**`@register` assigns `cls.kind`**, so a plain double-decorator corrupts the
second registration. Aliasing a plugin kind needs a registry-level alias map or
a thin subclass. This is why `implementer.claude_cli` keeps its misleading name
— it is a coding-agent CLI node with a Claude default.

**The unit renderer raises on trigger events it does not know.** Adding a new
trigger event without teaching `graph_triggers` about it crashes
`render_unit_files` for every graph using it. That has happened twice.

---

## House rules

**Answer with evidence.** A passing `ruff` proves nothing about whether the
dashboard serves a page or a node dispatches. Exercise the surface. Plan `0002`
records two claims that only fell over when checked rather than read —
`RuntimeMaxSec=` is a documented no-op under `Type=oneshot`, and a test that
"proved" the reboot guard stayed green when the guard was deleted.

**A guard that cannot fail is not a guard.** Before citing a test as evidence,
name the mutation that turns it red — and run it. S8 shipped 11 mutations
against the help site; two guards were proved *unable* to fail on the first
attempt and were rewritten.

**Generate documentation from the registry; never describe it in prose.** The
plugin reference once opened with *"The 22 plugins registered at startup"* when
there were 72. The plugin reference and the halt-category table are now
generated from `_REGISTRY` and `halt_classifier._RULES` at render time. Prose is
reserved for what a schema cannot say.

**Every new API route must be documented** in `/help/reference/routes` —
`test_every_api_route_is_documented` fails the suite otherwise. That guard is
deliberate.

**A feature needs a way in.** A route with no link, or an MCP tool whose
description does not say when to reach for it, is not shipped. A human path is
not an agent path: check both.

**Plan docs carry a status line and are never deleted.** Vocabulary in use:
`PLAN` · `PROPOSED` · `PARTIALLY BUILT` · `<OPTION> BUILT` · `COMPLETED`.
Correct a stale header rather than removing the doc — rejected alternatives are
the part that cannot be recovered from code. Open a new plan with "what already
exists (do not rebuild)" covering both this repo *and* the world, and a
**Prior art** section with links or an explicit line saying the search found
nothing.

**Search the vendor's own vocabulary, not just yours.** The design-surface
search missed n8n's answer until it searched *"sticky note"* and *"canvas
group"* rather than *"annotation layer"*.

**Never edit `ai-queue/operations/mode_runs/`.** It is the record of what
happened.

**Destructive MCP tools require `confirm=true`** (`delete_project`,
`delete_artifact`, `launch_project`). Mutating tools accept `dry_run`. Use it.

---

## Carried debt — known, deliberate, do not "fix" in passing

From `plans/sprint-ergonomics-1.md` and `0002`:

- 21 config properties remain undescribed, held by a named ratchet baseline in
  `test_schema_glossary.py`. They are plugin-specific names that belong in
  their own plugin, not the shared glossary.
- `autoloop` wires `reviewer.static_checks` downstream of a committing
  implementer, which structurally cannot judge it. Left deliberately; changing
  its gate is its own change.
- No reviewer plugin runs a target repo's test suite against a *committed*
  change. `testbed` uses a `python_script` node instead.
- `examples-tgd/` is gitignored, so fixes made there are not version-controlled.
- 766 of the run directories under `mode_runs/` are test artifacts — fixed at
  source in `e87ddbd`, but the existing ones remain, awaiting Doug's word.
- `examples-tgd/sprint-1x-tenant-ai` and `sprint-phone-com-integration` both
  have a `role: router` with zero gated outgoing edges. The wiring check names
  them, and the runtime already refuses them loudly, but that directory is
  gitignored so a fix cannot be version-controlled.
- 16 of 37 `cc2-*` artifacts staged in `gdx_dispatch/ai-queue/staged/` carry the
  wrong `specialist_kind`, from before `cc-v2-multilane` was gated. The graph is
  fixed; those artifacts are not, and regenerating them costs real runs.
