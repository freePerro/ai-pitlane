"""The Connections page at /connections.

Doug, 2026-08-25: *"there is no visable UI for working with the ai
connections weather it be oauth or api, ect..."*

Deliberately plain: one row per connection, a coloured dot, and the two
buttons that matter. Everything on it answers a question you would otherwise
answer by reading source or exporting a variable and hoping.

The page never receives a secret. It posts one and is told "set, 51 chars"
in reply; there is no field it could render a key into, masked or otherwise.
"""
from __future__ import annotations

_CSS = r"""
html, body { margin:0; padding:0; background:#f4f7f9; color:#222;
  font-family:-apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif; }
header { background:#fff; border-bottom:1px solid #e4e7eb; padding:12px 20px;
  display:flex; align-items:center; gap:14px; }
header h1 { margin:0; font-size:1.1em; }
header a { font-size:.85em; color:#1c7ed6; text-decoration:none; }
main { padding:20px; max-width:900px; margin:0 auto; }
.card { background:#fff; border:1px solid #e4e7eb; border-radius:6px;
  padding:14px 16px; margin-bottom:12px; }
.row { display:flex; align-items:flex-start; gap:10px; }
.dot { width:10px; height:10px; border-radius:50%; margin-top:6px; flex:0 0 auto; }
.ok        { background:#2f9e44; }
.bad       { background:#e03131; }
.warn      { background:#f08c00; }
.unknown   { background:#adb5bd; }
.grow { flex:1; min-width:0; }
.name { font-weight:700; }
.muted { color:#868e96; font-size:.85em; word-break:break-all; }
.detail { font-size:.88em; margin-top:2px; }
.pill { display:inline-block; padding:1px 7px; border-radius:9px; background:#eef2f7;
  color:#456; font-size:.72em; font-weight:600; margin-right:4px; }
button { font:inherit; font-size:.82em; padding:4px 10px; border:1px solid #ced4da;
  background:#fff; border-radius:4px; cursor:pointer; }
button:hover { background:#f1f3f5; }
button.primary { border-color:#1c7ed6; color:#1c7ed6; font-weight:600; }
button:disabled { opacity:.5; cursor:default; }
input[type=password], input[type=text] { font:inherit; font-size:.85em; padding:4px 8px;
  border:1px solid #ced4da; border-radius:4px; width:320px; max-width:100%; }
.keyrow { margin-top:10px; padding-top:10px; border-top:1px dashed #e4e7eb;
  display:flex; gap:6px; align-items:center; flex-wrap:wrap; }
.note { background:#fff4e6; border-left:3px solid #f76707; padding:8px 12px;
  margin:10px 0; font-size:.88em; }
.tip  { background:#e3fafc; border-left:3px solid #1c7ed6; padding:8px 12px;
  margin:10px 0; font-size:.88em; }
code { background:#eef2f7; padding:1px 5px; border-radius:3px;
  font-family:ui-monospace, monospace; font-size:.85em; }
.actions { display:flex; gap:6px; flex:0 0 auto; }
form.add { display:none; margin-top:10px; }
form.add.open { display:block; }
form.add label { display:block; font-size:.78em; color:#666; margin:8px 0 2px; }
form.add input, form.add select { width:100%; max-width:460px; }
select { font:inherit; font-size:.85em; padding:4px 8px; border:1px solid #ced4da;
  border-radius:4px; }
.hint { font-size:.76em; color:#868e96; margin-top:2px; }
.mine { background:#e7f5ff; color:#1864ab; }
.models-wrap { margin-top:10px; padding-top:10px; border-top:1px dashed #e4e7eb; }
table.models { width:100%; border-collapse:collapse; margin-top:6px; font-size:.84em; }
table.models th { text-align:left; font-weight:600; color:#666; font-size:.9em;
  padding:4px 6px; border-bottom:1px solid #e4e7eb; white-space:nowrap; }
table.models td { padding:4px 6px; border-bottom:1px solid #f1f3f5; vertical-align:middle; }
table.models input[type=number] { width:110px; }
table.models input[type=text] { width:170px; }
table.models select { padding:2px 6px; }
.src { font-size:.74em; white-space:nowrap; }
.src.manual { color:#1864ab; } .src.probe { color:#2b8a3e; }
.src.shipped { color:#868e96; } .src.none { color:#e03131; }
"""

