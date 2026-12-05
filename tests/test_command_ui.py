"""Actual shared header/Assistant scripts with local styles and in-memory API fixtures."""
import asyncio
import json
import re
import subprocess

import pytest
from chrome_probe import run_probe
from test_columns import STATIC, chrome_path
from test_commands import catalogue, skill


def fixture_page(tmp_path, handoff=False, pending=False, project=False, without_commands=False, card_probe=False, history_turn=None):
    data = {
        'workers': [{'id': 'gardener', 'name': 'Garden keeper', 'skill': 'workspace-gardener', 'status': 'idle'},
                    {'id': 'assistant', 'name': 'Assistant', 'skill': 'assistant', 'status': 'running'}],
        'skills': [{'id': 'local', 'name': 'research', 'source': 'workspace .agents', 'path': '/workspace/.agents/skills/research/SKILL.md', 'description': 'Research locally', 'preferred': True},
                   {'id': 'user', 'name': 'research', 'source': 'user .agents', 'path': '/home/.agents/skills/research/SKILL.md', 'description': 'Find sources and synthesise results. ' * 16, 'preferred': False},
                   {'id': 'atlas', 'name': 'atlas.v2', 'source': 'workspace .agents', 'path': 'atlas.v2/SKILL.md', 'description': 'Atlas'},
                   {'id': 'board', 'name': 'assistant', 'source': 'installed', 'path': '/package/assistant/SKILL.md', 'description': 'Emits task output'}],
        'projects': [{'name': 'Pilot', 'path': 'projects/pilot/README.md', 'kind': 'Project', 'owner': 'project-refresh', 'output': 'projects/pilot/refresh.md'}],
        'documents': [{'name': 'Pilot', 'path': 'projects/pilot/README.md', 'kind': 'Document'}, {'name': 'Plan', 'path': 'notes/plan.md', 'kind': 'Document'}],
    }
    setup = r"""
Object.defineProperty(crypto, 'randomUUID', {value: undefined}); // plain HTTP LAN
if(window === top){ localStorage.clear(); sessionStorage.clear(); }
window.setInterval=()=>0;
const requests=[];
let boardUnavailable=false, unavailable=false, delayTargets=false, workerStart, chatStatus=200, retryToken, holdChat, finishChat;
let streamEvents;
const targetWaiters=[];
const state={document:{items:[],later:[],closed:[]},agent_up:true,chats:[],chat_histories:{},health:{ok:true},active_chat_ids:[]};
window.fetch=async (url,options={})=>{
  const body=options.body?JSON.parse(options.body):null;
  if(options.method==='POST') requests.push({url,body});
  let value={};
  if(url==='/api/commands/targets') { if(unavailable)throw Error('Catalogue unavailable');value=(delayTargets && await new Promise(resolve=>targetWaiters.push(resolve))) || sample; }
  else if(url.startsWith('/api/board?')){
    if(boardUnavailable)return {ok:false,status:503,json:async()=>({error:'Unavailable'})};
    value=state;
  }
  else if(url==='/api/changelog') value={version:'0.25.0'};
  else if(url==='/api/pages') value=[];
  else if(url==='/api/chat-ideas') value={ideas:[]};
  else if(url==='/api/board/count') value={items:0};
  else if(url.startsWith('/api/workspace/document?'))value={path:'notes/plan.md',content:'# Plan'};
  else if(url.endsWith('/run')||url==='/api/board/refresh'){
    if(workerStart) await new Promise(workerStart);
    value={triggered:true,status:'queued'};
  }
  else if(url.startsWith('/api/tasks/'))value={status:'running',skill:'workspace-gardener'};
  else if(url==='/api/board/chat'){
    if(holdChat)await new Promise(resolve=>{finishChat=resolve;});
    if(chatStatus===0)throw Error('Response lost');
    if(chatStatus===204)return new Response(null,{status:204});
    if(chatStatus!==200)return {ok:false,status:chatStatus,json:async()=>({error:'Rejected invocation',retry_token:retryToken})};
    const events=[{kind:'progress',label:'Thinking'}, ...(streamEvents ?? [{kind:'text',text:'Fixture result'}, {kind:'_close'}])];
    return new Response(events.map(ev=>'data: '+JSON.stringify({...ev,item_id:body.item_id,run_id:'fixture-run',attempt_id:body.attempt_id})+'\n\n').join(''),{status:200,headers:{'Content-Type':'text/event-stream'}});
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
// Start while the page is loading so dump-dom also waits for the workspace-return iframe.
document.addEventListener('load',async event=>{
 if(window !== top || !event.target.src?.endsWith('/commands.js')) return;
 let error=null;
 try{
  await settle();
  check(q('[data-command-button]'),'Visible shared-header command button');
  const outside=document.createElement('button');outside.textContent='Outside';document.body.append(outside);outside.focus();
  key(outside,'/');check(q('dialog').open,'Global keyboard slash discovers commands');
  check(q('#command-options').children.length===7,'Global slash shows immediate options');
  type(q('#command-search'),'c');check(q('#command-options').textContent.includes('/chat'),'Global slash then c filters progressively');
  check(q('#command-options').children.length<7,'Global query narrows options');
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
  composer.value='/';composer.focus();composer.dispatchEvent(new InputEvent('input',{bubbles:true,data:'/',inputType:'insertText'}));await settle();
  check(!q('dialog').open && composer.getAttribute('aria-expanded')==='true','Leading composer slash opens inline skills, not modal');
  const boardOption=[...document.getElementById(composer.getAttribute('aria-controls')).children].find(row=>row.textContent.startsWith('/assistant'));
  check(boardOption?.textContent.includes('what needs your attention')&&!boardOption.textContent.includes('installed'),'Installed skill shows a chooser hint, not routing metadata');
  key(composer,'Escape');check(composer.value==='/' && document.activeElement===composer,'Cancel restores composer and literal slash');
  type(composer,'/literal message');q('#send-message').click();await settle();
  check(requests.some(r=>r.url==='/api/board/chat'&&r.body.message==='/literal message'&&!r.body.invocation),'Literal slash is sent unchanged');
  // Both the existing-chat composer and the new-chat box use the canonical skill list.
  for(const mode of ['existing','new']){
    const node=mode==='existing'?composer:q('#ask-box');
    if(mode==='new')setRailTab('chats');
    const panel=()=>node.previousElementSibling, options=()=>panel().querySelector('[role=listbox]');
    type(node,'');node.focus();node.value='/';
    delayTargets=true;
    node.dispatchEvent(new InputEvent('input',{bubbles:true,data:'/',inputType:'insertText'}));
    type(node,'/research');
    targetWaiters.pop()();await settle();
    check(options().children.length===2,'Latest async filter wins');
    type(node,'/not-found');await settle();
    const beforeLoading=requests.length;key(node,'Enter');
    check(requests.length===beforeLoading&&!roostaSkillComposers.for(node).selected(),'Enter while loading cannot choose stale results or send');
    targetWaiters.pop()();await settle();delayTargets=false;
    while(targetWaiters.length){targetWaiters.pop()();await settle();}
    check(options().children.length===0,'Stale async response cannot replace latest query');
    type(node,'/rese');await settle();
    check(options().textContent.includes('workspace .agents')&&options().textContent.includes('user .agents'),'Duplicate names display both sources');
    const rows=[...options().children];
    check(options().textContent.includes('Research locally')&&!options().textContent.includes('SKILL.md'),'Custom hints stay available without exposing paths in rows');
    check(rows.every(row=>row.getBoundingClientRect().height<=34 && row.scrollWidth<=row.clientWidth),'Even long descriptions fit a single compact row');
    const hint=rows[1].querySelector('.skill-hint');
    if(options().clientWidth<=384)check(!hint.getClientRects().length&&rows[1].innerText.includes('user .agents'),'Narrow picker drops hints but keeps source distinctions');
    else check(hint.clientWidth>0 && hint.scrollWidth>hint.clientWidth,'Wide picker truncates long hints inline');
    check(document.activeElement===node,'Filtering keeps composer focus');
    check(options().getBoundingClientRect().right<=innerWidth&&node.getBoundingClientRect().width>100,'Inline suggestions and textarea fit the viewport');
    const beforeInline=requests.filter(r=>r.url==='/api/board/chat').length;
    key(node,'ArrowDown');check(node.getAttribute('aria-activedescendant').endsWith('-1'),'Arrow selects second source');
    key(node,'ArrowUp');check(node.getAttribute('aria-activedescendant').endsWith('-0'),'Arrow up returns');
    key(node,'ArrowDown');
    type(node,'/research Preserve my task\nwith details');await settle();key(node,'ArrowDown');
    if(mode==='existing'){
      writePreference('assistant-context:'+activeId,['notes/plan.md']);
      setPendingUploads(activeId,[{id:'abcdef012345',name:'evidence.txt',size:10}]);renderUploads(activeId);
    }
    key(node,mode==='existing'?'Tab':'Enter');await settle();
    check(requests.filter(r=>r.url==='/api/board/chat').length===beforeInline,'Choosing never sends');
    check(node.value==='Preserve my task\nwith details','Selection preserves task text');
    check(document.activeElement===node&&node.getAttribute('aria-expanded')==='false','Selection retains composer focus');
    const pin=panel().querySelector('[aria-label="Pinned skill"]');
    check(pin?.firstElementChild.matches('svg[aria-hidden="true"]') && /\/research\s*Global$/.test(pin.innerText),'Pinned user skill shows an icon, name and Global origin');
    check(!panel().innerText.includes(sample.skills[1].path),'File path stays out of the composer at rest');
    const remove=panel().querySelector('button[aria-label="Remove skill /research"]');
    check(remove && panel().querySelector('[title]').title.includes(sample.skills[1].path),'Pin exposes its exact path on hover and names its remove action');
    remove.focus();
    check(panel().innerText.includes('user .agents')&&panel().innerText.includes(sample.skills[1].path),'Keyboard focus reveals which copy is pinned');
    node.focus();
    if(mode==='existing'){
      check(contextFor(activeId)[0]==='notes/plan.md'&&pendingUploads(activeId)[0].id==='abcdef012345','Binding preserves attachments and context');
      const trip=new URL(q('#attach-files').href);
      check(trip.searchParams.get('item')===activeId,'Workspace receives the bound conversation');
      trip.searchParams.set('from','workspace');trip.searchParams.set('file','notes/plan.md');
      const frame=document.createElement('iframe');
      frame.src=location.pathname+'?'+trip.searchParams;
      const loaded=new Promise(resolve=>frame.onload=resolve);document.body.append(frame);await loaded;await settle();
      const returned=frame.contentDocument.querySelector('#input');
      const binding=frame.contentWindow.roostaSkillComposers.for(returned).selected();
      check(binding.id==='user'&&binding.path===sample.skills[1].path&&returned.value===node.value&&frame.contentWindow.contextFor(activeId)[0]==='notes/plan.md','Workspace return restores the exact source and task in a fresh page');
      frame.remove();
      // Re-rendering a conversation preserves its task and explicit source choice.
      openItem(activeId);await settle();
      const restored=q('#input');
      check(restored.value==='Preserve my task\nwith details'&&/\/research\s*Global$/.test(restored.previousElementSibling.innerText.trim()),'Draft and binding survive rerender');
      // Exercise dismissal on the current controller as well as restoration on the previous one.
      restored.previousElementSibling.querySelector('button').click();
      restored.value='/';restored.dispatchEvent(new InputEvent('input',{bubbles:true,data:'/',inputType:'insertText'}));
      type(restored,'/research Preserve my task\nwith details');await settle();key(restored,'ArrowDown');key(restored,'Enter');
    }
    const sendButton=q(mode==='existing'?'#send-message':'#send-new-chat');
    chatStatus=mode==='existing'?503:400;
    sendButton.click();await settle();
    const destination=activeId, field=q('#input');
    check(field.value==='Preserve my task\nwith details'&&roostaSkillComposers.for(field).selected()?.id==='user','Rejected invocation retains editable task and skill');
    if(mode==='new'){
      check(!node.value&&!roostaSkillComposers.for(node).selected(),'Rail transfers the bound task to its destination');
      writePreference('assistant-context:'+destination,['notes/plan.md']);
      setPendingUploads(destination,[{id:'abcdef012345',name:'evidence.txt'}]);
    }
    check(readPreference('assistant-draft:'+destination,'')===field.value&&pendingUploads(destination)[0]?.id==='abcdef012345','Rejection retains saved task and uploads');
    chatStatus=200;
    q('#send-message').click();q('#send-message').click();
    await settle();
    const sentInline=requests.filter(r=>r.url==='/api/board/chat').slice(beforeInline+1);
    check(sentInline.length===1&&sentInline[0].body.invocation.skill_id==='user','Only explicit Send invokes selected source once');
    check(sentInline[0].body.message==='Preserve my task\nwith details','Send preserves task');
    check(sentInline[0].body.item_id===destination&&!localStorage.getItem('assistant-skill:'+destination),'Retry uses destination and clears stored skill');
    check(sentInline[0].body.uploads[0]==='abcdef012345'&&sentInline[0].body.context_paths[0]==='notes/plan.md','Send includes original uploads/context');
    const fresh=mode==='existing'?q('#input'):node;
    check(!fresh.value,'Accepted send empties submitted text');
    fresh.focus();fresh.value='/';fresh.dispatchEvent(new InputEvent('input',{bubbles:true,data:'/',inputType:'insertText'}));await settle();
    type(fresh,'/atlas.');await settle();type(fresh,'/atlas.v2 Second task');await settle();
    const beforeDotted=requests.length;
    key(fresh,'Enter');
    check(requests.length===beforeDotted&&roostaSkillComposers.for(fresh).selected()?.id==='atlas','Enter binds dotted skill on next send without an empty input event');
    check(fresh.previousElementSibling.innerText.includes('Workspace'),'Workspace skill is labelled on its pin');
    const sentUpload={id:'abcdef012346',name:'sent.txt'}, laterUpload={id:'abcdef012347',name:'later.txt'};
    if(mode==='existing')setPendingUploads(activeId,[sentUpload]);
    holdChat=true;sendButton.click();
    check(requests.at(-1).body.invocation.skill_id==='atlas'&&requests.at(-1).body.message==='Second task','Second invocation sends the dotted skill');
    type(fresh,'Edited while sending');
    if(mode==='existing')setPendingUploads(activeId,[sentUpload,laterUpload]);
    finishChat();holdChat=false;await settle();
    check(fresh.value==='Edited while sending'&&!roostaSkillComposers.for(fresh).selected(),'Acceptance preserves newer text and clears submitted binding');
    if(mode==='existing')check(pendingUploads(activeId).map(u=>u.id).join()===laterUpload.id&&readPreference('assistant-draft:'+activeId,'')===fresh.value,'Acceptance preserves later uploads and saved edits');
    type(fresh,'');fresh.value='/';fresh.dispatchEvent(new InputEvent('input',{bubbles:true,data:'/',inputType:'insertText'}));
    type(fresh,'/atlas.v2/file');await settle();
    check(fresh.getAttribute('aria-expanded')==='false','A path slash closes the dotted skill query');
    type(fresh,'');fresh.value='/';fresh.dispatchEvent(new InputEvent('input',{bubbles:true,data:'/',inputType:'insertText'}));
    type(fresh,'/research Keep after removal');await settle();key(fresh,'Enter');
    fresh.previousElementSibling.querySelector('button').click();
    if(mode==='existing')check(!localStorage.getItem('assistant-skill:'+activeId),'Removal clears stored skill');
    check(fresh.value==='Keep after removal'&&document.activeElement===fresh,'Remove skill preserves draft and restores focus');
    type(fresh,'');fresh.value='/';delayTargets=true;
    fresh.dispatchEvent(new InputEvent('input',{bubbles:true,data:'/',inputType:'insertText'}));
    key(fresh,'Escape');
    while(targetWaiters.length){targetWaiters.pop()();await settle();}delayTargets=false;
    check(fresh.getAttribute('aria-expanded')==='false','Late reply cannot reopen dismissed suggestions');
    type(fresh,'/literal after escape');
    check(fresh.getAttribute('aria-expanded')==='false','Dismissal keeps later text literal');
    if(mode==='existing')q('#send-message').click();else q('#send-new-chat').click();await settle();
    check(requests.at(-1).body?.invocation===undefined,'Dismissed message has no invocation');
    const editable=mode==='existing'?q('#input'):node;
    for(const text of ['/tmp/path','https://host/path','text /research','`/research`']){
      type(editable,text);check(editable.getAttribute('aria-expanded')==='false','Paths, URLs, embedded slashes and code stay literal');
    }
    type(editable,'');editable.value='/';editable.dispatchEvent(new InputEvent('input',{bubbles:true,data:'/',inputType:'insertText',isComposing:true}));await settle();
    check(editable.getAttribute('aria-expanded')==='false','IME does not activate suggestions');
  }
  const currentField=q('#input'), currentPicker=roostaSkillComposers.for(currentField);
  for (const [source,origin] of [['installed','Roosta'],['workspace fork','Workspace fork']]) {
    currentPicker.bind({...sample.skills.find(skill=>skill.name==='assistant'),source});
    check(currentField.previousElementSibling.innerText.trim().endsWith(origin),'Bundled and forked pins identify their respective owners');
    currentField.previousElementSibling.querySelector('button').click();
  }
  // The pane was rerendered during inline interaction; use its current composer below.
  type(q('#input'),'Keep this cancellation draft');
  const back=()=>[...q('dialog').querySelectorAll('button')].find(b=>b.textContent==='Back to commands').click();
  unavailable=true;open();await choose('chat');
  check(q('#command-context').options.length===1,'Offline chat preview works without context');
  unavailable=false;back();await choose('run');
  check(q('#command-options').textContent.includes('Garden keeper'),'Run retries after offline chat preview');
  key(q('dialog'),'Escape');
  delayTargets=true;open();await choose('run');key(q('dialog'),'Escape');open();await choose('run');
  targetWaiters.pop()(sample);await settle();
  targetWaiters.pop()({...sample,workers:[{id:'old',name:'Removed worker'}]});await settle();
  delayTargets=false;back();await choose('run');
  check(q('#command-options').textContent.includes('Garden keeper')&&!q('#command-options').textContent.includes('Removed worker'),'Reopened dialog retains newest catalogue after reversed completion');
  key(q('dialog'),'Escape');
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
  for(const fails of [false,true]){
    let finish;
    workerStart=(resolve,reject)=>{finish=fails?()=>reject(Error('Late start failed')):resolve;};
    open();await choose('run');await choose('Garden keeper');clickPrimary();
    key(q('dialog'),'Escape');open();await choose('refresh board');
    let complete;workerStart=resolve=>{complete=resolve;};clickPrimary();
    finish();await settle();
    check(q('dialog').querySelector('[role=status]').textContent==='Starting…'&&!q('dialog').querySelector('a'),'Stale worker completion cannot change the reopened dialog');
    check([...q('dialog').querySelectorAll('button')].find(b=>b.textContent==='Back to commands').disabled,'Stale cleanup cannot unlock pending confirmation');
    complete();await settle();workerStart=null;key(q('dialog'),'Escape');
  }
  // Skill source and context are visible before invoking an unscheduled choice.
  open();await choose('skill');
  check(q('#command-options').textContent.includes('workspace .agents')&&q('#command-options').textContent.includes('user .agents'),'Skill sources disambiguated');
  await choose('user .agents');
  check(q('.command-dialog').textContent.includes('/home/.agents/skills/research/SKILL.md'),'Exact selected skill shown');
  type(q('#command-task'),'Research the pilot');
  const invocation=q('.command-dialog .btn-primary');invocation.click();invocation.click();await settle();
  const invoked=requests.filter(r=>r.body?.invocation?.skill_id==='user'&&r.body.message==='Research the pilot');
  check(invoked.length===1 && invoked[0].body.message==='Research the pilot','Explicit invocation dispatches once');
  check(invoked[0].body.item_id!==oldId,'Invocation has a distinct chat');
  check(Object.keys(localStorage).some(k=>k.startsWith('assistant-draft:')&&localStorage.getItem(k).includes('Keep this cancellation draft')),'Original draft survives command');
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
  for(const command of ['chat','skill','refresh project']){
    openItem(NEW_CHAT);
    const previous=activeId, field=q('#input');
    const binding=command==='chat'?null:sample.skills[1];
    if(binding)roostaSkillComposers.for(field).bind(binding);
    type(field,'Unsent '+command);
    open();await choose(command);
    if(command==='skill')await choose('user .agents');
    if(command==='refresh project')await choose('Pilot');
    type(q('#command-task'),'New destination');clickPrimary();await settle();
    const destination=activeId;
    check(previous!==destination,'Command opened its own conversation');
    await load();
    const rows=document.querySelectorAll('#rail [data-id="'+previous+'"]');
    check(rows.length===1 && rows[0].textContent.includes('Unsent '+command),'One discoverable displaced draft');
    rows[0].click();
    check(activeId===previous && q('#input').value==='Unsent '+command,'Reopened original unsent text');
    check(roostaSkillComposers.for(q('#input')).selected()?.id===binding?.id,'Reopened original binding');
    check(document.querySelectorAll('#rail [data-id="'+previous+'"]').length===1,'Active draft has one row');
  }
  // Page navigation/help remain discoverable without any AI or target API availability.
  unavailable=true;open();await choose('open');
  check(q('#command-options').textContent.includes('Settings'),'Local destinations survive catalogue failure');
  key(q('.command-dialog'),'Escape');open();await choose('help');
  check(q('.command-dialog').textContent.includes('Local navigation needs no AI'),'Help works offline');
  check(q('dialog').getBoundingClientRect().right<=innerWidth,'Dialog fits viewport');
  check(document.documentElement.scrollWidth<=document.documentElement.clientWidth,'No horizontal overflow');
 }catch(e){error=e.stack||e.message;}
 const out=document.createElement('pre');out.id='command-result';out.textContent=JSON.stringify({error,requests:requests.length});document.body.append(out);
},true);
"""
    if handoff:
        setup += "const projectRefresh=" + json.dumps(project) + ";\n"
        setup += """
boardUnavailable=true;
if(projectRefresh)chatStatus=409;
const handoffKey='roosta-command-11111111111111111111111111111111';
sessionStorage.setItem(handoffKey,JSON.stringify({message:'One-off task',destination:'chat:111111111111',draftToken:'handoff-token',...(projectRefresh?{invocation:{project:sample.projects[0].path}}:{skill:sample.skills[1]})}));
history.replaceState(null,'','?command='+handoffKey);
"""
        probe = """
window.addEventListener('load',async()=>{
 let error=null;
 try {
  for(let i=0;i<80;i++)await Promise.resolve();
  if(!sessionStorage.getItem(handoffKey)||requests.some(r=>r.url==='/api/board/chat'))throw Error('Failed board load consumed the command');
  const duplicate=sessionStorage.getItem(handoffKey);
  boardUnavailable=false;await Promise.all([load(),load()]);
  for(let i=0;i<80;i++)await Promise.resolve();
  const sent=requests.filter(r=>r.url==='/api/board/chat');
  if(sent.length!==1||(projectRefresh?sent[0].body.invocation.project!==sample.projects[0].path:sent[0].body.invocation.skill_id!=='user'))throw Error('Cross-page dispatch must run once');
  if(sent[0].body.item_id!=='chat:111111111111'||sent[0].body.draft_token!=='handoff-token')throw Error('Receiver replaced reserved identity');
  if(sessionStorage.getItem(handoffKey)!==null)throw Error('Handoff not consumed');
  if(new URLSearchParams(location.search).has('command'))throw Error('Handoff query not removed');
  await load();await load();
  if(requests.filter(r=>r.url==='/api/board/chat').length!==1)throw Error('Polling duplicated invocation');
  if(projectRefresh){
    const id=activeId;openItem(id);
    for(let i=0;i<80;i++)await Promise.resolve();
    const input=document.querySelector('#input');
    if(input.value!=='One-off task')throw Error('Rejected refresh lost its draft');
    input.value='Revised instructions';input.dispatchEvent(new Event('input'));
    sessionStorage.setItem(handoffKey,duplicate);history.replaceState(null,'','?command='+handoffKey);
    consumeCommandHandoff();
    if(document.querySelector('#input').value!=='Revised instructions'||requests.filter(r=>r.url==='/api/board/chat').length!==1)throw Error('Delayed handoff replaced or sent the edited draft');
    chatStatus=200;document.querySelector('#send-message').click();
    const retry=requests.filter(r=>r.url==='/api/board/chat').at(-1).body;
    if(retry.item_id!==id||retry.message!=='Revised instructions'||retry.invocation?.project!==sample.projects[0].path)throw Error('Refresh retry lost its target or instructions');
  }
 }catch(e){error=e.stack||e.message;}
 const out=document.createElement('pre');out.id='command-result';out.textContent=JSON.stringify({error});document.body.append(out);
});
"""
    if handoff == 'chat':
        setup += """
const oldDrafts=[
  ['chat:aaaaaaaaaaaa','uploads',[{id:'abcdef012345',name:'proof.txt'}],'proof.txt'],
  ['chat:bbbbbbbbbbbb','context',['notes/plan.md'],'notes/plan.md'],
  ['chat:cccccccccccc','skill',{...sample.skills[1],draftToken:'saved-token'},'research']
];
for(const [id,part,value] of oldDrafts){
  localStorage.setItem('assistant-'+part+':'+id,JSON.stringify(value));
  localStorage.setItem('assistant-displaced:'+id,'true');
}
localStorage.setItem('assistant-context:chat:dddddddddddd',JSON.stringify(['archived.md']));
sessionStorage.setItem(handoffKey,JSON.stringify({message:'New topic',send:false}));
"""
        probe = """
window.addEventListener('load',async()=>{
 let error=null;
 try{
  boardUnavailable=false;await load();
  if(document.querySelector('#input').value!=='New topic')throw Error('Missing /chat topic');
  if(document.querySelector('#rail [data-id="chat:dddddddddddd"]') || contextFor('chat:dddddddddddd')[0]!=='archived.md')throw Error('Archived context leaked into drafts or was discarded');
  for(const [id,part,value,label] of oldDrafts){
    const rows=document.querySelectorAll('#rail [data-id="'+id+'"]');
    if(rows.length!==1||!rows[0].textContent.includes(label))throw Error('Missing or duplicated '+part);
    rows[0].click();
    const binding=roostaSkillComposers.for(document.querySelector('#input')).selected();
    if(activeId!==id || (part==='skill'?binding?.draftToken!==value.draftToken:
      part==='uploads'?pendingUploads(id)[0]?.id!==value[0].id:contextFor(id)[0]!==value[0]))throw Error('Wrong reopened '+part);
  }
  const id=oldDrafts[1][0];
  state.chat_histories[id]=[{role:'user',text:'First turn'}];state.chats=[{id}];
  await load();
  if(localStorage.getItem('assistant-displaced:'+id))throw Error('Recorded turn retained draft ownership');
  delete state.chat_histories[id];state.chats=[];await load();
  if(document.querySelector('#rail [data-id="'+id+'"]') || contextFor(id)[0]!=='notes/plan.md')throw Error('Archived chat rediscovered or lost context');
  if(requests.some(r=>r.url==='/api/board/chat'))throw Error('Reopening sent a draft');
 }catch(e){error=e.stack||e.message;}
 const out=document.createElement('pre');out.id='command-result';out.textContent=JSON.stringify({error});document.body.append(out);
});
"""
    if pending:
        probe = r"""
window.addEventListener('load',async()=>{
 const q=s=>document.querySelector(s), check=(ok,message)=>{if(!ok)throw Error(message);};
 const settle=async()=>{for(let i=0;i<80;i++)await Promise.resolve();};
 const type=(input,text)=>{input.value=text;input.dispatchEvent(new Event('input'));};
 const key=(input,key)=>input.dispatchEvent(new KeyboardEvent('keydown',{key,bubbles:true}));
 const posts=()=>requests.filter(r=>r.url==='/api/board/chat');
 let error=null;
 try{
  await settle();
  for(const newChat of [false,true]){
    const source=newChat?q('#ask-box'):q('#input'), task='Same task';
    roostaSkillComposers.for(source).bind(sample.skills[0]);type(source,task);
    const upload={id:'abcdef012345',name:'first.txt'};
    if(!newChat)setPendingUploads(activeId,[upload]);
    holdChat=true;
    q(newChat?'#send-new-chat':'#send-message').click();
    const id=activeId, count=posts().length, input=q('#input');
    check(posts().at(-1).body.invocation.skill_id==='local','First skill submitted');
    input.previousElementSibling.querySelector('button').click();
    type(input,'Another draft');
    key(input,'Enter');
    check(posts().length===count && input.value==='Another draft','Pending invocation guards ordinary Enter');
    type(input,'');input.value='/';
    input.dispatchEvent(new InputEvent('input',{data:'/',inputType:'insertText'}));
    type(input,'/atlas.v2 '+task);await settle();key(input,'Tab');
    const later={id:'abcdef012346',name:'later.txt'};
    setPendingUploads(id,newChat?[later]:[upload,later]);renderUploads(id);
    if(!newChat)openItem(id);
    finishChat();holdChat=false;await settle();
    const current=q('#input');
    check(current.value===task && roostaSkillComposers.for(current).selected()?.id==='atlas','Same-text replacement survives acceptance');
    if(!newChat)check(readPreference('assistant-draft:'+id,'')===task,'Same-text saved draft survives acceptance');
    check(pendingUploads(id).map(u=>u.id).join()===later.id,'Only submitted uploads consumed');
    q('#send-message').click();await settle();
    check(posts().length===count+1 && posts().at(-1).body.invocation.skill_id==='atlas','Replacement can send after acceptance');
  }
  // A sender can miss the terminal event. Another tab can already have the pending row.
  for(const sender of [true,false]){
    openItem(NEW_CHAT);
    const id=activeId, count=posts().length, message='Check the report';
    let token='other-tab-token';
    if(sender){
      streamEvents=[];
      await submitBoundDraft(message,sample.skills[0]);await settle();
      token=posts().at(-1).body.draft_token;streamEvents=undefined;
    }
    const row={role:'user',text:message,invocation_receipt:token+':digest',invocation_pending:true};
    state.chat_histories[id]=[row];await load();
    const log=convo(id).log, userRow=log.querySelector('.msg.you');
    check(userRow?.textContent.includes(message),'Pending user message visible before failure');
    delete row.invocation_pending;row.invocation_failure={error:'Reconnect the account and try again.'};
    await load();await load();
    check(log.querySelector('.msg.you')===userRow && log.querySelectorAll('.msg.you').length===1,'Poll preserved one user message');
    check(log.querySelectorAll('.err-line').length===1 && log.querySelector('.err-line').textContent===row.invocation_failure.error,'Poll showed the recorded error once');
    check(posts().length===count+Number(sender),'Poll never dispatched the skill');
  }
  const rail=q('#ask-box');
  roostaSkillComposers.for(rail).bind(sample.skills[1]);type(rail,'Retry with evidence');
  chatStatus=409;q('#send-new-chat').click();await settle();
  const rejected=posts().at(-1).body, destination=activeId;
  check(!rail.value && rejected.item_id===destination,'Rail has transferred the rejected draft');
  setPendingUploads(destination,[{id:'abcdef012348',name:'evidence.txt'}]);
  writePreference('assistant-context:'+destination,['notes/plan.md']);
  openItem(NEW_CHAT);await load();
  const draftRow=q('#rail [data-id="'+destination+'"]');
  check(draftRow?.textContent.includes(rejected.message),'Polling keeps rejected draft in Chats');
  draftRow.click();await settle();chatStatus=200;q('#send-message').click();await settle();
  const retried=posts().at(-1).body;
  check(retried.draft_token && retried.draft_token===rejected.draft_token,'Rejected draft retries with its original token');
  check(retried.item_id===destination && retried.message===rejected.message && retried.invocation.skill_id==='user' && retried.uploads[0]==='abcdef012348' && retried.context_paths[0]==='notes/plan.md','Rail retry includes destination context and files');
  const field=q('#input');
  roostaSkillComposers.for(field).bind(sample.skills[0]);type(field,'First task');
  holdChat=true;key(field,'Enter');
  type(field,'');field.value='/';
  field.dispatchEvent(new InputEvent('input',{data:'/',inputType:'insertText'}));
  type(field,'/atlas');await settle();
  finishChat();holdChat=false;await settle();
  check(field.getAttribute('aria-expanded')==='true','Earlier acceptance leaves next picker open');
  const before=posts().length;key(field,'Enter');
  check(posts().length===before && roostaSkillComposers.for(field).selected()?.id==='atlas','Enter selects next skill without sending');
  q('[data-command-button]').click();
  const search=q('#command-search');
  for(const query of ['skill','user .agents']){type(search,query);key(search,'Enter');await settle();}
  type(q('#command-task'),'Retry this task');holdChat=true;chatStatus=409;
  q('.command-dialog .btn-primary').click();await settle();
  const id=activeId, original=posts().at(-1).body;
  setPendingUploads(id,[{id:'abcdef012347',name:'retry.txt'}]);
  retryToken='after-pre-run-failure';
  finishChat();holdChat=false;await settle();openItem(id);
  check(q('#input').value===original.message && readPreference('assistant-draft:'+id,'')===original.message,'Rejected command keeps editable and saved task');
  check(roostaSkillComposers.for(q('#input')).selected()?.path===sample.skills[1].path,'Exact command binding survives rejection and rerender');
  check(pendingUploads(id)[0]?.id==='abcdef012347','Rejected command retains pending upload');
  chatStatus=200;q('#send-message').click();await settle();
  const retry=posts().at(-1).body;
  check(retry.draft_token===retryToken && retry.item_id===id && retry.invocation.skill_id==='user' && retry.uploads[0]==='abcdef012347','Rejected command can retry in destination');
  check(!q('#input').value && !roostaSkillComposers.for(q('#input')).selected() && !pendingUploads(id).length,'Accepted retry consumes submitted state');
 }catch(e){error=e.stack||e.message;}
 const out=document.createElement('pre');out.id='command-result';out.textContent=JSON.stringify({error});document.body.append(out);
});
"""
    source = (STATIC / 'assistant.html').read_text()
    source = re.sub(r'<script src="https://[^\"]+"[^>]*></script>', '', source)
    nav = (STATIC / 'nav-count.js').read_text().replace("commands.src = '/static/commands.js'", f"commands.src = '{STATIC.as_uri()}/commands.js'")
    if without_commands:
        nav = nav.replace('document.head.appendChild(commands);', '')
    if without_commands and not handoff:
        setup += """
const restored='chat:0123456789ab';
history.replaceState(null,'','?item='+restored+'&from=workspace&file=notes/plan.md');
localStorage.setItem('assistant-draft:'+restored,JSON.stringify('Use the attachment'));
localStorage.setItem('assistant-skill:'+restored,JSON.stringify(sample.skills[1]));
"""
        probe = """
window.addEventListener('load',async()=>{
 let error=null;
 try{
  await load();
  const field=document.querySelector('#input');
  if(field.value!=='Use the attachment')throw Error('Missing restored draft');
  holdChat=true;chatStatus=0;
  document.querySelector('#send-message').click();
  const posts=requests.filter(r=>r.url==='/api/board/chat');
  if(posts.length!==1||posts[0].body.invocation?.skill_id!=='user'||posts[0].body.context_paths[0]!=='notes/plan.md')throw Error('Wrong restored invocation: '+JSON.stringify(posts));
  state.active_chat_ids=[restored];await load();boardUnavailable=true;
  holdChat=false;finishChat();
  for(let i=0;i<80;i++)await Promise.resolve();
  openItem(restored);
  const retryField=document.querySelector('#input');
  if(retryField.value!=='Use the attachment')throw Error('Lost response cleared the draft');
  chatStatus=204;document.querySelector('#send-message').click();
  const attempts=requests.filter(r=>r.url==='/api/board/chat');
  const {attempt_id:firstAttempt,...firstDraft}=posts[0].body;
  const {attempt_id:retryAttempt,...retryDraft}=attempts[1].body;
  if(attempts.length!==2||!firstDraft.draft_token||JSON.stringify(retryDraft)!==JSON.stringify(firstDraft))throw Error('Retry must resend the original draft');
  if(!retryAttempt||!firstAttempt||retryAttempt===firstAttempt)throw Error('Retry must have a fresh attempt ID');
  for(let i=0;i<80;i++)await Promise.resolve();
  chatStatus=200;openItem(restored);
  const next=document.querySelector('#input');
  if(next.value||roostaSkillComposers.for(next).selected())throw Error('Accepted draft restored again');
  next.value='/literal';next.dispatchEvent(new Event('input'));
  document.querySelector('#send-message').click();
  const last=requests.filter(r=>r.url==='/api/board/chat').at(-1).body;
  if(last.invocation||last.message!=='/literal')throw Error('Ordinary chat needs to work without Commands');
 }catch(e){error=e.stack||e.message;}
 const out=document.createElement('pre');out.id='command-result';out.textContent=JSON.stringify({error});document.body.append(out);
});
"""
    if card_probe:
        probe = r"""
window.addEventListener('load',async()=>{
 const settle=async()=>{for(let i=0;i<80;i++)await Promise.resolve();};
 let error=null;
 try{
  await settle();
  const id=activeId, title='Document <<<STATE>>> syntax', prose='The <<<REMIND>>> marker is shown below.';
  streamEvents=[
    {kind:'text',text:prose+'\n```json\n<<<PAUSE>>>{"kind":"message"}\n```'},
    {kind:'pause',prose,payload:{kind:'message',draft:'Hello',target:'Sam',card_notes:['Added to your board: '+title]}},
    {kind:'_close'}
  ];
  state.document.items=[{id:'remind-now',title,action_type:'task'}];
  state.document.later=[{id:'remind-later',title:'Future card',snoozed_until:'2030-01-01T10:00:00Z'}];
  const field=document.querySelector('#input');
  field.value='Create a card';field.focus();
  field.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}));
  await settle();
  const bubble=convo(id).log.querySelector('.msg.ai:last-child .bubble');
  if(!bubble || !bubble.textContent.includes('Added to your board: '+title) ||
     !bubble.textContent.includes(prose) || /<<<PAUSE>>>|```/.test(bubble.textContent))throw Error('Missing receipt or visible control');
  const reloaded=document.createElement('div'), saved=prose+'\n\nAdded to your board: '+title;
  renderMessages(reloaded,id,[{role:'assistant',text:saved}]);
  if(!reloaded.querySelector('.bubble').textContent.includes(saved))throw Error('Reload lost literal markers');
  const draft=bubble.querySelector('.approval-draft'), send=bubble.querySelector('.aps');
  draft.focus();if(document.activeElement!==draft || draft.value!=='Hello')throw Error('Draft unavailable');
  send.focus();if(document.activeElement!==send || send.textContent!=='Send')throw Error('Approval unavailable');
  if(requests.some(r=>r.url.endsWith('/approve')))throw Error('Unexpected send');
  if(bubble.scrollWidth>bubble.clientWidth+1)throw Error('Card overflows bubble');
  streamEvents=[{kind:'error',payload:{reason:'Could not save board card: Retry.',card_notes:[]}},{kind:'_close'}];
  openItem(mintChatId());
  const retry=document.querySelector('#input');retry.value='Retry the card';
  retry.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}));await settle();
  if(!convo(activeId).log.querySelector('.msg.ai:last-child .err-line')?.textContent.includes('Could not save'))
    throw Error('Missing failure message');
  document.querySelector('#tab-inbox').click();
  if(document.querySelector('[data-id="remind-now"] .t')?.textContent!==title ||
     document.querySelector('.later-title')?.textContent!=='Future card')throw Error('Board did not refresh');
 }catch(e){error=e.stack||e.message;}
 const out=document.createElement('pre');out.id='command-result';out.textContent=JSON.stringify({error});document.body.append(out);
});
"""
    if history_turn:
        probe = 'const turn=' + json.dumps(history_turn) + ';' + r"""
window.addEventListener('load',async()=>{
 let error=null;
 try{
  const settle=async()=>{for(let i=0;i<80;i++)await Promise.resolve();};
  await settle();
  const id=turn.body?.item_id||mintChatId();openItem(id);
  streamEvents=turn.events;
  state.chat_histories[id]=turn.history;
  const [user,assistant]=turn.history;
  if(turn.body) await send(id,user.text,{invocation:turn.body.invocation,draft_token:turn.body.draft_token});
  else{
    const input=document.querySelector('#input');
    input.value=user.text;
    input.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}));
  }
  await settle();
  const log=()=>convo(id).log;
  const failures=()=>log().textContent.split(assistant.text).length-1;
  for(let i=0;i<2;i++){
    await load();
    if(failures()!==1 || convo(id).historyCount!==2)throw Error('Duplicated or missing failure after refresh');
  }
  delete convos[id];openItem(id);
  if(failures()!==1 || convo(id).historyCount!==2)throw Error('Duplicated or missing failure on reopen');
  if(turn.body){
    const card='Added to your board: Check notes';
    const bubbles=()=>[...log().querySelectorAll('.msg .bubble')].map(b=>b.textContent);
    const check=expected=>{
      if(JSON.stringify(bubbles())!==JSON.stringify(expected) ||
         convo(id).historyCount!==state.chat_histories[id].length)throw Error(JSON.stringify(bubbles()));
    };
    const receipt=user.text+assistant.text;
    check([receipt]);
    state.chat_histories[id]=[user];await load();delete convos[id];openItem(id);
    check([receipt]);
    state.chat_histories[id]=[user,assistant];await load();
    check([receipt]);
    const note={...assistant,text:card+'\n\n'+assistant.text};
    state.chat_histories[id]=[user,note,assistant];await load();delete convos[id];openItem(id);
    check([receipt,note.text,assistant.text]);
    const slice=document.createElement('div');
    chatHistories[id]=turn.history;
    renderHistory(slice,id,1);
    if(slice.textContent.split(assistant.text).length!==2)throw Error('Missing failure in a partial history');
  }
 }catch(e){error=e.stack||e.message;}
 const out=document.createElement('pre');out.id='command-result';out.textContent=JSON.stringify({error});document.body.append(out);
});
"""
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


