"""ProjectGraph schema + validator for the AI Pitlane framework.

Core fields are strictly validated; metadata/ui/extensions zones
pass through untouched. Plugin-registered extension validators run
as a second pass."""
from __future__ import annotations

import json
import logging
import os
import re
import tempfile
from collections import defaultdict
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from orchestrator.agents import VALID_ROLES

logger = logging.getLogger(__name__)

CURRENT_SCHEMA_VERSION = 1
PROJECT_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
VALID_EDGE_MERGE_POLICIES = {"concat", "first_non_empty", "highest_severity"}
VALID_EDGE_TRANSFORMS = {"none", "findings_only"}
VALID_REQUIRED_HANDOFF_MODES = {"hardfail", "warn"}
VALID_HANDOFF_OUTPUT_MODES = {"write", "report", "both"}


class GraphValidationError(ValueError):
    """Raised on any graph validation failure — strict core or
    plugin-registered extension validator."""


_EXTENSION_VALIDATORS: dict[str, Callable[[Any], None]] = {}


def register_extension_validator(
    key: str, validator: Callable[[Any], None],
) -> None:
    """Plugins call this at import time. ``key`` is a dotted name
    like ``'compliance_plugin.soc2_controls'``. ``validator`` raises
    on bad input."""
    _EXTENSION_VALIDATORS[key] = validator


@dataclass(frozen=True)
class Position:
    """UI hint: canvas position of a node."""
    x: float = 0.0
    y: float = 0.0


@dataclass(frozen=True)
class UIHints:
    """Node UI hints — all optional."""
    position: Position = field(default_factory=Position)
    color: str | None = None
    icon: str | None = None
    group: str | None = None


@dataclass(frozen=True)
class Node:
    """Graph node: instance of a plugin (role+kind) with config."""
    id: str
    role: str
    kind: str
    config: dict = field(default_factory=dict)
    ui: UIHints = field(default_factory=UIHints)
    metadata: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Edge:
        """Directed edge between two nodes.

        Handoff-contract fields are optional and backward-compatible.
        - required: downstream node should fail if this upstream handoff is
            missing or errored.
        - merge_policy: fan-in behavior for combining multiple upstream
            payloads at a downstream node.
        - transform: lightweight output shaping hint for downstream
            consumers.
        """

        from_id: str
        to_id: str
        when_target: str | None = None
        required: bool = False
        merge_policy: str | None = None
        transform: str | None = None
        metadata: dict = field(default_factory=dict)


@dataclass(frozen=True)
class TriggerSpec:
    """How the graph gets invoked (file change, calendar, manual)."""
    event: str
    path: str | None = None
    schedule: str | None = None
    metadata: dict = field(default_factory=dict)


@dataclass(frozen=True)
class EnforcerSpec:
    """One budget enforcer entry in a project's budget block.

    Maps 1:1 to a registered ``("budget_enforcer", kind)`` plugin +
    its per-project config. Multiple EnforcerSpecs run in sequence
    (first-denial-wins) per PO-6a's evaluator.
    """
    kind: str
    config: dict = field(default_factory=dict)


@dataclass(frozen=True)
class BudgetSpec:
    """Budget block. Accepts either:

    - New shape (preferred, PO-6b.1): ``enforcers: list[EnforcerSpec]``
      — explicit per-project list of ``budget_enforcer`` plugins to run.
    - Legacy shape: ``daily_usd_cap: float + mode: str`` — synthesized
      into a single-entry enforcers list via ``normalize_enforcers``.

    Both can coexist in a JSON file during migration; the normalizer
    is the single source of truth at runtime — callers should always
    go through it rather than reading ``enforcers`` directly.
    """
    daily_usd_cap: float = 0.0
    mode: str = "hard"
    enforcers: list[EnforcerSpec] = field(default_factory=list)
    extensions: dict = field(default_factory=dict)


