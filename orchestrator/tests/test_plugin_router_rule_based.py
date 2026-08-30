"""Tests for the RuleBasedRouter plugin (PO-2)."""
from __future__ import annotations

from pathlib import Path

import pytest

# Force plugin registration at import time:
from orchestrator.agents import (
    list_kinds,
    resolve,
    router_rule_based,  # noqa: F401
)
from orchestrator.agents.protocols import Router, Task
from orchestrator.agents.router_rule_based import RuleBasedRouter


@pytest.fixture(autouse=True)
def _ensure_plugin_registered():
    """Re-register the router plugin before each test. Protects against
    test-ordering where another test's fixture wipes the registry."""
    from orchestrator.agents import _REGISTRY, KINDS_BY_ROLE
    key = ("router", "rule_based")
    if key not in _REGISTRY:
        _REGISTRY[key] = RuleBasedRouter
        KINDS_BY_ROLE.setdefault("router", set()).add("rule_based")
    yield


def make_task(file_paths=None, tags=None) -> Task:
    """Helper to build a Task with the fields tests typically care about."""
    return Task(
        task_md_path=Path("/tmp/fake_task.md"),
        file_paths=list(file_paths or []),
        tags=list(tags or []),
    )


def test_router_registered_under_kind_rule_based():
    """Plugin registered under (router, rule_based)."""
    assert "rule_based" in list_kinds("router")


def test_resolve_returns_a_router_instance():
    """resolve() returns something isinstance of Router."""
    assert isinstance(resolve("router", "rule_based"), Router)


def test_file_glob_rule_matches_c_extension():
    """file_glob rule matches .c files."""
    router = RuleBasedRouter()
    config = {"rules": [
        {"match": {"type": "file_glob", "value": "**/*.c"}, "target": "c_specialist"},
    ]}
    task = make_task(file_paths=["foo.c"])
    assert router.route(task, ["c_specialist", "claude_cli"], config) == "c_specialist"


def test_file_glob_rule_matches_nested_path():
    """file_glob supports nested paths via PurePath.match for ** recursion."""
    router = RuleBasedRouter()
    config = {"rules": [
        {"match": {"type": "file_glob", "value": "**/*.py"}, "target": "py_spec"},
    ]}
    task = make_task(file_paths=["tgd/routers/me.py"])
    assert router.route(task, ["py_spec"], config) == "py_spec"


def test_file_regex_rule_case_insensitive():
    """file_regex compiles with re.IGNORECASE — mixed-case matches."""
    router = RuleBasedRouter()
    config = {"rules": [
        {"match": {"type": "file_regex", "value": r"_TEST\.py$"}, "target": "test_impl"},
    ]}
    task = make_task(file_paths=["foo_test.py"])
    assert router.route(task, ["test_impl"], config) == "test_impl"


def test_tag_rule_matches_when_tag_in_task_tags():
    """tag rule matches when task.tags contains the value."""
    router = RuleBasedRouter()
    config = {"rules": [
        {"match": {"type": "tag", "value": "language:c"}, "target": "c_specialist"},
    ]}
    task = make_task(tags=["language:c"])
    assert router.route(task, ["c_specialist"], config) == "c_specialist"


def test_any_rule_always_matches():
    """'any' match type always returns True — even with empty task."""
    router = RuleBasedRouter()
    config = {"rules": [{"match": {"type": "any"}, "target": "any_impl"}]}
    assert router.route(make_task(), ["any_impl"], config) == "any_impl"


def test_first_match_wins_in_rule_order():
    """When two rules match, the earlier one in the list wins."""
    router = RuleBasedRouter()
    config = {"rules": [
        {"match": {"type": "any"}, "target": "first_impl"},
        {"match": {"type": "any"}, "target": "second_impl"},
    ]}
    assert router.route(
        make_task(), ["first_impl", "second_impl"], config,
    ) == "first_impl"


def test_falls_through_to_default_target_when_no_rule_matches():
    """When no rule matches, fall through to default_target."""
    router = RuleBasedRouter()
    config = {
        "rules": [
            {"match": {"type": "file_glob", "value": "**/*.c"}, "target": "c_specialist"},
        ],
        "default_target": "claude_cli",
    }
    task = make_task(file_paths=["README.md"])
    assert router.route(
        task, ["c_specialist", "claude_cli"], config,
    ) == "claude_cli"


def test_raises_when_no_rule_matches_and_default_missing():
    """No rule match + no default_target → ValueError."""
    router = RuleBasedRouter()
    config = {"rules": [
        {"match": {"type": "file_glob", "value": "**/*.c"}, "target": "c_specialist"},
    ]}
    task = make_task(file_paths=["README.md"])
    with pytest.raises(ValueError, match="no rule matched"):
        router.route(task, ["c_specialist"], config)


def test_raises_when_matched_rule_target_not_in_available():
    """Matched rule target not in available implementers → ValueError."""
    router = RuleBasedRouter()
    config = {"rules": [{"match": {"type": "any"}, "target": "c_specialist"}]}
    task = make_task()
    with pytest.raises(ValueError, match="not in available"):
        router.route(task, ["claude_cli"], config)


def test_raises_on_unknown_match_type():
    """Unknown match type → ValueError with clear message."""
    router = RuleBasedRouter()
    config = {"rules": [{"match": {"type": "bogus", "value": "x"}, "target": "impl"}]}
    task = make_task(file_paths=["foo.c"])
    with pytest.raises(ValueError, match="unknown match type"):
        router.route(task, ["impl"], config)
