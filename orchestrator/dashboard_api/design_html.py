"""The /design surface — where the plan gets drawn (plan 0005, slice A).

Sits beside ``/help`` and shares its shell: a sidebar of documents, a main
pane, one inline stylesheet, no framework. Where ``/help`` is authored in
Python and fixed at build time, this reads ``plans/design/*.md`` from disk,
so a document written by hand, by an agent node, or by the editor on this
page all arrive the same way.

Rendering happens in the browser, from the CDN ``graph_viewer.html`` already
uses:

  marked  18.0.11  markdown → HTML
  mermaid 11.17.2  ```mermaid fences → SVG

That choice keeps the server stdlib-only and ``pyproject.toml`` at its two
runtime dependencies. **The cost, stated rather than hidden:** this page
needs the network, exactly as the graph canvas does today.

**Trust.** A design doc is rendered as markdown, and marked does not
sanitise embedded HTML. That is the same trust level the dashboard already
extends to plugin source in ``/editor``: content on this machine, written by
its operator or by the agents its operator runs. It is not a boundary
against hostile input, and must not be repurposed as one.
"""
from __future__ import annotations

import html

from orchestrator.dashboard_api import designs

MARKED_URL = "https://cdn.jsdelivr.net/npm/marked@18.0.11/lib/marked.esm.js"
MERMAID_URL = "https://cdn.jsdelivr.net/npm/mermaid@11.17.2/dist/mermaid.esm.min.mjs"

_CSS = """
* { box-sizing: border-box; }
body { margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
       color: #24292f; background: #fff; display: grid;
       grid-template-columns: 250px 1fr; min-height: 100vh; }
nav.sidebar { background: #f8f9fa; border-right: 1px solid #e4e7eb; padding: 18px 14px;
              font-size: .9em; }
nav.sidebar h2 { font-size: .72em; text-transform: uppercase; letter-spacing: .06em;
                 color: #888; margin: 20px 0 6px 0; }
nav.sidebar a { display: block; padding: 4px 6px; border-radius: 4px; color: #24292f;
                text-decoration: none; margin-bottom: 1px; }
nav.sidebar a:hover { background: #eef2f7; }
nav.sidebar a.active { background: #1c7ed6; color: #fff; }
nav.sidebar .back { font-size: .8em; color: #888; margin-top: 24px; }
nav.sidebar .dim { color: #999; font-size: .8em; padding: 4px 6px; }
main { padding: 24px 36px 80px 36px; max-width: 980px; }
main h1 { margin: 0 0 6px 0; font-size: 1.6em; }
main h2 { margin-top: 28px; font-size: 1.15em; border-bottom: 1px solid #e4e7eb;
          padding-bottom: 4px; }
main h3 { margin-top: 18px; font-size: 1em; color: #444; }
main p, main li { line-height: 1.55; }
main a { color: #1c7ed6; }
code, kbd { background: #eef2f7; padding: 1px 5px; border-radius: 3px;
            font-family: ui-monospace, monospace; font-size: .88em; }
pre { background: #1e1e1e; color: #e4e7eb; padding: 10px 12px; border-radius: 5px;
      overflow-x: auto; font-size: .82em; }
pre code { background: none; padding: 0; color: inherit; }
table { border-collapse: collapse; width: 100%; margin: 8px 0; font-size: .9em; }
th, td { text-align: left; padding: 6px 8px; border-bottom: 1px solid #e4e7eb;
         vertical-align: top; }
th { background: #f8f9fa; font-weight: 600; color: #555; }
.note { background: #fff4e6; border-left: 3px solid #f76707; padding: 8px 12px;
        margin: 10px 0; font-size: .9em; }
.tip  { background: #e3fafc; border-left: 3px solid #1c7ed6; padding: 8px 12px;
        margin: 10px 0; font-size: .9em; }
.err  { background: #fff5f5; border-left: 3px solid #e03131; padding: 8px 12px;
        margin: 10px 0; font-size: .9em; color: #c92a2a; }
.pill { display: inline-block; padding: 1px 7px; border-radius: 9px; background: #eef2f7;
        color: #456; font-size: .75em; font-weight: 600; margin-left: 6px; }
.toolbar { display: flex; gap: 8px; align-items: center; margin: 0 0 14px 0; }
.toolbar button { font: inherit; font-size: .85em; padding: 4px 12px; border-radius: 4px;
                  border: 1px solid #ccd3da; background: #fff; cursor: pointer; }
.toolbar button:hover { background: #eef2f7; }
.toolbar button.on { background: #1c7ed6; border-color: #1c7ed6; color: #fff; }
.toolbar .status { font-size: .82em; color: #888; margin-left: auto; }
.split { display: grid; grid-template-columns: 1fr 1fr; gap: 14px; align-items: start; }
.split textarea { width: 100%; min-height: 70vh; font-family: ui-monospace, monospace;
                  font-size: .82em; line-height: 1.5; padding: 10px; border-radius: 5px;
                  border: 1px solid #ccd3da; resize: vertical; }
.preview { border: 1px solid #e4e7eb; border-radius: 5px; padding: 14px 18px;
           min-height: 70vh; overflow-x: auto; }
.mermaid-block { margin: 14px 0; text-align: center; }
.mermaid-error { background: #fff5f5; border-left: 3px solid #e03131; padding: 8px 12px;
                 text-align: left; font-size: .85em; color: #c92a2a; }
.mermaid-error pre { background: #f8f0f0; color: #712b2b; }
"""


