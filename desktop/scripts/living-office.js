// Standalone, simulated activity only. Electron screen coordinates are already in DIPs.
const fs = require('node:fs');
const path = require('node:path');
const readline = require('node:readline');
const { spawn } = require('node:child_process');

const labels = new Map([
  ['local-audio', 'Reading test audio'], ['test-audio', 'Reading test audio'], ['pending', 'Month · pending'],
  ['March', 'Month · March'], ['April', 'Month · April'],
  ['interrupted', 'Interrupted · checking'], ['stopped', 'Stopped · April retained'],
]);

function bounds({ workArea: { x, y, width, height } }) {
  return { x: x + width - 284, y: y + height - 96, width: 272, height: 84 };
}

function sprite() {
  const root = path.resolve(__dirname, '../../src/roosta/static/vendor/lpc');
  // Roosta's down-facing Idle frame, in office-world.js layersOf order.
  return ['body', 'legs', 'feet', 'shirt', 'head', 'hair/hood'].map(layer => {
    const data = fs.readFileSync(path.join(root, layer, 'Roosta/Idle.png'), 'base64');
    return `<img alt="" src="data:image/png;base64,${data}">`;
  }).join('');
}

function controller(update, show, launch = spawn) {
  const root = path.resolve(__dirname, '../..');
  let child, stopping;
  function stop() {
    if (!child || stopping) return;
    stopping = true;
    child.stdin.end(); // EOF vetoes dispatch and cancels the owned session. No command channel.
    show('idle');
    update('Stopping…', true, true);
  }
  function start() {
    if (child) return;
    stopping = false;
    child = launch(path.join(root, '.venv/bin/python'),
      ['-m', 'scripts.living_office.conversation', '--local', '--controlled'],
      { cwd: root, stdio: ['pipe', 'pipe', 'inherit'] });
    const current = child;
    let verified = false, failed = false;
    function fail(error) {
      if (child !== current) return;
      failed = true;
      console.error(error.message);
      stop();
    }
    update('Preparing test audio', true);
    child.on('error', fail);
    child.stdin.on('error', fail);
    const input = readline.createInterface({ input: child.stdout });
    input.on('line', event => {
      if (child !== current || stopping) return;
      if (event !== 'idle' && !labels.has(event)) return fail(new Error('Unexpected fixture event'));
      if (event === 'stopped') verified = true;
      show(event);
      if (labels.has(event)) update(labels.get(event), true);
    });
    child.once('close', code => {
      child = null;
      show('idle');
      if (failed || code !== 0 || (!stopping && !verified)) update('Test failed · see terminal', false);
      else update(stopping ? 'Test stopped' : 'Test complete', false);
    });
  }
  return { start, stop, active: () => Boolean(child) };
}

function overlays(BrowserWindow, screen, stop) {
  const art = sprite();
  let windows = [], model = '', generation = 0;
  for (const name of ['display-added', 'display-removed', 'display-metrics-changed']) {
    screen.on(name, () => {
      stop();
      generation++;
      model = '';
      for (const win of windows) win.destroy();
      windows = [];
    });
  }
  return async function show(event) {
    const frame = ++generation;
    if (event === 'local-audio') model = 'Test audio · Apple · no mic';
    if (event === 'test-audio') model = 'Test audio · script · no mic';
    if (event === 'display-check') model = 'AppKit · no input posted';
    const label = event === 'display-check' ? 'Checking click-through' : labels.get(event);
    if (!label || !model) {
      model = '';
      windows.forEach(win => win.hide());
      return;
    }
    if (!windows.length) {
      for (const display of screen.getAllDisplays()) {
        const win = new BrowserWindow({ ...bounds(display), show: false, frame: false, transparent: true,
          focusable: false, alwaysOnTop: true, skipTaskbar: true, webPreferences: { sandbox: true } });
        win.setIgnoreMouseEvents(true);
        win.webContents.on('render-process-gone', stop);
        windows.push(win);
      }
      if (!windows.length) throw new Error('No display available');
    }
    const page = `<meta charset="utf-8"><meta http-equiv="Content-Security-Policy"
      content="default-src 'none'; img-src data:; style-src 'unsafe-inline'">
      <style>body{margin:0;background:#241c32;color:white;font:15px system-ui;padding:10px 0 10px 64px}
      div{position:absolute;left:0;width:64px;height:64px;overflow:hidden}img{position:absolute;top:-128px}</style>
      <div>${art}</div><b>Roosta · Simulation</b><br>${label}<br><small>${model}</small>`;
    try {
      await Promise.all(windows.map(win => win.loadURL('data:text/html;charset=utf-8,' + encodeURIComponent(page))));
      if (generation === frame) windows.forEach(win => win.showInactive());
      return windows;
    } catch (error) {
      if (generation === frame) throw error;
    }
  };
}

async function run() {
  const { app, BrowserWindow, Menu, nativeImage, powerMonitor, screen, Tray } = require('electron');
  app.dock?.hide();
  await app.whenReady();
  app.on('window-all-closed', () => {}); // Layout changes discard windows, not the menu.
  let session;
  const show = overlays(BrowserWindow, screen, () => session?.stop());
  if (process.argv.includes('--check-overlay')) {
    await require('./check-overlay')({ BrowserWindow, screen }, bounds, show);
    app.quit();
    return;
  }

  if (!process.argv.includes('--controls')) {
    const input = readline.createInterface({ input: process.stdin });
    for await (const event of input) await show(event);
    app.quit();
    return;
  }

  const icon = nativeImage.createFromPath(path.join(__dirname, '../src/roosta.png')).resize({ height: 18 });
  const tray = new Tray(icon);
  let quitting = false;
  session = controller(update, event => show(event).catch(error => {
    console.error(error.message);
    session.stop();
  }));
  function update(status, active, stopping = false) {
    tray.setTitle(active ? 'Roosta test ●' : 'Roosta test');
    tray.setToolTip(status);
    tray.setContextMenu(Menu.buildFromTemplate([
      { label: status, enabled: false },
      { label: 'Apple Speech · local test audio · no mic or device input', enabled: false },
      { type: 'separator' },
      { label: 'Start test conversation', enabled: !active, click: session.start },
      { label: 'Stop test', enabled: active && !stopping, click: session.stop },
      { type: 'separator' },
      { label: 'Quit Roosta test', click: () => app.quit() },
    ]));
    if (quitting && !active) app.quit();
  }
  update('Idle', false);
  app.on('before-quit', event => {
    if (session.active()) {
      event.preventDefault();
      quitting = true;
      session.stop();
    }
  });
  for (const event of ['lock-screen', 'suspend', 'user-did-resign-active']) powerMonitor.on(event, session.stop);
}

module.exports = { bounds, sprite, controller, overlays };
if (process.type === 'browser') run().catch(error => { console.error(error); process.exit(1); });
