const {test} = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');

function fixture(fetch, linked = true) {
  function element(value = '') {
    return {value, validity:{valid:true}, selectedOptions:[{textContent:'Date added'}], hidden:false,
      classList:{toggle(){}}, setAttribute(name, val){ this[name] = val; },
      getAttribute(name){ return this[name]; }, querySelector:()=>element(),
      querySelectorAll:()=>[], addEventListener(){}, append(){}, replaceChildren(){}};
  }
  const elements = {};
  const get = id => !linked && id === 'mine' ? null : (elements[id] ??= element());
  const states = ['all','leaving','kept','neither'].map(element);
  get('states').querySelectorAll = () => states;
  const res = ['4K','1080p','720p','SD'].map(element);
  get('res').querySelectorAll = () => res;
  get('filters').querySelectorAll = s => s.includes('checkbox') ? [get('mine'),get('unseen')].filter(Boolean) : [];
  const document = {getElementById:get, addEventListener(){}, querySelector:()=>null};
  const window = {addEventListener(){}};
  vm.runInNewContext(fs.readFileSync('static/keep-filters.js','utf8'),
    {window, document, fetch, AbortController, matchMedia:()=>({addEventListener(){}})});
  const filters = window.KeepLibraryFilters(() => filters.predicate());
  return {get, states, res, match:filters.predicate};
}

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
