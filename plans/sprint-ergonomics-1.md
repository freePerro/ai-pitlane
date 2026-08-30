# Sprint ERG-1 — Node ergonomics + multi-vendor proof

**Status:** S0–S5 COMPLETE · S6 (per-node sessions) COMPLETE · S7 (external target repo) COMPLETE · S8 (docs) COMPLETE · S9 (work queue) COMPLETE · S10 (connections) COMPLETE · S11 (add a connection) COMPLETE · S12 (repositories + push/PR) COMPLETE · S13 (merge node) COMPLETE · CQ-2 definition MET (both paths proven live)
**Date:** 2026-08-25
**Repo:** `ai-pitlane` — private working copy at `github.com/freePerro/ai-pitlane-private`; the public release is `github.com/freePerro/ai-pitlane`
**Predecessor:** CQ-1 (8/8 closed) · CQ-2 (`PROPOSED`, superseded in part here)
**Driver:** Doug — *"the nodes where not very user friendly"* and *"they almost
need some kind of auto attribute when the nodes connect to make it work
friendly."*

## Scope

Make a node carry only what is about its job, by adding an inheritance layer
and letting nodes declare what they emit; then prove the framework is
genuinely vendor-neutral.

## Result

**779 tests → 933.** Eighteen commits, each with its own red-proof.

| slice | what landed | tests |
|---|---|---|
| S0 | Graph-corpus guard; caught two invalid roles on first run | 807 |
| S1 | `project.defaults` + `effective_config()` — the inheritance layer | 825 |
| S2 | `output_schema()` — nodes declare what they emit | 837 |
| S3 | `check_graph_wiring()` — unresolvable `${token}` caught while drawing | 853 |
| S4 | Shared config glossary + `x-infra`; 150 undescribed properties → 21 | 864 |
| S5 | CLI implementer *proved* vendor-neutral (partial — see halt) | 872 |
| CQ-2 | Watchdog now watches `ai-queue/work-orders/` | 879 |
| CQ-2 | `halt_classifier` — labelled halts | 903 |
| CQ-2 | `autoloop` graph + primitives finally inherit defaults | 908 |
| CQ-2 | A failing agent fails the run (was reporting complete) | 913 |
| CQ-2 | Halts labelled from **this run**, not just the beacon | 918 |
| S5 | `codex_cli` — second vendor, different commit contract | 930 |
| S5 | `multivendor` graph — three vendors, one DAG | 933 |

**The measured win.** `cc-v2-multilane` went from **115 node config keys to
65**; `validator_fastapi` from **9 keys to 3**, and its remaining three are
`protocol_id` plus two dataflow tokens that S2 now auto-attributes. Migration
ran behind an equivalence gate that computes every node's effective config
before and after and refuses to write on drift — it earned its place by
rejecting the first attempt twice.

## S5 — unblocked and complete

The halt is resolved. Doug approved upgrading the Codex CLI; `sudo npm i
-g @openai/codex@latest` took it from **0.114.0 to 0.149.1**, and the
verify-before-you-build step immediately earned its keep.

**Codex does not commit.** `codex exec --approve-for-me` edits the
working tree and stops. Claude Code's CLI commits its own work, so
`claude_cli` treats "a new commit appeared" as the success signal —
pointing it at Codex would have failed every successful run with the work
sitting there uncommitted. `implementer.codex_cli` commits what the agent
left behind instead. **The difference is the commit contract, not the
vendor.**

Two further facts pinned as tests: **the exit code is not the success
signal** (codex exec exits 0 on an unsupported-model error and on an
unknown argument), and 0.149 **removed `--full-auto` from `exec`** in
favour of `--approve-for-me`, so the default argv is guarded against
further drift.

`multivendor.graph.json` runs three implementer kinds in one DAG, chosen
per work-order by `frontmatter_router` + `when_target` edges. Proven live,
same graph twice:

| work-order | lane that ran | others | result |
|---|---|---|---|
| `vendor: codex` | `impl_codex` | skipped | commit `0b72510`, file written by Codex |
| `vendor: claude` | `impl_claude` | skipped | commit `0ca892e`, file written by Claude |