def normalize_enforcers(budget: BudgetSpec) -> list[EnforcerSpec]:
    """Return the effective enforcers list for this budget.

    Rule: if ``budget.enforcers`` is non-empty, return it as-is
    (copied so callers can't mutate the frozen dataclass's contents
    indirectly). Otherwise synthesize a backwards-compat list from
    the legacy ``daily_usd_cap + mode`` fields: one ``litellm``
    enforcer with ``config={'daily_usd_cap': <cap>, 'mode': <mode>}``.
    """
    if budget.enforcers:
        return list(budget.enforcers)
    return [
        EnforcerSpec(
            kind="litellm",
            config={
                "daily_usd_cap": budget.daily_usd_cap,
                "mode": budget.mode,
            },
        )
    ]


@dataclass(frozen=True)
class ProjectSpec:
    """Project-level metadata (distinct from per-node metadata).

    PO-R3: Added beacon_config to allow projects to override
    default beacon paths (task file, status file). If not provided,
    the runtime uses standard defaults in ai-queue/orchestrator_status/.
    """
    name: str
    display_name: str = ""
    description: str = ""
    metadata: dict = field(default_factory=dict)
    beacon_config: dict = field(default_factory=dict)  # PO-R3: extensible beacon configuration
    handoff_config: dict = field(default_factory=dict)
    # ERG-1 S3: wiring-check policy. {"edge_check": "off"|"warn"|"hardfail"},
    # default "warn" — same shape as handoff_config's required_handoff_mode.
    validation_config: dict = field(default_factory=dict)
    # ERG-1 S1: values every node in the project inherits unless it sets its
    # own. Optional and additive — a graph without it resolves exactly as
    # before. See effective_config() for the resolution order.
    defaults: dict = field(default_factory=dict)


@dataclass(frozen=True)
class ProjectGraph:
    """Canonical in-memory representation of a project.graph.json."""
    schema_version: int
    project: ProjectSpec
    budget: BudgetSpec
    nodes: list[Node]
    edges: list[Edge]
    triggers: list[TriggerSpec]
    extensions: dict = field(default_factory=dict)


_AUTO_ACCEPTED = object()


def _expand_home(value: str) -> str:
    """``~`` or ``~/…`` at the start of a string becomes the home directory.

    Graphs are committed to git, and an absolute path in one is a username
    published with the project (2026-08-30: 207 ``/home/<user>/…`` strings
    across the tracked graphs and docs). ``~`` lets a graph name a path on
    this machine without naming the account — the stand-in every shell
    already understands. Only a leading ``~/`` (or a bare ``~``) counts; a
    tilde anywhere else is text.
    """
    if value == "~" or value.startswith("~/"):
        return os.path.expanduser(value)
    return value


def substitute_tokens(value: Any, tokens: dict[str, str]) -> Any:
    """Replace every ``${name}`` token in string leaves of a config tree,
    and expand a leading ``~`` (see ``_expand_home``).

    Unknown tokens are left intact on purpose, so an unresolved template
    surfaces downstream as a visible error rather than a silent empty
    string. That rule is what lets two substitution phases compose safely:
    path tokens (``${workspace}``) resolve here at graph-load time, and
    dataflow tokens (``${slice_id}``) resolve later at node-execute time
    from upstream output. Each pass ignores what it does not know.
    """
    if isinstance(value, str):
        out = _expand_home(value)
        for key, val in (tokens or {}).items():
            token = "${" + key + "}"
            if token in out:
                out = out.replace(token, val)
        return out
    if isinstance(value, dict):
        return {k: substitute_tokens(v, tokens) for k, v in value.items()}
    if isinstance(value, list):
        return [substitute_tokens(item, tokens) for item in value]
    return value


