"""Multi-page help docs served under /help/*.

Single-file docs site. PAGES maps slug → (title, category, body), where
``body`` is either an HTML string or a zero-argument callable returning
one. ``render_help_page(slug)`` wraps it in a shared layout with a sidebar
generated from PAGES.

**Anything the registry already knows is generated, not written.** The
plugin reference used to be hand-maintained prose that opened with "The 22
plugins registered at startup"; there are 72. Config schemas carry their own
descriptions, defaults, enums and presets, so a page built from
``_REGISTRY`` at render time cannot go stale, and a plugin added tomorrow
documents itself. The same goes for the halt classifier's category table,
which is a tuple in ``halt_classifier`` and now renders straight from it.

Prose is for what a schema cannot say: why a thing exists, which of two
options to pick, what the failure looks like. That part is colocated with
the code it documents — if you change a route or a button, updating the
matching page belongs in the same commit.
"""
from __future__ import annotations

import html
from typing import Callable


# ── content ──────────────────────────────────────────────────────────

_INDEX_BODY = r"""
<h1>🧭 AI Pitlane Help</h1>
<p>A graph of agents. Nodes do things, edges say what feeds what, and the
backend behind any node is a field you can change.</p>

<h2>Start here</h2>
<ul>
  <li><a href="/help/tutorials/first-run">Your first run</a> — launch a
      graph, watch it execute, abort it. No daemon to start first.</li>
  <li><a href="/help/concepts/graph">Graphs, nodes and edges</a> — the five
      minutes of vocabulary everything else assumes.</li>
  <li><a href="/help/tutorials/target-repo">Point a graph at another repo</a>
      — do real work somewhere you can throw away.</li>
  <li><a href="/help/concepts/design">Design docs</a> — draw the architecture
      somewhere the runtime will not try to run it.</li>
</ul>

<h2>Four sections</h2>
<ul>
  <li><strong>Tutorials</strong> — task-driven walkthroughs, in order.</li>
  <li><strong>Concepts</strong> — how the pieces fit, and which of two
      options to pick. Read these when something works but you are not sure
      why.</li>
  <li><strong>Reference</strong> — exhaustive. Every plugin and its config,
      every route, the work-order format, the halt categories.</li>
  <li><strong>Runbooks</strong> — when something has already gone wrong.</li>
</ul>

<h2>If you only read three pages</h2>
<table>
  <tr><th>page</th><th>because</th></tr>
  <tr><td><a href="/help/concepts/config">Config, defaults and tokens</a></td>
      <td>Explains why a node with an empty config block works, and why
          <code>${slice_di}</code> does not silently become nothing.</td></tr>
  <tr><td><a href="/help/concepts/target-repo">Target repo</a></td>
      <td>Keeps agents out of the orchestrator's own tree, and prevents the
          most confusing failure there is.</td></tr>
  <tr><td><a href="/help/reference/plugins">Plugin reference</a></td>
      <td>Generated from the live registry, so it is never out of date.</td></tr>
</table>

<div class="tip">The <a href="/help/reference/plugins">plugin reference</a> and
<a href="/help/reference/halt">halt categories</a> are built from the running
code every time you open them. If they disagree with a hand-written page here,
believe them.</div>
"""

_TUT_FIRST_RUN = r"""
<h1>Your first run</h1>
<p>Goal: launch the default graph from the dashboard and watch it execute from start to finish. There is nothing to start beforehand — since <code>plans/0003</code> each run is its own transient systemd unit, and no daemon has to be up for the Launch button to work.</p>

<h2>1. Open the dashboard</h2>
<ol>
  <li>In one terminal, from the repo root:
    <pre>.venv/bin/python -m orchestrator.graph_dashboard --port 9191</pre>
  </li>
  <li>Open <a href="http://127.0.0.1:9191/">http://127.0.0.1:9191/</a> in your browser.</li>
  <li>You should see three columns: palette (left), canvas with three coloured nodes (middle), node inspector (right). The runbar at the top right shows <span style="color:#2b8a3e">● idle</span>. It polls <code>/api/graph/watchdog-status</code>, which reads the coordinator file and the run records from disk — the route name is historical; nothing has to be running for it to answer.</li>
</ol>
<div class="note">The runbar also carries <kbd>⚡ Start watchdog</kbd> / <kbd>⏼ Stop watchdog</kbd>. They drive the legacy <code>orchestrator-watchdog</code> unit, which is being retired and which Launch no longer uses. Leave them alone for this tutorial.</div>

<h2>2. Check the project</h2>
<p>The project dropdown defaults to <code>Default (local-only, zero budget)</code>: a supervisor → implementer → reviewer chain using <strong>free local plugins only</strong> (a pure-Python classifier, <code>implementer.gemma_local</code> against a vLLM on <code>127.0.0.1:11440</code>, and a local reviewer). The <code>litellm</code> and <code>claude_counter</code> enforcers are both at zero, so a paid implementer would be refused if anyone added one.</p>
<p>No vLLM on <code>:11440</code>? The implementer node fails with a structured error and the run reports <code>failed</code>. That is the expected outcome on a bare machine, and it costs nothing.</p>

<h2>3. Preview the launch</h2>
<p>Click <kbd>Preview launch</kbd>. It lists the nodes in execution order, any warnings from the graph check, the scan targets and output files, and the target repo. Nothing runs.</p>

<h2>4. Launch the run</h2>
<p>Click <kbd>▶ Launch</kbd>. Behind the button, <code>POST /api/graph/launch</code> hands the graph to <code>run_launcher</code>, which starts</p>
<pre>python -m orchestrator.modes.graph_runtime_cli ai-queue/operations/projects/default.graph.json</pre>
<p>as a transient unit named <code>pitlane-run-default-&lt;timestamp&gt;</code> via <code>systemd-run --user --collect</code>. The runbar label changes to <code>running · &lt;run_id&gt; · &lt;elapsed&gt;s</code>. You can see the unit from a terminal:</p>
<pre>systemctl --user list-units 'pitlane-run-*'
journalctl --user -u 'pitlane-run-*' -f      # the run's stdout, ending in run_id=… status=…</pre>
<p>Without a systemd user session the launcher falls back to a plain process group and says so — the response carries <code>supervisor: process-group</code> and Abort becomes best-effort. If the button shows a red error instead, see <a href="/help/runbooks/launch-503">Runbook: Launch fails</a>.</p>

<h2>5. Watch the nodes execute</h2>
<p>Every second the dashboard polls <code>/api/runs/&lt;run_id&gt;/nodes</code> and repaints the canvas. Nodes light up by status:</p>
<ul>
  <li><span class="pill" style="background:#b2f2bb">running</span> thick green outline, pulsing</li>
  <li><span class="pill" style="background:#d3f9d8">complete</span> solid green</li>
  <li><span class="pill" style="background:#ffc9c9">failed</span> red</li>
  <li><span class="pill" style="background:#e9ecef">skipped</span> grey, transparent (a router chose a different branch)</li>
</ul>

<h2>6. Inspect a finished node</h2>
<p>Click a now-green node. The right panel shows a coloured run-status card with <code>duration_s</code> and a one-line summary (verdict for reviewers, commit SHA for implementers, finding count for scanners).</p>

<h2>7. Where did the run go?</h2>
<p>Every run writes a directory under <code>ai-queue/operations/mode_runs/&lt;run_id&gt;/</code>. <code>state.json</code> is the whole GraphRun dataclass serialized; per-node outputs are under <code>outputs.&lt;node_id&gt;</code>. The dashboard reads this file — nothing is hidden. Never edit that directory by hand; it is the record of what happened.</p>

<h2>8. Abort, if you need to</h2>
<p><kbd>■ Abort</kbd> runs <code>systemctl --user stop</code> on every <code>pitlane-run-*</code> unit, which kills each unit's whole cgroup — a <code>claude</code> or <code>codex</code> child that is still billing goes with it. The response says what it actually stopped; <code>stopped: 0</code> means nothing was running, and it is never reported as a success at stopping something.</p>
<p>A run whose process died on its own (a reboot, a kill from outside) stays <code>status: running</code> on disk — there is no crash recovery. <code>python -m orchestrator.drain --reap</code> marks such runs failed and requeues nothing.</p>

<div class="tip">Next: <a href="/help/tutorials/build-graph">Build a graph from scratch</a></div>
"""

_TUT_BUILD_GRAPH = r"""
<h1>Build a graph from scratch</h1>
<p>Goal: create an empty project, compose a Scanner → Reviewer pipeline, save it, launch it.</p>

<h2>1. Create the project</h2>
<ol>
  <li>In the left palette, click <kbd>+ New project</kbd>.</li>
  <li>Enter a name (lowercase, letters/numbers/underscore/hyphen, max 32 chars). Example: <code>my_first_graph</code>.</li>
  <li>Click <kbd>Create</kbd>. The dropdown switches to the new project. The canvas shows one node: <code>sup_1</code> (a placeholder supervisor — required so the graph validates; you'll delete it).</li>
</ol>

<h2>2. What came with the empty project?</h2>
<p>Because Plan O mandates paid-API-off-by-default, a new project is seeded with:</p>
<ul>
  <li>One supervisor node (<code>sup_1</code>).</li>
  <li>One manual trigger (<code>event: manual</code>).</li>
  <li>Two budget enforcers: <code>litellm daily_usd_cap=0</code> and <code>claude_counter max_dispatches_per_day=0</code>.</li>
</ul>
<p>Free (local) plugins run fine under these caps. Paid plugins will be blocked by the budget evaluator.</p>

<h2>3. Delete the placeholder</h2>
<p>Click <code>sup_1</code> → press <kbd>Delete</kbd> or <kbd>Backspace</kbd>. Gone. Now the canvas is empty.</p>
<div class="note">The graph validator requires ≥1 node at save time — so the next drag-drop must land before you can save layout changes. It's fine to have an empty canvas momentarily; just don't click Save (or drag) until you've added something.</div>

<h2>4. Drag kinds from the palette</h2>
<p>Grab <code>scanner_adversarial_two_pass</code> from the left palette and drop it onto the middle of the canvas. A new node appears at the drop point with an auto-generated id like <code>adversarial_two_pass_abc</code>.</p>
<p>Repeat with <code>reviewer_local_ai</code>. Now you have two nodes.</p>

<h2>5. Connect them</h2>
<p>Hover over the scanner node — small round handles appear on its edges. Drag from the right handle (output) to the reviewer's left handle (input). An arrow is drawn. The layout saves automatically; refresh the page to confirm.</p>

<h2>6. Configure each node</h2>
<p>Click a node → the inspector opens with four tabs:</p>
<ul>
  <li><strong>Node</strong> — core identity fields (<code>id</code>, <code>role</code>, <code>kind</code>).</li>
  <li><strong>Config</strong> — form rendered from the plugin's <code>config_schema()</code>. Most local plugins have no strict config; you'll see <em>"This plugin declares no strict config fields"</em> and that's fine.</li>
  <li><strong>Metadata</strong> — free-form key/value rows for arbitrary tags.</li>
  <li><strong>UI</strong> — color, icon, group, and x/y position.</li>
</ul>
<p>Set a color on each node and hit Save — visual distinction makes the canvas readable.</p>

<h2>7. Launch it</h2>
<p>Click <kbd>Preview launch</kbd>, then <kbd>▶ Launch</kbd>. Your custom graph runs in its own transient systemd unit; nodes light up live.</p>

<div class="tip">Next: <a href="/help/tutorials/enable-paid">Turn on paid implementers</a></div>
"""

_TUT_ENABLE_PAID = r"""
<h1>Turn on paid implementers</h1>
<p>Goal: take a project from zero-cap (the default) to a deliberate, capped paid-API budget — for example enabling <code>claude_cli</code> or <code>c_specialist</code> on a specific project.</p>

<div class="note"><strong>Read this first.</strong> Paid implementers spend real dollars against your Anthropic / Cerebras / OpenAI account. The dashboard cannot refill your balance, nor can it stop a cap-defying bug in an enforcer plugin. The safe default is for a reason: every new project ships with zero caps.</div>

<h2>1. Pick a project you trust</h2>
<p>Only raise caps on a project where you've read the graph end-to-end and understand every dispatch. Good candidate: a scratch project you just built for testing. Bad candidate: a shared default template.</p>

<h2>2. Give the implementer its key</h2>
<p>A paid plugin names an environment variable (its <code>api_key_env</code>); the key itself never goes in a graph. Which one depends on the vendor:</p>
<pre>ANTHROPIC_API_KEY   # claude_cli implementer, when not using the claude CLI's own login
CEREBRAS_API_KEY    # c_specialist implementer
OPENAI_API_KEY      # vue_specialist / sql_specialist / security_focused reviewer</pre>
<p>Set it on <a href="/connections">/connections</a> → <em>Set secret</em>. That writes <code>~/.config/ai-pitlane/secrets.env</code> (mode 600, outside the repo), and <strong>every run loads that file at its own start</strong> — which matters, because a ▶ Launch run is a fresh <code>systemd-run --user</code> unit and does not inherit the dashboard's environment, let alone your shell's. A plain <code>export</code> in the terminal reaches the dashboard and the process-group fallback only; to push one into systemd-launched runs you would need <code>systemctl --user import-environment ANTHROPIC_API_KEY</code>. Prefer the panel. A variable that is already set always wins over the stored one.</p>
<p>CLI vendors (<code>claude</code>, <code>codex</code>) hold their own login; <code>/connections</code> reports whether they are signed in and can open the vendor's login for you. Do not go on until the vendor you need shows <em>connected</em> there.</p>

<h2>3. Raise the caps</h2>
<p>In the dashboard, click empty canvas space to open project settings, then edit the <code>budget</code> JSON. The same structure is stored in <code>ai-queue/operations/projects/&lt;your_project&gt;.graph.json</code>:</p>
<pre>"budget": {
  "enforcers": [
    {"kind": "litellm",        "config": {"daily_usd_cap": 5.0, "mode": "hard"}},
    {"kind": "claude_counter", "config": {"max_dispatches_per_day": 30}}
  ]
}</pre>
<p>Decide the caps. Reasonable starting values:</p>
<ul>
  <li><code>daily_usd_cap: 1.0</code> — capped at a dollar a day. Hard-to-miss guardrail.</li>
  <li><code>mode: "hard"</code> — refuses the call when the cap is hit. <code>"soft"</code> refuses too, but names the configured <code>fallback_kind</code> in the node's error for a router or a human to act on; nothing is re-dispatched for you.</li>
  <li><code>max_dispatches_per_day: 10</code> — ten total Claude dispatches. Low enough that a runaway loop costs pennies, not dollars.</li>
</ul>

<h2>4. Add a paid implementer node</h2>
<ol>
  <li>Open the dashboard. The project now shows your new caps (the budget enforcers are visualized as the project's <code>budget</code> block — no node — so you see effect only by launching).</li>
  <li>Drag <code>implementer_claude_cli</code> (or <code>c_specialist</code> / <code>vue_specialist</code> / <code>sql_specialist</code>) from the palette onto the canvas.</li>
  <li>Connect it into your pipeline.</li>
</ol>

<h2>5. Launch and watch spend</h2>
<p>Click <kbd>▶ Launch</kbd>. The budget evaluator will:</p>
<ol>
  <li>Before invocation: call each enforcer's <code>check_before_call(node, estimated_cost_usd, config)</code>. First deny wins — the node errors with <code>BudgetExceededError</code> before a single token goes out.</li>
  <li>After invocation: call each enforcer's <code>record_after_call(node, actual_cost_usd, latency_ms, config)</code> so spend counters advance.</li>
</ol>
<p>You'll see spend against the <code>litellm</code> proxy if you have it running on localhost:4000 (see <a href="/help/reference/env">reference: env + systemd</a>).</p>

<h2>6. Test the cap</h2>
<p>Intentionally set <code>daily_usd_cap: 0.01</code>, launch, watch the node fail with <code>daily cap $0.01 reached</code>. Then raise back to your real cap. This confirms your wiring is working, not just configured.</p>

<div class="note">Remember to undo the caps if this was a one-off experiment. <code>git diff ai-queue/operations/projects/</code> will remind you what's changed.</div>
"""

