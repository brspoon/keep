const {test} = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');

function fixture(localUser, response, options = {}) {
  const element = () => ({listeners: {}, children: [], addEventListener(name, fn) { this.listeners[name] = fn; },
    setAttribute() {}, focus() { this.focused = true; },
    append(...children) {
      for (const child of children) {
        if (child.parentElement) child.parentElement.children = child.parentElement.children.filter(item => item !== child);
        child.parentElement = this;
        this.children.push(child);
      }
    }, hidden: false});
  const submit = Object.assign(element(), {disabled: false, textContent: 'Add and invite'});
  const form = Object.assign(element(), {action: localUser ? '/settings/users/local' : '/settings/recipients',
    getAttribute: name => name === 'action' ? localUser ? '/settings/users/local' : '/settings/recipients' : null,
    classList: {contains: name => localUser && name === 'add-user-form'},
    elements: [{value: 'test-csrf'}, {value: 'person@example.com'}],
    querySelector: () => submit});
  const content = Object.assign(element(), {prepend(error) { this.error = error; }});
  const creation = {querySelector: selector => selector === 'summary span' ? {textContent: 'Add local user'} : content,
    remove() { this.removed = true; }};
  const open = Object.assign(element(), {disabled: true});
  const dialog = Object.assign(element(), {querySelector: () => form, open: false,
    showModal() { this.open = true; }, close() { this.open = false; this.listeners.close?.(); }});
  const toastClasses = new Set();
  const toast = Object.assign(element(), {classList: {add: name => toastClasses.add(name),
    remove: name => toastClasses.delete(name), contains: name => toastClasses.has(name)}});
  const body = Object.assign(element(), {classList: {contains: name => name === 'admin-ui' || name === 'notifications-ui' && options.notificationsPage}});
  body.append(toast);
  const document = {body, getElementById: id => id === 'toast' ? toast : null,
    querySelector: selector => ({'.creation-panel': creation, '.admin-list-search': {}, '.admin-add-button': open}[selector] || null),
    querySelectorAll: () => [], createElement: tag => tag === 'dialog' ? dialog : element()};
  const calls = [], navigations = [], toasts = [];
  const window = options.noToast ? {} : {showToast: (message, tone) => {toasts.push([message, tone]);toast.classList.add('visible');}};
  vm.runInNewContext(fs.readFileSync('static/keep-admin-layout.js', 'utf8'), {
    document, window, URL, FormData: class { constructor(target) { this.form = target; } },
    DOMParser: class { parseFromString() { return {querySelector: () => null}; } },
    location: {pathname: options.notificationsPage ? '/settings/notifications' : '/settings/users', assign: url => navigations.push(url)},
    fetch: async (...args) => { calls.push(args); return response; },
  });
  return {form, submit, content, open, dialog, body, toast, calls, navigations, toasts, setResponse(next) { response = next; }};
}

test('local user submission preserves the native POST for setup pages and email redirects', async () => {
  const f = fixture(true);
  assert.equal(f.open.disabled, false);
  f.open.listeners.click();
  assert.equal(f.dialog.open, true);
  let prevented = false;
  await f.form.listeners.submit({preventDefault() { prevented = true; }});
  assert.equal(prevented, false);
  assert.equal(f.calls.length, 0);
  assert.equal(f.submit.disabled, false);
  assert.equal(f.form.elements[0].value, 'test-csrf');
});

test('recipient creation still submits with CSRF form data and follows a successful settings redirect', async () => {
  const url = 'https://keep.example.com/settings/users?notice=recipient';
  const f = fixture(false, {ok: true, url, text: async () => '<html></html>'});
  let prevented = false;
  await f.form.listeners.submit({preventDefault() { prevented = true; }});
  assert.equal(prevented, true);
  assert.equal(f.calls.length, 1);
  assert.equal(f.calls[0][0], '/settings/recipients');
  assert.equal(f.calls[0][1].body.form, f.form);
  assert.equal(f.calls[0][1].credentials, 'same-origin');
  assert.deepEqual(f.navigations, [url]);
});

test('recipient creation retains its error and retry behavior', async () => {
  const f = fixture(false, {ok: false, url: 'https://keep.example.com/settings/recipients', text: async () => 'Rejected'});
  await f.form.listeners.submit({preventDefault() {}});
  assert.equal(f.content.error.hidden, false);
  assert.match(f.content.error.textContent, /Could not confirm/);
  assert.equal(f.submit.disabled, false);
  assert.equal(f.submit.textContent, 'Add and invite');
  assert.equal(f.navigations.length, 0);
  assert.deepEqual(f.toasts, []);
});

