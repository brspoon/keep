const {test}=require('node:test');
const assert=require('node:assert/strict');
const vm=require('node:vm');
const fs=require('node:fs');

function fixture(fetcher=async()=>({ok:true,json:async()=>({status:'deleted',title:'Movie'})}), {searchValue='',libraryUnavailable=false}={}) {
  const element=()=>({listeners:{},dataset:{},hidden:false,disabled:false,textContent:'',classList:{toggle(){},add(){},remove(){}},
    addEventListener(name,fn){this.listeners[name]=fn;},focus(options){this.focusOptions=options;this.focused=true;},setAttribute(){},querySelector(){return null;}});
  const search=element(),clear=element(),status=element(),empty=element(),browseEmpty=element(),view=element(),nav=element(),link=element(),confirm=element(),cancel=element(),close=element(),error=element();search.value=searchValue;error.hidden=true;
  view.dataset.libraryUnavailable=String(libraryUnavailable);
  link.getAttribute=()=> '#library-1';
  const heading=element(),library=element();
  const grid=element();grid.replaceWith=replacement=>grid.replacement=replacement;
  const card=element(); card.dataset={title:'Movie',year:'2026'};card.removed=false;card.remove=()=>card.removed=true;
  const count=element();count.textContent='1';
  const section=element();section.id='library-1';section.querySelector=s=>s==='.count'?count:null;section.querySelectorAll=s=>s==='.card'?(card.removed?[]:[card]):[];
  const opener=element();opener.dataset={service:'radarr',itemId:'22',libraryKey:'radarr:4',libraryName:'Movies',title:'Movie'};
  opener.closest=s=>s==='.card'?card:s==='section'?section:null;
  card.closest=s=>s==='.grid'?grid:null;
  card.querySelector=()=>null;
  const dialog=Object.assign(element(),{open:false,dataset:{csrf:'csrf'},showModal(){this.open=true;},close(){this.open=false;this.listeners.close?.();}});
  dialog.querySelector=s=>({'.confirm-delete':confirm,'.delete-cancel':cancel,'.welcome-close':close,'.welcome-error':error,
    'h2':heading,'[data-delete-library]':library}[s]);
  const document={
    getElementById:id=>({'media-search':search,'search-clear':clear,'search-status':status,'search-empty':empty,'browse-empty':browseEmpty,'delete-media-dialog':dialog}[id]),
    querySelector:s=>s==='.section-nav'?nav:s==='.media-view'?view:null,
    querySelectorAll:s=>s==='.delete-media-button'?[opener]:s==='.media-view section'?[section]:s==='.section-nav a'?[link]:[],
    createElement:()=>element()
  };
  let calls=0,payload=null,toast='';
  const window={listeners:{},addEventListener(name,fn){this.listeners[name]=fn;},showToast:message=>toast=message};
  vm.runInNewContext(fs.readFileSync('static/keep-time.js','utf8')+fs.readFileSync('static/keep-library.js','utf8'),{document,window,
    fetch:async(url,options)=>{calls++;payload=JSON.parse(options.body);return fetcher(url,options);},
    setTimeout:()=>1,clearTimeout(){}});
  return {search,clear,status,empty,browseEmpty,view,window,nav,link,section,confirm,cancel,close,error,opener,card,count,grid,dialog,heading,library,
    calls:()=>calls,payload:()=>payload,toast:()=>toast};
}

test('delete requires the explicit second confirmation and sends service IDs only',async()=>{
  const f=fixture();f.opener.listeners.click();
  assert.equal(f.dialog.open,true);assert.equal(f.heading.textContent,'Delete Movie?');
  assert.equal(f.library.textContent,'Movies');
  await f.confirm.listeners.click();assert.equal(f.calls(),0);assert.equal(f.confirm.textContent,'Delete forever?');
  await f.confirm.listeners.click();assert.equal(f.calls(),1);
  assert.deepEqual(f.payload(),{service:'radarr',itemId:22,libraryKey:'radarr:4'});
  assert.equal(Object.hasOwn(f.payload(),'path'),false);assert.equal(f.card.removed,true);assert.equal(f.count.textContent,0);
  assert.equal(f.toast(),'Movie deleted');assert.equal(f.dialog.open,false);
  assert.equal(f.section.hidden,true);assert.equal(f.link.hidden,true);assert.equal(f.nav.hidden,true);
  assert.equal(f.browseEmpty.hidden,false);assert.equal(f.empty.hidden,true);
});

test('search hides collection buttons and restores them when cleared',()=>{
  const f=fixture();f.search.value='no match';f.search.listeners.input();
  assert.equal(f.section.hidden,true);assert.equal(f.link.hidden,true);assert.equal(f.nav.hidden,true);
  assert.equal(f.empty.hidden,false);assert.equal(f.browseEmpty.hidden,true);
  f.clear.listeners.click();
  assert.equal(f.section.hidden,false);assert.equal(f.link.hidden,false);assert.equal(f.nav.hidden,false);
  assert.equal(f.empty.hidden,true);assert.equal(f.browseEmpty.hidden,true);
  assert.equal(f.search.focused,true);assert.equal(f.search.focusOptions.preventScroll,true);
});

