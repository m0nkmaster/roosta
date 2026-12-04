// Run the shipped page handlers against controlled responses, including reversed completions.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");
const root = path.join(__dirname, "../src/roosta/static");
const noop = () => {};

function handler(file, start, end, name, context) {
  const page = fs.readFileSync(path.join(root, file), "utf8");
  const a = page.indexOf(start), b = page.indexOf(end, a + 1);
  assert(a >= 0 && b > a);
  return vm.runInNewContext(page.slice(a, b) + "\n" + name, context);
}

function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return { promise, resolve };
}

test("document copy and reader keep the latest revision after a delayed link lookup", async () => {
  const links = deferred(), waiting = deferred(), elements = {};
  let content = "old";
  const ctx = {
    editor: { active: () => false, setPath: noop }, location: { search: "?path=test.md", hash: "" },
    loadToken: 0, shownVersion: null, shownMarkdown: "", safeReturnUrl: noop, URLSearchParams,
    document: { getElementById: id => elements[id] ??= {}, querySelector: () => null },
    window: { scrollY: 0, scrollTo: noop }, renderProperties: noop, linkedHeading: noop,
    fetch: async () => ({ ok: true, json: async () => ({ content, path: "test.md", title: "Test" }) }),
    workspacePaths: text => { if (text === "old") { waiting.resolve(); return links.promise; } return []; },
    wikiLinks: text => text, safeMarkdown: text => text, keepLinksInPage: noop,
  };
  const load = handler("document.html", "async function loadDocument", "function linkedHeading", "loadDocument", ctx);
  const old = load();
  await waiting.promise;
  content = "new";
  await load();
  links.resolve([]);
  await old;
  assert.equal(elements.document.innerHTML, "new");
  assert.equal(ctx.shownMarkdown, "new");
  await load();
  assert.equal(elements.document.innerHTML, "new");
  assert.equal(ctx.shownMarkdown, "new");
});

test("rejected close preserves the selected card and permits retry", async () => {
  let ok = false;
  const dropped = [], notices = [];
  const close = handler("assistant.html", "async function closeItem", "async function snoozeItem", "closeItem", {
    activeId: "item", docEditor: {leave: () => true}, fetch: async () => ({ok, json: async () => ({closed: true, warning: "Cleanup pending"})}),
    dropItem: id => dropped.push(id), showClosedNotice: (...args) => notices.push(args),
    closedLabel: id => id, trackUsage: noop,
  });
  await close("item");
  assert.equal(notices[0][1].error, true);
  assert.deepEqual(dropped, []);
  ok = true;
  await close("item");
  assert.deepEqual(dropped, ["item"]);
  assert.equal(notices[1][0], "Cleanup pending");
});

test("Run now recovers after rejection with an unchanged row", async () => {
  const button = {isConnected: true};
  let ok = false;
  const run = handler("index.html", "async function runNow", "// First click", "runNow", {
    fetch: async () => ({ok}), refresh: noop,
  });
  await run("worker", button);
  assert.equal(button.disabled, false);
  ok = true;
  await run("worker", button);
  assert.equal(button.textContent, "Run now");
});

test("Office accepts the latest valid task snapshot once", async () => {
  const first = deferred(), observed = [];
  const ctx = { fetch: () => first.promise, DEMO: false, selected: null, tasks: [],
    document: {getElementById: () => ({})}, assign: noop, events: rows => observed.push(rows),
    pollActivity: noop, pollKanban: noop, updateHud: noop, updateRoster: noop, updateTicker: noop };
  const poll = handler("office-data.js", "let demoCache", "// ===", "poll", ctx);
  const old = poll();
  const response = (ok, data) => ({ok, json: async () => data});
  ctx.fetch = async () => response(true, [{run_count: 2}]);
  await poll();
  first.resolve(response(true, [{run_count: 1}]));
  await old;
  for (const ok of [false, true]) {
    ctx.fetch = async () => response(ok, {error: "unavailable"});
    await poll();
  }
  assert.deepEqual(observed, [[{run_count: 2}]]);
  assert.deepEqual(ctx.tasks, [{run_count: 2}]);
});