test('notification recipient creation errors show a red toast without duplicate inline feedback', async () => {
  const f = fixture(false, {ok: false, url: 'https://keep.example.com/settings/recipients', text: async () => 'Rejected'}, {notificationsPage: true});
  f.open.listeners.click();
  await f.form.listeners.submit({preventDefault() {}});
  assert.deepEqual(f.toasts, [['Could not confirm the request. Please try again.', 'error']]);
  assert.equal(f.toast.parentElement, f.dialog);
  assert.equal(f.dialog.children.includes(f.toast), true);
  assert.equal(f.body.children.includes(f.toast), false);
  assert.equal(f.toast.classList.contains('visible'), true);
  assert.equal(f.content.error.hidden, true);
  assert.equal(f.submit.disabled, false);
  assert.equal(f.submit.textContent, 'Add and invite');
  assert.equal(f.form.elements[0].value, 'test-csrf');
  const url = 'https://keep.example.com/settings/notifications';
  f.setResponse({ok: true, url, text: async () => '<html></html>'});
  await f.form.listeners.submit({preventDefault() {}});
  assert.equal(f.calls.length, 2);
  assert.deepEqual(f.navigations, [url]);
  assert.equal(f.content.error.hidden, true);
  assert.equal(f.toasts.length, 1);
});

test('closing the recipient dialog hides its toast and restores it to the page', async () => {
  const f = fixture(false, {ok: false, url: 'https://keep.example.com/settings/recipients', text: async () => 'Rejected'}, {notificationsPage: true});
  f.open.listeners.click();
  await f.form.listeners.submit({preventDefault() {}});
  assert.equal(f.toast.parentElement, f.dialog);
  f.dialog.close();
  assert.equal(f.toast.parentElement, f.body);
  assert.equal(f.dialog.children.includes(f.toast), false);
  assert.equal(f.body.children.filter(child => child === f.toast).length, 1);
  assert.equal(f.toast.classList.contains('visible'), false);
  assert.equal(f.open.focused, true);
});

test('a failed Add response after the dialog closes leaves the red toast on the page', async () => {
  let finish;
  const pending = new Promise(resolve => { finish = resolve; });
  const f = fixture(false, pending, {notificationsPage: true});
  f.open.listeners.click();
  const submission = f.form.listeners.submit({preventDefault() {}});
  assert.equal(f.calls.length, 1);
  assert.equal(f.submit.disabled, true);
  f.dialog.close();
  assert.equal(f.dialog.open, false);
  finish({ok: false, url: 'https://keep.example.com/settings/recipients', text: async () => 'Rejected'});
  await submission;
  assert.deepEqual(f.toasts, [['Could not confirm the request. Please try again.', 'error']]);
  assert.equal(f.toast.parentElement, f.body);
  assert.equal(f.dialog.children.includes(f.toast), false);
  assert.equal(f.body.children.filter(child => child === f.toast).length, 1);
  assert.equal(f.toast.classList.contains('visible'), true);
  assert.equal(f.content.error.hidden, true);
  assert.equal(f.submit.disabled, false);
});

test('notification recipient errors retain inline retry guidance without a toast helper', async () => {
  const f = fixture(false, {ok: false, url: 'https://keep.example.com/settings/recipients', text: async () => 'Rejected'}, {notificationsPage: true, noToast: true});
  await f.form.listeners.submit({preventDefault() {}});
  assert.equal(f.content.error.hidden, false);
  assert.match(f.content.error.textContent, /Could not confirm/);
  assert.equal(f.submit.disabled, false);
  assert.equal(f.navigations.length, 0);
  assert.deepEqual(f.toasts, []);
  assert.equal(f.toast.parentElement, f.body);
});

test('the hidden action control does not replace the recipient submission URL', async () => {
  const f = fixture(false, {ok: true, url: 'https://keep.example.com/settings/users', text: async () => '<html></html>'});
  f.form.action = {name: 'action', value: 'add', toString: () => '[object HTMLInputElement]'};
  await f.form.listeners.submit({preventDefault() {}});
  assert.equal(f.calls[0][0], '/settings/recipients');
  assert.equal(f.calls[0][1].body.form, f.form);
});