@pytest.mark.parametrize('width', [1440, 480])
def test_chat_card_receipt_and_approval(tmp_path, width):
    result = run_probe(chrome_path(), fixture_page(tmp_path, card_probe=True), width, 900, 'command-result')
    assert result['error'] is None, result


@pytest.mark.parametrize('width', [1440, 480])
def test_actor_error_after_board_refresh(tmp_path, monkeypatch, fake_chat_connection, width):
    from test_board import card_turn

    router, events = card_turn(monkeypatch, tmp_path, 'Partial answer.\n<<<ERROR>>>{"reason":"private"}')
    history = router.conversation_history("item-1")
    assert [row["text"] for row in history[1:]] == ["The Assistant could not finish this reply."]
    page = fixture_page(tmp_path, history_turn={"events": [*events, {"kind": "_close"}], "history": history})
    assert run_probe(chrome_path(), page, width, 900, 'command-result')['error'] is None


@pytest.mark.parametrize('width', [1440, 480])
def test_failed_project_refresh_reopen(tmp_path, catalogue, monkeypatch, fake_chat_connection, width):
    from httpx import ASGITransport, AsyncClient
    from roosta import ai_backend, app as appmod
    from test_chat_context import router_at

    workspace, _, core = catalogue
    skill(core, 'project-refresh')
    project = 'projects/pilot/README.md'
    readme = workspace / project
    readme.parent.mkdir(parents=True)
    readme.write_text('# Pilot')
    item = 'chat:0123456789ab'
    body = dict(item_id=item, message='Refresh notes', invocation={'project': project}, draft_token='draft')
    monkeypatch.setattr(appmod, 'chat_router', router_at(workspace))
    monkeypatch.setattr(appmod, 'setup_item', lambda board: None)

    async def stream(run, prompt):
        run.prompt_dispatched = True
        content = [{'type': 'text', 'text': '<<<ERROR>>>{"reason":"Provider stopped"}'}]
        yield json.dumps({'type': 'assistant', 'timestamp_ms': 1, 'message': {'content': content}})

    monkeypatch.setattr(ai_backend, 'stream', stream)

    async def invoke():
        async with AsyncClient(transport=ASGITransport(app=appmod.app), base_url='http://localhost') as client:
            response = await client.post('/api/board/chat', json=body)
            assert response.status_code == 200
            replay = await client.post('/api/board/chat', json=body)
            assert replay.status_code == 503 and replay.headers['Roosta-Invocation-Receipt'] == body['draft_token']
            events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
            history = router_at(workspace).conversation_history(item)
            user, assistant = history
            assert assistant['text'] == 'The Assistant could not finish this reply.'
            assert user['invocation_failure'] == replay.json() == {'error': assistant['text']}
            return dict(body=body, events=events, history=history)

    page = fixture_page(tmp_path, history_turn=asyncio.run(invoke()))
    result = run_probe(chrome_path(), page, width, 900, 'command-result')
    assert result['error'] is None, result


