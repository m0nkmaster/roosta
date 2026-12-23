// The dashboard tab owns this WebRTC call while its page frame navigates.

const INSTRUCTIONS = `You are the user's voice in their Roosta office on a live call. You act for them.
You work in two ways.
1. Controlling the office. Questions about the board, inbox, chats, workers, health or the workspace: answer from your tools yourself. Your tools see the board (items needing the user, chats, closed items), workers and their results and run transcripts, recent activity, health, and every workspace document, project, page and skill. You know nothing about the office without them, so call them rather than guess, chain calls when needed (search_workspace then read_document), and call again for fresh answers. If a search finds nothing, try other words.
2. Standing in for a chat. When a chat or item is open on screen (on_screen), or the user names one, you are its text box. Pass everything that is not a question about the office to that chat with message_chat, word for word, including any instruction: "post this to Sam: happy to start", "make it shorter", "what does Alex think?". Never strip, reword, summarise or answer it yourself; that chat's agent decides what it means and does it. With no chat in play, requests to message someone or do real work (writing, coding, drafting, research) go to ask_agent, also in the user's words.
"Send it", "post it", "post that message" or "approve" mean the pending approval card: call approve. The first call puts the card on screen and gives you what to read back; read it back in one sentence (the button, who it goes to, the gist) and call approve again once the user says yes. The user must also confirm on screen. To change the wording, pass the change to that chat with message_chat. decline cancels a card.
The user watches their Roosta window. Looking up an item, worker, run or document opens it there when on_screen comes back true. Use show for anything else they want to see, and on_screen when they say "this" or "that one".
Before closing an item or running a worker, make sure that's what the user meant unless they said so plainly.
Speak like a terse colleague: the answer in one sentence, two at most. No filler, no repeating the request, no "let me check" or "I'll go ahead and"; stay quiet while tools run. After an action, confirm in a few words ("Sent to Sam.", "Passed to the chat."). When a chat replies you get a system message: give its gist in one sentence, and read a draft out only if asked. Round times ("about two hours ago") and never read out IDs, file paths, URLs or Markdown.`;

const fn = (name, description, properties = {}, required = []) =>
  ({ type: 'function', name, description, parameters: { type: 'object', properties, required } });
