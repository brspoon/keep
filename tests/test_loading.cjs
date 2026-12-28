const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

function fixture() {
  const events = {}, frames = [];
  const window = {addEventListener(name, callback) { events[name] = callback; }};
  const document = {createElement() {
    return {setAttribute(name, value) { this[name] = value; }};
  }};
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../static/keep-loading.js'), 'utf8'),
    {window, document, requestAnimationFrame: callback => frames.push(callback)});
  return {events, frames, loading:window.KeepLoading};
}

test('loading panels preserve accessible text and hide the decorative shapes', () => {
  const {loading} = fixture();
  for (const kind of ['details','status','preferences','seasons','criteria','endpoints']) {
    const host = {textContent:'Loading <name>…', replaceChildren(...nodes) { this.nodes = nodes; }};
    loading.panel(host, kind);
    const [label, shapes] = host.nodes;
    assert.equal(label.textContent, host.textContent);
    assert.equal(shapes['aria-hidden'], 'true');
    assert.ok(!shapes.innerHTML.includes('<name>'));
    assert.equal(shapes.innerHTML.match(/<svg /g).length, 1);
  }
});

test('only accepted same-window form posts keep the pending indicator until page restoration', () => {
  const {events, frames} = fixture();
  const states = [];
  const submitter = {classList:{toggle:(key,value) => states.push([key,value])}};
  const event = {submitter, target:{method:'post'}};
  events.submit({...event, target:{method:'dialog'}});
  events.submit({...event, target:{target:'_blank'}});
  events.submit({...event, submitter:null});
  assert.equal(frames.length, 0);
  events.submit(event);
  event.defaultPrevented = true;
  frames.shift()();
  assert.deepEqual(states, []);
  events.submit({...event, defaultPrevented:false});
  frames.shift()();
  events.pageshow();
  assert.deepEqual(states, [['loading-compact',true],['loading-compact',false]]);
});
