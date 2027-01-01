const {test} = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');

// Exercise the inline browse controls that the Flask template serves.
const source = fs.readFileSync('app.py', 'utf8');
const controls = source.slice(source.indexOf('        const mediaSearch ='),
  source.indexOf('        async function refreshCounts('));

function fixture() {
  const element = () => ({hidden:false, textContent:'', value:'', dataset:{}, listeners:{},
    addEventListener(name, handler) { this.listeners[name] = handler; },
    setAttribute(name, value) { this[name] = value; }, focus() {}});
  const search = element(), clear = element(), status = element(), searchEmpty = element();
  const searchDescription = element();
  searchEmpty.dataset.description = 'Try a different title or year.';
  searchEmpty.querySelector = selector => selector === '[data-browse-empty-description]' ? searchDescription : null;
  const browseEmpty = element(), emptyTitle = element(), emptyDescription = element(), nav = element();
  browseEmpty.dataset = {title:'Nothing kept just yet', description:'Give a favorite a Keep.'};
  browseEmpty.querySelector = selector => selector === '[data-browse-empty-title]' ? emptyTitle : emptyDescription;
  const scopeAll = element(), scopeMine = element();
  scopeAll.dataset.keepScope = 'all'; scopeMine.dataset.keepScope = 'mine';
  const card = (title, own) => ({hidden:false, dataset:{keptByViewer:String(own), title, year:'2026'}});
  const movies = {id:'collection-1', hidden:false, cards:[card('Alpha', true), card('Beta', false)], count:element()};
  const shows = {id:'collection-3', hidden:false, cards:[card('Zulu', false)], count:element()};
  const sections = [movies, shows];
  for (const section of sections) {
    section.querySelectorAll = () => section.cards;
    section.querySelector = () => section.count;
  }
  const links = sections.map(section => ({hidden:false, getAttribute:() => `#${section.id}`}));
  const document = {
    getElementById:id => ({'media-search':search, 'search-clear':clear, 'search-status':status,
      'search-empty':searchEmpty, 'browse-empty':browseEmpty}[id]),
    querySelector:() => nav,
    querySelectorAll:selector => selector === '.media-view section' ? sections
      : selector === '.section-nav a' ? links : [scopeAll, scopeMine]
  };
  const events = {};
  const context = {document, window:{addEventListener(name, fn) { events[name]=fn; }, KeepStorage:{
    heading(section, count, bytes) { section.storage = {count, bytes}; }
  }}};
  vm.runInNewContext(controls, context);
  return {search, clear, status, searchEmpty, searchDescription, browseEmpty, emptyTitle, emptyDescription, nav,
    scopeAll, scopeMine, movies, shows, links, events, apply:context.applyMediaSearch,
    sizes(values) {
      context.values = values;
      vm.runInNewContext('browseSizes = values; applyMediaSearch();', context);
    }};
}

test('collection headings show the count immediately and distinguish missing data from zero', () => {
  const window = {};
  vm.runInNewContext(fs.readFileSync('static/keep-storage.js','utf8'), {window});
  const amount = {}, unit = {};
  const total = {classList:{contains:name=>name==='browse-storage'},
    querySelector:selector=>selector==='.storage-size'?amount:unit};
  const section = {querySelector:()=>total};
  window.KeepStorage.heading(section, 1, undefined);
  assert.equal(unit.textContent, 'title');
  assert.equal(amount.textContent, '');
  window.KeepStorage.heading(section, 2, NaN);
  assert.equal(unit.textContent, 'titles');
  assert.equal(amount.textContent, 'Size N/A');
  assert.equal(amount.title, 'Size unavailable');
  window.KeepStorage.heading(section, 1, 0);
  assert.equal(amount.title, '');
  assert.equal(amount.textContent, '0 B');
  assert.equal(window.KeepStorage.format(NaN), 'Size unavailable');
});

test('storage follows My Keeps, search and missing size data', () => {
  const f = fixture();
  f.movies.cards[0].dataset.plexId = '3';
  f.movies.cards[1].dataset.plexId = '4';
  f.shows.cards[0].dataset.plexId = '5';
  f.sizes({3:100, 4:210});
  assert.deepEqual(f.movies.storage, {count:2, bytes:310});
  assert.equal(Number.isNaN(f.shows.storage.bytes), true);
  f.scopeMine.listeners.click();
  assert.deepEqual(f.movies.storage, {count:1, bytes:100});
  f.scopeAll.listeners.click();
  f.search.value = 'Beta';
  f.search.listeners.input();
  assert.deepEqual(f.movies.storage, {count:1, bytes:210});
});

