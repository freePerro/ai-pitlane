# Plan 0002 — what starts work, and what makes it survive

**Status:** Option 2 PARTIALLY BUILT — Doug chose it on 2026-08-25 (*"i like
option 2. and we could have a node that say's if x amount of time has passed
find out why"*). Built: the one-shot `orchestrator/drain.py`, the
`primitive.stall_check` node, the shared `orchestrator/queue_state.py`, and
the `.service`/`.timer` pair in `deploy/systemd/`.
Also built (2026-08-26): `orchestrator/poll_issues.py` and its unit pair, so
issue polling no longer lives only in the watchdog; and
`drain --require-opt-in`, so the unattended timer honours the same
per-project `reconcile` opt-in the watchdog's loop does.
**Not built, and deliberately so:** the units are **not installed** — nothing
is on a timer on any machine, and no graph declares `reconcile`, so both
paid-dispatch paths are off. The watchdog **still runs two jobs nothing else
does**: file watching (its `.path` units are rendered but never installed)
and the control socket the dashboard's Launch button uses — see the
retirement ledger below. Option 4-lite (crash *recovery*) is still not built
— drain **detects** stranded runs and `--reap` marks them failed, but nothing
requeues a work-order, so an orphaned slice still needs a human. Options 3, 4
and 5 remain unbuilt.
**Date:** 2026-08-25
**Driver:** Doug — *"dig deeper into other options for the watchdog timer,
maybe some completely different way… make a plan for me to look at, with the
pros and cons."*
**Supersedes nothing.** Extends `plans/research-watchdog-prior-art.md`, which
covered the first round and — wrongly, without asking — shipped a change.

---

## The question is bigger than the timer

Researching the trigger turned up a hole underneath it. Two facts, from this
machine, tonight:

```
graph-20260826T014632686063Z-p3162458   status=running   finished=NO
issue-2-round-prices-half-up-….md       status: in_progress
```

That run was interrupted. It is still marked `running` and always will be:
**`graph_runtime` has no resume path and no crash detection.** Nothing will
finish it, nothing will mark it failed, and its work-order is stuck at
`in_progress` — which is *not* `pending`, so **the reconcile loop added in
the last commit cannot recover it either.**

The machine rebooted at 21:50 tonight. That is not hypothetical.

So there are two separate questions, and conflating them is why the current
design has a gap:

1. **What starts work?** (the trigger — what you asked about)
2. **What happens to work that was already running when something died?**

Everything below is graded against both.

---

## Option 0 — keep what exists

A 673-line asyncio daemon: inotify watch + GitHub poll + reconcile + a
coordinator lock + subprocess spawn + a control socket.

**Pros**
- It works today, and is now tested (48 tests on the watchdog alone).
- No new dependency, nothing to install, nothing else to operate.
- The reconcile pass closed the "dropped while down" hole.

**Cons**
- Dies on reboot; nothing restarts it. It is not running right now.
- A run interrupted mid-flight is lost and its work-order is stuck forever.
- Six responsibilities in one class; every new event source grows it.
- Reconcile means it can start paid work on a timer with nothing announcing
  it — which is the specific thing you pulled me up on.

**Cost to keep:** zero. **Verdict:** the floor, not the answer.

---

## Option 1 — let systemd supervise it

Add `~/.config/systemd/user/ai-pitlane-watchdog.service` with
`Restart=on-failure`, `WantedBy=default.target`, and `RuntimeMaxSec=` as a
backstop. `loginctl enable-linger` if it should run without you logged in.

**Pros**
- Survives reboot and crash. Solves the single most embarrassing gap.
- Free journald logging, resource limits (`MemoryMax=`, `CPUQuota=`), and
  `systemctl status` as a health check.
- ~12 lines. Reversible with `systemctl --user disable`.
- Composes with every other option below — none of them replace it.

**Cons**
- Installs a unit on your machine that starts things without you asking.
  With reconcile on, that means agent runs can begin at boot.
- Does nothing for the interrupted-run hole.

**Cost:** ~30 minutes. **Verdict:** do this regardless of what else you pick,
but decide the reconcile question first (see the end).

---

## Option 2 — no daemon at all

Delete the long-running process. A `systemd.timer` fires a **one-shot**
`drain` command every minute: it asks the queue for eligible work, runs one
slice, exits.

```ini
[Timer]
OnCalendar=*:0/1
Persistent=true      # catches up on runs missed while powered down
```

`Persistent=true` is documented as *"useful to catch up on missed runs of the
service when the system was powered down"* — the OS solving, for free, the
exact problem the reconcile loop was written for.

Optionally pair with a `.path` unit for latency, using `DirectoryNotEmpty=`,
which "immediately activates" if the directory is *already* non-empty at
start — again the same problem, solved by the OS.

**Pros**
- The 673-line daemon mostly disappears. Nothing to supervise, no asyncio,
  no reload-marker hack, no socket.
- Crash recovery is inherent: there is no long-lived state to lose.
- `systemctl list-timers` shows exactly when it will next run.
- Massively easier to reason about and to test.

**Cons**
- Latency floor of the timer interval, unless paired with a `.path` unit.
- `.path` units are **not recursive** and know nothing about which project is
  active — the graph-derived watch set would have to be regenerated into unit
  files whenever a project changed. That is real machinery.
- The control socket (`launch`, `status`, `reload-plugins`) has no home; the
  dashboard would have to talk to something else.
- Linux-only, and tied to systemd specifically.

**Cost:** 2–3 days, and it deletes more than it adds. **Verdict:** the most
*elegant* answer to the trigger question. Does nothing for durability.

---

## Option 3 — GitHub is the queue

Stop triggering locally at all. Install a **self-hosted Actions runner** on
this machine. Work is filed as an issue or a PR; a workflow dispatches to the
runner; the runner has the local GPU and runs the graph.

GitHub's own guidance is that you should only self-host when you have a
reason hosted runners cannot satisfy. You do: **a 3090 running vLLM that
GitHub's runners cannot reach.** That is the textbook justification.

**Pros**
- GitHub becomes the trigger, the queue, the scheduler, the log store, the
  audit trail, the notification system and the UI. All of that stops being
  ours to build, run or supervise.
- Crash recovery, retries, timeouts, concurrency groups and secrets are
  solved and battle-tested.
- Work is visible to other people, from a phone, without a dashboard.
- The runner is supervised by systemd already, out of the box.

**Cons**
- **The graph becomes a CI job.** Mid-run human input, the live canvas, and
  the dashboard's launch button all fit awkwardly or not at all.
- A self-hosted runner executing untrusted workflow code on your daily-driver
  machine is a genuine security surface — the guidance is blunt about not
  using them on public repos.
- Everything must reach GitHub. Local-only work stops being possible.
- Duplicates `claude-code-action`, which already does issue→PR better than we
  do, for the single-vendor case.

**Cost:** 1–2 days for a proof of concept. **Verdict:** the "completely
different way" you asked for. It is genuinely strong, and it costs the
project its identity as a local tool. Worth a spike, not a commitment.

---

## Option 4 — durable execution (the run survives, not just the trigger)

Different axis entirely. Wrap the graph walk in a durable-execution library —
**DBOS Transact** is the light-touch one: decorate the run as
`@DBOS.workflow()` and each node as `@DBOS.step()`, and it checkpoints step
results to Postgres. On restart it replays from the last completed step.

The framing that matters here: *"the LLM call you already paid for isn't paid
for twice."* With nodes costing $0.70–$1.40 each, and one run tonight at
$1.38, re-running a graph from the top after a reboot is not just slow — it
is money.

**Pros**
- Fixes the actual hole: an interrupted run resumes at the node it reached,
  instead of being stranded at `status=running` forever.
- Exactly-once semantics on side effects — no double push, no duplicate PR,
  no second paid call.
- DBOS is a library, not a cluster: no second system to operate.
- Retries, timeouts and human-in-the-loop pauses come with it.

**Cons**
- **Requires Postgres.** ai-pitlane currently needs no database at all, and
  "one binary, no database" is a real virtue.
- The node walk would have to be restructured into workflow/step boundaries,
  and side effects made idempotent — `git_push` and `github_pr` already are;
  `claude_cli` is not (it commits).
- Temporal is the alternative and is heavier: a cluster, plus determinism
  constraints on workflow code that are the framework's most common footgun.
- Solves nothing about triggering.

**Cost:** 3–5 days, plus running Postgres. **Verdict:** the right answer to
the *expensive* problem, at a real cost to simplicity.

### Option 4-lite — crash detection without a framework

Before adopting anything: a run stuck at `status=running` whose PID is gone
is detectable in about thirty lines. Mark it `failed`, put its work-order
back to `pending`, let the existing reconcile pass retry it.

**Pros:** days of work become an afternoon; no dependency; fixes the stranded
work-order that exists right now.
**Cons:** retries from the top, so a half-finished run's paid work is spent
again. Needs care not to resurrect a run that is legitimately still going —
PID plus start-time, not PID alone.

**Verdict:** highest value per hour of anything in this document.

---

## Option 5 — adopt someone else's orchestrator

Put the agent layer on top of **Dagu** (*"one binary, no database, runs on
limited H/W resources"*) and delete our scheduler, trigger and run-history
code entirely.

**Pros**
- Their trigger, queue, retry, history, UI and supervision — all maintained
  by someone else.
- Positioned almost identically to this project, so the seams should fit.

**Cons**
- A rewrite of the run layer, and the typed agent roles, sessions, budget
  metering and halt classification would have to be re-expressed on top of a
  shell-command engine.
- Trades a small problem we understand for a large integration we do not.
- The graph editor is ours and would have to keep existing anyway.

**Cost:** weeks. **Verdict:** the honest answer is that this was the decision
made in `docs/0009` and it went the other way for good reasons. Recorded for
completeness, not recommended.

---

## Side by side

| | starts work | survives a crash | ops burden | cost |
|---|---|---|---|---|
| 0 · today | yes | **no** | a process nobody supervises | — |
| 1 · systemd service | yes | daemon yes, run no | lowest | hours |
| 2 · timer, no daemon | yes | inherently | very low | days |
| 3 · GitHub runner | yes | yes | GitHub's | days |
| 4 · durable execution | no | **yes, mid-run** | Postgres | days |
| 4-lite · crash detect | no | retries from top | none | hours |
| 5 · adopt Dagu | yes | yes | theirs | weeks |

Nothing in one column substitutes for the other. **1 + 4-lite** is the
cheapest combination that closes both holes.

---

## The decision I owed you — settled 2026-08-26

The commit `839f4a7` added a reconcile loop that dispatches paid runs on a
60-second timer. I shipped it during what you asked to be research, and you
were right to pull me up.

**Doug chose option 1: per-project opt-in.** Built the same day.

A graph declares a `reconcile` trigger, and only then is its queue drained
on a timer:

```json
{"event": "reconcile", "metadata": {"interval_s": 60}}
```

No graph in this repo declares one, so **reconcile is now off everywhere**.
`graph_wants_reconcile` and `reconcile_interval_s` live in
`watchdog/graph_filter.py` beside the other trigger predicates; the gate is
guarded by a test verified red when the gate is removed.

`reconcile` joins `manual` and `github_issue` as a trigger with no systemd
unit — it is the watchdog's own timer. That mattered immediately: the unit
renderer *raises* on trigger events it does not know, so adding the event
without teaching `graph_triggers` about it would have crashed
`render_unit_files` for any graph using it. Same defect as the
`github_issue` one found an hour earlier, avoided because the first one had
just been paid for.

The other two options are recorded as rejected: keeping it as-is makes every
graph capable of starting unattended paid work, and reverting it loses a
real fix.

---

## What Option 2 actually looks like, built

| file | what it is |
|---|---|
| `orchestrator/queue_state.py` | one survey — what is queued, what is running, what is alive |
| `orchestrator/drain.py` | the one-shot: ask, run one slice, exit |
| `orchestrator/agents/plugins/primitive_stall_check.py` | the "find out why" node |
| `deploy/systemd/*.{service,timer,README.md}` | the units, **not installed** |
| `orchestrator/tests/test_drain_and_stall.py` | 28 tests |

Suite went 1363 → 1391, all green, lint clean.

**Exit codes are chosen for systemd, not for people.** Only things worth
looking at exit non-zero: `0` nothing to do / lock held / ran fine, `1`
cannot proceed, `2` the run failed. A timer firing every minute against an
empty queue must not write a failure a minute.

**The stall node reports and changes nothing.** Run against the real repo it
found both halves of the defect this plan opened with, unprompted:

```
WHAT    : run graph-20260826T014632686063Z-p3162458 is marked running but is not running
WHY     : graph_runtime has no crash detection, so an interrupted run stays
          'running' forever and nothing finishes it
EVIDENCE: pid 3162458 is gone; the run began 2.0h ago
REMEDY  : python -m orchestrator.drain --reap

WHAT    : issue-2-round-prices-half-up-….md has been in_progress for 2.0h
WHY     : the run that claimed it died, and 'in_progress' is not 'pending',
          so the queue will never offer it again
REMEDY  : set its status back to pending to re-run it — this costs a paid
          run, so it is a human's call
```

### Two things that were wrong, found by checking rather than by reading

**`RuntimeMaxSec=` is a no-op with `Type=oneshot`.** The `.service` shipped
with it as a "backstop" until `systemd-analyze --user verify` said:
*"RuntimeMaxSec= has no effect in combination with Type=oneshot. Ignoring."*
So the guard was a comment. `man systemd.service` on the correct option:
*"except when Type=oneshot is used, in which case the timeout is disabled by
default"* — meaning there had been no limit at all. Now `TimeoutStartSec=3600`.

**A test that claimed to prove the reboot guard proved nothing.** Deleting
the boot-time branch from `process_alive` left every test green: the
PID-start-time comparison covers the same case whenever its arithmetic is
exact. The branch is genuinely redundant *except* against a near-miss in that
arithmetic, which runs through `/proc` clock ticks and `SC_CLK_TCK`. It is
kept for that, and now has a test that isolates it — verified red when the
branch is removed.

Three guards were verified able to fail: the requeue guard, the
live-run-is-not-a-stall guard, and the boot guard.

## Retiring the watchdog — what is done and what is left

Doug, 2026-08-26: *"I thought we where getting rid of the watch dog for
timers."* Correct, and worth stating plainly: the reconcile opt-in built
earlier that day went *into* the watchdog, which quietly assumed it survives.
It does not. Here is the actual ledger, by job:

| watchdog job | replacement | state |
|---|---|---|
| reconcile the queue | `ai-pitlane-drain.timer` | **done** |
| poll GitHub issues | `ai-pitlane-poll-issues.timer` | **done** |
| watch files | `.path` units from `graph_triggers.py` | rendered, never installed; `PathModified=` is not recursive |
| control socket | — | **nothing.** `dashboard_api/launch.py` needs it |
| debounce | systemd won't restart a running `oneshot` | done, by construction |
| single-flight | coordinator lock + `oneshot` | done, belt and braces |

**Two jobs block retirement**, and only one is real work:

1. **File watching.** The `.path` units already exist — `graph_triggers.py`
   renders them — they have simply never been installed. The cost of not
   having them is latency, not correctness: a dropped work-order waits for
   the next drain instead of firing instantly. That trade is already
   accepted above.
2. **The control socket.** `launch`, `abort`, `status`, `reload_plugins`
   over `orchestrator.sock`. **The dashboard's Launch button depends on it.**
   Retiring the watchdog without another route breaks the dashboard, so this
   is the one that needs designing rather than installing. **Options are in
   `plans/0003-the-launch-button-without-a-daemon.md`** — which found, while
   measuring them, that `abort` has never actually aborted a run.

**The opt-in vocabulary survives the move.** `drain --require-opt-in` honours
the same `reconcile` trigger the watchdog's loop does — the unit passes the
flag, a human typing `drain` does not. Installing a timer is machine-wide and
one-time, but the active project changes underneath it, and a project
becoming active is not consent to be run unattended.

**Nothing is installed, and nothing auto-dispatches.** Neither timer is
installed and no graph declares a `reconcile` trigger, so both paid-dispatch
paths are off. Work runs when you type `drain`, or when a file event reaches
a watchdog that is not currently running either.

## Settled on 2026-08-26

- **The stranded run** was reaped. `drain --reap` marked
  `graph-…-p3162458` failed with a reason; its work-order was untouched, as
  designed.
- **The `issue-2-…` work-order was requeued** to `pending` at Doug's
  decision. It is eligible now and `drain --dry-run` confirms it would run —
  but nothing will pick it up until drain is invoked, so the paid run happens
  when you choose.
- **`cc-v2-multilane.graph.json` was reverted.** Its uncommitted edit added a
  `claude_cli` implementer with **zero** of the graph's 70 edges touching it.
  Kahn's algorithm gives an orphan in-degree 0, so it sat **third of 26** in
  the execution order — a paid Claude call with empty config, feeding nothing.
  A copy of the discarded version is in this session's scratchpad. Worth
  noting as a product observation: the canvas can produce a node that costs
  money on every run and looks like decoration.

## Still needing a decision that is not code

- **766 of the 958 run directories are test artifacts** (fixed at source in
  `e87ddbd`, but the existing ones remain). Say the word and I will delete
  only those whose `project_name` is a test fixture.

---

## What was searched

Durable execution (Temporal, Restate, DBOS, Inngest, LangGraph checkpointing);
self-hosted GitHub Actions runners and their security guidance; `systemd.timer`
`Persistent=` and `systemd.path` `DirectoryNotEmpty=` semantics, read from the
local man pages rather than a blog; Dagu, Argo Events, Airflow, Windmill,
Kestra, n8n; Watchman and the inotify overflow literature.