@pytest.mark.parametrize("project", [False, True])
def test_cross_page_handoff_is_consumed_once(tmp_path, project):
    result = run_probe(chrome_path(), fixture_page(tmp_path, handoff=True, project=project, without_commands=True), 1440, 900, 'command-result')
    assert result['error'] is None, result


def test_cross_page_chat_reopens_non_text_drafts(tmp_path):
    result = run_probe(chrome_path(), fixture_page(tmp_path, handoff='chat'), 1440, 900, 'command-result')
    assert result['error'] is None, result


def test_shared_shell_loads_one_command_implementation():
    nav = (STATIC / 'nav-count.js').read_text()
    assert "commands.src = '/static/commands.js'" in nav
    assert 'roostaCommandChat' in (STATIC / 'assistant.html').read_text()
    # The desktop loads the same pages rather than a second command dispatcher.
    source = (STATIC.parent.parent.parent / 'desktop/src/main.js').read_text()
    assert 'loadURL' in source


def test_pending_skill_invocation_and_command_retry(tmp_path):
    result = run_probe(chrome_path(), fixture_page(tmp_path, pending=True), 1440, 900, 'command-result')
    assert result['error'] is None, result


def test_fresh_tab_restores_bound_draft_without_commands(tmp_path):
    result = run_probe(chrome_path(), fixture_page(tmp_path, without_commands=True), 1440, 900, 'command-result')
    assert result['error'] is None, result