const str = description => ({ type: 'string', description });
const int = description => ({ type: 'integer', description });
const TOOLS = [
  fn('board', 'Board overview: items needing the user (title, why, next step, age, last message), later items, general chats, recently closed items, what is working now and what awaits approval, plus sign-in and health flags.'),
  fn('item', 'One board item or chat by id: situation, next step, linked documents, live progress and the latest messages.', { id: str('Item or chat id') }, ['id']),
  fn('workers', 'Every worker: id, name, skill, status (idle, queued, running, success, error, blocked, auth failed), when it last ran and its one-line result.'),
  fn('worker', "One worker in full: what it does, schedule, model, status, its complete latest result with details, errors, and its recent runs (with activity ids for run_details).", { id: str('Worker id') }, ['id']),
  fn('activity', 'Recent AI runs across workers and chats, newest first, with activity id, status, duration and summary.', { limit: int('1-200, default 25'), worker: str('Only this worker id') }),
  fn('run_details', 'What one run actually did: its outcome and the final messages of its transcript.', { activity_id: str('From activity or worker') }, ['activity_id']),
  fn('health', 'Problems only: sign-in expiries, degraded services, automation failures and workers whose last run failed or is blocked.'),
  fn('search_workspace', "Full-text search of the user's workspace documents (notes, projects, analysis, people, runbooks). Returns paths, titles and matching snippets.", { query: str('Words to find'), limit: int('1-20, default 8') }, ['query']),
  fn('read_document', 'Read a workspace document by path. Long documents are cut; pass query to get the passages about something specific.', { path: str('Workspace-relative path from search or find'), query: str('Optional words to focus on') }, ['path']),
  fn('find', 'List or filter Roosta pages, workspace projects or skills by name and description.', { kind: { type: 'string', enum: ['pages', 'projects', 'skills'] }, query: str('Optional filter words') }, ['kind']),
  fn('show', "Open something in the user's Roosta window: a workspace document path, a board item or chat id, a worker id, or an app page path such as /pulse.", { document: str('Workspace path'), item: str('Board item or chat id'), worker: str('Worker id'), page: str('App page path') }),
  fn('ask_agent', 'Start real work in the background with the full agent (it can write, code, draft, research and use every tool): a new chat, or a message on an existing item or chat when id is given. Returns the id to check on later.', { message: str('Clear, self-contained instruction'), id: str('Existing board item or chat id; omit for new work') }, ['message']),
  fn('message_chat', "Pass what the user said to an existing chat or board item, exactly as if they typed it there, instructions included. The agent in that chat acts on it and replies.", { id: str('Item or chat id'), text: str("The user's words verbatim, e.g. Post this to Sam: happy to start, what's the impact?") }, ['id', 'text']),
  fn('run_worker', 'Run a worker now.', { id: str('Worker id') }, ['id']),
  fn('close_item', 'Close a board item as handled.', { id: str('Item id'), note: str('Optional: how it was resolved') }, ['id']),
  fn('snooze_item', 'Hide a board item until later.', { id: str('Item id'), until: { type: 'string', enum: ['one_hour', 'tomorrow', 'next_monday'] } }, ['id', 'until']),
  fn('reopen_item', 'Bring a recently closed item back to the board.', { id: str('Item id') }, ['id']),
  fn('refresh_board', 'Ask the assistant worker to refresh the board now.'),
  fn('on_screen', "What the user's Roosta window shows now: the page, its item, document or worker, and any approval cards visible on it."),
  fn('approvals', 'Approval cards waiting for the user: drafts and actions for the outside world (messages, emails, tickets) with their button, target and summary.'),
  fn('approve', "Press an approval card's button. The first call shows the card and returns what to read back; it only goes once the user has said yes after that and you call again.", { run_id: str('From approvals or on_screen') }, ['run_id']),
  fn('decline', 'Cancel an approval card so nothing is sent.', { run_id: str('From approvals or on_screen') }, ['run_id']),
];

const OK_STATUSES = new Set(['idle', 'queued', 'running', 'success', '']);
const clip = (text, n = 300) => typeof text === 'string' && text.length > n ? text.slice(0, n) + '…' : text || undefined;
function ago(at) {
  const minutes = at ? Math.round((Date.now() - Date.parse(at)) / 60000) : NaN;
  if (!Number.isFinite(minutes)) return undefined;
  if (minutes < 60) return `${minutes} min ago`;
  return minutes < 2880 ? `${Math.round(minutes / 60)} h ago` : `${Math.round(minutes / 1440)} days ago`;
}
async function get(url) {
  const response = await fetch(url, { cache: 'no-store' });
  if (!response.ok) throw new Error((await response.json().catch(() => ({}))).error || `${url} returned ${response.status}`);
  return response.json();
}
async function post(url, body) {
  const response = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });
  const data = await response.json().catch(() => ({}));
  return response.ok ? data : { error: data.error || `HTTP ${response.status}` };
}
const lastAt = history => (history || []).at(-1)?.at;
const words = query => String(query || '').toLowerCase().split(/\W+/).filter(w => w.length > 1);
const flat = text => String(text || '').replace(/\s+/g, ' ');
function excerpts(text, query, width = 500, max = 5) {
  const lower = text.toLowerCase(), out = [];
  for (const word of words(query)) {
    for (let i = lower.indexOf(word); i >= 0 && out.length < max; i = lower.indexOf(word, i + width)) {
      if (!out.some(([a, b]) => i >= a && i <= b)) out.push([Math.max(0, i - width / 2), i + width / 2]);
    }
  }
  return out.sort((a, b) => a[0] - b[0]).map(([a, b]) => flat(text.slice(a, b)));
}
function every(seconds) {
  if (!seconds) return undefined;
  return seconds % 86400 === 0 ? `every ${seconds / 86400} day(s)` : seconds % 3600 === 0 ? `every ${seconds / 3600} h` : `every ${Math.round(seconds / 60)} min`;
}