_TUT_WRITE_WIDGET = r"""
<h1>Write a custom widget</h1>
<p>Goal: ship a plugin-shipped JS component that replaces the auto-form when someone clicks a node of your plugin's kind. The canonical example is <code>router_rule_based.widget.js</code> — this tutorial builds a simplified analogue.</p>

<h2>1. Why</h2>
<p>The dashboard auto-renders a Config form from your plugin's JSON-Schema. For simple strict configs that's enough. When your config has complex repeated structure (a rule table, a graph of sub-items, a visual picker) the auto-form isn't great. Ship a widget.</p>

<h2>2. The contract (public, stable)</h2>
<p>A widget is an ES module. The default export is a Vue 3 component that:</p>
<ul>
  <li>accepts props <code>{ config: object, availableImplementers?: string[] }</code></li>
  <li>emits <code>update:config</code> with the complete next config object</li>
  <li>imports only from the <code>vue</code> bare-specifier (resolved via the dashboard's importmap)</li>
</ul>

<h2>3. Tell the dashboard you have one</h2>
<p>In your plugin's <code>config_schema()</code>, add a top-level <code>$widget</code> key pointing to the filename:</p>
<pre>@classmethod
def config_schema(cls) -> dict:
    return {
        "$widget": "my_plugin.widget.js",
        "type": "object",
        "properties": { ... },
        "additionalProperties": False,
    }</pre>
<p>The dashboard's <code>/api/plugins</code> handler will flag your plugin as widget-bearing only when both the schema advertises it AND the file actually exists next to the Python module.</p>

<h2>4. Write the widget</h2>
<p>Place <code>my_plugin.widget.js</code> next to your plugin's Python file. Minimal example — two fields, an on-change emit:</p>
<pre>import { h, defineComponent } from 'vue'

export default defineComponent({
  name: 'MyPluginWidget',
  props: {
    config: { type: Object, required: true },
  },
  emits: ['update:config'],
  setup(props, { emit }) {
    function update(patch) {
      emit('update:config', { ...(props.config || {}), ...patch })
    }
    return () => h('div', [
      h('label', {}, 'endpoint'),
      h('input', {
        type: 'text',
        value: props.config.endpoint || '',
        onInput: e =&gt; update({ endpoint: e.target.value }),
      }),
      h('label', { style: 'margin-top:8px;display:block' }, 'enabled'),
      h('input', {
        type: 'checkbox',
        checked: !!props.config.enabled,
        onChange: e =&gt; update({ enabled: e.target.checked }),
      }),
    ])
  },
})</pre>

<h2>5. How the dashboard loads it</h2>
<ol>
  <li>On node-click, the dashboard checks <code>plugins[role:kind].widget</code>.</li>
  <li>If non-null, it dynamic-<code>import()</code>s <code>/api/plugin-widgets/&lt;filename&gt;</code>.</li>
  <li>On success, the component is cached and rendered inside the Config tab with <code>config</code> bound to the edit buffer.</li>
  <li>Your <code>update:config</code> emit replaces <code>cfgBuf.value</code>. Save writes it to disk.</li>
</ol>
<p>On load failure (syntax error in your JS, missing default export, etc.), the dashboard shows a red error banner and falls back to the auto-form + JSON textarea so the operator isn't locked out.</p>

<h2>6. Test it fast</h2>
<ol>
  <li>Add a node of your plugin kind to a project.</li>
  <li>Click it → Config tab should render your widget instead of the auto-form.</li>
  <li>Edit → Save → reload → your config round-trips.</li>
</ol>

<h2>7. Gotchas</h2>
<ul>
  <li><strong>No build step.</strong> The dashboard serves ES modules raw. Write modern JS (optional chaining, destructuring, async) — Firefox/Chrome handle it.</li>
  <li><strong>No CSS imports.</strong> Inline styles or use <code>:deep()</code>-compatible class names on the host page.</li>
  <li><strong>No third-party Vue plugins.</strong> Only the <code>vue</code> bare-specifier is in the importmap. Add more to <code>graph_viewer_html.py</code>'s importmap if your widget needs them.</li>
  <li><strong>Path safety.</strong> The serve-widget endpoint rejects traversal, absolute paths, and non-<code>.widget.js</code> suffixes. Your file MUST live in <code>agents/</code> or <code>agents/plugins/</code>.</li>
</ul>
"""

_REF_ROUTES = r"""
<h1>API routes</h1>
<p>Every HTTP endpoint the dashboard exposes on port 9191.</p>

<h2>Core</h2>
<table>
  <thead><tr><th>Method + path</th><th>Returns</th><th>Notes</th></tr></thead>
  <tbody>
    <tr><td><code>GET /</code></td><td>HTML</td><td>Graph visualizer (single-page Vue app).</td></tr>
    <tr><td><code>GET /help</code>, <code>GET /help/&lt;slug&gt;</code></td><td>HTML</td><td>These help pages.</td></tr>
    <tr><td><code>GET /connections</code></td><td>HTML</td><td>The Connections page.</td></tr>
    <tr><td><code>GET /api/connections</code></td><td>JSON</td><td>Every connection, its state, and which projects depend on it. Never contains a key.</td></tr>
    <tr><td><code>POST /api/connections/test</code></td><td>JSON</td><td>Probe one connection. Body <code>{"id": "..."}</code>. Asks for a model list, so it costs nothing.</td></tr>
    <tr><td><code>POST /api/connections/secret</code></td><td>JSON</td><td>Store one API key. Body <code>{"name": "OPENAI_API_KEY", "value": "..."}</code>. Never echoed back.</td></tr>
    <tr><td><code>POST /api/connections/secret/clear</code></td><td>JSON</td><td>Forget one API key.</td></tr>
    <tr><td><code>GET /api/repositories</code></td><td>JSON</td><td>Registered repositories with their branch, remote and state, plus the GitHub connection. Local read — no network.</td></tr>
    <tr><td><code>GET /api/repositories/github?limit=</code></td><td>JSON</td><td>Repositories on your GitHub account, for the clone picker.</td></tr>
    <tr><td><code>POST /api/repositories/add</code></td><td>JSON</td><td>Register a checkout already on disk. Body <code>{"path": "/abs/path"}</code>.</td></tr>
    <tr><td><code>POST /api/repositories/remove</code></td><td>JSON</td><td>Forget one. Body <code>{"id": "..."}</code>. Deletes nothing on disk.</td></tr>
    <tr><td><code>POST /api/repositories/test</code></td><td>JSON</td><td><code>git ls-remote</code> — authenticates exactly as a push would, writes nothing.</td></tr>
    <tr><td><code>POST /api/repositories/clone</code></td><td>JSON</td><td>Clone from GitHub and register it. Refuses to clone over an existing directory.</td></tr>
    <tr><td><code>POST /api/connections/add</code></td><td>JSON</td><td>Record a provider. Body <code>{"label", "base_url", "api_key_env", "key", "model"}</code>. The key goes to the secrets store, not the connection list.</td></tr>
    <tr><td><code>POST /api/connections/remove</code></td><td>JSON</td><td>Forget one you added. Body <code>{"id": "..."}</code>. The stored key is kept.</td></tr>
    <tr><td><code>POST /api/connections/login</code></td><td>JSON</td><td>Start a CLI vendor's own login in a terminal. Body <code>{"id": "claude"}</code>.</td></tr>
    <tr><td><code>POST /api/connections/models</code></td><td>JSON</td><td>Record a model profile for an endpoint — its context window and quirks. Body <code>{"endpoint", "model", "context_window"?, "thinking"?, "no_sampling_params"?}</code>; a field left out keeps its value. Read by the token budget before every local call.</td></tr>
    <tr><td><code>POST /api/connections/models/remove</code></td><td>JSON</td><td>Forget one recorded model profile. Body <code>{"endpoint", "model"}</code>. A shipped default, if any, shows again.</td></tr>
    <tr><td><code>GET /api/work-orders?project=</code></td><td>JSON</td><td>The project's work queue, in the order the picker will run it. Each entry carries the rework counters kept on the order itself — <code>attempts</code> (every pick), <code>redo_count</code> (reviewer redos only), <code>spent_usd</code>, <code>last_verdict</code>, <code>convergence_warning</code> — and the response carries a <code>summary</code> (<code>redo_rate</code>, <code>stuck_in_progress</code>, <code>convergence_warnings</code>).</td></tr>
    <tr><td><code>POST /api/work-orders/new?project=</code></td><td>JSON</td><td>Create one work-order from the template. Body <code>{"name": "..."}</code>. Born <code>status: draft</code> — nothing is queued until you edit it.</td></tr>
    <tr><td><code>GET /api/activity</code></td><td>JSON</td><td>Recent run events, newest first — what the activity tape shows.</td></tr>
    <tr><td><code>GET /api/files</code>, <code>/api/files/&lt;path&gt;</code></td><td>JSON</td><td>Plugin source files, for the in-browser plugin editor.</td></tr>
    <tr><td><code>GET /api/fs/ls</code></td><td>JSON</td><td>Directory listing for the file/target picker dialogs.</td></tr>
    <tr><td><code>GET /api/repos/discover</code></td><td>JSON</td><td>Git checkouts found nearby, offered in the launch panel's target-repo box.</td></tr>
    <tr><td><code>GET /api/watchdog/check</code></td><td>JSON</td><td>Legacy watchdog diagnostics: systemd unit state, socket reachability and matching processes.</td></tr>
    <tr><td><code>GET /api/watchdog/journal</code></td><td>JSON</td><td>Watchdog log lines — what the Journal button opens.</td></tr>
    <tr><td><code>POST /api/watchdog/reload-plugins</code></td><td>JSON</td><td>Re-import plugins in the running watchdog, without restarting it.</td></tr>
  </tbody>
</table>

<h2>Projects &amp; graphs</h2>
<table>
  <thead><tr><th>Method + path</th><th>Request</th><th>Response</th></tr></thead>
  <tbody>
    <tr><td><code>GET /api/graph/projects</code></td><td>—</td><td><code>{projects: [{name,display_name,active}], active: &lt;name&gt;}</code></td></tr>
    <tr><td><code>GET /api/graph?project=&lt;n&gt;</code></td><td>—</td><td>Vue Flow shape + <code>raw</code> ProjectGraph. 404 if unknown.</td></tr>
    <tr><td><code>POST /api/projects</code></td><td><code>{name, display_name?, description?}</code></td><td>201 on success, 409 on conflict, 400 on bad name. Seeds placeholder supervisor + manual trigger + zero-cap enforcers.</td></tr>
    <tr><td><code>POST /api/graphs/&lt;p&gt;/layout</code></td><td><code>{nodes:[{id,position}], edges:[{source,target,when_target?}]}</code></td><td>Bulk update positions + replace edges. Validates the full graph.</td></tr>
    <tr><td><code>POST /api/graphs/&lt;p&gt;/nodes</code></td><td><code>{id, role, kind, config, metadata?, ui?}</code></td><td>Append a node. 400 on duplicate id.</td></tr>
    <tr><td><code>DELETE /api/graphs/&lt;p&gt;/nodes/&lt;id&gt;</code></td><td>—</td><td>Remove node + any edges referencing it.</td></tr>
    <tr><td><code>POST /api/graph/node/save?project=&lt;p&gt;</code></td><td><code>{node_id, id?, role?, kind?, config?, metadata?, ui?}</code></td><td>Patch: only present fields replace. Renaming <code>id</code> rewires edges that referenced the old id. git-commits when <code>ORCHESTRATOR_GRAPH_AUTOCOMMIT</code> ≠ 0.</td></tr>
    <tr><td><code>GET /api/graphs/&lt;p&gt;/annotations</code></td><td>&mdash;</td><td><code>{notes, groups, node_ids, colors}</code>. Notes and tier groups drawn over the graph. Inert &mdash; see <a href="/help/concepts/design">Design docs</a>.</td></tr>
    <tr><td><code>POST /api/graphs/&lt;p&gt;/annotations</code></td><td><code>{notes:[{id,text,x,y,width?,color?}], groups:[{id,label,members,color?}]}</code></td><td>Replace the drawing. Touches <code>graph.extensions</code> only &mdash; nodes and edges are carried through untouched. A group must not carry geometry; group members that are not nodes are pruned and reported.</td></tr>
    <tr><td><code>POST /api/graph/project/save?project=&lt;p&gt;</code></td><td><code>{display_name?, description?, metadata?, beacon_config?, handoff_config?, budget?, triggers?, extensions?}</code></td><td>Patch graph-level configuration. Validates the full graph before writing.</td></tr>
  </tbody>
</table>

<h2>Design docs</h2>
<p>The inert half of the tool. A design doc is a markdown file in
<code>plans/design/</code> with <code>mermaid</code> fences in it; nothing here
executes, costs money, or appears in a run. See
<a href="/help/concepts/design">Design docs</a>.</p>
<table>
  <thead><tr><th>Method + path</th><th>Request</th><th>Response</th></tr></thead>
  <tbody>
    <tr><td><code>GET /api/designs</code></td><td>&mdash;</td><td><code>{designs: [{slug, title, has_diagram, modified}], dir}</code>. Newest-modified first. Files whose stem is not a valid slug are skipped and logged.</td></tr>
    <tr><td><code>GET /api/designs/&lt;slug&gt;</code></td><td>&mdash;</td><td>Raw markdown, <code>text/markdown</code>. 403 on an unacceptable slug, 404 if absent.</td></tr>
    <tr><td><code>POST /api/designs/&lt;slug&gt;</code></td><td>markdown as plain text (not JSON)</td><td><code>{ok, slug, created, path, bytes}</code>. Atomic write, no git commit. 403 on slug, 413 over 1&nbsp;MB.</td></tr>
  </tbody>
</table>
<div class="note"><code>&lt;slug&gt;</code> is a bare stem &mdash;
<code>^[a-z0-9][a-z0-9-]{0,79}$</code>. Separators and dots are rejected by
shape, not sanitised, so <code>../</code> can never resolve.</div>

<h2>Plugins &amp; widgets</h2>
<table>
  <thead><tr><th>Method + path</th><th>Returns</th></tr></thead>
  <tbody>
    <tr><td><code>GET /api/plugins</code></td><td><code>{plugins: [{role, kind, class, config_schema, widget|null}]}</code></td></tr>
    <tr><td><code>GET /api/plugin-widgets/&lt;file&gt;</code></td><td>ES-module source. Path-validated to <code>agents/</code> + <code>agents/plugins/</code>, must end <code>.widget.js</code>. 404 otherwise.</td></tr>
  </tbody>
</table>

<h2>Runs</h2>
<table>
  <thead><tr><th>Method + path</th><th>Returns</th></tr></thead>
  <tbody>
    <tr><td><code>GET /api/runs?limit=N</code></td><td><code>{runs: [...]}</code> most recent first by <code>started_at</code>. Default limit 20.</td></tr>
    <tr><td><code>GET /api/runs/&lt;run_id&gt;</code></td><td>Full state.json. 400 if id format invalid, 404 if missing.</td></tr>
    <tr><td><code>GET /api/runs/&lt;run_id&gt;/nodes</code></td><td><code>{run_id, status, nodes: {&lt;node_id&gt;: {status, role, kind, duration_s, error, summary, session, usage}}}</code>. Status inferred from NodeOutput shape. <code>usage</code> is the node's metered record — model, input/output tokens, cost_usd, source — <code>null</code> on runs written before state.json schema 2 (2026-09-01) and on nodes that metered nothing.</td></tr>
  </tbody>
</table>

<h2>Watchdog (orchestrator loop)</h2>
<table>
  <thead><tr><th>Method + path</th><th>Effect</th></tr></thead>
  <tbody>
    <tr><td><code>GET /api/graph/watchdog-status</code></td><td>Reads the coordinator file and the run records from disk &mdash; no socket, no daemon. 200 with <code>{active_project, active_runs, coordinator_held_by, units, stranded_runs}</code>. Correct after a restart, and it can see runs the dashboard did not start.</td></tr>
    <tr><td><code>POST /api/graph/launch?project=&lt;p&gt;</code></td><td>Starts the graph in a transient systemd unit (<code>systemd-run --user --collect --unit=pitlane-run-&hellip;</code>). 200 with <code>{launched, unit, nodes}</code>.</td></tr>
    <tr><td><code>POST /api/graph/abort</code></td><td><code>systemctl --user stop</code> on every <code>pitlane-run-*</code> unit, which kills each unit&rsquo;s whole <strong>cgroup</strong> &mdash; so the <code>claude</code>/<code>codex</code> child dies with it. Reports what it actually stopped; <code>stopped: 0</code> when nothing was running.</td></tr>
  </tbody>
</table>

<h2>Watchdog (systemd unit)</h2>
<table>
  <thead><tr><th>Method + path</th><th>Effect</th></tr></thead>
  <tbody>
    <tr><td><code>GET /api/watchdog/unit-status</code></td><td>Shells out to <code>systemctl --user is-active</code> + <code>is-enabled</code> for <code>orchestrator-watchdog.service</code>.</td></tr>
    <tr><td><code>POST /api/watchdog/start</code></td><td><code>systemctl --user start orchestrator-watchdog.service</code>.</td></tr>
    <tr><td><code>POST /api/watchdog/stop</code></td><td><code>systemctl --user stop orchestrator-watchdog.service</code>.</td></tr>
  </tbody>
</table>
"""