test('restored library searches filter on startup and page restoration',()=>{
  const f=fixture(undefined,{searchValue:'no match'});
  assert.equal(f.section.hidden,true);assert.equal(f.link.hidden,true);assert.equal(f.clear.hidden,false);
  assert.equal(f.status.textContent,'0 titles found');assert.equal(f.empty.hidden,false);
  f.search.value='2026';f.window.listeners.pageshow();
  assert.equal(f.section.hidden,false);assert.equal(f.link.hidden,false);assert.equal(f.nav.hidden,false);
  assert.equal(f.status.textContent,'1 title found');assert.equal(f.empty.hidden,true);
  f.search.value='';f.window.listeners.pageshow();
  assert.equal(f.clear.hidden,true);assert.equal(f.status.textContent,'');
});

test('whitespace stays clearable without filtering library titles',()=>{
  const f=fixture();f.search.value='   ';f.search.listeners.input();
  assert.equal(f.clear.hidden,false);assert.equal(f.section.hidden,false);assert.equal(f.card.hidden,false);
  assert.equal(f.count.textContent,1);assert.equal(f.status.textContent,'');
  f.clear.listeners.click();
  assert.equal(f.search.value,'');assert.equal(f.clear.hidden,true);
  assert.equal(f.search.focused,true);assert.equal(f.search.focusOptions.preventScroll,true);
});

test('clearing a search keeps library error empty-state safeguards',()=>{
  const f=fixture(undefined,{libraryUnavailable:true});f.card.removed=true;
  f.search.value='no match';f.search.listeners.input();assert.equal(f.empty.hidden,false);
  f.clear.listeners.click();
  assert.equal(f.empty.hidden,true);assert.equal(f.browseEmpty.hidden,true);
});

test('server refusal stays in the dialog and never removes the card',async()=>{
  const f=fixture(async()=>({ok:false,json:async()=>({error:'Remove this title from Kept before deleting it'})}));
  f.opener.listeners.click();await f.confirm.listeners.click();await f.confirm.listeners.click();
  assert.equal(f.dialog.open,true);assert.equal(f.card.removed,false);assert.equal(f.error.hidden,false);
  assert.equal(f.error.textContent,'Remove this title from Kept before deleting it');
  assert.equal(f.confirm.disabled,false);assert.equal(f.cancel.disabled,false);
});

test('unexpected HTML failure stays readable and never removes a card',async()=>{
  const f=fixture(async()=>({ok:false,json:async()=>{throw new SyntaxError('Unexpected token <');}}));
  f.opener.listeners.click();await f.confirm.listeners.click();await f.confirm.listeners.click();
  assert.equal(f.dialog.open,true);assert.equal(f.card.removed,false);
  assert.equal(f.error.textContent,'Could not confirm deletion. Reload the library to check its current state.');
  assert.equal(f.confirm.disabled,false);
});

function sortFixture(results, now = Date.now) {
  const frames=[], timers=[], events={}, message={textContent:''};
  const retry={hidden:true,addEventListener(name,fn){this[name]=fn;}};
  const sort={value:'title',closest:()=>null,focus(){this.focused=true;},addEventListener(name,fn){events[name]=fn;}};
  const cards=['a','b'].map(mediaKey=>({dataset:{mediaKey,state:''},label:{textContent:''}}));
  for (const card of cards) card.querySelector=()=>card.label;
  const grid={children:cards,querySelectorAll:()=>cards,contains:()=>false,
    append(card){cards.splice(cards.indexOf(card),1);cards.push(card);}};
  const view={querySelectorAll:s=>s==='.grid'?[grid]:cards,querySelector:()=>cards[0]};
  const feedback={querySelector:s=>s==='span'?message:null};
  const document={getElementById:id=>({'library-sort':sort,'library-sort-status':feedback,'library-sort-retry':retry}[id]),
    querySelector:s=>s==='.media-view'?view:null,querySelectorAll:()=>[]};
  let calls=0;
  vm.runInNewContext(fs.readFileSync('static/keep-time.js','utf8')+fs.readFileSync('static/keep-library.js','utf8'),{document,AbortController,Date:class extends Date {static now(){return now();}},
    window:{addEventListener(name,fn){events[name]=fn;}},
    requestAnimationFrame:fn=>frames.push(fn),setTimeout:(fn,ms)=>timers.push({fn,ms}),
    fetch:async()=>({ok:true,json:()=>results[calls++]})});
  return {message,retry,sort,cards,timers,events,calls:()=>calls,paint:()=>frames.shift()(),
    order:()=>cards.map(c=>c.dataset.mediaKey).join(''),
    choose(value){sort.value=value;return events.change();}};
}

const ready={state:'ready',dates:{a:20,b:10}};
const flush=()=>new Promise(resolve=>setImmediate(resolve));

test('date sorting warms after paint without moving titles or announcing loading',async()=>{
  const f=sortFixture([ready]);
  f.paint();assert.equal(f.calls(),0);f.paint();await flush();
  assert.equal(f.order(),'ab');assert.equal(f.message.textContent,'');
  f.choose('soonest');assert.equal(f.order(),'ba');
  f.choose('latest');assert.equal(f.order(),'ab');assert.equal(f.calls(),1);
});

