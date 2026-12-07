"""Render real page CSS without the live runner, polling or external scripts."""
from pathlib import Path
import re
import shutil
import subprocess

import pytest

from chrome_probe import run_probe


STATIC = Path(__file__).parents[1] / 'src/roosta/static'


@pytest.fixture
def chrome():
    chrome = shutil.which('google-chrome') or shutil.which('chromium') or shutil.which('chromium-browser')
    if not chrome:
        mac = Path('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')
        if mac.is_file():
            chrome = str(mac)
    if not chrome:
        pytest.skip('Chrome or Chromium is required for layout checks')
    return chrome


@pytest.mark.parametrize('name,width,height', [('settings', 1600, 600), ('assistant', 650, 400)])
def test_page_fills_width_and_bottom_controls_remain_reachable(chrome, tmp_path, name, width, height):
    source = (STATIC / f'{name}.html').read_text()
    source = re.sub(r'<script\b[^>]*>[\s\S]*?</script>', '', source, flags=re.I)
    source = source.replace('/static/', STATIC.as_uri() + '/')
    probe = """
if (document.body.classList.contains('assistant-page')) {
  document.getElementById('pane').innerHTML = '<div class="conversation-header">Chat</div>' +
    '<div class="logwrap"><div class="log">' + '<div class="msg"><div class="bubble">A message to read.</div></div>'.repeat(40) +
    '</div></div><form class="form"><textarea class="input form-control"></textarea><button class="btn btn-primary">Send</button></form>';
} else {
  document.querySelectorAll('details').forEach(el => el.open = true);
}
const main = document.querySelector('main,.main');
for (const el of [main, document.querySelector('.logwrap')]) {
  if (el) el.scrollTo({top:el.scrollHeight, behavior:'instant'});
}
window.scrollTo({top:document.scrollingElement.scrollHeight, behavior:'instant'});
const composer = document.querySelector('.form');
const log = document.querySelector('.logwrap');
const result = {
  // clientWidth/Height exclude classic scrollbars (Linux and some macOS runners).
  width:document.documentElement.clientWidth, height:document.documentElement.clientHeight, mainWidth:main.getBoundingClientRect().width,
  mainBottom:main.getBoundingClientRect().bottom,
  composerBottom:composer?.getBoundingClientRect().bottom,
  logHeight:log?.clientHeight, logRemaining:log ? log.scrollHeight-log.clientHeight-log.scrollTop : null,
};
const output = document.createElement('pre');
output.id = 'layout-result'; output.textContent = JSON.stringify(result);
document.body.appendChild(output);
"""
    source = source.replace('</body>', '<script>' + probe + '</script></body>')
    page = tmp_path / 'page.html'
    page.write_text(source)
    result = run_probe(chrome, page, width, height, "layout-result")
    if name == 'settings':
        assert result['mainWidth'] == pytest.approx(result['width'], abs=1), result
        assert result['mainBottom'] <= result['height'] + 1, result
    else:
        assert result['composerBottom'] <= result['height'] + 1, result
        assert result['logHeight'] > 0 and abs(result['logRemaining']) <= 1, result


def test_chat_image_preview_closes_in_place(chrome, tmp_path):
    assistant = (STATIC / 'assistant.html').read_text()
    page_html = re.sub(r'<script\b[^>]*>[\s\S]*?</script>', '', assistant, flags=re.I)
    start = assistant.index("document.getElementById('pane').addEventListener('click'")
    listener = assistant[start:assistant.index('loadChatIdeas();', start)]
    probe = """
const pane = document.getElementById('pane'), dialog = document.getElementById('image-preview');
const url = location.href;
pane.innerHTML = '<button class="chat-attachment-image"><img alt="shot.png" src="data:,"></button>';
const thumb = pane.querySelector('img');
thumb.parentElement.focus(); thumb.click();
const opened = dialog.matches(':modal') && dialog.querySelector('img').src === thumb.src &&
  dialog.querySelector('img').alt === thumb.alt;
dialog.querySelector('button').click();
const result = document.createElement('pre'); result.id = 'preview-result';
result.textContent = JSON.stringify(opened && !dialog.open && document.activeElement === thumb.parentElement && location.href === url);
document.body.append(result);
"""
    page = tmp_path / 'chat-preview.html'
    page.write_text(page_html.replace('/static/', STATIC.as_uri() + '/').replace(
        '</body>', '<script>' + listener + probe + '</script></body>'))
    assert run_probe(chrome, page, 520, 600, 'preview-result') is True