_REF_PLUGINS = r"""
<h1>Plugin reference</h1>
<p>The 22 plugins registered at startup, with their config schemas.</p>

<h2>supervisor</h2>
<h3><code>deterministic_python</code></h3>
<p>Pure-Python beacon classifier. Replaces the 144 Claude dispatches/day pattern with rule-based equivalents. No per-instance config fields.</p>

<h2>router</h2>
<h3><code>rule_based</code> — ships custom widget</h3>
<pre>{"$widget": "router_rule_based.widget.js",
 "rules": [{"match": {"type": "file_glob|file_regex|tag|any", "value": "..."},
            "target": "&lt;implementer_kind&gt;"}],
 "default_target": "&lt;implementer_kind&gt;"}</pre>

<h2>scanners</h2>
<h3><code>adversarial_two_pass</code></h3>
<pre>{"endpoint": "http://127.0.0.1:11440/v1/chat/completions",
 "model": "gemma-4-26b-a4b",
 "timeout_s": 120,
 "max_bytes": 12000}</pre>
<h3><code>clang_tidy</code> <small>(PO-15)</small></h3>
<pre>{"binary_path": "clang-tidy", "timeout_s": 60, "extra_args": []}</pre>
<h3><code>cppcheck</code> <small>(PO-15)</small></h3>
<pre>{"binary_path": "cppcheck", "timeout_s": 120,
 "enable": "warning,style,performance,portability"}</pre>
<h3><code>eslint</code> <small>(PO-16)</small></h3>
<pre>{"binary_path": "eslint", "timeout_s": 120, "extra_args": []}</pre>
<h3><code>vue_check</code> <small>(PO-16)</small></h3>
<pre>{"binary_path": "vue-tsc", "timeout_s": 180,
 "cwd": "tgd/frontend", "extra_args": ["--noEmit"]}</pre>
<h3><code>sqlfluff</code> <small>(PO-17)</small></h3>
<pre>{"binary_path": "sqlfluff", "timeout_s": 120,
 "dialect": "postgres", "extra_args": []}</pre>
<h3><code>migration_safety</code> <small>(PO-17) — zero external deps</small></h3>
<pre>{"extensions": [".py", ".sql"]}</pre>
<p>Flags: DROP TABLE, DROP COLUMN, TRUNCATE, RENAME TABLE/COLUMN, SET NOT NULL, ADD COLUMN NOT NULL without DEFAULT, CREATE INDEX without CONCURRENTLY.</p>
<h3><code>bandit_sast</code> <small>(PO-18)</small></h3>
<pre>{"binary_path": "bandit", "timeout_s": 120, "extra_args": []}</pre>
<h3><code>pip_audit_cves</code> <small>(PO-18)</small></h3>
<pre>{"binary_path": "pip-audit", "timeout_s": 180,
 "requirements_file": "", "extra_args": []}</pre>
<h3><code>semgrep</code> <small>(PO-18)</small></h3>
<pre>{"binary_path": "semgrep", "timeout_s": 300,
 "config": "auto", "extra_args": []}</pre>

<h2>reviewers</h2>
<h3><code>local_ai</code></h3>
<p>vLLM/Gemma reviewer. Returns <code>Verdict(accept|redo|blocked)</code>. Endpoint + model configurable.</p>
<h3><code>security_focused</code> <small>(PO-18)</small></h3>
<pre>{"endpoint": "https://api.openai.com/v1/chat/completions",
 "model": "gpt-4o",
 "api_key_env": "OPENAI_API_KEY",
 "timeout_s": 120,
 "system_prompt": "...security-emphasis...",
 "max_tokens": 2048}</pre>
<p>Response contract: JSON <code>{verdict, reason, redo_scope}</code>. Non-JSON or dispatch failure → blocked.</p>

<h2>implementers</h2>
<h3><code>claude_cli</code> — <strong>paid (Anthropic)</strong></h3>
<p>Wraps <code>claude --print --dangerously-skip-permissions</code>. Produces one commit per task.</p>
<h3><code>gemma_local</code></h3>
<p>Local vLLM/Gemma + Shape-A directions pipeline. Free. Default implementer in the <code>default</code> project.</p>
<h3><code>c_specialist</code> — <strong>paid (Cerebras by default)</strong> <small>(PO-15)</small></h3>
<pre>{"endpoint": "https://api.cerebras.ai/v1/chat/completions",
 "model": "qwen-3-235b",
 "api_key_env": "CEREBRAS_API_KEY",
 "timeout_s": 300,
 "system_prompt": "...C/C++ specialist...",
 "max_tokens": 4096}</pre>
<h3><code>vue_specialist</code> — <strong>paid (OpenAI by default)</strong> <small>(PO-16)</small></h3>
<pre>{"endpoint": "https://api.openai.com/v1/chat/completions",
 "model": "gpt-4o",
 "api_key_env": "OPENAI_API_KEY", ...}</pre>
<h3><code>sql_specialist</code> — <strong>paid (OpenAI by default)</strong> <small>(PO-17)</small></h3>
<pre>{"endpoint": "https://api.openai.com/v1/chat/completions",
 "model": "gpt-4o",
 "api_key_env": "OPENAI_API_KEY", ...}</pre>

<h2>budget enforcers</h2>
<h3><code>noop</code></h3>
<p>Always returns allow. <strong>Do not ship as the only enforcer</strong> — paid plugins escape capping.</p>
<h3><code>litellm</code></h3>
<pre>{"daily_usd_cap": 0.0, "mode": "hard|soft", "fallback_kind": ""}</pre>
<p>Reads spend from a LiteLLM proxy on localhost:4000. Soft mode suggests <code>fallback_kind</code> instead of denying.</p>
<h3><code>claude_counter</code></h3>
<pre>{"watched_kinds": ["claude_cli"], "max_dispatches_per_day": 0}</pre>
<p>Per-day dispatch counter. 0 = block any watched-kind invocation.</p>
"""

_REF_SHAPE_A = r"""
<h1>Shape-A directions file</h1>
<p>The format LLM implementers (gemma_local, c_specialist, vue_specialist, sql_specialist) must emit. The implementer writes the LLM response to <code>ai-queue/gemma_work/&lt;task_id&gt;.md</code> AS-IS, then parses it back from disk as the single source of truth. That disk file is the audit artifact — don't diverge in-memory parsing.</p>

<h2>Structure</h2>
<pre>---
task_id: some-task-2026-04-19
commit_subject: fix(scope): one-line summary
---

## Create: path/to/new_file.py

(full file contents — starts at col 0, ends at next heading or EOF)

## Replace: path/to/existing_file.py

(full replacement contents)

## Patch: path/to/other_file.py

```diff
@@ -12,3 +12,4 @@
 def foo():
-    return 1
+    return 2
+    # explanatory comment
```
</pre>

<h2>Front matter (YAML, required)</h2>
<table>
  <tbody>
    <tr><td><code>task_id</code></td><td>Required. Identifier — usually the task filename stem. Used in the commit trailer.</td></tr>
    <tr><td><code>commit_subject</code></td><td>Required. The git commit subject line the implementer will use.</td></tr>
  </tbody>
</table>

<h2>Sections</h2>
<ul>
  <li><code>## Create: &lt;relpath&gt;</code> — file MUST NOT exist. Writes contents verbatim.</li>
  <li><code>## Replace: &lt;relpath&gt;</code> — file MUST exist. Whole-file replacement.</li>
  <li><code>## Patch: &lt;relpath&gt;</code> — file MUST exist. Body is a unified diff in a fenced <code>diff</code> block, applied via <code>git apply --cached</code>-equivalent logic.</li>
</ul>

<h2>Execution</h2>
<ol>
  <li>Parse directions from disk.</li>
  <li>For each Change, call <code>_apply_change(change, repo_root)</code>. Collect touched Paths.</li>
  <li>On any <code>DirectionsApplyError</code>, <code>_rollback(touched, repo_root)</code> restores the working tree.</li>
  <li>On success, <code>git add &lt;explicit paths&gt;</code> + <code>git commit -m &lt;commit_subject&gt;</code>.</li>
</ol>

<h2>Rules</h2>
<ul>
  <li>Implementers MUST use explicit-staging — never <code>git add -A</code> or <code>.</code>.</li>
  <li>One task = one commit. Multi-commit runs are refused by the drift guard.</li>
  <li>If parsing fails, the implementer returns <code>ImplementerResult(success=False, error="parse error: ...")</code>. Nothing is staged.</li>
</ul>
"""

_REF_ENV = r"""
<h1>Environment, systemd, and files</h1>
<p>Grounded 2026-08-30 against <code>run_launcher.py</code>, <code>secrets_store.py</code>, <code>paths.py</code> and <code>deploy/systemd/</code>. Where this page and the code disagree, the code wins.</p>

<h2>Environment variables</h2>
<table>
  <thead><tr><th>Var</th><th>Default</th><th>Purpose</th></tr></thead>
  <tbody>
    <tr><td><code>ORCHESTRATOR_GRAPH_AUTOCOMMIT</code></td><td><code>1</code></td><td>Set to <code>0</code> to disable the git auto-commit on Save. Useful in a worktree where other state is dirty.</td></tr>
    <tr><td><code>ANTHROPIC_API_KEY</code></td><td>—</td><td><code>implementer.claude_cli</code>, when not using the <code>claude</code> CLI's own login.</td></tr>
    <tr><td><code>CEREBRAS_API_KEY</code></td><td>—</td><td><code>implementer.c_specialist</code> at its default endpoint.</td></tr>
    <tr><td><code>OPENAI_API_KEY</code></td><td>—</td><td><code>vue_specialist</code>, <code>sql_specialist</code>, <code>reviewer.security_focused</code> at their default endpoints.</td></tr>
    <tr><td><code>AI_PITLANE_CONFIG_DIR</code></td><td><code>~/.config/ai-pitlane</code></td><td>Where <code>secrets.env</code>, connections and repositories are kept. Checked before <code>XDG_CONFIG_HOME</code> on purpose: <code>gh</code> keeps its credentials under XDG, so relocating ours must not blind it.</td></tr>
    <tr><td><code>ORCHESTRATOR_WORKSPACE_ROOT</code></td><td>the checkout</td><td>Where <code>ai-queue/</code> lives.</td></tr>
    <tr><td><code>ORCHESTRATOR_STATE_ROOT</code></td><td><code>&lt;workspace&gt;/ai-queue/operations</code></td><td>Keep projects, runs, snapshots and templates somewhere else.</td></tr>
    <tr><td><code>ORCHESTRATOR_TRIGGER_EVENT</code> / <code>_PATH</code> / <code>_METADATA</code></td><td>—</td><td>Set <em>on the run process</em> by the launcher: which trigger fired, the path that fired it, and JSON metadata (<code>task_md</code>, <code>repo_path</code>). You set these yourself only when running <code>graph_runtime_cli</code> by hand.</td></tr>
    <tr><td><code>XDG_RUNTIME_DIR</code></td><td><code>/run/user/&lt;uid&gt;</code></td><td>Only the legacy watchdog's control socket lives there. Launch does not use it.</td></tr>
  </tbody>
</table>

<h2>Paths in a graph</h2>
<p>A config value or project default that starts with <code>~/</code> is expanded to your home directory when the graph loads, on every string leaf — the same rule for <code>repo_path</code>, <code>work_orders_dir</code>, a scanner's <code>scan_path</code> or a trigger's <code>path</code>. Use it instead of <code>/home/&lt;you&gt;/…</code>: a graph is committed to git, and an absolute path there publishes your username with the project. Code inside a <code>python_script</code> node is not a config leaf; write <code>os.path.expanduser("~/…")</code> there.</p>

<h2>How a key reaches a run</h2>
<ul>
  <li><strong>Set on <a href="/connections">/connections</a></strong> → written to <code>secrets.env</code>, mode 600 in a 700 directory, outside the repo. The dashboard loads it at start, and <strong>every run process loads it again at its own start</strong> (<code>graph_runtime_cli</code>), because a transient <code>systemd-run --user</code> unit gets the systemd user manager's environment, not the dashboard's. Verified 2026-08-30: <code>FOO=1 systemd-run --user --pipe env</code> prints no <code>FOO</code>.</li>
  <li><strong>A shell <code>export</code></strong> reaches the dashboard and the process-group fallback, but not a systemd-launched run — unless you <code>systemctl --user import-environment NAME</code> first. Prefer the panel.</li>
  <li>A variable that is already set is never overridden by the store, so an export still wins when both exist.</li>
  <li>No value ever comes back out: the panel reports <em>set</em> and a length, nothing more.</li>
</ul>

<h2>systemd</h2>
<p>Three different things, and <strong>none of them is installed by default</strong>.</p>
<table>
  <thead><tr><th>Unit</th><th>What it is</th><th>Commands</th></tr></thead>
  <tbody>
    <tr><td><code>pitlane-run-&lt;project&gt;-&lt;timestamp&gt;.service</code></td><td>A <em>transient</em> unit created for each ▶ Launch by <code>systemd-run --user --collect</code>. Nothing to install; it exists while the run does. Abort is <code>systemctl --user stop</code> on it, which kills the whole cgroup. Without a systemd user session the launcher falls back to a process group and reports <code>supervisor: process-group</code>.</td><td><pre>systemctl --user list-units 'pitlane-run-*'
journalctl --user -u 'pitlane-run-*' -f
systemctl --user stop pitlane-run-&lt;name&gt;</pre></td></tr>
    <tr><td><code>ai-pitlane-drain.timer</code><br><code>ai-pitlane-poll-issues.timer</code></td><td>Rendered in <code>deploy/systemd/</code>, <strong>not installed on any machine</strong>. The drain timer passes <code>--require-opt-in</code>, so it only runs a graph that declares a <code>reconcile</code> trigger — and no shipped graph does. Installing one makes a computer start paid work unasked; that is a decision (<code>plans/0002</code>), not a build step. Steps are in <code>deploy/systemd/README.md</code>.</td><td><pre>python3 -m orchestrator.drain --dry-run --json
python3 -m orchestrator.poll_issues --dry-run --json
systemctl --user list-timers 'ai-pitlane-*'</pre></td></tr>
    <tr><td><code>orchestrator-watchdog.service</code></td><td>The legacy daemon, shipped in <code>infra/systemd/user/</code> and <strong>being retired</strong> (<code>plans/0002</code>, <code>0003</code>). The runbar's ⚡/⏼ buttons and <code>/api/watchdog/*</code> drive it. Not installed, and not needed to launch, abort or watch a run.</td><td><pre>systemctl --user status orchestrator-watchdog</pre></td></tr>
  </tbody>
</table>

<h2>File layout</h2>
<pre>orchestrator/
├── graph_schema.py          # ProjectGraph · Node · Edge · validate_graph()
├── graph_dashboard.py       # the stdlib HTTP server (port 9191)
├── run_launcher.py          # launch / abort / status — transient units, no daemon
├── drain.py                 # run one eligible slice and exit
├── poll_issues.py           # GitHub issues → work-orders and exit
├── secrets_store.py         # ~/.config/ai-pitlane/secrets.env
├── mcp_server.py            # the MCP server
├── agents/
│   ├── __init__.py          # _REGISTRY, @register, resolve
│   ├── protocols.py         # the role ABCs
│   └── plugins/             # one file per plugin, registering on import
├── dashboard_api/           # one module per HTTP surface; templates/ holds the UI
├── modes/
│   ├── graph_runtime.py     # topological walk, gating, budgets
│   ├── graph_runtime_cli.py # what a run unit actually executes
│   ├── coordinator.py       # the lock drain takes
│   └── project_registry.py  # load / save project graphs
└── watchdog/                # the daemon being retired

ai-queue/
├── operations/
│   ├── projects/            # &lt;name&gt;.graph.json per project
│   ├── mode_runs/           # &lt;run_id&gt;/state.json per run — never edit
│   ├── graph_snapshots/     # checkpoints
│   └── graph_templates/     # saved templates
└── work-orders/             # this repo's own queue, and TEMPLATE.md

deploy/systemd/              # drain + poll-issues timers — rendered, not installed
infra/systemd/user/          # the legacy watchdog unit — not installed
plans/design/                # architecture drawings, rendered at /design</pre>
"""

