"""Synchronous hook/event bus for orchestrator lifecycle events.

Plugins subscribe via the @hook decorator; GraphRuntime fires at
well-known HookEvent points. Exceptions are isolated per-hook."""
from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Callable
from enum import Enum

logger = logging.getLogger(__name__)


class HookEvent(str, Enum):
    """Lifecycle events the GraphRuntime fires at."""

    ON_STARTUP = "on_startup"
    ON_SHUTDOWN = "on_shutdown"
    BEFORE_RUN = "before_run"
    AFTER_RUN = "after_run"
    BEFORE_NODE_EXECUTE = "before_node_execute"
    AFTER_NODE_EXECUTE = "after_node_execute"
    ON_NODE_FAILURE = "on_node_failure"
    GRAPH_SAVED = "graph_saved"


# HookEvent -> list of (priority, fn). Lower priority fires first.
_REGISTRY: dict[HookEvent, list[tuple[int, Callable]]] = defaultdict(list)


def hook(event: HookEvent, priority: int = 0) -> Callable[[Callable], Callable]:
    """Decorator. Registers a callable to fire on event with given priority."""

    def decorator(fn: Callable) -> Callable:
        _REGISTRY[event].append((priority, fn))
        _REGISTRY[event].sort(key=lambda x: x[0])
        return fn

    return decorator


def fire(event: HookEvent, **kwargs) -> None:
    """Invoke all registered hooks for event. Exceptions isolated per-hook."""
    for _priority, fn in _REGISTRY[event]:
        try:
            fn(**kwargs)
        except Exception as exc:
            logger.exception(
                "hook %s.%s failed on %s: %s",
                getattr(fn, "__module__", "?"),
                getattr(fn, "__name__", "?"),
                event.value,
                exc,
            )


def unregister(event: HookEvent, fn: Callable) -> None:
    """Remove a previously-registered callable. No-op if not present.

    Used by short-lived subscribers (e.g. an SSE connection) so the
    registry doesn't accumulate stale closures after the consumer
    disconnects.
    """
    _REGISTRY[event] = [(p, f) for p, f in _REGISTRY[event] if f is not fn]


def list_registered(event: HookEvent) -> list[Callable]:
    """Return callables registered for event, in priority order."""
    return [fn for _, fn in _REGISTRY[event]]


def _reset_for_tests() -> None:
    """Clear the hook registry — test-only helper."""
    _REGISTRY.clear()
