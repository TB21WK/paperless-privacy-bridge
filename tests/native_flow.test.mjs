import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import test from 'node:test';

// Several listeners for one event, called together like in a browser.
class Listeners {
  all=new Map();
  set(name,callback){(this.all.get(name) || this.all.set(name,new Set()).get(name)).add(callback);}
  delete(name,callback){this.all.get(name)?.delete(callback);}
  has(name){return Boolean(this.all.get(name)?.size);}
  get(name){return this.has(name)?event=>{for(const callback of [...this.all.get(name)])callback(event);}:undefined;}
}
const source=fs.readFileSync(new URL('../native/native.js',import.meta.url),'utf8');
function harness({approvalStatus=200,cancel=false,trusted=true,saveStatus=200,remember=false,rememberStatus=200,novelCorrespondent=false,metadataStatus=200,manualStatus=200,prepareError=null,preparedText='Synthetic [PRIVATE] invoice',review=null,keyReplies=null,blocked=null,paperlessAi=null,confirmHints=false,menu={}}={}) {
  const calls=[];const rawXhrs=[];const views=[];let now=1_000_000,suggested=['Synthetic & Sons'];
  let nativeMenuOpens=0;
  const settle=async()=>{for(let i=0;i<8;i++)await new Promise(setImmediate);};
  class Element {
    constructor(tag){this.tag=tag;this.children=[];this.listeners=new Map();this.isConnected=true;this.disabled=false;this.checked=false;this.hidden=false;this.textContent='';this.value='';this.dataset={};this.selectionStart=0;this.selectionEnd=0;}
    append(...values){this.children.push(...values);}
    after(...values){body.children.push(...values);}
    replaceChildren(...values){this.children=values;}
    setAttribute(name,value){this[name]=value;}
    addEventListener(name,callback){this.listeners.set(name,callback);}
    closest(selector){return selector==='button' && this.tag==='button' ? this : selector==='pngx-suggestions-dropdown' && this.suggest ? {} : null;}
    setSelectionRange(start,end){this.selectionStart=start;this.selectionEnd=end;}
    setRangeText(value,start,end){this.value=this.value.slice(0,start)+value+this.value.slice(end);this.selectionStart=this.selectionEnd=start+value.length;}
    focus(){}
    close(){this.open=false;}
    remove(){this.isConnected=false;}
    showModal(){
      this.open=true;
      if(this.id!=='privacy-bridge-dialog')return;
      const ui=id=>find(this,'privacy-bridge-'+id),click=id=>ui(id).listeners.get('click')();
      queueMicrotask(async()=>{
        await settle();
        if(ui('restart') && review) {await review({ui,click,settle,dialog:this});return;}
        if(!ui('send')) {views.push(ui('heading').textContent);click('cancel');return;}
        if(review){await review({ui,click,settle,dialog:this});return;}
        if(cancel){click('cancel');return;}
        assert.equal(ui('send').disabled,false);
        if(remember) {
          const text=ui('text');text.setSelectionRange(0,'Synthetic Confidential42'.length);text.listeners.get('select')();
          assert.equal(ui('remember').disabled,false);
          await click('remember');
          assert.equal(ui('send').disabled,rememberStatus!==200);
          if(remember==='only' || rememberStatus!==200) {click('cancel');return;}
        }
        click('send');await settle();
        if(this.isConnected){views.push(ui('heading').textContent);click('cancel');}
      });
    }
  }
  const host=new Element('pngx-input-select'),toggle=new Element('button');toggle.click=()=>nativeMenuOpens++;
  const find=(element,id)=>element.id===id && element.isConnected?element:element.children?.map(e=>find(e,id)).find(Boolean);
  const body=new Element('body');body.append(host);
  const document={documentElement:new Element('html'),cookie:'other=1; csrftoken='+'k'.repeat(32),listeners:new Listeners(),activeElement:new Element('button'),body,createElement:tag=>new Element(tag),createTextNode:text=>({textContent:text}),getElementById:id=>find(body,id),querySelector:selector=>selector==='main'?body:selector.startsWith('pngx-input-select')?host:selector.includes('Suggestions dropdown')?toggle:null,addEventListener(name,callback){this.listeners.set(name,callback);},removeEventListener(name,callback){this.listeners.delete(name,callback);}};
  const location={href:'http://privacy.test/documents/709/details',pathname:'/documents/709/details',origin:'http://privacy.test'};
  const original=async(input,init)=>{
    const req=new Request(input instanceof Request?input:new URL(input,location.href),init);
    calls.push({path:new URL(req.url).pathname,origin:new URL(req.url).origin,method:req.method,headers:req.headers,query:new URL(req.url).search});
    if(req.url.endsWith('/api/ui_settings/'))return Response.json({settings:{}},{headers:paperlessAi?{'X-Privacy-Paperless-AI':paperlessAi}:{}});
    const area=req.url.match(/\/privacy-bridge\/(settings|profile|rules)$/)?.[1];
    if(area) {
      if(req.method==='POST')calls.at(-1).payload=await req.json();
      const [status,value]=menu[area]?.[req.method] || [403,{privacy_stage:'privacy_administrator'}];return Response.json(value,{status});
    }
    if(req.url.endsWith('/privacy-bridge/api-key')) {
      if(req.method==='POST')calls.at(-1).payload=await req.json();
      const [status,value]=keyReplies[req.method];return Response.json(value,{status});
    }
    if(req.method==='PATCH') {
      calls.at(-1).payload=await req.json();
      if(req.headers.get('X-Privacy-Manual-After-AI')==='1')return Response.json({id:709},{status:manualStatus});
      return Response.json({id:709},{status:metadataStatus});
    }
    if(req.url.includes('/privacy_exclusion/')) {
      calls.at(-1).payload=await req.json();
      if(rememberStatus!==200)return Response.json({privacy:['Synthetic local failure']},{status:rememberStatus});
      return Response.json({review_token:'m'.repeat(43),text:'[PRIVATE] stays local',exclusion_count:1,added:true});
    }
    if(req.url.includes('/privacy_save_review/')) {
      calls.at(-1).payload=await req.json();
      if(saveStatus!==200)return Response.json({privacy:['Synthetic save failure']},{status:saveStatus});
      return Response.json({save_token:'s'.repeat(43),changes:calls.at(-1).payload.changes,preview:[]});
    }
    if(req.url.includes('/privacy_review/')) {
      if(req.method==='POST' && blocked) {const body=await req.clone().json();if('restart' in body) {calls.at(-1).payload=body;blocked=null;return Response.json({restarted:true});}}
      if(req.method==='GET' && blocked)return Response.json({privacy_stage:blocked},{status:409});
      if(req.method==='GET' && prepareError)return Response.json({privacy:['<b>raw server text</b>'],privacy_stage:prepareError[1]},{status:prepareError[0]});
      if(req.method==='GET')return Response.json({csrf_token:'c'.repeat(64),review_token:'r'.repeat(43),expires_in:600,text:remember?'Synthetic Confidential42 stays local':preparedText,can_remember_exclusions:!!remember,confirm_hints:confirmHints});
      calls.at(-1).payload=await req.json();
      if(approvalStatus!==200)return Response.json({privacy:['Synthetic controlled failure']},{status:approvalStatus});
      return Response.json({receipt:'p'.repeat(43)});
    }
    return req.headers.get('X-Privacy-Receipt')==='p'.repeat(43)?Response.json({title:'Synthetic proposal',...(novelCorrespondent?{suggested_correspondents:suggested}:{})}):Response.json({privacy:['Receipt required']},{status:428});
  };
  class XHR {
    open(method,url){this.readyState=1;this.headers=new Headers();this.method=method;this.url=url;}
    setRequestHeader(name,value){this.headers.append(name,value);}
    send(body){this.body=body;rawXhrs.push(this);this.readyState=4;const failure=this.headers.get('X-Privacy-Flow-Failure');this.status=failure?Number(failure.split(':')[1]):this.headers.has('X-Privacy-Receipt') || this.headers.has('X-Privacy-Manual-After-AI')?200:428;}
    abort(){this.readyState=0;}
    addEventListener(){}
  }
  const timers=new Set(),windowListeners=new Listeners();
  const window={fetch:original,addEventListener:(name,callback)=>windowListeners.set(name,callback),removeEventListener:(name,callback)=>windowListeners.delete(name,callback)};
  class Clock extends Date {static now(){return now;}}
  vm.runInNewContext(source,{window,document,location,AbortController,performance:{now:()=>1},URL,Headers,Request,Response,Element,HTMLElement:Element,XMLHttpRequest:XHR,MutationObserver:class{observe(){}},Date:Clock,setTimeout:callback=>{const timer=setImmediate(callback);return timer;},clearTimeout:clearImmediate,setInterval:callback=>{timers.add(callback);return callback;},clearInterval:callback=>timers.delete(callback)});
  if(trusted){const button=new Element('button');button.suggest=true;document.listeners.get('click')({target:button,isTrusted:true});}
  return {window,document,location,calls,views,XHR,rawXhrs,timers,windowListeners,settle,advance:seconds=>{now+=seconds*1000;for(const tick of [...timers])tick();},suggest:names=>{suggested=names;},nativeMenuOpens:()=>nativeMenuOpens};
}
for(const status of [403,503])test(`fetch preserves failed approval ${status} without subsequent suggestions GET`,async()=>{
  const h=harness({approvalStatus:status});const response=await h.window.fetch('/api/documents/709/ai_suggestions/');
  assert.equal(response.status,status);assert.equal((await response.json()).privacy_stage,'approve');
  assert.deepEqual(h.calls.map(c=>[c.method,c.path]),[['GET','/api/documents/709/privacy_review/'],['POST','/api/documents/709/privacy_review/']]);
});
test('cancel never sends text or requests a proposal',async()=>{
  const h=harness({cancel:true});const response=await h.window.fetch('/api/documents/709/ai_suggestions/');
  assert.equal(response.status,409);assert.equal((await response.json()).privacy_stage,'cancel');assert.equal(h.calls.length,1);assert.equal(h.calls[0].method,'GET');
});
test('successful approval attaches the receipt to the native proposal GET',async()=>{
  const h=harness();const response=await h.window.fetch('/api/documents/709/ai_suggestions/');
  assert.equal(response.status,200);assert.equal((await response.json()).title,'Synthetic proposal');
  assert.equal(h.calls.length,3);assert.equal(h.calls[2].headers.get('X-Privacy-Receipt'),'p'.repeat(43));
});
test('XHR preserves approval failure through the controlled read-only status marker',async()=>{
  const h=harness({approvalStatus:503});const xhr=new h.XHR();xhr.open('GET','/api/documents/709/ai_suggestions/');xhr.send();
  for(let i=0;i<60 && !h.rawXhrs.length;i++)await new Promise(setImmediate);
  assert.equal(h.rawXhrs.length,1);assert.equal(xhr.headers.get('X-Privacy-Flow-Failure'),'approve:503');assert.equal(xhr.status,503);assert.equal(h.calls.length,2);
});
test('automatic calls cannot approve text',async()=>{
  const h=harness({trusted:false});const response=await h.window.fetch('/api/documents/709/ai_suggestions/');
  assert.equal(response.status,428);assert.equal(h.calls.length,1);assert.equal(h.calls[0].path,'/api/documents/709/ai_suggestions/');
});
test('the page learns whether the AI built into Paperless is switched off',async()=>{
  for(const [paperlessAi,url,expected] of [['off','/api/ui_settings/','off'],['on','/api/ui_settings/','on'],[null,'/api/ui_settings/',undefined],['off','http://other.test/api/ui_settings/',undefined]]) {
    const h=harness({paperlessAi});const response=await h.window.fetch(url);
    assert.deepEqual(await response.json(),{settings:{}});assert.equal(h.document.documentElement.dataset.privacyBridgePaperlessAi,expected);
  }
});
test('foreign origins never receive privacy receipts',async()=>{
  const h=harness();await h.window.fetch('http://other.test/api/documents/709/ai_suggestions/');
  assert.equal(h.calls.length,1);assert.equal(h.calls[0].origin,'http://other.test');assert.equal(h.calls[0].headers.has('X-Privacy-Receipt'),false);
});
test('normal Save dispatches the bound PATCH without an additional dialog',async()=>{
  const h=harness();await h.window.fetch('/api/documents/709/ai_suggestions/');
  const response=await h.window.fetch('/api/documents/709/',{method:'PATCH',body:JSON.stringify({id:709,title:'Reviewed'})});
  assert.equal(response.status,200);
  assert.equal(h.calls.filter(c=>c.method==='PATCH').length,1);
  assert.equal(h.document.getElementById('privacy-bridge-save-dialog'),undefined);
  const sent=h.calls.find(c=>c.method==='PATCH');assert.equal(sent.headers.get('X-Privacy-Save'),'s'.repeat(43));
});
test('failed save preview never dispatches PATCH',async()=>{
  const h=harness({saveStatus:409});await h.window.fetch('/api/documents/709/ai_suggestions/');
  const response=await h.window.fetch('/api/documents/709/',{method:'PATCH',body:JSON.stringify({id:709,title:'Reviewed'})});
  assert.equal(response.status,409);assert.equal((await response.json()).privacy_stage,'save-prepare');
  assert.equal(h.calls.filter(c=>c.method==='PATCH').length,0);
});
test('remembering a marked value is local even when review is then cancelled',async()=>{
  const h=harness({remember:'only'});await h.window.fetch('/api/documents/709/ai_suggestions/');
  assert.deepEqual(h.calls.map(c=>c.path),['/api/documents/709/privacy_review/','/api/documents/709/privacy_exclusion/']);
  assert.equal(h.calls[1].payload.value,'Synthetic Confidential42');
  assert.equal(h.calls.some(c=>c.method==='POST' && c.path.endsWith('/privacy_review/')),false);
});
test('remembering replaces the token and sending still requires an explicit click',async()=>{
  const h=harness({remember:'send'});await h.window.fetch('/api/documents/709/ai_suggestions/');
  const approval=h.calls.find(c=>c.method==='POST' && c.path.endsWith('/privacy_review/'));
  assert.equal(approval.payload.review_token,'m'.repeat(43));assert.equal(approval.payload.text,'[PRIVATE] stays local');
});
test('failed or uncertain local rule write never triggers cloud approval',async()=>{
  const h=harness({remember:'send',rememberStatus:503});await h.window.fetch('/api/documents/709/ai_suggestions/');
  assert.equal(h.calls.length,2);assert.equal(h.calls.at(-1).path,'/api/documents/709/privacy_exclusion/');
});
test('new correspondent is shown as text without an extra suggestions button',async()=>{
  const h=harness({novelCorrespondent:true});await h.window.fetch('/api/documents/709/ai_suggestions/');
  const hint=h.document.getElementById('privacy-bridge-correspondent');assert.ok(hint);
  assert.equal(hint.children[0].textContent,'Vorgeschlagener Korrespondent: Synthetic & Sons');
  assert.equal(hint.children.some(e=>e.tag==='button'),false);
  assert.equal(h.nativeMenuOpens(),0);
});