_RUN_WATCHDOG = r"""
<h1>Runbook: watchdog won't start</h1>
<div class="note">This runbook is about the <strong>legacy</strong> <code>orchestrator-watchdog</code> daemon, which is being retired (<code>plans/0002</code>, <code>0003</code>). Launch, Abort and the runbar no longer depend on it — if <kbd>▶ Launch</kbd> is what fails, see <a href="/help/runbooks/launch-503">Runbook: Launch fails</a> instead. What follows applies only if you are deliberately running the old daemon.</div>
<p>Symptom: clicking <kbd>⚡ Start watchdog</kbd> returns an error, or <code>systemctl --user is-active orchestrator-watchdog</code> is not <code>active</code>.</p>

<h2>1. Check systemd's opinion</h2>
<pre>systemctl --user status orchestrator-watchdog --no-pager
journalctl --user -u orchestrator-watchdog -n 40 --no-pager</pre>
<p>Expected for a healthy unit: <code>Active: active (running)</code>. If you see <code>Active: inactive (dead)</code> with a trailing error, read the journal.</p>

<h2>2. Unit file missing</h2>
<p>Error: <code>Unit orchestrator-watchdog.service could not be found.</code></p>
<p>The unit file ships in the repo but hasn't been installed into your user session. From the repo root:</p>
<pre>systemctl --user link "$PWD/infra/systemd/user/orchestrator-watchdog.service"
systemctl --user daemon-reload</pre>

<h2>3. Python import error</h2>
<p>Journal shows <code>ModuleNotFoundError</code> or <code>ImportError</code> in <code>__main__.py</code>:</p>
<ul>
  <li>The unit's <code>ExecStart</code> hard-codes the path to <code>.venv/bin/python</code>. If that venv doesn't exist (e.g., you're running from a worker worktree whose venv is a symlink), the unit fails.</li>
  <li>Fix: make sure <code>.venv</code> resolves at the path the unit expects, or edit the unit's <code>WorkingDirectory</code>/<code>ExecStart</code>.</li>
</ul>

<h2>4. Socket already in use</h2>
<p>Journal: <code>OSError: [Errno 98] Address already in use</code> or <code>bind failed</code>.</p>
<p>Another watchdog process is (or was) holding the socket. Check for orphans:</p>
<pre>ps aux | grep orchestrator.watchdog | grep -v grep
ls -la /run/user/$(id -u)/orchestrator.sock</pre>
<p>If a process exists but systemctl says <code>inactive</code>, kill it (<code>kill -TERM &lt;pid&gt;</code>), delete the socket file, restart.</p>

<h2>5. Dashboard reports start OK but status still 503</h2>
<p>The watchdog started, then crashed. <code>/api/watchdog/start</code> returned 200 because systemctl fired-and-forgot; the socket never opened. Check the journal — the first-run exception is there. Common: missing dependency the unit's venv doesn't have.</p>

<h2>6. Permission denied on the socket</h2>
<p>The socket lives at <code>/run/user/&lt;uid&gt;/</code>, owned by the user. If you're running systemctl as a different user than the dashboard — don't. Both must be the same user.</p>
"""

_RUN_LAUNCH_503 = r"""
<h1>Runbook: Launch fails</h1>
<p>Symptom: clicking <kbd>▶ Launch</kbd> shows a red error, or <code>POST /api/graph/launch</code> returns <code>400</code>.</p>
<div class="note">This page used to be "Launch returns 503 — watchdog not running". That case no longer exists: since <code>plans/0003</code> a run is started in its own transient systemd unit and there is no daemon left to be not-running. Failures now name what actually failed, so start by reading the error.</div>

<h2>1. Read the error</h2>
<table>
  <thead><tr><th>Error</th><th>Meaning</th><th>Fix</th></tr></thead>
  <tbody>
    <tr><td><code>no project is active</code></td><td>Nothing is selected in the project dropdown and <code>active_project.txt</code> is empty.</td><td>Pick a project; the dropdown writes the pointer.</td></tr>
    <tr><td><code>load '&lt;p&gt;': no graph at …</code></td><td>The active project has no file under <code>ai-queue/operations/projects/</code>.</td><td>It was deleted or renamed on disk. Pick another project or restore the file.</td></tr>
    <tr><td><code>load '&lt;p&gt;': &lt;validation message&gt;</code></td><td><code>validate_graph()</code> rejected the graph before anything ran.</td><td>See <a href="/help/runbooks/save-validation">Runbook: Save validation errors</a> — the messages are the same.</td></tr>
    <tr><td><code>systemd-run failed: …</code></td><td>There is a systemd user session, but the transient unit could not be created.</td><td>Read the text after the colon; then <code>systemctl --user status</code> and <code>journalctl --user -n 50</code>.</td></tr>
    <tr><td><code>could not start the run: …</code></td><td>No systemd user session, and the process-group fallback could not start Python either.</td><td>Usually the interpreter path. The launcher uses the same <code>sys.executable</code> the dashboard runs under.</td></tr>
  </tbody>
</table>

<h2>2. Is there a systemd user session?</h2>
<pre>systemctl --user is-system-running</pre>
<p><code>running</code>, <code>degraded</code>, <code>starting</code> or <code>maintenance</code> all count. <code>offline</code> or <em>Failed to connect to bus</em> mean there is none — typically a machine you SSH into without lingering enabled, or a container. Launch still works, through a plain process group, and says so: the response carries <code>supervisor: process-group</code>, and Abort is reported as <code>best_effort</code> because a double-forked child can escape a process group. To get real units: <code>loginctl enable-linger $USER</code>, or log in at the console.</p>

<h2>3. Launch returned 200 but nothing moves</h2>
<ul>
  <li>Find the unit and read its output:
    <pre>systemctl --user list-units 'pitlane-run-*'
journalctl --user -u 'pitlane-run-*' -n 50</pre>
    The run prints <code>run_id=… status=…</code> when it finishes; before that, the journal shows which node it is in.</li>
  <li>The node may be waiting on an external call — an LLM timeout, a git lock, a vendor CLI asking a question nobody can answer. The halt detector should catch it; if not, <kbd>■ Abort</kbd> kills the whole cgroup.</li>
  <li><code>/api/graph/watchdog-status</code> shows <code>coordinator_held_by</code>. That lock is taken by <code>drain</code> and the legacy watchdog, <strong>not</strong> by a dashboard launch — so a held lock means a <code>drain</code> is mid-run, and a second ▶ Launch does not queue behind it, it runs alongside. <code>active_runs</code> tells you how many are live.</li>
</ul>

<h2>4. The run died and still says <code>running</code></h2>
<p>There is no crash recovery: a run whose process is gone stays <code>status: running</code> on disk and its work-order stays <code>in_progress</code>. <code>/api/graph/watchdog-status</code> lists it under <code>stranded_runs</code> rather than counting it as active. Mark it failed with</p>
<pre>python3 -m orchestrator.drain --reap</pre>
<p>which requeues nothing — putting a <em>crashed</em> work-order back to <code>pending</code> is a human's call, because re-running it re-spends whatever the first attempt cost and nothing new is known.</p>
<p>A reviewer's <code>redo</code> is the other case: it carries new information. Since 2026-09-01 the <code>primitive.work_order_redo</code> node re-queues the order <strong>once</strong> (<code>max_redos</code>, default 1) with the reason and <code>redo_scope</code> at the top of the body under <code>## Reviewer feedback</code>, bumps <code>redo_count</code> in the frontmatter, and at a bound — a second redo, the same reason twice, or <code>max_redo_spend_usd</code> — sets <code>status: blocked</code> and names the bound in the audit line. <code>blocked</code> verdicts never re-queue. A re-queued order still waits for <code>drain</code> or Launch.</p>
"""

_RUN_SAVE_VALIDATION = r"""
<h1>Runbook: Save returned a validation error</h1>
<p>Symptom: red badge <code>validation failed: &lt;message&gt;</code> after clicking <kbd>Save</kbd>. The file on disk is unchanged.</p>

<h2>Common rejection messages</h2>

<h3><code>graph must have at least one node</code></h3>
<p>You deleted the last node. Every project graph requires ≥1 node + ≥1 trigger. Drag a kind from the palette and Save again.</p>

<h3><code>graph must have at least one trigger</code></h3>
<p>The graph JSON lost its <code>triggers</code> array somewhere. <code>create_project</code> seeds <code>[{"event": "manual"}]</code>; click empty canvas space and restore it in the project settings <code>triggers</code> JSON editor.</p>

<h3><code>duplicate node id &lt;id&gt;</code></h3>
<p>Two nodes claim the same <code>id</code>. The palette auto-generates suffixes to avoid this, but an edit race can produce it. Rename one via its id in the node inspector.</p>

<h3><code>node &lt;id&gt;: kind '&lt;k&gt;' not registered for role '&lt;r&gt;'</code></h3>
<p>The plugin isn't registered in the running process. Common causes:</p>
<ul>
  <li>The plugin file raised an exception at import. Use <kbd>Validate</kbd> / <kbd>Smoke Test</kbd> in the Plugin Editor.</li>
  <li>The dashboard still has an old registry. Click <kbd>Reload Registries</kbd> in the Plugin Editor (it re-imports the plugin pack in-process), or restart the dashboard if reload fails.</li>
  <li>The plugin was archived/deleted but a graph still references it. Pick a registered kind from the node inspector.</li>
</ul>

<h3><code>edge references unknown node id '&lt;id&gt;'</code></h3>
<p>A layout save included an edge whose <code>source</code> or <code>target</code> doesn't match any node id. Usually: you dragged an edge to a node that got deleted before Save fired. Reload the graph and re-draw.</p>

<h3><code>config must be an object</code> / <code>metadata must be an object</code></h3>
<p>The auto-form's JSON textarea fallback has invalid JSON in it. Fix the textarea content — valid JSON only.</p>

<h2>When the UI shows nothing but you know Save ran</h2>
<p>Check the dashboard process stderr or <code>journalctl --user</code> (if running from systemd). The handler logs every 500 with the full traceback. If saving hits a validator exception your UI doesn't know about, that's a bug to report — please include the node JSON and the traceback.</p>
"""


# Slug → (title, category, body_html)
# ── generated reference ──────────────────────────────────────────────
#
# Everything below is built from the live registry. Nothing here restates a
# fact that already exists in a config_schema, because a restated fact is a
# fact with two versions of the truth.


_ROLE_BLURB = {
    "supervisor":      "Classifies loop health before anything is dispatched.",
    "router":          "Chooses which downstream lane fires, by emitting a "
                       "string that edges match with <code>when_target</code>.",
    "scanner":         "Reads the target and reports findings. Never writes.",
    "reviewer":        "Judges work already done and returns a verdict.",
    "implementer":     "Does the work. The only role that changes files.",
    "halt_detector":   "Turns a failure into a label a human can act on.",
    "budget_enforcer": "Decides whether a run may spend before it spends.",
    "primitive":       "Plumbing: picking, routing, shaping, and the blank "
                       "node you write Python in.",
}

_ROLE_ORDER = (
    "implementer", "scanner", "reviewer", "primitive", "router",
    "supervisor", "halt_detector", "budget_enforcer",
)


def _esc(value) -> str:
    return html.escape(str(value), quote=False)


def _schema_of(plugin, method: str) -> dict:
    """A plugin's schema, enriched exactly as the node editor enriches it.

    ``enrich_config_schema`` is what fills in shared vocabulary from the
    glossary and marks infrastructure keys ``x-infra``. The editor applies it;
    so must this page, or the docs describe a field differently from the form
    the reader is looking at.
    """
    getter = getattr(plugin, method, None)
    if not callable(getter):
        return {}
    try:
        schema = getter() or {}
    except Exception:  # noqa: BLE001 - one bad plugin must not blank the page
        return {}
    if method != "config_schema":
        return schema
    try:
        from orchestrator.agents.schema_glossary import enrich_config_schema

        return enrich_config_schema(schema) or schema
    except Exception:  # noqa: BLE001
        return schema


def _config_rows(schema: dict) -> str:
    """One table row per config key, with everything the schema declares."""
    props = (schema or {}).get("properties") or {}
    if not props:
        return "<p><small>No configurable fields.</small></p>"
    required = set((schema or {}).get("required") or [])
    rows = []
    for name, spec in sorted(props.items()):
        if not isinstance(spec, dict):
            continue
        bits = [f"<code>{_esc(name)}</code>"]
        if name in required:
            bits.append('<span class="pill">required</span>')
        if spec.get("x-infra"):
            bits.append('<span class="pill">plumbing</span>')
        kind = _esc(spec.get("type", "any"))
        notes = []
        if "default" in spec:
            # Some defaults are whole system prompts — one of them is 3,000
            # characters and buried every other field on the page. The value
            # belongs in the node editor, where you can read and change it;
            # here it only has to be recognisable.
            shown = str(spec["default"])
            if len(shown) > 180:
                shown = shown[:180].rstrip() + f"… ({len(str(spec['default'])):,} chars)"
            notes.append(f"default <code>{_esc(shown)}</code>")
        if spec.get("enum"):
            choices = " | ".join(f"<code>{_esc(v)}</code>" for v in spec["enum"])
            notes.append(f"one of {choices}")
        if spec.get("x-presets"):
            labels = ", ".join(_esc(e.get("label", "")) for e in spec["x-presets"]
                               if isinstance(e, dict))
            notes.append(f"presets: {labels}")
        desc = _esc(spec.get("description", "")) or "<small>undescribed</small>"
        if notes:
            desc += '<br><small>' + " · ".join(notes) + "</small>"
        rows.append(f"<tr><td>{' '.join(bits)}</td><td><code>{kind}</code></td>"
                    f"<td>{desc}</td></tr>")
    return ("<table><tr><th>key</th><th>type</th><th>meaning</th></tr>"
            + "".join(rows) + "</table>")