def _sidebar(active_slug: str) -> str:
    """The document list is fetched client-side, not baked in.

    A doc written to ``plans/design/`` while the page is open should appear
    on reload without the server having cached a list from process start.
    """
    home_cls = "active" if not active_slug else ""
    return (
        '<nav class="sidebar">'
        f'<a href="/design" class="{home_cls}">📐 Design</a>'
        '<h2>Documents</h2>'
        f'<div id="doclist" data-active="{html.escape(active_slug)}">'
        '<div class="dim">loading…</div></div>'
        '<h2>Actions</h2>'
        '<a href="#" id="newdoc">+ New design doc</a>'
        '<a class="back" href="/help">❓ Help</a>'
        '<a class="back" href="/">← Back to graph</a>'
        '</nav>'
    )


_INDEX_BODY = """
<h1>Design</h1>
<p>Somewhere to draw the plan — architecture, tiers, how the pieces sit
together — <em>without</em> drawing it on the graph canvas, where every node is
a registered <code>(role, kind)</code> that the runtime will try to run.</p>

<p>A design doc is a markdown file in <code>plans/design/</code> with
<code>mermaid</code> fences in it. It diffs in git, it renders on GitHub, and
an agent node can write one with the file-writing ability it already has.</p>

<div class="tip">Pick a document on the left, or <a href="#" id="newdoc2">start
a new one</a>. Editing happens on the document's own page.</div>

<h2>Writing a diagram</h2>
<p>Fence a block with <code>mermaid</code> and it renders:</p>
<pre><code>```mermaid
flowchart TD
  MW[middleware] --&gt; R[routers]
  R --&gt; C[core]
  C --&gt; T[tasks]
```</code></pre>
<p>Mermaid's own reference covers flowcharts, sequence, state, ER, Gantt and
C4 at <a href="https://mermaid.js.org/intro/">mermaid.js.org</a>.</p>

<h2>What this is not</h2>
<table>
  <tr><th>This page</th><th>The graph canvas</th></tr>
  <tr>
    <td>Inert. Nothing here runs, costs money, or appears in a run.</td>
    <td>Executable. Every node is dispatched; an orphan node still runs.</td>
  </tr>
  <tr>
    <td>Describes anything, including things that do not exist yet.</td>
    <td>Describes exactly what will execute, and nothing else.</td>
  </tr>
</table>
<div class="note">Because a design doc is prose, it can drift from the graph it
describes. <strong>Docs state; code proves.</strong> Date the drawing and say
what it was drawn against.</div>
"""