The local vLLM lane is wired identically and validates, but is not
exercised — nothing listens on 11440 today.

**Still open, and Doug's:** `implementer.claude_cli` and `codex_cli` both
run in `_REPO_ROOT` and have no target-repo parameter, so a demo against
an *external* repository still needs `Implementer.run()` to carry
`execution_context` — a protocol change across 18 implementers, recorded
rather than built.


## CQ-2 progress

The loop's finish line is *"drop a work-order in `ai-queue/work-orders/`, walk
away, come back to a green commit or a labeled halt."* Nothing watched that
directory — `DEFAULT_EVENT_SOURCES` named four exact files and both predicates
compared by exact equality. `work_orders` is now a watched directory source,
with exact-file matches still resolved first and a trailing-slash prefix so
`work-orders-archive` cannot be mistaken for `work-orders`.

**Next, and unblocked:** CQ-2 S2's `halt_classifier` — the plugin that turns a
failed run into a labeled halt with `{category, severity, retryable}`. That is
the second half of the finish line and needs nothing from outside this repo.

## S6 — per-node sessions: continuity by choice, usage you can see

Driver: Doug, 2026-08-25 — *"What we need is the option for it to be
conversational continuity or not… We also need a way to keep track of how
much context it has used and what model it is using."*

Follows S5b's per-node standing instructions. Those gave a node its own
*rules*; this gives it its own *memory* and a meter.

**`session_mode` is `stateless` by default**, which is what every node did
before this existed. `continue` makes a node resume its own conversation
across runs. It is per-node and opt-in because the trade is real in both
directions: a node working the same area repeatedly benefits from
remembering, and a node running unrelated one-shot tasks is harmed — context
grows every run until it crowds out the task. `reset_session` is the way out
when a continued conversation goes bad.

**One mechanism serves both asks.** `claude -p --output-format json` returns
the session id, the model, the context window and the token usage in a single
payload, so continuity and telemetry come from the same call.

### What the two vendors can actually tell us

Measured, not assumed — the shapes are not interchangeable and neither could
have been guessed from the other:

| | Claude Code 2.1.241 | Codex 0.149.1 |
|---|---|---|
| resume | `--resume <id>` (a flag) | `exec resume <id> <prompt>` (a subcommand) |
| telemetry | `--output-format json` | `--json` (JSONL events) |
| model | `modelUsage.<m>.canonicalModel` | **absent** — read off our own argv |
| context window | `modelUsage.<m>.contextWindow` | **absent** |
| occupancy | `usage.input + cache_read + cache_creation` | **not derivable** |
| cost | `total_cost_usd` | **absent** |