def test_chat_code_copy_after_rerender(chrome, tmp_path):
    assistant = (STATIC / 'assistant.html').read_text()
    page_html = re.sub(r'<script\b[^>]*>[\s\S]*?</script>', '', assistant, flags=re.I)
    renderer = assistant[assistant.index('const esc='):assistant.index('const ctas=')]
    listener = assistant[assistant.index("markdownCopy.watch("):assistant.index('function showDocPane')]
    # Supply parsed Markdown locally. Exercise Roosta's sanitizer and clipboard event path.
    probe = r"""
const marked = {parse: source => source};
let copied = [];
function copyEvent() {
  const event = new Event('copy', {bubbles:true, cancelable:true});
  event.clipboardData = {setData: (type, text) => copied.push(text)};
  document.dispatchEvent(event);
  return event.defaultPrevented;
}
document.execCommand = command => command === 'copy' && copyEvent();
const pane = document.getElementById('pane');
pane.innerHTML = '<article class="msg ai"><div class="who">Assistant</div><div class="bubble"></div></article><textarea></textarea>';
const bubble = pane.querySelector('.bubble');
const sample = '<p>Example</p><pre><code class="language-js" onclick="oops()">  &lt;x&gt; &amp; `v`\\n\t  \n\n' +
  'x'.repeat(200) + '\n</code></pre>';
bubble.innerHTML = md('<pre><code>partial</code></pre>');
bubble.innerHTML = md(sample + '<pre><code>second</code></pre><button class="copy-code">fake</button>');
const buttons = bubble.querySelectorAll('button');
const code = bubble.querySelector('code');
buttons[0].focus();
const focusable = document.activeElement === buttons[0];
buttons[0].querySelector('svg').dispatchEvent(new MouseEvent('click', {bubbles:true}));
buttons[1].click();
const range = document.createRange();
range.setStart(code.firstChild, 0);
range.setEnd(code.firstChild, 4);
window.getSelection().removeAllRanges();
window.getSelection().addRange(range);
copyEvent();
pane.querySelector('textarea').focus();
const nativeInput = !copyEvent();
const bounds = buttons[0].getBoundingClientRect();
const pre = code.parentElement;
const result = {
  count: buttons.length, label: buttons[0].getAttribute('aria-label'), focusable,
  sanitized: !code.attributes.length, copied, nativeInput,
  fits: pre.scrollWidth > pre.clientWidth && bounds.left >= pre.getBoundingClientRect().right &&
    bounds.right <= document.documentElement.clientWidth
};
const output = document.createElement('pre');
output.id = 'code-result';
output.textContent = JSON.stringify(result);
document.body.append(output);
"""
    scripts = '<script>' + '\n'.join([(STATIC / 'markdown-copy.js').read_text(), renderer, listener, probe]) + '</script>'
    page = tmp_path / 'chat-copy.html'
    page.write_text(page_html.replace('/static/', STATIC.as_uri() + '/').replace('</body>', scripts + '</body>'))
    result = run_probe(chrome, page, 520, 600, 'code-result')
    assert result == {
        'count': 2, 'label': 'Copy code', 'focusable': True, 'sanitized': True,
        'copied': ['  <x> & `v`\\n\t  \n\n' + 'x' * 200 + '\n', 'second', '  <x'],
        'nativeInput': True, 'fits': True,
    }