def _output_line(schema: dict) -> str:
    props = (schema or {}).get("properties") or {}
    if not props:
        return ""
    keys = ", ".join(f"<code>{_esc(k)}</code>" for k in sorted(props))
    return (f"<p><small><strong>Emits</strong> {keys} — a downstream node can "
            f"read these by <code>${{token}}</code> or as inputs.</small></p>")


def _generated_plugin_reference() -> str:
    """The whole registry, described by itself."""
    from orchestrator.agents import _builtin_registry  # noqa: F401
    from orchestrator.agents import _REGISTRY

    by_role: dict[str, list[str]] = {}
    for role, kind in _REGISTRY:
        by_role.setdefault(role, []).append(kind)

    total = len(_REGISTRY)
    out = [
        "<h1>Plugin reference</h1>",
        f"<p>All <strong>{total}</strong> plugins registered right now, in "
        "{} roles, described by their own config schemas.</p>".format(len(by_role)),
        '<div class="tip">This page is generated from the registry every time '
        "you load it, so it cannot be out of date. If a field here is "
        "undescribed, the fix is in that plugin\'s <code>config_schema()</code>, "
        "not in this page.</div>",
        "<p>Fields marked <span class=\"pill\">plumbing</span> are "
        "infrastructure — endpoints, binaries, timeouts. The unmarked ones are "
        "about the job you are asking the node to do.</p>",
    ]

    ordered = [r for r in _ROLE_ORDER if r in by_role]
    ordered += [r for r in sorted(by_role) if r not in _ROLE_ORDER]

    out.append("<h2>Contents</h2><ul>")
    for role in ordered:
        out.append(f'<li><a href="#{_esc(role)}">{_esc(role)}</a> '
                   f"— {len(by_role[role])} kinds</li>")
    out.append("</ul>")

    for role in ordered:
        out.append(f'<h2 id="{_esc(role)}">{_esc(role)} '
                   f"<small>({len(by_role[role])})</small></h2>")
        blurb = _ROLE_BLURB.get(role)
        if blurb:
            out.append(f"<p>{blurb}</p>")
        for kind in sorted(by_role[role]):
            plugin = _REGISTRY[(role, kind)]
            out.append(f"<h3><code>{_esc(kind)}</code></h3>")
            doc = (getattr(plugin, "__doc__", "") or "").strip()
            if doc:
                summary = doc.split("\n\n")[0].replace("\n", " ").strip()
                out.append(f"<p>{_esc(summary)}</p>")
            out.append(_config_rows(_schema_of(plugin, "config_schema")))
            out.append(_output_line(_schema_of(plugin, "output_schema")))
    return "".join(out)


def _generated_halt_reference() -> str:
    """The classifier's rule table, rendered from the tuple itself."""
    from orchestrator.agents.plugins.halt_classifier import _RULES

    rows = []
    for category, keywords, severity, retryable in _RULES:
        shown = ", ".join(f"<code>{_esc(k)}</code>" for k in keywords[:6])
        if len(keywords) > 6:
            shown += f" <small>(+{len(keywords) - 6} more)</small>"
        rows.append(
            f"<tr><td><code>{_esc(category)}</code></td>"
            f"<td>{_esc(severity)}</td>"
            f"<td>{'yes' if retryable else 'no'}</td>"
            f"<td>{shown}</td></tr>"
        )
    return f"""
<h1>Halt categories</h1>
<p>When a node fails, <code>halt_detector.classifier</code> turns the failure
text into a label: a category, a severity, and whether retrying could
plausibly help. That is the difference between a run that stopped and a run
that told you why.</p>

<div class="tip">Generated from the rule table in
<code>halt_classifier.py</code>, so it matches what actually runs.</div>

<h2>The table</h2>
<table>
  <tr><th>category</th><th>severity</th><th>retryable</th><th>matches text containing</th></tr>
  {''.join(rows)}
</table>

<h2>unknown is not a category, it is an admission</h2>
<p>Anything that matches nothing is <code>unknown</code>, severity
<code>medium</code>, and <strong>never retryable</strong>. That is deliberate:
the classifier does not guess. A wrong label sends you to the wrong runbook,
which is worse than no label, and auto-retrying an unrecognised failure is how
a loop burns quota on something that was never going to work.</p>

<p>If you see <code>unknown</code> often for the same real cause, add
keywords to the rule table rather than widening an existing category.</p>

<h2>Where the failure text comes from</h2>
<p>The classifier prefers <code>state.node_failures</code> — what the node
that actually failed said about itself — over the beacon, which describes the
loop <em>between</em> runs. A classifier reading only the beacon labels the
symptom instead of the cause.</p>
"""


# ── concepts ─────────────────────────────────────────────────────────
#
# What a config schema cannot tell you: why a thing exists, which of two
# options to pick, and what it looks like when it goes wrong.


_CON_GRAPH = r"""
<h1>Graphs, nodes and edges</h1>

<p>A project is a <strong>graph</strong>: nodes that do things, edges that say
what feeds what. Running the project walks the graph once.</p>

<h2>A node is three fields</h2>
<pre>{"id": "impl", "role": "implementer", "kind": "claude_cli", "config": {...}}</pre>
<p><code>role</code> is <em>what job this is</em> — implementer, scanner,
reviewer. <code>kind</code> is <em>who does it</em> — <code>claude_cli</code>,
<code>codex_cli</code>, <code>gemma_local</code>. Edges reference node
<strong>ids</strong> and nothing else, which is the whole reason swapping a
vendor is a one-field change: point <code>kind</code> somewhere else and every
edge still lands.</p>

<div class="tip">This is the point of the tool. One typed role, many backends
behind it. See <a href="/help/concepts/vendors">Vendors</a>.</div>

<h2>Roles</h2>
<table>
  <tr><th>role</th><th>does</th><th>writes files?</th></tr>
  <tr><td><code>supervisor</code></td><td>Classifies loop health before anything is dispatched.</td><td>no</td></tr>
  <tr><td><code>primitive</code></td><td>Plumbing — picking work, routing, shaping data, running your own Python.</td><td>only if you write code that does</td></tr>
  <tr><td><code>scanner</code></td><td>Reads the target, reports findings.</td><td>no</td></tr>
  <tr><td><code>implementer</code></td><td>Does the work.</td><td><strong>yes</strong> — the only role that changes your files</td></tr>
  <tr><td><code>reviewer</code></td><td>Judges work already done, returns a verdict.</td><td>no</td></tr>
  <tr><td><code>router</code></td><td>Emits a string; edges match it with <code>when_target</code>.</td><td>no</td></tr>
  <tr><td><code>halt_detector</code></td><td>Turns a failure into a label. See <a href="/help/reference/halt">Halt categories</a>.</td><td>no</td></tr>
  <tr><td><code>budget_enforcer</code></td><td>Decides whether a run may spend, before it spends.</td><td>no</td></tr>
</table>

<h2>Execution order</h2>
<p>The runtime walks the graph in <strong>topological order, strictly one node
at a time</strong>. There is no parallelism: if two nodes could run at once,
one still goes first. That is a deliberate simplification — a run you can read
top to bottom in <code>state.json</code> is worth more than a fast one.</p>

<p>A node sees only its <strong>direct</strong> upstream neighbours. Resolution
does not walk further back, which is why an edge that looks redundant on the
canvas often is not: it is how a value reaches two hops away.</p>

<h2>Edges that only sometimes fire</h2>
<p>An edge with <code>when_target</code> set fires only when the upstream
router emitted exactly that string. That is how one graph holds three vendor
lanes and picks one per work-order, instead of you editing the graph.</p>

<p><code>required: true</code> means the downstream node will not run if this
edge's source failed or was skipped. Leave it false for a node that should
still run and report, like a halt detector.</p>

<h2>The graph check</h2>
<p>The card on the project panel validates as you edit — unregistered kinds,
missing required config, disconnected nodes, edges pointing at ids that do not
exist. <strong>Click an issue and it takes you to the node</strong>, selects
it, and flashes it. Issues about the graph as a whole are not clickable
because there is nowhere to go.</p>

<div class="note">"Disconnected node" is a warning, not an error. A node you
have just dragged in and not yet wired is normal — the graph simply will not
run it.</div>
"""


_CON_CONFIG = r"""
<h1>Config, defaults and tokens</h1>

<p>Three things fill in a node's config, in this order. First match wins.</p>

<table>
  <tr><th>#</th><th>source</th><th>use it for</th></tr>
  <tr><td>1</td><td>the node's own <code>config</code></td><td>this node, specifically</td></tr>
  <tr><td>2</td><td><code>project.defaults</code></td><td>a value the whole project shares</td></tr>
  <tr><td>3</td><td>the plugin's schema <code>default</code></td><td>whatever the plugin author thought sensible</td></tr>
</table>

<h2>project.defaults, and the one rule about it</h2>
<p>A default is applied to a node <strong>only if that plugin accepts the
key</strong>. Setting <code>timeout_s</code> once at project level reaches
every node that has a <code>timeout_s</code>, and is silently ignored by nodes
that do not — no error, no surprise field.</p>

<p>This is why a node's <code>config</code> block can be empty and the node
still runs. The graph check knows about defaults too, so an inherited value is
not reported as missing.</p>

<div class="tip"><code>repo_path</code> is a special case: it answers "which
repository does this project act on", which is a property of the run rather
than of any one node, so it reaches <em>every</em> node whether or not the
node's schema lists it. See <a href="/help/concepts/target-repo">Target
repo</a>.</div>

<h2>Two kinds of token, resolved at two different times</h2>
<p>A config value can contain <code>${...}</code> placeholders. There are two
families and they are filled in at different moments:</p>

<table>
  <tr><th>token</th><th>filled in</th><th>from</th></tr>
  <tr><td><code>${workspace}</code></td><td>when the graph loads</td><td>the orchestrator's own directory</td></tr>
  <tr><td><code>${slice_id}</code>, <code>${task_md_path}</code>, <code>${repo_path}</code></td><td>when the node executes</td><td>the output of a node wired directly into it</td></tr>
</table>

<p>Keeping them apart is what lets both work at once. Each pass leaves tokens
it does not recognise <strong>completely untouched</strong>, so the path pass
does not eat a dataflow token before the data exists.</p>

<h2>An unknown token is left alone on purpose</h2>
<p>Type <code>${slice_di}</code> and you do not get an empty string — you get
the literal text <code>${slice_di}</code>, which fails loudly somewhere you can
see it. An empty string would have quietly done the wrong thing.</p>

<p>The graph check catches the commoner version of this mistake: a node
referencing a token that <em>nothing wired into it emits</em>. The plugin
reference lists what each kind emits.</p>
"""


_CON_TARGET_REPO = r"""
<h1>Target repo — where a node does its work</h1>

<p>By default an implementer works in the orchestrator's own directory. Set
<code>repo_path</code> and it works somewhere else instead.</p>

<div class="tip"><strong>Use this.</strong> A run that goes wrong should not
commit into the engine that is running it. Point graphs at a repo you can
<code>git reset --hard</code> without regret.</div>

<h2>Setting it</h2>
<table>
  <tr><th>where</th><th>scope</th><th>wins?</th></tr>
  <tr><td><code>project.defaults.repo_path</code></td><td>every run of this project</td><td>the baseline</td></tr>
  <tr><td>the launch panel's <em>Target repo</em> field</td><td>this run only</td><td><strong>overrides the default</strong></td></tr>
</table>

<p>Either way it arrives at every node. An absolute path is required —
relative to what, exactly, is the very question being answered.</p>

<h2>What each node does with it</h2>
<table>
  <tr><th>node</th><th>needs</th><th>if absent</th></tr>
  <tr><td><code>claude_cli</code>, <code>codex_cli</code>, <code>gemma_local</code></td><td>a <strong>git working tree</strong> — they commit</td><td>falls back to the orchestrator's repo</td></tr>
  <tr><td><code>gemma_staging</code>, the staged specialists</td><td>any directory — they stage, never commit</td><td><strong>refuses to run</strong>; a staging root has to be told where it is</td></tr>
  <tr><td>scanners</td><td>a directory to read</td><td>scans the orchestrator's repo</td></tr>
</table>

<p>A committing node checks for <code>.git</code> <em>before</em> launching the
agent, so a misconfigured graph costs you nothing rather than doing real work
in the wrong place.</p>

<h2>The failure this prevents</h2>
<p>If a node cannot see <code>repo_path</code>, it watches the wrong
repository's HEAD. The agent does the work correctly, the node sees no new
commit where it was looking, and the run is marked <strong>failed</strong> —
with the work sitting there, done. If you see
<a href="/help/runbooks/no-commits">"no new commits after dispatch"</a> while
the target repo clearly has a new commit, that is this.</p>
"""


_CON_SESSIONS = r"""
<h1>Node sessions — memory, and what it costs</h1>

<p>Two settings on every agent node, and a card that shows what happened.</p>

<h2>session_mode</h2>
<table>
  <tr><th>value</th><th>behaviour</th><th>good for</th></tr>
  <tr><td><code>stateless</code> <span class="pill">default</span></td><td>A fresh conversation every run. No memory.</td><td>unrelated one-shot tasks — most nodes</td></tr>
  <tr><td><code>continue</code></td><td>The node resumes <em>its own</em> conversation, so it remembers what it did last time.</td><td>a node that works the same area repeatedly</td></tr>
</table>

<p>The trade cuts both ways, which is why this is per-node and off by default.
Continuity helps a node that keeps returning to the same code. It actively
hurts a node running unrelated tasks: context grows every run until it crowds
out the actual job, and a conversation that goes wrong <em>stays</em> wrong.</p>

<p><code>reset_session</code> is the way out. Tick it, run once, untick it —
the stored conversation is discarded and the node starts clean.</p>

<h2>Sessions are per node, not per project</h2>
<p>Two nodes in the same graph keep two separate conversations. Two graphs that
both happen to have a node called <code>impl</code> do not share one, because
the stored session is keyed by project <em>and</em> node id.</p>

<h2>The Session card</h2>
<p>Select a node that has run and you get: which model actually answered, how
full its context window was, whether this run resumed or started fresh, the
running cost, and the turn count. The context bar goes amber past 60% and red
past 85%.</p>

<div class="note">A stateless node still reports its usage. Turning memory off
does not turn the meter off — they are separate choices.</div>

<h2>What each vendor will tell you</h2>
<table>
  <tr><th></th><th>Claude Code</th><th>Codex</th></tr>
  <tr><td>resumes its own conversation</td><td>yes</td><td>yes</td></tr>
  <tr><td>reports the model</td><td>yes</td><td><strong>no</strong> — shows what you asked for, or nothing</td></tr>
  <tr><td>reports context fullness</td><td>yes</td><td><strong>no</strong></td></tr>
  <tr><td>reports cost</td><td>yes</td><td><strong>no</strong></td></tr>
</table>

<p>Codex's token totals are cumulative rather than a snapshot of the window, so
a Codex node shows tokens consumed and says plainly that fullness is
unavailable. It does not draw a percentage it cannot know — a made-up bar
reading "plenty of room" while a node is full is worse than an honest
blank.</p>

<h2>If a stored conversation disappears</h2>
<p>Both vendors delete old conversations eventually while the stored id
outlives them. Rather than failing every run until someone notices, the node
drops the dead id, starts a fresh conversation, and says so — the Session card
shows <em>"The stored conversation was gone; this run started a new one."</em></p>
"""


