"""Agent registry + resolver for the mode-picker orchestrator.

Each concrete agent module (``scanner_adversarial.py``,
``reviewer_local_ai.py``, ``implementer_claude_cli.py``, …)
registers itself via the ``@register(role, kind)`` decorator. Modes
resolve agents at startup via ``resolve(role, kind, **kwargs)``.

Roles: ``"scanner"``, ``"reviewer"``, ``"implementer"``, ``"halt_detector"``.

Example::

    from orchestrator.agents import register, Scanner

    @register("scanner", "adversarial_two_pass")
    class AdversarialScanner(Scanner):
        def scan(self, scope):
            ...
"""
from __future__ import annotations

import inspect
import logging

from collections.abc import Callable
from typing import Any, TypeVar

from .protocols import (
    ExecutionContext,
    Finding,
    FindingsReport,
    ForEachBatch,
    ForEachItem,
    ForEachItemResult,
    ForEachResultBatch,
    HaltDetector,
    HaltSignal,
    Implementer,
    ImplementerResult,
    Reviewer,
    Scanner,
    ScanScope,
    Severity,
    SystemState,
    Verdict,
    VerdictLabel,
)

__all__ = [
    "ExecutionContext",
    "Finding",
    "FindingsReport",
    "ForEachBatch",
    "ForEachItem",
    "ForEachItemResult",
    "ForEachResultBatch",
    "HaltDetector",
    "HaltSignal",
    "Implementer",
    "ImplementerResult",
    "Reviewer",
    "Scanner",
    "ScanScope",
    "Severity",
    "SystemState",
    "Verdict",
    "VerdictLabel",
    "register",
    "resolve",
    "list_kinds",
    "KINDS_BY_ROLE",
    "UnknownAgentError",
    "DuplicateRegistrationError",
]


T = TypeVar("T")

# (role, kind) → class
logger = logging.getLogger(__name__)

_REGISTRY: dict[tuple[str, str], type] = {}


# Role → set of registered kinds. Populated as classes register.
# `VALID_ROLES` is the authoritative list — if you add a role here,
# the registry's KINDS_BY_ROLE auto-grows and every error message
# references a single source of truth (dogfood fix 2026-04-18).
VALID_ROLES: tuple[str, ...] = (
    "scanner", "reviewer", "implementer", "halt_detector",
    "supervisor",       # PO-1 (2026-04-18): pluggable Supervisor role
    "router",           # PO-2 (2026-04-18): pluggable Router role
    "budget_enforcer",  # PO-6 (2026-04-18): pluggable budget enforcement
    "primitive",        # DAG-safe graph primitives such as foreach/fan-in
)
KINDS_BY_ROLE: dict[str, set[str]] = {role: set() for role in VALID_ROLES}


class UnknownAgentError(KeyError):
    """No registered class for (role, kind)."""


class DuplicateRegistrationError(ValueError):
    """A class tried to register under an already-claimed (role, kind)."""


def register(role: str, kind: str) -> Callable[[type[T]], type[T]]:
    """Decorator: register a class under (role, kind).

    Raises DuplicateRegistrationError if the pair is already taken
    (prevents silent shadowing of a plugin by a second import).
    """
    if role not in VALID_ROLES:
        raise ValueError(
            f"unknown role {role!r}; valid roles: {list(VALID_ROLES)}"
        )

    def decorator(cls: type[T]) -> type[T]:
        key = (role, kind)
        if key in _REGISTRY:
            existing = _REGISTRY[key]
            if existing is cls:
                # Idempotent re-import (e.g. pytest reload) — no-op.
                return cls
            raise DuplicateRegistrationError(
                f"({role!r}, {kind!r}) already registered to {existing!r}; "
                f"cannot re-register to {cls!r}"
            )
        _REGISTRY[key] = cls
        KINDS_BY_ROLE[role].add(kind)
        # Set the class's `kind` attribute for convenience — plugins
        # don't need to duplicate the string in their class body.
        cls.kind = kind  # type: ignore[attr-defined]
        return cls

    return decorator


def resolve(role: str, kind: str, **kwargs: Any) -> Any:
    """Instantiate the registered class for (role, kind).

    Raises UnknownAgentError if nothing is registered.
    """
    key = (role, kind)
    if key not in _REGISTRY:
        raise UnknownAgentError(
            f"no {role!r} registered under kind {kind!r}; "
            f"known {role} kinds: {sorted(KINDS_BY_ROLE.get(role, set()))}"
        )
    return _REGISTRY[key](**kwargs)