test('mixed fetch save keeps manual OCR out of AI preparation and preserves selected version',async()=>{
  const h=harness();await h.window.fetch('/api/documents/709/ai_suggestions/');
  const changes={id:709,title:'Reviewed',content:'SYNTHETIC MANUAL OCR',storage_path:4,custom_fields:[{field:2,value:'Synthetic'}],remove_inbox_tags:true};
  const response=await h.window.fetch('/api/documents/709/?version=703',{method:'PATCH',body:JSON.stringify(changes)});
  assert.equal(response.status,200);
  const preparation=h.calls.find(c=>c.path.endsWith('/privacy_save_review/'));
  assert.deepEqual(preparation.payload.changes,{id:709,title:'Reviewed',remove_inbox_tags:true});
  const writes=h.calls.filter(c=>c.method==='PATCH');assert.equal(writes.length,2);
  assert.deepEqual(writes[0].payload,{id:709,title:'Reviewed',remove_inbox_tags:true});
  assert.equal(writes[0].headers.get('X-Privacy-Save'),'s'.repeat(43));
  assert.deepEqual(writes[1].payload,{id:709,content:'SYNTHETIC MANUAL OCR',storage_path:4,custom_fields:[{field:2,value:'Synthetic'}],remove_inbox_tags:false});
  assert.equal(writes[1].headers.has('X-Privacy-Receipt'),false);assert.equal(writes[1].headers.has('X-Privacy-Save'),false);
  assert.equal(writes[1].headers.get('X-Privacy-Manual-After-AI'),'1');assert.equal(writes[1].query,'?version=703');
  assert.equal(h.calls.filter(c=>c.method==='POST' && c.path.endsWith('/privacy_review/')).length,1);
});
test('failed AI write never starts the additional manual fetch write',async()=>{
  const h=harness({metadataStatus:409});await h.window.fetch('/api/documents/709/ai_suggestions/');
  const response=await h.window.fetch('/api/documents/709/',{method:'PATCH',body:JSON.stringify({id:709,title:'Reviewed',content:'Synthetic manual text'})});
  assert.equal(response.status,409);assert.equal(h.calls.filter(c=>c.method==='PATCH').length,1);
});
test('manual validation failure never repeats the already completed AI write',async()=>{
  const h=harness({manualStatus:400});await h.window.fetch('/api/documents/709/ai_suggestions/');
  const changes={id:709,title:'Reviewed',content:'Synthetic manual text'};
  assert.equal((await h.window.fetch('/api/documents/709/',{method:'PATCH',body:JSON.stringify(changes)})).status,400);
  const firstPreviews=h.calls.filter(c=>c.path.endsWith('/privacy_save_review/')).length;
  await h.window.fetch('/api/documents/709/',{method:'PATCH',body:JSON.stringify(changes)});
  assert.equal(h.calls.filter(c=>c.path.endsWith('/privacy_save_review/')).length,firstPreviews);
});
test('mixed XHR writes AI metadata through fetch, then sends only manual fields without receipt',async()=>{
  const h=harness();await h.window.fetch('/api/documents/709/ai_suggestions/');
  const xhr=new h.XHR();xhr.open('PATCH','/api/documents/709/?version=703');xhr.setRequestHeader('X-CSRFToken','c'.repeat(64));xhr.send(JSON.stringify({id:709,title:'Reviewed',content:'Synthetic manual text'}));
  for(let i=0;i<30 && !h.rawXhrs.length;i++)await new Promise(resolve=>setImmediate(resolve));
  assert.equal(h.rawXhrs.length,1);assert.equal(xhr.headers.has('X-Privacy-Receipt'),false);
  assert.equal(xhr.headers.get('X-Privacy-Manual-After-AI'),'1');assert.equal(xhr.headers.get('X-CSRFToken'),'c'.repeat(64));
  assert.deepEqual(JSON.parse(xhr.body),{id:709,content:'Synthetic manual text',remove_inbox_tags:false});
  assert.equal(h.calls.filter(c=>c.method==='PATCH').length,1);
});
test('aborted mixed XHR never dispatches the subsequent manual write',async()=>{
  const h=harness();await h.window.fetch('/api/documents/709/ai_suggestions/');
  const xhr=new h.XHR();xhr.open('PATCH','/api/documents/709/');xhr.send(JSON.stringify({id:709,title:'Reviewed',content:'Synthetic manual text'}));xhr.abort();
  for(let i=0;i<20;i++)await new Promise(resolve=>setImmediate(resolve));
  assert.equal(h.rawXhrs.length,0);
});

