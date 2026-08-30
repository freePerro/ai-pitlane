---
slice_id: cq-s2-test-hooks
sprint: codequality-1
status: completed
estimate: 1-2h
depends_on: []
---

# S2 — Unit tests for `orchestrator/hooks.py`

## Goal
Add focused unit tests for the hook registry and `fire()` dispatcher. The
module is currently only integration-tested via graph_runtime — this slice adds
isolated coverage so future refactors are safe.

## Acceptance criteria
- New file `orchestrator/tests/test_hooks.py` with **≥ 6 tests**, all offline.
- Coverage of these behaviors:
  1. Registering a hook adds it to the registry under the given name.
  2. `fire(name, ...)` invokes every registered subscriber for `name` in registration order.
  3. Args and kwargs pass through `fire()` to subscribers unchanged.
  4. An exception in one subscriber does NOT block subsequent subscribers (error isolation).
  5. Unregistering a previously-registered hook removes it from the registry.
  6. `fire()` against a hook name that has no subscribers is a safe no-op (no exception).
- `python3 -m pytest orchestrator/tests/test_hooks.py -v` → all pass.
- Coverage of `orchestrator.hooks`: aim for ≥ 90% (run with `--cov=orchestrator.hooks --cov-report=term`).

## files_in
- `orchestrator/tests/test_hooks.py` (new file — author this)
- `orchestrator/hooks.py` (READ ONLY — do not modify)

## research_first
1. Read `orchestrator/hooks.py` in full to understand the exact public API (function names, signatures, registry shape).
2. Read `orchestrator/tests/test_watchdog_pure.py` and `orchestrator/tests/test_budget_enforcers.py` to match style:
   - Plain pytest functions (no class-based tests)
   - `from __future__ import annotations` at top
   - Module docstring describing what's covered
   - Helper fixtures via `tmp_path` / `monkeypatch` if needed (probably not for hooks)
3. Do NOT introduce new dependencies — pytest only, no `unittest.mock` is fine if needed but prefer plain functions.

## verify steps
```bash
python3 -m pytest orchestrator/tests/test_hooks.py -v
python3 -m pytest orchestrator/tests/test_hooks.py --cov=orchestrator.hooks --cov-report=term
```

Append a 5-line Verification Manifest (Delta / Assumption / Blind Spot / Test Gap / Verify cmd) to **## Worker status updates** below.

## Worker status updates

## Discovered
