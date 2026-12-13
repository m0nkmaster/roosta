"""Exercise the real composer popover without any provider processes."""
import pytest

from chrome_probe import run_probe
from test_columns import STATIC, chrome_path


@pytest.mark.parametrize('width', [390, 1280])
def test_chat_ai_popover(tmp_path, width):
    chrome = chrome_path()
    if not chrome:
        pytest.skip('Chrome or Chromium is required for the picker probe')
    source = (STATIC / 'assistant.html').read_text()
    markup = source[source.index('<div class="chat-ai">'):].split('`}', 1)[0]
    page = tmp_path / 'choice.html'
    styles = source.split('<style>', 1)[1].split('</style>', 1)[0]
    page.write_text('<!doctype html><style>' + styles + '.chat-ai{position:fixed;right:1rem;bottom:1rem}</style>'
                    + '<script src="' + (STATIC / 'chat-choice.js').as_uri() + '"></script>' + markup + '''
<script>
const panel=document.querySelector('[popover]'),trigger=panel.previousElementSibling;
let choice={connection:'a',model:'',effort:''},writes=[],reads=0,busy=false,release,oldRunner=false;
const reply=data=>({ok:true,json:async()=>data});
window.fetch=async(url,opts)=>{
  if(opts?.method==='POST'){
    const b=JSON.parse(opts.body);writes.push(b);
    if(b.connection==='b' && choice.connection==='a') await new Promise(resolve=>release=resolve);
    choice={connection:b.connection,model:b.model,effort:b.effort};return reply({choice});
  }
  reads++;
  if(oldRunner)return {ok:false,status:404,json:async()=>({detail:'Not Found'})};
  if(url.startsWith('/api/ai/chat-choice?'))return reply({choice,default:'a',recent_models:choice.connection==='b'?['removed','four','two']:[],accounts:[
    {id:'a',provider:'anthropic',service:'Claude',label:'Work',connected:true},
    {id:'b',provider:'openai',service:'OpenAI',label:'Personal',connected:true}]});
  if(url.startsWith('/api/ai/models?'))return reply({models:['fast','two','three','four','five'].map(id=>({id,label:id})),default_label:'Fast',default:'fast'});
  if(url.startsWith('/api/ai/efforts?'))return reply({levels:['low','high']});
  throw Error(url);
};
const settle=async()=>{for(let i=0;i<40;i++)await Promise.resolve()};
const check=(ok,msg)=>{if(!ok)throw Error(msg)};
const btn=k=>Array.from(panel.querySelectorAll('button')).find(b=>b.dataset.key===k);
const models=()=>Array.from(panel.querySelectorAll('[data-key^="model:"]'),b=>b.dataset.key.slice(6)).join(',');
const click=async k=>{check(btn(k),'missing '+k);btn(k).click();await settle()};
const open=async()=>{const toggled=new Promise(r=>panel.addEventListener('toggle',r,{once:true}));trigger.click();await toggled;await settle()};
(async()=>{
  roostaChatChoice.mount(panel,'item-1',()=>busy);await settle();
  const label=trigger.querySelector('.chat-ai-model');
  check(reads===2 && !panel.matches(':popover-open') && label.textContent==='Fast','resolved default visible before opening');
  const initial=trigger.getBoundingClientRect();
  await open();check(btn('Use account default').ariaPressed==='true','inherited model marked');
  check(models()==='fast,two,three,four','provider order before first use');
  const box=panel.getBoundingClientRect();check(trigger.getBoundingClientRect().top===initial.top && box.bottom<=initial.top
    && Math.abs(box.right-initial.right)<=1 && box.left>=0 && box.top>=0,'anchored above icon without layout shift');
  await click('Account');await click('OpenAI · Personal');check(roostaChatChoice.saving('item-1'),'saving guard');
  release();await settle();await click('Effort');await click('high');
  check(choice.model==='fast' && choice.effort==='high' && btn('model:fast').ariaPressed==='true','pin model with effort');
  check(models()==='four,two,fast,three','recent models lead the shortlist');
  await click('More models…');check(models()==='four,two,fast,three,five','full list preserves recency and catalogue order');
  const input=panel.querySelector('input');input.value='five';input.oninput();
  check(!btn('model:fast') && btn('model:five'),'search filters catalogue');
  await click('model:five');check(!panel.matches(':popover-open') && choice.model==='five' && label.textContent==='five','model saves, updates label and dismisses');
  await open();check(btn('model:five').ariaPressed==='true','current model always in shortlist');
  await click('Use account default');check(!choice.model && !choice.effort && label.textContent==='Fast','reset restores the actual default label');
  check(writes.length===4 && writes.every(w=>w.item_id==='item-1'),'one write per choice');
  busy=true;await open();check(btn('model:fast').disabled,'busy lock');
  oldRunner=true;window.dispatchEvent(new Event('focus'));await settle();busy=false;roostaChatChoice.update();
  check(panel.querySelector('[role=status]').textContent.includes('restart Roosta'),'older backend guidance');
  return {ok:true};
})().catch(e=>({error:e.message})).then(result=>{
  const out=document.createElement('pre');out.id='result';out.textContent=JSON.stringify(result);document.body.append(out);
});
</script>''')
    assert run_probe(chrome, page, width, 900, 'result', virtual_time_ms=1000) == {'ok': True}
