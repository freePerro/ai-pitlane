# AI Pitlane

**Graph-based AI pipelines. Swap any node, run any model — including local LLMs.**

A local-first runtime for composing AI and coding agents as validated DAGs.
A node is `{id, role, kind, config}`; an edge says what feeds what. The
backend behind any node is a field you can change — Claude, Codex, a local
model — so swapping vendors never touches an edge.

It ships with a browser dashboard, a one-shot queue drainer, an MCP server
for AI clients, and starter graphs. **Nothing runs unattended and nothing
spends money unless you say so**: every shipped graph launches from a
button, and most cap paid spend at `$0.00`.

Grounded 2026-08-30 against the code on the `design-surface` branch. Where
this file and the code disagree, the code wins.

![AI Pitlane dashboard showing the active cc-v2-alembic graph, palette, runbar and inspector.](assets/dashboard.png)

## Contents

- [Highlights](#highlights)
- [What you can build with it](#what-you-can-build-with-it)
- [Install and set up](#install-and-set-up)
- [How to use](#how-to-use)
- [Starter graphs](#starter-graphs)
- [Repository layout](#repository-layout)
- [Drawing the architecture](#drawing-the-architecture)
- [Validation](#validation)
- [Where to read more](#where-to-read-more)

## Highlights

- Visual DAG editor backed by validated project-graph JSON.
- Registry of 8 roles and ~80 plugin kinds — supervisors, scanners,
  implementers, reviewers, routers, halt detectors, budget enforcers and
  DAG primitives (foreach, collect, work-order picker, …).
- Local-model workflows (`gemma_local` on vLLM, an optional llama.cpp
  `local_5060` endpoint) beside paid vendors (`claude_cli`, `codex`, OpenAI
  and Cerebras specialists) in the same graph.
- Budget enforcers on every project; paid calls are refused, not merely
  logged, when a cap is hit or the spend tracker is unreachable.
- Work-order loop: drop a markdown file in a repo's queue, a graph picks it
  up, commits to that repo, and stops at a draft PR.
- Red Team graph that scans selected files, verifies findings locally and
  writes a markdown report.
- MCP stdio server (124 tools) so an AI client can inspect, edit, launch and
  monitor graphs without the browser.
- Design docs — markdown with mermaid — rendered at `/design`, kept off the
  executable canvas on purpose.

## What you can build with it

AI Pitlane is useful as a production runner, but it is also a local lab for
composing different kinds of agent work:

- **Repeatable coding pipelines**: turn a work-order into a graph that picks
  the task, writes the prompt, implements, checks, classifies failure and
  writes status.
- **Specialist lanes**: build separate paths for migrations, tests, APIs,
  frontend polish, docs, red-team review or any other recurring craft.
- **Model bakeoffs**: run the same workflow through Codex, Claude, local vLLM
  models or other backends without rewiring the graph.
- **Creative review rooms**: send an idea through different lenses — architect,
  skeptic, stylist, security reviewer, product reviewer — and synthesize what
  comes back.
- **An idea wind tunnel**: score a proposal for feasibility, cost, risk,
  implementation shape and delight before committing to a build.
- **A software studio board**: treat each node as a station in a production
  line — draft, critique, revise, validate, package, report.
- **Living design docs**: keep architecture drawings, rejected alternatives and
  "what we believed then" notes in `/design`, away from the executable canvas.
- **Agent debugging microscopes**: inspect every node's inputs, outputs,
  duration, errors and budget state after a run.
- **Programmable orchestration**: let an AI client use the MCP/API surface to
  create, inspect, annotate and monitor graphs without driving the browser.

---

## Install and set up

### Requirements

| need | why |
|---|---|
| **Python 3.11+** | `pyproject.toml` floor; CI runs 3.11 and 3.13, this machine runs 3.14 |
| **git** | graph saves auto-commit, and implementers commit to target repos |
| **Linux with a systemd user session** (recommended) | ▶ Launch runs each run in a transient `systemd-run --user` unit so Abort kills the whole process tree. Without one it falls back to a plain process group and says so |

Two runtime dependencies: `watchfiles` and `requests`. Adding a third is a
decision, not a convenience.

### 1. Install

```bash
git clone https://github.com/freePerro/ai-pitlane.git
cd ai-pitlane
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"      # runtime deps + pytest, ruff, pyright
```

`-e` matters: the package resolves its workspace (`ai-queue/`, project
graphs, run records) relative to the checkout, so run everything from the
repo root.

### 2. Verify

```bash
.venv/bin/python -m pytest orchestrator/tests -q     # 1678 tests, ~35 s, no network, no model
.venv/bin/python -m orchestrator.drain --dry-run     # reports what a queue run would do; changes nothing
```

The suite stubs every subprocess and model call, so it passes on a machine
with no vendors installed at all.

### 3. Start the dashboard

```bash
.venv/bin/python -m orchestrator.graph_dashboard --host 127.0.0.1 --port 9191
# or simply:  .venv/bin/python -m orchestrator
```

Open <http://127.0.0.1:9191>. It binds to loopback; there is no auth, so do
not put it on a public interface.

| page | what it is |
|---|---|
| `/` | the graph editor: palette · canvas · inspector · runbar |
| `/help` | in-app docs — concepts, tutorials, runbooks, generated plugin and route references |
| `/connections` | vendor logins, API keys, local endpoints and target repositories — and whether each one works |
| `/design` | architecture drawings from `plans/design/` |

**After editing `orchestrator/dashboard_api/templates/graph_viewer.html`,
restart the server.** The template is read once at import, so a browser
reload shows nothing changed.

### 4. Optional backends

The `default` graph runs supervisor → implementer → reviewer with free,
local plugins only. Each backend below is needed only by the node kinds
that use it; the dashboard's `/connections` page and the MCP `system_health`
tool report which are up.

| backend | used by | how to provide it |
|---|---|---|
| **vLLM / OpenAI-compatible server on `127.0.0.1:11440`** | `implementer.gemma_local`, `gemma_staging`, most local reviewers | run vLLM (or any `/v1/chat/completions` server) on port 11440; the URL is a per-node `vllm_url` config field |
| **llama.cpp server on `127.0.0.1:11441`** (`local_5060`) | Red Team scout, `local_5060` kinds | `cd infra/local_5060 && docker compose up -d` — CUDA image, GPU device `1` by default; `LOCAL_5060_GPU=0` overrides. See `infra/local_5060/README.md` |
| **`claude` CLI** | `implementer.claude_cli` | install Anthropic's CLI and log in with it; the orchestrator reads its status via `claude auth status` and never touches its credentials |
| **`codex` CLI** | `implementer.codex*` kinds | install OpenAI's CLI and `codex login` |
| **`gh` CLI** | GitHub issues → work-orders, cloning repos from `/connections` | `gh auth login` |
| **LiteLLM proxy on `127.0.0.1:4000`** | `budget_enforcer.litellm` — **paid** calls only | optional. Free calls (`estimated_cost_usd <= 0`) never consult it; a paid call with the proxy down is **refused**, not allowed |

### 5. Keys and connections

Plugins that hit an HTTP vendor name an environment variable
(`api_key_env`) rather than holding a key, so a graph can be committed and a
key cannot. Set keys either way:

- **In the browser** — `/connections` → *Set secret*. Written to
  `~/.config/ai-pitlane/secrets.env`, mode `600` in a `700` directory,
  outside the repo. Values are never read back to the page; it reports only
  *set* and a length. Loaded into the environment when the orchestrator
  starts, so every node subprocess inherits them.
- **In the shell** — `export ANTHROPIC_API_KEY=…` before starting the
  dashboard or `drain`.

| variable | needed by |
|---|---|
| `ANTHROPIC_API_KEY` | `implementer.claude_cli` when not using the CLI's own login |
| `OPENAI_API_KEY` | `vue_specialist`, `sql_specialist`, `reviewer.security_focused` |
| `CEREBRAS_API_KEY` | `implementer.c_specialist` |

Nothing is required for the local-only starter graphs.

### 6. Environment variables the orchestrator itself reads

| variable | default | effect |
|---|---|---|
| `ORCHESTRATOR_WORKSPACE_ROOT` | the checkout | where `ai-queue/` lives |
| `ORCHESTRATOR_STATE_ROOT` | `<workspace>/ai-queue/operations` | move projects, runs and snapshots elsewhere |
| `AI_PITLANE_CONFIG_DIR` | `~/.config/ai-pitlane` | where `secrets.env`, connections and repositories are stored. Checked before `XDG_CONFIG_HOME` on purpose, so relocating ours does not blind `gh` |
| `ORCHESTRATOR_GRAPH_AUTOCOMMIT` | `1` | `0` disables the git commit made on every graph save |

The full list, with the unit files and file layout, is at
`/help/reference/env` on a running dashboard.

---

## How to use

### Your first run — nothing paid, nothing installed

1. Start the dashboard (above) and open <http://127.0.0.1:9191>.
2. The project dropdown defaults to **Default (local-only, zero budget)**:
   `supervisor.deterministic_python → implementer.gemma_local →
   reviewer.local_ai`, both budget enforcers at `0`.
3. Press **Preview launch**. It lists the nodes, warnings, scan targets and
   the target repo before anything runs.
4. Press **▶ Launch**. The runbar shows `running · <run_id> · <elapsed>s`
   and nodes light up as they go: pulsing green outline = running, solid
   green = complete, red = failed, grey = skipped (a router chose another
   branch).
5. Click a finished node to see its duration and one-line result in the
   inspector.
6. **Abort** stops the run's whole process tree — including any vendor CLI
   still billing underneath it.

With no vLLM on `:11440` the implementer node fails with a structured error
and the run reports `failed`; that is the expected outcome and it costs
nothing. Every run is recorded under
`ai-queue/operations/mode_runs/<run_id>/state.json` with per-node outputs —
the dashboard only reads that file. **Never edit that directory by hand**;
it is the record of what happened.

### Build or change a graph

- **New project** in the palette creates a blank graph seeded with one
  supervisor, a `manual` trigger and both budget caps at zero. Free plugins
  run under those caps; paid ones are refused until you raise them.
- **Drag a kind** from the palette onto the canvas; drag from one node's
  right handle to another's left handle to add an edge. Layout saves as you
  go (and auto-commits).
- **Click a node** for the inspector: *Node* (id, role, kind), *Config*
  (a form rendered from the plugin's `config_schema()`), *Metadata*, *UI*.
- **Click empty canvas** for project settings: budget, triggers, defaults
  such as `repo_path` and `work_orders_dir`.
- The **graph check** card runs `validate_graph()` and the wiring check —
  ungated routers, unreachable lanes, missing required config — and links
  each issue to the node.
- Graphs are plain JSON in `ai-queue/operations/projects/<name>.graph.json`;
  editing the file is equivalent to editing in the browser.

**Every node executes.** There is no note or label kind; an orphan node has
in-degree zero and runs *early*, costing whatever its backend costs. To
label a graph use **annotations** (notes and member-computed groups, in
`graph.extensions["annotations"]`); to draw architecture, write a design
doc. See [Drawing the architecture](#drawing-the-architecture).

**Gating is per node, not per lane.** A router gating its first hop does not
gate the rest of that lane — every node in the lane needs its own
`when_target` edge. The wiring check catches this; read the error.

Walkthroughs with screenshots-in-prose live at `/help/tutorials/build-graph`
and `/help/tutorials/target-repo`.

### Point a graph at a repository and give it work

This is the loop the `autoloop`, `testbed` and `gdx-dispatch` graphs run.

1. **Have somewhere expendable** — any git repo you are willing to
   `git reset --hard`, because an implementer will commit there.
2. **Set the project's defaults** (click empty canvas, or edit the JSON):

   ```json
   "defaults": {
     "repo_path":       "/abs/path/to/target-repo",
     "work_orders_dir": "/abs/path/to/target-repo/work-orders"
   }
   ```

   Absolute paths, or `~/…` — a leading tilde expands to your home directory
   when the graph loads, so a committed graph never carries a username. They
   reach every node: the picker reads from there, the implementer commits
   there, and the orchestrator's own tree stays untouched.
3. **Write a work-order.** Copy `ai-queue/work-orders/TEMPLATE.md` into
   that directory, or press **New work-order** in the runbar, which writes
   one file from the template into the configured directory. A work-order
   is markdown with frontmatter:

   ```markdown
   ---
   slice_id: wo-001-short-name
   status: pending          # born `draft`; nothing is queued until you set pending
   priority: 100            # lower runs earlier; ties break on filename
   depends_on: []
   slice_type: python
   ---
   # WO-001 — one line saying what this changes
   ## Goal · ## Acceptance criteria · ## files_in · ## research_first · ## out_of_scope
   ```

   `files_in` paths are inlined from the target repo so the agent sees real
   code. The format is documented at `/help/reference/work-order`.
4. **Launch** from the dashboard, or from a terminal:

   ```bash
   .venv/bin/python -m orchestrator.drain --dry-run   # what would run
   .venv/bin/python -m orchestrator.drain             # run one eligible slice, then exit
   .venv/bin/python -m orchestrator.drain --reap      # mark runs failed whose process is provably gone; requeues nothing
   ```

   `drain` takes the coordinator lock, so it cannot race the dashboard; if
   the lock is held it exits 0 and does nothing.
5. **Check where the commit landed**: `git log --oneline -3` in the target
   repo. Undo with `git reset --hard && git clean -fd` there.

**GitHub issues as work-orders.** `python -m orchestrator.poll_issues
--dry-run` shows which open issues on the project's configured repo would
become work-orders (label-gated per graph; needs `gh`).

**There is no crash recovery.** An interrupted run stays `status: running`
until `drain --reap` marks it failed, and its work-order still needs a human
to set back to `pending`. Known and filed.

### Turn on a paid vendor

Every project ships with both caps at zero; raising one spends real money.

1. Set the key (`/connections` or `export`) and confirm the vendor shows
   *connected* there.
2. Click empty canvas → budget, or edit the project JSON:

   ```json
   "budget": {
     "daily_usd_cap": 1.0, "mode": "hard",
     "enforcers": [
       {"kind": "litellm",        "config": {"daily_usd_cap": 1.0, "mode": "hard"}},
       {"kind": "claude_counter", "config": {"max_dispatches_per_day": 10}}
     ]
   }
   ```

   Either mode refuses the call at the cap and records it as the node's
   error; `soft` additionally names the configured `fallback_kind` in that
   error for a router or a human to act on — nothing is re-dispatched for
   you. The `litellm` enforcer needs the proxy on `:4000` to know the running
   spend — with it down, paid calls are refused.
3. Add the paid node (`implementer.claude_cli`, `codex`, a specialist) and
   launch. Full tutorial: `/help/tutorials/enable-paid`.

### Use it from an AI client (MCP)

The stdio MCP server exposes the same surface as the dashboard — projects,
nodes, edges, templates, launch, runs, artifacts, plugins, design docs.

```bash
./run_mcp_server.sh                                   # or: .venv/bin/python -m orchestrator.mcp_server

# register with Claude Code
claude mcp add -s user ai-pitlane -- "$PWD/.venv/bin/python" -m orchestrator.mcp_server
```

A generic client config is at `infra/mcp/ai-pitlane.mcp.json`; the tool
list, resources and conventions are in `infra/mcp/README.md`. Mutating tools
accept `dry_run`; destructive ones (`launch_project`, `delete_project`,
`delete_artifact`, `restore_graph_snapshot`) require `confirm: true`.

### Running unattended — off by default, on purpose

`deploy/systemd/` renders `ai-pitlane-drain.timer` (runs one slice a minute)
and `ai-pitlane-poll-issues.timer` (issues → work-orders every two minutes).
**None are installed on any machine**, and the drain timer passes
`--require-opt-in`, which skips any graph that does not declare

```json
{"event": "reconcile", "metadata": {"interval_s": 60}}
```

in its `triggers`. No shipped graph declares one, so installing the timer
today starts nothing. Installing a unit, adding a `reconcile` trigger or
raising a budget cap each turn a computer into something that spends money
without being asked — treat them as decisions. Install/uninstall steps are in
`deploy/systemd/README.md`.

The older long-running watchdog (`python -m orchestrator.watchdog`,
`infra/systemd/user/`) is being retired: Launch, Abort and status no longer
need it (`plans/0003`). It is still present so nothing breaks in the
meantime; do not build new work on it.

---

## Starter graphs

Tracked in `ai-queue/operations/projects/`. Switch with the project dropdown
or `set_active_project` over MCP.

| project | what it does | paid cap |
|---|---|---|
| `default` | supervisor → local implementer → local reviewer; the first-run graph | `$0` hard |
| `blank` | one placeholder supervisor on an empty canvas | `$0` hard |
| `red_team` | scan a chosen target, verify findings locally, write `ai-queue/red_team/findings.md` | `$0` hard |
| `plugin_demo` | visual reference for the dashboard's router and config widgets | — |
| `autoloop` | drop a work-order, walk away: picker → implementer → checks | `$5` hard |
| `testbed` | the same loop against a repo that is not this one | `$5` hard |
| `multivendor` | Claude, Codex and a local model in one graph | `$5` hard |
| `gdx-dispatch`, `cc-v2-*`, `cgr-*`, `llm-stack-*` | Doug's working graphs; read them as examples of gating, foreach and consensus wiring | `$0` hard |

Runtime outputs are gitignored: runs, snapshots, templates, node sessions,
the active-project pointer and generated Red Team findings.

## Repository layout

```text
orchestrator/graph_schema.py         ProjectGraph · Node · Edge · validate_graph()
orchestrator/modes/graph_runtime.py  execution order, gating, budgets
orchestrator/agents/__init__.py      the registry — roles and kinds
orchestrator/agents/plugins/         one file per plugin
orchestrator/dashboard_api/          one module per HTTP surface; templates/ holds the UI
orchestrator/graph_dashboard.py      the stdlib HTTP server (port 9191)
orchestrator/mcp_server.py           the MCP server
orchestrator/drain.py                run one slice and exit
orchestrator/poll_issues.py          GitHub issues → work-orders and exit
orchestrator/run_launcher.py         launch / abort / status without a daemon
orchestrator/watchdog/               the daemon being retired
orchestrator/tests/                  the suite
ai-queue/operations/projects/        the graphs, as JSON
ai-queue/operations/mode_runs/       what actually happened, per run — never edit
ai-queue/work-orders/                this repo's own queue, and TEMPLATE.md
plans/                               numbered plan docs — the written record
plans/design/                        architecture drawings (markdown + mermaid)
deploy/systemd/                      timer units — rendered, NOT installed
infra/local_5060/                    optional llama.cpp container
infra/mcp/                           MCP client config and tool list
infra/systemd/user/                  the legacy watchdog unit — not installed
examples-tgd/                        gitignored private example graphs
```

`AGENTS.md` (and `CLAUDE.md`, a symlink to it) is the briefing for any agent
working in this repo: the traps, the house rules and the carried debt.

## Drawing the architecture

Diagrams live in `plans/design/*.md` as markdown with ` ```mermaid ` fences,
rendered at `/design/<slug>` on the dashboard and reachable over MCP with
`list_design_docs` / `read_design_doc` / `write_design_doc`. Without MCP,
just write the file — that is the whole storage format.

They are deliberately *not* drawn on the graph canvas: every node there is a
registered `(role, kind)` the runtime will dispatch, so a node added as a
label costs money on every run. Date every drawing and say what it was drawn
against; prose drifts from code.

## Validation

```bash
.venv/bin/python -m pytest orchestrator/tests -q                     # 1678 passed, ~35 s
ruff check orchestrator/dashboard_api orchestrator/modes               # both clean under ruff 0.15.x — keep them that way
ruff check orchestrator                                                # 25 known findings, all filed; do not fix in passing
.venv/bin/python -m pyright
```

The ruff numbers are held at **ruff 0.15.8**. A fresh `pip install -e ".[dev]"`
pulls 0.16, whose new rules (`I001`, `UP0xx`, `FURB`, `ISC`) add findings
that have not been triaged; they are not yours either.

CI (`.github/workflows/tests.yml`) installs the package and runs the suite on
Python 3.11 and 3.13. It calls no model and holds no credential.

Guards worth knowing: every API route must be documented at
`/help/reference/routes` or `test_every_api_route_is_documented` fails; the
plugin and halt-category references are generated from the registry at
render time, never written by hand; `AGENTS.md` and `CLAUDE.md` are asserted
identical.

## Where to read more

- `/help` on a running dashboard — concepts (graph, config, vendors, target
  repo, sessions), tutorials (first run, build a graph, target repo, enable
  paid), runbooks, and the generated plugin, route, halt and work-order
  references.
- `plans/0002` what starts and finishes work · `plans/0003` the launch
  button without a daemon · `plans/0004` what counts as done ·
  `plans/0005` the design surface.
- `plans/design/pitlane-architecture.md` for the drawing of the whole thing.

## License

Apache License 2.0 — see [LICENSE](LICENSE) and [NOTICE](NOTICE).
Copyright 2026 freePerro.
