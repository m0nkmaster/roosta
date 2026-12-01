"""Actual shared header/Assistant scripts with local styles and in-memory API fixtures."""
import json
import re

import pytest
from chrome_probe import run_probe
from test_columns import STATIC, chrome_path


def fixture_page(tmp_path, handoff=False):
    data = {
        'workers': [{'id': 'gardener', 'name': 'Garden keeper', 'skill': 'workspace-gardener', 'status': 'idle'},
                    {'id': 'assistant', 'name': 'Assistant', 'skill': 'assistant', 'status': 'running'}],
        'skills': [{'id': 'local', 'name': 'research', 'source': 'workspace .agents', 'path': '/workspace/.agents/skills/research/SKILL.md', 'description': 'Research locally', 'preferred': True},
                   {'id': 'user', 'name': 'research', 'source': 'user .agents', 'path': '/home/.agents/skills/research/SKILL.md', 'description': 'Research from user installation', 'preferred': False}],
        'projects': [{'name': 'Pilot', 'path': 'projects/pilot/README.md', 'kind': 'Project', 'owner': 'project-refresh', 'output': 'projects/pilot/refresh.md'}],
        'documents': [{'name': 'Pilot', 'path': 'projects/pilot/README.md', 'kind': 'Document'}, {'name': 'Plan', 'path': 'notes/plan.md', 'kind': 'Document'}],
    }
    setup = r"""
localStorage.clear(); sessionStorage.clear();
window.setInterval=()=>0;
const requests=[];
let unavailable=false;
const state={document:{items:[],later:[],closed:[]},agent_up:true,chats:[],chat_histories:{},health:{ok:true},active_chat_ids:[]};
window.fetch=async (url,options={})=>{
  const body=options.body?JSON.parse(options.body):null;
  if(options.method==='POST') requests.push({url,body});
  let value={};
  if(url==='/api/commands/targets') { if(unavailable)throw Error('Catalogue unavailable');value=sample; }
  else if(url.startsWith('/api/board?')) value=state;
  else if(url==='/api/changelog') value={version:'0.25.0'};
  else if(url==='/api/pages') value=[];
  else if(url==='/api/chat-ideas') value={ideas:[]};
  else if(url==='/api/board/count') value={items:0};
  else if(url.startsWith('/api/workspace/document?'))value={path:'notes/plan.md',content:'# Plan'};
  else if(url.endsWith('/run')||url==='/api/board/refresh')value={triggered:true,status:'queued'};
  else if(url.startsWith('/api/tasks/'))value={status:'running',skill:'workspace-gardener'};
  else if(url==='/api/board/chat'){
    const events=[{kind:'progress',label:'Thinking'}, {kind:'text',text:'Fixture result'}, {kind:'_close'}];
    return new Response(events.map(ev=>'data: '+JSON.stringify({...ev,item_id:body.item_id,run_id:'fixture-run'})+'\n\n').join(''),{status:200,headers:{'Content-Type':'text/event-stream'}});
  }
  return {ok:true,json:async()=>value};
};
window.marked={parse:text=>text};
"""
    probe = r"""
const q=s=>document.querySelector(s==='dialog'?'.command-dialog':s), check=(ok,message)=>{if(!ok)throw Error(message);};
const key=(node,key)=>node.dispatchEvent(new KeyboardEvent('keydown',{key,bubbles:true}));
const settle=async()=>{for(let i=0;i<60;i++)await Promise.resolve();};
const type=(node,value)=>{node.value=value;node.dispatchEvent(new Event('input',{bubbles:true}));};
const choose=async name=>{
  type(q('#command-search'),name);key(q('#command-search'),'Enter');await settle();
};
const clickPrimary=()=>q('.command-dialog .btn-primary').click();
function open(){q('[data-command-button]').click();}
window.addEventListener('load',async()=>{
 let error=null;
 try{
  await settle();
  check(q('[data-command-button]'),'Visible shared-header command button');
  const outside=document.createElement('button');outside.textContent='Outside';document.body.append(outside);outside.focus();
  key(outside,'/');check(q('dialog').open,'Global keyboard slash discovers commands');
  outside.focus();check(q('dialog').contains(document.activeElement),'Modal keeps focus inside');
  key(q('#command-search'),'Escape');check(document.activeElement===outside,'Global cancellation focus restored');outside.remove();
  const oldId=activeId, composer=q('#input');
  type(composer,'Draft / https://example.test/a /tmp/code');
  open();check(q('dialog').open,'Command dialog opens');
  check(document.activeElement===q('#command-search'),'Initial search focus');
  const count=q('#command-options').children.length;
  key(q('#command-search'),'ArrowDown');check(q('#command-search').getAttribute('aria-activedescendant')==='command-option-1','Arrow navigation');
  key(q('#command-search'),'ArrowUp');check(q('#command-search').getAttribute('aria-activedescendant')==='command-option-0','Arrow return');
  key(q('#command-search'),'Escape');
  check(!q('dialog').open && composer.value.startsWith('Draft /'),'Escape preserves draft');
  check(document.activeElement===q('[data-command-button]'),'Cancel returns focus to opener');
  // Ordinary editable content, paths, URLs and code never trigger the global slash shortcut.
  composer.focus();key(composer,'/');check(!q('dialog').open,'Editable slash preserved');
  const editor=document.createElement('textarea');document.body.append(editor);editor.focus();key(editor,'/');check(!q('dialog').open,'Document editing slash preserved');editor.remove();
  const rich=document.createElement('div');rich.contentEditable='true';document.body.append(rich);rich.focus();key(rich,'/');check(!q('dialog').open,'Contenteditable slash preserved');rich.remove();
  composer.value='/tmp/file';composer.dispatchEvent(new InputEvent('input',{bubbles:true,data:'/',inputType:'insertFromPaste'}));check(!q('dialog').open,'Pasted path preserved');
  composer.value='/';composer.focus();composer.dispatchEvent(new InputEvent('input',{bubbles:true,data:'/',inputType:'insertText'}));
  check(q('dialog').open,'Leading composer slash opens commands');
  key(q('#command-search'),'Escape');check(composer.value==='/' && document.activeElement===composer,'Cancel restores composer and literal slash');
  type(composer,'/literal message');q('#send-message').click();await settle();
  check(requests.some(r=>r.url==='/api/board/chat'&&r.body.message==='/literal message'&&!r.body.invocation),'Literal slash is sent unchanged');
  type(composer,'Keep this cancellation draft');
  // Deterministic actions and named, disambiguated targets.
  open();await choose('run');await choose('Garden keeper');
  check(q('.command-dialog').textContent.includes('workspace-gardener'),'Preview names worker skill');
  const run=q('.command-dialog .btn-primary');run.click();run.click();await settle();
  check(requests.filter(r=>r.url==='/api/tasks/gardener/run').length===1,'Duplicate activation coalesced');
  check(q('[role=status]').textContent!==undefined,'Status announced');
  check(q('.command-dialog').textContent.includes('running'),'Running status visible');
  key(q('.command-dialog'),'Escape');
  open();await choose('refresh board');
  check(q('.command-dialog').textContent.includes('Skill: assistant'),'Board refresh owner preview');
  clickPrimary();await settle();
  check(requests.filter(r=>r.url==='/api/board/refresh').length===1,'Existing board refresh action');
  key(q('.command-dialog'),'Escape');
  // Skill source and context are visible before invoking an unscheduled choice.
  open();await choose('skill');
  check(q('#command-options').textContent.includes('workspace .agents')&&q('#command-options').textContent.includes('user .agents'),'Skill sources disambiguated');
  await choose('user .agents');
  check(q('.command-dialog').textContent.includes('/home/.agents/skills/research/SKILL.md'),'Exact selected skill shown');
  type(q('#command-task'),'Research the pilot');
  const invocation=q('.command-dialog .btn-primary');invocation.click();invocation.click();await settle();
  const invoked=requests.filter(r=>r.body?.invocation?.skill_id==='user');
  check(invoked.length===1 && invoked[0].body.message==='Research the pilot','Explicit invocation dispatches once');
  check(invoked[0].body.item_id!==oldId,'Invocation has a distinct chat');
  check(localStorage.getItem('assistant-draft:'+oldId).includes('Keep this cancellation draft'),'Original draft survives command');
  check(!requests.some(r=>r.url.includes('/settings')||r.url.includes('schedule')),'No implicit schedule');
  // Project refresh is the named owning action with a visible bounded output scope.
  open();await choose('refresh project');await choose('Pilot');
  const preview=q('.command-dialog').textContent;
  check(preview.includes('project-refresh')&&preview.includes('projects/pilot/refresh.md')&&preview.includes('Preserve README'),'Project scope preview');
  clickPrimary();await settle();
  check(requests.some(r=>r.body?.invocation?.project==='projects/pilot/README.md'),'Project dispatch not page reload');
  // /chat creates a draft with explicit context, not an automatically submitted AI turn.
  const before=requests.filter(r=>r.url==='/api/board/chat').length;
  open();await choose('chat');type(q('#command-task'),'New topic');q('#command-context').value='notes/plan.md';clickPrimary();await settle();
  check(q('#input').value==='New topic','Chat topic is a draft');
  check(requests.filter(r=>r.url==='/api/board/chat').length===before,'New chat does not auto-send');
  check(contextFor(activeId)[0]==='notes/plan.md','Chosen context displayed');
  // Page navigation/help remain discoverable without any AI or target API availability.
  unavailable=true;open();await choose('open');
  check(q('#command-options').textContent.includes('Settings'),'Local destinations survive catalogue failure');
  key(q('.command-dialog'),'Escape');open();await choose('help');
  check(q('.command-dialog').textContent.includes('Local navigation needs no AI'),'Help works offline');
  check(q('dialog').getBoundingClientRect().right<=innerWidth,'Dialog fits viewport');
  check(document.documentElement.scrollWidth<=document.documentElement.clientWidth,'No horizontal overflow');
 }catch(e){error=e.stack||e.message;}
 const out=document.createElement('pre');out.id='command-result';out.textContent=JSON.stringify({error,requests:requests.length});document.body.append(out);
});
"""
    if handoff:
        setup += """
const handoffKey='roosta-command-11111111-1111-1111-1111-111111111111';
sessionStorage.setItem(handoffKey,JSON.stringify({message:'One-off task',invocation:{skill_id:'user'},send:true}));
history.replaceState(null,'','?command='+handoffKey);
"""
        probe = """
window.addEventListener('load',async()=>{
 let error=null;
 try {
  for(let i=0;i<80;i++)await Promise.resolve();
  const sent=requests.filter(r=>r.url==='/api/board/chat');
  if(sent.length!==1||sent[0].body.invocation.skill_id!=='user')throw Error('Cross-page dispatch must run once');
  if(sessionStorage.getItem(handoffKey)!==null)throw Error('Handoff not consumed');
  if(new URLSearchParams(location.search).has('command'))throw Error('Handoff query not removed');
  await load();await load();
  if(requests.filter(r=>r.url==='/api/board/chat').length!==1)throw Error('Polling duplicated invocation');
 }catch(e){error=e.stack||e.message;}
 const out=document.createElement('pre');out.id='command-result';out.textContent=JSON.stringify({error});document.body.append(out);
});
"""
    source = (STATIC / 'assistant.html').read_text()
    source = re.sub(r'<script src="https://[^\"]+"[^>]*></script>', '', source)
    nav = (STATIC / 'nav-count.js').read_text().replace("commands.src = '/static/commands.js'", f"commands.src = '{STATIC.as_uri()}/commands.js'")
    (tmp_path / 'nav.js').write_text(nav)
    source = source.replace('/static/nav-count.js', (tmp_path / 'nav.js').as_uri())
    source = source.replace('/static/', STATIC.as_uri() + '/')
    source = source.replace('<head>', '<head><script>const sample=' + json.dumps(data) + ';' + setup + '</script>')
    page = tmp_path / 'assistant.html'
    page.write_text(source.replace('</body>', '<script>' + probe + '</script></body>'))
    return page


@pytest.mark.parametrize('width', [1440, 480])
def test_shared_command_interactions(tmp_path, width):
    result = run_probe(chrome_path(), fixture_page(tmp_path), width, 900, 'command-result')
    assert result['error'] is None, result


def test_cross_page_handoff_is_consumed_once(tmp_path):
    result = run_probe(chrome_path(), fixture_page(tmp_path, handoff=True), 1440, 900, 'command-result')
    assert result['error'] is None, result


def test_shared_shell_loads_one_command_implementation():
    nav = (STATIC / 'nav-count.js').read_text()
    assert "commands.src = '/static/commands.js'" in nav
    assert 'roostaCommandChat' in (STATIC / 'assistant.html').read_text()
    # The desktop loads the same pages rather than a second command dispatcher.
    source = (STATIC.parent.parent.parent / 'desktop/src/main.js').read_text()
    assert 'loadURL' in source
