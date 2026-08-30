# Plan 0003 — the Launch button without a daemon

**Status:** OPTION E BUILT — Doug chose it on 2026-08-26 and asked for it
built, tested and verified. `orchestrator/run_launcher.py` +
`dashboard_api/launch.py` rewired; the socket client moved to
`watchdog_control.py`, its only remaining user. Verified end to end through
the running dashboard, including an abort that killed a session-detached
grandchild. **The watchdog is deliberately NOT deleted yet** — it is still
started/stopped by `watchdog_control`, and removing it is its own change so
there is never a window where Launch is broken.
**Date:** 2026-08-26
**Driver:** Doug — *"what are the options for it."*, on the last thing
blocking the watchdog's retirement.
**Extends** `plans/0002-what-starts-and-finishes-work.md`. Supersedes nothing.

---

## What already exists (do not rebuild)

`dashboard_api/launch.py` (131 lines) is a unix-socket client. It opens
`$XDG_RUNTIME_DIR/orchestrator.sock`, sends one JSON line, reads one back.
The watchdog serves four commands. Measured, not assumed:

| command | what it actually does | needs a daemon? |
|---|---|---|
| `launch` | `_spawn_run()` → subprocess `graph_runtime_cli`, fire-and-forget | **no** |
| `status` | reads the coordinator file + `len(self._active_runs)` | **no** |
| `abort` | `task.cancel()` on every in-flight asyncio task | see below |
| `reload_plugins` | re-imports plugin modules *in the watchdog's process* | moot without one |

Three of the four do not need a long-lived process at all. `launch` spawns
and forgets. `status` reads a file plus a counter that
`queue_state.unfinished_runs()` already derives from disk — built in
`bc3f593`, and more truthful than the counter because it survives a restart.
`reload_plugins` exists to refresh a *long-lived* registry; with one-shots
every process imports fresh, so the command stops having a meaning.

## The finding that changes the question

**`abort` has never aborted anything.** It is not a capability that moving to
timers would cost us.

`_run_subprocess` awaits `proc.communicate()`. Cancelling that task unwinds
the await; asyncio does **not** terminate the child. The handler then returns
`{"ok": True, "cancelled": N}` and the run continues to completion.

Reproduced with the watchdog's own code shape:

```
task cancelled (this is what abort reports as success)
child pid 583311 still alive after abort: True
child wrote its 'SURVIVED' marker: True
```

That is a handler reporting success without doing the work — the class this
repo calls a defect of the highest order. It is also worse than it looks,
because a run's process tree is:

```
graph_runtime_cli → claude / codex CLI → its children
```

so even a *correct* `task.cancel()`, or a plain `kill` of the pid in the run
id, would leave a **paid CLI process** running.

## Prior art

This is not a niche problem, and the mature products have not solved it
cleanly either:

- **Gitea runner [#1011](https://gitea.com/gitea/runner/issues/1011)** —
  *"the orphaned processes kept running (the cancelled work was not actually
  stopped)"*, and notes that `CREATE_NEW_PROCESS_GROUP` *"does not help
  here"*.
