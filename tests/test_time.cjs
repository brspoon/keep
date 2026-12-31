const {test} = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const script = fs.readFileSync('static/keep-time.js', 'utf8');

function viewer(timeZone, locale = 'en-US') {
  const window = {};
  const intl = timeZone && {DateTimeFormat: function(_, options) {
    return new Intl.DateTimeFormat(locale, {...options, timeZone});
  }};
  vm.runInNewContext(script, {window, Intl:intl, document:{querySelectorAll:() => [], createElement:() => ({})}});
  return window.KeepTime;
}

test('the same instant can fall on different local dates, but calendar dates stay fixed', () => {
  const chicago = viewer('America/Chicago');
  const london = viewer('Europe/London', 'en-GB');
  const instant = '2026-01-01T02:10:00Z';
  assert.equal(chicago.format(instant, 'date'), 'December 31, 2025');
  assert.equal(london.format(instant, 'date'), '1 January 2026');
  assert.equal(chicago.format('2026-01-01'), '2026-01-01');
  assert.equal(chicago.format('invalid'), '');
  assert.equal(viewer(null).format(instant), '2026-01-01 02:10:00 UTC');
});

test('use the offset of each event across the skipped and repeated hours', () => {
  const {format} = viewer('America/Chicago');
  assert.match(format('2026-03-08T07:59:00Z'), /1:59 AM CST$/);
  assert.match(format('2026-03-08T08:00:00Z'), /3:00 AM CDT$/);
  assert.match(format('2026-11-01T06:30:00Z'), /1:30 AM CDT$/);
  assert.match(format('2026-11-01T07:30:00Z'), /1:30 AM CST$/);
});

test('activity shows the date and precise local time while relative labels retain their tooltips', () => {
  const {localize} = viewer('America/Chicago');
  const dateTime = '2026-03-08T08:00:12+00:00';
  const exact = 'Mar 8, 2026, 3:00:12 AM CDT';
  const activity = {dataset:{localTime:'activity'}, dateTime,
    replaceChildren(...nodes) { this.nodes = nodes; }};
  const relative = {dataset:{localTime:'relative'}, dateTime, textContent:'1 hr ago',
    setAttribute(name, value) { this[name] = value; }};
  const root = {querySelectorAll:() => [activity, relative]};
  localize(root);
  localize(root);
  assert.equal(activity.title, exact);
  assert.deepEqual(activity.nodes, ['Mar 8, 2026 ', {className:'activity-clock', textContent:'3:00:12 AM CDT'}]);
  viewer(null).localize({querySelectorAll:() => [activity]});
  assert.equal(activity.textContent, '2026-03-08 08:00:12 UTC');
  assert.equal(relative.textContent, '1 hr ago');
  assert.equal(relative.title, exact);
  assert.equal(relative['aria-label'], '1 hr ago, ' + exact);
  assert.equal(relative.dateTime, dateTime);
});