@pytest.mark.parametrize('width', [1280, 390])
def test_settings_account_controls_during_model_discovery(chrome, tmp_path, width):
    # Only the AI panel talks to this in-memory API. Keep the page and its styles intact.
    source = (STATIC / 'settings.html').read_text()
    source = re.sub(r'<script\b[^>]*>[\s\S]*?</script>', '', source, flags=re.I)
    source = source.replace('/static/', STATIC.as_uri() + '/')
    fixture = Path(__file__).with_name('settings_account_probe.js').read_text()
    setup, interactions = fixture.split('// Run after the actual Settings script.')
    scripts = (setup, (STATIC / 'ai-settings.js').read_text(), interactions)
    page = tmp_path / 'settings.html'
    page.write_text(source.replace('</body>', ''.join('<script>' + js + '</script>' for js in scripts) + '</body>'))
    result = run_probe(chrome, page, width, 800, 'account-result')
    assert result == {'ok': True}, result


def test_workspace_settings_explains_pinned_core_and_recovery(chrome, tmp_path):
    source = (STATIC / 'settings.html').read_text()
    source = re.sub(r'<script\b[^>]*>[\s\S]*?</script>', '', source, flags=re.I)
    source = source.replace('/static/', STATIC.as_uri() + '/')
    # Network-free fixture. Only the Workspace settings script runs.
    probe = """
window.fetch = async () => ({ok: true, json: async () => ({
  managed_by: 'desktop', workspace: '/example/<b>notes</b>', version: '0.17.0',
  skills: {core: ['setup'], extensions: ['setup'], pending: [], problems: [], installed_path: '/installed/skills',
           review: {actor: ['.roosta/skill-archive/review-claude/actor']},
           forks: {actor: 'legacy copy, review against installed core', sender: 'core update available'}, archive: true}
})});
new MutationObserver((_, observer) => {
  observer.disconnect();
  const result = document.createElement('pre');
  result.id = 'ownership-result';
  result.textContent = JSON.stringify({folder: document.querySelector('[data-row="folder"] code').textContent,
    text: document.querySelector('[data-row="skills"]').innerText,
    ask: new URL(document.querySelector('[data-row="skills"] a').href).searchParams.get('ask')});
  document.body.appendChild(result);
}).observe(document.querySelector('#ws-rows'), {childList:true});
"""
    script = (STATIC / 'workspace-settings.js').read_text()
    page = tmp_path / 'ownership.html'
    page.write_text(source.replace('</body>', f'<script>{probe}\n{script}</script></body>'))
    copy = run_probe(chrome, page, 800, 900, "ownership-result")
    assert copy['folder'] == '/example/<b>notes</b>'
    for expected in ('0.17.0', 'Workspace extensions: setup', 'Fork · actor', 'core update available',
                     'Review customisations', 'skill-archive'):
        assert expected in copy["text"]
    assert "/installed/skills/setup/SKILL.md" in copy["ask"]
    assert "review-claude/actor" in copy["ask"] and ".roosta/skill-forks/sender" in copy["ask"]