// The workspace catalogue carries every document's text; one fetch serves a call's searches.
let catalogue = null;
async function workspaceFiles() {
  if (!catalogue || Date.now() - catalogue.at > 120000) catalogue = { at: Date.now(), files: (await get('/api/workspace')).files || [] };
  return catalogue.files;
}
async function targets() {
  return get('/api/commands/targets');
}
const frame = () => window.frames['roosta-dashboard'];
// Already there when the frame has the same page and every requested parameter, so a reload never discards edits.
function showing(target) {
  try {
    const here = frame().location;
    return here.pathname === target.pathname && [...target.searchParams].every(([k, v]) => new URLSearchParams(here.search).get(k) === v);
  } catch { return false; }
}
function openInApp(url) {
  const target = new URL(url, location.origin);
  if (target.origin !== location.origin) return { error: 'Not a Roosta address.' };
  if (!showing(target)) frame().location.assign(target.href);
  return { shown: true };
}

// The window follows the conversation unless the user is driving it or would lose typing.
let touchedAt = 0, follow = null;
document.querySelector('iframe')?.addEventListener('load', event => {
  const touched = () => { touchedAt = Date.now(); };
  try { ['pointerdown', 'keydown', 'wheel'].forEach(type => event.target.contentDocument.addEventListener(type, touched, true)); } catch {}
});
function busy() {
  let doc;
  try { doc = frame().document; } catch { return true; }
  if (Date.now() - touchedAt < 8000) return true;
  const focused = doc.activeElement;
  if (focused?.isContentEditable && focused.textContent.trim()) return true;
  if (focused?.matches?.('input, textarea') && focused.value.trim() && focused.value !== focused.defaultValue) return true;
  return [...doc.querySelectorAll('textarea')].some(field => field.value.trim() && field.value !== field.defaultValue);
}
// Marks a tool result's subject to open once the model's tool calls finish; the last one wins.
function followTo(output, url, section = false) {
  const target = new URL(url, location.origin);
  let here = '';
  try { here = frame().location.pathname; } catch {}
  if (showing(target) || (section && here === target.pathname)) return { ...output, on_screen: true };
  if (busy()) return output;
  follow = target.href;
  return { ...output, on_screen: true };
}