def test_duplicated_confirmed_handoff_transfers_same_chat_and_token():
    commands = (STATIC / 'commands.js').read_text()
    html = (STATIC / 'assistant.html').read_text()
    sender = commands[commands.index('  async function startChat'):commands.index('  async function monitor')]
    receiver = html[html.index('window.roostaCommandChat='):html.index('function consumeCommandHandoff')]
    subprocess.run(['node', '-e', sender + """
const assert=require('node:assert/strict'), window={}, NEW_CHAT='new';
const sessionStorage=new Map();sessionStorage.setItem=sessionStorage.set.bind(sessionStorage);
let activeId, handoff;
const go=url=>{handoff=sessionStorage.get(new URL(url,'http://localhost').searchParams.get('command'));};
const isGeneralChatId=id=>/^chat:[0-9a-f]{12}$/.test(id),openItem=id=>{activeId=id;};
const saved=new Map(),readPreference=(key,fallback)=>saved.get(key)??fallback;
const uploads=[],context=[],pendingUploads=()=>uploads,contextFor=()=>context;
const document={getElementById:()=>({}),createElement:()=>({})},convo=()=>({log:{prepend(){}}});
const sends=[],submitBoundDraft=(message,binding,transfer)=>sends.push({id:activeId,message,binding,transfer});
(async()=>{
  for(const options of [{skill:{id:'research'}},{invocation:{project:'projects/pilot/README.md'}}]){
    delete window.roostaCommandChat;
    await startChat('One-off task', options);
    const reserved=JSON.parse(handoff);
    assert.ok(isGeneralChatId(reserved.destination));assert.ok(reserved.draftToken);
""" + receiver + """
    saved.clear();window.roostaCommandChat(reserved);
    const expected={id:reserved.destination,message:'One-off task',transfer:true,
      binding:{...(options.skill||options.invocation),draftToken:reserved.draftToken}};
    const draftKey='assistant-draft:'+reserved.destination, bindingKey='assistant-skill:'+reserved.destination;
    saved.set(draftKey,expected.message);saved.set(bindingKey,expected.binding);
    window.roostaCommandChat(reserved);
    assert.deepEqual(sends.splice(0),[expected,expected]);
    for(const added of [uploads,context]){
      added.push('evidence');window.roostaCommandChat(reserved);added.pop();
      assert.equal(sends.length,0);
    }
    for(const [text,binding] of [['Revised task',expected.binding],['',expected.binding],
      [expected.message,{...expected.binding,draftToken:'retry'}],[expected.message,null]]){
      saved.set(draftKey,text);saved.set(bindingKey,binding);
      assert.equal(window.roostaCommandChat(reserved),true);
      assert.equal(sends.length,0);assert.equal(saved.get(draftKey),text);assert.equal(saved.get(bindingKey),binding);
    }
  }
})().catch(error=>{console.error(error);process.exitCode=1;});
"""], check=True)


