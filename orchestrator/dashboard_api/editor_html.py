"""Static HTML for the dashboard's Monaco-based plugin editor (PO-9)."""
from __future__ import annotations

PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Orchestrator Plugin Editor</title>
  <style>
    body, html { margin: 0; padding: 0; height: 100%; font-family: "Segoe UI", sans-serif; }
    #app { display: grid; grid-template-columns: 320px 1fr; height: 100vh; }
    #sidebar { background: #1e1e1e; color: #ccc; padding: 12px; overflow-y: auto; border-right: 1px solid #333; }
    #sidebar h2 { margin-top: 0; font-size: 14px; text-transform: uppercase; color: #888; }
    #sidebar ul { list-style: none; padding: 0; margin: 0; }
    #sidebar li { padding: 4px 8px; cursor: pointer; border-radius: 3px; font-size: 13px; }
    #sidebar li:hover { background: #2a2a2a; }
    #sidebar li.active { background: #094771; color: #fff; }
    #main { display: flex; flex-direction: column; background: #1e1e1e; }
    #toolbar { padding: 8px 12px; background: #252526; color: #ccc; border-bottom: 1px solid #333; display: flex; align-items: center; gap: 12px; }
    #toolbar button { background: #0e639c; color: white; border: none; padding: 6px 16px; cursor: pointer; border-radius: 3px; font-weight: bold; }
    #toolbar button:hover { background: #1177bb; }
    #toolbar button:disabled { background: #444; cursor: not-allowed; }
    #toolbar button.warn { background:#8a5a00; }
    #toolbar button.danger { background:#a1260d; }
    #toolbar button.ok { background:#2d6a4f; }
    #current-file { color: #cccccc; font-family: monospace; font-size: 13px; }
    #status { margin-left: auto; color: #aaa; font-size: 12px; }
    #editor-container { flex: 1; }
    .meta { display:block; color:#858585; font-size:11px; margin-top:2px; }
    .badge { display:inline-block; margin-left:6px; padding:1px 5px; border-radius:8px; background:#5a3b00; color:#ffd866; font-size:10px; text-transform:uppercase; }
    #new-plugin { margin-bottom: 12px; padding-bottom: 12px; border-bottom: 1px solid #333; }
    #new-plugin button { width: 100%; background: #2d6a4f; color: white; border: 0; border-radius: 3px; padding: 6px 8px; cursor: pointer; font-weight: 600; }
    #new-plugin button:hover { background: #37835f; }
    #new-plugin-form { display: none; margin-top: 8px; }
    #new-plugin-form label { display:block; font-size:11px; color:#9d9d9d; margin-top:6px; }
    #new-plugin-form input, #new-plugin-form select { width:100%; box-sizing:border-box; background:#252526; color:#ddd; border:1px solid #3c3c3c; border-radius:3px; padding:5px; }
    #new-plugin-form .row { display:flex; gap:6px; margin-top:8px; }
    #new-plugin-form .row button { flex:1; }
    #new-plugin-form .check { display:flex; align-items:center; gap:6px; margin-top:8px; font-size:12px; }
    #new-plugin-form .check input { width:auto; }
  </style>
</head>
<body>
<div id="app">
  <aside id="sidebar">
    <h2>Plugins</h2>
    <div id="new-plugin">
      <button id="new-plugin-toggle">New Plugin</button>
      <div id="new-plugin-form">
        <label for="new-role">role</label>
        <select id="new-role">
          <option value="scanner">scanner</option>
          <option value="reviewer">reviewer</option>
          <option value="implementer">implementer</option>
          <option value="router">router</option>
          <option value="supervisor">supervisor</option>
          <option value="budget_enforcer">budget_enforcer</option>
          <option value="halt_detector">halt_detector</option>
        </select>
        <label for="new-kind">kind</label>
        <input id="new-kind" placeholder="my_plugin">
        <label for="new-class">class name</label>
        <input id="new-class" placeholder="MyPluginScanner">
        <label class="check"><input id="new-widget" type="checkbox"> widget</label>
        <div class="row">
          <button id="new-plugin-create">Create</button>
          <button id="new-plugin-cancel">Cancel</button>
        </div>
      </div>
    </div>
    <ul id="file-list"></ul>
  </aside>
  <main id="main">
    <div id="toolbar">
      <span id="current-file">(no file loaded)</span>
      <button id="save-btn" disabled>Save + Commit</button>
      <button id="validate-btn" disabled>Validate</button>
      <button id="test-btn" disabled>Smoke Test</button>
      <button id="reload-btn" class="ok">Reload Registries</button>
      <button id="duplicate-btn" disabled>Duplicate</button>
      <button id="rename-btn" class="warn" disabled>Rename</button>
      <button id="archive-btn" class="warn" disabled>Archive</button>
      <button id="delete-btn" class="danger" disabled>Delete</button>
      <button id="export-btn" disabled>Export</button>
      <button id="import-btn">Import Path</button>
      <span id="status"></span>
    </div>
    <div id="editor-container"></div>
  </main>
</div>

<script src="https://cdn.jsdelivr.net/npm/monaco-editor@0.52.0/min/vs/loader.js"></script>
<script>
let editor = null;
let currentFile = null;
let currentEntry = null;
let fileEntries = {};

function languageFor(path) {
  if (path.endsWith(".js")) return "javascript";
  if (path.endsWith(".json")) return "json";
  return "python";
}

function classNameFor(role, kind) {
  const parts = (kind + "_" + role).split("_").filter(Boolean);
  return parts.map(part => part.charAt(0).toUpperCase() + part.slice(1)).join("");
}

function toggleNewPlugin(show) {
  document.getElementById("new-plugin-form").style.display = show ? "block" : "none";
}

function setStatus(msg, isError) {
  const el = document.getElementById("status");
  el.textContent = msg;
  el.style.color = isError ? "#f48771" : "#aaa";
}

async function loadFileList() {
  try {
    const resp = await fetch("/api/files");
    const data = await resp.json();
    const ul = document.getElementById("file-list");
    ul.innerHTML = "";
    fileEntries = {};
    for (const entry of data.files) {
      const name = typeof entry === "string" ? entry : entry.path;
      fileEntries[name] = entry;
      const li = document.createElement("li");
      const title = document.createElement("span");
      title.textContent = name;
      li.appendChild(title);
      if (entry.lifecycle && entry.lifecycle.scaffold_only) {
        const badge = document.createElement("span");
        badge.className = "badge";
        badge.textContent = "scaffold";
        title.appendChild(badge);
      }
      if (entry.role || entry.kind) {
        const meta = document.createElement("span");
        meta.className = "meta";
        meta.textContent = [entry.role, entry.plugin_kind, entry.kind].filter(Boolean).join(" / ");
        li.appendChild(meta);
      }
      li.addEventListener("click", () => loadFile(name));
      ul.appendChild(li);
    }
  } catch (e) {
    setStatus("Failed to load file list", true);
  }
}

async function loadFile(name) {
  setStatus("Loading " + name + " ...");
  const resp = await fetch("/api/files/" + encodeURIComponent(name));
  if (!resp.ok) {
    setStatus("Load failed: " + resp.status, true);
    return;
  }
  const content = await resp.text();
  currentFile = name;
  currentEntry = fileEntries[name] || null;
  document.getElementById("current-file").textContent = name;
  document.getElementById("save-btn").disabled = false;
  updateLifecycleButtons();
  const model = editor.getModel();
  monaco.editor.setModelLanguage(model, languageFor(name));
  editor.setValue(content);
  for (const li of document.querySelectorAll("#file-list li")) {
    li.classList.toggle("active", li.querySelector("span")?.textContent === name);
  }
  setStatus("Loaded " + content.length + " chars");
}

function updateLifecycleButtons() {
  const canLife = !!(currentEntry && currentEntry.lifecycle && currentEntry.lifecycle.editable_lifecycle);
  for (const id of ["validate-btn", "test-btn"]) {
    document.getElementById(id).disabled = !currentFile || !currentFile.endsWith(".py");
  }
  document.getElementById("export-btn").disabled = !currentFile;
  for (const id of ["duplicate-btn", "rename-btn", "archive-btn", "delete-btn"]) {
    document.getElementById(id).disabled = !canLife;
  }
}

async function exportPlugin() {
  if (!currentFile) return;
  window.location.href = "/api/plugins/export/" + encodeURIComponent(currentFile);
}

async function importPlugin() {
  const path = prompt("Local directory or .zip path under this workspace:");
  if (!path) return;
  setStatus("Importing plugin bundle...");
  const resp = await fetch("/api/plugins/import", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path }),
  });
  const data = await resp.json();
  if (!resp.ok || !data.ok) {
    setStatus("Import failed: " + (data.error || resp.status), true);
    return;
  }
  await loadFileList();
  setStatus("Imported " + (data.created || []).join(", ") + (data.warning ? ": " + data.warning : ""), !!data.warning);
}