def effective_config(
    node: Node,
    graph: ProjectGraph,
    *,
    tokens: dict[str, str] | None = None,
    accepted: Any = _AUTO_ACCEPTED,
) -> dict:
    """The config a node actually runs with. **The single source of truth.**

    Resolution order, highest wins:

    1. ``node.config`` — what the node says about itself.
    2. ``graph.project.defaults`` — what the project says for everyone.
    3. the plugin's own ``config_schema()`` default, applied by the plugin
       constructor; this function never reaches into it.

    Same discipline as ``normalize_enforcers``: callers read a node's
    effective config through here rather than touching ``node.config``
    directly, or the two drift.

    **Defaults are injected only where the plugin can receive them.** A
    plugin whose constructor takes ``**kwargs`` accepts anything, so
    filtering is impossible and nothing is injected — passing it the whole
    project defaults block would hand it keys it never declared. Pass
    ``accepted`` explicitly to override the registry lookup (tests do).
    """
    from orchestrator.agents import accepted_config_keys

    config = dict(node.config)
    defaults = graph.project.defaults or {}

    if defaults:
        if accepted is _AUTO_ACCEPTED:
            accepted = accepted_config_keys(node.role, node.kind)
        if accepted is not None:
            for key, value in defaults.items():
                if key not in config and key in accepted:
                    config[key] = value

    return substitute_tokens(config, tokens or {})


VALID_EDGE_CHECK_MODES = {"off", "warn", "hardfail"}

# Tokens the graph-load phase resolves itself; they need no upstream.
_PATH_TOKENS = frozenset({"workspace"})

_TOKEN_RE = re.compile(r"\$\{(\w+)\}")


def _tokens_in(value: Any) -> set[str]:
    """Every ``${name}`` referenced anywhere in a config tree."""
    if isinstance(value, str):
        return set(_TOKEN_RE.findall(value))
    if isinstance(value, dict):
        return set().union(*(_tokens_in(v) for v in value.values())) if value else set()
    if isinstance(value, list):
        return set().union(*(_tokens_in(v) for v in value)) if value else set()
    return set()


def _is_routing_node(role: str, kind: str) -> bool:
    """Does this node's output gate its outgoing edges?

    ``role: router`` does by contract. A primitive declares it by setting
    ``routes = True`` on the class — read from the registry rather than
    kept as a list here, so a new routing primitive is covered by setting
    one attribute rather than by editing the schema.
    """
    if role == "router":
        return True
    from orchestrator.agents import _REGISTRY
    return bool(getattr(_REGISTRY.get((role, kind)), "routes", False))


def _routing_warnings(graph: ProjectGraph) -> list[str]:
    """Lanes a router computes but does not actually gate.

    Mirrors ``graph_runtime._should_skip`` exactly: a node skips only when
    it has at least one incoming edge carrying ``when_target`` and none of
    those are active. A node with *zero* gated incoming edges therefore runs
    whenever any ungated upstream ran — no matter what the router chose.

    Two shapes, and the second is the one that bites. Gating a router's
    first hop does not gate the rest of that lane; each node in it needs
    its own gated edge from the router. ``cc-v2-multilane`` needed sixteen
    and had none, and every lane fired on every work-order while the run
    reported ``complete``.
    """
    by_id = {n.id: n for n in graph.nodes}
    out_edges: dict[str, list[Edge]] = defaultdict(list)
    in_edges: dict[str, list[Edge]] = defaultdict(list)
    for edge in graph.edges:
        out_edges[edge.from_id].append(edge)
        in_edges[edge.to_id].append(edge)

    warnings: list[str] = []
    for node in graph.nodes:
        if not _is_routing_node(node.role, node.kind):
            continue
        outgoing = out_edges.get(node.id, [])
        if not outgoing:
            continue
        gates = {e.when_target for e in outgoing if e.when_target}
        if not gates:
            warnings.append(
                f"router node {node.id!r} ({node.role}/{node.kind}): "
                f"{len(outgoing)} outgoing edge(s), none carrying a "
                "when_target guard — it computes a lane name that nothing "
                "consumes, so every branch fires on every run"
            )
            continue

        # Which gate(s) can reach each node downstream of this router.
        labels: dict[str, set[str]] = defaultdict(set)
        frontier: list[str] = []
        for edge in outgoing:
            labels[edge.to_id].add(edge.when_target or "\x00ungated")
            frontier.append(edge.to_id)
        while frontier:                       # fixpoint, not a visited walk
            current = frontier.pop()
            for edge in out_edges.get(current, []):
                before = set(labels[edge.to_id])
                labels[edge.to_id] |= labels[current]
                if labels[edge.to_id] != before:
                    frontier.append(edge.to_id)

        for node_id, reached_by in sorted(labels.items()):
            if len(reached_by) != 1:
                continue        # a join — legitimately fed by several lanes
            gate = next(iter(reached_by))
            if gate == "\x00ungated":
                continue
            if any(e.when_target for e in in_edges.get(node_id, [])):
                continue        # carries its own gate
            target = by_id.get(node_id)
            feeds = sorted({
                e.from_id for e in in_edges.get(node_id, []) if not e.when_target
            })
            warnings.append(
                f"node {node_id!r}"
                + (f" ({target.role}/{target.kind})" if target else "")
                + f" is reachable from {node.id!r} only via gate {gate!r}, "
                "but carries no when_target of its own — it will run "
                f"whenever {', '.join(feeds) or 'any upstream'} ran, "
                "whatever the router chose"
            )
    return warnings


