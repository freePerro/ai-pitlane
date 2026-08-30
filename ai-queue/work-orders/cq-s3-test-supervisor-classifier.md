---
slice_id: cq-s3-test-supervisor-classifier
sprint: codequality-1
status: completed
estimate: 2h
depends_on: []
---

# S3 — Unit tests for `orchestrator/supervisor_classifier.py`

## Goal
Add unit tests for the deterministic state-machine classifier (271 lines).
Every public function gets at least one direct test; cover every classification
branch with a beacon-state fixture dict.

## Acceptance criteria
- New file `orchestrator/tests/test_supervisor_classifier.py` with **≥ 10 tests**, all offline.
- Every public (non-`_` prefixed) function in `supervisor_classifier.py` has at least one direct test.
- Edge cases covered:
  - Empty beacon dict.
  - Missing required keys.
  - Malformed values (None where a string is expected, wrong types).
  - Conflicting indicators that test branch-precedence rules.
- All tests synthesize beacon dicts in-memory — do NOT read real beacon files.
- `python3 -m pytest orchestrator/tests/test_supervisor_classifier.py -v` → all pass.
- Coverage of `orchestrator.supervisor_classifier`: ≥ 85%.

## files_in
- `orchestrator/tests/test_supervisor_classifier.py` (new file — author this)
- `orchestrator/supervisor_classifier.py` (READ ONLY)
- `orchestrator/supervisor_deterministic_python.py` (READ ONLY — to see how the classifier is consumed and what beacon-dict shape it receives)

## research_first
1. Read `orchestrator/supervisor_classifier.py` in full. Map out every public function and every classification branch.
2. Read `orchestrator/supervisor_deterministic_python.py` to see how the classifier is called — what shape of beacon dict gets passed in.
3. Read `orchestrator/tests/test_watchdog_pure.py` to match the existing test-file style.

## verify steps
```bash
python3 -m pytest orchestrator/tests/test_supervisor_classifier.py -v
python3 -m pytest orchestrator/tests/test_supervisor_classifier.py --cov=orchestrator.supervisor_classifier --cov-report=term
```

Append a 5-line Verification Manifest to **## Worker status updates**.

## Worker status updates

## Discovered
