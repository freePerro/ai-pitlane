# ai-pitlane — the tiers

_Drawn 2026-08-26 against commit `af74754`. Verified by reading the code, not the docs._

## The shape in one picture

```mermaid
flowchart TD
  subgraph SURFACE["Surfaces — what a human touches"]
    CANVAS["/ — Vue Flow canvas<br/>executable graph"]
    DESIGN["/design — this page<br/>inert drawings"]
    HELP["/help — docs site"]
    EDITOR["/editor — Monaco over agents/"]
  end

  subgraph API["Dashboard API — stdlib http.server, port 9191"]
    DISPATCH["graph_dashboard.py<br/>BaseHTTPRequestHandler"]
    MODULES["dashboard_api/*.py<br/>each returns (status, headers, bytes)"]
  end

  subgraph CORE["Core — the graph itself"]
    SCHEMA["graph_schema.py<br/>ProjectGraph · Node · Edge<br/>validate_graph()"]
    RUNTIME["modes/graph_runtime.py<br/>Kahn order · gates · budgets"]
    REGISTRY["agents/__init__.py<br/>8 roles · 78 kinds"]
  end

  subgraph PLUGINS["Plugins — one interface per role"]
    IMPL["implementer ×19"]
    REV["reviewer ×14"]
    SCAN["scanner ×14"]
    PRIM["primitive ×23"]
    OTHER["router · supervisor<br/>halt_detector · budget_enforcer"]
  end

  subgraph STATE["State on disk"]
    PROJ["operations/projects/*.graph.json"]
    RUNS["operations/mode_runs/<run>/state.json"]
    WOS["<repo>/ai-queue/work-orders/*.md"]
    STAGED["<repo>/ai-queue/staged/<slice>/"]
  end

  CANVAS --> DISPATCH
  DESIGN --> DISPATCH
  HELP --> DISPATCH
  EDITOR --> DISPATCH
  DISPATCH --> MODULES
  MODULES --> SCHEMA
  MODULES --> RUNTIME
  SCHEMA --> REGISTRY
  RUNTIME --> REGISTRY
  REGISTRY --> PLUGINS
  SCHEMA <--> PROJ
  RUNTIME --> RUNS
  PRIM --> WOS
  IMPL --> STAGED
```

## What the tiers actually mean

**Surfaces** are the only tier a person touches, and they are deliberately
unequal. The canvas is executable — every node on it is a registered
`(role, kind)` pair and the runtime will dispatch it. This page is inert by
construction: a design doc is a file, not a node.

**The dashboard API is stdlib.** `graph_dashboard.py` is a
`BaseHTTPRequestHandler` with a long `if path == ...` chain, and every module
under `dashboard_api/` exposes functions returning `(status, headers, bytes)`.
There is no framework and no router. That is why adding a surface means adding
a branch, not registering a blueprint.

**The core is three files.** `graph_schema.py` owns the shape and validates it;
`graph_runtime.py` owns execution order and gating; `agents/__init__.py` owns
the registry that maps `(role, kind)` to a class. Everything else is a plugin.

**A node is `{id, role, kind, config}`** — which is the whole vendor-neutrality
argument. Swapping Claude for Codex for a local model is a change to `kind`,
and it touches no edge.

## The one thing this drawing cannot show

Whether the graph on the canvas does what its author meant. The runtime gates a
lane with `when_target` on an edge, and an edge without one is *always active*.
See [cc-v2-multilane-lanes](/design/cc-v2-multilane-lanes) for what that costs
when it is left unset.
