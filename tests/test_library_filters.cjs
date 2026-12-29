const {test} = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');

function fixture(fetch, linked = true, {mobile = false, reduced = false, clock = Date, timer = setTimeout} = {}) {
  function element(value = '') {
    return {value, validity:{valid:true}, selectedOptions:[{textContent:'Date added'}], hidden:false,
      classList:{toggle(){}}, setAttribute(name, val){ this[name] = val; },
      getAttribute(name){ return this[name]; }, querySelector:()=>element(),
      querySelectorAll:()=>[], addEventListener(){}, append(node){node.parentElement=this;},
      replaceChildren(...nodes){this.children=nodes;}, removeAttribute(name){delete this[name];}, before(){},
      getBoundingClientRect:()=>({top:100}), focus(){document.activeElement=this;}};
  }
  const elements = {};
  const get = id => !linked && id === 'mine' ? null : (elements[id] ??= element());
  const states = ['all','leaving','kept','neither'].map(element);
  get('states').querySelectorAll = () => states;
  const res = ['4K','1080p','720p','SD'].map(element);
  get('res').querySelectorAll = () => res;
  get('filters').querySelectorAll = s => s.includes('checkbox') ? [get('mine'),get('personal'),get('unseen')].filter(Boolean) : [];
  get('shade').hidden = true;
  const rail = element(), background = element();
  const document = {body:element(), getElementById:get,
    addEventListener(type, listener){this[type]=listener;},
    querySelector:selector=>selector === '.alphabet-side-navigation' ? rail : null,
    querySelectorAll:()=>[background], createElement:()=>element()};
  const small = {matches:mobile, addEventListener(type, listener){this[type]=listener;}};
  const window = {addEventListener(){}};
  vm.runInNewContext(fs.readFileSync('static/keep-filters.js','utf8'),
    {window, document, Date:clock, fetch, setTimeout:timer, AbortController, matchMedia:q=>q.includes('max-width') ? small : {matches:reduced}});
  const filters = window.KeepLibraryFilters(() => filters.predicate());
  return {get, states, res, match:filters.predicate, document, small, rail, background};
}

test('desktop filters disable the letter rail and keep the result count with the filter controls', () => {
  const {get, rail, background, states} = fixture();
  get('filters').hidden = true;
  get('filter').onclick();
  states[1].onclick();
  assert.equal(rail.inert, true);
  assert.equal(background.inert, false);
  assert.equal(get('search-status').parentElement, get('filter-actions'));
  get('filter').onclick();
  assert.equal(rail.inert, false);
  assert.equal(get('search-status').parentElement, get('filter-summary'));
  assert.equal(get('applied').hidden, false);
});

test('collapsed reset clears all chips, keeps search and returns focus to Filters', () => {
  const {get, states, document} = fixture();
  get('filters').hidden = true;
  get('media-search').value = 'Dune';
  states[1].onclick();
  get('added').value = '30';
  get('added').onchange();
  const applied = get('applied'), reset = get('clear-applied');
  assert.equal(applied.children.length, 3);
  assert.equal(applied.children.at(-1), reset);
  reset.onclick();
  assert.equal(applied.hidden, true);
  assert.equal(states[1]['aria-pressed'], 'false');
  assert.equal(get('added').value, '');
  assert.equal(get('media-search').value, 'Dune');
  assert.equal(document.activeElement, get('filter'));
  states[1].onclick();
  assert.equal(applied.children.at(-1), reset);
  applied.children[0].onclick();
  assert.equal(document.activeElement, get('filter'));
});

function sheet(reduced = false) {
  const f = fixture(null, true, {mobile:true, reduced});
  f.get('filters').hidden = true;
  for (const id of ['filters', 'shade']) {
    f.get(id).animate = function(frames,timing){
      return this.animation = {frames,timing,reversals:0, reverse(){this.reversals++;}, cancel(){this.cancelled=true;}};
    };
  }
  f.get('filter').onclick();
  return f;
}