function activityFixture() {
  const listeners = () => ({
    addEventListener(name, fn) { this[name] = fn; },
    setAttribute(key, value) { this[key] = value; },
    getAttribute(key) { return this[key]; },
    removeAttribute(key) { delete this[key]; },
  });
  const list = {...listeners(), dataset:{history:'activity'},
    replaceChildren(...nodes) { this.nodes = nodes; }, querySelector() { return null; }};
  const search = {...listeners(), value:'', focus() { this.focused = true; }};
  const filters = ['users', 'keeps'].map(value => ({...listeners(), value, checked:false}));
  const all = listeners(), clear = listeners(), toggle = listeners(), submit = {}, status = {};
  const fields = {'[name=q]':search, '.keep-search-clear':clear, '.activity-filters a':all,
    '.activity-toggle':toggle, '[type=submit]':submit, '[role=status]':status};
  const form = {...listeners(), querySelector: key => fields[key], querySelectorAll: () => filters};
  const document = {body:{classList:{contains:()=>false}},getElementById:()=>null,
    querySelector: key => key === '.activity-tools' ? form : null,
    querySelectorAll: key => key === '[data-history]' ? [list] : []};
  const requests = [], urls = [];
  let queued;
  vm.runInNewContext(fs.readFileSync('static/keep-notifications.js', 'utf8'), {
    document, window:{addEventListener() {}}, URLSearchParams, AbortController,
    setTimeout: fn => { queued = fn; }, clearTimeout: () => { queued = null; },
    location:{protocol:'https:'}, history:{replaceState:(_, __, url) => urls.push(url)},
    fetch: (url, options) => new Promise(resolve => requests.push({url, options,
      finish: body => resolve({ok:!!body,text:async()=>body})})),
    DOMParser:class {
      parseFromString(body) { return {querySelector: () => typeof body === 'object' ? body : ({
        dataset:{history:'activity'}, children:[body], querySelectorAll:()=>[]
      })}; }
    }
  });
  return {search, filters, clear, all, toggle, status, list, urls, submit, requests, run:()=>queued()};
}

test('older activity appends only rows to the existing table and updates the pager', async () => {
  const f = activityFixture();
  const rows = ['recent'];
  f.list.hasAttribute = () => false;
  f.list.contains = () => true;
  f.list.querySelector = key => key === 'tbody' && {append: (...items) => rows.push(...items)};
  let pager;
  const link = {textContent:'Load older activity', href:'/settings/activity?before=2', setAttribute() {},
    parentElement:{replaceWith(node) { pager = node; }, remove() { pager = null; }}};
  for (const [i,more] of [{},null].entries()) {
    const pending = f.list.click({target:{closest:() => link}, preventDefault() {}});
    const children = ['older ' + i, 'delivery ' + i];
    f.requests[i].finish({dataset:{history:'activity'}, querySelectorAll:() => [],
      querySelector:key => key === 'tbody' ? {firstElementChild:children[0], children} : more});
    await pending;
    assert.equal(pager, more);
  }
  assert.deepEqual(rows, ['recent', 'older 0', 'delivery 0', 'older 1', 'delivery 1']);
});

test('activity combines categories and escapes values in a local URL without the old cursor', async () => {
  const f = activityFixture();
  f.search.value = '  50% & Jo  ';
  f.filters[0].value = '//other.example/?x&before=2#fragment';
  for (const filter of f.filters) { filter.checked = true; filter.change(); }
  const pending = f.run();
  const next = new URL(f.requests[0].url, 'https://keep.example.org');
  assert.equal(next.origin, 'https://keep.example.org');
  assert.equal(next.pathname, '/settings/activity');
  assert.deepEqual([...next.searchParams], [['q','50% & Jo'],['filter',f.filters[0].value],['filter','keeps']]);
  assert.equal(f.requests[0].options.headers['X-Keep-History'],'activity');
  f.requests[0].finish('matches');
  await pending;
  assert.equal(f.urls[0], next.pathname + next.search);
  f.all.click({preventDefault() {}});
  assert.ok(f.filters.every(filter => !filter.checked));
  assert.equal(f.search.value.trim(), '50% & Jo');
  f.clear.click();
  assert.equal(f.search.value, '');
  assert.ok(f.search.focused);
  assert.equal(f.all.href, '/settings/activity');
});

