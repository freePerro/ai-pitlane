"""Halt detector: fires when any pending work-order has accumulated
N or more `## Worker status updates` Manifest entries without progressing
out of `pending`. Signal is "this slice has been re-dispatched too many
times — stop and let Doug intervene."

Reads work-orders from a configured directory. Counts Manifest entries
by looking for the literal `**The Delta:**` header inside the
`## Worker status updates` section of each .md file whose frontmatter
status is `pending`. Threshold default = 3.
"""
from __future__ import annotations

import re
from pathlib import Path

from orchestrator.agents import register
from orchestrator.agents.protocols import HaltDetector, HaltSignal, SystemState


_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)
_STATUS_RE = re.compile(r"^status:\s*(\S+)", re.MULTILINE)
_SLICE_ID_RE = re.compile(r"^slice_id:\s*(\S+)", re.MULTILINE)
_UPDATES_HEADER_RE = re.compile(r"^##\s+Worker status updates\s*$", re.MULTILINE)
_NEXT_SECTION_RE = re.compile(r"^##\s+", re.MULTILINE)
_DELTA_MARKER = "**The Delta:**"


@register("halt_detector", "consecutive_redo")
class ConsecutiveRedoHaltDetector(HaltDetector):
    """Halts when any pending work-order has >= threshold Manifest
    entries in its ## Worker status updates section."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "work_orders_dir": {"type": "string"},
                "threshold": {"type": "integer", "default": 3, "minimum": 1},
                "enabled": {"type": "boolean", "default": True},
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
        self.work_orders_dir = Path(work_orders_dir) if work_orders_dir else None

    def tick(self, state: SystemState) -> HaltSignal | None:
        if not self.enabled or self.work_orders_dir is None:
            return None
        if not self.work_orders_dir.is_dir():
            return None

        offenders: list[tuple[str, int]] = []
        for path in sorted(self.work_orders_dir.glob("*.md")):
            text = path.read_text(encoding="utf-8", errors="replace")
            fm_match = _FRONTMATTER_RE.match(text)
            if not fm_match:
                continue
            fm = fm_match.group(1)
            status_m = _STATUS_RE.search(fm)
            if not status_m or status_m.group(1).lower() != "pending":
                continue
            slice_m = _SLICE_ID_RE.search(fm)
            slice_id = slice_m.group(1) if slice_m else path.stem

            body = text[fm_match.end():]
            hdr = _UPDATES_HEADER_RE.search(body)
            if not hdr:
                continue
            section_start = hdr.end()
            next_hdr = _NEXT_SECTION_RE.search(body, pos=section_start)
            section = body[section_start: next_hdr.start() if next_hdr else len(body)]
            count = section.count(_DELTA_MARKER)
            if count >= self.threshold:
                offenders.append((slice_id, count))

        if not offenders:
            return None

        reasons = ", ".join(f"{sid} ({n} redos)" for sid, n in offenders)
        return HaltSignal(
            detector_kind="consecutive_redo",
            severity="blocker",
            reason=(
                f"work-order(s) at or above redo threshold "
                f"{self.threshold}: {reasons}. "
                "Stop dispatching and review the rationale appended to each."
            ),
            arbitration_file=None,
        )