def check_graph_wiring(graph: ProjectGraph) -> list[str]:
    """Wiring that will not resolve at run time, as human-readable warnings.

    ERG-1 S3. A node can reference ``${slice_id}`` and get a value only if
    some node wired directly into it emits that key. Before this check, a
    typo produced no error at all: ``substitute_tokens`` deliberately leaves
    an unknown token intact, so the node ran with the literal string
    ``"${slice_di}"`` and failed somewhere further downstream, or worse,
    quietly did the wrong thing.

    Returns warnings rather than raising, and is exported so an editor can
    call it while a connection is being drawn. ``validate_graph`` decides
    what to do with them via ``project.validation_config["edge_check"]``.

    Resolution is **direct upstream only**, matching the runtime: at execute
    time a node sees ``_gather_inputs_for``, which follows its own incoming
    edges and does not walk further back.

    A plugin that declares no ``output_schema()`` is credited with the
    legacy fallback keys, exactly as the runtime credits it, so an
    unmigrated graph raises no warnings.
    """
    from orchestrator.agents import declared_output_keys

    # Deliberately imported here: graph_schema is imported by the runtime,
    # and the legacy fallback lives there. Keeping the constant in one place
    # matters more than avoiding a local import.
    from orchestrator.modes.graph_runtime import _CONFIG_TEMPLATE_KEYS

    upstream: dict[str, list[str]] = defaultdict(list)
    for edge in graph.edges:
        upstream[edge.to_id].append(edge.from_id)
    by_id = {n.id: n for n in graph.nodes}

    warnings: list[str] = []
    for node in graph.nodes:
        wanted = _tokens_in(node.config) - _PATH_TOKENS
        if not wanted:
            continue
        available: set[str] = set()
        for up_id in upstream.get(node.id, []):
            up = by_id.get(up_id)
            if up is None:
                continue
            declared = declared_output_keys(up.role, up.kind)
            available |= declared or set(_CONFIG_TEMPLATE_KEYS)
        for token in sorted(wanted - available):
            if not upstream.get(node.id):
                warnings.append(
                    f"node {node.id!r} references ${{{token}}} but has no "
                    f"incoming edge to supply it"
                )
            else:
                warnings.append(
                    f"node {node.id!r} references ${{{token}}}, which none of "
                    f"its upstream nodes "
                    f"({', '.join(sorted(upstream[node.id]))}) declares it emits"
                )
    warnings.extend(_routing_warnings(graph))
    return warnings


