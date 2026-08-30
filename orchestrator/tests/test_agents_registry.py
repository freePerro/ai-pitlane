"""Registry roundtrip tests for the D52 v3 agent protocol."""
from __future__ import annotations

import pytest

from orchestrator import agents


class _StubScanner(agents.Scanner):
    def scan(self, scope):  # pragma: no cover — stub
        return agents.FindingsReport(scanner_kind=self.kind)


def test_register_and_resolve_roundtrip():
    agents._reset_registry_for_tests()

    @agents.register("scanner", "stub_roundtrip")
    class S(_StubScanner):
        pass

    instance = agents.resolve("scanner", "stub_roundtrip")
    assert isinstance(instance, S)
    assert instance.kind == "stub_roundtrip"


def test_resolve_unknown_raises_unknown_agent_error():
    agents._reset_registry_for_tests()

    with pytest.raises(agents.UnknownAgentError):
        agents.resolve("scanner", "does_not_exist")


def test_register_unknown_role_raises_valueerror():
    agents._reset_registry_for_tests()
    with pytest.raises(ValueError):
        @agents.register("nonsense_role", "x")
        class _X(_StubScanner):
            pass


def test_duplicate_registration_raises():
    agents._reset_registry_for_tests()

    @agents.register("scanner", "dupe_kind")
    class S1(_StubScanner):
        pass

    with pytest.raises(agents.DuplicateRegistrationError):
        @agents.register("scanner", "dupe_kind")
        class S2(_StubScanner):
            pass


def test_duplicate_registration_of_same_class_is_idempotent():
    """Re-importing the same module (e.g. pytest reload) must not
    raise — it's not a real duplicate, just the same class twice."""
    agents._reset_registry_for_tests()

    @agents.register("scanner", "same_class")
    class S(_StubScanner):
        pass

    # Re-register the exact same class object
    decorated_twice = agents.register("scanner", "same_class")(S)
    assert decorated_twice is S


def test_list_kinds_returns_sorted():
    agents._reset_registry_for_tests()

    @agents.register("scanner", "z_last")
    class Z(_StubScanner):
        pass

    @agents.register("scanner", "a_first")
    class A(_StubScanner):
        pass

    assert agents.list_kinds("scanner") == ["a_first", "z_last"]


def test_list_kinds_unknown_role_returns_empty():
    agents._reset_registry_for_tests()
    assert agents.list_kinds("scanner") == []


def test_resolve_passes_kwargs_to_constructor():
    agents._reset_registry_for_tests()

    @agents.register("scanner", "kwargs_test")
    class S(agents.Scanner):
        def __init__(self, *, alpha: int = 0, beta: str = "") -> None:
            self.alpha = alpha
            self.beta = beta

        def scan(self, scope):  # pragma: no cover
            return agents.FindingsReport()

    s = agents.resolve("scanner", "kwargs_test", alpha=42, beta="hello")
    assert s.alpha == 42
    assert s.beta == "hello"


def test_protocol_classes_are_abstract():
    """Scanner/Reviewer/Implementer/HaltDetector MUST be ABCs — a
    plugin that forgets to implement the abstract method should
    fail at instantiation, not silently succeed."""
    agents._reset_registry_for_tests()

    with pytest.raises(TypeError):
        agents.Scanner()  # type: ignore[abstract]
    with pytest.raises(TypeError):
        agents.Reviewer()  # type: ignore[abstract]
    with pytest.raises(TypeError):
        agents.Implementer()  # type: ignore[abstract]
    with pytest.raises(TypeError):
        agents.HaltDetector()  # type: ignore[abstract]


def test_findings_report_counts_by_severity():
    report = agents.FindingsReport(
        findings=[
            agents.Finding(severity="high", category="c", description="d"),
            agents.Finding(severity="high", category="c", description="d"),
            agents.Finding(severity="medium", category="c", description="d"),
            agents.Finding(severity="nit", category="c", description="d"),
        ],
    )
    counts = report.counts_by_severity()
    assert counts["high"] == 2
    assert counts["medium"] == 1
    assert counts["nit"] == 1
    assert counts["blocker"] == 0
    assert counts["low"] == 0


def test_scan_scope_rejects_empty():
    """Dogfood finding 2026-04-18: an empty ScanScope silently
    returning zero findings was a silent-failure class. Now raises."""
    with pytest.raises(ValueError, match="requires at least one"):
        agents.ScanScope()


def test_scan_scope_describe_covers_all_inputs():
    import pathlib
    s = agents.ScanScope(files=[pathlib.Path("a.py"), pathlib.Path("b.py")])
    desc = s.describe()
    assert "2 file" in desc
    assert "a.py" in desc
    assert agents.ScanScope(directory=pathlib.Path("x/y")).describe() == "directory x/y"
    assert agents.ScanScope(commit_sha="abcdef123456").describe() == "commit abcdef123456"
    assert "glob **/*.py" in agents.ScanScope(glob="**/*.py").describe()


def test_scan_scope_iter_files_resolves_relative_paths_and_filters(tmp_path):
    from pathlib import Path

    src = tmp_path / "src"
    nested = src / "nested"
    nested.mkdir(parents=True)
    py = nested / "a.py"
    js = nested / "a.js"
    py.write_text("print('x')", encoding="utf-8")
    js.write_text("console.log('x')", encoding="utf-8")

    scope = agents.ScanScope(directory=Path("src"))
    files = scope.iter_files(extensions={".py"}, base=tmp_path)

    assert files == [py]


def test_scan_scope_iter_files_dedupes_files_and_glob(tmp_path):
    from pathlib import Path

    src = tmp_path / "src"
    src.mkdir()
    py = src / "a.py"
    py.write_text("print('x')", encoding="utf-8")

    scope = agents.ScanScope(files=[Path("src/a.py")], glob="src/*.py")
    files = scope.iter_files(base=tmp_path)

    assert files == [py]


def test_scan_scope_iter_files_commit_scope_has_no_files():
    assert agents.ScanScope(commit_sha="abc123").iter_files() == []