_SCRIPT = """
import { marked } from "%(marked)s";
import mermaid from "%(mermaid)s";

mermaid.initialize({ startOnLoad: false, theme: "neutral", securityLevel: "strict" });

const listEl = document.getElementById("doclist");
const activeSlug = listEl ? listEl.dataset.active : "";

async function loadList() {
  if (!listEl) return;
  try {
    const res = await fetch("/api/designs");
    if (!res.ok) throw new Error("HTTP " + res.status);
    const data = await res.json();
    if (!data.designs.length) {
      listEl.innerHTML = '<div class="dim">none yet</div>';
      return;
    }
    listEl.innerHTML = data.designs.map(d => {
      const cls = d.slug === activeSlug ? "active" : "";
      const pill = d.has_diagram ? '' : '<span class="pill">text</span>';
      return '<a class="' + cls + '" href="/design/' + encodeURIComponent(d.slug)
           + '">' + escapeHtml(d.title) + pill + '</a>';
    }).join("");
  } catch (err) {
    // A sidebar that fails silently reads as "you have no documents".
    listEl.innerHTML = '<div class="dim">could not load list: '
                     + escapeHtml(String(err)) + '</div>';
  }
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, c => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
  ));
}

/* Render markdown, then swap every mermaid fence for its SVG. Each diagram
   is rendered independently so one bad diagram shows its own error where it
   sits, instead of blanking the document. */
async function render(md, target) {
  target.innerHTML = marked.parse(md, { breaks: false, gfm: true });
  const blocks = target.querySelectorAll("pre > code.language-mermaid");
  let i = 0;
  for (const code of blocks) {
    const src = code.textContent;
    const holder = document.createElement("div");
    holder.className = "mermaid-block";
    try {
      const { svg } = await mermaid.render("mmd-" + (Date.now()) + "-" + (i++), src);
      holder.innerHTML = svg;
    } catch (err) {
      holder.className = "mermaid-error";
      holder.innerHTML = "<strong>mermaid could not draw this block</strong><pre>"
                       + escapeHtml(err && err.message ? err.message : String(err))
                       + "</pre>";
    }
    code.parentElement.replaceWith(holder);
  }
}

async function newDoc() {
  const raw = window.prompt(
    "New design doc — short name (lowercase letters, digits and dashes):", "");
  if (raw === null) return;
  const slug = raw.trim().toLowerCase();
  if (!/^[a-z0-9][a-z0-9-]{0,79}$/.test(slug)) {
    window.alert("Not a usable name: " + raw
      + "\\n\\nUse lowercase letters, digits and dashes, e.g. tier-map");
    return;
  }
  const body = %(template)s.replace("<title>", slug.replace(/-/g, " "));
  const res = await fetch("/api/designs/" + encodeURIComponent(slug),
                          { method: "POST", body });
  if (!res.ok) {
    let msg = "HTTP " + res.status;
    try { msg = (await res.json()).error || msg; } catch (_) {}
    window.alert("Could not create it: " + msg);
    return;
  }
  window.location.href = "/design/" + encodeURIComponent(slug);
}

for (const id of ["newdoc", "newdoc2"]) {
  const el = document.getElementById(id);
  if (el) el.addEventListener("click", (e) => { e.preventDefault(); newDoc(); });
}

const docEl = document.getElementById("doc");
if (docEl) {
  const slug = docEl.dataset.slug;
  const editor = document.getElementById("editor");
  const preview = document.getElementById("preview");
  const status = document.getElementById("status");
  const btnView = document.getElementById("btn-view");
  const btnEdit = document.getElementById("btn-edit");
  const btnSave = document.getElementById("btn-save");
  const split = document.getElementById("split");
  let saved = "";

  function setMode(editing) {
    split.style.display = editing ? "grid" : "block";
    editor.style.display = editing ? "block" : "none";
    btnSave.style.display = editing ? "inline-block" : "none";
    btnView.classList.toggle("on", !editing);
    btnEdit.classList.toggle("on", editing);
  }

  async function load() {
    const res = await fetch("/api/designs/" + encodeURIComponent(slug));
    if (!res.ok) {
      let msg = "HTTP " + res.status;
      try { msg = (await res.json()).error || msg; } catch (_) {}
      preview.innerHTML = '<div class="err">Could not load this document: '
                        + escapeHtml(msg) + '</div>';
      return;
    }
    saved = await res.text();
    editor.value = saved;
    await render(saved, preview);
    status.textContent = "";
  }

  let timer = null;
  editor.addEventListener("input", () => {
    status.textContent = editor.value === saved ? "" : "unsaved changes";
    clearTimeout(timer);
    timer = setTimeout(() => render(editor.value, preview), 400);
  });

  btnView.addEventListener("click", () => setMode(false));
  btnEdit.addEventListener("click", () => setMode(true));
  btnSave.addEventListener("click", async () => {
    status.textContent = "saving…";
    const res = await fetch("/api/designs/" + encodeURIComponent(slug),
                            { method: "POST", body: editor.value });
    if (!res.ok) {
      let msg = "HTTP " + res.status;
      try { msg = (await res.json()).error || msg; } catch (_) {}
      status.textContent = "save failed: " + msg;
      return;
    }
    saved = editor.value;
    status.textContent = "saved";
  });

  window.addEventListener("beforeunload", (e) => {
    if (editor.value !== saved) { e.preventDefault(); e.returnValue = ""; }
  });

  setMode(false);
  load();
}

loadList();
"""


