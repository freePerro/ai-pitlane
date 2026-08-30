# Replacing the watchdog with timers

**Status: written, not installed.** Nothing in this directory is active on
any machine. Installing a unit makes a computer start paid agent work
without being asked, so it is a decision, not a build step.

These units implement Option 2 of `plans/0002-what-starts-and-finishes-work.md`,
which Doug chose on 2026-08-25: no long-running daemon, `systemd.timer`
firing one-shots instead.

## The two units

| unit | every | runs | does |
|---|---|---|---|
| `ai-pitlane-drain` | 1 min | `orchestrator.drain --require-opt-in` | runs one eligible work-order |
| `ai-pitlane-poll-issues` | 2 min | `orchestrator.poll_issues` | turns open GitHub issues into work-orders |

They are two units rather than one on purpose. Issues change on human time
and the queue drains on machine time, so they want different cadences — and
a GitHub outage must not stop work that is already queued.

## What makes this safe to leave running

- **The timer only drains a graph that asked.** `--require-opt-in` means an
  unattended firing skips any graph without a `reconcile` trigger:

  ```json
  {"event": "reconcile", "metadata": {"interval_s": 60}}
  ```

  Installing the timer is a one-time, machine-wide act, but the *active
  project* changes underneath it, and a project becoming active is not
  consent to have its queue run unattended. **No graph in this repo declares
  one**, so installing the timer today starts nothing.
- **Typing `drain` yourself is not gated** — that is already consent.
- **It takes the coordinator lock**, so it cannot race a manual run or the
  dashboard. If the lock is held it exits 0 and does nothing.
- **systemd will not start a second instance** of a `oneshot` unit that is
  still running, so a slow run cannot be overlapped by the next firing.
- **It reaps nothing by default.** A run whose process died is *reported*,
  never rewritten — requeueing a work-order re-runs paid work.
- **`TimeoutStartSec=`** stops a wedged process holding the lock forever.
  `Type=oneshot` disables that timeout by default, so it is stated
  explicitly; `RuntimeMaxSec=` does *not* work here and systemd says so.

## What still needs the watchdog

Honest accounting — **these units do not yet replace it**. Two jobs have no
timer home:

1. **File watching.** `graph_triggers.py` already renders `.path` units, but
   they are never installed, and `PathModified=` is not recursive. Without
   them a dropped work-order waits for the next drain — up to 60 seconds —
   instead of firing instantly. That latency is the accepted trade in
   `plans/0002`; the missing piece is installing the units at all.
2. **The control socket.** `dashboard_api/launch.py` talks to the watchdog
   over `orchestrator.sock` for `launch`, `abort`, `status` and
   `reload_plugins`. **The dashboard's Launch button depends on it**, so
   retiring the watchdog today would break it.

Issue polling *was* a third blocker and is not any more — that is what
`ai-pitlane-poll-issues` is for.

## Install

```sh
mkdir -p ~/.config/systemd/user
cp ai-pitlane-drain.service ai-pitlane-drain.timer \
   ai-pitlane-poll-issues.service ai-pitlane-poll-issues.timer \
   ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now ai-pitlane-drain.timer
systemctl --user enable --now ai-pitlane-poll-issues.timer
```

`WorkingDirectory=` uses `%h/Desktop/ai-pitlane`, so it follows your home
directory. Change it if the checkout lives anywhere else.

Note the neighbouring `infra/systemd/user/orchestrator-watchdog.service`
(the watchdog's own unit, pre-existing and also not installed) points at
`.venv/bin/python`, which does not exist in this checkout —
`systemd-analyze --user verify` reports *"Command … is not executable"*. It
would fail on first start. These units use system `python3` instead.

To have them run while logged out: `loginctl enable-linger $USER`.

## Watch them

```sh
systemctl --user list-timers 'ai-pitlane-*'
journalctl --user -u ai-pitlane-drain.service -f
journalctl --user -u ai-pitlane-poll-issues.service -f
```

## Uninstall

```sh
systemctl --user disable --now ai-pitlane-drain.timer ai-pitlane-poll-issues.timer
rm ~/.config/systemd/user/ai-pitlane-drain.{service,timer}
rm ~/.config/systemd/user/ai-pitlane-poll-issues.{service,timer}
systemctl --user daemon-reload
```

## Try either without installing anything

```sh
python3 -m orchestrator.drain --dry-run --json
python3 -m orchestrator.poll_issues --dry-run --json
```

Both report what a firing would do and change nothing.
