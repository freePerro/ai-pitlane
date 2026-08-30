"""Orchestrator test conftest — ensures the built-in plugin registry
is populated before every test.

Existing suite tests (e.g. test_agents_registry.py, test_red_team_mode.py,
test_audit_fix_mode.py) call ``agents._reset_registry_for_tests()`` to
isolate their own registration semantics. That wipes every @register()
side-effect. Individual plugin-pack tests that inherit the registry
from a module-level import would then see an empty _REGISTRY when run
in the same pytest session.

This conftest runs before every test to re-seed _REGISTRY + KINDS_BY_ROLE
from the _builtin_registry module. Tests that explicitly want an empty
registry can still call ``agents._reset_registry_for_tests()`` inside
the test itself — the fixture only enforces the default, not the
invariant.
"""
from __future__ import annotations

import pytest


@pytest.fixture
def anyio_backend() -> str:
    """Run @pytest.mark.anyio tests on asyncio only (trio isn't installed)."""
    return "asyncio"


@pytest.fixture(autouse=True)
def _seed_builtin_plugin_registry():
    """Re-populate _REGISTRY with every built-in plugin before each test.

    Python caches imports, so after _reset_registry_for_tests() wipes
    the registry, re-importing the plugin modules is a no-op —
    @register() already fired. Manually re-insert each class instead.
    """
    # Import every plugin class once (pulls them into module globals
    # even if a previous test cleared the registry; @register's decorator
    # effect happens at first-import time but the class objects remain
    # accessible after).
    from orchestrator.agents import (
        _REGISTRY, KINDS_BY_ROLE,
        implementer_claude_cli, reviewer_local_ai, router_rule_based,
        scanner_adversarial, supervisor_deterministic_python,
    )
    from orchestrator.agents.plugins import (
        budget_enforcer_claude_counter, budget_enforcer_litellm,
        budget_enforcer_noop,
        implementer_c_specialist, implementer_gemma_local,
        implementer_sql_specialist, implementer_vue_specialist,
        primitive_foreach,
        reviewer_handoff_reporter,
        reviewer_master_aggregator, reviewer_security_focused,
        scanner_bandit_sast, scanner_clang_tidy, scanner_cppcheck,
        scanner_eslint, scanner_migration_safety,
        scanner_pip_audit_cves, scanner_semgrep, scanner_sqlfluff,
        scanner_vue_check,
    )

    wanted: list[tuple[str, str, type]] = [
        ("implementer", "claude_cli",
            implementer_claude_cli.ClaudeCliImplementer),
        ("reviewer",    "local_ai",
            reviewer_local_ai.LocalAIReviewer),
        ("router",      "rule_based",
            router_rule_based.RuleBasedRouter),
        ("scanner",     "adversarial_two_pass",
            scanner_adversarial.AdversarialScanner),
        ("supervisor",  "deterministic_python",
            supervisor_deterministic_python.DeterministicPythonSupervisor),
        ("budget_enforcer", "claude_counter",
            budget_enforcer_claude_counter.ClaudeDispatchCounterEnforcer),
        ("budget_enforcer", "litellm",
            budget_enforcer_litellm.LiteLLMBudgetEnforcer),
        ("budget_enforcer", "noop",
            budget_enforcer_noop.NoOpBudgetEnforcer),
        ("implementer", "c_specialist",
            implementer_c_specialist.CSpecialistImplementer),
        ("implementer", "gemma_local",
            implementer_gemma_local.GemmaLocalImplementer),
        ("implementer", "sql_specialist",
            implementer_sql_specialist.SqlSpecialistImplementer),
        ("implementer", "vue_specialist",
            implementer_vue_specialist.VueSpecialistImplementer),
        ("primitive", "foreach",
            primitive_foreach.ForEachPrimitive),
        ("primitive", "foreach_collect",
            primitive_foreach.ForEachCollectPrimitive),
        ("reviewer", "handoff_reporter",
            reviewer_handoff_reporter.HandoffReporterReviewer),
        ("reviewer", "master_aggregator",
            reviewer_master_aggregator.MasterAggregatorReviewer),
        ("reviewer", "security_focused",
            reviewer_security_focused.SecurityFocusedReviewer),
        ("scanner", "bandit_sast",
            scanner_bandit_sast.BanditSASTScanner),
        ("scanner", "clang_tidy",
            scanner_clang_tidy.ClangTidyScanner),
        ("scanner", "cppcheck",
            scanner_cppcheck.CppcheckScanner),
        ("scanner", "eslint",
            scanner_eslint.ESLintScanner),
        ("scanner", "migration_safety",
            scanner_migration_safety.MigrationSafetyScanner),
        ("scanner", "pip_audit_cves",
            scanner_pip_audit_cves.PipAuditCVEScanner),
        ("scanner", "semgrep",
            scanner_semgrep.SemgrepScanner),
        ("scanner", "sqlfluff",
            scanner_sqlfluff.SqlfluffScanner),
        ("scanner", "vue_check",
            scanner_vue_check.VueCheckScanner),
    ]
    for role, kind, cls in wanted:
        key = (role, kind)
        if key not in _REGISTRY:
            _REGISTRY[key] = cls
            KINDS_BY_ROLE.setdefault(role, set()).add(kind)
    # Force-import every plugin module so @register decorators fire (no-op
    # on subsequent runs since Python caches modules; first-import populates
    # the snapshot). Trust the decorator's side-effect rather than re-deriving
    # role/kind from class hierarchy — primitives have no ABC, and some
    # reviewers (e.g. StaticChecksReviewer) are duck-typed.
    import importlib
    import pkgutil
    from orchestrator.agents import plugins as plugins_pkg
    for mod in pkgutil.iter_modules(plugins_pkg.__path__):
        if not mod.name.startswith("_"):
            importlib.import_module(f"{plugins_pkg.__name__}.{mod.name}")

    # Restore from session-cached snapshot. Built lazily on first call,
    # captures every (role, kind) the decorators populated.
    snapshot = _registry_snapshot()
    for key, cls in snapshot.items():
        if key not in _REGISTRY:
            _REGISTRY[key] = cls
            role, kind = key
            KINDS_BY_ROLE.setdefault(role, set()).add(kind)
    yield


_REGISTRY_SNAPSHOT: dict | None = None


def _registry_snapshot() -> dict:
    """Cache _REGISTRY's post-import contents for cross-test restoration.

    Built on first access (after plugin modules have been imported). Tests
    that wipe the registry get reseeded from this frozen snapshot.
    """
    global _REGISTRY_SNAPSHOT
    if _REGISTRY_SNAPSHOT is None:
        from orchestrator.agents import _REGISTRY
        _REGISTRY_SNAPSHOT = dict(_REGISTRY)
    return _REGISTRY_SNAPSHOT