- **GitLab runner
  [#3121](https://gitlab.com/gitlab-org/gitlab-runner/-/issues/3121)** —
  *"Orphaned processes send the runner into a death spiral"*; `cmd.Wait()`
  hangs until the orphans exit.
- **GitLab [#462181](https://gitlab.com/gitlab-org/gitlab/-/issues/462181)**
  — *"the spawned build process does not get killed. I continue to see new
  build sub-processes spawning"*.

Everyone who solves it converges on **killing a process tree, not a
process**. On Linux the durable form of that is a cgroup, which is what
systemd gives away for free.

- **`systemd-run`**
  ([man](https://www.freedesktop.org/software/systemd/man/latest/systemd-run.html))
  creates a transient `.service` or `.scope` and runs a command in it, with
  *"cgroup resource control, security sandboxing, logging"*. `.service` is
  the right shape here — systemd starts the process. `.scope` is for
  processes the caller started and then registers.

Verified on this machine (systemd 259), including the hard case — a
`setsid`-detached grandchild:

```
grandchild pid 588104  alive: yes
--- systemctl --user stop pitlane-cg-probe ---
grandchild alive after stop: no-killed
grandchild wrote SURVIVED marker: no
```

A detached grandchild died because the cgroup contained it. That is the
capability the current `abort` pretends to have.

---

## Option A — the dashboard spawns runs itself

Delete the socket. `dashboard_api/launch.py` calls `subprocess.Popen` on
`graph_runtime_cli` directly; `status` comes from `queue_state`; `abort`
kills the pid recorded in the run id; `reload_plugins` calls
`_reload_plugin_pack()` in-process, which is where it already lives.

**Pros**
- Smallest change, and deletes a whole IPC layer plus its failure modes
  ("watchdog socket not present" stops being a thing a user can see).
- The dashboard is *already* a long-lived process (`ThreadingHTTPServer`),
  so this adds no new daemon — it uses one you already have open.
- `status` gets **more** truthful: derived from disk, so it is right even
  after the dashboard restarts.

**Cons**
- **`abort` stays broken**, just differently: killing the pid from the run id
  leaves the `claude` child alive. Fixable with a process group, but that is
  precisely the fix the Gitea and GitLab issues above show going wrong.
- Runs die with the dashboard unless deliberately detached, which is a new
  way to lose work halfway.
- The dashboard acquires process-management responsibility it does not want.

**Cost:** half a day. **Verdict:** the cheapest, and it leaves the one real
defect unfixed.

---

## Option B — launch into a transient systemd unit

`launch` shells out to `systemd-run --user --unit=pitlane-run-<id> ...
graph_runtime_cli <graph>`. `abort` is `systemctl --user stop pitlane-run-<id>`.
`status` is `systemctl --user list-units 'pitlane-run-*'` plus the coordinator
file. `reload_plugins` disappears.

**Pros**
- **`abort` becomes real for the first time**, including the paid CLI
  grandchild — proved above on this machine, against a `setsid` process
  specifically chosen because it escapes every lesser method.
- Runs are supervised, logged to journald, and survive the dashboard closing.
- Resource limits (`MemoryMax=`, `CPUQuota=`) and `TimeoutStartSec=` come
  free, on the same footing as the drain and poll-issues units.
- Consistent with the direction already chosen: systemd owns process
  lifecycle, we own the graph.
- Nothing new to supervise, and no socket.

**Cons**
- Hard dependency on a systemd **user session** — `loginctl enable-linger`
  for headless use. Already true of the drain timer, but this extends it to
  the dashboard's core button.
- Unit-name bookkeeping: generating, collecting (`--collect`), and not
  colliding. Modest, but real.
- Passing `ORCHESTRATOR_TRIGGER_*` needs `--setenv`, and errors surface as
  `systemd-run` exit codes rather than Python exceptions.
- Harder to unit-test: the tests either shell out or mock the runner.

**Cost:** 1–2 days. **Verdict:** the only option that fixes the defect this
plan found. *My recommendation.*

---

## Option C — the button writes a work-order, drain picks it up

No direct spawn at all. Launch drops a file; the drain timer runs it.

**Pros**
- One path for everything — file, issue, and button all become queue entries.
  Least code, least concept.
- Inherits drain's opt-in, locking and crash handling for free.

**Cons**
- **Up to 60 seconds between click and anything happening.** For a button, a
  minute of silence reads as broken.
- "Run this graph now" is not naturally a work-order; it would need a
  synthetic one, which pollutes the queue a human also reads.
- `abort` still has no answer.

**Cost:** hours. **Verdict:** wrong for a button, right for everything else —
which the system already does.

---

## Option D — keep a daemon, but only for the socket

Strip the watchdog to its control API and nothing else.

**Pros**
- The dashboard is untouched; zero risk to a working button.
- Smallest diff of all.

**Cons**
- Keeps the daemon you set out to delete, and it still needs supervision,
  a unit, and a restart policy.
- Preserves the broken `abort` unless separately fixed.
- Two scheduling philosophies in one system, permanently.

**Cost:** hours. **Verdict:** the do-nothing option, honestly labelled.

---

## Option E — B for launch, A for the rest

`systemd-run` for `launch`/`abort` because that is where the cgroup matters;
direct in-process calls for `status` (disk) and `reload_plugins` (already a
local function). The socket disappears either way.

**Pros**
- Each command gets the mechanism it actually needs, rather than one
  mechanism stretched over four different problems.
- `status` keeps working when systemd does not — it is only reading files.

**Cons**
- Two mechanisms to understand instead of one.
- Slightly more surface than B alone.

**Cost:** 1–2 days. **Verdict:** what B becomes once written honestly.

---

## Side by side

| | launch | abort actually works | status survives restart | new daemon | systemd-only |
|---|---|---|---|---|---|
| A · dashboard spawns | direct | **no** | yes | no | no |
| B · transient unit | `systemd-run` | **yes** | yes | no | yes |
| C · work-order | queued (60s) | no | yes | no | no |
| D · keep daemon | socket | **no** | no | **yes** | no |
| E · B + A | `systemd-run` | **yes** | yes | no | for launch only |

---

## What I would do

**E**, which is B with the parts that do not need systemd left out of it.

The reason is narrow and evidential: `abort` is the only one of the four
commands with a real problem, that problem is a *process tree*, and a cgroup
is the only thing on this machine proved to kill one. Everything else on the
socket is a file read or a local function call wearing an IPC costume.

Two things worth saying before anyone builds it:

- **Fix or delete `abort` either way.** A button that says it stopped a paid
  run and did not is worse than no button. If none of these options is taken,
  it should at least stop claiming success.
- **This is the last blocker but not the last job.** File watching still has
  no timer home; its `.path` units are rendered by `graph_triggers.py` and
  simply never installed. That one costs latency, not correctness.

## What was searched

`systemd-run` transient units and `.service` vs `.scope` semantics (man page
and DeepWiki); cgroup-based process-tree termination; and how mature job
runners handle cancel — Gitea runner, GitLab runner, GitHub Actions
self-hosted runners — where the orphaned-child problem is documented,
recurring, and in places still open. Nothing found that does this for a local
multi-vendor agent graph; the transferable part is the mechanism, not the
product.
