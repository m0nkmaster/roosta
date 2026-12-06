// Drive the native button through Chrome's debugging pipe without a listening socket.
const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const {writeFileSync} = require('node:fs');
const {join} = require('node:path');
const [chrome, url, width, directory] = process.argv.slice(2);
const browser = spawn(chrome, ['--headless', '--disable-gpu', '--no-sandbox', '--remote-debugging-pipe',
  '--disable-background-networking', '--allow-file-access-from-files', '--user-data-dir=' + join(directory, 'browser')],
  {stdio:['ignore', 'ignore', 'inherit', 'pipe', 'pipe']});

const replies = browser.stdio[4].setEncoding('utf8')[Symbol.asyncIterator]();
let sequence = 0, pending = '', sessionId;
async function call(method, params = {}) {
  const id = ++sequence;
  browser.stdio[3].write(JSON.stringify({id, method, params, sessionId}) + '\0');
  for (;;) {
    const end = pending.indexOf('\0');
    if (end === -1) {
      const {value, done} = await replies.next();
      assert(!done, 'Chrome closed its debugging pipe');
      pending += value;
      continue;
    }
    const message = JSON.parse(pending.slice(0, end));
    pending = pending.slice(end + 1);
    if (message.id !== id) continue;
    assert(!message.error, JSON.stringify(message.error));
    return message.result;
  }
}
async function evaluate(expression) {
  const response = await call('Runtime.evaluate', {expression, awaitPromise:true, returnByValue:true});
  assert(!response.exceptionDetails, response.exceptionDetails?.exception?.description);
  return response.result.value;
}
async function key(key, code, virtualKey, text) {
  for (const type of ['keyDown', 'keyUp']) {
    await call('Input.dispatchKeyEvent', {type, key, code, windowsVirtualKeyCode:virtualKey,
      ...(type === 'keyDown' && text ? {text} : {})});
  }
}

