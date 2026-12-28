const {test} = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');

test('Library preparation waits for paint, shares intent events and honors data saver',()=>{
  for (const saveData of [true,false]) {
    const events={}, frames=[], calls=[];
    const on=(name,fn)=>{events[name]=fn};
    const library={addEventListener:on};
    const document={querySelector:s=>s==='[data-prepare-library]'?library:null,
      getElementById:()=>null,addEventListener:on,documentElement:{style:{setProperty(){}}}};
    const window={navigator:{connection:{saveData}},addEventListener:on};
    vm.runInNewContext(fs.readFileSync('static/keep-navigation.js','utf8'),{
      window,document,location:{pathname:'/'},requestAnimationFrame:fn=>frames.push(fn),
      fetch:async(url,opts)=>calls.push([url,opts.headers['X-Keep-Prepare']])});
    if (saveData) {
      assert.equal(events.load,undefined);
      assert.equal(events.pointerenter,undefined);
      continue;
    }
    events.load(); frames.shift()();
    assert.equal(calls.length,0);
    frames.shift()(); events.pointerenter(); events.focus();
    assert.deepEqual(calls,[['/api/library/prepare','library']]);
  }
});

function fixture(navigationType = 'navigate', controlsHeight = null, position = 'sticky', rows = null, top = '0px', safeTop = '0px') {
  const handlers = {}, classes = new Set(), attributes = new Set();
  const search = {value:'Example', events:0, dispatchEvent(){this.events++;}};
  const storage = new Map();
  let restored;
  const link = {href:'https://keep.example/kept', target:'', hasAttribute:()=>false,
    getAttribute:()=>null, setAttribute:name=>attributes.add(name), removeAttribute:name=>attributes.delete(name)};
  const styles={};
  let split = false;
  const controls=controlsHeight===null?null:{
    toggleAttribute(name,on){split=!!rows && on;},
    getBoundingClientRect:()=>({height:split ? 0 : controlsHeight})
  };
  const links=rows && {getBoundingClientRect:()=>({height:rows.links})};
  const tools=rows && {getBoundingClientRect:()=>({height:rows.tools})};
  const nodes={'.browse-controls':controls,'.browse-controls .section-nav':links,'.browse-controls .media-search':tools};
  const document = {documentElement:{classList:{add:x=>classes.add(x),remove:x=>classes.delete(x)},style:{setProperty:(name,value)=>{styles[name]=value;}}},
    querySelector:selector=>nodes[selector] || null, querySelectorAll:()=>[link], getElementById:()=>search,
    addEventListener:(name,handler)=>handlers[name]=handler};
  const window = {innerHeight:800,performance:{getEntriesByType:()=>[{type:navigationType}]},scrollY:123, addEventListener:(name,handler)=>handlers[name]=handler,
    scrollTo:(x,y)=>{restored=y;}};
  const location = {origin:'https://keep.example',href:'https://keep.example/',pathname:'/',hash:''};
  const observed=[];
  window.ResizeObserver=class {
    constructor(fn){handlers.observe=fn;}
    observe(row){observed.push(row);}
  };
  vm.runInNewContext(fs.readFileSync('static/keep-navigation.js','utf8'), {document,window,location,URL,ResizeObserver:window.ResizeObserver,
    getComputedStyle:el=>({position,top,display:el===controls && split?'contents':'flex',
      getPropertyValue:name=>name==='--browse-safe-top'?safeTop:''}),
    sessionStorage:{getItem:key=>storage.get(key),setItem:(key,value)=>storage.set(key,value)},
    requestAnimationFrame:fn=>handlers.frame ? handlers.frame(fn) : fn(), Event:class {}});
  return {handlers,classes,attributes,search,styles,window,observed,restored:()=>restored,click:extra=>handlers.click({target:{closest:()=>link},button:0,...extra}),
    resize(nextPosition){position=nextPosition;handlers.resize();}};
}
test('normal navigation gives immediate feedback; modified clicks do not',()=>{
  const f=fixture(); f.click({ctrlKey:true}); assert.equal(f.classes.size,0);
  f.click({}); assert.ok(f.classes.has('navigation-pending')); assert.ok(f.attributes.has('data-pending'));
  f.handlers.pageshow({persisted:true}); assert.equal(f.classes.size,0); assert.equal(f.attributes.size,0);
});
test('a navigation intercepted by a later guard clears the pending indicator',()=>{
  let frame;
  const f=fixture();
  f.handlers.frame=callback=>{frame=callback;};
  const event={target:{closest:()=>({href:'https://keep.example/kept',hasAttribute:()=>false,
    getAttribute:()=>null,setAttribute(){}})},button:0};
  f.handlers.click(event);
  event.defaultPrevented=true;
  frame();
  assert.equal(f.classes.size,0);
});
test('search and scroll restore after history navigation',()=>{
  const f=fixture('back_forward'); f.handlers.pagehide(); f.search.value=''; f.handlers.pageshow({persisted:false});
  assert.equal(f.search.value,'Example'); assert.equal(f.restored(),123);
  assert.equal(f.search.events,1);
});
test('history restores scroll without refiltering an unchanged search',()=>{
  const f=fixture('back_forward'); f.handlers.pagehide(); f.handlers.pageshow({persisted:false});
  assert.equal(f.search.events,0); assert.equal(f.restored(),123);
});
test('ordinary page navigation starts at the top despite a saved position',()=>{
  const f=fixture(); f.handlers.pagehide(); f.search.value=''; f.handlers.pageshow({persisted:false});
  assert.equal(f.search.value,'Example'); assert.equal(f.restored(),0);
});
test('sticky section headers start at the bottom of the measured browse controls without a transparent gap',()=>{
  const f=fixture('navigate',64);assert.equal(f.styles['--browse-offset'],'64px');
});