def validate_graph(graph: ProjectGraph) -> None:
    """Run strict-core validation; then any plugin-registered
    extension validators. Raises GraphValidationError on failure."""
    if graph.schema_version != CURRENT_SCHEMA_VERSION:
        raise GraphValidationError(
            f"schema_version {graph.schema_version} != {CURRENT_SCHEMA_VERSION}"
        )

    if not PROJECT_NAME_PATTERN.match(graph.project.name):
        raise GraphValidationError(
            f"invalid project name {graph.project.name!r}; "
            f"must match {PROJECT_NAME_PATTERN.pattern}"
        )

    if not isinstance(graph.project.defaults, dict):
        raise GraphValidationError(
            f"project.defaults must be an object, got "
            f"{type(graph.project.defaults).__name__}"
        )
    for key in graph.project.defaults:
        if not isinstance(key, str) or not key:
            raise GraphValidationError(
                f"project.defaults keys must be non-empty strings; got {key!r}"
            )

    if len(graph.nodes) < 1:
        raise GraphValidationError("graph must have at least one node")

    if len(graph.triggers) < 1:
        raise GraphValidationError("graph must have at least one trigger")

    edge_check = str(graph.project.validation_config.get("edge_check", "warn"))
    if edge_check not in VALID_EDGE_CHECK_MODES:
        raise GraphValidationError(
            f"invalid edge_check {edge_check!r}; "
            f"valid: {sorted(VALID_EDGE_CHECK_MODES)}"
        )

    for node in graph.nodes:
        if node.role not in VALID_ROLES:
            raise GraphValidationError(
                f"node {node.id!r}: unknown role {node.role!r}; "
                f"valid roles: {list(VALID_ROLES)}"
            )

    seen_ids: set[str] = set()
    for node in graph.nodes:
        if node.id in seen_ids:
            raise GraphValidationError(f"duplicate node id {node.id!r}")
        seen_ids.add(node.id)

    for edge in graph.edges:
        if edge.from_id not in seen_ids:
            raise GraphValidationError(
                f"edge from_id {edge.from_id!r} references unknown node"
            )
        if edge.to_id not in seen_ids:
            raise GraphValidationError(
                f"edge to_id {edge.to_id!r} references unknown node"
            )
        if edge.merge_policy is not None and edge.merge_policy not in VALID_EDGE_MERGE_POLICIES:
            raise GraphValidationError(
                f"edge {edge.from_id!r}->{edge.to_id!r}: invalid merge_policy "
                f"{edge.merge_policy!r}; valid: {sorted(VALID_EDGE_MERGE_POLICIES)}"
            )
        if edge.transform is not None and edge.transform not in VALID_EDGE_TRANSFORMS:
            raise GraphValidationError(
                f"edge {edge.from_id!r}->{edge.to_id!r}: invalid transform "
                f"{edge.transform!r}; valid: {sorted(VALID_EDGE_TRANSFORMS)}"
            )

    required_mode = graph.project.handoff_config.get("required_handoff_mode", "hardfail")
    if required_mode not in VALID_REQUIRED_HANDOFF_MODES:
        raise GraphValidationError(
            "project.handoff_config.required_handoff_mode "
            f"{required_mode!r} invalid; valid: {sorted(VALID_REQUIRED_HANDOFF_MODES)}"
        )

    output_mode = graph.project.handoff_config.get("output_mode", "both")
    if output_mode not in VALID_HANDOFF_OUTPUT_MODES:
        raise GraphValidationError(
            "project.handoff_config.output_mode "
            f"{output_mode!r} invalid; valid: {sorted(VALID_HANDOFF_OUTPUT_MODES)}"
        )

    # Deferred import avoids circular dependency with agents/__init__.py.
    from orchestrator.agents import list_kinds
    for node in graph.nodes:
        registered = list_kinds(node.role)
        if node.kind not in registered:
            raise GraphValidationError(
                f"node {node.id!r}: kind {node.kind!r} not registered "
                f"for role {node.role!r}; registered: {registered}"
            )

    if _has_cycle(graph.nodes, graph.edges):
        raise GraphValidationError("graph contains a cycle")

    for key, value in graph.extensions.items():
        validator = _EXTENSION_VALIDATORS.get(key)
        if validator is None:
            logger.warning(
                "graph extension key %r has no registered validator; "
                "preserving as-is", key,
            )
            continue
        try:
            validator(value)
        except Exception as exc:
            raise GraphValidationError(
                f"extension {key!r} failed validation: {exc}"
            ) from exc

    # ERG-1 S3: wiring warnings last, so a structurally broken graph reports
    # its structural error first. Default "warn" rather than "hardfail",
    # following required_handoff_mode's precedent: strictness is a project
    # setting, not a flag day for graphs that have never been checked.
    if edge_check != "off":
        wiring = check_graph_wiring(graph)
        for line in wiring:
            logger.warning("graph wiring: %s", line)
        if wiring and edge_check == "hardfail":
            raise GraphValidationError(
                "graph wiring check failed (edge_check=hardfail): "
                + "; ".join(wiring)
            )