const suggest=h=>h.window.fetch('/api/documents/709/ai_suggestions/');
const approvals=h=>h.calls.filter(c=>c.method==='POST' && c.path.endsWith('/privacy_review/'));
test('failed approval is shown in the dialog without a second attempt',async()=>{
  const h=harness({approvalStatus:503});await suggest(h);
  assert.deepEqual(h.views,['Ausgang nicht bestätigt']);assert.equal(approvals(h).length,1);
});
test('known local causes are explained and raw server text is never shown',async()=>{
  const known=harness({prepareError:[423,'first_page']});const message=(await (await suggest(known)).json()).privacy[0];
  assert.match(message,/durchsuchbare PDF-Fassung/);assert.deepEqual(known.views,['Textprüfung nicht verfügbar']);
  for(const code of ['constructor','<b>raw</b>']) {
    const h=harness({prepareError:[423,code]});const text=(await (await suggest(h)).json()).privacy[0];
    assert.equal(text,'Die lokale Textprüfung ist nicht verfügbar (HTTP 423). Es wurde keine neue KI-Anfrage gestartet.');
  }
});
test('masking replaces every whole-word spot locally and keeps the text sendable',async()=>{
  const h=harness({preparedText:'Mueller und Muellerhaus, MUELLER [PRIVATE]',review:async({ui,click})=>{
    const text=ui('text');text.setSelectionRange(1,4);text.listeners.get('select')();
    click('mask');assert.equal(text.value,'[PRIVATE] und Muellerhaus, [PRIVATE] [PRIVATE]');
    assert.equal(ui('send').disabled,false);click('send');
  }});
  await suggest(h);assert.equal(approvals(h)[0].payload.text,'[PRIVATE] und Muellerhaus, [PRIVATE] [PRIVATE]');
});
test('special characters in a selection are treated literally',async()=>{
  const h=harness({preparedText:'Muster-GmbH (A/B) + Co. | Muster-GmbH (A/B)',review:async({ui,click})=>{
    const text=ui('text');text.setSelectionRange(0,17);text.listeners.get('select')();click('mask');
    assert.equal(text.value,'[PRIVATE] + Co. | [PRIVATE]');click('cancel');
  }});
  await suggest(h);assert.equal(approvals(h).length,0);
});
test('added or altered words block sending before the one-time token is used',async()=>{
  const h=harness({preparedText:'Rechnung Mueller 12,50',review:async({ui,click})=>{
    const text=ui('text');
    for(const value of ['Rechnung Mueller 12,50 extra','Rechnung Muell 12,50','Mueller Rechnung','   ']) {
      text.value=value;text.listeners.get('input')();assert.equal(ui('send').disabled,true,value);click('send');
    }
    text.value='Rechnung [PRIVATE] 12,50';text.listeners.get('input')();assert.equal(ui('send').disabled,false);click('cancel');
  }});
  await suggest(h);assert.equal(approvals(h).length,0);
});
test('hints lead through possible personal data',async()=>{
  const h=harness({preparedText:'Herr Max Beispiel\n12345 Musterstadt\nDatum 2026-01-02',review:async({ui,click})=>{
    click('next');assert.equal(ui('mask').disabled,false);
    click('mask');click('mask');
    assert.equal(ui('text').value,'[PRIVATE]\n[PRIVATE]\nDatum 2026-01-02');assert.equal(ui('next').disabled,true);click('cancel');
  }});
  await suggest(h);
});
test('the legend explains every colour used in the editor',async()=>{
  const h=harness({preparedText:'Herr Max Beispiel [PRIVATE]',review:async({ui,click})=>{
    const entries=ui('legend').children.map(li=>[li.children[0].textContent,li.children[0].className,li.children[1]]);
    assert.deepEqual(entries.map(e=>e[0]),['Grün','Gelb']);
    const explained=new Set(entries.flatMap(e=>e[1].split(' ')));
    click('next');
    const editor=ui('text');assert.match(editor['aria-describedby'],/privacy-bridge-legend/);
    for(const name of ['masked','hint'])assert.ok(explained.has('privacy-bridge-'+name));
    click('cancel');
  }});
  await suggest(h);assert.equal(approvals(h).length,0);
});
test('the bar offers only the actions that fit the moment',async()=>{
  const h=harness({remember:'only',review:async({ui,click})=>{
    const text=ui('text'),shown=()=>['mask','remember','next','mask-hints','reset'].filter(id=>!ui(id).hidden);
    const set=value=>{text.value=value;text.setSelectionRange(0,0);text.listeners.get('input')();};
    assert.deepEqual(shown(),[]);assert.match(ui('help').textContent,/^Keine gelben Stellen/);
    text.setSelectionRange(0,9);text.listeners.get('select')();
    assert.deepEqual(shown(),['mask','remember']);assert.equal(ui('help').textContent,'Markiert: „Synthetic“');
    set('Synthetic');assert.deepEqual(shown(),['reset']);click('cancel');
  }});
  await suggest(h);
  const hints=harness({preparedText:'Herr Max Beispiel\n12345 Musterstadt',review:async({ui,click})=>{
    const shown=()=>['mask','next','mask-hints','reset'].filter(id=>!ui(id).hidden);
    assert.deepEqual(shown(),['next','mask-hints']);assert.match(ui('help').textContent,/^2 gelbe Stellen/);
    click('next');assert.deepEqual(shown(),['mask','next']);assert.equal(ui('next').textContent,'Überspringen');
    assert.equal(ui('help').textContent,'Stelle 1 von 2: „Herr Max Beispiel“');
    click('next');assert.equal(ui('help').textContent,'Stelle 2 von 2: „12345 Musterstadt“');
    click('mask');assert.deepEqual(shown(),['mask','reset']);
    click('mask');assert.deepEqual(shown(),['reset']);assert.match(ui('help').textContent,/^Keine gelben Stellen/);click('cancel');
  }});
  await suggest(hints);assert.equal(approvals(hints).length,0);
});
test('all hints can be masked at once and are never sent by that click',async()=>{
  const h=harness({preparedText:'Rechnung\nHerr Max Beispiel, 12345 Musterstadt\nFrau Eva Muster-Test\nBetrag 12,50',review:async({ui,click})=>{
    assert.equal(ui('mask-hints').disabled,false);click('mask-hints');
    assert.equal(ui('text').value,'Rechnung\n[PRIVATE], [PRIVATE]\n[PRIVATE]\nBetrag 12,50');
    assert.equal(ui('mask-hints').disabled,true);assert.equal(ui('send').disabled,false);
    assert.match(ui('status').textContent,/^3 Stellen maskiert/);
    click('reset');assert.match(ui('text').value,/Max Beispiel/);assert.equal(ui('mask-hints').disabled,false);click('cancel');
  }});
  await suggest(h);assert.equal(approvals(h).length,0);
});
test('an expired review cannot be sent and renewal keeps local edits',async()=>{
  const h=harness({preparedText:'Rechnung Mueller',review:async({ui,click})=>{
    const text=ui('text');text.value='Rechnung';text.listeners.get('input')();
    h.advance(600);assert.equal(ui('send').disabled,true);click('send');assert.equal(approvals(h).length,0);
    await click('renew');assert.equal(text.value,'Rechnung');assert.equal(ui('send').disabled,false);click('send');
  }});
  assert.equal((await suggest(h)).status,200);assert.equal(approvals(h).length,1);assert.equal(approvals(h)[0].payload.text,'Rechnung');
  assert.equal(h.timers.size,0);
});
test('Escape protects edits once and never sends',async()=>{
  const h=harness({preparedText:'Rechnung Mueller',review:async({ui,dialog})=>{
    const text=ui('text'),escape=()=>dialog.listeners.get('cancel')({preventDefault(){}});
    text.value='Rechnung';text.listeners.get('input')();
    escape();assert.equal(dialog.isConnected,true);escape();assert.equal(dialog.isConnected,false);
  }});
  assert.equal((await (await suggest(h)).json()).privacy_stage,'cancel');assert.equal(approvals(h).length,0);
});
test('leaving the document closes the review without sending',async()=>{
  const h=harness({review:async({dialog})=>{
    h.location.pathname='/documents/710/details';h.windowListeners.get('popstate')();assert.equal(dialog.isConnected,false);
  }});
  assert.equal((await suggest(h)).status,409);assert.equal(approvals(h).length,0);assert.equal(h.windowListeners.all.get('popstate').size,1); // Only the settings page keeps listening.
});
test('double send and a repeated request share one approval',async()=>{
  const h=harness({review:async({click})=>{click('send');click('send');}});
  const replies=await Promise.all([suggest(h),suggest(h)]);
  assert.deepEqual(replies.map(r=>r.status),[200,200]);assert.equal(approvals(h).length,1);
});
test('hiding the dialog while sending keeps the running approval',async()=>{
  const h=harness({review:async({click,dialog})=>{click('send');click('cancel');assert.equal(dialog.isConnected,false);}});
  assert.equal((await suggest(h)).status,200);assert.equal(approvals(h).length,1);
});
test('a new proposal for the same document refreshes the correspondent hint',async()=>{
  const h=harness({novelCorrespondent:true});await suggest(h);h.suggest(['Neue Firma']);await suggest(h);
  assert.equal(h.document.getElementById('privacy-bridge-correspondent').children[0].textContent,'Vorgeschlagener Korrespondent: Neue Firma');
});

