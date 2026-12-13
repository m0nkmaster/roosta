// Chat-local picker. Native popover supplies light dismissal, Escape and focus return.
(() => {
  const saving = new Map();
  let mounted;
  async function request(url, options) {
    const res = await fetch(url, options), body = await res.json();
    if (!res.ok) {
      if (res.status === 404 && url.split('?')[0] === '/api/ai/chat-choice')
        throw Error('This runner does not have chat AI settings yet. After active work finishes, restart Roosta and reload this page.');
      throw Error(body.error || (typeof body.detail === 'string' && body.detail) || `Could not load AI settings (HTTP ${res.status}).`);
    }
    return body;
  }
  function el(tag, text, cls) {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  }
  function mount(panel, id, isBusy, savingChanged = () => {}) {
    const trigger = panel.previousElementSibling, body = panel.querySelector('[data-ai-view]'), status = panel.querySelector('[role=status]');
    const modelLabel = trigger.querySelector('.chat-ai-model');
    let data, list, levels, serial = 0, view = 'main', query = '', notice = '', infoRequest, labelReady = false;
    const catalogues = new Map();
    function catalogue(connection) {
      if (!catalogues.has(connection)) catalogues.set(connection, request('/api/ai/models?' + new URLSearchParams({connection,general:id.startsWith('chat:')?'1':'0'})).finally(() => catalogues.delete(connection)));
      return catalogues.get(connection);
    }
    const open = () => panel.isConnected && panel.matches(':popover-open');
    const info = () => infoRequest ||= request('/api/ai/chat-choice?' + new URLSearchParams({item_id:id})).finally(() => { infoRequest = null; });
    const account = () => data?.accounts.find(a => a.id === data.choice.connection);
    const name = a => a ? (a.label && a.label !== a.service ? `${a.service} · ${a.label}` : a.service) : 'Choose account';
    const claude = () => account()?.provider === 'anthropic';
    const modelId = () => claude() ? data.choice.model.split('@')[0] : data.choice.model;
    const resolved = () => modelId() || list?.default || '';
    const effort = () => data.choice.effort || (claude() && data.choice.model.split('@')[1]) || '';
    const defaultEffort = () => !data.choice.model && data.default_choice?.provider === account()?.provider ? data.default_choice.effort : '';
    function summary(state, models) {
      const a = state.accounts.find(a => a.id === state.choice.connection);
      const inherited = !state.choice.model && state.default_choice?.provider === a?.provider ? state.default_choice : null;
      const raw = state.choice.model || inherited?.model || models?.default || '';
      const [model, embeddedEffort] = a?.provider === 'anthropic' ? raw.split('@') : [raw];
      const nativeClaude = a?.provider === 'anthropic' && raw.startsWith('@');
      const label = !a?.connected ? 'No connected account' : nativeClaude ? models?.runtime_default_label || (!models?.default && models?.default_label) || 'Claude Code default'
        : (!state.choice.model && models?.default_label) || models?.models.find(m => m.id === model)?.label || model || (a.provider === 'ollama' ? 'Choose a model' : 'Runtime default');
      modelLabel.textContent = modelLabel.title = label;
      const text = [name(a), label, state.choice.effort || embeddedEffort || inherited?.effort].filter(Boolean).join(' · ');
      trigger.title = trigger.ariaLabel = `AI settings for this chat: ${text}`;
      labelReady = !a?.connected || Boolean(models) || ['cursor','ollama'].includes(a.provider) || (a.provider !== 'anthropic' && Boolean(raw));
      return !labelReady;
    }
    async function preview() {
      if (open() || saving.has(id)) return;
      const n = ++serial, live = () => n === serial && trigger.isConnected;
      try {
        const state = await info(); if (!live()) return;
        if (summary(state)) {
          const models = await catalogue(state.choice.connection);
          if (live()) summary(state, models);
        }
      } catch {
        if (live() && !modelLabel.textContent) modelLabel.textContent = 'Model unavailable';
      }
    }
    function position(opening = false) {
      if (!opening && !open()) return;
      const rect = trigger.getBoundingClientRect();
      panel.style.right = Math.max(8, innerWidth - rect.right) + 'px';
      panel.style.bottom = (innerHeight - rect.top + 5) + 'px';
      panel.style.maxHeight = Math.max(60, rect.top - 14) + 'px';
    }
    function update() {
      if (!open()) return;
      const busy = isBusy(), pending = saving.has(id);
      for (const b of body.querySelectorAll('[data-save]')) b.disabled = busy || pending || b.dataset.off === 'true';
      status.textContent = pending ? 'Saving…' : busy ? 'Finish this chat’s replies and approvals before changing AI.' : notice;
    }
    function button(parent, title, action, {detail, checked, end, value, save, off, key = title} = {}) {
      const b = el('button', '', 'dropdown-item'); b.type = 'button'; b.dataset.key = key;
      const label = el('span', title); if (detail) label.append(el('small', detail)); b.append(label);
      if (checked !== undefined) b.setAttribute('aria-pressed', String(checked));
      if (value) b.append(el('span', value, 'ms-auto text-secondary'));
      if (checked || end) { const mark = el('span', checked ? '✓' : end, checked ? 'chat-ai-check' : 'text-secondary'); mark.ariaHidden = 'true'; b.append(mark); }
      if (save) { b.dataset.save = ''; b.dataset.off = String(!!off); }
      b.onclick = action; parent.append(b); return b;
    }
    function go(next) { view = next; query = ''; render(); panel.scrollTop = 0; (body.querySelector('input') || body.querySelector('button') || panel).focus(); }
    function modelRows(parent, all) {
      if (!list) return;
      const items = [...list.models], current = modelId();
      if (current && !items.some(m => m.id === current)) items.push({id:current,label:current,description:'Not in the current catalogue'});
      const shown = all ? items.filter(m => `${m.id} ${m.label}`.toLowerCase().includes(query.toLowerCase())) : items.slice(0,4);
      if (!all && current && !shown.some(m => m.id === current)) shown.push(items.find(m => m.id === current));
      for (const m of shown) button(parent, m.label || m.id, () => save({model:m.id, effort:current === m.id ? effort() : ''}, true),
        {detail:m.description, checked:current === m.id, key:'model:' + m.id, save:true});
      if (!all && items.length > shown.length) button(parent, 'More models…', () => go('models'), {end:'›'});
      if (all && !shown.length) parent.append(el('small', 'No matching models.'));
    }
    function render() {
      if (!open()) return;
      const focusKey = body.contains(document.activeElement) ? document.activeElement.dataset.key : null;
      const caret = focusKey === 'search' ? document.activeElement.selectionStart : null;
      body.replaceChildren();
      if (view !== 'main') button(body, '‹  Back', () => go('main'));
      body.append(el('h3', {main:'AI for this chat',accounts:'Choose account',efforts:'Reasoning effort',models:'All models'}[view]));
      if (!data) {
        if (notice) { const a = el('a', 'Open AI settings', 'dropdown-item'); a.href = '/settings#account-setup'; body.append(a); }
      } else if (view === 'accounts') {
        body.append(el('small', 'Changing accounts shares this chat’s summary and recent context with the new account on your next message.'));
        for (const a of data.accounts) button(body, name(a), () => a.id === data.choice.connection ? go('main') : save({connection:a.id,model:'',effort:''}),
          {detail:!a.connected ? 'Disconnected' : a.id === data.default ? 'Workspace default' : '', checked:a.id === data.choice.connection, save:true, off:!a.connected});
        const a = el('a', 'Manage accounts in Settings', 'dropdown-item'); a.href = '/settings#account-setup'; body.append(a);
      } else if (view === 'efforts') {
        for (const level of ['', ...(levels || [])]) button(body, level || 'Default effort', () => {
          let model = modelId() || (level ? resolved() : '');
          if (claude()) model = model.split('@')[0];
          save({model:model || (level && claude() ? '@' + level : ''),effort:model ? level : ''});
        }, {checked:level === effort(), save:true});
      } else if (view === 'models') {
        const search = el('input', '', 'form-control form-control-sm mb-2'); search.type = 'search'; search.placeholder = search.ariaLabel = 'Search models';
        search.value = query; search.dataset.key = 'search'; const results = el('div'); body.append(search, results);
        search.oninput = () => { query = search.value; results.replaceChildren(); modelRows(results, true); update(); }; modelRows(results, true);
      } else {
        button(body, 'Account', () => go('accounts'), {value:name(account()),end:'›'});
        if (list) {
          body.append(el('hr'));
          button(body, 'Use account default', () => save({model:'',effort:''}, true), {detail:list.default_label || 'Runtime default', checked:!data.choice.model, save:true});
          if (claude() && data.choice.model.startsWith('@')) button(body, 'Runtime default', () => panel.hidePopover(), {checked:true});
          modelRows(body, false);
          if (levels?.length) { body.append(el('hr')); button(body, 'Effort', () => go('efforts'), {value:effort() || defaultEffort() || 'Default',end:'›'}); }
        }
      }
      update();
      if (focusKey) {
        const next = Array.from(body.querySelectorAll('[data-key]')).find(n => n.dataset.key === focusKey);
        (next || panel).focus({preventScroll:true}); if (next && caret !== null) next.setSelectionRange(caret, caret);
      }
    }
    async function load(message = '') {
      const n = ++serial, live = () => n === serial && open();
      data = list = levels = null; notice = message || 'Loading…'; render();
      try {
        const state = await info(); if (!live()) return;
        if (!state.choice || !Array.isArray(state.accounts)) throw Error('Chat AI settings are unavailable.');
        data = state; summary(data);
        if (!account()?.connected) { notice = 'Choose a connected account.'; render(); return; }
        render(); const connection = data.choice.connection;
        const models = await catalogue(connection); if (!live()) return;
        const rank = new Map((state.recent_models || []).map((model, i) => [model, i]));
        const ordered = [...models.models].sort((a, b) => (rank.get(a.id) ?? rank.size) - (rank.get(b.id) ?? rank.size));
        list = {...models, models:ordered};
        notice = message || list.error || ''; render();
        const model = resolved(), selected = list.models.find(m => m.id === modelId());
        summary(data, list);
        if (claude()) levels = (modelId() ? selected?.efforts : list.default_efforts) || [];
        else if (model && ['openai','openrouter'].includes(account().provider)) {
          const result = await request('/api/ai/efforts?' + new URLSearchParams({connection,model}));
          if (!live()) return; levels = result.levels;
        }
        render();
      } catch (err) { if (live()) { notice = err.message; render(); } }
    }
    async function save(changes, close = false) {
      if (!data || saving.has(id) || isBusy()) return;
      ++serial;
      const previous = data.choice, next = {...previous,...changes};
      const promise = request('/api/ai/chat-choice', {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({item_id:id,previous,...next})});
      saving.set(id,promise); update(); savingChanged();
      let message;
      try {
        const result = await promise; data.choice = result.choice;
        const sameAccount = previous.connection === next.connection;
        summary(data, sameAccount ? list : null);
        if (close && open()) panel.hidePopover();
      }
      catch (err) { message = err.message; }
      finally {
        saving.delete(id); savingChanged(); view = 'main';
        if (open()) load(message); else if (!labelReady && panel.isConnected) preview();
      }
    }
    panel.addEventListener('beforetoggle', event => {
      ++serial;
      if (event.newState === 'open') position(true);
    });
    panel.addEventListener('toggle', () => {
      // Native activation may still be closed at the beforetoggle microtask checkpoint.
      if (!open()) { if (!labelReady && panel.isConnected) preview(); return; }
      view = 'main'; position(); panel.focus({preventScroll:true});
      if (!saving.has(id)) { load(); return; }
      const refresh = () => { if (open() && !data) load(); };
      saving.get(id).then(refresh,refresh); render();
    });
    mounted = {position, update, refresh:() => { if (panel.isConnected && !saving.has(id)) open() ? load() : preview(); }};
    if (saving.has(id)) saving.get(id).then(preview, preview); else preview();
  }
  window.addEventListener('focus', () => mounted?.refresh());
  window.addEventListener('resize', () => mounted?.position());
  window.addEventListener('scroll', () => mounted?.position(), true);
  window.roostaChatChoice = {mount,saving:id => saving.has(id),update:() => mounted?.update()};
})();
