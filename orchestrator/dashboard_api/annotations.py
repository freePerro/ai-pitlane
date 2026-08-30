"""Canvas annotations — inert things drawn on the executable graph.

Plan 0005, slice B. n8n's answer, adapted: Sticky Notes and Canvas Groups.
Their docs recommend using notes *heavily*, and every mature node-graph tool
(Node-RED groups, Blueprint comment boxes) reached the same conclusion — the
labels belong on the thing they describe.

The whole design turns on one constraint. Slice A exists because pitlane's
canvas has no inert node kind: ``validate_graph()`` rejects an unregistered
``(role, kind)``, and anything that survives, the runtime dispatches. So an
annotation must **never be a node**.

It is stored in ``graph.extensions["annotations"]`` instead — a zone the
schema already validates and round-trips, and which nothing had ever used.
``_topological_order()`` walks ``graph.nodes``, so an annotation is not
skipped at run time; it is structurally incapable of being reached.

Two shapes:

* **note** — free text. Carries its own ``x``/``y`` and, optionally,
  ``for``: the node or group id it describes (plan 0015). A note with
  ``for`` is drawn docked to that card behind a note badge and its
  ``x``/``y`` go dormant; a note without one is about the graph as a whole
  and belongs to the Design note panel. That split exists because 19 of the
  26 notes on the gdx-dispatch canvas named one node in their first word and
  then sat two rows away from it, in a different order.
* **group** — a named set of node ids. Deliberately carries **no geometry**:
  its rectangle is computed from its members' positions at render time, so a
  tier cannot drift away from the nodes it claims. Moving a node moves the
  tier; there is no resize handle to get wrong.

``members`` is **not** checked against ``graph.nodes``. Deleting a node must
not make a graph fail to load, so a stale member is pruned on the next
annotations write and ignored when drawing. See ``prune_members``.

``for`` is not checked either — same reason — but unlike ``members`` it is
**never pruned**. A pruned member loses nothing; a pruned ``for`` would
silently drop a note carrying operator instructions back to a stale
position. The viewer lists it under *Unattached* instead, which is loud.
"""
from __future__ import annotations

import dataclasses
import json
import logging


from orchestrator.graph_schema import (
    ANNOTATIONS_KEY,
    COLORS,
    GraphValidationError,
    annotations_of,
    prune_members,
    validate_annotations,
)
from orchestrator.modes.project_registry import (
    ProjectNotFoundError,
    ProjectRegistry,
)

logger = logging.getLogger(__name__)


def _json(status: int, payload: dict) -> tuple[int, dict, bytes]:
    body = json.dumps(payload).encode("utf-8")
    return status, {
        "Content-Type": "application/json; charset=utf-8",
        "Content-Length": str(len(body)),
    }, body


def get_annotations(project_name: str) -> tuple[int, dict, bytes]:
    """GET /api/graphs/<project>/annotations."""
    try:
        graph = ProjectRegistry().load_project(project_name)
    except ProjectNotFoundError:
        return _json(404, {"error": f"project {project_name} not found"})
    except GraphValidationError as exc:
        return _json(400, {"error": str(exc)})
    payload = annotations_of(graph)
    payload["node_ids"] = [n.id for n in graph.nodes]
    payload["colors"] = list(COLORS)
    return _json(200, payload)


def save_annotations(project_name: str, body: dict) -> tuple[int, dict, bytes]:
    """POST /api/graphs/<project>/annotations — replace the whole block.

    Touches only ``graph.extensions``; nodes and edges are carried through
    untouched, so an annotation save can never move or drop a real node.
    That is the property worth having, and it is why this is its own
    endpoint rather than a field on the layout save.
    """
    registry = ProjectRegistry()
    try:
        graph = registry.load_project(project_name)
        incoming = {
            "notes": body.get("notes", []),
            "groups": body.get("groups", []),
        }
        try:
            validate_annotations(incoming)
        except ValueError as exc:
            return _json(400, {"error": str(exc)})

        cleaned, dropped = prune_members(incoming, {n.id for n in graph.nodes})
        if dropped:
            logger.info(
                "annotations for %s: pruned %d stale group member(s): %s",
                project_name, len(dropped), ", ".join(sorted(set(dropped))),
            )

        extensions = {**(graph.extensions or {}), ANNOTATIONS_KEY: cleaned}
        registry.save_project(dataclasses.replace(graph, extensions=extensions))
        return _json(200, {
            "ok": True,
            "project": project_name,
            "notes": len(cleaned["notes"]),
            "groups": len(cleaned["groups"]),
            "pruned_members": sorted(set(dropped)),
        })
    except ProjectNotFoundError:
        return _json(404, {"error": f"project {project_name} not found"})
    except GraphValidationError as exc:
        return _json(400, {"error": str(exc)})
    except Exception as exc:  # noqa: BLE001 — a save must report, not vanish
        logger.exception("save_annotations failed")
        return _json(500, {"error": f"{type(exc).__name__}: {exc}"})