_JS = r"""
const DOT = { ok:'ok', logged_out:'bad', missing:'bad', unreachable:'bad',
              auth_failed:'bad', no_key:'warn', error:'bad',
              untested:'unknown', unknown:'unknown' };

function el(tag, attrs, ...kids) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === 'class') node.className = v;
    else if (k.startsWith('on')) node.addEventListener(k.slice(2), v);
    else if (v !== null && v !== undefined) node.setAttribute(k, v);
  }
  for (const kid of kids.flat()) {
    if (kid === null || kid === undefined || kid === false) continue;
    node.appendChild(typeof kid === 'string' ? document.createTextNode(kid) : kid);
  }
  return node;
}

async function api(url, body) {
  const res = await fetch(url, body ? {
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify(body),
  } : {});
  const data = await res.json().catch(() => ({ error:`HTTP ${res.status}` }));
  return { ok: res.ok, data };
}

let STATE = { connections: [], secrets: {} };
let REPOS = { github: {}, repositories: [] };

function say(card, message, good) {
  const old = card.querySelector('.say');
  if (old) old.remove();
  card.appendChild(el('div', {
    class:'say detail', style:`margin-top:8px;color:${good ? '#2b8a3e' : '#c92a2a'}`,
  }, message));
}

async function testOne(conn, card, button) {
  button.disabled = true; button.textContent = 'Testing…';
  const { data } = await api('/api/connections/test', { id: conn.id });
  button.disabled = false; button.textContent = 'Test';
  if (data.error) { say(card, data.error, false); return; }
  Object.assign(conn, data);
  render();
}

async function saveKey(conn, card, input) {
  if (!input.value.trim()) { say(card, 'Nothing to save.', false); return; }
  const { data } = await api('/api/connections/secret',
    { name: conn.key.key_var, value: input.value });
  // Clear it from the DOM the moment it has been sent, so it is not sitting
  // in a form for the next person at this screen.
  input.value = '';
  if (data.error) { say(card, data.error, false); return; }
  STATE.secrets = data.secrets;
  await load();
}

async function clearKey(conn, card) {
  if (!window.confirm(`Forget ${conn.key.key_var}?`)) return;
  const { data } = await api('/api/connections/secret/clear',
    { name: conn.key.key_var });
  if (data.error) { say(card, data.error, false); return; }
  STATE.secrets = data.secrets;
  await load();
  const again = document.querySelector(`[data-conn="${CSS.escape(conn.id)}"]`);
  if (again) say(again, data.next, true);
}

async function login(conn, card, button) {
  button.disabled = true; button.textContent = 'Opening…';
  const { data } = await api('/api/connections/login', { id: conn.id });
  button.disabled = false; button.textContent = 'Log in';
  if (data.error) { say(card, `${data.error} — run: ${data.command}`, false); return; }
  say(card, data.ok ? data.detail : `${data.detail}  ${data.command}`, !!data.ok);
}

// ── model profiles ────────────────────────────────────────────
// The context window each alias runs at is a fact about the server (KV
// cache), not the graph. Local nodes read it to budget max_tokens before
// every call; an unknown window means the budget is off for that alias.

const THINKING = ['', 'off', 'low', 'medium', 'high'];
const SRC_TEXT = { manual:'set by you', probe:'read from the server',
                   shipped:'shipped default', none:'unknown — budget off' };

function modelRow(conn, card, alias, prof, isNew) {
  const suffix = isNew ? `new-${conn.id}` : `${conn.id}-${alias}`;
  const name = isNew
    ? el('input', { type:'text', placeholder:'model alias, as the server names it',
                    'data-testid':`model-alias-${conn.id}` })
    : el('code', {}, alias);
  const win = el('input', { type:'number', min:'0', step:'1024', placeholder:'tokens',
                            'data-testid':`model-window-${suffix}` });
  if (prof.context_window) win.value = String(prof.context_window);
  const think = el('select', { 'data-testid':`model-thinking-${suffix}` },
    THINKING.map(t => el('option', { value:t }, t || '(no opinion)')));
  think.value = prof.thinking || '';
  const noSamp = el('input', { type:'checkbox', 'data-testid':`model-nosamp-${suffix}` });
  noSamp.checked = !!prof.no_sampling_params;

  const save = el('button', { class:'primary', 'data-testid':`model-save-${suffix}` }, 'Save');
  save.addEventListener('click', async () => {
    const model = isNew ? name.value.trim() : alias;
    if (!model) { say(card, 'Give the model an alias first.', false); return; }
    const body = { endpoint: conn.id, model, thinking: think.value,
                   no_sampling_params: noSamp.checked };
    if (win.value.trim() !== '') body.context_window = win.value.trim();
    save.disabled = true;
    const { data } = await api('/api/connections/models', body);
    save.disabled = false;
    if (data.error) { say(card, data.error, false); return; }
    conn.model_profiles = Object.assign({}, conn.model_profiles, data.model_profiles);
    render();
    const again = document.querySelector(`[data-conn="${CSS.escape(conn.id)}"]`);
    if (again) say(again, data.next, true);
  });

  const actions = [save];
  if (!isNew && prof.stored) {
    const forget = el('button', { 'data-testid':`model-forget-${suffix}` }, 'Forget');
    forget.addEventListener('click', async () => {
      const { data } = await api('/api/connections/models/remove',
        { endpoint: conn.id, model: alias });
      if (data.error) { say(card, data.error, false); return; }
      await load();
    });
    actions.push(forget);
  }
  return el('tr', { 'data-model': alias || '' },
    el('td', {}, name),
    el('td', {}, win),
    el('td', {}, think),
    el('td', {}, noSamp),
    el('td', {}, el('span', { class:`src ${prof.source || 'none'}` },
      isNew ? '' : (SRC_TEXT[prof.source] || prof.source || ''))),
    el('td', {}, el('div', { class:'actions' }, actions)));
}

function renderModels(conn, card) {
  const profiles = conn.model_profiles || {};
  const aliases = Object.keys(profiles);
  const rows = aliases.map(a => modelRow(conn, card, a, profiles[a], false));
  rows.push(modelRow(conn, card, '',
    { context_window:0, thinking:'', no_sampling_params:false, source:'none' }, true));
  const known = aliases.filter(a => profiles[a].context_window > 0).length;
  const summary = aliases.length
    ? `${known} of ${aliases.length} window${aliases.length > 1 ? 's' : ''} known.`
    : 'No aliases yet.';
  return el('div', { class:'models-wrap', 'data-testid':`models-${conn.id}` },
    el('div', { class:'muted' },
      'Model profiles — the context window each alias runs at. Local nodes '
      + 'budget max_tokens against it before every call; an unknown window '
      + 'turns the budget off. Test fills it in when the server reports '
      + 'max_model_len, and never overwrites what you typed. ' + summary),
    el('table', { class:'models' },
      el('thead', {}, el('tr', {},
        ['model', 'context window', 'thinking', 'no sampling params', 'source', '']
          .map(h => el('th', {}, h)))),
      el('tbody', {}, rows)));
}

function renderConnection(conn) {
  const card = el('div', { class:'card', 'data-conn': conn.id });
  const testBtn = el('button', { 'data-testid':`test-${conn.id}` }, 'Test');
  testBtn.addEventListener('click', () => testOne(conn, card, testBtn));

  const actions = [testBtn];
  if (conn.added_by_you) {
    const remove = el('button', { 'data-testid':`remove-${conn.connection_id}` }, 'Remove');
    remove.addEventListener('click', async () => {
      if (!window.confirm(`Remove ${conn.label}? Any stored key is kept.`)) return;
      const { data } = await api('/api/connections/remove', { id: conn.connection_id });
      if (data.error) { say(card, data.error, false); return; }
      await load();
    });
    actions.push(remove);
  }
  if (conn.can_login) {
    const loginBtn = el('button', {
      class: conn.state === 'ok' ? '' : 'primary',
      'data-testid':`login-${conn.id}`,
    }, 'Log in');
    loginBtn.addEventListener('click', () => login(conn, card, loginBtn));
    actions.push(loginBtn);
  }

  card.appendChild(el('div', { class:'row' },
    el('div', { class:`dot ${DOT[conn.state] || 'unknown'}` }),
    el('div', { class:'grow' },
      el('div', { class:'name' }, conn.label,
        el('span', { class:'pill', style:'margin-left:8px' }, conn.kind.toUpperCase()),
        conn.added_by_you ? el('span', { class:'pill mine' }, 'ADDED BY YOU') : null,
        conn.model ? el('span', { class:'pill' }, conn.model) : null),
      el('div', { class:'muted' }, conn.target),
      el('div', { class:'detail' }, conn.summary,
        conn.detail ? el('span', { class:'muted' }, ' — ' + conn.detail) : null),
      el('div', { class:'muted', style:'margin-top:4px' },
        conn.auth,
        conn.projects && conn.projects.length
          ? ` · used by ${conn.projects.join(', ')}`
          : (conn.used_by.length ? ` · ${conn.used_by.length} plugin(s), no project uses them` : '')),
    ),
    el('div', { class:'actions' }, actions),
  ));

  // The model table only on HTTP endpoints: a CLI vendor manages its own
  // context, and there is nothing to budget against.
  if (conn.kind === 'http') card.appendChild(renderModels(conn, card));

  // A key field only where a key is the thing that would fix it.
  if (conn.key && conn.key.needs_key) {
    const input = el('input', {
      type:'password', placeholder:`paste ${conn.key.key_var}`,
      autocomplete:'off', 'data-testid':`key-${conn.id}`,
    });
    const save = el('button', { class:'primary' }, 'Save');
    save.addEventListener('click', () => saveKey(conn, card, input));
    const kids = [
      el('span', { class:'muted' }, conn.key.detail), input, save,
    ];
    if (conn.key.set) {
      const forget = el('button', {}, 'Forget');
      forget.addEventListener('click', () => clearKey(conn, card));
      kids.push(forget);
    }
    card.appendChild(el('div', { class:'keyrow' }, kids));
  }
  return card;
}

function render() {
  const list = document.getElementById('list');
  list.textContent = '';
  const broken = STATE.connections.filter(c => DOT[c.state] === 'bad').length;
  const banner = document.getElementById('banner');
  banner.textContent = '';
  if (broken) {
    banner.appendChild(el('div', { class:'note' },
      `${broken} connection${broken > 1 ? 's are' : ' is'} not working. `
      + `Nodes that depend on ${broken > 1 ? 'them' : 'it'} will fail at run time.`));
  }
  for (const conn of STATE.connections) list.appendChild(renderConnection(conn));

  const addCard = el('div', { class:'card', id:'add-card' });
  const toggle = el('button', { class:'primary', 'data-testid':'add-connection' },
    '+ Add connection');
  const form = renderAddForm();
  toggle.addEventListener('click', () => {
    form.classList.toggle('open');
    toggle.textContent = form.classList.contains('open')
      ? 'Cancel' : '+ Add connection';
  });
  addCard.appendChild(el('div', { class:'row' },
    el('div', { class:'grow' },
      el('div', { class:'name' }, 'Add another AI'),
      el('div', { class:'muted' },
        'Anything that speaks the OpenAI chat-completions API. It appears in '
        + "every node's endpoint dropdown once added.")),
    el('div', { class:'actions' }, toggle)));
  addCard.appendChild(form);
  list.appendChild(addCard);

  const s = STATE.secrets || {};
  document.getElementById('store').textContent = s.exists
    ? `${s.count} key(s) stored in ${s.path} (mode ${s.mode})`
    : `No keys stored yet. They would go in ${s.path || '~/.config/ai-pitlane/secrets.env'}.`;
  const warn = document.getElementById('store-warn');
  warn.textContent = (s.exists && !s.secure)
    ? 'That file is readable by other users on this machine — chmod 600 it.' : '';
}

function renderAddForm() {
  const providers = STATE.providers || [];
  const form = el('form', { class:'add', id:'add-form' });
  const pick = el('select', { 'data-testid':'provider' },
    el('option', { value:'' }, 'Choose a provider…'),
    providers.map(p => el('option', { value:p.id }, `${p.label}${p.hint ? ' — ' + p.hint : ''}`)),
    el('option', { value:'__custom' }, 'Anything else (OpenAI-compatible)…'));

  const name = el('input', { type:'text', 'data-testid':'add-label', placeholder:'Name' });
  const url = el('input', { type:'text', 'data-testid':'add-url',
    placeholder:'https://api.example.com/v1' });
  const keyVar = el('input', { type:'text', 'data-testid':'add-keyvar',
    placeholder:'EXAMPLE_API_KEY (leave blank for a local server)' });
  const key = el('input', { type:'password', 'data-testid':'add-key',
    autocomplete:'off', placeholder:'paste the key (optional — you can add it later)' });
  const model = el('input', { type:'text', 'data-testid':'add-model',
    placeholder:'default model (optional)' });

  pick.addEventListener('change', () => {
    const chosen = providers.find(p => p.id === pick.value);
    if (!chosen) return;
    // Prefilled from a base URL verified against the provider's own API,
    // so the commonest way to get this wrong is removed.
    name.value = chosen.label;
    url.value = chosen.base_url;
    keyVar.value = chosen.api_key_env || '';
  });

  const submit = el('button', { class:'primary', type:'submit',
    'data-testid':'add-submit' }, 'Add connection');
  form.addEventListener('submit', async ev => {
    ev.preventDefault();
    submit.disabled = true;
    const { data } = await api('/api/connections/add', {
      label: name.value, base_url: url.value,
      api_key_env: keyVar.value, key: key.value, model: model.value,
    });
    submit.disabled = false;
    key.value = '';                       // never leave a key sitting in the DOM
    const card = document.getElementById('add-card');
    if (data.error) { say(card, data.error, false); return; }
    form.classList.remove('open');
    form.reset();
    await load();
    say(document.getElementById('add-card'), data.next, true);
  });

  form.appendChild(el('label', {}, 'Provider'));
  form.appendChild(pick);
  form.appendChild(el('div', { class:'hint' },
    'Base URLs for the listed providers were checked against their own APIs. '
    + 'Anything OpenAI-compatible works — pick the last option and paste a URL.'));
  form.appendChild(el('label', {}, 'Name'));
  form.appendChild(name);
  form.appendChild(el('label', {}, 'Base URL'));
  form.appendChild(url);
  form.appendChild(el('div', { class:'hint' },
    'The base, not the full path — /chat/completions is added for you.'));
  form.appendChild(el('label', {}, 'Key variable'));
  form.appendChild(keyVar);
  form.appendChild(el('label', {}, 'API key'));
  form.appendChild(key);
  form.appendChild(el('div', { class:'hint' },
    'Stored outside the repo, mode 600, and never shown again.'));
  form.appendChild(el('label', {}, 'Default model'));
  form.appendChild(model);
  form.appendChild(el('div', { style:'margin-top:10px' }, submit));
  return form;
}

// ── repositories ──────────────────────────────────────────────
// Committing into another repo already worked; nothing remembered WHICH
// repos, or could say whether one had a remote you could push to.

const REPO_DOT = { ok:'ok', clean:'ok', ahead:'warn', dirty:'warn',
                   no_remote:'warn', missing:'bad', not_git:'bad',
                   auth_failed:'bad', unreachable:'bad', error:'bad' };

async function loadRepos() {
  const { data } = await api('/api/repositories');
  REPOS = data.error ? { github:{ state:'unknown', summary:data.error },
                         repositories:[] } : data;
  renderRepos();
}

async function testRepo(repo, card, button) {
  button.disabled = true; button.textContent = 'Testing…';
  const { data } = await api('/api/repositories/test', { id: repo.id });
  button.disabled = false; button.textContent = 'Test';
  if (data.error) { say(card, data.error, false); return; }
  Object.assign(repo, data);
  renderRepos();
  say(document.querySelector(`[data-repo="${CSS.escape(repo.id)}"]`),
      `${data.summary}${data.detail ? ' — ' + data.detail : ''}`,
      data.state === 'ok');
}

function renderRepo(repo) {
  const card = el('div', { class:'card', 'data-repo': repo.id });
  const test = el('button', { 'data-testid':`test-repo-${repo.id}` }, 'Test');
  test.addEventListener('click', () => testRepo(repo, card, test));
  const forget = el('button', { 'data-testid':`forget-repo-${repo.id}` }, 'Forget');
  forget.addEventListener('click', async () => {
    if (!window.confirm(
      `Forget ${repo.label}?\n\nNothing on disk is deleted — this only `
      + `removes it from the list.`)) return;
    const { data } = await api('/api/repositories/remove', { id: repo.id });
    if (data.error) { say(card, data.error, false); return; }
    await loadRepos();
  });

  const facts = [repo.branch, repo.dirty === false ? 'clean' : null,
                 repo.ahead ? `${repo.ahead} ahead` : null,
                 repo.behind ? `${repo.behind} behind` : null]
                .filter(Boolean).join(' · ');

  card.appendChild(el('div', { class:'row' },
    el('div', { class:`dot ${REPO_DOT[repo.state] || 'unknown'}` }),
    el('div', { class:'grow' },
      el('div', { class:'name' }, repo.label,
        facts ? el('span', { class:'pill', style:'margin-left:8px' }, facts) : null),
      el('div', { class:'muted' }, repo.path),
      el('div', { class:'detail' }, repo.summary),
      el('div', { class:'muted', style:'margin-top:4px' },
        repo.remote || 'no origin remote')),
    el('div', { class:'actions' }, test, forget)));
  return card;
}

function renderRepos() {
  const host = document.getElementById('repos');
  host.textContent = '';
  const gh = REPOS.github || {};

  const loginBtn = el('button', {
    class: gh.state === 'ok' ? '' : 'primary', 'data-testid':'gh-login',
  }, 'Log in');
  const ghCard = el('div', { class:'card', 'data-repo':'github' });
  loginBtn.addEventListener('click', async () => {
    loginBtn.disabled = true;
    const { data } = await api('/api/connections/login', { id:'github' });
    loginBtn.disabled = false;
    say(ghCard, data.error
      ? `${data.error} — run: ${data.command}`
      : (data.ok ? data.detail : `${data.detail}  ${data.command}`), !!data.ok);
  });
  ghCard.appendChild(el('div', { class:'row' },
    el('div', { class:`dot ${DOT[gh.state] || 'unknown'}` }),
    el('div', { class:'grow' },
      el('div', { class:'name' }, 'GitHub',
        el('span', { class:'pill', style:'margin-left:8px' }, 'CLI')),
      el('div', { class:'muted' }, 'gh'),
      el('div', { class:'detail' }, gh.summary || '',
        gh.detail ? el('span', { class:'muted' }, ' — ' + gh.detail) : null),
      // A logged-in gh and a git that cannot reach it are two different
      // problems with one symptom, so both are stated.
      el('div', { class:'muted', style:'margin-top:4px' }, gh.git_helper || '')),
    el('div', { class:'actions' }, loginBtn)));
  host.appendChild(ghCard);

  for (const repo of (REPOS.repositories || [])) host.appendChild(renderRepo(repo));

  const addCard = el('div', { class:'card', id:'repo-add-card' });
  const pathInput = el('input', { type:'text', 'data-testid':'repo-path',
    placeholder:'/home/you/some-repo', style:'width:340px' });
  const addBtn = el('button', { class:'primary', 'data-testid':'add-repo' }, 'Register');
  addBtn.addEventListener('click', async () => {
    const { data } = await api('/api/repositories/add', { path: pathInput.value });
    if (data.error) { say(addCard, data.error, false); return; }
    pathInput.value = '';
    await loadRepos();
    say(document.getElementById('repo-add-card'), data.next, true);
  });
  const cloneBtn = el('button', { 'data-testid':'clone-repo' }, 'Clone from GitHub…');
  cloneBtn.addEventListener('click', () => cloneFlow(addCard));

  addCard.appendChild(el('div', { class:'row' },
    el('div', { class:'grow' },
      el('div', { class:'name' }, 'Add a repository'),
      el('div', { class:'muted' },
        'A registered repo is offered wherever a repo_path is set, so you '
        + 'pick it instead of retyping a path.')),
    el('div', { class:'actions' }, cloneBtn)));
  addCard.appendChild(el('div', { class:'keyrow' }, pathInput, addBtn));
  host.appendChild(addCard);
}

async function cloneFlow(card) {
  const { data } = await api('/api/repositories/github');
  if (data.error) { say(card, data.error, false); return; }
  const names = (data.repositories || []).map(r =>
    `${r.full_name}${r.private ? ' (private)' : ''}`);
  const choice = window.prompt(
    'Clone which repository?\n\n' + names.slice(0, 30).join('\n')
    + '\n\nType the owner/name:', '');
  if (!choice) return;
  const parent = window.prompt('Clone into which directory?',
    '/home/' + (document.body.dataset.user || 'doug') + '/Desktop');
  if (!parent) return;
  say(card, 'Cloning…', true);
  const res = await api('/api/repositories/clone',
    { full_name: choice.trim(), parent: parent.trim() });
  if (res.data.error) { say(card, res.data.error, false); return; }
  await loadRepos();
  say(document.getElementById('repo-add-card'), res.data.next, true);
}

async function load() {
  const { data } = await api('/api/connections');
  if (data.error) {
    document.getElementById('list').textContent = data.error;
    return;
  }
  STATE = data;
  render();
}

async function testAll() {
  const button = document.getElementById('test-all');
  button.disabled = true; button.textContent = 'Testing…';
  for (const conn of STATE.connections) {
    const { data } = await api('/api/connections/test', { id: conn.id });
    if (!data.error) Object.assign(conn, data);
    render();
  }
  button.disabled = false; button.textContent = 'Test all';
}

document.addEventListener('DOMContentLoaded', () => {
  document.getElementById('test-all').addEventListener('click', testAll);
  load();
  loadRepos();
});
"""

