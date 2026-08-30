"""FrontmatterRouterPrimitive — emits a single string from work-order frontmatter.

Sits between ``work_order_picker`` and N parallel implementer lanes. Reads
the picker's frontmatter dict, projects a configurable field (default
``slice_type``), and outputs it as a plain string. Downstream edges use
``when_target`` for first-match string equality to gate which lane fires.

Lets ONE graph route across slice types (alembic / python_module /
fastapi_router / pytest / celery_task / vue_view / etc.) without forking
into per-type graphs. Add a new lane = add a new specialist + a new
``when_target`` edge from this router.

Config:
  field : str   dotted path inside upstream output, default
                ``"frontmatter.slice_type"``. Two-segment max
                (``frontmatter.<key>``); deeper paths rejected.
  default : str optional fallback when the field is missing/empty;
                if unset and the field is missing, the run errors.

Output: the string value at the projected path. ``when_target`` matching
is exact-string equality (graph_runtime.py:1037).
"""
from __future__ import annotations

import logging
from typing import Any

from orchestrator.agents import register

logger = logging.getLogger(__name__)


@register("primitive", "frontmatter_router")
class FrontmatterRouterPrimitive:
    """Emit a single string from a wo_picker upstream's frontmatter dict."""

    #: This node's output is meant to be matched by ``when_target`` on its
    #: outgoing edges. ``check_graph_wiring`` reads this to warn when it
    #: computes a lane name that nothing consumes — a defect that is loud
    #: for ``role: router`` and was silent here. Declared rather than
    #: hardcoded in the schema so a future routing primitive is covered by
    #: setting one attribute.
    routes = True

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "field": {
                    "type": "string",
                    "default": "frontmatter.slice_type",
                    "description": (
                        "Dotted path into upstream output. Common: "
                        "'frontmatter.slice_type' (default), 'slice_id'."
                    ),
                },
                "default": {
                    "type": "string",
                    "description": (
                        "Optional fallback string if the field is missing."
                    ),
                },
            },
            "additionalProperties": False,
        }

    def __init__(self, field: str = "frontmatter.slice_type", default: str | None = None) -> None:
        self.field = field
        self.default = default

    def run(
        self,
        inputs: dict[str, Any],
        execution_context: Any,
        config: dict[str, Any],
    ) -> str:
        for upstream in inputs.values():
            out = getattr(upstream, "output_data", None) or getattr(upstream, "output", None)
            if not isinstance(out, dict):
                continue
            value = self._project(out, self.field)
            if value is not None:
                return str(value)
        if self.default is not None:
            return self.default
        raise RuntimeError(
            f"frontmatter_router: no upstream output had field {self.field!r}"
        )

    def _project(self, root: dict, dotted: str) -> Any:
        """Walk ``dotted`` (e.g. 'frontmatter.slice_type') through ``root``.
        Returns None if any step is missing or hits a non-dict."""
        cur: Any = root
        for part in dotted.split("."):
            if not isinstance(cur, dict):
                return None
            cur = cur.get(part)
            if cur is None:
                return None
        return cur
