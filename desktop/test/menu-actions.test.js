const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");

test("View Logs loads worker output and activity", async () => {
  const main = fs.readFileSync(path.join(__dirname, "../src/main.js"), "utf8");
  const source = main.slice(main.indexOf("async function readSkillLogs("), main.indexOf("function registerIpc("));
  const responses = new Map([
    ["http://fixture/api/tasks", [{ id: "worker", last_output: { summary: "Completed" } }]],
    ["http://fixture/api/activity?limit=100", [{ id: "run", label: "Worker run" }]],
  ]);
  const logs = await require("node:vm").runInNewContext(source + "\nreadSkillLogs()", {
    BASE_URL: "http://fixture",
    fetch: async url => ({ ok: responses.has(url), json: async () => responses.get(url) }),
    buildSkillLogs: require("../src/skill-logs").buildSkillLogs,
    supervisor: { log: { read: () => "" } },
  });
  assert.equal(logs.skillRuns[0]?.summary, "Completed");
  assert.equal(logs.recentRuns[0]?.label, "Worker run");
});

test("Settings and both Restart menu entries dispatch their actions", () => {
  const main = fs.readFileSync(path.join(__dirname, "../src/main.js"), "utf8");
  const source = main.slice(main.indexOf("function createApplicationMenu()"), main.indexOf("function showPage("));
  let menu, trayMenu;
  const actions = [];
  require("node:vm").runInNewContext(source + "\ncreateApplicationMenu(); updateTray()", {
    Menu: { buildFromTemplate: items => items, setApplicationMenu: items => { menu = items; } },
    tray: { setToolTip() {}, setContextMenu: items => { trayMenu = items; } },
    runnerStatus: "ready", activeCount: 0, notificationsOn: () => false,
    showPage: route => actions.push(route), restartRunner: () => actions.push("restart"),
    showLogs() {}, refreshAssistant() {}, sendTestNotification() {},
  });
  const appMenu = menu.find(item => item.label === "Roosta").submenu;
  const settings = appMenu.find(item => item.label === "Settings…");
  assert.equal(settings.accelerator, "CommandOrControl+,");
  settings.click();
  for (const items of [appMenu, trayMenu]) items.find(item => item.label === "Restart Roosta").click();
  assert.deepEqual(actions, ["/settings", "restart", "restart"]);
});

test("packaged notifications keep the same bundle and signing identity", async () => {
  const source = fs.readFileSync(path.join(__dirname, "../scripts/package.js"), "utf8");
  let bundleId, signature;
  const modules = {
    "@electron/packager": { packager: async options => { bundleId = options.appBundleId; return ["/build"]; } },
    "node:fs": { existsSync: () => true, readFileSync: () => '__version__ = "1"', cpSync() {} },
    "node:path": path,
    "node:child_process": { execFileSync(tool, args) {
      if (args[0] === "--version") return "roosta 1";
      if (tool === "/usr/bin/codesign" && args.includes("--sign")) signature = args;
    } },
  };
  await require("node:vm").runInNewContext(source, {
    __dirname, require: name => modules[name], process: { env: {} }, console,
  });
  assert.equal(bundleId, "com.m0nkmaster.roosta");
  assert.equal(signature[signature.indexOf("--identifier") + 1], bundleId);
  assert.equal(signature[signature.indexOf("--sign") + 1], "Assistant Local Notifications");
});

test("workspace setup asks for adoption and treats Cancel as refusal", async () => {
  const vm = require("node:vm");
  const main = fs.readFileSync(path.join(__dirname, "..", "src", "main.js"), "utf8");
  const promptSource = main.slice(main.indexOf("async function confirmWorkspaceSetup("), main.indexOf("async function initialise("));
  let response = 0;
  const dialogs = [];
  let visible = false;
  const window = { show: () => { visible = true; } };
  const confirm = vm.runInNewContext(`${promptSource}; confirmWorkspaceSetup`, {
    mainWindow: window,
    dialog: { showMessageBox: async (parent, options) => {
      assert.equal(parent, window);
      assert.equal(visible, true, "show the startup window before its modal dialog");
      dialogs.push(options);
      return { response };
    } },
  });
  assert.equal(await confirm({ workspaceDir: "/workspace" }), true);
  assert.equal(dialogs[0].buttons[0], "Adopt folder");
  response = 1;
  assert.equal(await confirm({ workspaceDir: "/workspace" }), false);
  assert.equal(dialogs[1].message, "Adopt this folder as your Roosta workspace?");
  assert.equal(dialogs[1].buttons[0], "Adopt folder");
  assert.equal(dialogs[1].buttons[dialogs[1].cancelId], "Cancel");
});

