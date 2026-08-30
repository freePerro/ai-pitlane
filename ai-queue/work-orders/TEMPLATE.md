---
slice_id: wo-000-short-name
status: draft
priority: 100
depends_on: []
slice_type: python
---

# WO-000 — one line saying what this changes

<!--
  Copy this file, rename it, and set `status: pending` when it is ready to
  run. The picker only takes `pending`, so a half-written work-order sitting
  here is harmless.

  Ordering: `priority` first (default 100, lower runs earlier), then
  FILENAME. Not modification time — that used to be the rule and a `git
  checkout` could silently reorder your queue.

  This file is skipped by the picker because it is called TEMPLATE.md.
-->

## Goal

One paragraph. What should be true afterwards that is not true now, and why
it is worth doing. Write it for someone who has not read the code.

## Acceptance criteria

The part that decides whether the run passed, so make every line checkable.

- A specific, observable change — name the file and the symbol.
- The command that proves it, and its expected result:
  `python3 -m pytest` passes with no failures.
- New tests covering the behaviour, not just the function existing.
- Exactly one commit.

## files_in

The picker reads the CURRENT CONTENTS of every path listed here out of the
target repo and inlines them above this text, so the agent sees real code
instead of guessing. Backticked paths, relative to the target repo. A file
that does not exist yet is fine — that is how you ask for a new one.

- `src/pkg/thing.py`
- `tests/test_thing.py`

## research_first

Optional. What to read before writing anything, and what to notice in it.
Use this to point at the existing pattern you want matched.

1. Read `src/pkg/thing.py` — note that X is already handled by Y.
2. Match the style of `tests/test_other.py`: plain pytest functions, no mocks.

## out_of_scope

No special machinery — it works because agents respect it, and because an
implementer node's standing instructions can insist that they do. Be
specific; "don't break anything" is not a constraint.

- Do not change the public signature of `thing()`.
- Do not add a dependency.