const prompt={default:'Titel: knapp.',fixed:'Fixed rules.',max:4000};
const general={result:'ok',value:{daily_limit:50,confirm_hints:true,inbox_tag:null,model:'claude-haiku-5-5',instructions:null},models:[{id:'claude-haiku-5-5',name:'Claude Haiku 5.5'},{id:'claude-opus-5-6',name:'Claude Opus 5.6'}],prompt,tags:[{id:7,name:'Eingang'}],status:{cloud:true,write:true,key:true,profile:true,calls:3,people:1,rules:1},csrf_token:'c'.repeat(32)};
const nasKey=[200,{result:'ok',source:'nas',ending:'abcd',csrf_token:'c'.repeat(32)}];
async function settingsPage({menu={},keyReplies={GET:nasKey},hash='#privacy-bridge'}={}) {
  const h=harness({menu:{settings:{GET:[200,general]},...menu},keyReplies});h.location.pathname='/config';h.location.hash=hash;
  h.document.listeners.get('DOMContentLoaded')();await h.settle();
  const ui=id=>h.document.getElementById('privacy-bridge-'+id),click=async id=>{ui(id).listeners.get('click')();await h.settle();};
  return {...h,ui,click,change:id=>ui(id+'-form').children[0].listeners.get('input')(),
    save:async id=>{await ui(id+'-form').onsubmit({preventDefault(){}});await h.settle();},posts:()=>h.calls.filter(c=>c.method!=='GET')};
}
test('the settings are a page with one line per topic and load private values only on demand',async()=>{
  const p=await settingsPage();assert.equal(p.ui('page').tag,'section');assert.equal(p.document.documentElement.dataset.privacyBridgePage,'open');
  assert.match(p.ui('overall').textContent,/Alles eingerichtet/);assert.match(p.ui('key-summary').textContent,/Hinterlegt, endet auf …abcd/);
  assert.match(p.ui('people-summary').textContent,/1 Person, vollständig/);assert.match(p.ui('sending-summary').textContent,/3 von 50/);
  assert.deepEqual(p.calls.map(c=>c.path).sort(),['/privacy-bridge/api-key','/privacy-bridge/settings']);
  p.location.hash='';p.windowListeners.get('hashchange')();assert.equal(p.ui('page'),undefined);assert.equal(p.document.documentElement.dataset.privacyBridgePage,undefined);
});
test('the page names what is still missing',async()=>{
  const p=await settingsPage({menu:{settings:{GET:[200,{...general,status:{...general.status,profile:false}}]}},keyReplies:{GET:[200,{...nasKey[1],source:null,ending:''}]}});
  assert.equal(p.ui('overall').textContent,'Noch zu tun: Schlüssel hinterlegen und Personen vollständig prüfen.');assert.equal(p.ui('key-summary').textContent,'Noch nicht hinterlegt');
});
test('nothing is added to the page elsewhere',async()=>{
  const p=await settingsPage({hash:''});assert.equal(p.ui('page'),undefined);assert.equal(p.calls.length,0);
});
test('administrators can store a key and the form closes',async()=>{
  const p=await settingsPage({keyReplies:{GET:nasKey,POST:[200,{result:'valid',source:'paperless',ending:'wxyz'}]}});
  await p.click('key-edit');assert.equal(p.ui('key-save').disabled,true);
  p.ui('key-input').value=' sk-ant-synthetic ';p.change('key');await p.save('key');
  const [post]=p.posts();assert.deepEqual(post.payload,{key:'sk-ant-synthetic'});assert.equal(post.headers.get('X-CSRFToken'),'c'.repeat(32));
  assert.equal(p.ui('key-input'),undefined);assert.equal(p.ui('key-form').hidden,true);assert.match(p.ui('key-status').textContent,/Geprüft und gespeichert/);
});
test('a refused key keeps the input and explains the cause without server text',async()=>{
  const p=await settingsPage({keyReplies:{GET:nasKey,POST:[409,{privacy:['raw server text'],privacy_stage:'api_key_workspace'}]}});
  await p.click('key-edit');p.ui('key-input').value='sk-ant-synthetic';p.change('key');await p.save('key');
  assert.match(p.ui('key-status').textContent,/genau einen Arbeitsbereich.*nichts geändert/);assert.equal(p.ui('key-input').value,'sk-ant-synthetic');
});
test('removing a key needs a second click and is only offered for a key stored here',async()=>{
  const p=await settingsPage({keyReplies:{GET:[200,{...nasKey[1],source:'paperless'}],DELETE:nasKey}});
  await p.click('key-edit');await p.click('key-remove');assert.equal(p.posts().length,0);await p.click('key-remove');assert.deepEqual(p.posts().map(c=>c.method),['DELETE']);
  const nas=await settingsPage();await nas.click('key-edit');assert.equal(nas.ui('key-remove'),undefined);
});
test('sending values are checked and leave the inbox tag untouched',async()=>{
  const value={...general.value,inbox_tag:7};
  const p=await settingsPage({menu:{settings:{GET:[200,{...general,value}],POST:[200,general]}}});assert.match(p.ui('inbox-summary').textContent,/„Eingang“/);
  await p.click('sending-edit');p.ui('daily-limit').value='0';p.change('sending');await p.save('sending');
  assert.match(p.ui('sending-status').textContent,/1 bis 1000/);assert.equal(p.posts().length,0);
  p.ui('daily-limit').value='20';p.ui('confirm-hints').checked=false;await p.save('sending');
  assert.deepEqual(p.posts()[0].payload,{value:{...value,daily_limit:20,confirm_hints:false}});
  await p.click('inbox-edit');p.ui('inbox-tag').value='';p.change('inbox');await p.save('inbox');
  assert.deepEqual(p.posts()[1].payload,{value:{...value,inbox_tag:null}});
});
test('model and prompt are chosen together and the default prompt stays the default',async()=>{
  const p=await settingsPage({menu:{settings:{GET:[200,general],POST:[200,general]}}});assert.equal(p.ui('model-summary').textContent,'Claude Haiku 5.5, Standard-Prompt');
  await p.click('model-edit');assert.equal(p.ui('prompt').value,'Titel: knapp.');assert.match(p.ui('model-help').textContent,/Reicht/);
  p.ui('model').value='claude-opus-5-6';p.ui('model').listeners.get('change')();assert.match(p.ui('model-help').textContent,/40-mal.*30 Tage/);
  p.change('model');await p.save('model');assert.deepEqual(p.posts()[0].payload,{value:{...general.value,model:'claude-opus-5-6'}});
  await p.click('model-edit');p.ui('prompt').value='  ';p.change('model');await p.save('model');assert.match(p.ui('model-status').textContent,/nicht leer/);
  p.ui('prompt').value=' Titel auf Englisch.\r\nKurz. ';await p.save('model');assert.equal(p.posts()[1].payload.value.instructions,'Titel auf Englisch.\nKurz.');
  await p.click('model-edit');p.ui('prompt').value='x';await p.click('prompt-default');await p.save('model');assert.equal(p.posts()[2].payload.value.instructions,null);
});
test('a refused prompt or model is explained and kept for correction',async()=>{
  for(const [status,code,expected] of [[400,'instructions_private',/private Angaben/],[409,'model_unavailable',/keinen Zugriff/]]){
    const p=await settingsPage({menu:{settings:{GET:[200,general],POST:[status,{privacy:['raw server text'],privacy_stage:code}]}}});
    await p.click('model-edit');p.ui('prompt').value='Mein Text';p.change('model');await p.save('model');
    assert.match(p.ui('model-status').textContent,expected);assert.equal(p.ui('prompt').value,'Mein Text');
  }
  const p=await settingsPage({menu:{settings:{GET:[200,general],POST:[400,{privacy:['raw server text'],privacy_stage:'instructions_private',spots:['Ute','not typed here']}]}}});
  await p.click('model-edit');p.ui('prompt').value='Gilt für Ute.';p.change('model');await p.save('model');
  assert.match(p.ui('model-status').textContent,/„Ute“\. Bitte ändern/);assert.doesNotMatch(p.ui('model-status').textContent,/not typed/);
});
test('cancelling discards the edit without a request',async()=>{
  const p=await settingsPage();await p.click('sending-edit');p.ui('daily-limit').value='20';p.change('sending');await p.click('sending-cancel');
  assert.equal(p.ui('sending-form').hidden,true);assert.equal(p.ui('sending-edit').hidden,false);assert.equal(p.posts().length,0);
});
const peopleReply={result:'ok',categories:{names:'Namen',tax_id:'Steuer-ID'},revision:'one',complete:true,csrf_token:'c'.repeat(32)};
test('people can be added and one confirmation covers every field',async()=>{
  const people=[{id:'person-1',groups:{names:['Ute Beispiel'],tax_id:[]},legacy_values:[],reviewed_categories:['names','tax_id']}];
  const p=await settingsPage({menu:{profile:{GET:[200,{...peopleReply,people}],POST:[200,{...peopleReply,people,complete:false}]}}});
  await p.click('people-edit');assert.equal(p.ui('person-1-names').value,'Ute Beispiel');assert.equal(p.ui('person-1-reviewed').checked,true);assert.equal(p.ui('person-1-remove').hidden,true);
  await p.click('add-person');assert.equal(p.ui('person-1-remove').hidden,false);assert.equal(p.ui('person-2-reviewed').checked,false);
  p.ui('person-2-names').value=' Max Beispiel \n\nM. Beispiel';await p.save('people');
  assert.deepEqual(p.posts()[0].payload,{revision:'one',people:[people[0],{id:'person-2',groups:{names:['Max Beispiel','M. Beispiel'],tax_id:[]},legacy_values:[],reviewed_categories:[]}]});
  assert.match(p.ui('people-status').textContent,/fehlen noch/);
});
test('a partly reviewed person keeps its marks until everything is confirmed',async()=>{
  const people=[{id:'person-1',groups:{names:['Ute Beispiel'],tax_id:[]},legacy_values:['Alt 1'],reviewed_categories:['names']}];
  const p=await settingsPage({menu:{profile:{GET:[200,{...peopleReply,people}],POST:[200,{...peopleReply,people}]}}});
  await p.click('people-edit');assert.equal(p.ui('person-1-reviewed').checked,false);assert.equal(p.ui('person-1-more').value,'Alt 1');
  p.change('people');await p.save('people');assert.deepEqual(p.posts()[0].payload.people,people);
  await p.click('people-edit');const box=p.ui('person-1-reviewed');box.checked=true;p.change('people');await p.save('people');
  assert.deepEqual(p.posts()[1].payload.people[0].reviewed_categories,['names','tax_id']);
});
test('rules changed elsewhere are not overwritten',async()=>{
  const p=await settingsPage({menu:{rules:{GET:[200,{result:'ok',values:['Alt 1'],revision:'one',csrf_token:'c'.repeat(32)}],POST:[409,{privacy:['raw server text'],privacy_stage:'settings_changed'}]}}});
  await p.click('rules-edit');p.ui('rules').value='Alt 1\nNeu 2';p.change('rules');await p.save('rules');
  assert.deepEqual(p.posts()[0].payload,{values:['Alt 1','Neu 2'],revision:'one'});assert.match(p.ui('rules-status').textContent,/an anderer Stelle geändert/);assert.equal(p.ui('rules').value,'Alt 1\nNeu 2');
});
test('other users see an explanation instead of settings',async()=>{
  const p=await settingsPage({menu:{settings:{}}});assert.match(p.ui('overall').textContent,/nur Paperless-Administratoren/);assert.equal(p.ui('key-summary').textContent,'');
});
test('leaving with open edits asks first',async()=>{
  const p=await settingsPage();await p.click('sending-edit');p.change('sending');
  const answers=[false,true];let asked=0;p.window.confirm=()=>{asked++;return answers.shift();};
  const link=p.document.createElement('a');link.closest=selector=>selector==='a[href]'?link:null;
  const go=()=>{let stopped=false;p.document.listeners.get('click')({target:link,preventDefault(){stopped=true;},stopImmediatePropagation(){}});return stopped;};
  assert.equal(go(),true);assert.equal(go(),false);assert.equal(go(),false);assert.equal(asked,2);
});