test("missing workspace recovery chooses and remembers an existing Roosta workspace", async (t) => {
  const vm = require("node:vm");
  const main = fs.readFileSync(path.join(__dirname, "..", "src", "main.js"), "utf8");
  const source = main.slice(main.indexOf("async function chooseWorkspace("), main.indexOf("async function refreshAssistant("));
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), "roosta-choose-workspace-"));
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }));
  const workspace = path.join(directory, "workspace");
  fs.mkdirSync(path.join(workspace, ".office"), { recursive: true });
  let selected = directory;
  let recoveryMessage = "";
  let saved;
  const supervisor = {};
  const choose = vm.runInNewContext(`${source}; chooseWorkspace`, {
    CONFIG_FILE: "/config.json",
    dialog: { showOpenDialog: async () => ({ canceled: false, filePaths: [selected] }) },
    fs,
    mainWindow: {},
    path,
    readJson: () => ({ host: "127.0.0.1" }),
    runnerStatus: "ready",
    showRecovery: (message) => { recoveryMessage = message; },
    startRunner: async () => {},
    supervisor,
    writeJson: (_file, value) => { saved = value; },
  });

  assert.equal((await choose()).ok, false);
  assert.match(recoveryMessage, /not a Roosta workspace/);
  selected = workspace;
  assert.equal((await choose()).ok, true);
  assert.equal(supervisor.workspaceDir, workspace);
  assert.equal(saved.host, "127.0.0.1");
  assert.equal(saved.workspace, workspace);
});

test("notifications turned off in Settings are marked seen, not shown", () => {
  const vm = require("node:vm");
  const main = fs.readFileSync(path.join(__dirname, "..", "src", "main.js"), "utf8");
  const source = main.slice(main.indexOf("function notificationsOn()"), main.indexOf("function sendTestNotification()"));
  for (const [config, expected] of [[{}, "shown"], [{ notifications: false }, "confirmed"]]) {
    const calls = [];
    const deliver = vm.runInNewContext(`${source}; deliverNotices`, {
      CONFIG_FILE: "config.json",
      readJson: () => config,
      notificationsEnabled: require("../src/notification-state").notificationsEnabled,
      showNotice: (notice) => calls.push(["shown", notice.id]),
      notificationState: { confirm: (notice) => calls.push(["confirmed", notice.id]) },
    });
    deliver([{ kind: "item", id: "a" }, { kind: "item", id: "b" }]);
    assert.deepEqual(calls, [[expected, "a"], [expected, "b"]]);
  }
});

test("ordinary external navigation only opens HTTP and HTTPS", () => {
  const main = fs.readFileSync(path.join(__dirname, "..", "src", "main.js"), "utf8");
  const opener = main.slice(main.indexOf("function openExternal(raw)"), main.indexOf("function hardenWindow("));
  const opened = [];
  const open = require("node:vm").runInNewContext(opener + "\nopenExternal", {
    URL, process: { platform: "darwin" }, shell: { openExternal: url => opened.push(url) },
  });
  for (const url of ["https://example.org/", "http://example.org/", "file:///tmp/test",
    "x-apple.systempreferences:com.apple.Notifications-Settings.extension", "invalid"]) open(url);
  assert.deepEqual(opened, ["https://example.org/", "http://example.org/"]);
});

test("dashboard destinations use the existing page frame when voice is configured", async () => {
  const main = fs.readFileSync(path.join(__dirname, "../src/main.js"), "utf8");
  const code = main.slice(main.indexOf("function loadDashboard("), main.indexOf("function showPage("));
  const vm = require("node:vm");
  const base = "http://127.0.0.1:7667";
  const navigate = vm.runInNewContext(code + "\nloadDashboard", {
    allowedDashboardUrl: url => new URL(url).origin === base, NO_CACHE_HEADERS: "", console,
  });
  const destinations = [];
  const frame = { name: "roosta-dashboard", url: base + "/assistant", reload: () => destinations.push("reload"),
    executeJavaScript: async code => vm.runInNewContext(code, {location: {assign: url => destinations.push(url)}}) };
  const frames = [frame];
  const window = { webContents: {mainFrame: {frames}, getURL: () => frame.url}, loadURL: url => destinations.push("window " + url) };
  navigate(window, base + "/settings#updates");
  navigate(window, frame.url);
  frames.pop();
  navigate(window, base + "/runner");
  assert.deepEqual(destinations, [base + "/settings#updates", "reload", "window " + base + "/runner"]);
});