@pytest.mark.parametrize('width', [1280, 390])
def test_assistant_rail_keyboard_during_stream(chrome, tmp_path, width):
    source = (STATIC / 'assistant.html').read_text()
    source = re.sub(r'<script src="https://[^"]+"></script>', '', source)
    source = source.replace('<script src="/static/nav-count.js" defer></script>',
                            '<script>' + (STATIC / 'nav-count.js').read_text() + '</script>')
    mock = """
window.setInterval = () => 0;
const thread = 'chat:0123456789ab';
let controller, submissions = [];
function chunk(text) { sendEvent({kind:'text', text}); }
function sendEvent(payload) {
  const event = {item_id:thread, run_id:'fixture-run', ...payload};
  controller.enqueue(new TextEncoder().encode('data: ' + JSON.stringify(event) + '\\n\\n'));
}
window.fetch = async (url, options) => {
  if (url.startsWith('/api/board?')) return Response.json({
    agent_up:true, document:{items:[]}, chats:[{id:thread, preview:'Release checklist'}],
    chat_histories:{[thread]:[]}
  });
  if (url.startsWith('/api/ai/chat-choice?')) return Response.json({choice:{connection:'work',model:'fast',effort:''},
    accounts:[{id:'work',label:'Work',provider:'openai',connected:true}],default:'work'});
  if (url.startsWith('/api/ai/models?')) return Response.json({models:[{id:'fast',label:'Fast'}]});
  if (url.startsWith('/api/ai/efforts?')) return Response.json({levels:[]});
  if (url === '/api/board/chat') {
    submissions.push(JSON.parse(options.body));
    return new Response(new ReadableStream({start(stream) {
      controller = stream;
      sendEvent({kind:'progress', attempt_id:submissions.at(-1).attempt_id});
    }}));
  }
  if (url === '/api/pages') return Response.json([]);
  if (url === '/api/changelog') return Response.json({version:'0.28.0'});
  return Response.json({});
};
"""
    page = tmp_path / 'assistant.html'
    source = source.replace('<script src="/static/theme.js">', '<script>' + mock + '</script><script src="/static/theme.js">')
    page.write_text(source.replace('/static/', STATIC.as_uri() + '/'))
    subprocess.run(['node', Path(__file__).with_name('assistant_rail_probe.cjs'), chrome,
                    page.as_uri() + '?item=chat%3A0123456789ab', str(width), tmp_path],
                   check=True, timeout=30)


def test_workspace_markdown_serialization_and_sanitized_links(chrome, tmp_path):
    page = tmp_path / 'markdown.html'
    # Feed the sanitizer parser output locally so the fixture works offline.
    renderer = (STATIC / 'safe-markdown.js').read_text()
    page.write_text('<body><script>{ const location = {origin: "https://workspace.test"};\n' + renderer + r"""
const fragment = document.createElement('template');
const source = '<img src=x onerror=alert(1)>&';
fragment.innerHTML = safeMarkdown(source);
const offline = fragment.content.firstChild;
const result = {literal: offline.textContent, tag: offline.tagName, children: offline.childElementCount};
// Captured Marked output keeps this DOM regression independent of the CDN.
window.marked = {parse: () => `<p>[[plan#Budget Items|Plan]] [[missing]] <code>[[plan]]</code></p>
<p><a href="../other.md#x">parent</a> <a href="unknown.md">unknown</a> <a href="https://example.test/x.md">external</a></p>
<p><a href="javascript:bad()" onclick="bad()">unsafe</a><img src="bad"></p>
`};
fragment.innerHTML = safeMarkdown('fixture', ['docs/plan.md','other.md'], 'docs/index.md');
const links = [...fragment.content.querySelectorAll('a')];
Object.assign(result, {plan: links[0].getAttribute('href'), text: fragment.content.querySelector('p').textContent,
  parent: links[1].getAttribute('href'), unknown: links[2].getAttribute('href'),
  targets: links.slice(0,4).map(link => link.target),
  external: links[3].getAttribute('href'), unsafe: links[4].hasAttribute('href'),
  forbidden: !!fragment.content.querySelector('img,[onclick]')});
const out = document.createElement('pre'); out.id = 'markdown-result';
out.textContent = JSON.stringify(result); document.body.append(out);
}</script></body>""")
    result = run_probe(chrome, page, 800, 600, 'markdown-result')
    assert result == {
        'literal': '<img src=x onerror=alert(1)>&', 'tag': 'PRE', 'children': 0,
        'plan': '/document?path=docs%2Fplan.md#budget-items', 'text': 'Plan missing [[plan]]',
        'parent': 'https://workspace.test/document?path=other.md#x', 'unknown': 'https://workspace.test/unknown.md',
        'targets': ['', '', '_blank', '_blank'],
        'external': 'https://example.test/x.md', 'unsafe': False, 'forbidden': False,
    }