for(const blocked of ['save_uncertain','cloud_uncertain','review_outdated','already_completed'])test(`${blocked} restarts only after a click and still needs text approval`,async()=>{
  const h=harness({blocked,review:async({ui,click,settle})=>{
    assert.equal(h.calls.length,1);assert.equal(ui('send'),undefined);
    click('restart');click('restart');await settle();
    const restart=h.calls.filter(c=>c.method==='POST');assert.equal(restart.length,1);assert.deepEqual(restart[0].payload,{restart:blocked});
    assert.equal(restart[0].headers.get('X-CSRFToken'),'k'.repeat(32));assert.equal(ui('restart'),undefined);click('send');
  }});
  assert.equal((await suggest(h)).status,200);assert.equal(approvals(h).length,2);
});
test('cancelling the restart question changes nothing',async()=>{
  const h=harness({blocked:'save_uncertain',review:async({click})=>{click('cancel');}});
  assert.equal((await (await suggest(h)).json()).privacy_stage,'cancel');assert.equal(h.calls.length,1);
});
test('a running step is explained without a restart offer',async()=>{
  const h=harness({blocked:'still_running'});
  assert.match((await (await suggest(h)).json()).privacy[0],/läuft noch ein Vorgang/);assert.equal(h.calls.length,1);
});

test('open hints need a second deliberate click before sending',async()=>{
  const h=harness({confirmHints:true,preparedText:'Frau Ute Beispiel, Rechnung',review:async({ui,click,settle})=>{
    click('send');await settle();assert.equal(approvals(h).length,0);
    assert.match(ui('status').textContent,/noch lesbar/);assert.equal(ui('send').textContent,'Trotzdem senden');
    ui('send').listeners.get('click')({detail:2});await settle();assert.equal(approvals(h).length,0);
    click('mask-hints');assert.equal(ui('send').textContent,'Geprüften Text senden');click('reset');
    click('send');await settle();assert.equal(approvals(h).length,0);click('send');
  }});
  assert.equal((await suggest(h)).status,200);assert.equal(approvals(h).length,1);
});
test('a text without hints is sent with one click',async()=>{
  const h=harness({confirmHints:true});assert.equal((await suggest(h)).status,200);assert.equal(approvals(h).length,1);
});
test('a reached limit is not presented as an uncertain request',async()=>{
  const h=harness({prepareError:[429,'daily_limit']});
  assert.match((await (await suggest(h)).json()).privacy[0],/keine neue KI-Anfrage gestartet.*Höchstzahl/);
});