def test_bound_draft_storage_failures_and_rail():
    html = (STATIC / 'assistant.html').read_text()
    composer = html[html.index('const pendingPreferences='):html.index('function trackUsage')]
    rail = html[html.index('function draftLabel('):html.index('function renderRail()')]
    submit = html[html.index('  const sendInput='):html.index('  sendButton.onclick=sendInput;')]
    rail_box = html[html.index("const askBox="):html.index("document.getElementById('send-new-chat').onclick")]
    transfer = re.search(r'function submitBoundDraft\(.*?\n\}', html, re.S)[0]
    opening = html[html.index('function openItem(id)'):html.index('async function closeItem(id)')]
    subprocess.run(['node', '-e', 'global.window=globalThis;\n' + composer + rail + opening + '''
const assert=require('node:assert/strict');
const id='chat:0123456789ab', draftKey='assistant-draft:'+id, c={draftRevision:1};
const element=()=>({children:[],append(...nodes){this.children.push(...nodes);},before(){},focus(){},
  dispatchEvent(){},addEventListener(){},setAttribute(){},removeAttribute(){},replaceChildren(){this.children=[];}});
global.document={createElement:element,getElementById:()=>input};
global.MutationObserver=class {observe(){}};
const input=element(), sendButton={}, posts=[], notices=[], chats=[];
let activeId=null, query='', blocked=true, resolve;
const values={}, storage=Object.assign(values,{
  getItem(key){return values[key]??null;},
  setItem(key,value){if(blocked) throw Error('Quota exceeded');values[key]=value;},
  removeItem(key){delete values[key];},
});
Object.defineProperty(global,'localStorage',{configurable:true,get(){return storage;}});
const isChatId=key=>key===id,newChatRow=()=>'',escAttr=s=>s,esc=s=>s;
const chatRailItem=row=>'<div data-id="'+row.id+'">Server chat</div>';
const docEditor={leave:()=>true},NEW_CHAT='new',NEW_HIRE='hire',isUnsentChat=key=>key===id;
let railTab;
const uploadState={},openedChats=new Set(),chatHistories={},isGeneralChatId=isChatId;
const isDocId=()=>false,isWorkerId=()=>false,isHireId=()=>false;
const syncItemUrl=()=>{},renderRail=()=>{},itemById=()=>null;
const pendingUploads=key=>readPreference('assistant-uploads:'+key,[]);
const contextFor=key=>readPreference('assistant-context:'+key,[]);
const autosizeComposer=()=>{}, showClosedNotice=message=>notices.push(message);
const send=(item,text,extra)=>{
  posts.push({item,text,extra});
  return new Promise(done=>{resolve=done;});
};
const picker=roostaSkillComposers.attach(input,id);
const choice={id:'research',name:'Research',source:'user',path:'research/SKILL.md'};
picker.bind(choice);
input.value='Use my evidence';
writePreference(draftKey,input.value);
writePreference('assistant-context:'+id,['notes.md']);
''' + submit + '''
(async()=>{
  sendInput();
  assert.equal(posts.length,0);
  assert.match(notices.pop(),/storage/);
  assert.equal(picker.selected().id,choice.id);
  assert.match(renderChats(),/Use my evidence/);
  Object.defineProperty(global,'localStorage',{configurable:true,get(){throw Error('Storage disabled');}});
  assert.match(renderChats(),/Unsent draft/);
  sendInput();
  assert.equal(posts.length,0);
  Object.defineProperty(global,'localStorage',{value:storage,configurable:true});
  blocked=false;
  const first=sendInput();
  assert.equal(posts[0].extra.invocation.skill_id,choice.id);
  assert.deepEqual(JSON.parse(values['assistant-context:'+id]),['notes.md']);
  assert.equal(JSON.parse(values[draftKey]),posts[0].text);
  resolve(false);await first;
  // A read exception on an already saved binding must also block Send.
  Object.defineProperty(global,'localStorage',{configurable:true,get(){throw Error('Storage disabled');}});
  sendInput();assert.equal(posts.length,1);assert.equal(picker.selected().id,choice.id);
  Object.defineProperty(global,'localStorage',{value:storage});
  const retry=sendInput();
  assert.deepEqual(posts[1],posts[0]);
  picker.bind({...choice,id:'new-choice'});input.value='Later draft';c.draftRevision++;
  writePreference(draftKey,input.value);writePreference('assistant-displaced:'+id,true);
  resolve(true);await retry;
  assert.equal(picker.selected().id,'new-choice');
  assert.equal(readPreference(draftKey,''),'Later draft');
  assert.equal(readPreference('assistant-displaced:'+id,false),true);
  picker.clear(picker.selected());
  input.value='';writePreference(draftKey,null);
  for(const [key,value,label] of [
    ['assistant-uploads:',[{id:'0123456789ab',name:'proof.txt'}],'proof.txt'],
    ['assistant-context:',['notes.md'],'notes.md'],
    ['assistant-skill:',{...choice,draftToken:'original-token'},'Research']
  ]){
    writePreference('assistant-displaced:'+id,null);
    writePreference('assistant-context:'+id,null);
    writeDraftPart(key.slice('assistant-'.length,-1),id,value);picker.refresh();
    // Discovery survives a fresh page without an openItem transition.
    activeId='chat:000000000001';
    assert.match(renderChats(),new RegExp(label));
    assert.equal(readPreference('assistant-displaced:'+id,false),true);
    assert.equal(renderChats().split('data-id="'+id+'"').length-1,1);
    chats.push({id});assert.equal(renderChats(),chatRailItem({id}));chats.pop();
    openItem(id);
    assert.deepEqual(readPreference(key+id,null),value);
    const reopened=roostaSkillComposers.attach(element(),id);
    assert.deepEqual(reopened.selected(),key==='assistant-skill:'?value:undefined);
    assert.equal(posts.length,2);
    retireDraft(id);activeId=null;
    assert.doesNotMatch(renderChats(),/Unsent draft/);
    assert.deepEqual(readPreference(key+id,null),value);
    writePreference(key+id,null);picker.refresh();
  }
  const task='Use the rail skill', transfers=[], railMessages=[], destinations=[];
  let overlap, nextId=0;
  function railPage(allowTransfer){
    const field=element(), events={}, buttons=[], notices=[];
    const showClosedNotice=(message,options)=>notices.push({message,...options});
    field.addEventListener=(name,callback)=>events[name]=callback;
    let destination;
    const chatField=element();
    const window={}, document={getElementById:key=>key==='input'?chatField:key==='send-message'?{onclick(){
      transfers.push([chatField.value,window.roostaSkillComposers.for(chatField).selected(),destination]);
      return Promise.resolve(false);
    }}:field,createElement(tag){const node=element();if(tag==='button')buttons.push(node);return node;}};
''' + composer + '''
    const mintChatId=()=>'chat:'+(++nextId).toString(16).padStart(12,'0');
    const isGeneralChatId=id=>/^chat:[0-9a-f]{12}$/.test(id);
    const trackUsage=()=>{},openItem=id=>{
      if(!allowTransfer)return false;
      destinations.push(id);destination=id;window.roostaSkillComposers.attach(chatField,id);
      if(overlap){const run=overlap;overlap=null;run();}
    };
''' + transfer + '''
    const send=(id,message)=>railMessages.push(message);
''' + rail_box + '''
    return {field,events,railPicker,sendNewChat,buttons,notices};
  }
  const firstPage=railPage(true);
  firstPage.railPicker.bind(choice);firstPage.field.value=task;firstPage.events.input({});
  const secondPage=railPage(false);
  assert.equal(secondPage.field.value,task);
  assert.equal(secondPage.railPicker.selected().path,choice.path);
  secondPage.sendNewChat();assert.equal(transfers.length,0);
  const stale=railPage(true);
  blocked=true;stale.field.value='Local edit';stale.events.input({});blocked=false;
  firstPage.field.value='Revised rail task';firstPage.events.input({});
  stale.sendNewChat();
  assert.deepEqual(destinations,[]);assert.deepEqual(transfers,[]);assert.deepEqual(railMessages,[]);
  assert.equal(stale.field.value,'Revised rail task');
  assert.equal(JSON.parse(values['assistant-draft:new-chat-box']),stale.field.value);
  assert.equal(stale.notices.find(n=>n.persistent).message,'Local edit');
  secondPage.field.value='Obsolete edit';secondPage.events.input({});
  assert.equal(secondPage.field.value,'Revised rail task');
  const thirdPage=railPage(true);
  const peer=railPage(true), reserved=peer.railPicker.selected();
  overlap=peer.sendNewChat;
  thirdPage.sendNewChat();
  assert.equal(transfers.length,2);
  assert.deepEqual(transfers[0],transfers[1]);
  assert.equal(transfers[0][2],reserved.destination);
  assert.equal(transfers[0][1].draftToken,reserved.draftToken);
  assert.equal(transfers[0][0],'Revised rail task');
  assert.equal(transfers[0][1].id,choice.id);
  assert.equal(values['assistant-draft:new-chat-box'],undefined);
  assert.equal(values['assistant-skill:new-chat-box'],undefined);
  stale.sendNewChat();assert.equal(transfers.length,2);assert.equal(stale.field.value,'');
  assert.deepEqual(railMessages,[]);
  const railKey='assistant-skill:new-chat-box', taskKey='assistant-draft:new-chat-box';
  for(const action of ['recover','remove']){
    values[taskKey]=JSON.stringify(task);values[railKey]='{';
    Object.defineProperty(global,'localStorage',{configurable:true,get(){throw Error('Storage disabled');}});
    const late=railPage(true);
    Object.defineProperty(global,'localStorage',{value:storage,configurable:true});
    late.field.value='x';late.events.input({});
    assert.equal(late.field.value,task);
    const opened=destinations.length;
    late.sendNewChat();late.sendNewChat();
    assert.equal(destinations.length,opened);
    const remove=late.buttons.at(-1);assert.equal(remove.textContent,'Remove skill');
    if(action==='recover'){
      values[railKey]=JSON.stringify(reserved);
      late.sendNewChat();assert.equal(destinations.length,opened);
      late.sendNewChat();assert.deepEqual(transfers.at(-1),[task,reserved,reserved.destination]);
      assert.deepEqual(railMessages,[]);
    }else{
      remove.onclick();assert.equal(values[railKey],undefined);
      late.sendNewChat();assert.deepEqual(railMessages,[task]);assert.equal(destinations.at(-1),NEW_CHAT);
    }
    assert.equal(destinations.length,opened+1);
  }
  const buttons=[];
  document.createElement=tag=>{const node=element();if(tag==='button')buttons.push(node);return node;};
  picker.bind(choice);
  const staleRemove=buttons.at(-1), replacement={...picker.selected(),draftToken:'replacement'};
  writePreference('assistant-skill:'+id,replacement);
  staleRemove.onclick();
  assert.deepEqual(picker.selected(),replacement);
  assert.deepEqual(readPreference('assistant-skill:'+id,null),replacement);
  assert.notEqual(buttons.at(-1),staleRemove);
  const failed=picker.selected();
  writePreference('assistant-failure:'+id,{token:failed.draftToken,message:'Original task'});
  picker.refresh();input.value='Edited retry';writePreference(draftKey,input.value);
  writePreference('assistant-uploads:'+id,[{id:'attachment'}]);
  const edited=sendInput();assert.notEqual(posts.at(-1).extra.draft_token,failed.draftToken);
  assert.equal(posts.at(-1).text,'Edited retry');assert.deepEqual(pendingUploads(id),[{id:'attachment'}]);
  writePreference(draftKey,'Newer text from another tab');
  const sentToken=picker.selected().draftToken;
  resolve(true);await edited;
  assert.equal(input.value,'Newer text from another tab');
  assert.equal(picker.selected().id,choice.id);assert.notEqual(picker.selected().draftToken,sentToken);
  const historyToken=picker.selected().draftToken;
  chatHistories[id]=[{text:'Newer text from another tab',invocation_receipt:historyToken+':digest',
    invocation_failure:{error:'Failed before dispatch',retry_token:'server-retry'}}];
  input.value='Revised after recorded failure';writePreference(draftKey,input.value);
  const fromHistory=sendInput();
  assert.equal(posts.at(-1).extra.draft_token,'server-retry');
  input.value='Edited while sending';c.draftRevision++;writePreference(draftKey,input.value);
  resolve(true);await fromHistory;
  assert.equal(input.value,'Edited while sending');assert.equal(picker.selected(),undefined);
  Object.defineProperty(global,'localStorage',{configurable:true,get(){throw Error('Storage disabled');}});
  input.value='Ordinary message';writePreference(draftKey,input.value);
  const ordinary=sendInput();
  assert.deepEqual(posts.at(-1),{item:id,text:'Ordinary message',extra:{}});
  assert.equal(input.value,'');resolve(true);await ordinary;
})().catch(error=>{console.error(error);process.exitCode=1;});
'''], check=True)