def _has_cycle(nodes: list[Node], edges: list[Edge]) -> bool:
    """Kahn's topological sort: return True if the graph has a cycle."""
    in_degree = {n.id: 0 for n in nodes}
    adj: dict[str, list[str]] = defaultdict(list)
    for e in edges:
        adj[e.from_id].append(e.to_id)
        in_degree[e.to_id] = in_degree.get(e.to_id, 0) + 1
    queue = [nid for nid, d in in_degree.items() if d == 0]
    visited = 0
    while queue:
        u = queue.pop(0)
        visited += 1
        for v in adj[u]:
            in_degree[v] -= 1
            if in_degree[v] == 0:
                queue.append(v)
    return visited != len(nodes)


def _graph_from_dict(data: dict) -> ProjectGraph:
    """Construct a ProjectGraph from a parsed-JSON dict. Missing
    required keys → GraphValidationError."""
    try:
        project_data = data["project"]
        project = ProjectSpec(
            name=project_data["name"],
            display_name=project_data.get("display_name", ""),
            description=project_data.get("description", ""),
            metadata=project_data.get("metadata", {}),
            beacon_config=project_data.get("beacon_config", {}),
            handoff_config=project_data.get("handoff_config", {}),
            validation_config=project_data.get("validation_config", {}),
            defaults=project_data.get("defaults", {}),
        )

        budget_data = data.get("budget", {})
        enforcers_data = budget_data.get("enforcers", [])
        enforcers: list[EnforcerSpec] = []
        if not isinstance(enforcers_data, list):
            raise GraphValidationError(
                f"budget.enforcers must be a list, got "
                f"{type(enforcers_data).__name__}"
            )
        for entry in enforcers_data:
            if not isinstance(entry, dict):
                raise GraphValidationError(
                    f"budget.enforcers entry must be an object, "
                    f"got {type(entry).__name__}"
                )
            if "kind" not in entry:
                raise GraphValidationError(
                    "budget.enforcers entry missing required 'kind' field"
                )
            enforcers.append(EnforcerSpec(
                kind=str(entry["kind"]),
                config=entry.get("config", {}),
            ))
        budget = BudgetSpec(
            daily_usd_cap=float(budget_data.get("daily_usd_cap", 0.0)),
            mode=budget_data.get("mode", "hard"),
            enforcers=enforcers,
            extensions=budget_data.get("extensions", {}),
        )

        nodes: list[Node] = []
        for n in data["nodes"]:
            ui_data = n.get("ui", {})
            pos_data = ui_data.get("position", {})
            ui = UIHints(
                position=Position(
                    x=float(pos_data.get("x", 0.0)),
                    y=float(pos_data.get("y", 0.0)),
                ),
                color=ui_data.get("color"),
                icon=ui_data.get("icon"),
                group=ui_data.get("group"),
            )
            nodes.append(Node(
                id=n["id"],
                role=n["role"],
                kind=n["kind"],
                config=n.get("config", {}),
                ui=ui,
                metadata=n.get("metadata", {}),
            ))

        edges: list[Edge] = []
        for e in data.get("edges", []):
            edges.append(Edge(
                from_id=e["from"],
                to_id=e["to"],
                when_target=e.get("when_target"),
                required=bool(e.get("required", False)),
                merge_policy=e.get("merge_policy"),
                transform=e.get("transform"),
                metadata=e.get("metadata", {}),
            ))

        triggers: list[TriggerSpec] = []
        for t in data["triggers"]:
            triggers.append(TriggerSpec(
                event=t["event"],
                path=t.get("path"),
                schedule=t.get("schedule"),
                metadata=t.get("metadata", {}),
            ))

        return ProjectGraph(
            schema_version=data["schema_version"],
            project=project,
            budget=budget,
            nodes=nodes,
            edges=edges,
            triggers=triggers,
            extensions=data.get("extensions", {}),
        )
    except KeyError as exc:
        raise GraphValidationError(f"missing required key: {exc}") from exc
    except (TypeError, ValueError) as exc:
        raise GraphValidationError(f"invalid data types: {exc}") from exc