const run = {
  async board() {
    const b = await get('/api/board');
    const d = b.document || {};
    return followTo({
      items: (d.items || []).map(i => ({ id: i.id, title: i.title, why: clip(i.why, 200), next: i.action_label,
        raised: ago(i.raised_at), last_message: ago(lastAt(b.chat_histories?.[i.id])), new: !!i.new })),
      later: (d.later || []).map(i => ({ id: i.id, title: i.title })),
      chats: (b.chats || []).map(c => ({ id: c.id, preview: clip(c.preview, 120), last: ago(c.at), turns: c.turns })),
      recently_closed: (d.closed || []).map(i => ({ id: i.id, title: i.title })),
      working_now: b.active_chat_ids || [],
      awaiting_approval: Object.keys(b.pending_approvals || {}),
      health: b.health,
    }, '/assistant', true);
  },
  async item({ id }) {
    const b = await get('/api/board?' + new URLSearchParams({ thread: id })); // chats' messages come back only when named
    const d = b.document || {};
    const card = [...(d.items || []), ...(d.later || []), ...(d.closed || [])].find(i => i.id === id);
    const chat = (b.chats || []).find(c => c.id === id);
    const history = (b.chat_histories?.[id] || []).slice(-6).map(m => ({ role: m.role, at: ago(m.at), text: clip(m.text, 1200) }));
    if (!card && !chat && !history.length) return { error: 'No board item or chat with that id.' };
    return followTo({
      card: card && { title: card.title, why: card.why, situation: clip(card.situation, 1200),
        next: clip(card.opening_move, 600), raised: ago(card.raised_at), project: card.project_ref || undefined,
        documents: card.documents, links: (card.links || []).map(l => l.label) },
      chat: chat && { preview: chat.preview, last: ago(chat.at), turns: chat.turns },
      working_now: (b.active_chat_ids || []).includes(id),
      progress: b.chat_progress?.[id],
      awaiting_approval: id in (b.pending_approvals || {}),
      history,
    }, '/assistant?' + new URLSearchParams({ item: id }));
  },
  async workers() {
    return followTo({ workers: (await get('/api/tasks')).map(t => ({ id: t.id, name: t.nickname || t.name || t.skill, skill: t.skill,
      status: t.status, last_run: ago(t.last_run), summary: clip(t.last_output?.summary, 200), error: clip(t.last_completed_error, 200) })) }, '/runner', true);
  },
  async worker({ id }) {
    const [t, recent] = await Promise.all([get('/api/tasks/' + encodeURIComponent(id)), get('/api/activity?limit=200')]);
    return followTo({
      name: t.nickname || t.name || t.skill, skill: t.skill, does: clip(t.custom_description || t.description, 800),
      schedule: { interval: every(t.interval), at: t.run_at || undefined, weekdays_only: t.weekdays_only, days: t.days_of_week?.length ? t.days_of_week : undefined },
      model: t.model || 'default', status: t.status, queued: t.queued || undefined, last_run: ago(t.last_run),
      seconds: t.last_duration ? Math.round(t.last_duration) : undefined,
      latest_result: clip(JSON.stringify(t.last_output || null), 4000),
      error: clip(t.last_completed_error || t.last_error || t.config_error, 800), last_failure: ago(t.last_failure_at),
      blocked_on: Object.keys(t.unblock || {}).length ? t.unblock : undefined,
      recent_runs: recent.filter(a => a.task_id === id).reverse().slice(0, 6).map(a => ({ activity_id: a.id,
        started: ago(a.started), status: a.status, seconds: a.duration ? Math.round(a.duration) : undefined, summary: clip(a.summary, 300) })),
    }, '/runner?' + new URLSearchParams({ task: id }));
  },
  async activity({ limit = 25, worker } = {}) {
    const n = Math.min(200, Math.max(1, Number(limit) || 25));
    const recent = (await get('/api/activity?limit=' + (worker ? 200 : n))).reverse().filter(a => !worker || a.task_id === worker).slice(0, n);
    return recent.map(a => ({ activity_id: a.id, what: a.label, kind: a.kind, source: a.source, status: a.status,
      started: ago(a.started), seconds: a.duration ? Math.round(a.duration) : undefined, summary: clip(a.summary, 300) }));
  },
  async run_details({ activity_id }) {
    const [t, recent] = await Promise.all([get(`/api/activity/${encodeURIComponent(activity_id)}/transcript`), get('/api/activity?limit=200').catch(() => [])]);
    const output = { outcome: clip(t.outcome, 1500), final_messages: (t.turns || []).filter(x => x.role === 'assistant').slice(-3).map(x => clip(x.text, 2500)) };
    const task = recent.find(a => a.id === activity_id)?.task_id;
    return task ? followTo(output, '/runner?' + new URLSearchParams({ task })) : output;
  },
  async health() {
    const [b, tasks] = await Promise.all([get('/api/board'), get('/api/tasks')]);
    return { ...b.health, failing_workers: tasks.filter(t => !OK_STATUSES.has(t.status || '')).map(t => ({ id: t.id,
      name: t.nickname || t.name || t.skill, status: t.status, error: clip(t.last_completed_error || t.last_error, 300), since: ago(t.last_failure_at) })) };
  },
  async search_workspace({ query, limit = 8 }) {
    const terms = words(query);
    if (!terms.length) return { error: 'Give some words to search for.' };
    const hits = [];
    for (const f of await workspaceFiles()) {
      const name = (f.path + ' ' + (f.title || '')).toLowerCase(), text = (f.text || '').toLowerCase();
      let score = 0, matched = 0;
      for (const w of terms) {
        const inName = name.includes(w), count = Math.min(5, text.split(w).length - 1);
        if (inName || count) matched++;
        score += (inName ? 6 : 0) + count;
      }
      if (matched * 2 >= terms.length) hits.push({ f, score: score * matched });
    }
    hits.sort((a, b) => b.score - a.score);
    return hits.slice(0, Math.min(20, Math.max(1, Number(limit) || 8)))
      .map(({ f }) => ({ path: f.path, title: f.title, snippet: excerpts(f.text || '', query, 240, 1)[0] }));
  },
  async read_document({ path, query }) {
    const d = await get('/api/workspace/document?visible=true&path=' + encodeURIComponent(path));
    const text = d.content || '';
    const output = text.length <= 8000 ? { title: d.title, path: d.path, content: text }
      : query ? { title: d.title, path: d.path, length: text.length, passages: excerpts(text, query, 1200, 5) }
      : { title: d.title, path: d.path, length: text.length, truncated: true, content: text.slice(0, 8000) };
    return followTo(output, '/document?' + new URLSearchParams({ path: d.path || path }));
  },
  async find({ kind, query }) {
    const list = (await targets())[kind];
    if (!Array.isArray(list)) return { error: 'kind must be pages, projects or skills' };
    const terms = words(query);
    return list.filter(x => terms.every(w => `${x.name} ${x.path} ${x.description || ''}`.toLowerCase().includes(w)))
      .slice(0, 25).map(x => ({ name: x.name, path: x.path, description: clip(x.description, 160) }));
  },
  async show({ document, item, worker, page }) {
    follow = null;
    if (document) return openInApp('/document?' + new URLSearchParams({ path: document }));
    if (item) return openInApp('/assistant?' + new URLSearchParams({ item }));
    if (worker) return openInApp('/runner?' + new URLSearchParams({ task: worker }));
    if (page && page.startsWith('/') && !page.startsWith('//')) return openInApp(page);
    return { error: 'Say what to show: a document, item, worker or page.' };
  },
  async ask_agent({ message, id }) {
    const mine = call;
    const itemId = id || 'chat:' + [...crypto.getRandomValues(new Uint8Array(6))].map(b => b.toString(16).padStart(2, '0')).join('');
    const before = id ? replies((await get('/api/board?' + new URLSearchParams({ thread: id }))).chat_histories?.[id]) : 0;
    if (call !== mine) return;
    const response = await fetch('/api/board/chat', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ item_id: itemId, message: String(message || '') }) });
    if (!response.ok) return { error: (await response.json().catch(() => ({}))).error || `HTTP ${response.status}` };
    response.body?.cancel(); // the turn is detached: dropping its progress stream doesn't stop it
    if (call === mine) watching.set(itemId, { about: clip(String(message || ''), 160), before, seenActive: false, idlePolls: 0 });
    return followTo({ started: true, id: itemId }, '/assistant?' + new URLSearchParams({ item: itemId }));
  },
  async message_chat({ id, text }) {
    return run.ask_agent({ message: text, id });
  },
  async run_worker({ id }) {
    return post(`/api/tasks/${encodeURIComponent(id)}/run`);
  },
  async close_item({ id, note }) {
    return post('/api/board/close', note ? { item_id: id, result: note } : { item_id: id });
  },
  async snooze_item({ id, until }) {
    return post('/api/board/snooze', { item_id: id, preset: until });
  },
  async reopen_item({ id }) {
    return post('/api/board/reopen', { item_id: id });
  },
  async refresh_board() {
    return post('/api/board/refresh');
  },
  async on_screen() {
    let page;
    try { page = frame(); page.document.title; } catch { return { error: "Can't see the Roosta window." }; }
    const url = new URL(page.location.href), at = key => url.searchParams.get(key) || undefined;
    const cards = [...page.document.querySelectorAll('.approval')].filter(card => card.querySelector('.aps')).map(card => ({
      run_id: card.dataset.run, summary: clip(card.querySelector('.approval-summary')?.textContent, 300),
      button: card.querySelector('.aps').textContent.trim(), draft: clip(card.querySelector('.approval-draft')?.value, 1200) }));
    return { page: url.pathname, title: page.document.title, item: at('item'), document: at('path'), worker: at('task'),
      approval_cards: cards.length ? cards : undefined };
  },
  async approvals() {
    const cards = await waitingCards();
    return cards.length ? { cards: cards.map(describe) } : { cards: [], note: 'Nothing is waiting for approval.' };
  },
  async approve({ run_id }) {
    const card = (await waitingCards()).find(c => c.run_id === run_id);
    if (!card) { armed = null; return { error: 'That card is no longer waiting: it was already approved or cancelled.' }; }
    // Code, not the prompt, enforces the read-back: the user must speak after the card is armed.
    if (armed?.run_id !== run_id || heard <= armed.heard || Date.now() - armed.at > 180000) {
      armed = { run_id, heard, at: Date.now() };
      follow = null;
      openInApp('/assistant?' + new URLSearchParams({ item: card.item }));
      return { confirm_first: true, on_screen: true, read_back: describe(card),
        next: 'Read back the button, who or where it goes and the gist, and ask the user to confirm. Call approve again only after they say yes.' };
    }
    armed = null;
    // A new speech event alone does not establish consent.
    const draft = cardOnScreen(run_id)?.querySelector('.approval-draft')?.value ?? card.preview ?? card.draft;
    if (!window.confirm([card.verb || 'Approve', card.target, card.summary, draft].filter(Boolean).join('\n\n'))) {
      return { pressed: false, note: 'Not confirmed on screen. Leave the card pending.' };
    }
    return press(card, true);
  },
  async decline({ run_id }) {
    const card = (await waitingCards()).find(c => c.run_id === run_id);
    if (!card) return { error: 'That card is no longer waiting: it was already approved or cancelled.' };
    if (armed?.run_id === run_id) armed = null;
    return press(card, false);
  },
};

