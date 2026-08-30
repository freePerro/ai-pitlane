# Research — is there a better way to do what the watchdog does?

**Status:** RESEARCH · one defect proven and fixed · two decisions left to Doug
**Date:** 2026-08-25
**Driver:** Doug — *"lets do some deep research and look for previouse art and
find out if there is a better way of doing what the watchdog does."*

## What the watchdog actually is

673 lines, 22 methods, one class, doing six separable jobs:

| job | how |
|---|---|
| watch files | `watchfiles.awatch` over inotify |
| poll GitHub issues | `gh issue list` on an interval |
| debounce | per-event-name monotonic timestamps |
| single-flight | a coordinator lock file |
| run work | spawn a subprocess per dispatch |
| control API | a unix socket |

What it does **not** do: survive a reboot, restart on crash, retry, apply
backpressure, or notice work that arrived while it was down.

## Prior art

### The canonical decomposition — Argo Events

[Argo Events](https://argoproj.github.io/argo-events/concepts/sensor/) splits
what we fuse: **EventSource → EventBus → Sensor → Trigger**. A sensor "defines
a set of event dependencies (inputs) and triggers (outputs)". Twenty-plus
event sources including file, webhook, cron and queues.

*What it does that we don't:* separates arrival from interpretation from
action, so a new event source needs no changes to dispatch logic.
*What we do that it doesn't:* run without Kubernetes. Argo Events is
k8s-native and that is a non-starter for a single laptop.
*Worth stealing:* the three-way split, not the platform.

### The OS already does this — systemd `.path` units

`man 5 systemd.path` is worth reading in full. The relevant line:

> If a path already exists (in case of `PathExists=`) or a directory already
> is not empty (in case of `DirectoryNotEmpty=`) at the time the path unit is
> activated, then the configured unit is **immediately activated as well**.

That is precisely the behaviour we lack — see the defect below. systemd also
gives restart-on-failure, boot persistence, journald and resource limits for
free, none of which we have.

*Limits:* `PathModified=` is **not recursive**, and a `.path` unit knows
nothing about which project is active. It could replace supervision, not
routing.

### File watching is harder than it looks — Watchman

Facebook built [Watchman](https://github.com/facebook/watchman) because
inotify is a sharp tool. From its own troubleshooting docs:

> On Linux, the most common cause is that the kernel's inotify event queue
> fills up faster than Watchman can drain it. When overflow occurs, the
> kernel emits `IN_Q_OVERFLOW`, and Watchman has **no choice but to rescan
> the entire tree**.

And the watch limits: a recursive watch costs one watch per directory, and
past `fs.inotify.max_user_watches` "the directories past the limit are simply
never watched" — silently.

Note the shape of Watchman's answer to overflow: **rescan**. Even the
dedicated file-watching daemon treats the event stream as unreliable and
falls back to reading state.

*(This machine has already met the related limit: `max_user_instances` was at
126 of 128 and had to be raised to 512.)*

### The idea that matters — level-triggered reconciliation

The [Kubernetes controller
model](https://kubernetes.io/docs/concepts/architecture/controller/), stated
crisply by [KBY's
lexicon](https://www.kbytechnologies.com/lexicon/level-triggered-reconciliation):

> Kubernetes controllers pair **watch-based triggers** (for low latency) with
> a **periodic full resync** (for correctness): the watch is an optimisation,
> the resync is the correctness guarantee.

And the failure mode it names:

> The failure mode engineers most commonly introduce is smuggling
> edge-triggered logic into a level-triggered controller … This breaks
> correctness on controller restart.

That is us, exactly. **Our watchdog is purely edge-triggered.**

### The nearest whole-product — Dagu

[Dagu](https://github.com/dagucloud/dagu): *"Self-hostable workflow
orchestrator for teams whose main work isn't orchestration… One binary, no
database, runs on limited H/W resources."* Positioned almost identically to
ai-pitlane, and more mature as an orchestrator.

*What we do that it doesn't:* typed agent roles with 19 implementer backends
behind one interface, per-node model sessions and cost metering, halt
classification. Dagu runs shell commands; the agent layer is ours.

### The uncomfortable one — `claude-code-action`

Anthropic ships [a first-party GitHub
Action](https://code.claude.com/docs/en/github-actions) that will *"respond
to @claude mentions, automate tasks, and **turn issues into pull
requests**"*.

That is the feature built in S13, done by the vendor, on GitHub's runners,
with no daemon to supervise.

**This is worth saying plainly: for "issue in, PR out, using Claude", the
Action is the better tool** and Doug should use it if that is the whole
requirement. What it cannot do is what ai-pitlane exists for — run a graph
across *several vendors*, including a local model on Doug's own GPU that
GitHub's runners cannot reach, with routing, budget enforcement and review
nodes between them. One agent in CI is not a pipeline of different agents.

## The defect this research found, proven

Predicted by the systemd and Kubernetes material, then reproduced:

```
work-order dropped while the watchdog was DOWN, then the watchdog started

watchdog: watching 4 path(s): … /tmp/wd-recon/work-orders
FIRED marker: *** NO — the queued work was never seen ***
status: pending          ← still sitting there
```

The directory was watched. The work-order was in it. It was `pending`.
Nothing happened, because `awatch` only yields on *changes* and nothing ever
reads the queue.

So "drop a work-order and walk away" silently fails if you drop it while the
watchdog is down, if inotify overflows, or if any single event is missed.
There is no recovery path — the queue just sits there.

**Fixed** in the same change as this document: the watchdog now reconciles.

## What was changed

A reconcile pass, on the model the research names. The watch is kept — it is
what makes the loop feel instant — but correctness no longer depends on it.

The state to reconcile against already existed and is durable: a work-order's
`status:` frontmatter. `pending` *is* a desired-state declaration, and
`_pick_next_eligible` is already the query. That is why this is small.

* On start, and every 60s, ask the queue whether anything is eligible.
* If it is, dispatch — identically to a file event.
* Idempotent by construction: the picker flips `pending` → `in_progress` as
  a file edit, so the next pass sees no eligible work. The status is
  persisted in the object, not remembered in the process — which is the
  precise thing the Kubernetes material warns about.

## Decisions left to Doug

**1. Supervision — a systemd user unit.** The watchdog still dies on reboot
and does not restart on crash. A `.service` with `Restart=on-failure` plus
`WantedBy=default.target` is a dozen lines and gets journald and resource
limits with it. Not written yet, because installing a unit on your machine is
your call.

**2. Whether the watchdog should shrink.** Argo Events' split is right, and
ours could be had cheaply: the file watch and the issue poll are both just
*event sources* that could feed one dispatch path, which is roughly what the
reconcile pass now is. That would take the class from 673 lines to something
smaller and more testable — but it is a refactor with no new capability, and
the tests would need re-aiming rather than reusing. Worth doing only if the
watchdog grows a third or fourth source.

## What was searched

Workflow orchestrators with triggers (Dagu, Airflow, Argo Workflows, Windmill,
n8n, Temporal, Kestra); event routing (Argo Events, Knative Eventing);
file-watch tooling (Watchman, watchexec, entr, inotify limits, systemd path
units); the Kubernetes controller/reconciliation literature; and
agent-specific automation (`claude-code-action`).

Not found: anything that does the local multi-vendor agent graph. Found and
worth respecting: the trigger problem is thoroughly solved, we were solving
it in the shape everyone warns about, and the specific issue→PR feature has a
first-party implementation that is better at exactly that one thing.
