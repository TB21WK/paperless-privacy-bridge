import assert from 'node:assert/strict';
import test from 'node:test';
import {locate} from '../native/original.mjs';

const states=(page,text)=>{const words=page.split(' ');return Object.fromEntries(locate(words,text).words.map((w,i)=>[i+':'+words[i],w.state]));};
test('open words point to their exact place in the reviewed text',()=>{
  const text='Sehr geehrte [PRIVATE],\nRechnung 12,50',{words,missing}=locate(['Sehr','geehrte','Frau','Beispiel,','Rechnung','12,50'],text);
  assert.equal(missing,0);assert.deepEqual(words.map(w=>w.state),['open','open','masked','masked','open','open']);
  assert.deepEqual(words.filter(w=>w.state==='open').map(w=>text.slice(w.start,w.end)),['Sehr','geehrte','Rechnung','12,50']);
});
test('different spaces, hyphens, ligatures and accents do not break the assignment',()=>{
  const text='offiziell Größe Strom-\nverbrauch',{words,missing}=locate(['o\uFB03ziell','Gro\u0308ße','Stromver\u00ADbrauch'],text);
  assert.equal(missing,0);assert.ok(words.every(w=>w.state==='open'));assert.equal(text.slice(words[2].start,words[2].end),'Strom-\nverbrauch');
});
test('a repeated word is never called masked while it could be the one that is sent',()=>{
  assert.deepEqual(states('Beispiel und Beispiel','[PRIVATE] Beispiel'),{'0:Beispiel':'unsure','1:und':'unsure','2:Beispiel':'unsure'});
  assert.deepEqual(states('Beispiel und Beispiel','[PRIVATE] und Beispiel'),{'0:Beispiel':'masked','1:und':'open','2:Beispiel':'open'});
});
test('text without a place on the page is counted and its words are not called masked',()=>{
  const {words,missing}=locate(['Anna','Berg','Rechnung'],'Rechnung Berg');
  assert.equal(missing,1);assert.deepEqual(words.map(w=>w.state),['masked','unsure','open']);
});
test('manually deleted words count as masked, punctuation has no state',()=>{
  assert.deepEqual(states('Rechnung Mueller - 12,50 EUR','Rechnung 12,50 EUR'),{'0:Rechnung':'open','1:Mueller':'masked','2:-':'none','3:12,50':'open','4:EUR':'open'});
});
test('no word is called masked if any reading of the text could contain it',()=>{
  // Every way to mask words of short pages, compared with what is really left.
  const pages=['a b a c a b','aa a aaa b a','x y x y x','ab a b ab ba a'];
  for(const page of pages) {
    const words=page.split(' ');
    for(let mask=0;mask<1<<words.length;mask++) {
      const text=words.map((w,i)=>mask>>i&1?'[PRIVATE]':w).join(' '),{words:found,missing}=locate(words,text);
      found.forEach((w,i)=>{if(w.state==='open')assert.equal(text.slice(w.start,w.end),words[i]);});
      assert.equal(missing,0);
      found.forEach((w,i)=>{if(!(mask>>i&1))assert.notEqual(w.state,'masked',`${page} ${mask.toString(2)} ${i}`);});
    }
  }
});