test('oversized toolbars scroll away without reserving space above headings',()=>{
  const f=fixture('navigate',230);
  assert.equal(f.styles['--browse-offset'],'0px');
});

test('short screens keep only the jump links sticky until both rows fit',()=>{
  const rows={links:52,tools:102};
  const f=fixture('navigate',154,'sticky',rows);
  assert.equal(f.observed.length,3);
  f.window.innerHeight=568;
  f.handlers.resize();
  assert.equal(f.styles['--browse-offset'],'52px');
  f.handlers.observe();
  assert.equal(f.styles['--browse-offset'],'52px');
  rows.links=96;
  f.handlers.observe();
  assert.equal(f.styles['--browse-offset'],'96px');
  rows.links=52;
  f.window.innerHeight=844;
  f.handlers.resize();
  assert.equal(f.styles['--browse-offset'],'154px');
});

test('section jumps include the top inset only when the pinned row is visible',()=>{
  const rows={links:52,tools:102};
  const f=fixture('navigate',154,'sticky',rows,'8px');
  assert.equal(f.styles['--browse-offset'],'162px');
  f.window.innerHeight=568;
  f.handlers.resize();
  assert.equal(f.styles['--browse-offset'],'60px');
  f.handlers.observe();
  assert.equal(f.styles['--browse-offset'],'60px');
  rows.links=0;
  rows.tools=160;
  f.handlers.observe();
  assert.equal(f.styles['--browse-offset'],'0px');
});

test('section jumps clear the status area once, even when no controls stay pinned',()=>{
  const rows={links:52,tools:102};
  const f=fixture('navigate',154,'sticky',rows,'67px','59px');
  assert.equal(f.styles['--browse-offset'],'221px');
  f.window.innerHeight=568;
  f.handlers.resize();
  assert.equal(f.styles['--browse-offset'],'119px');
  rows.links=0;
  rows.tools=160;
  f.handlers.observe();
  assert.equal(f.styles['--browse-offset'],'59px');
});

test('mobile library headings reserve space only while the toolbar is sticky',()=>{
  const f=fixture('navigate',154,'static');
  assert.equal(f.styles['--browse-offset'],'0px');
  f.resize('sticky');
  assert.equal(f.styles['--browse-offset'],'154px');
  f.resize('static');
  assert.equal(f.styles['--browse-offset'],'0px');
});
