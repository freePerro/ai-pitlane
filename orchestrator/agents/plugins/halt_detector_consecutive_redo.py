"""Halt detector: fires when any live work-order has been sent back
``threshold`` or more times.

Reads ``redo_count`` from the work-order's frontmatter — the counter
:mod:`orchestrator.redo_policy` bumps on every reviewer ``redo`` that
re-queues the order (2026-09-01). Only orders still in play count:
``pending`` (waiting to go again) and ``in_progress`` (going again now). A
``blocked`` order has already stopped; a landed one is done.

History: until 2026-09-01 this detector counted the literal ``**The Delta:**``
inside ``## Worker status updates`` on ``pending`` orders. Nothing in the repo
ever wrote that string, the finalizer's ``- **Delta:**`` went to the Manifest
section, and a redo left the order at ``in_progress`` or ``ready_for_review`` —
three independent reasons it could never fire. It is now a reader of the one
counter the redo path maintains, and a test proves it goes red.
"""
from __future__ import annotations

import re
from pathlib import Path

from orchestrator.agents import register
from orchestrator.agents.protocols import HaltDetector, HaltSignal, SystemState
from orchestrator.redo_policy import read_frontmatter_fields

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)
_UPDATES_HEADER_RE = re.compile(r"^##\s+Worker status updates\s*$", re.MULTILINE)
_NEXT_SECTION_RE = re.compile(r"^##\s+", re.MULTILINE)
_LIVE_STATUSES = frozenset({"pending", "in_progress"})


@register("halt_detector", "consecutive_redo")
class ConsecutiveRedoHaltDetector(HaltDetector):
    """Halts when any pending or in-progress work-order carries
    ``redo_count >= threshold`` in its frontmatter."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "work_orders_dir": {
                    "type": "string",
                    "description": "Directory of work-order .md files whose redo_count this detector reads.",
                },
                "threshold": {
                    "type": "integer", "default": 3, "minimum": 1,
                    "description": (
                        "redo_count at or above which the run halts. The redo node's own "
                        "max_redos (default 1) blocks an order first; this is the belt over "
                        "that suspender for graphs that raise it."
                    ),
                },
                "enabled": {"type": "boolean", "default": True,
                            "description": "Set false to keep the node wired but silent."},
            },
            "required": ["work_orders_dir"],
            "additionalProperties": False,
        }

    def __init__(
        self,
        work_orders_dir: str = "",
        threshold: int = 3,
        enabled: bool = True,
    ) -> None:
        self.enabled = bool(enabled)
        self.threshold = int(threshold)
        self.work_orders_dir = Path(work_orders_dir).expanduser() if work_orders_dir else None

    def tick(self, state: SystemState) -> HaltSignal | None:
        if not self.enabled or self.work_orders_dir is None:
            return None
        if not self.work_orders_dir.is_dir():
            return None

        offenders: list[tuple[str, int]] = []
        for path in sorted(self.work_orders_dir.glob("*.md")):
            text = path.read_text(encoding="utf-8", errors="replace")
            if not _FRONTMATTER_RE.match(text):
                continue
            fields = read_frontmatter_fields(text)
            status = str(fields.get("status", "")).strip().strip("\"'").lower()
            if status not in _LIVE_STATUSES:
                continue
            try:
                count = int(str(fields.get("redo_count", "0")).strip().strip("\"'") or 0)
            except ValueError:
                continue
            if count >= self.threshold:
                offenders.append((str(fields.get("slice_id") or path.stem).strip(), count))

        if not offenders:
            return None

        reasons = ", ".join(f"{sid} ({n} redos)" for sid, n in offenders)
        return HaltSignal(
            detector_kind="consecutive_redo",
            severity="blocker",
            reason=(
                f"redo-loop: work-order(s) at or above redo threshold "
                f"{self.threshold}: {reasons}. "
                "Stop dispatching and read the ## Reviewer feedback on each."
            ),
            arbitration_file=None,
        )
