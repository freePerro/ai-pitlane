"""Orchestrator watchdog — long-lived event-driven process (PO-7b).

Replaces the polling orchestrator-watcher. Blocks in epoll_wait via
watchfiles.awatch on a small set of interesting paths; when any
fires, classifies the event, asks the active project's graph if it
wants this event, and subprocess-spawns a GraphRuntime run if so.

Zero-cost when idle — asyncio.gather suspends all three tasks in
kernel wait. No polling loops, no "ask an LLM if there's work"
cycles. Tokens are spent only when the graph actually dispatches.

Entry point: ``python -m tgd.tools.orchestrator.watchdog``.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import socket
import signal as _signal
import sys
import time
from pathlib import Path

try:
    from watchfiles import awatch
except ModuleNotFoundError:  # pragma: no cover - env-dependent optional dep
    awatch = None

# Side-effect import — every built-in plugin registers into _REGISTRY.
# Without this, load_graph_from_json() rejects every known-good project
# with "kind 'X' not registered; registered: []" (fired once via a real
# launch 2026-04-19 — the bug this commit fixes).
from orchestrator.agents import _builtin_registry  # noqa: F401
from orchestrator.modes.coordinator import Coordinator
from orchestrator.modes.project_registry import ProjectRegistry
from orchestrator.paths import PATHS
from orchestrator.watchdog.event_classifier import (
    DEFAULT_EVENT_SOURCES,
    classify_path,
)
from orchestrator.watchdog.graph_filter import (
    graph_wants_file_change,
    graph_wants_reconcile,
    reconcile_interval_s,
    trigger_paths,
)

logger = logging.getLogger(__name__)

#: How often to re-read the active project to see whether the set of watched
#: paths has changed. Cheap: one small file read.
_WATCH_REFRESH_S = 5.0

#: How often to ask GitHub for new issues, and the floor a graph may set.
#: The floor exists because a per-project interval is a number somebody can
#: typo, and a zero there would hammer the API.
_ISSUE_POLL_S = 120.0
_ISSUE_POLL_MIN_S = 20.0

#: How often to ask the queue what is eligible, regardless of whether any
#: event said so. Cheap — it reads the frontmatter of the work-orders in one
#: directory — and it is what makes a missed event survivable rather than
#: permanent.
_RECONCILE_S = 60.0
#: A beat before the first pass, so a start-up burst of file events is not
#: raced by a reconcile dispatching the same slice.
_RECONCILE_FIRST_S = 3.0


def _under_repo(raw_path: str, repo_root: Path) -> bool:
    try:
        Path(raw_path).resolve().relative_to(repo_root)
    except (OSError, ValueError):
        return False
    return True

_REPO_ROOT = PATHS.workspace_root

# Where the unix socket lives when the watchdog runs under systemd --user.
# /run/user/<uid>/ is tmpfs, so the socket dies on reboot. Override in
# tests via OrchestratorWatchdog(socket_path=...).
DEFAULT_SOCKET_PATH = Path(
    os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
) / "orchestrator.sock"

def _socket_is_live(path: Path) -> bool:
    """Does something answer on this unix socket? A file nobody listens on
    is stale, not live."""
    if not path.exists():
        return False
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        probe.settimeout(1.0)
        probe.connect(str(path))
        return True
    except OSError:
        return False
    finally:
        probe.close()


# Debounce window: ignore repeated changes to the same event within
# this many seconds of the last dispatch. Vim saves via tmp+rename can
# fire 3-4 events; a freshly-landed git commit touches refs/heads/main
# plus a packed-refs rewrite 200ms later. Without this, one user-level
# event fans out to multiple graph runs.
_DISPATCH_DEBOUNCE_S = 2.0

# How long to wait (after asking the graph runner to stop) before the
# watchdog exits anyway. Graph runs can be slow; 30s is the cap.
_SHUTDOWN_GRACE_S = 30.0


class OrchestratorWatchdog:
    """Single long-lived asyncio process coordinating file-triggered
    graph dispatches.

    Three concurrent tasks:
      - ``_watch_files``: consumes watchfiles.awatch events and
        dispatches matching graphs.
      - ``_serve_socket``: accepts JSON commands from the dashboard
        (``launch``, ``abort``, ``status``) over a unix socket.
      - ``_watch_signals``: SIGTERM / SIGINT → set the shared
        ``_stop`` event; all three tasks unwind.

    Every mutable-filesystem-edge touches the fs via a path that can
    be overridden in tests (event_sources, socket_path, repo_root).
    """

    def __init__(
        self,
        repo_root: Path | None = None,
        event_sources: dict[str, str] | None = None,
        socket_path: Path | None = None,
        registry: ProjectRegistry | None = None,
        coordinator: Coordinator | None = None,
    ) -> None:
        self.repo_root = (repo_root or _REPO_ROOT).resolve()
        self.event_sources = event_sources or DEFAULT_EVENT_SOURCES
        self.socket_path = socket_path or DEFAULT_SOCKET_PATH
        self.registry = registry or ProjectRegistry()
        self.coordinator = coordinator or Coordinator()
        self._stop: asyncio.Event | None = None  # lazy; bound to the loop we run in
        self._last_dispatch_ts: dict[str, float] = {}  # event_name → monotonic ts
        self._active_runs: set[asyncio.Task] = set()
        # Reconcile cadence, refreshed from the active graph's own
        # ``reconcile`` trigger each pass. Starts at the default so the
        # first sleep has a value before any graph has been read.
        self._reconcile_interval_s: float = _RECONCILE_S

    # ── entry ─────────────────────────────────────────────────────────

    async def run(self) -> None:
        """Run forever (until stopped). Returns when ``self._stop`` fires."""
        self._stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        self._install_signal_handlers(loop)
        try:
            await asyncio.gather(
                self._watch_files(),
                self._reconcile_queue(),
                self._poll_github_issues(),
                self._serve_socket(),
                self._wait_for_stop(),
                return_exceptions=False,
            )
        except asyncio.CancelledError:
            logger.info("watchdog: cancelled, unwinding")
        finally:
            await self._drain_active_runs()
            self._cleanup_socket()

    def _install_signal_handlers(self, loop: asyncio.AbstractEventLoop) -> None:
        """SIGTERM / SIGINT → set stop event. Graceful shutdown."""
        def _handler(signame: str) -> None:
            logger.info("watchdog: received %s, stopping", signame)
            if self._stop is not None:
                self._stop.set()
        for sig in (_signal.SIGTERM, _signal.SIGINT):
            try:
                loop.add_signal_handler(sig, _handler, sig.name)
            except (NotImplementedError, RuntimeError):
                # add_signal_handler is unsupported on Windows + in some
                # threaded contexts (e.g. pytest-anyio workers). Fall
                # back to letting the default handler raise.
                logger.warning(
                    "watchdog: could not install handler for %s", sig.name,
                )

    async def _wait_for_stop(self) -> None:
        """Block until _stop fires. Separate task so gather() returns."""
        assert self._stop is not None
        await self._stop.wait()

    # ── file-change track ────────────────────────────────────────────

    async def _watch_files(self) -> None:
        """Watch every event_source path. On change, classify → dispatch."""
        assert self._stop is not None
        if awatch is None:
            logger.error(
                "watchdog: watchfiles is not installed; file-watch inactive. "
                "Install project deps (watchfiles>=0.21) to enable file triggers.",
            )
            await self._stop.wait()
            return
        while not self._stop.is_set():
            watched = self._watched_paths()
            if not watched:
                logger.warning(
                    "watchdog: nothing to watch — the active project declares "
                    "no path_modified trigger whose directory exists. Idling.",
                )
                await self._sleep_or_stop(_WATCH_REFRESH_S)
                continue

            logger.info("watchdog: watching %d path(s): %s",
                        len(watched), ", ".join(sorted(watched)))
            # The watch set is rebuilt whenever the active project or its
            # triggers change, so switching projects does not require a
            # restart. awatch takes a fixed set, so the way to change it is
            # to end this pass and start another.
            reload_flag = asyncio.Event()
            watcher = asyncio.create_task(
                self._watch_until(watched, reload_flag))
            supervisor = asyncio.create_task(
                self._reload_when_triggers_change(watched, reload_flag))
            try:
                await watcher
            finally:
                supervisor.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await supervisor

    async def _watch_until(
        self, watched: list[str], reload_flag: asyncio.Event,
    ) -> None:
        """One awatch pass. Ends when stopping, or when the set is stale."""
        assert self._stop is not None
        try:
            async for changes in awatch(*watched, stop_event=self._stop):
                for _change, raw_path in changes:
                    try:
                        await self._handle_change(raw_path)
                    except Exception:
                        logger.exception(
                            "watchdog: unexpected _handle_change error for %s",
                            raw_path,
                        )
                if reload_flag.is_set():
                    return
        except Exception:
            logger.exception("watchdog: file watch loop crashed; retrying in 1s")
            await asyncio.sleep(1.0)

    async def _reload_when_triggers_change(
        self, watched: list[str], reload_flag: asyncio.Event,
    ) -> None:
        """Notice a changed active project, and end the current watch pass.

        Polled rather than watched: the set of things to watch cannot itself
        be discovered by watching, and this is one cheap file read every few
        seconds against a watcher that would otherwise be wrong until a
        restart.
        """
        assert self._stop is not None
        while not self._stop.is_set():
            await self._sleep_or_stop(_WATCH_REFRESH_S)
            if self._stop.is_set():
                return
            if sorted(self._watched_paths()) != sorted(watched):
                logger.info("watchdog: watch set changed; reloading")
                reload_flag.set()
                # awatch only yields on a change, so nudge it with one.
                self._touch_reload_marker()
                return

    async def _sleep_or_stop(self, seconds: float) -> None:
        assert self._stop is not None
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self._stop.wait(), timeout=seconds)

    def _touch_reload_marker(self) -> None:
        """Poke a watched directory so the pending awatch returns.

        Without this, a watch set that changed would stay live until the
        next unrelated file change — the reload would be correct and
        invisible, which is the same as broken.
        """
        marker = self.repo_root / ".watchdog-reload"
        try:
            marker.write_text("")
            marker.unlink(missing_ok=True)
        except OSError:
            pass

    def _watched_paths(self) -> list[str]:
        """Every directory or file worth watching, right now.

        **This used to be a fixed table of paths relative to this repo**, so
        a graph working on another repository declared a trigger that was
        never watched: dropping a work-order there did nothing, and the whole
        "drop it and walk away" premise only held for this repo's own queue.
        The active graph is now asked what it wants.
        """
        watched: list[str] = []
        for event_name, rel_path in self.event_sources.items():
            abs_path = self.repo_root / rel_path
            if abs_path.exists():
                watched.append(str(abs_path))
            else:
                logger.debug(
                    "watchdog: event source %r at %s does not exist; skipping",
                    event_name, abs_path,
                )

        try:
            graph = self.registry.load_project(self.registry.active_project_name())
        except Exception:
            logger.warning("watchdog: could not read the active project's triggers")
            return watched

        for declared in trigger_paths(graph):
            candidate = Path(declared)
            if not candidate.is_absolute():
                candidate = self.repo_root / candidate
            # Watch the parent of a file trigger; awatch on a missing path
            # raises, and a directory that does not exist yet is a normal
            # state for a queue nobody has used.
            target = candidate if candidate.is_dir() else candidate.parent
            if target.is_dir() and str(target) not in watched:
                watched.append(str(target))
            elif not target.is_dir():
                logger.warning(
                    "watchdog: trigger path %s does not exist, so nothing "
                    "dropped there can start a run", candidate,
                )
        return watched

    # ── reconcile track ──────────────────────────────────────────────

    async def _reconcile_queue(self) -> None:
        """Ask the queue what is eligible, rather than waiting to be told.

        **The watch is an optimisation; this is the correctness guarantee.**
        That is the Kubernetes controller model, and the research that led
        here is in ``plans/research-watchdog-prior-art.md``.

        The defect it fixes, reproduced before it was written: a work-order
        dropped while the watchdog was down sat in a watched directory,
        marked ``pending``, and was never seen — because ``awatch`` only
        yields on *changes* and nothing ever read the queue. The same hole
        swallows any event inotify drops, and inotify drops events silently
        on queue overflow.

        Idempotent by construction, and not by memory: the picker flips
        ``pending`` to ``in_progress`` as a file edit, so the next pass finds
        nothing eligible. The status lives in the work-order, which survives
        a restart — storing "already handled" in this process is the exact
        mistake the controller literature warns about.
        """
        assert self._stop is not None
        # A beat before the first pass, so a start-up burst of file events
        # is not raced by a reconcile trying to dispatch the same slice.
        await self._sleep_or_stop(_RECONCILE_FIRST_S)
        while not self._stop.is_set():
            try:
                # The query reads and parses every work-order in the queue,
                # which is filesystem work and does not belong on the event
                # loop beside a file watcher. The DISPATCH does — it creates
                # a task, and there is no running loop in an executor thread.
                found = await asyncio.get_running_loop().run_in_executor(
                    None, self._reconcile_once)
                if found is not None:
                    graph_name, wo_path = found
                    logger.info(
                        "watchdog: reconcile found eligible work nobody "
                        "announced (%s); dispatching", Path(wo_path).name)
                    self._spawn_run(graph_name=graph_name,
                                    trigger_event="reconcile",
                                    trigger_path=wo_path)
            except Exception:
                logger.exception("watchdog: reconcile pass failed; continuing")
            await self._sleep_or_stop(self._reconcile_interval_s)

    def _reconcile_once(self) -> tuple[str, str] | None:
        """One pass, read-only. ``(graph_name, work_order_path)`` or None.

        Deliberately dispatches nothing: this runs in an executor thread,
        where ``asyncio.create_task`` has no loop to attach to. Returning
        the finding and letting the caller act keeps the thread boundary
        where it belongs — and the first version of this got it wrong,
        loudly, which is the only reason it is written down here.
        """
        from orchestrator.agents.plugins.primitive_work_order_picker import (
            _pick_next_eligible,
        )
        from orchestrator.graph_schema import substitute_tokens

        try:
            name = self.registry.active_project_name()
            graph = self.registry.load_project(name)
        except Exception:
            logger.debug("watchdog: no readable active project to reconcile")
            return None

        # Opt-in, per project. Reconcile starts PAID work with nothing
        # announcing it, so a graph has to ask for it by declaring a
        # ``reconcile`` trigger. It shipped on by default in 839f4a7 during
        # a turn Doug had asked to be research, and he was right to pull it
        # up: correctness where it is wanted, not a timer inherited by every
        # graph because of a Kubernetes doc. Decided 2026-08-26;
        # ``plans/0002``.
        self._reconcile_interval_s = reconcile_interval_s(graph)
        if not graph_wants_reconcile(graph):
            logger.debug(
                "watchdog: %s declares no 'reconcile' trigger; not draining "
                "its queue on a timer", name)
            return None

        configured = (graph.project.defaults or {}).get("work_orders_dir") or ""
        resolved = substitute_tokens(
            str(configured), {"workspace": str(self.repo_root)})
        if not resolved or "${" in resolved:
            return None
        queue = Path(resolved)
        if not queue.is_dir():
            return None

        try:
            eligible = _pick_next_eligible(queue)
        except Exception:
            logger.exception("watchdog: could not read the queue at %s", queue)
            return None
        if eligible is None:
            return None

        # Someone else is already working. Not an error — the next pass will
        # find the slice still eligible, which is the whole point of asking
        # about state instead of remembering an event.
        current = self.coordinator.read()
        if current is not None:
            logger.debug("watchdog: reconcile deferred; coordinator held by %r",
                         current.mode)
            return None

        return name, str(eligible[0])

    # ── github-issue track ───────────────────────────────────────────

    async def _poll_github_issues(self) -> None:
        """Turn open GitHub issues into work-orders, on an interval.

        Doug: *"It would be nice if there was a github issue filed that we
        could have a trigger for it"*. An issue is a better front door than a
        file in a directory — it is where work already gets described, it
        reaches a phone, and other people can file one.

        **Polling, not webhooks.** A webhook needs a public endpoint, and
        this is a single-operator dashboard bound to 127.0.0.1.

        Nothing here dispatches a run. The materialiser writes a work-order
        into the directory the file-watch is already watching, and that fires
        the graph — so an issue and a dropped file take exactly the same path
        through the system, and only one of them had to be built.
        """
        assert self._stop is not None
        while not self._stop.is_set():
            interval = _ISSUE_POLL_S
            try:
                interval = await asyncio.get_running_loop().run_in_executor(
                    None, self._materialise_issues_once)
            except Exception:
                logger.exception("watchdog: github issue poll failed; continuing")
            await self._sleep_or_stop(max(interval, _ISSUE_POLL_MIN_S))

    def _materialise_issues_once(self) -> float:
        """One poll pass. Returns the interval the graph asked for.

        Runs in an executor because gh is a subprocess: doing it on the event
        loop would stall file watching for as long as GitHub takes to answer.
        """
        from orchestrator import github_issues
        from orchestrator.graph_schema import substitute_tokens

        try:
            graph = self.registry.load_project(self.registry.active_project_name())
        except Exception:
            return _ISSUE_POLL_S

        triggers = [t for t in graph.triggers if t.event == "github_issue"]
        if not triggers:
            return _ISSUE_POLL_S

        interval = _ISSUE_POLL_S
        for trigger in triggers:
            meta = trigger.metadata or {}
            try:
                interval = min(interval, float(meta.get("interval_s", _ISSUE_POLL_S)))
            except (TypeError, ValueError):
                pass

            configured = (
                meta.get("work_orders_dir")
                or (graph.project.defaults or {}).get("work_orders_dir")
                or ""
            )
            resolved = substitute_tokens(
                str(configured), {"workspace": str(self.repo_root)})
            if not resolved or "${" in resolved:
                logger.warning(
                    "watchdog: github_issue trigger has no usable "
                    "work_orders_dir; issues cannot become work-orders")
                continue

            try:
                result = github_issues.materialise(
                    Path(resolved),
                    repo=str(meta.get("repo") or ""),
                    label=str(meta.get("label") or ""),
                )
            except github_issues.IssueError as exc:
                # A GitHub outage or a logged-out gh must not stop the
                # watchdog; it stops issues arriving, and says so.
                logger.warning("watchdog: could not read issues: %s", exc)
                continue
            if result["created"]:
                logger.info(
                    "watchdog: %d issue(s) became work-orders: %s",
                    len(result["created"]), ", ".join(result["created"]))
        return interval

    async def _handle_change(self, raw_path: str) -> None:
        """Classify the changed path + dispatch if the active graph
        wants this event. Debounces repeated changes to the same
        source."""
        event_name = classify_path(raw_path, self.repo_root, self.event_sources)
        if event_name is None and not _under_repo(raw_path, self.repo_root):
            # Outside this repo, the default event table cannot name it — the
            # active graph's own trigger decides, checked below.
            event_name = "path_modified"
        if event_name is None:
            logger.debug("watchdog: change on %s ignored (not a watched source)", raw_path)
            return

        now = time.monotonic()
        last = self._last_dispatch_ts.get(event_name, 0.0)
        if now - last < _DISPATCH_DEBOUNCE_S:
            logger.debug(
                "watchdog: %s change debounced (%.2fs since last)",
                event_name, now - last,
            )
            return
        self._last_dispatch_ts[event_name] = now

        # Read the active project; if it doesn't exist or fails to load,
        # log + skip (don't crash the watchdog).
        try:
            active_name = self.registry.active_project_name()
            graph = self.registry.load_project(active_name)
        except Exception:
            logger.exception(
                "watchdog: failed to load active project; skipping %s event",
                event_name,
            )
            return

        # A change outside this repo is the normal case for a graph working
        # on another one, so the absolute path is kept and the predicate is
        # given the root to try both spellings against. This used to refuse
        # anything it could not make repo-relative.
        try:
            resolved = str(Path(raw_path).resolve())
        except OSError:
            resolved = str(raw_path)
        try:
            rel_path = str(Path(resolved).relative_to(self.repo_root))
        except ValueError:
            rel_path = resolved
        if not graph_wants_file_change(graph, rel_path, self.repo_root):
            logger.debug(
                "watchdog: %s project %r does not declare trigger for %s; skip",
                event_name, active_name, rel_path,
            )
            return

        # Coordinator lock: skip if another mode is active.
        current = self.coordinator.read()
        if current is not None:
            logger.info(
                "watchdog: coordinator held by %r; skipping %s dispatch",
                current.mode, event_name,
            )
            return

        self._spawn_run(graph_name=active_name, trigger_event=event_name,
                        trigger_path=rel_path)

    def _spawn_run(
        self,
        graph_name: str,
        trigger_event: str,
        trigger_path: str,
        trigger_metadata: dict | None = None,
    ) -> None:
        """Start a background subprocess running GraphRuntime on the
        active project's graph. Fire-and-forget — the main loop stays
        responsive to the next event."""
        graph_json = (
            self.repo_root / "ai-queue" / "operations" / "projects" /
            f"{graph_name}.graph.json"
        )
        cmd = [
            sys.executable,
            "-m", "orchestrator.modes.graph_runtime_cli",
            str(graph_json),
        ]
        env = {**os.environ, "ORCHESTRATOR_TRIGGER_EVENT": trigger_event,
               "ORCHESTRATOR_TRIGGER_PATH": trigger_path}
        if trigger_metadata:
            env["ORCHESTRATOR_TRIGGER_METADATA"] = json.dumps(trigger_metadata)

        task = asyncio.create_task(
            self._run_subprocess(cmd, env, trigger_event),
            name=f"graphrun-{trigger_event}-{int(time.time())}",
        )
        self._active_runs.add(task)
        task.add_done_callback(self._active_runs.discard)

    async def _run_subprocess(
        self, cmd: list[str], env: dict[str, str], trigger_event: str,
    ) -> None:
        """Await a subprocess and log its exit. Called as a task."""
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, env=env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await proc.communicate()
            if proc.returncode != 0:
                logger.warning(
                    "graphrun %s exited %s; stderr: %s",
                    trigger_event, proc.returncode,
                    stderr.decode("utf-8", errors="replace")[:500],
                )
            else:
                logger.info("graphrun %s complete (rc=0)", trigger_event)
        except Exception:
            logger.exception("graphrun %s: subprocess error", trigger_event)

    async def _drain_active_runs(self) -> None:
        """Wait up to _SHUTDOWN_GRACE_S for in-flight runs to finish."""
        if not self._active_runs:
            return
        logger.info(
            "watchdog: draining %d in-flight graph runs (cap %.0fs)",
            len(self._active_runs), _SHUTDOWN_GRACE_S,
        )
        done, pending = await asyncio.wait(
            self._active_runs, timeout=_SHUTDOWN_GRACE_S,
        )
        if pending:
            logger.warning(
                "watchdog: %d runs still active at shutdown; cancelling",
                len(pending),
            )
            for t in pending:
                t.cancel()

    # ── socket track ─────────────────────────────────────────────────

    async def _serve_socket(self) -> None:
        """Accept JSON commands on a unix socket. Dashboard + CLI use this.

        Refuses to start over a LIVE socket. Until 2026-08-28 a second
        watchdog — a manual ``python -m orchestrator.watchdog`` beside the
        systemd unit — unlinked the first one's socket on its way in and its
        own on its way out, leaving the unit running with no control
        channel: ``/api/watchdog/check`` reported "socket unreachable" for a
        day while the process was fine. A stale file (nothing answers) is
        still cleaned up.
        """
        assert self._stop is not None
        if _socket_is_live(self.socket_path):
            raise RuntimeError(
                f"another watchdog is already listening at {self.socket_path}; "
                "refusing to start — and refusing to delete its socket")
        self._cleanup_socket()  # clear stale socket file if one exists
        self.socket_path.parent.mkdir(parents=True, exist_ok=True)

        server = await asyncio.start_unix_server(
            self._handle_socket_client, path=str(self.socket_path),
        )
        try:
            async with server:
                logger.info("watchdog: listening on %s", self.socket_path)
                # Serve until _stop; close server when stop fires.
                await self._stop.wait()
                server.close()
        finally:
            self._cleanup_socket()

    async def _handle_socket_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        """One request per connection: JSON command → JSON response."""
        try:
            raw = await reader.readuntil(b"\n")
            cmd = json.loads(raw.decode("utf-8"))
            response = await self._dispatch_command(cmd)
        except asyncio.IncompleteReadError:
            response = {"ok": False, "error": "empty request"}
        except json.JSONDecodeError as exc:
            response = {"ok": False, "error": f"bad json: {exc}"}
        except Exception as exc:
            logger.exception("socket: request handling failed")
            response = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

        try:
            writer.write((json.dumps(response) + "\n").encode("utf-8"))
            await writer.drain()
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                logging.getLogger(__name__).debug("_handle_socket_client: swallowed S110 — suppressed exception", exc_info=True)
                pass

    async def _dispatch_command(self, cmd: dict) -> dict:
        """Route a socket command to its handler."""
        name = cmd.get("cmd")
        if name == "status":
            holder = self.coordinator.read()
            return {
                "ok": True,
                "active_project": self.registry.active_project_name(),
                "active_runs": len(self._active_runs),
                "coordinator_held_by": holder.mode if holder is not None else None,
            }
        if name == "launch":
            project = cmd.get("project") or self.registry.active_project_name()
            try:
                graph = self.registry.load_project(project)
            except Exception as exc:
                return {"ok": False, "error": f"load {project!r}: {exc}"}
            reason = cmd.get("reason", "socket-launch")
            if not isinstance(reason, str) or not reason.strip():
                return {"ok": False, "error": "launch reason must be a non-empty string"}
            metadata = cmd.get("metadata") if isinstance(
                cmd.get("metadata"), dict,
            ) else None
            self._spawn_run(
                graph_name=project,
                trigger_event="manual",
                trigger_path=reason,
                trigger_metadata=metadata,
            )
            return {"ok": True, "launched": project, "nodes": len(graph.nodes)}
        if name == "abort":
            # Best-effort cancel of all in-flight runs
            cancelled = 0
            for t in list(self._active_runs):
                t.cancel()
                cancelled += 1
            return {"ok": True, "cancelled": cancelled}
        if name == "stop":
            if self._stop is not None:
                self._stop.set()
            return {"ok": True, "stopping": True}
        if name == "reload_plugins":
            return self._reload_plugins()
        return {"ok": False, "error": f"unknown cmd {name!r}"}

    def _reload_plugins(self) -> dict:
        """Reload local plugin-pack modules without restarting the watchdog."""
        try:
            from orchestrator.dashboard_api.files import _reload_plugin_pack

            result = _reload_plugin_pack()
            return {
                "ok": result.get("ok") is True,
                "imported": result.get("imported", []),
                "errors": result.get("errors", []),
            }
        except Exception as exc:  # noqa: BLE001 - socket command should report, not crash
            logger.exception("watchdog: plugin reload failed")
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    def _cleanup_socket(self) -> None:
        """Remove the unix socket file if it exists and nobody answers on it.

        Never unlinks a LIVE socket. This is called from ``run()``'s
        ``finally`` as well as around ``_serve_socket``, and a watchdog
        object that never bound the socket — a test that stubbed
        ``_serve_socket`` and inherited the default path, for one — used to
        delete the production watchdog's socket on its way out. The suite
        did exactly that on every run from 2026-08-27 to 2026-08-28.
        """
        try:
            if _socket_is_live(self.socket_path):
                logger.warning(
                    "watchdog: not removing %s — something is listening on it",
                    self.socket_path)
                return
            if self.socket_path.exists() or self.socket_path.is_symlink():
                self.socket_path.unlink()
        except OSError as exc:
            logger.warning(
                "watchdog: socket cleanup failed: %s (continuing)", exc,
            )


def main(argv: list[str] | None = None) -> int:
    """Entry point for ``python -m tgd.tools.orchestrator.watchdog``."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )
    if awatch is None:
        logger.warning(
            "watchdog startup health: degraded (watchfiles missing; file triggers inactive)",
        )
    else:
        logger.info("watchdog startup health: ok (file triggers active)")
    watchdog = OrchestratorWatchdog()
    try:
        asyncio.run(watchdog.run())
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
