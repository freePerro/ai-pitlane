# Plan 0005 — a place to draw the plan

**Status:** **Slice A BUILT** 2026-08-26 · Slice B (canvas annotations) is
`PLAN`, not started. Slice A shipped as `/design` + `/api/designs*`, with
`concepts/design` in the help site and two seeded documents. Verified in a real
browser: mermaid renders, a broken diagram fails in place, and the editor
round-trips to disk. Evidence: `plans/evidence/design-surface.png`.
**Slice B BUILT** 2026-08-26 — notes + tier groups in `graph.extensions`,
`get_annotations`/`set_annotations` over MCP, walked in a real browser.
Evidence: `plans/evidence/canvas-annotations.png`.
**Slice A2 BUILT** the same day, after Doug asked *"if an ai looks at it will
it have documentation so it knows how to use it?"* — the answer was no. Three
MCP tools, `AGENTS.md` (+ `CLAUDE.md` symlink), and a README section. Proven
through the real MCP server over JSON-RPC, not by calling the functions.
**Date:** 2026-08-26
**Driver:** Doug — *"in ai-pitlane lets have a spot that we can have a way to
draw out plans, like architecture, or tiers so we can visualize what is going
on. Im sure there is prior art for this."*
**Supersedes nothing.** Extends nothing. The nearest neighbour is
`plans/sprint-ergonomics-1.md` (the canvas ergonomics work); this is about the
surface *beside* the canvas, not the canvas itself.

---

## What already exists (do not rebuild)

### In this repo

| Surface | Route | What it is |
|---|---|---|
| Graph canvas | `/` | Vue Flow editor. **Executable** — every node is a registered `(role, kind)` and the runtime will try to run it. |
| Plugin editor | `/editor` | Monaco over `agents/**`, with git auto-commit on save. |
| Help site | `/help`, `/help/<slug>` | 1992 lines of hand-authored HTML in `dashboard_api/help_html.py`, grouped Tutorials / Concepts / Reference / Runbooks. |
| Connections | `/connections` | Credentials and endpoints. |

Facts that constrain the design, each checked rather than assumed:

- **The server is stdlib.** `graph_dashboard.py` is `BaseHTTPRequestHandler`
  with a long `if path == ...` chain. No framework, no router, no templating
  engine. A page is a function returning `(status, headers, bytes)`.
- **Front-end libraries already come from a CDN.** `graph_viewer.html` loads
  Vue 3.4.27 and `@vue-flow/core` 1.33.5 from `cdn.jsdelivr.net`. There is no
  bundler, no `node_modules`, and no vendored JS anywhere in the tree.
- **`pyproject.toml` declares exactly two runtime dependencies**, `watchfiles`
  and `requests`. `markdown_it` happens to be importable on this machine but is
  **not declared** — using it would be a hidden dependency, so this plan does
  not.
- **`plans/` is already described in the README as "Design notes and
  architecture plans"** and contains **zero diagrams** — nine PNG screenshots
  under `plans/evidence/` and no mermaid anywhere in the repository.
- **`graph.extensions` is a validated, round-tripping zone with no occupants.**
  `graph_schema.register_extension_validator()` exists, `validate_graph`
  honours it, `to_dict`/`from_dict` preserve it, and nothing in the repo
  registers one. `_topological_order()` walks `graph.nodes` only, so anything
  stored in `extensions` is structurally incapable of executing.
- **There is no inert node kind.** 8 roles, 78 registered kinds, all
  invocable. `validate_graph` rejects an unregistered `(role, kind)`. Nothing
  can be drawn on the canvas that the runtime will not try to run.

### In the world

The search was run on 2026-08-26. It found the answer twice, in two different
shapes, and the second one contradicts an assumption this project had already
made.

**Annotation layers on executable canvases — the shape we assumed didn't
exist.**

- **n8n Sticky Notes** —
  <https://docs.n8n.io/build/understand-workflows/workflow-components/add-notes-and-documentation>.
  First-party docs: *"Sticky Notes allow you to annotate and comment on your
  workflows. n8n recommends using Sticky Notes heavily, especially on template
  workflows, to help other users understand your workflow."*