test("folder navigation only publishes the latest destination", async () => {
  const old = deferred(), next = deferred();
  const ctx = { browser: {}, render: noop, document: {querySelector: () => null},
    request: url => url.endsWith("first") ? old.promise : next.promise };
  const browse = handler("workspace-settings.js", "let browseGeneration", "function openPanel", "browse", ctx);
  const first = browse("first"), second = browse("second");
  assert.equal(ctx.browser.listing, null);
  next.resolve({path: "second"});
  await second;
  old.resolve({path: "first"});
  await first;
  assert.equal(ctx.browser.listing.path, "second");
});

test("Pulse retries project briefing on reselection", async () => {
  let calls = 0;
  const ctx = { briefs: new Map(), briefErrors: new Map(), renderDetail: noop,
    fetch: async () => { if (++calls === 1) throw Error("offline"); return {ok: true, json: async () => "brief"}; } };
  const load = handler("pulse.html", "async function loadBrief", "function provenanceBadge", "loadBrief", ctx);
  await load("project");
  await load("project");
  assert.equal(ctx.briefs.get("project"), "brief");
  assert.equal(ctx.briefErrors.size, 0);
});

test("bad cached or fetched pages recover on the next discovery", async () => {
  let stored = '{"error":true}', ok = false;
  const ctx = {PAGES_KEY: "pages", localStorage: {getItem: () => stored, setItem: (_, value) => {stored = value;}},
    document: {querySelector: () => null}, cachedCount: noop, setNavCount: noop, setAssistantReturn: noop,
    fetch: async () => ({ok, json: async () => ok ? [{url: "/pages/notes/", title: "Notes"}] : {error: true}})};
  const api = handler("nav-count.js", "function validPages", "// Header links", "({cachedPages,refreshPages})", ctx);
  await api.refreshPages();
  assert.equal(api.cachedPages().length, 0);
  ok = true;
  await api.refreshPages();
  assert.equal(api.cachedPages()[0].title, "Notes");
});

test("chat displays literal tags and blank lines when Markdown is unavailable", () => {
  const render = handler("assistant.html", "const esc=s", "const escAttr=", "userMd", {
    document: {createElement: () => ({})},
  });
  assert.equal(render("<tag>&\n\nnext"), "&lt;tag&gt;&amp;<br><br>next");
});

test("Office reports overlapping failures and recovers in request order", async () => {
  const hud = {textContent: "reading the shift roster"};
  let activities = 0, boards = 0;
  const ctx = {DEMO: false, selected: null, document: {getElementById: () => hud},
    assign: noop, events: noop, updateHud: () => { hud.textContent = "online"; },
    updateRoster: noop, updateTicker: noop, pollActivity: () => activities++, pollKanban: () => boards++};
  const poll = handler("office-data.js", "let demoCache", "// ===", "poll", ctx);
  function request() {
    const reply = deferred();
    ctx.fetch = () => reply.promise;
    const done = poll();
    return async rows => {
      reply.resolve({ok: Boolean(rows), json: async () => rows});
      await done;
    };
  }
  const slowSuccess = request(), firstFailure = request();
  const lateFailure = request(), recovery = request();
  await firstFailure();
  assert.match(hud.textContent, /lost contact/);

  await slowSuccess(["earlier snapshot"]);
  assert.deepEqual(ctx.tasks, ["earlier snapshot"]);
  assert.match(hud.textContent, /lost contact/);
  assert.equal(activities, 1);
  assert.equal(boards, 1);
  await recovery(["recovered"]);
  assert.equal(hud.textContent, "online");
  await lateFailure();
  assert.equal(hud.textContent, "online");
  assert.deepEqual(ctx.tasks, ["recovered"]);
});

test("relative document lookup accepts only known workspace targets", () => {
  const script = fs.readFileSync(path.join(root, "safe-markdown.js"), "utf8");
  const href = vm.runInNewContext(script + "\nrelativeDocumentHref");
  const paths = ["projects/a/notes.md", "projects/b/README.md"];
  const base = "projects/a/README.md";
  assert.equal(href("notes.md", paths, base), "/document?path=projects%2Fa%2Fnotes.md");
  assert.equal(href("../b/README.md#x", paths, base), "/document?path=projects%2Fb%2FREADME.md#x");
  for (const other of ["../../../etc.md", "gone.md", "https://example.test/a.md"]) {
    assert.equal(href(other, paths, base), "");
  }
});