test("Keep editing cancels quit before stopping the runner until a close is accepted", async () => {
  const vm = require("node:vm");
  const { EventEmitter } = require("node:events");
  const main = fs.readFileSync(path.join(__dirname, "..", "src", "main.js"), "utf8");
  const windowCode = main.slice(main.indexOf("function createMainWindow()"), main.indexOf("function createTray()"));
  const quitCode = main.slice(main.indexOf('app.on("before-quit"'));
  const app = new EventEmitter();
  const scheduled = [];
  let stopped = 0, quits = 0, hidden = 0, callsEnded = 0, choice = 0, finishStop;
  const context = {
    app, path, __dirname, settings: {}, hardenWindow() {}, saveSettings() {}, clearInterval() {}, pollTimer: 1,
    setImmediate: callback => scheduled.push(callback),
    BrowserWindow: class extends EventEmitter {
      webContents = Object.assign(new EventEmitter(), {executeJavaScript: async code => {
        await vm.runInNewContext(code, {window: {roostaVoice: Promise.resolve({hangUp: () => { callsEnded++; }})}});
      }});
      loadFile() {}
      hide() { hidden++; }
    },
    dialog: { showMessageBoxSync(_window, options) {
      assert.equal(options.buttons[options.cancelId], "Keep editing");
      return choice;
    } },
    supervisor: { stop() { stopped++; return new Promise(resolve => { finishStop = resolve; }); } },
  };
  app.quit = () => { quits++; };
  const win = vm.runInNewContext(`let mainWindow, isQuitting=false, shutdownComplete=false;
    ${windowCode}\n${quitCode}\ncreateMainWindow(); mainWindow`, context);
  function prevented(emitter, name) {
    let result = false;
    emitter.emit(name, { preventDefault() { result = true; } });
    return result;
  }

  app.emit("before-quit");
  assert.equal(prevented(win, "close"), false);
  assert.equal(prevented(win.webContents, "will-prevent-unload"), false);
  assert.equal(prevented(win, "close"), true);
  assert.equal(hidden, 1);
  await Promise.resolve();
  assert.equal(callsEnded, 1);
  assert.equal(stopped, 0);
  assert.equal(quits, 0);

  choice = 1;
  app.emit("before-quit");
  assert.equal(prevented(win, "close"), false);
  assert.equal(prevented(win.webContents, "will-prevent-unload"), true);
  assert.equal(stopped, 0);
  assert.equal(prevented(app, "will-quit"), true);
  assert.equal(stopped, 1);
  assert.equal(quits, 0);
  finishStop();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(quits, 0);
  assert.equal(scheduled.length, 1);
  scheduled[0]();
  assert.equal(quits, 1);
  assert.equal(prevented(app, "will-quit"), false);
  assert.equal(stopped, 1);
});

test("an in-flight health poll cannot restart a stopped runner before explicit retry", async () => {
  const main = fs.readFileSync(path.join(__dirname, "../src/main.js"), "utf8");
  const source = main.slice(main.indexOf("let pollInFlight"), main.indexOf("async function restartRunner"));
  let fail, starts = 0;
  const response = new Promise((_, reject) => { fail = reject; });
  const ctx = {runnerStatus: "ready", missedHealthChecks: 2, notificationState: {}, updateTray() {},
    BASE_URL: "http://fixture", POLL_INTERVAL_MS: 5000, AbortSignal, fetch: () => response,
    supervisor: {child: null, restartCount: 2, start: async () => { starts++; }}};
  const api = require("node:vm").runInNewContext(source + "\n({pollDashboard,startRunner})", ctx);
  const poll = api.pollDashboard();
  ctx.runnerStatus = "stopped";
  fail(Error("offline"));
  await poll;
  await api.pollDashboard();
  assert.equal(starts, 0);
  assert.equal(ctx.runnerStatus, "stopped");
  await api.startRunner();
  assert.equal(starts, 1);
  assert.equal(ctx.supervisor.restartCount, 0);
});

test("notification history follows the serving workspace across A, B and A", () => {
  const main = fs.readFileSync(path.join(__dirname, "../src/main.js"), "utf8");
  const source = main.slice(main.indexOf("function useNotificationWorkspace"), main.indexOf("function saveSettings"));
  const files = new Map();
  const ctx = {stateFile: null, notificationState: null, path, createHash: require("node:crypto").createHash,
    NotificationState: require("../src/notification-state").NotificationState, app: {getPath: () => "/fixture"},
    readJson: (k, fallback) => files.get(k) || fallback, writeJson: (k, v) => files.set(k, v)};
  const api = require("node:vm").runInNewContext(source + "\n({useNotificationWorkspace,saveState})", ctx);
  const counts = [];
  for (const workspace of ["/workspace-a", "/workspace-b", "/workspace-a"]) {
    api.useNotificationWorkspace(workspace);
    const notices = ctx.notificationState.observeBoard([{id: "same", new: true}]);
    counts.push(notices.length);
    notices.forEach(n => ctx.notificationState.confirm(n));
    api.saveState();
  }
  assert.deepEqual(counts, [1, 1, 0]);
});