def with_schema_defaults(plugin: Any, config: dict | None) -> dict:
    """``config`` with the plugin's own declared defaults filled in.

    Primitives receive config as a raw dict at call time and have no
    constructor, so — unlike an implementer, whose Python default arguments
    do the job — nothing applies what their ``config_schema`` declares.
    A default written only in the schema is documentation.

    Calling this makes the declared default the actual default, rather than
    the literal being repeated in the code where the two can drift.
    Explicitly-set falsy values (``0``, ``false``, ``""``) are respected:
    only a *missing* key is filled.
    """
    resolved = dict(config or {})
    getter = getattr(plugin, "config_schema", None)
    if not callable(getter):
        return resolved
    try:
        properties = (getter() or {}).get("properties") or {}
    except Exception:  # noqa: BLE001 - a broken schema must not break the node
        return resolved
    for key, spec in properties.items():
        if isinstance(spec, dict) and "default" in spec and key not in resolved:
            resolved[key] = spec["default"]
    return resolved


def accepted_config_keys(role: str, kind: str) -> set[str] | None:
    """Which config keys will this plugin's constructor actually take?

    Returns ``None`` when the constructor accepts ``**kwargs`` — meaning
    "anything", so a caller must not assume it can filter safely.

    Exists so that project-level defaults are injected only where a plugin
    can receive them. Five registered plugins take ``**kwargs``; blindly
    merging defaults into those would hand them keys they never declared.
    """
    cls = _REGISTRY.get((role, kind))
    if cls is None:
        return set()
    parameters = inspect.signature(cls).parameters
    for param in parameters.values():
        if param.kind is inspect.Parameter.VAR_KEYWORD:
            return None
    accepted = {
        name for name, param in parameters.items()
        if name != "self"
        and param.kind in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        )
    }

    # Config does not always arrive through the constructor. Primitives get
    # theirs at call time — ``run(inputs, execution_context, config)`` — and
    # most declare no ``__init__`` at all, so a constructor-only rule reports
    # that they accept nothing and no project default ever reaches them. The
    # picker, which *requires* work_orders_dir and repo_path, was the case
    # that surfaced it. A plugin's own config_schema() is its declaration of
    # what config it takes, whichever way it is delivered, so both count.
    getter = getattr(cls, "config_schema", None)
    if callable(getter):
        try:
            schema = getter()
        except Exception:  # noqa: BLE001 — a broken plugin must not break the run
            logger.warning("config_schema() raised for (%s, %s)", role, kind)
            schema = None
        if isinstance(schema, dict):
            props = schema.get("properties")
            if isinstance(props, dict):
                accepted |= set(props)
    return accepted


def declared_output_keys(role: str, kind: str) -> set[str]:
    """Which keys does this plugin declare it emits?

    The mirror of ``config_schema()``. A plugin describes what it *takes*
    there; ``output_schema()`` describes what it *gives*, so a downstream
    node can be filled from an upstream one instead of the runtime relying
    on a hardcoded list of key names someone thought of in advance.

    Returns an empty set when the plugin declares nothing — primitives have
    no base class to inherit a default from, so the attribute is probed
    rather than assumed, the same way ``node_edit`` probes
    ``config_schema``.
    """
    cls = _REGISTRY.get((role, kind))
    if cls is None:
        return set()
    getter = getattr(cls, "output_schema", None)
    if not callable(getter):
        return set()
    try:
        schema = getter()
    except Exception:  # noqa: BLE001 — a broken plugin must not break the run
        logger.warning("output_schema() raised for (%s, %s)", role, kind)
        return set()
    if not isinstance(schema, dict):
        return set()
    props = schema.get("properties")
    return set(props) if isinstance(props, dict) else set()


def list_kinds(role: str) -> list[str]:
    """Return the sorted list of registered kinds for a role."""
    return sorted(KINDS_BY_ROLE.get(role, set()))


def _reset_registry_for_tests() -> None:
    """Clear the registry. Test-only helper — never call in production.

    Exposed so tests can isolate from each other and from plugins
    that auto-register at import time.
    """
    _REGISTRY.clear()
    # Re-initialize KINDS_BY_ROLE from VALID_ROLES so adding a new
    # role in VALID_ROLES + calling reset behaves like the cold-
    # start path. (Before the dogfood fix this iterated over the
    # live dict and could leave empty entries for removed roles.)
    KINDS_BY_ROLE.clear()
    for role in VALID_ROLES:
        KINDS_BY_ROLE[role] = set()