def graph_to_dict(graph: ProjectGraph) -> dict:
    """Serialize a ProjectGraph to a JSON-ready dict. Renames the
    Python dataclass field names (``from_id``/``to_id``) to the JSON
    keys (``from``/``to``)."""
    d = asdict(graph)
    for edge in d["edges"]:
        edge["from"] = edge.pop("from_id")
        edge["to"] = edge.pop("to_id")
    return d


def load_graph_from_json(path: Path) -> ProjectGraph:
    """Read JSON file, construct ProjectGraph, run validate_graph."""
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    graph = _graph_from_dict(data)
    validate_graph(graph)
    return graph


def save_graph_to_json(graph: ProjectGraph, path: Path) -> None:
    """Validate, then atomically write to ``path`` (tempfile + os.replace).
    Refuses to write an invalid graph — the file is unchanged on failure."""
    validate_graph(graph)
    data = graph_to_dict(graph)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(
        prefix=path.name + ".", dir=str(path.parent), suffix=".tmp",
    )
    tmp_path: Path | None = Path(tmp)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        if tmp_path is None:
            raise RuntimeError("temporary path missing before atomic replace")
        os.replace(tmp_path, path)
        tmp_path = None  # noqa: F841 — ownership transferred
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


# ── Canvas annotations (plan 0005, slice B) ────────────────────────────
#
# Lives here rather than in dashboard_api so the validator is registered
# whenever a graph can be loaded at all — not only when the dashboard
# happens to have been imported. An unregistered extension key still loads,
# but it logs "no registered validator" on every read, and a drawing that is
# never checked is a drawing that will eventually be malformed.
#
# The HTTP layer is orchestrator/dashboard_api/annotations.py.

ANNOTATIONS_KEY = "annotations"

#: Named rather than free-form hex: an annotation must stay legible against
#: the canvas in both the default and run-status themes, and a colour picker
#: invites #ffffff on white.
COLORS: tuple[str, ...] = ("yellow", "blue", "green", "pink", "grey")

MAX_NOTES = 200
MAX_GROUPS = 50
MAX_TEXT = 4000
MAX_LABEL = 80
MAX_MEMBERS = 200

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def _require(cond: bool, message: str) -> None:
    if not cond:
        raise ValueError(message)


def _check_number(value: Any, field: str) -> float:
    _require(
        isinstance(value, (int, float)) and not isinstance(value, bool),
        f"{field} must be a number, got {type(value).__name__}",
    )
    return float(value)


