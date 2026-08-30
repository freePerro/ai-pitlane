---
slice_id: cq-s4-test-local-ai-reviewer
sprint: codequality-1
status: completed
estimate: 1-2h
depends_on: []
---

# S4 — Unit tests for `orchestrator/local_ai_reviewer.py`

## Goal
Cover the four primitives in `local_ai_reviewer.py` (158 lines):
`_build_messages`, `_call_local_llm`, `_extract_json`, `_load_config`.
**All tests must be fully offline** — mock `httpx` so no real network calls happen.

## Acceptance criteria
- New file `orchestrator/tests/test_local_ai_reviewer.py` with **≥ 8 tests**.
- Coverage of these behaviors:
  - `_build_messages`: system + user message shape; long inputs preserved (not silently truncated).
  - `_call_local_llm`: correct httpx request shape (URL, headers, JSON body); successful 200 path; non-200 response path; timeout path; retry behavior IF the function implements it (read source first).
  - `_extract_json`: well-formed JSON; JSON inside ```json fenced blocks; JSON embedded in prose; malformed input → expected error / fallback (read source for the contract).
  - `_load_config`: config file present (returns dict); config file absent (returns empty / default per source); malformed JSON in config (expected behavior per source).
- httpx is mocked via `monkeypatch` patching `httpx.post` / `httpx.Client.post` (whichever the source uses) — do NOT add `respx` or other dependencies.
- `python3 -m pytest orchestrator/tests/test_local_ai_reviewer.py -v` → all pass.
- No real network: visually confirm by reading the test file — every test that touches `_call_local_llm` must replace httpx with a mock.
- Coverage of `orchestrator.local_ai_reviewer`: ≥ 85%.

## files_in
- `orchestrator/tests/test_local_ai_reviewer.py` (new file — author this)
- `orchestrator/local_ai_reviewer.py` (READ ONLY)

## research_first
1. Read `orchestrator/local_ai_reviewer.py` in full first. Note the exact httpx import and call site so the mock patches the right symbol.
2. Grep `orchestrator/tests/` for existing httpx-mocking patterns: `grep -l "httpx" orchestrator/tests/*.py` — match what's already there.
3. The config file path is read from the env var `ORCHESTRATOR_REVIEWER_CONFIG` if set, else `~/.config/ai-pitlane/reviewer.json`. Tests should `monkeypatch.setenv` to point at a `tmp_path` file so they don't read the real user config.

## verify steps
```bash
python3 -m pytest orchestrator/tests/test_local_ai_reviewer.py -v
python3 -m pytest orchestrator/tests/test_local_ai_reviewer.py --cov=orchestrator.local_ai_reviewer --cov-report=term
```

Append a 5-line Verification Manifest to **## Worker status updates**.

## Worker status updates

## Discovered
