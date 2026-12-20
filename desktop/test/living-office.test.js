const test = require('node:test');
const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const { PassThrough } = require('node:stream');
const { bounds, sprite, controller, overlays } = require('../scripts/living-office');

test('fixture uses all six Roosta layers and display-local DIP bounds', () => {
  assert.equal(sprite().match(/data:image\/png;base64,iVBOR/g).length, 6);
  for (const scaleFactor of [1, 2]) {
    const workArea = { x: -1920, y: -200, width: 1920, height: 1080 };
    assert.deepEqual(bounds({ workArea, scaleFactor }), { x: -284, y: 784, width: 272, height: 84 });
  }
});

test('a changed layout stops the session and discards pending renders until a new start', async () => {
  const left = { scaleFactor: 1, workArea: { x: -1920, y: -200, width: 1920, height: 1080 } };
  const right = { scaleFactor: 2, workArea: { x: 0, y: 24, width: 1800, height: 1100 } };
  const screen = new EventEmitter();
  screen.getAllDisplays = () => [left, right];
  const windows = [];
  let stops = 0;
  class Window {
    constructor(options) {
      this.options = options;
      this.webContents = new EventEmitter();
      windows.push(this);
    }
    setIgnoreMouseEvents(ignore) { this.ignored = ignore; }
    loadURL() { return Promise.resolve(); }
    showInactive() { this.visible = true; }
    destroy() { this.destroyed = true; }
  }
  const show = overlays(Window, screen, () => stops++);
  assert.equal(windows.length, 0);
  const loading = show('local-audio');
  screen.emit('display-removed');
  await loading;
  assert.equal(stops, 1);
  assert.equal(windows.length, 2);
  assert.ok(windows.every(win => win.destroyed && !win.visible && win.ignored && !win.options.focusable));
  screen.getAllDisplays = () => [right];
  await show('pending');
  assert.equal(windows.length, 2);
  await show('local-audio');
  assert.equal(windows.length, 3);
  assert.equal(windows[2].options.x, bounds(right).x);
  assert.ok(windows[2].visible && windows[2].ignored);
  screen.emit('display-metrics-changed');
  screen.emit('display-added');
  assert.equal(stops, 3);
  assert.ok(windows[2].destroyed);
});

test('controls start one local session, close its stop pipe and wait for cleanup', () => {
  const frames = [], states = [], children = [];
  const session = controller(status => states.push(status), event => frames.push(event), (python, args) => {
    assert.ok(python.endsWith('/.venv/bin/python'));
    assert.deepEqual(args, ['-m', 'scripts.living_office.conversation', '--local', '--controlled']);
    const child = Object.assign(new EventEmitter(), { stdin: new PassThrough(), stdout: new PassThrough() });
    children.push(child);
    return child;
  });
  assert.equal(children.length, 0);
  session.start();
  session.start();
  const [child] = children;
  child.stdout.write('local-audio\npending\n');
  session.stop();
  session.stop();
  assert.equal(child.stdin.writableEnded, true);
  child.stdout.write('April\nstopped\n');
  assert.deepEqual(frames, ['local-audio', 'pending', 'idle']);
  session.start();
  assert.equal(children.length, 1);
  assert.equal(session.active(), true);
  child.emit('close', 0);
  assert.equal(states.at(-1), 'Test stopped');
  assert.equal(session.active(), false);
  session.start();
  children[1].stdout.write('local-audio\nApril\n');
  children[1].emit('close', 0);
  assert.match(states.at(-1), /failed/); // Exit code alone is not a verified stop.
  session.start();
  children[2].stdout.write('local-audio\ninterrupted\nstopped\nidle\n');
  children[2].emit('close', 0);
  assert.equal(states.at(-1), 'Test complete');
});
