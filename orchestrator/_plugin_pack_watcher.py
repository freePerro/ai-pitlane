"""Shared file-watcher that reloads orchestrator/agents/plugins/ in-process.

Each long-lived orchestrator process (graph_dashboard, mcp_server) maintains
its own _REGISTRY. Without this, the registry is frozen at startup —
newly-added plugins via MCP/file-edits are invisible until restart.

The watchdog process doesn't need this: it forks fresh subprocesses per run
and picks up new plugins automatically. Long-lived processes do.

Graceful-degrade: if `watchfiles` isn't installed, log once and skip — no
hard dependency.
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path

logger = logging.getLogger(__name__)

_PLUGINS_DIR = Path(__file__).resolve().parent / "agents" / "plugins"
_DEBOUNCE_MS = 400


def start(*, source: str) -> None:
    """Spawn a daemon thread watching the plugins dir.

    `source` is a short label that identifies which process started the
    watcher (e.g. "graph_dashboard", "mcp_server"). It only appears in log
    lines so multi-process operation stays auditable.

    Idempotent within a process — calling twice spawns a second thread,
    which is fine but wasteful; callers should call once at startup.
    """
    try:
        from watchfiles import watch  # type: ignore[import-not-found]
    except ImportError:
        logger.warning(
            "[%s] watchfiles not installed — plugin-pack watcher disabled; "
            "newly-added plugins won't appear until restart",
            source,
        )
        return

    if not _PLUGINS_DIR.exists():
        logger.warning(
            "[%s] plugin-pack watcher: %s does not exist; skipping",
            source, _PLUGINS_DIR,
        )
        return

    def _watch_loop() -> None:
        from orchestrator.dashboard_api.files import _reload_plugin_pack
        for changes in watch(str(_PLUGINS_DIR), debounce=_DEBOUNCE_MS):
            relevant = [p for _, p in changes if p.endswith(".py")]
            if not relevant:
                continue
            try:
                result = _reload_plugin_pack()
                if result.get("ok"):
                    logger.info(
                        "[%s] plugin-pack auto-reloaded: %d modules (%d files changed)",
                        source,
                        len(result.get("imported", [])),
                        len(relevant),
                    )
                else:
                    logger.warning(
                        "[%s] plugin-pack reload reported errors: %s",
                        source, result.get("errors", []),
                    )
            except Exception:
                logger.exception("[%s] plugin-pack auto-reload raised", source)

    t = threading.Thread(
        target=_watch_loop,
        name=f"plugin-pack-watcher-{source}",
        daemon=True,
    )
    t.start()
    logger.info("[%s] plugin-pack watcher started on %s", source, _PLUGINS_DIR)