_BODY = r"""
<header>
  <h1>🔌 Connections</h1>
  <a href="/">← Back to graph</a>
  <a href="/help/concepts/vendors">Vendors</a>
  <a href="/help/reference/plugins">Plugin reference</a>
  <span style="flex:1"></span>
  <button id="test-all" data-testid="test-all">Test all</button>
</header>
<main>
  <div class="tip">
    A node fails at run time if the thing it talks to is not there. This page
    is where you find that out first. <strong>Untested</strong> means exactly
    that — nothing is assumed to work until it answers.
  </div>
  <div id="banner"></div>
  <div id="list">Loading…</div>
  <h2 style="font-size:1em;margin:22px 0 8px">Repositories</h2>
  <div class="tip">
    Where work gets committed and pushed. GitHub credentials stay with
    <code>gh</code> — this asks it what it knows and never holds a token.
    Forgetting a repository never deletes anything on disk.
  </div>
  <div id="repos">Loading…</div>

  <div class="card">
    <div class="name">Stored keys</div>
    <div class="muted" id="store"></div>
    <div class="detail" style="color:#c92a2a" id="store-warn"></div>
    <div class="muted" style="margin-top:6px">
      Keys are written outside the repository, mode 600, and applied to this
      process immediately — no restart. A stored key is never shown again,
      not even masked. A variable exported in the shell that started the
      dashboard wins over a stored one.
    </div>
  </div>
</main>
"""


def render_connections_page() -> tuple[int, dict, bytes]:
    """GET /connections — the page. All state comes from /api/connections."""
    html = (
        "<!DOCTYPE html>\n"
        '<html lang="en"><head><meta charset="utf-8">'
        "<title>Connections — Orchestrator</title>"
        f"<style>{_CSS}</style></head><body>"
        f"{_BODY}"
        f"<script>{_JS}</script>"
        "</body></html>"
    )
    body = html.encode("utf-8")
    return 200, {
        "Content-Type": "text/html; charset=utf-8",
        "Content-Length": str(len(body)),
    }, body