_CON_INSTRUCTIONS = r"""
<h1>Standing instructions — a node's own rules</h1>

<p><code>prompt_template</code> is the <em>task</em>: one turn, gone afterwards.
<code>instructions</code> is different — how this node works, what it may
touch, what "done" means in its corner of the repo. Rules that should apply to
every run.</p>

<h2>Two ways to set them</h2>
<table>
  <tr><th>field</th><th>use</th></tr>
  <tr><td><code>instructions</code></td><td>A few lines, typed straight in.</td></tr>
  <tr><td><code>instructions_file</code></td><td>A path <strong>relative to the target repo</strong>, so the rules live with the code and get reviewed with it.</td></tr>
</table>

<p>Set both and you get both. An unreadable file does not fail the run — the
inline value still applies, and the problem is logged. Missing guidance should
not break work that would otherwise succeed.</p>

<h2>How each vendor receives them</h2>
<table>
  <tr><th>vendor</th><th>mechanism</th><th>consequence</th></tr>
  <tr><td>Claude Code</td><td><code>--append-system-prompt</code></td><td>Layers <em>on top of</em> any CLAUDE.md it already loads, so node rules add to project rules rather than replacing them.</td></tr>
  <tr><td>Codex</td><td>prepended to the prompt under <code># Standing instructions</code>, with the task under <code># Task</code></td><td>Codex has no system-prompt flag, so the rules travel in the prompt. Keep them short.</td></tr>
</table>

<h2>Same plugin, different node, different rules</h2>
<p>That is the point. Two <code>claude_cli</code> nodes in one graph can be a
cautious migrations node and a free-handed tests node, without either knowing
the other exists.</p>

<div class="note">The <em>bare</em> <code>cli_cmd</code> preset skips
CLAUDE.md, hooks and MCP. Standing instructions still arrive — but a node's
rules that <em>relied</em> on the project's CLAUDE.md will not.</div>
"""


_CON_VENDORS = r"""
<h1>Vendors — one role, several backends</h1>

<p>The <code>implementer</code> role has many kinds behind it. Swapping one for
another is a single field on a node; no edge changes.</p>

<p>They are not interchangeable in one respect, and it is the one that
matters.</p>

<h2>The commit contract</h2>
<table>
  <tr><th>kind</th><th>commits its own work?</th><th>so the node…</th></tr>
  <tr><td><code>claude_cli</code></td><td><strong>yes</strong></td><td>treats "a new commit appeared" as success, and reports failure when none did.</td></tr>
  <tr><td><code>codex_cli</code></td><td><strong>no</strong> — it edits and stops</td><td>commits what the agent left behind, scoped to the repo root.</td></tr>
  <tr><td><code>gemma_staging</code>, staged specialists</td><td>no, by design</td><td>writes into <code>ai-queue/staged/&lt;slice_id&gt;/</code> for you to review and commit by hand.</td></tr>
</table>

<div class="note">Point <code>claude_cli</code>'s command at Codex and every
successful run reports failure, because the work is sitting there
uncommitted. The <code>cli_cmd</code> dropdown offers both on both nodes on
purpose — the difference is the contract, not the command — but pick the node
whose contract matches.</div>

<h2>Codex exits 0 when it fails</h2>
<p>Observed directly on an unsupported-model error and again on an unknown
argument. So <code>codex_cli</code> does not trust the exit code: it trusts the
working tree. Nothing changed means failure, whatever the process said.</p>

<h2>Local models</h2>
<p><code>gemma_local</code> and the vLLM-backed kinds cost nothing per run and
keep everything on your machine. They are the right default for scanning and
reviewing, where volume is high and the judgement is narrow. Reach for a paid
CLI when the work needs to read a repository and decide something.</p>

<h2>Model profiles and the token budget</h2>
<p>A local model's context window is a fact about the <em>server</em>, not
the checkpoint: on a 24 GB card a 27B model that is natively 262K runs at
64K, and 35B-class models at 32K, because that is what the KV cache can
hold. Every local node (<code>gemma_local</code>, <code>gemma_staging</code>,
<code>diff_aware_local_ai</code>, <code>response_validator</code>) therefore
budgets before it calls: it estimates the prompt, subtracts a margin, and
sends <code>max_tokens</code> that fits. An input that cannot fit stops the
node with a <code>context_overflow</code> halt <em>before</em> the call —
previously that was an HTTP 400 recorded as "connection failed".</p>
<p>The window comes from a <strong>model profile</strong>, which is a table
under each local endpoint on <a href="/connections">Connections</a>: one row
per model alias with its context window, whether thinking should be off or
at a reasoning effort, and whether the endpoint rejects sampling parameters
(DiffusionGemma on vLLM 0.28 does). Three ways it is filled: you type it;
<strong>Test</strong> reads <code>max_model_len</code> from
<code>/v1/models</code> when the server reports it (vLLM does, llama-swap's
own list may not) and never overwrites what you typed; and the aliases the
reference machine serves ship as defaults, marked <em>shipped</em> until you
confirm them.</p>
<p>Per node, the same knobs exist as config: <code>max_tokens</code>
(<code>0</code> = fit), <code>thinking</code> (<code>inherit</code> takes
the project default, then the profile, then <code>off</code>),
<code>context_window</code> (<code>0</code> = the profile),
<code>context_margin_tokens</code> and <code>on_overflow</code>. The setting
you will actually touch is the project default — click empty canvas and add
<code>"thinking": "off"</code> to <code>defaults</code>; it applies to every
local node in the graph.</p>

<h2>Picking a vendor per work-order</h2>
<p>Put a <code>router</code> in front of three implementer lanes and gate each
edge with <code>when_target</code>. A work-order that names its own
<code>slice_type</code> then chooses its own backend, and adding a fourth
vendor is a node plus an edge.</p>
"""


_REF_WORK_ORDER = r"""
<h1>Work-order format</h1>

<p>A work-order is a markdown file with YAML frontmatter, living in the
directory a <code>work_order_picker</code> node watches. The picker takes one
per run, grounds it, and hands it to an implementer.</p>

<h2>Frontmatter</h2>
<pre>---
slice_id: wo-001-bulk-discount-tier
status: pending
depends_on: []
sprint: testbed-1
estimate: 15m
slice_type: python
---</pre>

<table>
  <tr><th>key</th><th>meaning</th></tr>
  <tr><td><code>slice_id</code></td><td>The handle for this slice. Defaults to the filename stem. Reaches downstream nodes as <code>${slice_id}</code>.</td></tr>
  <tr><td><code>status</code></td><td>Only <code>pending</code> is eligible. See the table below.</td></tr>
  <tr><td><code>depends_on</code></td><td>A list of other <code>slice_id</code>s. All must be finished before this one is eligible.</td></tr>
  <tr><td><code>slice_type</code></td><td>Free-form. A <code>frontmatter_router</code> projects this to pick a lane.</td></tr>
  <tr><td>anything else</td><td>Passed through untouched and readable downstream.</td></tr>
</table>

<h2>Statuses</h2>
<table>
  <tr><th>status</th><th>meaning</th></tr>
  <tr><td><code>pending</code></td><td><strong>Eligible.</strong> The only value the picker will take.</td></tr>
  <tr><td><code>in_progress</code></td><td>Set by the picker when it takes the slice. Not eligible.</td></tr>
  <tr><td><code>ready_for_review</code>, <code>merged</code>, <code>completed</code></td><td>Finished — these satisfy another slice's <code>depends_on</code>.</td></tr>
  <tr><td>anything else</td><td>Parked. Not eligible, and does not satisfy a dependency.</td></tr>
</table>

<div class="tip">Use any other word — <code>on_hold</code>, <code>draft</code>
— to keep a work-order in the directory without it being picked up.</div>

<h2>Which one gets picked</h2>
<p>Among eligible work-orders: lowest <code>priority</code> first, then
<strong>filename</strong>.</p>

<table>
  <tr><th>key</th><th>default</th><th>notes</th></tr>
  <tr><td><code>priority</code></td><td><code>100</code></td><td>Lower runs earlier. Sits in the middle so a slice can be pulled forward (<code>10</code>) as easily as pushed back (<code>900</code>). An unreadable value falls back to the default and is logged.</td></tr>
  <tr><td>filename</td><td>—</td><td>Plain alphabetical. This is why the <code>wo-001-</code>, <code>wo-002-</code> convention exists.</td></tr>
</table>

<p>Both halves are visible in a directory listing and survive every git
operation, which is the point.</p>

<div class="note"><strong>This changed on 2026-08-25.</strong> The picker
used to sort by <strong>file modification time</strong>, so the queue order
depended on something nobody controls or can see: <code>git reset
--hard</code>, <code>git checkout</code>, a rebase and most editors all
rewrite mtimes. A reset was observed silently reordering a queue so that
<code>wo-002</code> ran ahead of <code>wo-001</code>. If you have a queue you
built expecting mtime order, check it once.</div>

<h2>Files the picker ignores</h2>
<p>Not everything in the directory is a work-order:</p>
<ul>
  <li><code>TEMPLATE.md</code>, <code>README.md</code>, <code>index.md</code>
      — matched case-insensitively.</li>
  <li>Anything starting with <code>_</code>, which is where the queue keeps
      its own bookkeeping (<code>_orchestrator_status.md</code>).</li>
</ul>
<p>Without this a template with <code>status: pending</code> gets picked, and
an agent is asked to implement a form.</p>

<h2>The body</h2>
<p>Free markdown, with two sections the tooling reads:</p>

<pre>## files_in
- `src/testbed/pricing.py`
- `tests/test_pricing.py`</pre>

<p>The picker reads <strong>the current contents of every path listed
here</strong> out of the target repo and inlines them above the work-order
text, so the model sees real ground truth instead of guessing. Paths are
backticked list items, relative to the target repo. Listing a file that does
not exist yet is fine — that is how you ask for a new one.</p>

<p><code>## out_of_scope</code> has no special machinery; it is read by the
agent like any other prose. It works because agents respect it, and the
implementer's own standing instructions can insist that they do.</p>

<h2>What the picker emits</h2>
<p><code>slice_id</code>, <code>task_id</code>, <code>task_md_path</code>,
<code>handoff_path</code>, <code>repo_path</code>, and the parsed
<code>frontmatter</code>. Downstream nodes read those as
<code>${tokens}</code> or as inputs.</p>

<h2>The template</h2>
<p>Every work-orders directory ships a <code>TEMPLATE.md</code>. Copy it,
rename it, fill it in, and change <code>status</code> to <code>pending</code>
when it is ready to run.</p>

<pre>cp work-orders/TEMPLATE.md work-orders/wo-003-add-tax-table.md</pre>

<p>Or press <strong>+ New work-order</strong> on the project panel, which
writes the same file into this project's <code>work_orders_dir</code> and
names it for you. It is created <code>draft</code>, never <code>pending</code>
— clicking a button should not queue work.</p>

<div class="tip">The template below is generated from the same constant the
button and the shipped file use, so all three cannot disagree.</div>

__TEMPLATE_BLOCK__

<h2>What it does not do</h2>
<p>No git operations in the target repo. The status flip is a file edit, and
committing it is yours — a status change should never be mistaken for work.</p>
"""


_TUT_TARGET_REPO = r"""
<h1>Point a graph at another repository</h1>

<p>Ten minutes. At the end, a graph that does real work in a repo of your
choosing and leaves the orchestrator's own tree untouched.</p>

<h2>1. Have somewhere expendable</h2>
<p>Any git repository will do. What matters is that you are willing to
<code>git reset --hard</code> it, because an agent will commit there.</p>

<pre>git init ~/scratch-target
cd ~/scratch-target &amp;&amp; echo "print('hi')" &gt; main.py
git add -A &amp;&amp; git commit -m "seed"</pre>

<h2>2. Give it a work-order</h2>
<p>Make a <code>work-orders/</code> directory in it and drop one file in, using
the <a href="/help/reference/work-order">work-order format</a>. Keep the first
one small and checkable — you are testing the loop, not the model.</p>

<h2>3. Set the project's target</h2>
<p>Open the project panel and add two defaults:</p>
<pre>repo_path:        /home/you/scratch-target
work_orders_dir:  /home/you/scratch-target/work-orders</pre>

<p>Absolute paths. These reach every node, so the picker reads work-orders from
there and the implementer commits there.</p>

<h2>4. Check the graph check</h2>
<p>The card should say <strong>ready</strong>. If it lists a missing required
config, click the issue — it takes you to the node.</p>

<h2>5. Launch, and watch where the commit lands</h2>
<p>Press <em>Preview launch</em>, then launch. When it finishes:</p>
<pre>cd ~/scratch-target &amp;&amp; git log --oneline -3</pre>
<p>The new commit is there. The orchestrator's own <code>git log</code> is
unchanged.</p>

<div class="note">If the run says <strong>"no new commits after dispatch"</strong>
but the target repo <em>does</em> have a new commit, the node was watching the
wrong repository. See <a href="/help/runbooks/no-commits">that runbook</a>.</div>

<h2>6. Undo</h2>
<pre>git reset --hard origin/main &amp;&amp; git clean -fd</pre>
<p>That is the whole recovery procedure, and it is the reason to use a separate
repo in the first place.</p>

<div class="tip">Next: <a href="/help/concepts/sessions">give the node memory</a>,
or <a href="/help/concepts/instructions">give it standing rules</a>.</div>
"""


_RUN_NO_COMMITS = r"""
<h1>Runbook: "no new commits after dispatch"</h1>

<p>The implementer node failed with something like:</p>
<pre>no new commits after dispatch (rc=0); the agent said: &lt;the agent's own closing message&gt;</pre>
<div class="note">Until 2026-08-26 this read <code>stdout_tail=...</code> and carried the tail of the
CLI's JSON envelope &mdash; which put <code>result</code> early and <code>ttft_ms</code>,
<code>duration_ms</code> and <code>uuid</code> late, so the message you were told to read was
telemetry. It also fed the halt classifier, which matches <em>regexes against prose</em>, so
every such halt was categorised <code>unknown</code>.</div>

<p>The node compares the repository's HEAD before and after the agent ran. This
message means HEAD did not move <em>where the node was looking</em>. There are
three quite different causes.</p>

<h2>1. The work happened, in a different repository</h2>
<p><strong>Check first:</strong> does the target repo have a new commit?</p>
<pre>git -C /path/to/target log --oneline -3</pre>

<p>If yes, the node was watching the orchestrator's repo instead — it never
received <code>repo_path</code>. Confirm it is set as a project default or in
the launch panel's <em>Target repo</em> field, and that it is
<strong>absolute</strong>. See <a href="/help/concepts/target-repo">Target
repo</a>.</p>

<div class="note">This is a false negative: correct work, reported as failure.
Nothing is lost — the commit is real. Fix the wiring and re-run.</div>

<h2>2. The agent genuinely did not commit</h2>
<p>Read <strong>what the agent said</strong> in the error. An agent that decided the task
was already done, or refused it, says so there.</p>

<p>Common and fixable: the prompt did not ask for a commit. A
<code>claude_cli</code> node treats "a new commit appeared" as the success
signal, so the prompt must ask for exactly one commit, and the work-order must
be doable.</p>

<h2>3. Right node, wrong contract</h2>
<p>If <code>cli_cmd</code> points at <strong>Codex</strong> on a
<code>claude_cli</code> node, every successful run reports this error: Codex
edits files and stops without committing, so HEAD never moves.</p>

<p>Use the <code>codex_cli</code> node instead — it commits what the agent left
behind. See <a href="/help/concepts/vendors">Vendors</a>.</p>

<h2>Check the working tree before re-running</h2>
<pre>git -C /path/to/target status --short</pre>
<p>Uncommitted changes from the failed attempt will be swept into the next run's
commit. Reset them, or commit them deliberately, first.</p>
"""