test('first click shares pending lookup and returning to title prevents a late reorder',async()=>{
  const f=sortFixture([{state:'pending'},ready]);
  f.paint();f.paint();await flush();
  f.choose('soonest');assert.match(f.message.textContent,/Loading/);
  assert.equal(f.calls(),1);assert.equal(f.timers[0].ms,250);
  f.choose('title');f.timers.shift().fn();await flush();
  assert.equal(f.order(),'ab');assert.equal(f.message.textContent,'');
  f.choose('soonest');assert.equal(f.order(),'ba');assert.equal(f.calls(),2);
});

test('known dates sort immediately and a slow forecast respects the latest selection', async () => {
  const f = sortFixture([{state:'pending'}, ready]);
  const [a, b] = f.cards;
  Object.assign(a.dataset, {state:'leaving', timestamp:'30', bytes:'100'});
  Object.assign(b.dataset, {state:'leaving', timestamp:'10', bytes:'20'});
  f.cards.push({dataset:{mediaKey:'c', state:'', bytes:'50'}, querySelector:()=>null});
  const loading = f.choose('soonest');
  await flush();
  assert.equal(f.order(),'bac');
  assert.match(f.message.textContent,/order may change/);
  f.choose('large');
  assert.equal(f.order(),'acb');
  assert.equal(f.message.textContent,'');
  f.choose('latest');
  assert.equal(f.order(),'abc');
  assert.equal(f.calls(),1);
  f.timers.shift().fn();
  await loading;
  assert.equal(f.order(),'abc');
  assert.equal(f.message.textContent,'');
});

test('a failed background lookup stays quiet and a manual sort retries',async()=>{
  const f=sortFixture([{state:'unavailable'},ready]);
  f.paint();f.paint();await flush();assert.equal(f.message.textContent,'');
  await f.choose('soonest');assert.equal(f.order(),'ba');assert.equal(f.calls(),2);
});

test('failed date sort can retry without changing the selection or losing focus',async()=>{
  const f=sortFixture([{state:'unavailable'},ready]);
  await f.choose('soonest');
  assert.equal(f.retry.hidden,false);
  await f.retry.click();
  assert.equal(f.calls(),2);
  assert.equal(f.retry.hidden,true);
  assert.equal(f.sort.focused,true);
  assert.equal(f.message.textContent,'');
  assert.equal(f.order(),'ba');
  assert.match(f.cards[0].label.textContent,/May qualify/);
  f.choose('title');
  assert.ok(f.cards.every(card=>card.label.textContent===''));
});

test('a failed refresh leaves expired estimates out of the labels and sort order',async()=>{
  let now=1000;
  const f=sortFixture([ready,{state:'unavailable'}],()=>now);
  await f.choose('soonest');
  assert.equal(f.order(),'ba');
  assert.ok(f.cards.every(card=>card.label.textContent.startsWith('May qualify')));
  now+=60000;
  await f.events.pageshow();
  assert.equal(f.retry.hidden,false);
  assert.equal(f.order(),'ab');
  assert.ok(f.cards.every(card=>card.label.textContent===''));
});

test('returning to alphabetical order hides retry',async()=>{
  const f=sortFixture([{state:'unavailable'}]);
  await f.choose('latest');
  f.choose('title');
  assert.equal(f.retry.hidden,true);
  assert.equal(f.message.textContent,'');
});

test('size sorts use exact bytes, put unknowns last, and never load estimates', () => {
  const f = sortFixture([]);
  const [a,b] = f.cards;
  a.dataset.bytes = '99';
  b.dataset.bytes = '100';
  f.choose('large');
  assert.equal(f.order(), 'ba');
  f.choose('small');
  assert.equal(f.order(), 'ab');
  a.dataset.bytes = '';
  for (const order of ['large','small']) {
    f.choose(order);
    assert.equal(f.order(), 'ba');
  }
  f.choose('title');
  assert.equal(f.order(), 'ab');
  assert.equal(f.calls(), 0);
});

test('finishing a forecast does not replace a size sort or show estimates', async () => {
  const f = sortFixture([ready]);
  f.cards[0].dataset.bytes = '22';
  f.cards[1].dataset.bytes = '2';
  const request = f.choose('soonest');
  f.choose('large');
  await request;
  assert.equal(f.order(), 'ab');
  assert.ok(f.cards.every(card => card.label.textContent === ''));
});

test('reversing date order reuses estimates and switching to size clears them', async () => {
  const f = sortFixture([{state:'partial', dates:{a:20}}]);
  await f.choose('soonest');
  const [dated, missing] = f.cards;
  assert.match(dated.label.textContent, /^May qualify /);
  assert.equal(missing.label.textContent, '');
  let writes = 0;
  let text = dated.label.textContent;
  Object.defineProperty(dated.label, 'textContent', {
    get: () => text, set(value) { text = value; writes++; }
  });
  f.choose('latest');
  assert.equal(writes, 0);
  f.choose('large');
  assert.equal(writes, 1);
  assert.equal(text, '');
});