test('activity discards stale results and offers a retry after an error', async () => {
  const f = activityFixture();
  f.search.value = 'Film';
  f.search.input({});
  const old = f.run();
  f.search.value = 'Film club';
  f.search.input({});
  const latest = f.run();
  assert.equal(f.requests[0].options.signal.aborted, true);
  f.requests[1].finish('new');
  await latest;
  f.requests[0].finish('old');
  await old;
  assert.deepEqual(f.list.nodes, ['new']);
  assert.deepEqual(f.urls, ['/settings/activity?q=Film+club']);
  f.clear.click();
  const retry = f.run();
  f.requests[2].finish(null);
  await retry;
  assert.equal(f.submit.hidden,false);
  assert.match(f.status.textContent,/previous results/);
  assert.deepEqual(f.list.nodes, ['new']);
});

test('Users stack search, filter and actions at the same breakpoint, including 723px', () => {
  const css = fs.readFileSync('static/keep-admin.css', 'utf8');
  const rules = css.split('@media').find(rule => rule.includes('.admin-toolbar[data-users]'));
  assert.ok(rules);
  assert.ok(Number(rules.match(/max-width:\s*(\d+)px/)?.[1]) >= 723);
  assert.match(rules, /\.admin-toolbar\[data-users\]\s*\{[^}]*flex-direction:\s*column-reverse/);
  assert.match(rules, /\.admin-list-search\s*\{[^}]*width:\s*100%/);
  assert.match(rules, /\.user-filter\s*\{[^}]*width:\s*100%/);
  assert.match(rules, /\.admin-toolbar-actions\s*\{[^}]*display:\s*grid/);
});

test('Admin collapses overflowing links and restores focus after Escape or interrupted navigation', () => {
  const events = {};
  const link = {textContent:'General', focus() { document.activeElement = this; }};
  const links = {scrollWidth:800, contains: el => el === link};
  const attrs = {'aria-expanded':'false'};
  const toggle = {
    setAttribute(key, value) { attrs[key] = value; },
    getAttribute: key => attrs[key],
    addEventListener(name, handler) { events[name] = handler; },
    focus() { document.activeElement = this; }
  };
  const nav = {
    clientWidth:360, classList:{remove() {}, toggle() {}}, hasAttribute: () => false,
    querySelector: selector => ({'[aria-current="page"]':link, '#admin-sections':links, '.admin-section-toggle':toggle}[selector]),
    addEventListener(name, handler) { events[name] = handler; },
    contains: el => el === toggle || el === link
  };
  const document = {
    body:{classList:{contains: () => true}},
    querySelector: selector => selector === '.admin-nav' ? nav : null,
    querySelectorAll: () => [],
    addEventListener(name, handler) { events['document-' + name] = handler; }
  };
  const window = {addEventListener(name, handler) { events[name] = handler; }};
  vm.runInNewContext(fs.readFileSync('static/keep-admin-layout.js','utf8'), {document, window});
  assert.equal(toggle.hidden, false);
  assert.equal(toggle.textContent, 'General');
  events.click();
  assert.equal(attrs['aria-expanded'], 'true');
  events.keydown({key:'Escape', preventDefault() {}});
  assert.equal(attrs['aria-expanded'], 'false');
  assert.equal(document.activeElement, toggle);
  events.click();
  events['document-click']({target:link});
  assert.equal(attrs['aria-expanded'], 'true', 'keep the outgoing section covered while navigating');
  events.pagehide();
  assert.equal(attrs['aria-expanded'], 'false');
  events.click();
  events['document-click']({target:{}});
  assert.equal(attrs['aria-expanded'], 'false');
  events.click();
  link.focus();
  events['document-focusin']({target:{closest: () => ({addEventListener(name, handler) { events[name] = handler; }})}});
  assert.equal(attrs['aria-expanded'], 'false');
  events.close();
  assert.equal(document.activeElement, toggle);
  nav.clientWidth = 1000;
  events.resize();
  assert.equal(toggle.hidden, true);
  assert.equal(document.activeElement, link);
  links.scrollWidth = 180;
  nav.clientWidth = 360;
  events.resize();
  assert.equal(toggle.hidden, true, 'sections that fit stay visible by default');
  links.scrollWidth = 960;
  events.resize();
  assert.equal(toggle.hidden, false, 'a full section list uses the phone picker when it overflows');
});