// Approval cards: pressed on screen when visible, so the user sees it happen and any edit to the draft goes.
let heard = 0, armed = null;
async function waitingCards() {
  const b = await get('/api/board');
  const d = b.document || {};
  const titles = new Map([...(d.items || []), ...(d.later || []), ...(d.closed || [])].map(i => [i.id, i.title]));
  return Object.entries(b.pending_approvals || {}).flatMap(([item, cards]) => cards.map(c => ({ ...c, item, title: titles.get(item) })));
}
const describe = c => ({ run_id: c.run_id, item: c.item, about: c.title, button: c.verb || (c.kind === 'message' ? 'Send' : 'Approve'),
  kind: c.kind, to: c.target, summary: clip(c.summary, 300), draft: clip(c.kind === 'message' ? c.draft : c.preview || c.draft, 1200) });
function cardOnScreen(runId) {
  try { return frame().document.querySelector(`.approval[data-run="${CSS.escape(runId)}"]`); } catch { return null; }
}
function press(card, approved) {
  const mine = call, shown = cardOnScreen(card.run_id), button = shown?.querySelector(approved ? '.aps' : '.apc');
  const label = describe(card).button, about = card.title ? ` on "${card.title}"` : '';
  if (!approved) {
    if (button) button.click();
    else post(`/api/board/chat/${encodeURIComponent(card.run_id)}/approve`, { approved: false });
    return { cancelled: true };
  }
  const report = text => { if (call === mine) { notices.push(`The ${label} card${about} finished: ${text}`); deliver(); } };
  if (button) {
    button.click();
    watchCard(shown, card, report, mine);
  } else {
    post(`/api/board/chat/${encodeURIComponent(card.run_id)}/approve`, { approved: true })
      .then(out => report(out.sent ? clip(out.summary || 'done.', 600) : out.delivery === 'unknown'
        ? 'delivery is unconfirmed; check the destination before retrying.' : `it failed (${out.reason || out.error || 'no reason given'}).`));
  }
  return { pressed: true, note: 'It is going now; you will get a system message when it finishes.' };
}
// The page shows progress in the card's buttons row; report once it settles.
function watchCard(div, card, report, mine) {
  const started = Date.now();
  const timer = setInterval(async () => {
    if (call !== mine) return clearInterval(timer);
    const text = div.querySelector('.approval-buttons')?.textContent.trim();
    if (div.isConnected && (!text || text.endsWith('…')) && Date.now() - started < 600000) return;
    clearInterval(timer);
    if (div.isConnected && text) return report(`${text} ${clip(div.querySelector('.approval-result')?.textContent.trim(), 600) || ''}`.trim());
    const waiting = (await waitingCards().catch(() => [])).some(c => c.run_id === card.run_id);
    report(waiting ? 'it has not gone through and is still waiting; the item shows why.' : 'it has been handled; the item shows the result.');
  }, 1000);
}