test('tap away, close, show results and Escape reverse the sheet before restoring focus', () => {
  for (const action of ['shade', 'dismiss', 'show-results', 'Escape']) {
    const {get, document, background, states} = sheet();
    const panel = get('filters'), shade = get('shade');
    assert.equal(document.activeElement, get('dismiss'));
    states[2].onclick();
    if (action === 'Escape') document.keydown({key:'Escape'});
    else get(action).onclick();
    get('shade').onclick();
    assert.equal(panel.animation.reversals, 1);
    assert.equal(shade.animation.reversals, 1);
    assert.equal(panel.animation.timing.fill, 'both');
    assert.equal(shade.animation.timing.fill, 'both');
    assert.equal(background.inert, true);
    assert.equal(panel.hidden || shade.hidden, false);
    panel.animation.onfinish();
    assert.equal(panel.hidden && shade.hidden, true);
    assert.equal(background.inert, false);
    assert.equal(document.activeElement, get('filter'));
    assert.equal(states[2]['aria-pressed'], 'true');
  }
});

test('a fully opened sheet stays offscreen until the close callback hides it', () => {
  const {get, background} = sheet();
  const panel = get('filters'), shade = get('shade');
  const entrance = panel.animation;
  entrance.playState = 'finished';
  get('shade').onclick();
  assert.equal(entrance.cancelled, true);
  for (const el of [panel, shade]) {
    assert.equal(el.animation.timing.direction, 'reverse');
    assert.equal(el.animation.timing.fill, 'both');
  }
  assert.equal(panel.animation.frames[0].transform, 'translateY(100%)');
  assert.equal(shade.animation.frames[0].opacity, 0);
  assert.equal(background.inert, true);
  panel.animation.onfinish();
  assert.equal(panel.hidden && shade.hidden, true);
  assert.equal(background.inert, false);
});

test('reduced motion dismisses immediately and resizing cancels an in-flight sheet', () => {
  const {get} = sheet(true);
  assert.equal(get('filters').animation, undefined);
  get('shade').onclick();
  assert.equal(get('filters').hidden, true);
  for (const closing of [true, false]) {
    const f = sheet();
    if (closing) f.get('dismiss').onclick();
    f.small.matches = false;
    f.small.change();
    assert.equal(f.get('filters').animation.cancelled, true);
    assert.equal(f.get('shade').hidden, true);
    assert.equal(f.get('filters').hidden, closing);
    assert.equal(f.rail.inert, !closing);
    assert.equal(f.background.inert, false);
  }
});

test('status and resolution choices combine within groups and intersect with range and requester', async () => {
  const calls = [];
  const f = fixture(async url => {
    calls.push(url);
    return {ok:true,json:async()=>({state:'ready', values:{a:['720p','4K'],b:['1080p']}})};
  });
  assert.equal(f.match(),null);
  f.states[1].onclick();
  f.states[3].onclick();
  f.get('min').value = '1.5';
  f.get('max').value = '2';
  f.get('mine').checked = true;
  assert.deepEqual(calls,[]);
  f.res[0].onclick();
  f.res[1].onclick();
  await new Promise(setImmediate);
  const match = f.match(), row = {bytes:String(1.5 * 1024**3),requested:'true',mediaKey:'a',state:'leaving'};
  assert(match(row));
  assert(match({...row,mediaKey:'b',state:'',bytes:String(2 * 1024**3)}));
  for (const change of [{state:'kept'},{statusUnavailable:'true'},{requested:''},{bytes:''},
                        {bytes:String(2 * 1024**3+1)},{mediaKey:'other'}]) {
    assert(!match({...row,...change}));
  }
  assert.deepEqual(calls,['/api/library/filters/resolution']);
  f.get('clear-desk').onclick();
  assert.equal(f.match(),null);
});

test('added filters compare local days for both today and each instant, preserving calendar dates', () => {
  // The viewer is six hours behind UTC, still on December 31.
  class LocalDate extends Date {
    constructor(value = '2026-01-01T02:10:00Z') { super(value); }
    local() { return new Date(this.getTime() - 6 * 3600000); }
    getFullYear() { return this.local().getUTCFullYear(); }
    getMonth() { return this.local().getUTCMonth(); }
    getDate() { return this.local().getUTCDate(); }
  }
  const f = fixture(null, false, {clock:LocalDate});
  f.get('added').value = '30';
  const recent = f.match();
  assert(recent({added:'2025-12-02'}));
  assert(!recent({added:'2025-12-02T05:59:00Z'}));
  assert(!recent({added:'2026-01-01'}));
  f.get('added').value = 'range';
  f.get('from').value = f.get('to').value = '2025-12-31';
  const match = f.match();
  assert(match({added:'2026-01-01T02:10:00Z'}));
  assert(match({added:'2025-12-31'}));
  assert(!match({added:'2026-01-01T06:00:00Z'}));
  assert(!match({added:'invalid'}));
});