def test_poll_reconciles_an_already_rendered_receipt():
    html = (STATIC / 'assistant.html').read_text()
    functions = [re.search(rf'function {name}\(.*?\n\}}', html, re.S)[0]
                 for name in ('renderMessages', 'syncConversation')]
    subprocess.run(['node', '-e', '\n'.join(functions) + """
const assert=require('node:assert/strict');
const esc=s=>s, escAttr=esc, userMd=esc, stamp=()=>'', attachmentsHtml=()=>'';
const readPreference=()=>null;
const CSS={escape:s=>s}, activeId=null, chatContexts={}, pendingApprovals={}, activeChats=new Set();
let scrolls=0, rows=0, token, line;
const scrollLog=()=>scrolls++;
const bubble={querySelector:()=>line,insertAdjacentHTML(_,html){
  assert.equal(html,'<div class="err-line">Reconnect the account.</div>');
  assert.ok(!line);line={textContent:'Reconnect the account.'};
}};
const log={insertAdjacentHTML(_,html){
  rows++;token=html.match(/data-draft-token="([^"]+)"/)?.[1];
},querySelector:sel=>sel==='[data-draft-token="'+token+'"]'?bubble:null};
const convos={chat:{log,seeded:true,historyCount:1}};
const row={role:'user',text:'Task',invocation_receipt:'original:digest',invocation_pending:true};
const chatHistories={chat:[row]};
renderMessages(log,'chat',[row]);
syncConversation('chat');assert.equal(scrolls,0);
delete row.invocation_pending;row.invocation_failure={error:'Reconnect the account.'};
syncConversation('chat');syncConversation('chat');
assert.equal(rows,1);assert.equal(scrolls,1);assert.equal(line.textContent,row.invocation_failure.error);
line.textContent='Connection lost.';syncConversation('chat');syncConversation('chat');
assert.equal(scrolls,2);assert.equal(line.textContent,row.invocation_failure.error);
"""], check=True)


def test_open_cancel_menu_pins_local_document_invocation():
    html = (STATIC / 'assistant.html').read_text()
    refresh = re.search(r'function refreshCancelTurn\(.*?\n\}', html, re.S)[0]
    handle = re.search(r'function handle\(.*?\n\}', html, re.S)[0]
    click = html[html.index('  if(cancelTurn) cancelTurn.onclick'):html.index("  pane.querySelectorAll('[data-context]')")]
    opening = html[html.index('function openItem(id)'):html.index('async function closeItem(id)')]
    subprocess.run(['node', '-e', opening + refresh + handle + """
const assert=require('node:assert/strict');
let activeId='doc:current.md'; const id=activeId;
const convos={[id]:{}}, chatProgress={}, isHireId=()=>false, isDocId=()=>true;
let expanded='false', request;
const cancelTurn={dataset:{},classList:{add(){cancelTurn.hidden=true;},toggle(_,hidden){cancelTurn.hidden=hidden;}}};
const contextToggle={dataset:{paneId:id},getAttribute:()=>expanded,classList:{toggle(){}},focus(){}};
const document={getElementById:key=>key==='cancel-turn'?cancelTurn:contextToggle,
  createElement:()=>({setAttribute(){},remove(){}})};
const convo=key=>convos[key], renderReplyProgress=()=>{};
const c={log:{appendChild(){}}}, setContextMenu=()=>{}, scrollLog=()=>{};
let finishHistory, railTab;
const load=()=>new Promise(resolve=>{finishHistory=resolve;});
const next='chat:222222222222', chats=[{id:next}], chatHistories={}, historyFetched=new Set(), openedChats=new Set();
const NEW_CHAT='new', NEW_HIRE='hire', isChatId=()=>true, isGeneralChatId=()=>true, isWorkerId=()=>false;
const docEditor={leave:()=>true}, renderRail=refreshCancelTurn, syncItemUrl=()=>{}, itemById=()=>null;
const fetch=async(url, options)=>{request=[url,JSON.parse(options.body)];return {ok:true};};
""" + click + """
(async()=>{
  refreshCancelTurn();
  expanded='true';
  chatProgress[id]={run_id:'other'};
  refreshCancelTurn();assert.ok(cancelTurn.hidden);assert.equal(cancelTurn.dataset.run,'');
  expanded='false';
  refreshCancelTurn();assert.equal(cancelTurn.hidden,false);assert.equal(cancelTurn.dataset.run,'other');
  delete chatProgress[id];
  convos[id].stream={_attemptId:'second'};
  refreshCancelTurn();
  expanded='true';
  const stream=convos[id].stream;
  stream.querySelector=()=>({});
  const progress={kind:'progress',item_id:id,run_id:'direct',attempt_id:'second'};
  for(const foreign of [{attempt_id:'first'}, {item_id:'doc:other.md'}, {submitted_item_id:'doc:else.md'}]){
    handle(id,{...progress,...foreign},stream);
    assert.ok(cancelTurn.hidden);assert.equal(stream._run,undefined);
  }
  handle(id,{kind:'text',item_id:id,run_id:'stale',text:'foreign'},stream);
  assert.equal(stream._run,undefined);
  handle(id,progress,{querySelector:()=>({})});
  assert.ok(cancelTurn.hidden);
  handle(id,progress,stream);
  assert.equal(cancelTurn.hidden,false);
  handle(id,{...progress,run_id:'stale'},stream);
  await cancelTurn.onclick();
  assert.deepEqual(request,['/api/board/chat/direct/cancel',{item_id:id}]);
  request=null;
  chatProgress[next]={run_id:'next-run'};
  assert.equal(openItem(next),false);
  assert.equal(activeId,next);
  expanded='false';refreshCancelTurn(); // More on the old pane while history is pending.
  expanded='true';refreshCancelTurn();
  assert.ok(cancelTurn.hidden && cancelTurn.disabled);
  await cancelTurn.onclick();assert.equal(request,null);
  finishHistory();await Promise.resolve();
})().catch(error=>{console.error(error);process.exitCode=1;});
"""], check=True)