async function test() {
  const {targetId} = await call('Target.createTarget', {url:'about:blank'});
  ({sessionId} = await call('Target.attachToTarget', {targetId, flatten:true}));
  await call('Emulation.setDeviceMetricsOverride', {width:Number(width), height:800, deviceScaleFactor:1, mobile:false});
  await call('Page.navigate', {url});
  await evaluate(`new Promise(resolve => {
    if (document.readyState === 'complete') resolve(); else addEventListener('load', resolve, {once:true});
  })`);
  // A real click runs native popover activation outside a JavaScript .click() call.
  const {x,y} = await evaluate(`(() => {
    const target = document.querySelector(innerWidth > 650 ? '.chat-ai-model' : '[popovertarget="chat-ai-panel"] svg');
    const r = target.getBoundingClientRect();
    if (!r.width) throw Error('Model picker target must be visible');
    return {x:r.left+r.width/2,y:r.top+r.height/2};
  })()`);
  for (const type of ['mousePressed','mouseReleased']) await call('Input.dispatchMouseEvent',{type,x,y,button:'left',clickCount:1});
  assert(await evaluate(`(async () => {
    const panel=document.querySelector('#chat-ai-panel'), trigger=panel.previousElementSibling;
    for(let i=0;i<30 && !panel.querySelector('[data-key="model:fast"]');i++) await new Promise(r=>setTimeout(r,20));
    const box=panel.getBoundingClientRect(), anchor=trigger.getBoundingClientRect();
    return panel.matches(':popover-open') && !!panel.querySelector('[data-key="model:fast"]') && box.bottom<=anchor.top && Math.abs(anchor.right-box.right)<=1;
  })()`), 'native click must show model choices above the sliders');
  await key('Escape','Escape',27);
  await evaluate(`
    const inputNode = document.querySelector('#input'), button = document.querySelector('#toggle-rail');
    const rail = document.getElementById(button.getAttribute('aria-controls'));
    const divider = document.querySelector('#inbox-divider'), queue = document.querySelector('#attention-queue');
    const rect = el => el.getBoundingClientRect();
    const span = el => innerWidth > 650 ? rect(el).width : rect(el).height;
    function typeDraft(text) {
      inputNode.value = text;
      inputNode.dispatchEvent(new Event('input', {bubbles:true}));
    }
    typeDraft('How is the release looking?');
    document.getElementById('send-message').click();
    chunk('The checklist is ready');
    typeDraft('Which item comes next?');
    const reply = document.querySelector('.msg.ai:last-child .bubble');
    const original = span(pane);
  `);
  // Tab to the disclosure from the top of the real page.
  for (let tabs = 0; tabs < 30 && !await evaluate('document.activeElement === button'); tabs++) {
    await key('Tab', 'Tab', 9);
  }
  const stages = [
    {expanded:true, text:'The checklist is ready', next:['Enter', 'Enter', 13, '\r'], chunk:' for review'},
    {expanded:false, text:'The checklist is ready for review', next:[' ', 'Space', 32, ' '], chunk:' today.'},
    {expanded:true, text:'The checklist is ready for review today.'}
  ];
  let spot;
  for (const {expanded, text, next, chunk} of stages) {
    const state = await evaluate(`({
      expanded:button.getAttribute('aria-expanded'), focused:document.activeElement === button,
      label:button.getAttribute('aria-label'), title:button.title,
      reachable:button.contains(document.elementFromPoint(rect(button).x + rect(button).width / 2,
        rect(button).y + rect(button).height / 2)), fits:rect(button).left >= 0 && rect(button).right <= innerWidth &&
        rect(button).top >= 0 && rect(button).bottom <= innerHeight,
      left:rect(button).left, bottom:innerHeight - rect(button).bottom,
      rail:rail.getClientRects().length > 0, divider:divider.getClientRects().length > 0,
      railWidth:Math.round(rect(queue).width), reportedWidth:Number(divider.getAttribute('aria-valuenow')),
      pane:span(pane), original, available:span(document.querySelector('.main')) - span(queue),
      selection:rail.querySelector('.active')?.dataset.id, item:new URLSearchParams(location.search).get('item'),
      draft:inputNode.value, mounted:inputNode.isConnected && reply.isConnected, text:reply.textContent,
      sent:submissions.map(s => s.item_id)
    })`);
    assert.equal(state.expanded, String(expanded));
    assert.equal(state.label, (expanded ? 'Hide' : 'Show') + ' inbox and chats');
    assert.equal(state.title, state.label);
    assert(state.focused && state.fits && state.reachable && state.mounted);
    // The toggle must not jump between states: same spot on wide screens, same edge when stacked.
    spot ??= state;
    assert(Math.abs(state.left - spot.left) <= 1, 'toggle should keep its horizontal position');
    if (Number(width) > 650) assert(Math.abs(state.bottom - spot.bottom) <= 1, 'toggle should stay at the rail foot');
    assert.equal(state.rail, expanded);
    assert.equal(state.divider, expanded && Number(width) > 650);
    if (expanded && state.divider) {
      assert.equal(state.reportedWidth, state.railWidth, 'visible separator must report its actual size');
    }
    assert.equal(state.selection, 'chat:0123456789ab');
    assert.equal(state.item, state.selection);
    assert.deepEqual(state.sent, [state.selection]);
    assert.equal(state.draft, 'Which item comes next?');
    if (expanded) assert.equal(state.pane, state.original);
    else assert(state.pane > state.original && Math.abs(state.pane - state.available) <= 1);
    assert.equal(state.text, text);
    if (next) {
      const {data} = await call('Page.captureScreenshot');
      writeFileSync(join(directory, expanded ? 'expanded.png' : 'collapsed.png'), Buffer.from(data, 'base64'));
      if (!expanded && Number(width) > 650) {
        await call('Emulation.setDeviceMetricsOverride', {width:Number(width), height:840, deviceScaleFactor:1, mobile:false});
        await evaluate('new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))');
      }
      await key(...next);
      await evaluate(`chunk(${JSON.stringify(chunk)})`);
    }
  }
  // A closed rail stays closed on the next page load.
  const loaded = async () => {
    for (let tries = 0; tries < 100; tries++) {
      if (await evaluate(`!window.stale && document.readyState === 'complete' && !!document.querySelector('#toggle-rail')`)) return;
      await new Promise(resolve => setTimeout(resolve, 50));
    }
    assert.fail('page did not reload');
  };
  const railState = () => evaluate(`({expanded:document.querySelector('#toggle-rail').getAttribute('aria-expanded'),
    list:document.querySelector('#rail').getClientRects().length > 0})`);
  await key('Enter', 'Enter', 13, '\r');
  await evaluate('window.stale = true; location.reload()');
  await loaded();
  assert.deepEqual(await railState(), {expanded:'false', list:false});
  await evaluate(`document.querySelector('#toggle-rail').click()`);
  await evaluate('window.stale = true; location.reload()');
  await loaded();
  assert.deepEqual(await railState(), {expanded:'true', list:true});
}
test().catch(error => { console.error(error); process.exitCode = 1; }).finally(() => browser.kill());
