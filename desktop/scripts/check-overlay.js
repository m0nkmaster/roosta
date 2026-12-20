const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const path = require('node:path');
const readline = require('node:readline');

module.exports = async function checkOverlay({ BrowserWindow, screen }, bounds, show) {
  const observer = spawn('/usr/bin/swift', [path.join(__dirname, 'check-overlay.swift')],
    { stdio: ['pipe', 'pipe', 'inherit'], timeout: 20000 });
  const replies = readline.createInterface({ input: observer.stdout })[Symbol.asyncIterator]();
  const displays = screen.getAllDisplays();
  const witnesses = [];
  async function expectHit(win, display, phase) {
    const rect = bounds(display);
    assert.deepEqual(win.getBounds(), rect);
    assert.ok(win.isVisible() && !win.isFocused() && !win.isFocusable());
    // Only the native window ID is needed, not a capture stream.
    const id = win.getMediaSourceId().split(':')[1];
    observer.stdin.write(`${id} ${rect.x} ${rect.y} ${rect.width} ${rect.height}\n`);
    const reply = await replies.next();
    if (reply.value !== 'ok') throw new Error(`${phase}: ${reply.value || 'observer unavailable'}`);
  }
  try {
    assert.ok(displays.length && (await replies.next()).value === 'ready', 'AppKit observer unavailable');
    for (const display of displays) {
      const win = new BrowserWindow({ ...bounds(display), show: false, focusable: false, frame: false,
        alwaysOnTop: true, webPreferences: { sandbox: true } });
      witnesses.push(win);
      await win.loadURL('data:text/html,<body style="background:teal;color:white">Roosta test witness');
      win.showInactive();
      await expectHit(win, display, 'witness');
    }
    const overlays = await show('display-check');
    assert.equal(overlays.length, displays.length);
    for (const [i, win] of overlays.entries()) {
      const display = displays[i];
      assert.deepEqual(win.getBounds(), bounds(display));
      assert.ok(win.isVisible() && !win.isFocused() && !win.isFocusable());
      await expectHit(witnesses[i], display, 'click-through');
      // Positive control: a hidden or mispositioned overlay must not pass this test.
      win.setIgnoreMouseEvents(false);
      await expectHit(win, display, 'mouse enabled');
      win.setIgnoreMouseEvents(true);
      await expectHit(witnesses[i], display, 'click-through restored');
      console.log(`Display ${i + 1} (${display.scaleFactor}x): AppKit hit targets verified`);
    }
  } finally {
    observer.stdin.end();
    await show('idle');
    for (const win of witnesses) win.destroy();
  }
};
