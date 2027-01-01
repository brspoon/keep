const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const code = fs.readFileSync(path.join(__dirname, '../static/keep-jellyfin.js'), 'utf8');

function setup(reply, clipboard, legacy = () => false, {platform = 'MacIntel', touch = false} = {}) {
  const calls = [], timers = [], events = {};
  const button = {};
  // The hidden input named "action" shadows HTMLFormElement.action in browsers.
  const form = {action: {value: 'check'}, querySelector: () => button,
    getAttribute: name => name === 'action' ? '/setup/jellyfin' : null,
    requestSubmit(submitter) { assert.equal(submitter, button); calls.push('submit'); }};
  const passwordMethod = {checked: false}, status = {};
  const display = {value: '032189', parentElement: {dataset: {}}, select() {},
    focus() { document.activeElement = this; },
    addEventListener: (key, cb) => events[key] = cb,
    setSelectionRange(a, b) {
      this.selectionStart = a;
      this.selectionEnd = b;
      this.selection = this.value.slice(a, b);
    }};
  const copy = {addEventListener: (key, cb) => events[key] = cb,
    focus() { document.activeElement = this; events.blur(); }};
  const feedback = {};
  const elements = {'quick-form': form, 'password-method': passwordMethod, 'quick-status': status,
    'copy-quick-code': copy, 'quick-code': display, 'quick-copy-status': feedback};
  const document = {execCommand: legacy, getElementById: id => elements[id], addEventListener: (k, cb) => events[k] = cb};
  vm.runInNewContext(code, {
    document, navigator: {clipboard, platform}, matchMedia: query => ({matches: touch && query === '(pointer: coarse)'}),
    clearTimeout() {}, setTimeout: cb => timers.push(cb),
    FormData: class extends Map { constructor(source) { super(); assert.equal(source, form); } },
    fetch: async (url, init) => {
      assert.equal(url, '/setup/jellyfin');
      assert.equal(init.method, 'POST');
      assert.equal(init.redirect, 'error');
      calls.push(init.body.get('action'));
      return reply();
    },
  });
  return {calls, timers, events, passwordMethod, status, display, feedback};
}

test('only Jellyfin approval causes an automatic submission', async () => {
  let status = 204;
  const page = setup(() => ({ok: true, status}));
  await page.timers.shift()();
  assert.deepEqual(page.calls, ['poll']);
  status = 200;
  await page.timers.shift()();
  assert.deepEqual(page.calls, ['poll', 'poll', 'submit']);
  assert.equal(page.timers.length, 0);
});

test('choosing password sign-in while polling prevents an automatic submission', async () => {
  const page = setup(() => { page.passwordMethod.checked = true; return {ok: true, status: 200}; });
  await page.timers.shift()();
  await page.timers.shift()();
  assert.deepEqual(page.calls, ['poll']);
  page.events.submit();
  await page.timers.shift()();
  assert.equal(page.timers.length, 0);
});

test('switching back to Quick Connect resumes the original approval check', async () => {
  const page = setup(() => ({ok: true, status: 200}));
  page.passwordMethod.checked = true;
  await page.timers.shift()();
  assert.deepEqual(page.calls, []);
  page.passwordMethod.checked = false;
  await page.timers.shift()();
  assert.deepEqual(page.calls, ['poll', 'submit']);
});

test('expired approvals or connection loss leave manual sign-in available', async () => {
  for (const reply of [() => ({ok: false, status: 409}), () => { throw Error(); }]) {
    const page = setup(reply);
    await page.timers.shift()();
    assert.deepEqual(page.calls, ['poll']);
    assert.match(page.status.textContent, /manual|online/);
    assert.equal(page.timers.length, 0);
  }
});

test('only the Jellyfin choice requires and submits the server address', () => {
  const provider = {value: 'plex'};
  let change;
  const address = {form: {elements: {provider}, addEventListener: (_, cb) => { change = cb; }}};
  vm.runInNewContext(code, {window: {addEventListener() {}}, document: {getElementById: id => id === 'jellyfin-url' ? address : null}});
  assert.equal(address.disabled, true);
  provider.value = 'jellyfin';
  change();
  assert.equal(address.disabled, false);
  assert.equal(address.required, true);
  provider.value = 'plex';
  change();
  assert.equal(address.required, false);
});

test('copy uses only the displayed code, retains its leading zero and leaves approval alone', async () => {
  const writes = [];
  const page = setup(null, {writeText: text => writes.push(text)});
  assert.deepEqual(writes, []);
  await page.events.click();
  assert.deepEqual(writes, ['032189']);
  assert.equal(page.feedback.textContent, 'Copied');
  assert.deepEqual(page.calls, []);
  page.timers.pop()();
  assert.equal(page.feedback.textContent, 'Copy code');
});

test('LAN-only clipboard fallback copies a selected code on a user click', async () => {
  const page = setup(null, undefined, action => action === 'copy' && page.display.selection === '032189');
  await page.events.click();
  assert.equal(page.feedback.textContent, 'Copied');
  assert.equal(page.display.selection, '');
  assert.deepEqual(page.calls, []);
});

test('a rejected clipboard write also tries copying the selected code', async () => {
  const clipboard = {writeText: async () => { throw Error('denied'); }};
  const page = setup(null, clipboard, action => action === 'copy' && page.display.selection === '032189');
  await page.events.click();
  assert.equal(page.feedback.textContent, 'Copied');
  assert.equal(page.display.parentElement.dataset.copy, 'done');
  assert.deepEqual(page.calls, []);
});

test('manual copy keeps the code selected and gives a device-specific instruction until blur', async () => {
  for (const [device, hint] of [[{}, 'Press ⌘C to copy'], [{platform: 'Win32'}, 'Press Ctrl+C to copy'],
                                [{touch: true}, 'Touch and hold the code']]) {
    const page = setup(null, {writeText() { throw Error('denied'); }}, () => false, device);
    await page.events.click();
    assert.equal(page.display.selection, '032189');
    assert.equal(page.feedback.textContent, hint);
    assert.equal(page.display.parentElement.dataset.copy, 'manual');
    page.events.blur();
    assert.equal(page.feedback.textContent, 'Copy code');
    assert.equal(page.display.parentElement.dataset.copy, undefined);
    assert.deepEqual(page.calls, []);
  }
});

test('manual copy also works when neither clipboard API is available', async () => {
  const page = setup(null, undefined, () => { throw Error('unsupported'); });
  await page.events.click();
  assert.equal(page.display.selection, '032189');
  assert.equal(page.feedback.textContent, 'Press ⌘C to copy');
});

test('collection selection enables verification and reflects restored form state', () => {
  let count = 0;
  const events = {}, status = {}, button = {};
  const picker = {
    addEventListener(name, fn) { events[name] = fn; },
    querySelectorAll: () => ({length: count}),
    querySelector: () => button,
  };
  vm.runInNewContext(code, {
    window: {addEventListener(name, fn) { events[name] = fn; }},
    document: {getElementById: id => id === 'collection-picker' ? picker : status},
  });
  assert.equal(button.disabled, true);
  count = 2;
  events.change();
  assert.equal(button.disabled, false);
  assert.equal(status.textContent, '2 selected');
  count = 0;
  events.pageshow();
  assert.equal(button.disabled, true);
});