test('a custom date range is inclusive, rejects inverted dates and excludes missing dates', () => {
  const f = fixture(null,false);
  f.get('added').value = 'range';
  f.get('from').value = '2025-01-03';
  f.get('to').value = '2025-01-01';
  assert(!f.match()({added:'2025-01-02'}));
  assert.equal(f.get('date-error').hidden,false);
  f.get('to').value = '2025-01-31';
  const match = f.match();
  assert(match({added:'2025-01-03'}));
  assert(match({added:'2025-01-31'}));
  assert(!match({}));
  assert(!match({added:'2025-02-01'}));
  f.get('clear-phone').onclick();
  assert.equal(f.match(),null);
});

test('unseen requires affirmative history and ignores a response after clearing', async () => {
  const requests = [];
  const f = fixture(() => new Promise(resolve=>requests.push(resolve)), false);
  const reply = value => ({ok:true,json:async()=>({state:'partial',values:{a:value}})});
  f.get('unseen').checked = true;
  assert(!f.match()({mediaKey:'a'}));
  f.get('clear-phone').onclick();
  requests[0](reply(true));
  await new Promise(setImmediate);
  assert.equal(f.match(),null);
  f.get('unseen').checked = true;
  assert(!f.match()({mediaKey:'a'}));
  requests[1](reply(false));
  await new Promise(setImmediate);
  assert(!f.match()({mediaKey:'a'}));
  assert(!f.match()({mediaKey:'b'}));
  assert.equal(f.get('filter-retry').hidden,false);
  f.get('filter-retry').onclick();
  requests[2](reply(true));
  await new Promise(setImmediate);
  assert(f.match()({mediaKey:'a'}));
});

test('reselecting Never watched refreshes a completed lookup and drops stale results', async () => {
  let plays = 0;
  const f = fixture(async () => ({ok:true, json:async () => ({
    state:'ready', values:{a:plays++ === 0}
  })}));
  f.get('unseen').checked = true;
  f.match();
  await new Promise(setImmediate);
  assert(f.match()({mediaKey:'a'}));
  f.get('clear-phone').onclick();
  f.get('unseen').checked = true;
  assert(!f.match()({mediaKey:'a'}));
  await new Promise(setImmediate);
  assert(!f.match()({mediaKey:'a'}));
  assert.equal(plays, 2);
});

test('watch filters poll promptly, back off and stop polling when cleared', async () => {
  for (const key of ['unseen', 'personal', 'resolution']) {
    const waits = [];
    let calls = 0, elapsed = 0;
    const f = fixture(async () => {
      calls++;
      return {ok:true, json:async () => ({state:'pending'})};
    }, true, {clock:class extends Date { static now() { return elapsed; } },
      timer:(resume,ms) => waits.push({resume, ms})});
    if (key === 'resolution') f.res[0].onclick();
    else f.get(key).checked = true;
    f.match();
    for (let i = 0; i < 12; i++) {
      await new Promise(setImmediate);
      assert.equal(waits[i].ms, key === 'resolution' || elapsed >= 5000 ? 1250 : Math.min(100 + 150 * i, 600));
      elapsed += waits[i].ms;
      if (i === 11) {
        f.get('clear-phone').onclick();
        assert.equal(f.match(), null);
      }
      waits[i].resume();
    }
    await new Promise(setImmediate);
    assert.equal(calls, 12);
  }
});

test('personal and server-wide watch status are independent, opt-in and cleared together', async () => {
  const calls = [];
  const f = fixture(async url => {
    calls.push(url);
    const personal = url.endsWith('/personal');
    return {ok:true, json:async () => ({state:'partial',values:{a:true, b:personal, c:false}})};
  }, false);
  assert.equal(f.match(), null);
  assert.deepEqual(calls, []);
  f.get('personal').checked = true;
  assert(!f.match()({mediaKey:'a'}));
  await new Promise(setImmediate);
  assert.deepEqual(calls, ['/api/library/filters/personal']);
  assert(f.match()({mediaKey:'b'}));
  assert(!f.match()({mediaKey:'c'}));
  assert(!f.match()({mediaKey:'unknown'}));
  f.get('unseen').checked = true;
  f.match();
  await new Promise(setImmediate);
  assert(f.match()({mediaKey:'a'}));
  assert(!f.match()({mediaKey:'b'}));
  f.get('clear-phone').onclick();
  assert.equal(f.match(), null);
  assert.deepEqual(calls, ['/api/library/filters/personal', '/api/library/filters/unseen']);
});