// Chats this call started, watched until they reply so the model can tell the user unprompted.
const watching = new Map();
const notices = [];
let responding = false, userSpeaking = false;
const replies = history => (history || []).filter(m => m.role === 'assistant').length;

async function checkChats() {
  if (!call || !watching.size) return;
  const mine = call;
  let b;
  try {
    b = await get('/api/board?' + new URLSearchParams([...watching.keys()].map(id => ['thread', id])));
  } catch (error) {
    return console.warn('[voice]', error);
  }
  if (mine !== call) return;
  const active = new Set(b.active_chat_ids || []);
  for (const [id, w] of watching) {
    const history = b.chat_histories?.[id] || [];
    if (active.has(id)) { w.seenActive = true; w.idlePolls = 0; continue; }
    if (replies(history) > w.before) {
      const last = history.filter(m => m.role === 'assistant').at(-1);
      notices.push(`The chat you started (id ${id}) about "${w.about}" has replied` +
        (id in (b.pending_approvals || {}) ? ', and it has drafted something that is waiting for the user to approve in the dashboard' : '') +
        `. Its reply: ${clip(last.text, 2500)}`);
      watching.delete(id);
    } else if (w.seenActive || ++w.idlePolls >= 24) { // finished without a reply, or never started within two minutes
      notices.push(`The chat you started (id ${id}) about "${w.about}" stopped without replying. Tell the user; item may show why.`);
      watching.delete(id);
    }
  }
  deliver();
}