_RUN_GRAPH_CHECK = r"""
<h1>Runbook: the graph check flags something you think is fine</h1>

<p>Click the issue. It selects the node it is about, brings it into view and
flashes it — the fastest way to find out whether the check is right.</p>

<h2>"required config X is missing" but the node runs fine</h2>
<p>Check whether the value comes from <code>project.defaults</code>. The check
knows about defaults, so an inherited value is <em>not</em> reported as
missing; if you still see this, the key genuinely is not set anywhere.</p>

<p>Note that a default only applies to a plugin that accepts that key. Setting
<code>work_orders_dir</code> at project level does nothing for a node whose
schema has no such field.</p>

<h2>"disconnected node"</h2>
<p>A warning, not an error, and often correct: you dragged a node in and have
not wired it yet. A disconnected node simply never runs. Wire it, or delete
it — <kbd>Delete</kbd> removes the selected node.</p>

<h2>"plugin role/kind is not registered"</h2>
<p>The graph names a plugin this process does not have. Either it was added
since the dashboard started — use <em>reload plugins</em> — or the file failed
to import. Check the plugin editor's lifecycle state for that kind.</p>

<h2>"incoming edges mix merge policies"</h2>
<p>Two edges into one node disagree about how to combine their inputs. Open the
edges and set the same <code>merge_policy</code> on both, or drop one.</p>

<h2>"Edge source/target does not exist"</h2>
<p>An edge points at an id no node has, usually after renaming a node. Clicking
takes you to the end that still exists; delete the edge and redraw it.</p>

<div class="tip">The check runs in your browser as you edit, before saving. It
is advice about an unfinished graph, not a gate — <code>validate_graph</code>
on save is the gate.</div>
"""


_CON_CONNECTIONS = r"""
<h1>Connections — what this talks to</h1>

<p>A node fails at run time if the thing it talks to is not there. The
<a href="/connections">Connections page</a> is where you find that out first,
before a run does.</p>

<div class="note">This page exists because the gap was expensive. Both local
model servers were refusing connections — which disables sixteen of the
nineteen implementers — and nothing anywhere said so. Graphs just failed at
the node, with the reason buried in a subprocess error.</div>

<h2>Two kinds, authenticated completely differently</h2>

<table>
  <tr><th></th><th>CLI vendors</th><th>HTTP endpoints</th></tr>
  <tr><td>who</td><td><code>claude</code>, <code>codex</code></td><td>local vLLM, OpenAI, Cerebras</td></tr>
  <tr><td>auth</td><td>OAuth, held by the CLI in its own config</td><td>bearer token from the variable a plugin's <code>api_key_env</code> names</td></tr>
  <tr><td>can this app set it?</td><td><strong>No.</strong> It can only ask, and start the vendor's own login.</td><td><strong>Yes</strong> — see below.</td></tr>
  <tr><td>how it is checked</td><td><code>claude auth status</code> / <code>codex login status</code></td><td>a <code>GET /v1/models</code> against the endpoint</td></tr>
</table>

<h2>Untested is not a failure</h2>
<p>HTTP connections start as <strong>untested</strong>, grey. Reachability is
not knowable without asking, and a green dot nobody earned is worse than no
dot. Press <em>Test</em>, or <em>Test all</em>.</p>

<p>The probe asks for a model list rather than sending a completion. It is
free, spends no tokens, and a 401 from it is the same 401 a real call would
get.</p>

<h2>What a red dot is telling you</h2>
<table>
  <tr><th>state</th><th>means</th><th>do</th></tr>
  <tr><td>unreachable</td><td>Nothing answered — usually a local server that is not running.</td><td>Start it. The detail names the exact URL that was tried.</td></tr>
  <tr><td>auth_failed</td><td>HTTP 401 or 403: it answered and rejected the key.</td><td>Paste a working key below the connection.</td></tr>
  <tr><td>no_key</td><td>The variable it needs is not set anywhere.</td><td>Same — and nothing was sent over the network to find this out.</td></tr>
  <tr><td>logged_out</td><td>A CLI vendor has no session.</td><td>Press <em>Log in</em>; it opens a terminal running the vendor's own command.</td></tr>
  <tr><td>missing</td><td>The CLI is not on PATH.</td><td>Install it, or point the node's <code>cli_cmd</code> at a full path.</td></tr>
</table>

<h2>Adding another AI</h2>
<p>The list starts as whatever plugins already point at. <strong>+ Add
connection</strong> puts anything else on it — anything that speaks the
OpenAI chat-completions API, which by now is most things.</p>

<p>Pick a provider and the base URL and key-variable name are filled in for
you. Those base URLs were each checked against the provider's own API rather
than copied from a docs page, because a base URL that looks right and is not
is worse than no picker at all. For anything not listed, choose the last
option and paste a URL.</p>

<table>
  <tr><th>field</th><th>what it is</th></tr>
  <tr><td>Base URL</td><td>The <em>base</em>, not the full path — <code>/chat/completions</code> is appended for you, and pasting the full path anyway is not doubled up.</td></tr>
  <tr><td>Key variable</td><td>The environment variable name the token lives under. Blank for a local server, which needs none.</td></tr>
  <tr><td>API key</td><td>Optional here — you can paste it later against the row. It goes to the secrets store, never into the connection list.</td></tr>
  <tr><td>Default model</td><td>Optional. If set, it is offered in the node editor's <code>model</code> field too.</td></tr>
</table>

<div class="tip"><strong>An added connection appears in every node's
<code>endpoint</code> dropdown</strong> — all twenty plugins that have one.
That is the difference between recording a provider and being able to use it.
It is offered as a preset, not an enum, so a hand-typed URL still works.</div>

<p>Adding one changes no plugin and no graph. A connection is a chat URL plus
the name of a variable — exactly the shape a discovered connection already
had, which is why the probe, the key handling and a node's own
<code>endpoint</code> config all took it unaltered.</p>

<p>Removing a connection <strong>keeps its key</strong>. Deleting a row
should not silently revoke a credential another node may still be using;
clear the key separately if that is what you meant.</p>

<h2>Anthropic through this route</h2>
<p>Anthropic is listed because it publishes an OpenAI-compatible layer, but
read its limits before leaning on it: prompt caching and
<code>response_format</code> are ignored through that layer. For Claude work,
the <code>claude_cli</code> node is the better route — it is a real session
with caching, and it is what the <a href="/help/concepts/sessions">Session
card</a> reports on.</p>

<h2>Where keys are kept</h2>
<p><code>~/.config/ai-pitlane/secrets.env</code> — <strong>outside the repository</strong>, so
no <code>.gitignore</code> rule stands between a key and a commit. Mode
<code>600</code> in a <code>700</code> directory, set before anything is
written to the file.</p>

<p>A saved key is applied to the running dashboard immediately, so the next
node picks it up with no restart, and it is loaded again at every start.</p>

<div class="tip"><strong>A stored key is never shown again, not even
masked.</strong> The page reports "set, 164 chars" and nothing more — a
masked key is still a key with fewer characters left to guess. If you have
lost one, replace it.</div>

<p>A variable exported in the shell that started the dashboard <strong>wins
over</strong> a stored one, because that is the more explicit statement and
the easier one to debug. The page says which is which, and warns you when
clearing a stored key will be undone by a shell export on the next start.</p>

<h2>Logging a CLI vendor in</h2>
<p>The flow is interactive and finishes in a browser, so the page can only
start it: <em>Log in</em> opens a terminal running <code>claude auth
login</code> or <code>codex login</code>. Your credential goes to the vendor's
CLI, never through this app. With no terminal available, the page hands you
the command instead of pretending something happened.</p>

<h2>Endpoints are discovered, not configured</h2>
<p>The list is built from every plugin's <code>endpoint</code> default, the
same way the <a href="/help/reference/plugins">plugin reference</a> is
generated. Add a plugin pointing somewhere new and it appears here by itself.
Each row also names the <em>projects</em> that use it — because "14 plugins
could use this" is trivia, and "your multivendor project uses it" is why a
red dot matters.</p>
"""


_CON_REPOSITORIES = r"""
<h1>Repositories — where work lands</h1>

<p>Committing into another repository always worked: set
<a href="/help/concepts/target-repo"><code>repo_path</code></a> and the CLI
implementers commit there. What did not exist was any memory of <em>which</em>
repositories those are, any way to see whether one could be pushed to, and
anything that pushed.</p>

<h2>The register</h2>
<p>The Repositories section on the <a href="/connections">Connections page</a>
lists the repositories you have registered. Each row shows its branch, whether
it is clean, how many commits are unpushed, and its remote — all read locally,
so opening the page costs nothing.</p>

<p><strong>Test</strong> is the part that reaches the network. It runs
<code>git ls-remote</code>, which authenticates exactly as a push would and
writes nothing. Ahead/behind counts come from your last fetch, which is why
the test exists rather than the page pretending those numbers are live.</p>

<div class="tip">A registered repository is offered wherever a
<code>repo_path</code> is set, so you pick it instead of retyping an absolute
path.</div>

<p><strong>Forget</strong> removes a row and <strong>deletes nothing</strong>.
This is a bookmark list.</p>

<h2>The GitHub connection</h2>
<p>We hold no GitHub credential. <code>gh</code> does, and git reaches it
through the <code>gh auth git-credential</code> helper. The page asks
<code>gh</code> what it knows and reports the account and token scopes —
never the token, not even the masked one <code>gh</code> prints.</p>

<p>Two things are reported separately on purpose: whether <code>gh</code> is
logged in, and whether <em>git</em> can reach it. A logged-in <code>gh</code>
and a git with no credential helper are different problems with the same
symptom. A token missing the <code>repo</code> scope is flagged too, because
discovering that mid-run is the expensive way.</p>

<h2>Adding one</h2>
<table>
  <tr><th>how</th><th>what happens</th></tr>
  <tr><td>Register a path</td><td>An absolute path to an existing git working tree. Anything else is refused with the reason.</td></tr>
  <tr><td>Clone from GitHub</td><td>Pick from your account; <code>gh repo clone</code> fetches it and it is registered. It refuses to clone over an existing directory rather than risk overwriting work.</td></tr>
</table>

<h2>Pushing, and opening a pull request</h2>
<p>Two nodes finish the loop.</p>

<h3><code>primitive.git_push</code></h3>
<p>Pushes <code>HEAD</code> to a named remote branch:</p>
<pre>git push origin HEAD:refs/heads/&lt;branch&gt;</pre>

<p>That refspec is the whole safety design. The implementer commits on
whatever branch is checked out — usually <code>main</code> — and both
alternatives are bad: creating and switching branches underneath a working
tree you may have open, or pushing straight to the default branch. Pushing
<code>HEAD</code> to a <em>new</em> remote branch does neither. Nothing local
moves.</p>

<div class="note"><strong>The consequence, because it will surprise
someone:</strong> your local <code>main</code> still carries the commit and
now differs from <code>origin/main</code> until the branch is merged. The work
exists locally and remotely, in one place each.</div>

<p>Three refusals, all deliberate:</p>
<ul>
  <li><strong>It never force-pushes.</strong> There is no setting for it.</li>
  <li><strong>It refuses <code>main</code>/<code>master</code>/<code>trunk</code></strong>
      unless <code>allow_default_branch</code> is set. An agent's commit
      landing on the default branch unattended should be something you chose.</li>
  <li><strong>An unresolved <code>${slice_id}</code> is an error</strong>, not
      a fallback to the current branch — that branch is usually
      <code>main</code>, and falling back would push there without anyone
      having asked.</li>
</ul>

<p>Uncommitted changes are reported and left alone. Sweeping them into the
commit is how unrelated work ends up in somebody's pull request.</p>

<h3><code>primitive.github_pr</code></h3>
<p>Opens a pull request for the branch <code>git_push</code> created. Draft by
default, because work that arrived unattended should say it is unfinished.
Re-running reuses an open pull request for the same branch rather than
littering the repository with duplicates.</p>

<p><strong>It never merges.</strong> It opens a request. If you want the loop
to go one step further, that is a separate node you have to add on purpose —
see below.</p>

<h3><code>primitive.github_merge</code></h3>
<p>The opt-in step past the pull request. It is the one node that can put
work on a default branch, so it is built to refuse.</p>

<table>
  <tr><th>guard</th><th>default</th><th>refuses when</th></tr>
  <tr><td><code>require_ready</code></td><td>on</td><td>the pull request is still a draft</td></tr>
  <tr><td><code>require_checks</code></td><td>on</td><td>any check is failing <em>or still running</em></td></tr>
  <tr><td><code>match_head</code></td><td>on</td><td>the branch no longer points at the commit this run pushed</td></tr>
  <tr><td>conflicts</td><td>always</td><td>GitHub says the branch conflicts, or the merge state is blocked/behind/dirty/unstable</td></tr>
  <tr><td><code>require_approval</code></td><td>off</td><td>set it on, and the review decision is not <code>APPROVED</code></td></tr>
</table>

<div class="note"><strong><code>--admin</code> is not offered.</strong> It
exists in <code>gh</code>, and it overrules the branch protection a repository
set for itself. A node that can do that is a node that will, one night, when
nobody is watching. There is no setting for it and no code path to it.</div>

<p>Because <code>github_pr</code> opens <em>drafts</em>, wiring
<code>github_merge</code> straight onto it does nothing until you mark the
work ready. That is deliberate rather than an oversight — a graph that opens
a draft and immediately merges it has just written "merge" in two steps. Turn
<code>require_ready</code> off if that is genuinely what you want.</p>

<p><code>method</code> is <code>squash</code> by default, which keeps a base
branch at one commit per slice. Merging an already-merged pull request is
reported as success, so re-running a graph is not a failure. The branch is
deleted after a successful merge unless you keep it.</p>

<h2>The shape of a loop that lands</h2>
<pre>pick → impl → checks → push → pr → merge
                 ↑        ↑      ↑      ↑
      the suite gates  branch  draft  refuses a draft
      everything after  per     PR    until you say ready
                       slice</pre>

<p>Wire <code>checks → push</code> so only a green run is pushed, and
<code>pick → push</code> so <code>${slice_id}</code> resolves into the branch
name. The <code>testbed</code> project is exactly this graph, up to
<code>pr</code>; add <code>merge</code> yourself when you want it.</p>
"""