def test_failed_replay_recovers_without_board_history():
    html = (STATIC / 'assistant.html').read_text()
    send = html[html.index('function send(id,message,extra='):html.index('function clearQueuedNotes(')]
    sync = re.search(r'function syncConversation\(.*?\n\}', html, re.S)[0]
    handle = re.search(r'function handle\(.*?\n\}', html, re.S)[0]
    cancel_menu = re.search(r'function refreshCancelTurn\(.*?\n\}', html, re.S)[0]
    subprocess.run(['node', '-e', send + sync + handle + cancel_menu + """
const assert=require('node:assert/strict');
let activeChats=new Set(); const activeId='chat', convo=()=>c;
const uploads=[{id:'proof'}],context=['notes.md'];
const pendingUploads=()=>uploads,contextFor=()=>context,attachmentsHtml=()=>'',stamp=()=>'',esc=s=>s,userMd=esc;
const trackUsage=()=>{},flushPreferences=()=>{},renderRail=()=>{},renderUploads=()=>{},scrollLog=()=>{};
const isChatId=()=>false,isGeneralChatId=()=>true;
let sendSequence=0,token='draft', savedLine=null, binding={draftToken:'draft'};
const values=new Map([['assistant-skill:chat',binding]]);
const readPreference=key=>values.get(key),writePreference=(key,v)=>values.set(key,v);
const window={roostaSkillComposers:{for:()=>null}};
const chatHistories={},chatContexts={},pendingApprovals={},escAttr=esc,CSS={escape:esc};
const rows=[],createRow=()=>({
  bubble:{dataset:{},insertAdjacentHTML(){}},querySelector(sel){return sel==='.bubble'?this.bubble:null;},
  remove(){rows.splice(rows.indexOf(this),1);}
});
const isHireId=()=>false, isDocId=()=>false, chatProgress={};
const cancel={dataset:{},classList:{toggle(_,hidden){cancel.hidden=hidden;}}};
let expanded=false; const toggle={dataset:{paneId:activeId},getAttribute:()=>String(expanded),classList:{toggle(){}}};
const document={createElement:createRow,getElementById:id=>({'cancel-turn':cancel,'context-toggle':toggle})[id]};
const c={historyCount:0,seeded:true,log:{
  querySelectorAll:()=>[],querySelector(sel){
    if(sel==='.receipt-failure')return rows.find(r=>r.dataset);
    if(sel==='[data-draft-token="draft"] .err-line')return savedLine;
    return null;
  },
  insertAdjacentHTML(_,html){
    this.lastElementChild=createRow();rows.push(this.lastElementChild);
    if(html.includes('receipt-failure')){
      const failure=readPreference('assistant-failure:chat');
      assert.ok(html.includes(failure.error));this.lastElementChild.dataset={token:failure.token};
    }
  },
  appendChild(row){rows.push(row);}
}};
const convos={chat:c},load=()=>{}; // The board is unavailable.
let confirmed=false, offline=false, stream=false, replay=false, calls=0;
const attempts=[], submissions=new Set();
const retireDraft=()=>{},setPendingUploads=()=>{};
const streamBody=(id,res,ai)=>handle(id,{kind:'error',item_id:id,run_id:'r',
  invocation_failure:{error:'Stream failed'},payload:{reason:'Stream failed'}},ai);
const fetch=async(_,options)=>{
  calls++;
  const submission=options.headers['Roosta-Submission-Id'];
  assert.match(submission,/^[a-f0-9]{32}$/);
  assert.equal(c.stream._submissionId,submission);
  assert.ok(!submissions.has(submission)); submissions.add(submission);
  if(calls===1){
    refreshCancelTurn();expanded=true;
    chatProgress.chat={run_id:'stale',draft_token:'draft',attempt_id:'other-tab'};
    refreshCancelTurn();assert.ok(cancel.hidden);
    chatProgress.chat={run_id:'current',draft_token:'draft',submission_id:submission,attempt_id:JSON.parse(options.body).attempt_id};
    refreshCancelTurn();assert.equal(cancel.hidden,false);assert.equal(cancel.dataset.run,'current');
    chatProgress.chat.run_id='replacement';
    refreshCancelTurn();assert.ok(cancel.hidden);assert.equal(cancel.dataset.run,'current');
  }
  attempts.push(options.body);
  if(confirmed)activeChats=new Set(['chat']); // A newer board response identified another live turn.
  if(offline)throw Error('Network unavailable');
  if(replay)return {ok:true,status:204};
  if(stream)return {ok:true,status:200};
  const body=JSON.parse(options.body);
  assert.deepEqual(body.uploads,['proof']);assert.deepEqual(body.context_paths,context);
  return {ok:false,status:token?503:400,headers:new Headers(token?{'Roosta-Invocation-Receipt':token}:{}),
    json:async()=>({error:token?'Provider stopped':'Attachment not found'})};
};
(async()=>{
  for(let attempt=0;attempt<2;attempt++){
    assert.equal(await send(activeId,'Run task',{invocation:{skill_id:'skill'},draft_token:'draft'}),false);
    await new Promise(resolve=>setImmediate(resolve));
    assert.deepEqual(readPreference('assistant-failure:chat'),{token:'draft',error:'Provider stopped',message:'Run task'});
    assert.equal(rows.length,1);assert.equal(rows[0].dataset.token,'draft');
  }
  rows.length=0;syncConversation('chat');assert.equal(rows.length,1);
  c.historyCount=1;
  chatHistories.chat=[{invocation_receipt:'draft:digest',invocation_failure:{error:'Provider stopped'}}];
  savedLine={textContent:'Provider stopped'};
  syncConversation('chat');assert.equal(rows.length,0); // History now owns the error.
  token=null;
  await send(activeId,'Run task',{invocation:{skill_id:'skill'},draft_token:'draft'});
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(rows[0].bubble.textContent,'Attachment not found');
  assert.equal(activeChats.has(activeId),false);
  confirmed=true;offline=true;
  assert.equal(await send(activeId,'Run task',{invocation:{skill_id:'skill'},draft_token:'draft'}),false);
  assert.equal(activeChats.has(activeId),true);
  assert.equal(c.busy,false);assert.equal(c.stream,null);
  assert.equal(readPreference('assistant-skill:chat').draftToken,'draft');
  const lost=attempts.length;
  offline=false;confirmed=false;
  const original={invocation:{skill_id:'skill'},draft_token:'draft'};
  for(const [message,extra] of [['Edited',original],['Run task',{...original,draft_token:'new'}],
    ['Run task',{...original,invocation:{skill_id:'another'}}]]){
    assert.equal(send(activeId,message,extra),false);
  }
  uploads.push({id:'extra'});assert.equal(send(activeId,'Run task',original),false);uploads.pop();
  context.push('other.md');assert.equal(send(activeId,'Run task',original),false);context.pop();
  assert.equal(attempts.length,lost);
  replay=true;
  assert.equal(await send(activeId,'Run task',{invocation:{skill_id:'skill'},draft_token:'draft'}),true);
  assert.equal(attempts.length,lost+1);
  const {attempt_id:first,...sent}=JSON.parse(attempts[lost-1]);
  const {attempt_id:second,...retried}=JSON.parse(attempts[lost]);
  assert.ok(first && second);assert.notEqual(first,second);assert.deepEqual(sent,retried);
  assert.equal(c.busy,false);assert.equal(c.stream,null);
  replay=false;
  confirmed=true;
  for(offline of [true,false]){
    activeChats.clear();
    const before=calls;
    await send(activeId,'Run task',{invocation:{skill_id:'skill'},draft_token:'draft'});
    await new Promise(resolve=>setImmediate(resolve));
    assert.equal(calls,before+1);
    assert.equal(activeChats.has(activeId),true);
    assert.equal(send(activeId,'Run task',{invocation:{skill_id:'skill'}}),false);
  }

  confirmed=false;offline=false;stream=true;activeChats.clear();savedLine=null;
  await send(activeId,'Stream task',{invocation:{skill_id:'skill'},draft_token:'stream-token'});
  await new Promise(resolve=>setImmediate(resolve));
  assert.deepEqual(readPreference('assistant-failure:chat'),{token:'stream-token',message:'Stream task',error:'Stream failed'});
  rows.length=0;delete chatHistories.chat;c.busy=false;c.historyCount=0;activeChats.clear();
  syncConversation('chat');syncConversation('chat');
  assert.equal(rows.length,1);assert.equal(rows[0].dataset.token,'stream-token');

})().catch(error=>{console.error(error);process.exitCode=1;});
"""], check=True)


def test_edited_project_prepares_fresh_draft_and_copies_chat_owned_uploads():
    html = (STATIC / 'assistant.html').read_text()
    functions = [re.search(rf'(?:async )?function {name}\(.*?\n\}}', html, re.S)[0]
                 for name in ('freshProjectDraft', 'pendingUploads', 'uploadUrl', 'uploadOne')]
    submit = html[html.index('  const sendInput='):html.index('  sendButton.onclick=sendInput;')]
    subprocess.run(['node', '-e', '\n'.join(functions) + submit + """
const assert=require('node:assert/strict');
const id='chat:000000000001', fresh='chat:000000000002', NEW_CHAT='new';
const binding={project:'projects/pilot/README.md',draftToken:'original'};
const input={value:'Edited project task'}, draftKey='assistant-draft:'+id, c={draftRevision:1};
const picker={selected:()=>binding,refresh:()=>false};
const target={dispatchEvent(){values['assistant-draft:'+fresh]=target.value;}};
const window={roostaSkillComposers:{for:field=>field===input?picker:{bind(choice){target.binding=choice;}}}};
const document={getElementById:()=>target}, sendButton={};
let activeId=id;
const openItem=key=>{assert.equal(key,NEW_CHAT);activeId=fresh;};
const UPLOAD_ID=/^[0-9a-f]{12}$/, MAX_UPLOADS=8, ctx=['notes.md'];
const values={
  [draftKey]:input.value,
  ['assistant-context:'+id]:ctx,
  ['assistant-failure:'+id]:{message:'Original project task',error:'Failed',token:'original'},
  ['assistant-uploads:'+id]:[
    {id:'123456789abc',name:'proof.txt'}, {id:'123456789abd',name:'missing.txt'},
    {id:'../elsewhere',name:'untrusted.txt'}]
};
const chatHistories={},readPreference=(key,fallback)=>values[key]??fallback;
const writeDraftPart=(kind,id,value)=>{values['assistant-'+kind+':'+id]=value;};
const setPendingUploads=(id,list)=>writeDraftPart('uploads',id,list);
const contextFor=id=>readPreference('assistant-context:'+id,[]);
const flushPreferences=()=>{},renderContextFiles=()=>{},showClosedNotice=()=>{},renderUploads=()=>{};
const state={busy:[],errors:[]},uploadingState=()=>state;
const calls=[];
const fetch=async(url,options)=>{
  calls.push([url,options]);
  if(!options)return {ok:url.includes('123456789abc'),blob:async()=>new Blob(['proof'])};
  assert.equal(await options.body.text(),'proof');
  return {ok:true,json:async()=>({id:'987654321abc',name:'proof.txt',size:5})};
};
(async()=>{
  await sendInput(); // A recorded post-dispatch replay has no server retry token.
  assert.equal(activeId,fresh);assert.deepEqual(target.binding,{project:binding.project});
  assert.equal(values['assistant-draft:'+fresh],input.value);
  assert.deepEqual(contextFor(fresh),ctx);
  assert.deepEqual(calls.map(([url])=>url),[
    uploadUrl(id,'123456789abc'),uploadUrl(id,'123456789abd'),
    '/api/board/chat/upload?item_id=chat%3A000000000002&name=proof.txt']);
  assert.deepEqual(pendingUploads(fresh).map(u=>u.id),['987654321abc']);
  assert.equal(pendingUploads(id).length,2);
  assert.deepEqual(state.busy,[]);assert.match(state.errors.join(),/missing.txt/);
})().catch(error=>{console.error(error);process.exitCode=1;});
"""], check=True)


def test_deletion_frees_quota_before_retrying_binding_and_text():
    html = (STATIC / 'assistant.html').read_text()
    prefs = html[html.index('const pendingPreferences='):html.index('function writeDraftPart')]
    subprocess.run(['node', '-e', prefs + """
const assert=require('node:assert/strict');
const disk=new Map(), writes=[];
const localStorage={
  getItem(key){return disk.get(key)??null;},
  removeItem(key){disk.delete(key);},
  setItem(key,value){
    if([...disk.values()].join('').length+value.length>20) throw Error('Quota exceeded');
    disk.set(key,value);writes.push(key);
  }
};
writePreference('old','x'.repeat(18));
writePreference('binding','skill');writePreference('task','edited');
assert.deepEqual([...disk.keys()],['old']);
writePreference('old',null);
assert.deepEqual(writes,['old','binding','task']);
assert.deepEqual([...disk.values()].map(s=>JSON.parse(s)),['skill','edited']);
assert.equal(pendingPreferences.size,0);
"""], check=True)


