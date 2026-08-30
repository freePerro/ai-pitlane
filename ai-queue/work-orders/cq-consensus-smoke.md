---
slice_id: cq-consensus-smoke
sprint: codequality-1-consensus
status: complete
estimate: 5m
depends_on: []
---

# CQ Consensus Smoke — minimum-viable two-LLM dispatch

## Goal
Drive a single slice end-to-end through the two-LLM consensus graph
(impl_3090 + impl_5060 → diff_consensus → gate_contract). Deliberately
the smallest unambiguous spec: one new file, one helper function. Any
disagreement between the two implementers on this slice is purely
about LLM style (whitespace, type-hint preference), not correctness.

## Acceptance criteria
- New file `orchestrator/_consensus_smoke.py` exists.
- The file contains exactly one top-level function:
  `def consensus_smoke_ok() -> str: return "ok"`
- No other files are touched.

## files_in
- `orchestrator/_consensus_smoke.py` (new)

## verify steps
```bash
python3 -c "from orchestrator._consensus_smoke import consensus_smoke_ok; assert consensus_smoke_ok() == 'ok'"
```

## Worker status updates
- 2026-04-29T09:48:05Z — status -> in_progress — picked by orchestrator work_order_picker
