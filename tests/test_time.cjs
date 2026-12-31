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

test('Leaving estimates use the local calendar across midnight, the cutoff and both DST changes', () => {
  const prior = process.env.TZ;
  try {
    process.env.TZ = 'America/Chicago';
    let now = '2026-12-30T21:00:00Z';
    class Clock extends Date { constructor(...args) { super(...(args.length ? args : [now])); } }
    const window = {};
    const time = {dateTime:'2026-12-31T20:22:47Z', dataset:{localTime:'forecast'},
      setAttribute(key, value) { this[key] = value; }};
    const document = {querySelectorAll:() => [time]};
    vm.runInNewContext(script, {window, document, Date:Clock, Intl});
    assert.equal(time.textContent, 'tomorrow');
    assert.match(time['aria-label'], /tomorrow, .*2:22:47 PM CST/);
    for (const [instant, label] of [['2026-12-31T05:59:59Z','tomorrow'],
      ['2026-12-31T06:00:00Z','later today'], ['2026-12-31T20:22:46Z','later today'],
      ['2026-12-31T20:22:47Z','now'], ['2027-01-01T00:00:00Z','now']]) {
      now = instant;
      window.KeepTime.localize(document);
      assert.equal(time.textContent, label);
    }
    for (const style of ['forecast','forecast-date']) {
      time.dataset.localTime = style;
      now = '2026-11-01T05:01:00Z';
      time.dateTime = '2026-11-02T05:55:00Z'; // Same 25-hour day.
      window.KeepTime.localize(document);
      assert.equal(time.textContent, 'later today');
      time.dateTime = '2026-11-02T06:02:00Z';
      window.KeepTime.localize(document);
      assert.equal(time.textContent, 'tomorrow');
      now = '2026-03-08T05:50:00Z';
      time.dateTime = '2026-03-09T05:05:00Z'; // Two dates ahead in under 24 h.
      window.KeepTime.localize(document);
      assert.equal(time.textContent, style === 'forecast' ? 'in 2 days' : 'on March 9, 2026');
    }
    time.dataset.localTime = 'forecast';
    time.dataset.longLabel = 'in about 1 year';
    time.dateTime = '2027-03-09T05:05:00Z';
    window.KeepTime.localize(document);
    assert.equal(time.textContent, time.dataset.longLabel);
  } finally {
    if (prior === undefined) delete process.env.TZ;
    else process.env.TZ = prior;
  }
});