def test_deferred_write_preserves_peer_draft():
    html = (STATIC / 'assistant.html').read_text()
    prefs = html[html.index('const pendingPreferences='):html.index('function writeDraftPart')]
    subprocess.run(['node', '-e', """
const assert=require('node:assert/strict'), disk=new Map(), notices=[];
let full=false;
const localStorage={getItem:key=>disk.get(key)??null,
  setItem(key,value){if(full)throw Error('quota');disk.set(key,value);},
  removeItem(key){if(full)throw Error('offline');disk.delete(key);}};
function tab(){
  const showClosedNotice=(message,options)=>notices.push({message,...options});
""" + prefs + """
  return {writePreference,readPreference};
}
const a=tab(), b=tab(), key='assistant-draft:chat:0123456789ab';
for(const edit of ['Copy this local edit',null]){
  b.writePreference(key,'Original');full=true;
  a.writePreference(key,'First edit');a.writePreference(key,edit);
  a.writePreference('assistant-skill:chat:0123456789ab','Stale skill');
  full=false;b.writePreference(key,'Saved in B');a.writePreference('assistant-order-v1','date');
  assert.equal(a.readPreference(key,''),'Saved in B');
  assert.equal(b.readPreference(key,''),'Saved in B');
  assert.equal(notices.at(-1).persistent,true);
  if(edit) assert.equal(notices.at(-2).message,edit);
  assert.equal(b.readPreference('assistant-skill:chat:0123456789ab',null),null);
}
assert.equal(notices.length,4);
"""], check=True)


@pytest.mark.parametrize('bad_binding', ['{', '{"id":"incomplete"}', 'read error'])
def test_fresh_composer_requires_binding_recovery_or_explicit_removal(bad_binding):
    html = (STATIC / 'assistant.html').read_text()
    composer = html[html.index('const pendingPreferences='):html.index('function trackUsage')]
    submit = html[html.index('  const sendInput='):html.index('  sendButton.onclick=sendInput;')]
    subprocess.run(['node', '-e', """
const assert=require('node:assert/strict'), bad=""" + json.dumps(bad_binding) + """;
for(const recovery of ['remove','reread','peer repair']){
  const id='worker:scout', draftKey='assistant-draft:'+id, key='assistant-skill:'+id;
  const task='Use the saved task', choice={id:'research',name:'Research',source:'core',path:'SKILL.md',draftToken:'first'};
  const values={[draftKey]:JSON.stringify(task),[key]:bad}, buttons=[], posts=[], window={};
  const localStorage={getItem(key){if(values[key]==='read error')throw Error('offline');return values[key]??null;},
    removeItem(key){delete values[key];},setItem(key,value){values[key]=value;}};
  const element=()=>({append(){},before(){},focus(){},replaceChildren(){},
    setAttribute(){},removeAttribute(){},addEventListener(){}});
  const document={createElement(tag){const node=element();if(tag==='button')buttons.push(node);return node;}};
  const MutationObserver=class{observe(){}},showClosedNotice=()=>{},autosizeComposer=()=>{};
  const input={...element(),value:task},sendButton={},c={draftRevision:0},chatHistories={};
  const send=(id,message,extra)=>{posts.push({message,extra});};
""" + composer + submit + """
  const picker=window.roostaSkillComposers.attach(input,id);
  sendInput();sendInput();assert.equal(posts.length,0);assert.equal(input.value,task);
  const remove=buttons.at(-1);assert.equal(remove.textContent,'Remove skill');
  if(recovery!=='remove'){
    values[key]=JSON.stringify(choice);
    if(recovery==='peer repair') remove.onclick(); // A stale Remove must reveal the repaired selection.
    else sendInput();
    assert.equal(posts.length,0);assert.deepEqual(picker.selected(),choice);
  }else{
    remove.onclick();assert.equal(values[key],undefined);
  }
  sendInput();
  assert.deepEqual(posts,[{message:task,extra:recovery!=='remove'?{invocation:{skill_id:'research'},draft_token:'first'}:{}}]);
}
"""], check=True)


def test_late_open_targets_preserve_query_and_selected_page():
    js = (STATIC / 'commands.js').read_text()
    render = js[js.index('  function render('):js.index('  function showCommands')]
    choose = js[js.index('  async function chooseCommand'):js.index('  function chatPreview')]
    subprocess.run(['node', '-e', render + choose + """
const assert=require('node:assert/strict');
const PAGES=[{name:'Workers',path:'/runner'},{name:'Workspace',path:'/workspace'}];
const node=()=>({setAttribute(){},append(){},focus(){},replaceChildren(){}});
const el=node,search=node(),list=node(),detail=node(),status={},back={},dialog={open:true};
let rows=[],visible=[],index=0,chosen,stage,busy=false,activated=false,generation=0,catalogue;
let release,destination;
const json=()=>new Promise(resolve=>{release=resolve;}),highlight=()=>{},go=url=>{destination=url;};
(async()=>{
  const ready=chooseCommand('open');
  search.value='Work';render();index=1;
  release({projects:[],documents:[{name:'Work notes',kind:'Document',path:'notes.md'}]});
  await ready;
  assert.equal(search.value,'Work');
  assert.deepEqual(visible.map(row=>row.name),['Workers','Workspace','Work notes']);
  visible[index].select();assert.equal(destination,'/workspace');
})().catch(error=>{console.error(error);process.exitCode=1;});
"""], check=True)


def test_document_chat_opens_browser_draft_before_following_alias():
    html = (STATIC / 'assistant.html').read_text()
    workspace = (STATIC / 'workspace.js').read_text()
    chat_url = workspace[workspace.index('function chatUrl('):workspace.index('function renderSelection(')]
    startup = re.search(r'async function startAssistant\(\).*?\n\}', html, re.S)[0]
    path_check = re.search(r'function workspaceMarkdownPath\(.*?\n\}', html, re.S)[0]
    request = html[html.index('let requestedItem=new URLSearchParams'):html.index('function contextLabel(')]
    files = html[html.index('  if(!requestedFilesUsed'):html.index('  const contextToggle=', html.index('  if(!requestedFilesUsed'))]
    draft = html[html.index("  const draftKey='assistant-draft:'+id;", html.index('function openItem(')):
                 html.index('  window.roostaSkillComposers.attach(input,id);')]
    subprocess.run(['node', '-e', chat_url + path_check + """
const assert=require('node:assert/strict');
const alias='doc:original.md', target='doc:new.md', params=new URLSearchParams({item:alias});
const isDocId=id=>id.startsWith('doc:'), activeId=null;
const values=new Map(), readPreference=(key,fallback)=>values.get(key)??fallback;
const writeDraftPart=(part,id,value)=>values.set('assistant-'+part+':'+id,value);
const setInterval=()=>{}, autosizeComposer=()=>{};
async function open(files, picker=false){
  const location=new URL(chatUrl(files,'Suggested question',picker?undefined:alias),'http://localhost');
  const fetch=async(url,opts)=>{
    assert.equal(url,location.href);assert.equal(opts.method,'HEAD');
    return {ok:true,headers:new Headers({'Content-Location':'/assistant?item=doc%3Anew.md'})};
  };
  const input={addEventListener(){},focus(){}};
  let requestedAskUsed=false;
""" + request + startup + """
  const load=()=>{
    const id=requestedItem;
""" + files + draft + """
  };
  await startAssistant();
  return [requestedItem,input.value,contextFor(requestedItem)];
}
(async()=>{
  for(const [part,value] of [['draft','Unsent'],['context',['notes.md']],['uploads',[{id:'proof'}]],
                             ['skill',{id:'research'}]]){
    values.clear();writeDraftPart(part,alias,value);
    assert.deepEqual(await open(['linked.md']),[alias,part==='draft'?value:'Suggested question',
                                                part==='context'?value:['linked.md']]);
    assert.deepEqual(readPreference('assistant-'+part+':'+alias),value);
  }
  values.clear();writeDraftPart('context',alias,[]);
  writeDraftPart('draft',target,'Original text');writeDraftPart('context',target,['kept.md']);
  assert.deepEqual(await open(['linked.md']),[target,'Original text',['kept.md']]);
  assert.equal(readPreference('assistant-draft:'+target),'Original text');
  writeDraftPart('draft',alias,'Alias draft');writeDraftPart('context',alias,['old.md']);
  assert.deepEqual(await open(['new.md'],true),[alias,'Alias draft',['new.md']]);
  assert.deepEqual(await open([],true),[alias,'Alias draft',[]]);
  for(const selection of [[],['new.md']]){
    values.clear();writeDraftPart('context',target,['kept.md']);
    assert.deepEqual(await open(selection,true),[alias,'Suggested question',selection]);
    assert.deepEqual(readPreference('assistant-context:'+target),['kept.md']);
  }
  values.clear();
  assert.deepEqual(await open(['linked.md']),[target,'Suggested question',['linked.md']]);
})().catch(error=>{console.error(error);process.exitCode=1;});
"""], check=True)


def test_document_send_keeps_draft_until_accepted():
    html = (STATIC / 'assistant.html').read_text()
    send = html[html.index('function send(id,message,extra='):html.index('function clearQueuedNotes(')]
    submit = html[html.index('  const sendInput='):html.index('  sendButton.onclick=sendInput;')]
    subprocess.run(['node', '-e', send + """
const assert=require('node:assert/strict');
const id='doc:original.md', activeId=id, draftKey='assistant-draft:'+id, input={value:'Submitted'}, sendButton={};
const values=new Map([[draftKey,input.value]]), readPreference=(key,fallback)=>values.get(key)??fallback;
const writePreference=(key,value)=>values.set(key,value);
let uploads=[{id:'proof'}], sendSequence=0, finish;
const pendingUploads=()=>uploads, setPendingUploads=(_,next)=>{uploads=next;}, contextFor=()=>['notes.md'];
const activeChats=new Set([id]), chats=[{id}], c={draftRevision:0,log:{querySelectorAll:()=>[],
  insertAdjacentHTML(){this.lastElementChild={querySelector:()=>null};}}};
const convo=()=>c, isDocId=key=>key===id, isGeneralChatId=()=>false, isChatId=isDocId;
const picker={selected:()=>undefined,refresh:()=>false,clear(){}}, window={roostaSkillComposers:{for:()=>picker}};
const document={getElementById:()=>input}, renderUploads=()=>{sendButton.disabled=!!c.submissionPending;};
const autosizeComposer=()=>{},trackUsage=()=>{},attachmentsHtml=()=>'',stamp=()=>'',esc=s=>s,userMd=esc,scrollLog=()=>{};
const clearQueuedNotes=()=>{},load=()=>{};
let payload;
const fetch=(_,options)=>{payload=JSON.parse(options.body);return new Promise(done=>{finish=done;});};
""" + submit + """
(async()=>{
  const rejected=sendInput();
  assert.equal(sendInput(),undefined);
  assert.equal(payload.item_id,id);assert.equal(payload.canonical_document,true);
  assert.deepEqual(payload.uploads,['proof']);assert.deepEqual(payload.context_paths,['notes.md']);
  assert.equal(input.value,'Submitted');assert.deepEqual(uploads,[{id:'proof'}]);
  finish({ok:false,status:409,json:async()=>({error:'The document path changed.'})});
  assert.equal(await rejected,false);
  assert.equal(input.value,'Submitted');assert.equal(values.get(draftKey),'Submitted');
  assert.deepEqual(uploads,[{id:'proof'}]);
  const accepted=sendInput();
  input.value='Next draft';c.draftRevision++;writePreference(draftKey,input.value);
  uploads=[...uploads,{id:'later'}];
  finish({ok:true,status:202,json:async()=>({position:1})});
  assert.equal(await accepted,true);
  assert.equal(input.value,'Next draft');assert.equal(values.get(draftKey),input.value);
  assert.deepEqual(uploads,[{id:'later'}]);
  const next=sendInput();
  finish({ok:true,status:202,json:async()=>({position:2})});await next;
  assert.equal(input.value,'');assert.equal(values.get(draftKey),null);assert.deepEqual(uploads,[]);
})().catch(error=>{console.error(error);process.exitCode=1;});
"""], check=True)