test('My Keeps hides sections and jump links with no personal keeps, then restores All Keeps', () => {
  const f = fixture(); f.scopeMine.listeners.click();
  assert.equal(f.nav.hidden, true);
  assert.equal(f.movies.hidden, false); assert.equal(f.movies.count.textContent, 1);
  assert.equal(f.movies.cards[1].hidden, true);
  assert.equal(f.shows.hidden, true); assert.equal(f.links[1].hidden, true);
  assert.equal(f.scopeMine['aria-pressed'], 'true');
  f.scopeAll.listeners.click();
  assert.equal(f.nav.hidden, false);
  assert.equal(f.shows.hidden, false); assert.equal(f.links[1].hidden, false);
  assert.equal(f.movies.count.textContent, 2); assert.equal(f.browseEmpty.hidden, true);
});

test('returning to cached Kept resets the scope and preserves search and storage', () => {
  const f = fixture();
  f.search.value = '2026';
  f.scopeMine.listeners.click();
  f.sizes({});
  assert.equal(f.status.textContent, '1 title in My Keeps');
  f.events.pageshow({persisted:true});
  assert.equal(f.scopeAll['aria-pressed'], 'true');
  assert.equal(f.scopeMine['aria-pressed'], 'false');
  assert.equal(f.shows.hidden, false);
  assert.equal(f.nav.hidden, false);
  assert.equal(f.search.value, '2026');
  assert.equal(f.status.textContent, '3 titles found');
  assert.equal(f.movies.storage.count, 2);
});

test('no matches preserves the shared panel across searches, storage updates and scope changes', () => {
  const f = fixture();
  f.search.value = 'Missing'; f.search.listeners.input();
  assert.equal(f.searchEmpty.hidden, false);
  assert.equal(f.browseEmpty.hidden, true);
  assert.equal(f.searchDescription.textContent, f.searchEmpty.dataset.description);
  f.scopeMine.listeners.click();
  f.sizes({});
  assert.match(f.searchDescription.textContent, /switch to All Keeps/);
  f.scopeAll.listeners.click();
  assert.equal(f.searchDescription.textContent, f.searchEmpty.dataset.description);
  assert.equal(f.searchEmpty.textContent, '');
  f.clear.listeners.click();
  assert.equal(f.searchEmpty.hidden, true);
  assert.equal(f.movies.hidden, false);
  assert.equal(f.shows.hidden, false);
  assert.equal(f.nav.hidden, false);
});

test('empty My Keeps and searches show the appropriate page note and recover on clear', () => {
  const f = fixture(); f.movies.cards[0].dataset.keptByViewer = 'false'; f.scopeMine.listeners.click();
  assert.equal(f.movies.hidden, true); assert.equal(f.shows.hidden, true);
  assert.equal(f.nav.hidden, true); assert.equal(f.browseEmpty.hidden, false);
  assert.equal(f.emptyTitle.textContent, 'Your favorites are waiting');
  assert.match(f.emptyDescription.textContent, /haven’t kept any titles/);
  f.search.value = 'Alpha'; f.search.listeners.input();
  assert.equal(f.browseEmpty.hidden, true); assert.equal(f.searchEmpty.hidden, false);
  assert.match(f.searchDescription.textContent, /switch to All Keeps/);
  f.scopeAll.listeners.click();
  assert.equal(f.movies.hidden, false); assert.equal(f.shows.hidden, true);
  assert.equal(f.links[0].hidden, false); assert.equal(f.links[1].hidden, true);
  f.clear.listeners.click();
  assert.equal(f.shows.hidden, false); assert.equal(f.nav.hidden, false);
  assert.equal(f.browseEmpty.hidden, true); assert.equal(f.searchEmpty.hidden, true);
});

test('removing the final title hides its section and button and shows one page note', () => {
  const f = fixture(); f.movies.cards = []; f.apply();
  assert.equal(f.movies.hidden, true); assert.equal(f.links[0].hidden, true);
  assert.equal(f.shows.hidden, false); assert.equal(f.browseEmpty.hidden, true);
  f.shows.cards = []; f.apply();
  assert.equal(f.shows.hidden, true); assert.equal(f.links[1].hidden, true);
  assert.equal(f.nav.hidden, true); assert.equal(f.browseEmpty.hidden, false);
  assert.equal(f.emptyTitle.textContent, 'Nothing kept just yet');
});
