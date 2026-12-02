// Shared browser/desktop command surface. No AI parser and no shell dispatch.
(() => {
  'use strict';
  const COMMANDS = [
    ['chat', '/chat', 'Start a distinct chat, with optional topic and document context'],
    ['run', '/run', 'Run a named existing worker once using Run now'],
    ['board', '/refresh board', 'Ask the Assistant worker to refresh the board'],
    ['project', '/refresh project', 'Refresh a project’s derived status from its sources'],
    ['skill', '/skill', 'Explicitly invoke an installed, workspace or user skill once'],
    ['open', '/open', 'Open a page, project or workspace document without AI'],
    ['help', '/help', 'Commands, keyboard help and examples'],
  ];
  const PAGES = [
    ['Assistant', '/assistant'], ['Workspace', '/workspace'], ['Workers', '/runner'],
    ['Office', '/office'], ['Pulse', '/pulse'], ['Settings', '/settings'],
  ].map(([name, path]) => ({name, path, kind: 'Page'}));
  let dialog, search, list, status, detail, cancel, back, origin;
  let rows = [], visible = [], index = 0, stage = 'commands', chosen, catalogue;
  let generation = 0, busy = false, activated = false, pollTimer;
  const el = (tag, text, cls) => {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  };
  function editable(target) {
    return Boolean(target?.closest('input, textarea, select, [contenteditable]:not([contenteditable="false"]), [role="textbox"]'));
  }
  async function json(url, options) {
    const response = await fetch(url, options);
    const value = await response.json();
    if (!response.ok) throw Error(value.error || 'Request failed. Open Settings or try again.');
    return value;
  }
  function dismiss() {
    generation++; clearTimeout(pollTimer); busy = false;
    dialog.close();
    const target = origin?.isConnected ? origin : document.querySelector('[data-command-button]');
    target?.focus();
  }
  function makeDialog() {
    dialog = el('dialog', '', 'command-dialog card');
    dialog.setAttribute('aria-labelledby', 'command-title');
    const header = el('div', '', 'card-header d-flex justify-content-between');
    const title = el('h2', 'Commands', 'card-title'); title.id = 'command-title';
    cancel = el('button', 'Cancel', 'btn btn-sm btn-ghost-secondary'); cancel.type = 'button';
    cancel.onclick = dismiss; header.append(title, cancel);
    const body = el('div', '', 'card-body');
    const label = el('label', 'Find a command or target', 'form-label'); label.htmlFor = 'command-search';
    search = el('input', '', 'form-control'); search.id = 'command-search';
    search.type = 'search'; search.autocomplete = 'off'; search.setAttribute('role', 'combobox');
    search.setAttribute('aria-controls', 'command-options'); search.setAttribute('aria-expanded', 'true');
    search.setAttribute('aria-autocomplete', 'list');
    list = el('div', '', 'list-group list-group-flush command-options'); list.id = 'command-options'; list.setAttribute('role', 'listbox');
    list.setAttribute('aria-label', 'Commands and targets');
    status = el('p', '', 'text-secondary mt-2'); status.setAttribute('role', 'status'); status.setAttribute('aria-live', 'polite');
    detail = el('div');
    back = el('button', 'Back to commands', 'btn btn-sm btn-ghost-secondary'); back.type = 'button';
    back.onclick = () => { if (!busy) showCommands(); };
    const hint = el('p', '↑/↓ choose · Enter select · Escape cancel. In chat, Escape then Send keeps slash-prefixed text literal.', 'text-secondary small mt-2');
    body.append(label, search, list, status, detail, back, hint); dialog.append(header, body); document.body.append(dialog);
    search.addEventListener('input', render);
    search.addEventListener('keydown', event => {
      if (event.isComposing) return;
      if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        event.preventDefault(); index = (index + (event.key === 'ArrowDown' ? 1 : -1) + visible.length) % (visible.length || 1); highlight();
      } else if (event.key === 'Enter') { event.preventDefault(); visible[index]?.select(); }
    });
    dialog.addEventListener('keydown', event => {
      if (event.key === 'Escape' && !event.isComposing) { event.preventDefault(); dismiss(); }
    });
    dialog.addEventListener('cancel', event => { event.preventDefault(); dismiss(); });
  }
  function highlight() {
    list.querySelectorAll('[role="option"]').forEach((node, i) => {
      node.setAttribute('aria-selected', String(i === index));
      node.classList.toggle('active', i === index);
    });
    const current = list.children[index];
    if (current) { search.setAttribute('aria-activedescendant', current.id); current.scrollIntoView({block: 'nearest'}); }
    else search.removeAttribute('aria-activedescendant');
  }
  function render() {
    const query = search.value.toLowerCase().trim().replace(/^\//, '');
    visible = rows.filter(row => (row.name + ' ' + row.description).toLowerCase().replace(/^\//, '').includes(query));
    index = 0; list.replaceChildren();
    visible.forEach((row, i) => {
      const option = el('button', '', 'list-group-item list-group-item-action text-start'); option.type = 'button';
      option.id = 'command-option-' + i; option.setAttribute('role', 'option'); option.tabIndex = -1;
      option.append(el('strong', row.name), el('small', row.description, 'd-block text-secondary'));
      option.onclick = row.select; list.append(option);
    });
    highlight();
    status.textContent = visible.length ? '' : 'No matching target. Clear the filter or go back.';
  }
  function setRows(next, filter = '') {
    rows = next; search.hidden = false; list.hidden = false; detail.replaceChildren();
    search.value = filter; search.disabled = false; search.setAttribute('aria-expanded', 'true'); render(); search.focus();
  }
  function showCommands(filter = '') {
    generation++; clearTimeout(pollTimer); stage = 'commands'; chosen = null; busy = false; activated = false;
    back.hidden = true; back.disabled = false;
    setRows(COMMANDS.map(([id, name, description]) => ({name, description, select: () => chooseCommand(id)})), filter);
  }
  function open(filter = '', from = document.activeElement) {
    if (!dialog) makeDialog();
    if (dialog.open) return;
    origin = from; catalogue = null; showCommands(filter); dialog.showModal(); search.focus();
  }
  function pageURL(target) {
    return target.kind === 'Page' ? target.path : '/document?' + new URLSearchParams({path: target.path});
  }
  function go(url) {
    if (activated) return;
    activated = true; location.assign(url);
  }
  function confirmView(title, description, action, {task = false, context = false, initial = ''} = {}) {
    search.hidden = true; list.hidden = true; search.setAttribute('aria-expanded', 'false'); search.removeAttribute('aria-activedescendant');
    detail.replaceChildren(el('h3', title, 'h4'), el('p', description)); status.textContent = '';
    let input, contextSelect;
    if (task) {
      const label = el('label', 'Task or context', 'form-label'); label.htmlFor = 'command-task';
      input = el('textarea', '', 'form-control mb-3'); input.id = 'command-task'; input.rows = 4; input.maxLength = 16000; input.value = initial;
      detail.append(label, input);
    }
    if (context) {
      const label = el('label', 'Optional project or document context', 'form-label'); label.htmlFor = 'command-context';
      contextSelect = el('select', '', 'form-select mb-3'); contextSelect.id = 'command-context';
      const none = el('option', 'No document context'); none.value = ''; contextSelect.append(none);
      (catalogue?.documents || []).forEach(target => {
        const option = el('option', target.name + ' — ' + target.path); option.value = target.path; contextSelect.append(option);
      });
      detail.append(label, contextSelect);
    }
    const run = el('button', title, 'btn btn-primary'); run.type = 'button';
    run.onclick = async () => {
      if (busy || activated) return;
      const text = input?.value.trim() || '';
      if (task && chosen !== 'chat' && !text) { status.textContent = 'Provide a task or context before invoking.'; input.focus(); return; }
      const token = generation;
      busy = true; run.disabled = true; back.disabled = true; status.textContent = 'Starting…';
      try { await action(text, contextSelect?.value, token); }
      catch (error) { if (token === generation) status.textContent = error.message; }
      finally {
        if (token === generation) { busy = false; back.disabled = false; if (!activated) run.disabled = false; }
      }
    };
    detail.append(run); (input || run).focus();
  }
  async function startChat(message, options) {
    const payload = {message, ...options};
    // The Assistant adapter creates a distinct ID and preserves the old composer draft.
    if (window.roostaCommandChat) {
      if (window.roostaCommandChat(payload) === false) throw Error('Keep or discard your document edit first. Your command has not run.');
      activated = true; dismiss(); return;
    }
    const key = 'roosta-command-' + [...crypto.getRandomValues(new Uint8Array(16))].map(b => b.toString(16).padStart(2, '0')).join('');
    sessionStorage.setItem(key, JSON.stringify(payload));
    go('/assistant?' + new URLSearchParams({command: key}));
  }
  async function monitor(taskId, token) {
    if (!dialog.open || token !== generation) return;
    try {
      const state = await json('/api/tasks/' + encodeURIComponent(taskId));
      if (token !== generation || !dialog.open) return;
      status.textContent = (state.queued && state.status !== 'running' ? 'queued' : state.status) +
        (state.last_error ? ': ' + state.last_error : '') + (state.last_output?.summary ? ' — ' + state.last_output.summary : '');
    } catch (error) { if (token === generation) status.textContent = error.message; }
    if (token === generation && dialog.open) pollTimer = setTimeout(() => monitor(taskId, token), 2000);
  }
  function workerPreview(worker, board = false) {
    const id = board ? 'assistant' : worker.id;
    const state = worker.queued && worker.status !== 'running' ? 'queued' : worker.status || 'idle';
    confirmView(board ? 'Refresh board' : 'Run ' + (worker.name || id),
      `Worker: ${worker.name || id} · Skill: ${worker.skill || 'assistant'} · ${state}. ` +
      'Uses its existing Run now permissions and queue. Repeated activation will not start duplicate work.', async (_text, _path, token) => {
        const out = await json(board ? '/api/board/refresh' : '/api/tasks/' + encodeURIComponent(id) + '/run', {method: 'POST'});
        if (token !== generation) return;
        activated = true; status.textContent = out.status || 'queued';
        const link = el('a', 'View worker and latest result', 'btn btn-sm mt-2'); link.href = '/runner?task=' + encodeURIComponent(id); detail.append(link);
        monitor(id, token);
      });
  }
  async function chooseCommand(id) {
    if (busy) return;
    chosen = id; stage = id; back.hidden = false; activated = false;
    const token = ++generation;
    if (id === 'help') {
      confirmView('Command help', 'Local navigation needs no AI. /chat starts a distinct conversation; /run uses an existing worker; /refresh board uses Assistant; /refresh project uses project-refresh; /skill runs a selected skill once without a schedule. External writes still require approval. Examples: /run → pick a named worker; /skill → choose source → enter task → Invoke.', () => { showCommands(); });
      return;
    }
    // Local page destinations remain available even if the catalogue cannot be loaded.
    if (id === 'open') setRows(PAGES.map(target => ({name: target.name, description: 'Page · ' + target.path, select: () => go(target.path)})));
    else { status.textContent = 'Loading targets…'; search.disabled = true; }
    let data;
    try { data = catalogue || await json('/api/commands/targets'); }
    catch (error) {
      if (token !== generation || !dialog.open) return;
      if (id === 'chat') { chatPreview(); return; }
      status.textContent = error.message + (id === 'open' ? ' Built-in pages are still available.' : ' Go back and try again.'); search.disabled = false; return;
    }
    if (token !== generation || !dialog.open) return;
    catalogue = data;
    if (id === 'chat') { chatPreview(); return; }
    if (id === 'board') {
      const worker = data.workers.find(w => w.id === 'assistant');
      if (!worker) { status.textContent = 'Assistant worker is not configured. Configure it in Workers first.'; search.disabled = false; return; }
      workerPreview(worker, true); return;
    }
    const choices = id === 'run' ? data.workers : id === 'skill' ? data.skills : id === 'project' ? data.projects : [...PAGES, ...data.projects, ...data.documents.filter(d => !data.projects.some(p => p.path === d.path))];
    setRows(choices.map(target => ({
      name: target.name || target.id,
      description: id === 'run' ? `Skill: ${target.skill} · ${target.queued ? 'queued' : target.status} · ${target.id}` :
        id === 'skill' ? `${target.source} · ${target.path}${target.preferred ? ' · normal precedence' : ' · explicit choice'} — ${target.description}` : `${target.kind} · ${target.path}`,
      select: () => {
        if (id === 'run') workerPreview(target);
        else if (id === 'open') go(pageURL(target));
        else if (id === 'skill') confirmView('Invoke ' + target.name,
          `${target.source} · ${target.path}. Runs once in a new chat with normal actor permissions and approval; no schedule is created.`,
          text => startChat(text, {skill: target}), {task: true});
        else confirmView('Refresh ' + target.name,
          `Owner: ${target.owner}. Scope: read ${target.path} and its explicitly linked sources; write derived overview/status and evidence to ${target.output} only. Preserve README and authored notes. No other workers run. AI is required.`,
          text => startChat(text, {invocation: {project: target.path}}), {task: true, initial: 'Refresh this project from its linked sources and report any unavailable or stale evidence.'});
      },
    })));
  }
  function chatPreview() {
    confirmView('Start new chat', 'A distinct conversation, never merged by project. The topic is a draft, not sent until you press Send in the chat. Context is optional.',
      (text, path) => startChat(text, {contextPath: path, send: false}), {task: true, context: true});
  }
  function ready() {
    const tools = document.querySelector('.workspace-tools');
    if (tools && !tools.querySelector('[data-command-button]')) {
      const button = el('button', 'Commands /', 'btn btn-sm btn-ghost-secondary'); button.type = 'button';
      button.dataset.commandButton = ''; button.setAttribute('aria-haspopup', 'dialog'); button.setAttribute('aria-label', 'Open commands');
      button.onclick = () => open('', button); tools.prepend(button);
    }
    document.addEventListener('keydown', event => {
      if (event.key !== '/' || event.isComposing || event.ctrlKey || event.metaKey || event.altKey || editable(event.target) || document.querySelector('dialog[open]')) return;
      event.preventDefault(); open('', event.target);
    });
    window.dispatchEvent(new Event('roosta-commands-ready'));
  }
  // Inline skill picking is separate from the global command dialog. Bindings are per draft,
  // not inferred from message text; a dismissed slash is always ordinary text.
  const bindings = new Map(), controllers = new WeakMap();
  let pickerId = 0;
  function attachSkillComposer(input, draft) {
    if (controllers.has(input)) return controllers.get(input);
    const storageKey = 'assistant-skill:' + draft;
    if (!bindings.has(draft)) {
      try {
        const saved = JSON.parse(sessionStorage.getItem(storageKey));
        if (saved && (typeof saved.project === 'string' || ['id', 'name', 'source', 'path'].every(key => typeof saved[key] === 'string'))) bindings.set(draft, saved);
      } catch {}
    }
    function clearBinding() {
      bindings.delete(draft);
      try { sessionStorage.removeItem(storageKey); } catch {}
    }
    const panel = el('div', '', 'skill-composer'); panel.hidden = true;
    const visibility = new MutationObserver(() => { if (input.hidden) close(); syncPanel(); });
    visibility.observe(input, {attributes: true, attributeFilter: ['hidden']});
    const bound = el('div', '', 'mb-2');
    const options = el('div', '', 'list-group skill-options');
    options.id = 'skill-options-' + ++pickerId; options.setAttribute('role', 'listbox');
    options.setAttribute('aria-label', 'Skill suggestions');
    const notice = el('div', '', 'text-secondary small'); notice.setAttribute('role', 'status');
    panel.append(bound, options, notice);
    const host = el('div', '', 'skill-composer-host'); input.before(host); host.append(panel, input);
    input.setAttribute('role', 'combobox'); input.setAttribute('aria-autocomplete', 'list');
    input.setAttribute('aria-controls', options.id);
    let active = false, dismissed = false, token = 0, choices = [], cursor = 0;
    const query = () => /^\/([a-z0-9_-][a-z0-9_.-]*)?(?=\s|$)/i.exec(input.value);
    function syncPanel() { panel.hidden = input.hidden || !(active || bindings.has(draft)); }
    function close() {
      active = false; token++; choices = []; options.replaceChildren(); options.hidden = true;
      notice.textContent = ''; input.setAttribute('aria-expanded', 'false'); input.removeAttribute('aria-activedescendant'); syncPanel();
    }
    function showBound() {
      bound.replaceChildren(); const selected = bindings.get(draft); bound.hidden = !selected; syncPanel();
      if (!selected) return;
      bound.append(el('span', selected.project ? `Project refresh: ${selected.project} ` : `Skill: ${selected.name} — ${selected.source} · ${selected.path} `));
      const remove = el('button', selected.project ? 'Remove refresh' : 'Remove skill', 'btn btn-sm btn-ghost-secondary'); remove.type = 'button';
      remove.onclick = () => { clearBinding(); showBound(); input.focus(); }; bound.append(remove);
    }
    function highlight() {
      [...options.children].forEach((node, i) => {
        node.setAttribute('aria-selected', String(i === cursor)); node.classList.toggle('active', i === cursor);
      });
      const current = options.children[cursor];
      if (current) { input.setAttribute('aria-activedescendant', current.id); current.scrollIntoView({block: 'nearest'}); }
      else input.removeAttribute('aria-activedescendant');
    }
    function bind(choice) {
      bindings.set(draft, choice);
      if (draft !== 'new-chat-box') {
        try { sessionStorage.setItem(storageKey, JSON.stringify(choice)); } catch {}
      }
      showBound();
    }
    function select(choice) {
      const match = query(); if (!active || !match) return;
      bind(choice);
      // Remove only the slash/query and its separating space, never the task or context.
      input.value = input.value.slice(match[0].length).replace(/^[ \t]+/, '');
      close(); dismissed = true; input.dispatchEvent(new Event('input', {bubbles: true})); input.focus();
    }
    async function suggest() {
      const match = query(); if (!active || !match) { close(); return; }
      const request = ++token;
      choices = []; options.replaceChildren(); options.hidden = true;
      input.setAttribute('aria-expanded', 'true'); input.removeAttribute('aria-activedescendant');
      notice.textContent = 'Loading skills…'; syncPanel();
      try {
        const result = await json('/api/commands/targets');
        if (request !== token || !active || !input.isConnected || !query()) return;
        const filter = (match[1] || '').toLowerCase();
        choices = result.skills.filter(s => `${s.name} ${s.description} ${s.source} ${s.path}`.toLowerCase().includes(filter));
        cursor = 0; options.replaceChildren(); options.hidden = false; input.setAttribute('aria-expanded', 'true');
        choices.forEach((choice, i) => {
          const option = el('div', '', 'list-group-item list-group-item-action');
          option.id = options.id + '-' + i; option.setAttribute('role', 'option');
          option.append(el('strong', choice.name), el('small', choice.description, 'd-block'),
            el('small', `${choice.source} · ${choice.path}`, 'd-block text-secondary'));
          option.onmousedown = e => e.preventDefault(); option.onclick = () => select(choice); options.append(option);
        });
        notice.textContent = choices.length ? '↑/↓ navigate · Enter/Tab choose · Escape dismiss · Send runs the selected skill' : 'No matching skills. Escape keeps literal text.';
        highlight();
      } catch (error) { if (request === token && active) notice.textContent = error.message; }
    }
    input.addEventListener('input', event => {
      if (event.isComposing) { close(); return; }
      if (!input.value) dismissed = false;
      if (!active && !dismissed && event.data === '/' && event.inputType === 'insertText' && input.value === '/') active = true;
      if (active) suggest();
    });
    input.addEventListener('compositionstart', close);
    input.addEventListener('blur', close);
    input.addEventListener('keydown', event => {
      if (!active || event.isComposing) return;
      if (!query()) { close(); return; }
      if (event.key === 'Escape') { event.preventDefault(); event.stopImmediatePropagation(); dismissed = true; close(); }
      else if (['ArrowDown', 'ArrowUp', 'Enter', 'Tab'].includes(event.key)) {
        // Enter never leaks through to Send while suggestions are loading or empty.
        if (event.key === 'Tab' && !choices.length) { dismissed = true; close(); return; }
        event.preventDefault(); event.stopImmediatePropagation();
        if (event.key === 'Enter' || event.key === 'Tab') { if (choices[cursor]) select(choices[cursor]); }
        else { cursor = (cursor + (event.key === 'ArrowDown' ? 1 : -1) + choices.length) % (choices.length || 1); highlight(); }
      }
    }, true);
    const controller = {bind, selected: () => bindings.get(draft), clear: choice => {
      if (!input.value) dismissed = false;
      if (choice && choice === bindings.get(draft)) { clearBinding(); showBound(); }
    }};
    controllers.set(input, controller); close(); showBound(); return controller;
  }
  window.roostaSkillComposers = {attach: attachSkillComposer, for: input => controllers.get(input)};
  window.roostaCommands = {open};
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', ready); else ready();
})();