The occupancy row is the one that matters. Codex's `turn.completed` usage is
*cumulative*, not a window snapshot — its own issue tracker says so:
*"the cumulative numbers grow across API calls and quickly exceed the context
window size (e.g. 6.9M cumulative input_tokens against a 272K window)"*
([openai/codex#17539](https://github.com/openai/codex/issues/17539)).
So a Codex node reports **consumption** and says plainly that occupancy is
unavailable, rather than drawing a bar that would read as "plenty of room".
Same rule as `transcriptState`'s `unknown`: never guess.

### The vendor guard, and the regression that proved it necessary

`--output-format json` was appended unconditionally in the first cut. The
existing suite went red immediately: both agent nodes offer *the other
vendor* in their `cli_cmd` dropdown, plus a `/bin/sh -c` stand-in, and for the
shell case the flag lands in `$0`. Each node now checks the command's shape
(`_is_claude_print`, `_is_codex_exec`) before adding anything, and says
"unavailable" with a reason when it cannot measure.

### Two dead ends closed

Both vendors delete old conversations, and a stored id outlives them:

    $ claude --print --resume <gone-id> "hi"
    No conversation found with session ID: <gone-id>        # rc=1

    $ codex exec --json resume <gone-id> "hi"
    Error: thread/resume failed: no rollout found for thread id <gone-id>

A node parked on `continue` would fail every run until a human noticed. Both
now drop the stale id and retry once as a fresh conversation, logging it and
flagging `recovered_from_stale_session` in the result.

### Where it shows up

`ImplementerResult.session` (additive, `None` for every implementer that does
not measure) → `state.json` → `/api/runs/<id>/nodes` → a **Session** card in
the node inspector: model, a context bar, continuity state, cost, turns.
Screenshots in `plans/evidence/`.

### Tests

966 → 1009 (+43). Eleven guards were broken on purpose and each went red,
including two that were not guards at first: every plugin-level test supplies
`beacon_state` by hand, so deleting `"node_id": node.id` from the runtime left
them all green. A run-level test that executes a real graph replaced them.

## S7 — a repo to point at

Driver: Doug, 2026-08-25 — *"Lets start a new private repo for testing that
we can connect it to."*

a private scratch repository — a small Python package
with a real 24-test suite and three work-orders in the picker's frontmatter
shape. It exists because ai-pitlane's own repo is the wrong place to test
agent nodes: a run that goes wrong commits into the engine you are debugging.
Recovery over there is `git reset --hard origin/main`.

### What was actually missing

Less than the record claimed. `ExecutionContext(target_repo=...)` already
existed, scanners already honoured it, `work_order_picker` already took and
emitted `repo_path`, and the runtime already spread trigger metadata into
`beacon_state`. The only real gap was that the two CLI implementers ignored
all of it and hardcoded `_REPO_ROOT`. The earlier note calling this "a
protocol change across 18 implementers" was wrong — there is one call site,
`plugin.run(task_md_path, beacon_state)`, and `beacon_state` is the channel.

### One resolver, five callers

Three implementers had each rolled their own `repo_path` validation, and the
differences were real: `gemma_local` commits, so it needs a git working tree
and can default to the platform repo; `gemma_staging` and the staged
specialists write into `<repo>/ai-queue/staged/`, never commit, have no
default, and must accept a directory that is not a repository at all.
`agents/target_repo.py` keeps both contracts and names them per caller.
Collapsing them would have given `gemma_staging` a default it never had —
the same trap as the ERG-1 hoisting drift. All five now share it; zero
hand-rolled copies remain.

### The bug only a live run could find

The first live run against the testbed produced a **false negative**: the
agent added the tier, took the suite from 24 tests to 26, and made exactly
one correct commit — and the graph reported `failed`, *"no new commits after
dispatch"*.

`project.defaults` feeds `effective_config`, which is **node config**. The
picker's schema accepts `repo_path`, so the picker read the testbed's
work-orders correctly. `beacon_state` was built from trigger metadata alone,
so the implementer never saw it, fell back to `_REPO_ROOT`, watched
ai-pitlane's unchanged HEAD, and called correct work a failure. Nothing in
1025 tests could see it, because every test supplied `beacon_state` by hand.

The runtime now seeds `beacon_state["repo_path"]` from `project.defaults`,
through the same `${workspace}` token pass `effective_config` uses — without
which autoloop's literal `"${workspace}"` default would have reached an
implementer and been refused as not-absolute. Trigger metadata still wins, so
a launch-time override still overrides.

### A second thing the run found

`reviewer.static_checks` cannot judge a committing node: it validates a
**staging directory**, and returned *"no upstream dict with slice_id+repo_path
found"*. The `testbed` graph uses a `primitive.python_script` gate that runs
the target's own suite and reports `ok=false` when it is red — the word
`graph_runtime` already reads to fail a node. **`autoloop` has the same
mis-shaped node and is not fixed here** (carried below).

### Evidence

Run `graph-20260825T183105060172Z-p286419`, status `complete`: picked
`wo-002-reorder-report`, committed `5e49a4f` in the testbed, suite 24 → 27
green, halt signal `None`. Telemetry from S6 on the same run —
`claude-opus-5`, 47.9% of a 1,000,000 context window, $1.47 across two runs.
ai-pitlane's own HEAD never moved.

### Tests

1009 → 1033 (+24): 21 new, plus 3 the existing `test_graph_corpus.py` sweep
picked up automatically because it is parametrized over the project graphs
and `testbed.graph.json` is now one of them. Nine guards broken on purpose,
all red — including one
whose failure message reproduces the live bug verbatim (*"no new commits
after dispatch"*), and one run-level test standing in for four helper-level
ones that would have stayed green.

## S8 — the help site, and what it should never contain

Driver: Doug, 2026-08-25 — *"Lets update the help section and include full
documentation in there."*

Every feature built in S5b, S6 and S7 was undocumented. So was
`work_order_picker`, `python_script`, `codex_cli`, the halt categories,
`project.defaults`, the two token phases, and eight API routes.

**The plugin reference opened with "The 22 plugins registered at startup."
There are 72.** That is the whole lesson of this slice: prose about a
registry loses, every time. So the plugin reference and the halt-category
table are now *generated* — from `_REGISTRY` and from `halt_classifier._RULES`
respectively, at render time. A plugin added tomorrow documents itself, and
the S6/S7 config keys are documented without anyone writing a sentence about
them, because their schemas describe themselves.

The generator applies `enrich_config_schema`, the same glossary pass the node
editor uses, so a field is described identically in the docs and in the form
you fill in. Found by a test: an earlier draft read the raw schema and
rendered 130 fields "undescribed" that the editor describes fine.

Prose is now reserved for what a schema cannot say. Six new **Concepts**
pages — graphs and roles, config resolution and the two token phases, target
repo, node sessions, standing instructions, vendors — plus a work-order
reference, a target-repo tutorial, and two runbooks for failures this sprint
actually hit. 13 pages to 23.

### Guards

`test_help_html` grows from 6 tests to 20. Eleven mutations were run and all
eleven went red — a plugin dropped from the page, the stated count going
stale, a halt category omitted, the page claiming a non-retryable category is
retryable, a dead internal link, an API route shipped undocumented, a page
filed under a category the sidebar does not render, the glossary no longer
reaching the docs, and a generator that raises.

Two guards were **proved unable to fail on the first attempt** and rewritten:
one checked the whole page for config key names, so deleting `session_mode`
from `claude_cli` left it green because `codex_cli` declares the same key —
it is now scoped to each plugin's own section. The other matched the sentence
*explaining* the plumbing pill rather than a marked field.

## S9 — a queue you can predict, and a form to fill in

Driver: Doug, 2026-08-25, on the mtime fact written down in S8 — *"this
should be fixed and a template made for doing work orders."*

**The picker sorted by file modification time.** Not visible in a directory
listing, never set deliberately, and rewritten by `git reset --hard`, `git
checkout`, a rebase and most editors. A reset was observed reordering a queue
so `wo-002` ran ahead of `wo-001` — which is how it was found: the run was
correct and the queue was not the one anybody had written.

Now `priority` (default **100**, lower first) then **filename**. Both visible,
both stable across every git operation, both chosen by a person. The default
sits at 100 rather than 0 so a slice can be pulled forward as easily as
pushed back.

### A silent bug found while writing the fixtures

`depends_on: ["wo-001"]` — ordinary YAML, and what most people write — parsed
as the string `'"wo-001"'`, quotes included. It matched no `slice_id`, so the
dependency was never satisfied and the slice **simply never ran**, with
nothing said. The frontmatter parser now strips one layer of matching quotes.

### The template

One constant, `WORK_ORDER_TEMPLATE`, used by three things that would
otherwise drift: the shipped `TEMPLATE.md` in each work-orders directory, the
generated help page, and the dashboard's **+ New work-order** button. The
picker now skips `TEMPLATE.md`/`README.md`/`index.md` and anything starting
with `_` — without that, a template saying `pending` gets picked and an agent
is asked to implement a form.

New work-orders are born `status: draft`. Clicking a button must not queue
work.

### The Work queue card

`GET /api/work-orders` and `POST /api/work-orders/new`, plus a card on the
project panel listing the queue **in the order the picker will run it** — a
list in a different order from the thing it describes is decoration. Broken
work-orders are shown as `unparseable` rather than hidden, because hiding one
is how somebody spends an afternoon wondering why their slice never runs.

The card reports its own outcome. First cut sent the message to `saveStatus`,
which is not rendered in the project panel — so the button wrote a file and
said nothing about where. Found by clicking it.

### A leak in the suite, unrelated and pre-existing

`test_paths.py` sets an env var and calls `importlib.reload`. `monkeypatch`
restored the *variable*; nothing reloaded the *module*. **Every test after it
had been running with `PATHS.workspace_root` pointing at a pytest tmp
directory.** Nothing noticed for as long as no test read it; the first one
that did failed for a reason a mile from its own subject. Fixed with a
restoring fixture that snapshots the env itself, so it works whichever way
round the finalizers run.

### Tests

1059 → 1106 (+47). The picker had **no dedicated test at all** before this,
despite being the node that decides what work happens. 22 mutations run; 18
went red first time, and the four that did not were mis-paired mutations
rather than weak guards — each was re-paired and then went red, including one
that needed the sort key *and* the input order broken together to prove the
key is load-bearing.

## S10 — the Connections page

Driver: Doug, 2026-08-25 — *"there is no visable UI for working with the ai
connections weather it be oauth or api, ect..."*

Asked whether it should stop at see-and-test, he answered: *"if it doesn't do
all of that how is it supposed to work?"* — so it sees, tests, stores keys
and starts vendor logins.

**The gap was not cosmetic.** Both local model servers were refusing
connections at the time — which disables sixteen of the nineteen
implementers — and nothing anywhere said so. Graphs failed at the node, run
after run, with the reason buried in a subprocess error. Testing all six
connections found a second thing nobody knew: `CEREBRAS_API_KEY` is set and
returns **HTTP 403**.

### Two kinds, and only one of them is ours to set

`claude` and `codex` hold their own OAuth in their own config. We cannot set
it, read it or refresh it — but both report state (`claude auth status` is
JSON, `codex login status` is a line on **stderr**, which cost a bug), and
both can be launched to log in. HTTP endpoints authenticate with a bearer
token named by `api_key_env`; those we can store and probe.

### Where keys live

`orchestrator/secrets_store.py` — outside the repository under
`$XDG_CONFIG_HOME`, so no `.gitignore` rule stands between a key and a
commit. Mode 600 in a 700 directory, applied **before** any content is
written; a file briefly world-readable is world-readable. Values go in and
never come back: `describe()` reports set-or-not and a length, and no handler
returns a value, so nothing above can leak one to a browser or a log. A shell
export wins over a stored key, and clearing warns when the shell will undo it.

### Nothing is green until it answered

HTTP connections start `untested`, not `ok`. The probe asks for `/v1/models`
rather than sending a completion — free, no tokens, and a 401 from it is the
same 401 a real call gets. Refusals are classified: 401/403 is a rejected
key, 404 is a server that does not speak this API. With no key set, nothing
is sent at all.

Endpoints are **discovered from the registry**, the same way the plugin
reference is generated, and each row names the projects that depend on it.

### Tests

1106 → 1156 (+50). Eighteen mutations run, all eighteen red — including a
world-readable secrets file, `describe` handing the value back, a forgeable
variable name, the save response echoing the key, connections starting green,
and the page's key field becoming a plain text box.

One guard was **proved unable to fail** and rewritten: the no-display login
test checked only the reply, and stubbing `shutil.which` to resolve every
binary meant something was launched anyway. It now asserts that *nothing is
spawned*, which was the actual claim.

## S11 — adding an AI that no plugin knows about

Driver: Doug, 2026-08-25 — *"Now we need a way to add new connections to
different ai's from the connections"*.

S10 could only *show* what plugins hardcoded: four endpoints, because four
were written into `config_schema` defaults. There was no way to say "I also
have a Groq account" without editing a plugin.

**A user connection is deliberately the same shape as a discovered one** — a
chat-completions URL plus the name of the variable holding its token. That is
why nothing downstream changed: the probe, the key handling and a node's
existing `endpoint` config all took it unaltered. Adding a provider is data,
not code.

### The catalogue is verified, not copied

Twelve OpenAI-compatible providers, each checked on 2026-08-25 by requesting
`<base_url>/models` unauthenticated. A 401/403 proves the path exists and
speaks this API; a 404 would have meant the URL was wrong, and none returned
one. Anthropic is included on the strength of its own OpenAI-SDK
compatibility page (`base_url="https://api.anthropic.com/v1/"`), with its
stated limits recorded — prompt caching and `response_format` are ignored
through that layer, so `claude_cli` remains the better route to Claude.

A base URL that looks right and is not is worse than no picker at all.

### Making it usable, not just recorded

An added connection is injected as `x-presets` on the `endpoint` field of
every plugin that has one — **all twenty** — and on `model` when the
connection named a default. Presets fill a field without restricting it, the
same convention `cli_cmd` uses, so a hand-typed URL still works. Recording a
provider and then leaving you to paste its URL into every node by hand is the
difference between a feature and a form.

### What it will not do

The key never reaches the connection store — that file holds a label, a URL
and a *variable name*; the value goes to `secrets_store`, the one file with
the mode for it. A malformed key does not throw the connection away, and
removing a connection keeps its key, because deleting a row should not
silently revoke a credential another node may still be using.

### Found while testing

`GROQ_API_KEY` is exported on this machine and returns **HTTP 403**, exactly
like `CEREBRAS_API_KEY`. Two credentials that look configured and are not.
Also `HF_TOKEN`, `GOOGLE_API_KEY` and others are exported with no plugin
referencing them — now wireable.

### Tests

1156 → 1187 (+31). Twenty-one mutations run; nineteen red first time. The two
that stayed green were inert mutations rather than weak guards — one wrote a
key that was not yet set, the other left a second guard standing — and both
went red once re-aimed.

One earlier guard was **proved unable to fail** and rewritten: the
"no field could show a key" assertion matched `key.value = ''`, the line that
*clears* the field. It now asserts the three real properties separately —
key inputs are password-typed, the page contains no code that reads a value
out of a response, and both forms blank the field after sending.

## S12 — repositories, and landing work on GitHub

Driver: Doug, 2026-08-25 — *"do we have a way for it to connect and commit to
github and different repositories with a way to handle the connection."*
Asked how far to go, he chose all of it: register repositories, push, and
open pull requests.

Committing into another repository already worked (S7). Nothing remembered
*which* repositories those were, nothing could say whether one had a remote
you could push to, and nothing pushed. A `work_order_finalizer` could push a
branch, but **no project used it**.

### The register

`repo_store` holds paths and labels — no credentials. `gh` holds those, and
git reaches them through the `gh auth git-credential` helper the machine
already has. A tool that starts holding its own GitHub tokens is a tool with
a second place for them to leak from.

The Repositories section reports branch, cleanliness, unpushed commits and
remote, all read locally. **Test** does a real `git ls-remote`, which
authenticates exactly as a push would and writes nothing. Forgetting a
repository deletes nothing.

`gh`'s login and *git's ability to reach it* are reported separately, because
a logged-in `gh` and a git with no credential helper are two problems with one
symptom. A token missing the `repo` scope is flagged before a run needs it.

### A design flaw found by a failing test

Our stores lived under `$XDG_CONFIG_HOME` — and so does `gh`. An isolated
test moved XDG, which blinded `gh` and made a logged-in account report as
logged out. `user_config.config_dir()` now checks `AI_PITLANE_CONFIG_DIR`
first, and all three stores were swept onto it.

### Pushing, safely

`primitive.git_push` pushes `HEAD:refs/heads/<branch>` — no checkout, no local
branch creation, nothing local moves. Three refusals: **never force-push**
(no setting exists), **the default branch is refused** without an explicit
opt-in, and **an unresolved `${slice_id}` is an error** rather than a fallback
to the checked-out branch, which is usually `main`.

That last one was a defect in the first draft: the docstring said falling back
would quietly push to main, and the code did exactly that. A test caught the
contradiction.

`primitive.github_pr` opens a draft PR and **never merges** — merging stays a
human decision, which is why the loop ends here. A rerun reuses an open PR
rather than littering the repository with duplicates.

### Evidence

Run `graph-20260825T234216416595Z-p2343142`, status `complete`, against the
testbed: implemented `wo-001`, suite 27 → 29 green, committed `76e411b6`,
pushed `wo-001-bulk-discount-tier`, and opened
**draft PR #1 on the scratch repository**. The
push reported "1 uncommitted file(s) left behind, as they should be" — the
work-order status flip, correctly not swept in.

### Tests

1187 → 1244 (+57). Twenty-four mutations run; twenty-one red first time.

**Three were proved unable to fail and rewritten** — all weak assertions
rather than inert mutations: a relative path was being refused by "it does not
exist" rather than by the absolute check; a bad branch name was being refused
by *git* rather than by us, so removing our check stayed green; and the
never-merge assertion compared against the exact token `merge`, so appending
`--merge` slipped past. Each now asserts the real claim — including that no
git process runs at all for a bad branch name.

A second leak found the same way: `_git_helper_summary` echoed the credential
helper command verbatim, and a hand-rolled helper can carry a token in an
argument. It now reports the program name only.

## S13 — the merge node, built to refuse

Driver: Doug, 2026-08-25 — *"could we have a node that does the merge? incase
we want to?"*

S12 stopped at opening a pull request, on the reasoning that merging is a
human decision. That reasoning holds for the *default*; it does not mean the
step should be unavailable. `primitive.github_merge` is the opt-in past it.

It is the one node that can put unreviewed work on a default branch, so the
design is a list of refusals: a draft, a failing **or still-running** check, a
conflict, a merge state GitHub calls blocked/behind/dirty/unstable, a head
commit that moved since the push, and — if asked — anything without an
approving review.

**`--admin` is not offered.** It exists in `gh` and overrules the branch
protection a repository set for itself. No setting, no code path.

`github_pr` opens drafts, so wiring merge straight onto it does nothing until
a human marks the work ready. That is deliberate: a graph that opens a draft
and immediately merges it has written "merge" in two steps.

### Evidence

The full loop, end to end on the testbed:
`wo-001` → commit `76e411b6` → branch → draft PR #1 → **merged as `c15a494`**,
branch deleted, and a re-run reported "already merged" rather than failing.
The node refused the same PR while it was still a draft, and merged only
after `gh pr ready` — which is exactly the human decision the design is
about.

### Tests

1244 → 1276 (+32). Nineteen mutations run, **all nineteen red first time** —
including `--admin` being appended, a pending check counting as green, a
branch behind its base being merged, a moved head being ignored, and a
refused merge reported as success.

One assertion of mine needed correcting: the belt-and-braces "no `--admin`
anywhere in the source" check failed on the module's own docstring, which
names the flag to explain why it is absent. It now matches the quoted string
literal, which is what would actually appear in code.

## Corrections to the record

`docs/0011` in the sibling repo asserted three measurements; two were wrong,
found while implementing S4. Measured from the registry rather than by regex
over source text: **zero** plugins declare no config properties (the claim of
13 was an artifact of schemas built through helpers, and
`test_plugin_config_schemas` already guarded it), and enum use is **5**
plugins, not 1. The third was understated — undescribed properties affected
**37** plugins, not 10. That document lives outside this repo and has not been
edited.

## Carried debt

- 21 config properties still undescribed, held by a named ratchet baseline in
  `test_schema_glossary.py`. They are plugin-specific names that belong in
  their own plugin, not the shared glossary.
- `examples-tgd/sprint-phone-com-integration.graph.json` declared two invalid
  roles and was fixed locally, but that directory is gitignored, so the fix is
  not version-controlled.
- `autoloop` still wires `reviewer.static_checks` downstream of a committing
  implementer, which structurally cannot judge it — the same defect S7 found
  and fixed in the `testbed` graph. Left deliberately: autoloop targets this
  repo, and changing its gate is its own change.
- No reviewer plugin runs a target repo's test suite against a *committed*
  change. `testbed` uses a `python_script` node instead; a
  `reviewer.repo_suite` plugin would be the general answer.
- `implementer.claude_cli` is misnamed; it is a coding-agent CLI node with a
  Claude default. Renaming needs a registry alias mechanism because
  `@register` assigns `cls.kind`.