async function saveFile() {
  if (!currentFile) return;
  const content = editor.getValue();
  setStatus("Saving...");
  const resp = await fetch("/api/files/" + encodeURIComponent(currentFile), {
    method: "POST",
    headers: { "Content-Type": "text/plain; charset=utf-8" },
    body: content,
  });
  const data = await resp.json();
  if (resp.ok && data.ok) {
    const label = data.commit_sha ? "Committed " + data.commit_sha.slice(0, 7)
      : data.warning ? "Saved, commit skipped" : "Saved";
    setStatus(label + (data.warning ? ": " + data.warning : ""), !!data.warning);
  } else {
    setStatus("Save failed: " + (data.error || resp.status), true);
  }
}

async function validateFile(smoke) {
  if (!currentFile) return;
  setStatus(smoke ? "Running smoke test..." : "Validating...");
  const resp = await fetch(smoke ? "/api/plugins/test" : "/api/plugins/validate", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      path: currentFile,
      content: smoke ? undefined : editor.getValue(),
      smoke,
    }),
  });
  const data = await resp.json();
  const checks = (data.checks || []).map(c => `${c.ok ? "OK" : "FAIL"} ${c.name}${c.detail ? ": " + c.detail : ""}`).join(" | ");
  setStatus((data.ok ? "Valid" : "Invalid") + (data.scaffold_only ? " (scaffold-only)" : "") + ": " + checks, !data.ok || data.scaffold_only);
}