_CON_ISSUES = r"""
<h1>Issues as the way in</h1>

<p>File a GitHub issue, and the loop picks it up.</p>

<p>An issue is a better front door than a file in a directory: it is where
work already gets described, it reaches a phone, other people can file one,
and it already has a notification system — so the loop can answer where the
request was made instead of this project inventing an inbox.</p>

<h2>An issue becomes a work-order</h2>
<p>That is the whole design. Nothing downstream — the picker, grounding, the
implementer, push, the pull request — learns anything about GitHub. An issue
and a dropped file take exactly the same path through the system, and only
one of them had to be built.</p>

<pre>issue #42 filed
  ↓  the watchdog polls
work-orders/issue-42-round-prices-half-up.md   (status: pending)
  ↓  the file watch fires, as it would for any dropped file
pick → impl → checks → push → pr → report back on #42</pre>

<h2>You are not relying on the watch</h2>
<p>The file watch is what makes the loop feel instant. It is not what makes
it correct — inotify drops events silently when its queue overflows, and it
tells you nothing about work that arrived while the watchdog was stopped.</p>

<p>So the watchdog also <strong>reconciles</strong>: every 60 seconds, and
once at start-up, it asks the queue whether anything is eligible and
dispatches it if so. Nothing needs to have announced it.</p>

<div class="tip">This is the Kubernetes controller model — watch for latency,
resync for correctness — and it is there because the opposite was tested and
failed: a work-order dropped while the watchdog was down sat in a watched
directory, marked <code>pending</code>, and was never seen. See
<code>plans/research-watchdog-prior-art.md</code>.</div>

<p>It cannot double-run a slice: the picker flips <code>pending</code> to
<code>in_progress</code> as a file edit, so the next pass finds nothing
eligible. That state is in the work-order, not in the watchdog's memory,
which is why it survives a restart.</p>

<h2>Turning it on</h2>
<p>Add a trigger to the project:</p>
<pre>{
  "event": "github_issue",
  "metadata": {
    "repo": "you/your-repo",
    "label": "",
    "interval_s": 120
  }
}</pre>

<table>
  <tr><th>key</th><th>meaning</th></tr>
  <tr><td><code>repo</code></td><td><code>owner/name</code>. Blank reads issues from the project's <code>repo_path</code> checkout (whatever <code>gh</code> sees as its repository), so a committed graph need not name one; blank with no <code>repo_path</code> is reported, not guessed.</td></tr>
  <tr><td><code>label</code></td><td>Only issues carrying it. Blank takes every open issue — start with a label unless you mean that.</td></tr>
  <tr><td><code>interval_s</code></td><td>How often to ask. Floored at 20s, because a per-project number is one somebody can typo and a zero there would hammer the API.</td></tr>
</table>

<p>Work-orders land in the project's <code>work_orders_dir</code>, which the
watchdog is already watching.</p>

<div class="note"><strong>Polling, not webhooks.</strong> A webhook needs a
public endpoint; this dashboard is bound to 127.0.0.1. So there is a delay
between filing an issue and the loop noticing it, bounded by
<code>interval_s</code>.</div>

<h2>Why it does not run twice</h2>
<p>One work-order per issue, named for its <strong>number</strong>
(<code>issue-42-…</code>). The second poll finds the file already there and
does nothing. Renaming an issue does not produce a second work-order, because
identity is the number and not the title.</p>

<p>Idempotency by filename rather than by remembering — remembering is a
thing that gets lost.</p>

<h2>What the work-order says</h2>
<p>The issue body becomes the Goal, and the issue number travels in the
frontmatter so a report can answer on it. An issue with an empty body
produces a work-order that says so and tells the agent to ask rather than
guess — a confidently-written wrong thing is worse than a question.</p>

<p><code>files_in</code> is left empty, because guessing which files an issue
means would inline the wrong ground truth. Add backticked paths to the
work-order if you know them.</p>

<h2>Answering back</h2>
<p><code>primitive.github_issue_report</code> comments the outcome on the
issue that started the run — the pull request link, the branch, the model and
what it cost, or the halt that stopped it.</p>

<div class="tip">It reports failures too, and that is the point. A node that
comments only on success goes quiet exactly when you need it, and silence
then looks identical to the loop never having run.</div>

<p>A comment that will not post never fails a run that did its work; it is
logged and the run stands.</p>

<p>A run that did not come from an issue simply has nobody to answer, which
is not a failure either — so the node is safe to leave wired into a graph
that is sometimes triggered by hand.</p>
"""


def _work_order_page() -> str:
    """The work-order reference, with the live template pasted in.

    Generated rather than written so the block a reader copies is byte-for-byte
    the file the button writes — three hand-kept copies of a form is how three
    forms end up disagreeing.
    """
    from orchestrator.agents.plugins.primitive_work_order_picker import (
        WORK_ORDER_TEMPLATE,
    )

    block = f"<pre>{html.escape(WORK_ORDER_TEMPLATE)}</pre>"
    return _REF_WORK_ORDER.replace("__TEMPLATE_BLOCK__", block)


#: Sidebar order. A page whose category is not listed here renders but is
#: invisible in the nav — an orphan. Guarded by test_help_html.
CATEGORIES: tuple[str, ...] = ("Tutorials", "Concepts", "Reference", "Runbooks")


#: slug → (title, category, body). Body is HTML, or a callable returning it
#: — the callable form is what lets a page be generated from the registry at
#: render time instead of copied into prose that drifts.
_CON_DESIGN = """
<h1>Design docs</h1>
<p>A place to draw the plan &mdash; architecture, tiers, how the pieces sit
together &mdash; <em>without</em> drawing it on the graph canvas.</p>

<h2>Why not just draw it on the canvas</h2>
<p>Because the canvas is executable. Every node on it must be a registered
<code>(role, kind)</code> pair; <code>validate_graph()</code> rejects anything
else, and the runtime dispatches whatever survives. There is no note kind, no
label, nothing inert. <strong>Anything you draw there, the runtime will try to
run</strong> &mdash; an orphan node has in-degree 0 under Kahn's algorithm, so
it executes early and costs whatever its backend costs.</p>
<table>
  <thead><tr><th><a href="/design">/design</a></th><th><a href="/">The canvas</a></th></tr></thead>
  <tbody>
    <tr><td>Inert. Nothing runs, costs money, or appears in a run.</td>
        <td>Executable. Every node is dispatched.</td></tr>
    <tr><td>Describes anything, including what does not exist yet.</td>
        <td>Describes exactly what will execute.</td></tr>
    <tr><td>Markdown in <code>plans/design/</code>, diffs in git.</td>
        <td>JSON in <code>operations/projects/</code>, validated on write.</td></tr>
  </tbody>
</table>

<h2>The format</h2>
<p>A design doc is a markdown file with <code>mermaid</code> fences in it:</p>
<pre>```mermaid
flowchart TD
  MW[middleware] --&gt; R[routers]
  R --&gt; C[core]
```</pre>
<p>That is the whole storage format &mdash; no database, no blob. It renders on
GitHub, it diffs as text, and <strong>an agent node can write one</strong> with
the file-writing ability it already has. Mermaid's own reference is at
<a href="https://mermaid.js.org/intro/">mermaid.js.org</a>.</p>

<h2>Editing</h2>
<p>Open a doc from <a href="/design">/design</a> and press <em>Edit</em> for a
split view &mdash; markdown on the left, live preview on the right. Saving
writes the file atomically and <strong>does not commit</strong>, unlike the
plugin editor: a design doc mid-thought should not produce a commit per save.</p>

<div class="note">Rendering happens in the browser, from the same CDN the graph
canvas already uses (marked + mermaid). This page needs the network, exactly as
<a href="/">the canvas</a> does.</div>

<h2>Labelling the graph itself</h2>
<p>A design doc describes a system. To label <em>this</em> graph &mdash; name a
tier, leave a note beside the node it explains &mdash; use <strong>canvas
annotations</strong> instead: <em>&#65291; Sticky note</em> and <em>&#65291; Tier
group</em> in the palette.</p>
<p>They are stored in <code>graph.extensions</code>, not in
<code>graph.nodes</code>. <code>_topological_order()</code> walks the nodes, so
an annotation is not <em>skipped</em> at run time &mdash; it is structurally
incapable of being reached. Nothing you draw here can cost money.</p>
<table>
  <thead><tr><th>kind</th><th>shape</th><th>geometry</th></tr></thead>
  <tbody>
    <tr><td>note</td><td><code>{id, text, x, y, width?, color?}</code></td><td>its own &mdash; drag it anywhere</td></tr>
    <tr><td>tier group</td><td><code>{id, label, members: [node_id], color?}</code></td><td><strong>none.</strong> The rectangle is computed from its members</td></tr>
  </tbody>
</table>
<div class="tip">A group has no size to get wrong: move a node and the tier
moves with it. Select a node first, then press <em>&#65291; Tier group</em>
&mdash; a group is defined by what is in it.</div>
<p>Over MCP: <code>get_annotations</code> and <code>set_annotations</code>.
Deleting a node prunes it from any tier that named it, rather than leaving a
dangling reference or refusing to load the graph.</p>

<div class="tip">Because a design doc is prose, it can drift from the graph it
describes. <strong>Docs state; code proves.</strong> Date the drawing and say
what it was drawn against.</div>
"""


PAGES: dict[str, tuple[str, str, str | Callable[[], str]]] = {
    "": ("Help", "", _INDEX_BODY),

    "tutorials/first-run":   ("Your first run", "Tutorials", _TUT_FIRST_RUN),
    "tutorials/build-graph": ("Build a graph from scratch", "Tutorials", _TUT_BUILD_GRAPH),
    "tutorials/enable-paid": ("Turn on paid implementers", "Tutorials", _TUT_ENABLE_PAID),
    "tutorials/target-repo": ("Point a graph at another repo", "Tutorials", _TUT_TARGET_REPO),
    "tutorials/write-widget":("Write a custom widget", "Tutorials", _TUT_WRITE_WIDGET),

    "concepts/graph":        ("Graphs, nodes and edges", "Concepts", _CON_GRAPH),
    "concepts/design":       ("Design docs", "Concepts", _CON_DESIGN),
    "concepts/config":       ("Config, defaults and tokens", "Concepts", _CON_CONFIG),
    "concepts/target-repo":  ("Target repo", "Concepts", _CON_TARGET_REPO),
    "concepts/sessions":     ("Node sessions", "Concepts", _CON_SESSIONS),
    "concepts/instructions": ("Standing instructions", "Concepts", _CON_INSTRUCTIONS),
    "concepts/vendors":      ("Vendors", "Concepts", _CON_VENDORS),
    "concepts/connections":  ("Connections", "Concepts", _CON_CONNECTIONS),
    "concepts/repositories": ("Repositories", "Concepts", _CON_REPOSITORIES),
    "concepts/issues":       ("Issues as the way in", "Concepts", _CON_ISSUES),

    "reference/routes":   ("API routes", "Reference", _REF_ROUTES),
    "reference/plugins":  ("Plugin reference", "Reference", _generated_plugin_reference),
    "reference/halt":     ("Halt categories", "Reference", _generated_halt_reference),
    "reference/work-order": ("Work-order format", "Reference", _work_order_page),
    "reference/shape-a":  ("Shape-A directions file", "Reference", _REF_SHAPE_A),
    "reference/env":      ("Env, systemd, files", "Reference", _REF_ENV),

    "runbooks/watchdog-wont-start":  ("Watchdog won't start", "Runbooks", _RUN_WATCHDOG),
    "runbooks/launch-503":           ("Launch fails", "Runbooks", _RUN_LAUNCH_503),
    "runbooks/save-validation":      ("Save validation errors", "Runbooks", _RUN_SAVE_VALIDATION),
    "runbooks/no-commits":           ("No new commits after dispatch", "Runbooks", _RUN_NO_COMMITS),
    "runbooks/graph-check":          ("Graph check flags something", "Runbooks", _RUN_GRAPH_CHECK),
}


# ── layout ───────────────────────────────────────────────────────────

_CSS = r"""
html, body { margin: 0; padding: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif; background: #f4f7f9; color: #222; }
body { display: grid; grid-template-columns: 220px 1fr; min-height: 100vh; }
nav.sidebar { background: #fff; border-right: 1px solid #e4e7eb; padding: 16px 12px; overflow-y: auto; font-size: .88em; }
nav.sidebar h2 { font-size: .72em; text-transform: uppercase; color: #888; letter-spacing: .08em; margin: 16px 0 4px 0; }
nav.sidebar h2:first-of-type { margin-top: 0; }
nav.sidebar a { display: block; padding: 4px 8px; color: #444; text-decoration: none; border-radius: 3px; margin-bottom: 2px; }
nav.sidebar a:hover { background: #eef2f7; }
nav.sidebar a.active { background: #e7f5ff; color: #1c7ed6; font-weight: 600; }
nav.sidebar .back { font-size: .8em; color: #888; margin-top: 24px; display: block; }
main { padding: 24px 36px 80px 36px; max-width: 860px; }
main h1 { margin: 0 0 6px 0; font-size: 1.6em; }
main h2 { margin-top: 28px; font-size: 1.15em; border-bottom: 1px solid #e4e7eb; padding-bottom: 4px; }
main h3 { margin-top: 18px; font-size: 1em; color: #444; }
main p { line-height: 1.55; }
main a { color: #1c7ed6; }
code, kbd { background: #eef2f7; padding: 1px 5px; border-radius: 3px; font-family: ui-monospace, monospace; font-size: .88em; }
pre { background: #1e1e1e; color: #e4e7eb; padding: 10px 12px; border-radius: 5px; overflow-x: auto; font-size: .82em; }
table { border-collapse: collapse; width: 100%; margin: 8px 0; font-size: .9em; }
th, td { text-align: left; padding: 6px 8px; border-bottom: 1px solid #e4e7eb; vertical-align: top; }
th { background: #f8f9fa; font-weight: 600; color: #555; }
.note { background: #fff4e6; border-left: 3px solid #f76707; padding: 8px 12px; margin: 10px 0; font-size: .9em; }
.tip  { background: #e3fafc; border-left: 3px solid #1c7ed6; padding: 8px 12px; margin: 10px 0; font-size: .9em; }
.pill { display: inline-block; padding: 1px 7px; border-radius: 9px; background: #eef2f7; color: #456; font-size: .75em; font-weight: 600; margin-right: 3px; }
ul { padding-left: 22px; }
li { margin-bottom: 3px; }
small { color: #888; font-weight: 400; }
"""


def _render_sidebar(active_slug: str) -> str:
    """Build the sidebar HTML grouped by category."""
    groups: dict[str, list[tuple[str, str]]] = {}
    for slug, (title, category, _body) in PAGES.items():
        if not category:
            continue  # index shown above categories
        groups.setdefault(category, []).append((slug, title))

    parts: list[str] = ['<nav class="sidebar">']
    home_cls = 'active' if active_slug == "" else ''
    parts.append(
        f'<a href="/help" class="{home_cls}">🧭 Help</a>'
    )
    for category in CATEGORIES:
        if category not in groups:
            continue
        parts.append(f'<h2>{category}</h2>')
        for slug, title in groups[category]:
            cls = 'active' if slug == active_slug else ''
            parts.append(f'<a href="/help/{slug}" class="{cls}">{title}</a>')
    parts.append('<a class="back" href="/">← Back to graph</a>')
    parts.append('</nav>')
    return "".join(parts)


def _body_html(body: str | Callable[[], str]) -> str:
    """Resolve a page body, generating it if it is a callable.

    A generator that raises must not take the whole help site down with it:
    the reader still gets the page, and gets told the generation failed
    rather than a blank space that reads like "nothing here".
    """
    if not callable(body):
        return body
    try:
        return body()
    except Exception as exc:  # noqa: BLE001 - a broken page is not a crash
        return (
            "<h1>This page could not be generated</h1>"
            "<p>It is built from the live plugin registry, and that raised:</p>"
            f"<pre>{html.escape(f'{type(exc).__name__}: {exc}')}</pre>"
            "<p>The registry itself is the source of truth; fix the plugin "
            "that fails to describe itself.</p>"
        )


def _render(slug: str) -> str:
    title, _cat, body = PAGES.get(slug, (
        "Not found", "",
        "<h1>Page not found</h1><p>No help page at this slug. "
        '<a href="/help">Back to index</a>.</p>',
    ))
    sidebar = _render_sidebar(slug)
    body = _body_html(body)
    return (
        f"<!DOCTYPE html>\n"
        f"<html lang=\"en\"><head><meta charset=\"utf-8\">"
        f"<title>{title} — Orchestrator Help</title>"
        f"<style>{_CSS}</style></head>"
        f"<body>{sidebar}<main>{body}</main></body></html>"
    )


def render_help_page(slug: str = "") -> tuple[int, dict, bytes]:
    """Render /help (slug='') or /help/<category>/<page>."""
    status = 200 if (slug in PAGES or slug == "") else 404
    html = _render(slug if slug in PAGES else (slug if slug == "" else "__not_found__"))
    body = html.encode("utf-8")
    return status, {
        "Content-Type": "text/html; charset=utf-8",
        "Content-Length": str(len(body)),
    }, body