def _doc_body(slug: str) -> str:
    """A document page. The markdown itself is fetched client-side, so the
    same bytes feed the preview and the editor and cannot disagree."""
    safe = html.escape(slug)
    return (
        f'<div id="doc" data-slug="{safe}">'
        '<div class="toolbar">'
        '<button id="btn-view" class="on" type="button">View</button>'
        '<button id="btn-edit" type="button">Edit</button>'
        '<button id="btn-save" type="button" style="display:none">Save</button>'
        '<span class="status" id="status"></span>'
        '</div>'
        '<div id="split" class="split" style="display:block">'
        '<textarea id="editor" spellcheck="false" style="display:none"></textarea>'
        '<div class="preview" id="preview"></div>'
        '</div>'
        '</div>'
    )


def _not_found_body(slug: str) -> str:
    return (
        "<h1>No such design doc</h1>"
        f"<p>Nothing at <code>plans/design/{html.escape(slug)}.md</code>. "
        '<a href="/design">Back to the index</a>, or create it from the '
        "sidebar.</p>"
    )


def _script() -> str:
    import json as _json
    return _SCRIPT % {
        "marked": MARKED_URL,
        "mermaid": MERMAID_URL,
        # json.dumps gives a correctly escaped JS string literal for a
        # template that contains backticks, newlines and quotes.
        "template": _json.dumps(designs.template()),
    }


def render_design_page(slug: str = "") -> tuple[int, dict, bytes]:
    """GET /design (slug='') or /design/<slug>."""
    status = 200
    target = designs.resolve(slug) if slug else None
    if not slug:
        title, body = "Design", _INDEX_BODY
    elif target is None or not target.exists():
        status = 404
        title, body = "Not found", _not_found_body(slug)
    else:
        title, body = slug, _doc_body(slug)

    page = (
        '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
        f"<title>{html.escape(title)} — Orchestrator Design</title>"
        f"<style>{_CSS}</style></head><body>"
        f"{_sidebar(slug if status == 200 else '')}"
        f"<main>{body}</main>"
        f'<script type="module">{_script()}</script>'
        "</body></html>"
    )
    encoded = page.encode("utf-8")
    return status, {
        "Content-Type": "text/html; charset=utf-8",
        "Content-Length": str(len(encoded)),
    }, encoded