def validate_annotations(value: Any) -> None:
    """Structural validation only — registered against ``extensions``.

    Deliberately does **not** check that ``members`` name real nodes. This
    runs inside ``validate_graph``, which runs on every save; a group holding
    a deleted node id would otherwise make the project unloadable, turning a
    cosmetic mistake into a broken graph.
    """
    _require(isinstance(value, dict), "annotations must be an object")
    unknown = set(value) - {"notes", "groups"}
    _require(not unknown, f"unknown annotation keys: {sorted(unknown)}")

    notes = value.get("notes", [])
    groups = value.get("groups", [])
    _require(isinstance(notes, list), "annotations.notes must be a list")
    _require(isinstance(groups, list), "annotations.groups must be a list")
    _require(len(notes) <= MAX_NOTES, f"too many notes: {len(notes)} > {MAX_NOTES}")
    _require(len(groups) <= MAX_GROUPS, f"too many groups: {len(groups)} > {MAX_GROUPS}")

    seen: set[str] = set()
    for index, note in enumerate(notes):
        where = f"annotations.notes[{index}]"
        _require(isinstance(note, dict), f"{where} must be an object")
        note_id = note.get("id")
        _require(
            isinstance(note_id, str) and bool(_ID_RE.match(note_id)),
            f"{where}.id must match {_ID_RE.pattern}",
        )
        _require(note_id not in seen, f"duplicate annotation id {note_id!r}")
        seen.add(note_id)
        text = note.get("text", "")
        _require(isinstance(text, str), f"{where}.text must be a string")
        _require(len(text) <= MAX_TEXT, f"{where}.text longer than {MAX_TEXT}")
        _check_number(note.get("x", 0), f"{where}.x")
        _check_number(note.get("y", 0), f"{where}.y")
        width = _check_number(note.get("width", 240), f"{where}.width")
        _require(40 <= width <= 2000, f"{where}.width out of range: {width}")
        color = note.get("color", "yellow")
        _require(color in COLORS, f"{where}.color must be one of {list(COLORS)}")
        # `for` docks the note to the node or group it describes (plan 0015).
        # Deliberately NOT checked against real ids — same rule and the same
        # reason as `members`: a cosmetic mistake must not make a project
        # unloadable. Unlike `members` it is also never pruned; see
        # `prune_members`.
        if "for" in note:
            target = note["for"]
            _require(
                isinstance(target, str) and bool(_ID_RE.match(target)),
                f"{where}.for must match {_ID_RE.pattern}",
            )
            _require(
                target != note_id,
                f"{where}.for must not name the note itself",
            )

    for index, group in enumerate(groups):
        where = f"annotations.groups[{index}]"
        _require(isinstance(group, dict), f"{where} must be an object")
        group_id = group.get("id")
        _require(
            isinstance(group_id, str) and bool(_ID_RE.match(group_id)),
            f"{where}.id must match {_ID_RE.pattern}",
        )
        _require(group_id not in seen, f"duplicate annotation id {group_id!r}")
        seen.add(group_id)
        label = group.get("label", "")
        _require(isinstance(label, str), f"{where}.label must be a string")
        _require(len(label) <= MAX_LABEL, f"{where}.label longer than {MAX_LABEL}")
        members = group.get("members", [])
        _require(isinstance(members, list), f"{where}.members must be a list")
        _require(
            len(members) <= MAX_MEMBERS,
            f"{where}.members longer than {MAX_MEMBERS}",
        )
        _require(
            all(isinstance(m, str) for m in members),
            f"{where}.members must all be strings",
        )
        _require(
            len(set(members)) == len(members),
            f"{where}.members contains duplicates",
        )
        color = group.get("color", "blue")
        _require(color in COLORS, f"{where}.color must be one of {list(COLORS)}")
        # Geometry is derived from members, never stored. Reject it loudly
        # rather than accepting a field that would silently do nothing.
        stored_geometry = {"x", "y", "width", "height"} & set(group)
        _require(
            not stored_geometry,
            f"{where} must not carry geometry {sorted(stored_geometry)}; "
            "a group's rectangle is computed from its members",
        )


register_extension_validator(ANNOTATIONS_KEY, validate_annotations)


def prune_members(annotations: dict, node_ids: set[str]) -> tuple[dict, list[str]]:
    """Drop group members that are not real nodes any more.

    Returns the cleaned annotations and the ids removed, so the caller can
    say what happened rather than silently editing the user's drawing.

    **Notes are passed through untouched, including a dangling ``for``**
    (plan 0015). Pruning a stale member loses nothing — the id was already
    invisible. Pruning a stale ``for`` would drop a note carrying operator
    instructions back to whatever ``x,y`` it last had, silently, with the
    only clue being that it reappeared somewhere unexpected. The viewer
    surfaces it under *Unattached* instead, which is loud. Anything added
    here that rewrites ``notes`` must keep that property.
    """
    groups = annotations.get("groups") or []
    dropped: list[str] = []
    cleaned_groups = []
    for group in groups:
        members = [m for m in (group.get("members") or []) if m in node_ids]
        gone = [m for m in (group.get("members") or []) if m not in node_ids]
        if gone:
            dropped.extend(gone)
        cleaned_groups.append({**group, "members": members})
    return {**annotations, "groups": cleaned_groups}, dropped


def annotations_of(graph: Any) -> dict:
    """Read the annotations block, defaulted. Never raises on a graph
    that has never been annotated."""
    value = (graph.extensions or {}).get(ANNOTATIONS_KEY) or {}
    return {
        "notes": list(value.get("notes") or []),
        "groups": list(value.get("groups") or []),
    }