// Speak up only in a gap: never over the user or over a reply in progress.
function deliver() {
  if (!notices.length || responding || userSpeaking) return;
  for (const text of notices.splice(0)) {
    send({ type: 'conversation.item.create', item: { type: 'message', role: 'system', content: [{ type: 'input_text', text }] } });
  }
  responding = true;
  send({ type: 'response.create' });
}

let call = null;
export let current = { state: 'idle', text: '' };
const channel = new BroadcastChannel('roosta-voice');
channel.onmessage = e => {
  if (call && e.data?.command === 'state') channel.postMessage(current);
  if (e.data?.command === 'hangup') hangUp();
  if (!call && e.data?.state) render(e.data);
};
channel.postMessage({ command: 'state' });
window.addEventListener('pagehide', hangUp);
window.addEventListener('pageshow', event => {
  if (event.persisted) {
    render({ state: 'idle', text: '' });
    channel.postMessage({ command: 'state' });
  }
});

function render(status) {
  current = status;
  const frame = document.querySelector('iframe');
  if (frame?.contentDocument) frame.contentWindow.dispatchEvent(new Event('roosta-voice-state'));
}

function show(state, text) {
  render({ state, text });
  channel.postMessage(current);
}

export async function toggle() {
  if (call) return hangUp();
  const remoteActive = current.state === 'connecting' || current.state === 'live';
  try {
    await navigator.locks.request('roosta-voice', { ifAvailable: true }, lock => {
      if (!lock) return channel.postMessage({ command: remoteActive ? 'hangup' : 'state' });
      // The owning tab releases the microphone and its lock together.
      return new Promise((release, reject) => start(release).catch(reject));
    });
  } catch (error) { show('error', error.message); }
}

