"""Tests for the synchronous hook registry."""
from __future__ import annotations

import logging

import pytest

from orchestrator.hooks import (
    HookEvent,
    _reset_for_tests,
    fire,
    hook,
    list_registered,
)


@pytest.fixture(autouse=True)
def _empty_hook_registry():
    _reset_for_tests()
    yield
    _reset_for_tests()


def test_hook_decorator_registers_callable_and_returns_original():
    def subscriber(**kwargs):
        return kwargs

    decorated = hook(HookEvent.ON_STARTUP)(subscriber)

    assert decorated is subscriber
    assert list_registered(HookEvent.ON_STARTUP) == [subscriber]


def test_hooks_fire_in_priority_order_with_lowest_priority_first():
    calls: list[str] = []

    @hook(HookEvent.BEFORE_RUN, priority=20)
    def later(**_kwargs):
        calls.append("later")

    @hook(HookEvent.BEFORE_RUN, priority=-10)
    def earlier(**_kwargs):
        calls.append("earlier")

    @hook(HookEvent.BEFORE_RUN, priority=0)
    def middle(**_kwargs):
        calls.append("middle")

    fire(HookEvent.BEFORE_RUN)

    assert calls == ["earlier", "middle", "later"]
    assert list_registered(HookEvent.BEFORE_RUN) == [earlier, middle, later]


def test_fire_passes_keyword_arguments_to_multiple_subscribers():
    received: list[tuple[str, dict[str, object]]] = []

    @hook(HookEvent.AFTER_NODE_EXECUTE)
    def first(**kwargs):
        received.append(("first", kwargs))

    @hook(HookEvent.AFTER_NODE_EXECUTE)
    def second(**kwargs):
        received.append(("second", kwargs))

    fire(HookEvent.AFTER_NODE_EXECUTE, node_id="build", duration_ms=42)

    assert received == [
        ("first", {"node_id": "build", "duration_ms": 42}),
        ("second", {"node_id": "build", "duration_ms": 42}),
    ]


def test_fire_isolates_exceptions_and_continues_to_later_hooks(caplog):
    calls: list[str] = []

    @hook(HookEvent.ON_NODE_FAILURE)
    def broken(**_kwargs):
        calls.append("broken")
        raise RuntimeError("boom")

    @hook(HookEvent.ON_NODE_FAILURE)
    def still_runs(**_kwargs):
        calls.append("still_runs")

    with caplog.at_level(logging.ERROR, logger="orchestrator.hooks"):
        fire(HookEvent.ON_NODE_FAILURE, node_id="compile")

    assert calls == ["broken", "still_runs"]
    assert "hook" in caplog.text
    assert "failed on on_node_failure" in caplog.text
    assert "boom" in caplog.text


def test_reset_for_tests_unregisters_all_hooks():
    @hook(HookEvent.ON_SHUTDOWN)
    def subscriber(**_kwargs):
        raise AssertionError("should not fire after reset")

    assert list_registered(HookEvent.ON_SHUTDOWN) == [subscriber]

    _reset_for_tests()

    assert list_registered(HookEvent.ON_SHUTDOWN) == []
    fire(HookEvent.ON_SHUTDOWN)


def test_fire_on_unregistered_hook_is_a_noop():
    fire(HookEvent.BEFORE_NODE_EXECUTE, node_id="nothing-registered")

    assert list_registered(HookEvent.BEFORE_NODE_EXECUTE) == []


def test_registries_are_isolated_by_event():
    @hook(HookEvent.BEFORE_RUN)
    def before(**_kwargs):
        raise AssertionError("wrong event fired")

    after_calls: list[str] = []

    @hook(HookEvent.AFTER_RUN)
    def after(**_kwargs):
        after_calls.append("after")

    fire(HookEvent.AFTER_RUN)

    assert after_calls == ["after"]
    assert list_registered(HookEvent.BEFORE_RUN) == [before]
    assert list_registered(HookEvent.AFTER_RUN) == [after]