- **n8n Canvas Groups** —
  <https://docs.n8n.io/build/understand-workflows/workflow-components/canvas-groups>:
  *"Canvas Groups let you organize related nodes into a single named group on
  the canvas. Group the nodes that handle one part of a workflow, name it, and
  collapse it."* That is a tier, by another name.
- **Node-RED** ships the same pair — groups plus a `comment` node.

  **What this means for us.** The verdict recorded earlier — *"the canvas can't
  hold a tier diagram, that belongs in a doc"* — was right about pitlane's
  canvas **as it is today** and wrong as a general claim. The mature tools in
  this category all concluded that inert things belong *on* the graph. We are
  the outlier, not them. That is slice B below, and it is the reason B exists
  at all.

**Diagram-as-code and self-hosted drawing tools — the shape we assumed did
exist.**

- **Mermaid** — one ESM module, renders in the browser, GitHub-native. Closest
  fit to how this dashboard already loads code.
- **Mermaid Live Editor** (self-hostable, SvelteKit) and **MermaidDash**
  (`github.com/langtind/MermaidDash`, a self-hosted mermaid editor with a
  dashboard, Monaco + live preview). MermaidDash is the closest existing
  product to slice A — it is a whole app, with its own storage and auth, and
  organising diagrams is its entire purpose.
- **Excalidraw / tldraw / draw.io** — the three credible self-hosted
  whiteboards. Excalidraw owns hand-drawn sketching; draw.io owns structured
  architecture shape libraries; tldraw sits between. All three are React apps;
  Excalidraw's own integration docs push you toward a bundler, and the
  standalone UMD route means vendoring React + ReactDOM into a repo with no
  bundler. `.excalidraw` files are JSON blobs that do not diff.
- **Kroki / PlantUML** — server-side rendering of many diagram languages. Real,
  mature, and a second service to run.
- **Structurizr DSL / C4 / D2** — model-first architecture description. Heavier
  formalism than "draw a tier".

### Why build anyway

MermaidDash is a genuinely close equivalent and is the honest answer to *"has
someone built this"* — yes, and if the goal were only "a place to keep
diagrams", installing it would be cheaper than this plan. Two differences make
it the wrong tool here:

1. **Adjacency is the point.** The value is a design doc that sits one click
   from the graph it describes, in the same tree, under the same git history,
   readable in the same session. A second app with its own store re-creates the
   drift this repo already fights — `docs state; code proves`.
2. **An agent has to be able to write one.** Every node in this system is an
   agent that can write a file. A markdown file with a mermaid fence is
   authorable by `claude_cli` or `codex_cli` with no new capability. A
   whiteboard blob is not.

Nothing in the world's answer needs re-inventing: mermaid does the rendering,
n8n's Sticky Notes and Canvas Groups are the design for slice B, and neither
needs a service.

---

## Scope

Two slices, in order. Doug chose both, and chose mermaid now with sketching
left open.

### Slice A — `/design`, a design-doc surface (this change)

A page beside `/help` that lists, renders, and edits markdown files with
mermaid diagrams in them.

- **Storage:** `plans/design/*.md` — plain markdown in the repo, diffable,
  agent-writable, no database.
- **Routes:**
  - `GET  /design` — index of design docs
  - `GET  /design/<slug>` — one doc, rendered, mermaid included
  - `GET  /api/designs` — list as JSON
  - `GET  /api/designs/<slug>` — raw markdown
  - `POST /api/designs/<slug>` — create or overwrite
- **Rendering is client-side**, from the same CDN the graph viewer already
  uses: `marked` for markdown, `mermaid` for the fenced blocks. The server
  stays stdlib-only and `pyproject.toml` is untouched. **The cost, stated
  plainly:** the page needs the network, exactly like `/` does today.
- **Editing** is a textarea with live preview, not Monaco. Monaco is reserved
  for `/editor`, where syntax intelligence earns its weight.
- **No git auto-commit**, deliberately, unlike `files.py`. Plugin source
  auto-commits because a broken plugin should be recoverable. A design doc
  mid-thought should not produce a commit per save.

### Slice A2 — the agent-facing half (built 2026-08-26)

Slice A shipped a surface a *human* could find: a nav link, a `/help` concept
page, a rendered index. An agent takes none of those routes, and the honest
audit found it had no path at all:

- **No MCP tool touched design docs.** 119 tools, and
  `read_orchestrator_file` refuses with *"file is not an editable plugin"* —
  it validates through `files.py`, which only allows `agents/**`.
- **No `AGENTS.md` or `CLAUDE.md` existed in this repo at all.**
- **The README mentioned `plans/` generically** and never `plans/design/`.
- `dashboard_routes` *did* auto-discover `/design` and `/api/designs` — but a
  route inventory is not instructions, and an MCP client cannot make raw HTTP
  calls anyway.

What landed:

- `list_design_docs`, `read_design_doc`, `write_design_doc` — thin wrappers
  over `designs.py`, so the slug rule and atomic write are shared, not
  reimplemented. `write_design_doc` honours `dry_run`.
- Tool *descriptions* carry the guidance, because the tool list is the only
  thing an agent reads before choosing: each one says these are inert, says
  `mermaid`, and names the trap — *"Prefer this over drawing on the graph
  canvas: every canvas node is executable and WILL be dispatched."*
- **`AGENTS.md`** at the repo root, the cross-vendor instructions standard
  (Codex, Cursor and CI agents read it). **`CLAUDE.md` is a symlink to it**
  rather than a copy — the guidance on maintaining both is that two files
  which drift are worse than one that is current, and a symlink cannot drift.
  A test asserts the two read identically.
- A **Drawing the architecture** section in the README.

Guarded by `test_design_docs.py`: the tools exist, their descriptions still
say what they are for, the round-trip works, `dry_run` writes nothing,
traversal slugs raise, `AGENTS.md` still briefs on the surface, `CLAUDE.md`
still mirrors it, and the README still points at it.

### Slice B — canvas annotations (built 2026-08-26)

Sticky notes and named tier groups over the real graph, stored in
`graph.extensions["annotations"]` so they never become nodes and never enter
the topological order. n8n's model, adapted — with one deliberate departure.

**A group carries no geometry.** n8n makes you draw and resize a group
rectangle, which then drifts as the nodes inside it move. Here a group is
`{id, label, members: [node_id], color}` and its rectangle is the bounding box
of its members, computed at render time. Move a node and the tier moves with
it; there is no size to get wrong. Sending `x`/`y`/`width`/`height` on a group
is **rejected**, not ignored — a field that silently does nothing is worse than
an error.

Where it lives, and why:

- **`validate_annotations` is in `graph_schema.py`, not `dashboard_api`.** An
  extension key with no registered validator still loads, but logs "no
  registered validator" on every read, and a drawing that is never checked will
  eventually be malformed. Registering in the schema means it holds whenever a
  graph can be loaded at all — including from the runtime, which never imports
  the dashboard.
- **Its own endpoint**, `GET/POST /api/graphs/<p>/annotations`, rather than a
  field on the layout save. It touches `graph.extensions` only, so an
  annotation save can never move or drop a real node.
- **`members` is not validated against `graph.nodes`.** Deleting a node must
  not make a project fail to load, so a stale member is pruned — by
  `delete_node` at the moment of deletion, and again on the next annotations
  write — and reported rather than silently dropped.

**The safety property, and how it is held.** `persistLayout()` maps
`nodes.value` into `graph.nodes`. So annotations live in their own ref and meet
the real nodes only in `nodesForFlow`, which is display. `persistLayout` also
filters the `ann::` prefix explicitly — belt and braces on the exact line that
would turn a sticky note into a dispatched, billable node. Both halves are
guarded, each with the mutation that turns it red.

---

## What this does not do

- No new runtime dependency, no second service, no bundler.
- No inert node kind. Slice B uses `extensions`, which cannot execute, rather
  than adding a `primitive/note` that the runtime would have to be told to skip.
- No offline support beyond what `/` already has.
- No collaboration, no locking, no multi-user anything.

## How it will be proved

- `orchestrator/tests/test_design_docs.py`, wired into the default `pytest` run.
- Every guard named with the input that would turn it red — path traversal,
  unknown slug, non-markdown file, oversized body.
- The dashboard exercised for real, and a screenshot in `plans/evidence/`.