async function reloadRegistries() {
  setStatus("Reloading dashboard registry...");
  const dash = await fetch("/api/plugins/reload", { method: "POST" });
  const dashData = await dash.json();
  let msg = dashData.ok ? `Dashboard reloaded ${dashData.imported.length} plugin modules` : `Dashboard reload failed: ${(dashData.errors || []).join("; ")}`;
  const dog = await fetch("/api/watchdog/reload-plugins", { method: "POST" });
  const dogData = await dog.json();
  if (dog.ok && dogData.ok) msg += `; watchdog reloaded`;
  else msg += `; watchdog reload needed/failed: ${dogData.error || (dogData.errors || []).join("; ") || dog.status}`;
  await loadFileList();
  setStatus(msg, !dashData.ok || !dog.ok || !dogData.ok);
}

async function lifecycle(action) {
  if (!currentFile) return;
  const body = { path: currentFile };
  if (action === "rename" || action === "duplicate") {
    const currentKind = currentEntry?.plugin_kind || "";
    const next = prompt(action === "rename" ? "New plugin kind:" : "Duplicate as kind:", currentKind ? currentKind + "_copy" : "");
    if (!next) return;
    body.new_kind = next.trim();
  } else if (!confirm(`${action} ${currentFile}?`)) {
    return;
  }
  setStatus(`${action}...`);
  const resp = await fetch(`/api/plugins/${action}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = await resp.json();
  if (!resp.ok || !data.ok) {
    setStatus(`${action} failed: ${data.error || resp.status}`, true);
    return;
  }
  await loadFileList();
  if (data.path) await loadFile(data.path);
  else {
    currentFile = null;
    currentEntry = null;
    document.getElementById("current-file").textContent = "(no file loaded)";
    document.getElementById("save-btn").disabled = true;
    updateLifecycleButtons();
    editor.setValue("// Select a plugin from the sidebar to edit.");
  }
  setStatus(`${action} complete${data.warning ? ": " + data.warning : ""}`, !!data.warning);
}

async function createPlugin() {
  const role = document.getElementById("new-role").value;
  const kind = document.getElementById("new-kind").value.trim();
  const className = document.getElementById("new-class").value.trim() || classNameFor(role, kind);
  const createWidget = document.getElementById("new-widget").checked;
  if (!kind) {
    setStatus("Plugin kind required", true);
    return;
  }
  setStatus("Creating plugin...");
  const resp = await fetch("/api/plugins/scaffold", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      role,
      kind,
      class_name: className,
      create_widget: createWidget,
    }),
  });
  const data = await resp.json();
  if (!resp.ok || !data.ok) {
    setStatus("Create failed: " + (data.error || resp.status), true);
    return;
  }
  await loadFileList();
  toggleNewPlugin(false);
  await loadFile(data.path);
  const label = data.commit_sha ? "Created " + data.commit_sha.slice(0, 7)
    : data.warning ? "Created, commit skipped" : "Created";
  setStatus(label + (data.warning ? ": " + data.warning : ""), !!data.warning);
}

require.config({ paths: { vs: "https://cdn.jsdelivr.net/npm/monaco-editor@0.52.0/min/vs" } });
require(["vs/editor/editor.main"], () => {
  editor = monaco.editor.create(document.getElementById("editor-container"), {
    value: "// Select a plugin from the sidebar to edit.",
    language: "python",
    theme: "vs-dark",
    automaticLayout: true,
    minimap: { enabled: false },
  });
  document.getElementById("save-btn").addEventListener("click", saveFile);
  document.getElementById("validate-btn").addEventListener("click", () => validateFile(false));
  document.getElementById("test-btn").addEventListener("click", () => validateFile(true));
  document.getElementById("reload-btn").addEventListener("click", reloadRegistries);
  document.getElementById("duplicate-btn").addEventListener("click", () => lifecycle("duplicate"));
  document.getElementById("rename-btn").addEventListener("click", () => lifecycle("rename"));
  document.getElementById("archive-btn").addEventListener("click", () => lifecycle("archive"));
  document.getElementById("delete-btn").addEventListener("click", () => lifecycle("delete"));
  document.getElementById("export-btn").addEventListener("click", exportPlugin);
  document.getElementById("import-btn").addEventListener("click", importPlugin);
  document.getElementById("new-plugin-toggle").addEventListener("click", () => toggleNewPlugin(true));
  document.getElementById("new-plugin-cancel").addEventListener("click", () => toggleNewPlugin(false));
  document.getElementById("new-plugin-create").addEventListener("click", createPlugin);
  document.getElementById("new-role").addEventListener("change", () => {
    const kind = document.getElementById("new-kind").value.trim();
    if (kind) document.getElementById("new-class").value = classNameFor(document.getElementById("new-role").value, kind);
  });
  document.getElementById("new-kind").addEventListener("input", () => {
    const kind = document.getElementById("new-kind").value.trim();
    document.getElementById("new-class").value = kind ? classNameFor(document.getElementById("new-role").value, kind) : "";
  });
  loadFileList();
});
</script>
</body>
</html>
"""