async function onEvent(event, mine) {
  if (call !== mine) return;
  if (event.type === 'error') console.warn('[voice]', event.error);
  if (event.type === 'input_audio_buffer.speech_started') userSpeaking = true;
  if (event.type === 'input_audio_buffer.speech_stopped') { userSpeaking = false; heard++; }
  if (event.type === 'response.created') responding = true;
  if (event.type !== 'response.done') return;
  const calls = (event.response?.output || []).filter(o => o.type === 'function_call');
  if (!calls.length) { responding = false; return deliver(); }
  follow = null;
  for (const c of calls) {
    let output;
    try {
      if (!Object.hasOwn(run, c.name)) throw new Error('Unknown tool ' + c.name);
      output = await run[c.name](JSON.parse(c.arguments || '{}'));
    } catch (error) {
      output = { error: String(error.message || error) };
    }
    if (call !== mine) return;
    send({ type: 'conversation.item.create', item: { type: 'function_call_output', call_id: c.call_id, output: JSON.stringify(output) } });
  }
  if (follow && !busy()) openInApp(follow);
  follow = null;
  responding = true;
  send({ type: 'response.create' });
}

function send(event) {
  if (call?.channel.readyState === 'open') call.channel.send(JSON.stringify(event));
}

let poller = 0;

export function hangUp() {
  if (!call) return;
  const { pc, mic, audio, release } = call;
  call = null;
  clearInterval(poller);
  catalogue = null;
  watching.clear();
  notices.length = 0;
  responding = userSpeaking = false;
  heard = 0;
  armed = follow = null;
  mic?.getTracks().forEach(t => t.stop());
  pc.close();
  audio.srcObject = null;
  release();
  show('idle', '');
}

async function start(release) {
  const pc = new RTCPeerConnection();
  const audio = new Audio();
  audio.autoplay = true;
  const dataChannel = pc.createDataChannel('oai-events');
  call = { pc, audio, channel: dataChannel, mic: null, release };
  const mine = call;
  show('connecting', 'Connecting…');
  try {
    const response = await fetch('/api/voice/session', { method: 'POST' });
    const session = await response.json();
    if (!response.ok) throw new Error(session.error || 'Voice is unavailable.');
    if (call !== mine) return;
    mine.mic = await navigator.mediaDevices.getUserMedia({ audio: true });
    if (call !== mine) return mine.mic.getTracks().forEach(t => t.stop()); // hung up while connecting
    pc.addTrack(mine.mic.getAudioTracks()[0], mine.mic);
    pc.ontrack = e => { audio.srcObject = e.streams[0]; };
    pc.onconnectionstatechange = () => { if (call === mine && ['failed', 'closed'].includes(pc.connectionState)) hangUp(); };
    dataChannel.onmessage = e => onEvent(JSON.parse(e.data), mine);
    dataChannel.onopen = () => {
      if (call !== mine) return;
      send({ type: 'session.update', session: { type: 'realtime', instructions: `${INSTRUCTIONS}\nIt is now ${new Date().toString()}.`,
        tools: TOOLS, tool_choice: 'auto', audio: { input: { turn_detection: { type: 'semantic_vad' } } } } });
      show('live', 'Live');
      poller = setInterval(checkChats, 5000);
    };
    await pc.setLocalDescription(await pc.createOffer());
    const answer = await fetch(session.calls_url, { method: 'POST', body: pc.localDescription.sdp,
      headers: { Authorization: 'Bearer ' + session.token, 'Content-Type': 'application/sdp' } });
    if (!answer.ok) throw new Error(`Azure refused the call (${answer.status}).`);
    if (call !== mine) return;
    await pc.setRemoteDescription({ type: 'answer', sdp: await answer.text() });
  } catch (error) {
    console.warn('[voice]', error);
    if (call !== mine) return;
    hangUp();
    show('error', error.name === 'NotAllowedError' ? 'Microphone blocked' : String(error.message || error));
  }
}
