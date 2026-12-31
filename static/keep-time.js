/* Format instants at the point of display. The browser chooses the locale,
   time zone and offset for the event, including daylight saving changes. */
(() => {
  'use strict';
  const day = {year:'numeric', month:'short', day:'numeric'};
  const clock = {hour:'numeric', minute:'2-digit', timeZoneName:'short'};
  const stamp = {...day, ...clock};
  const styles = {
    day, date:{...day, month:'long'}, compact:{dateStyle:'medium', timeStyle:'short'},
    stamp, exact:{...stamp, second:'2-digit'}, clock:{...clock, second:'2-digit'}
  };
  const formats = new Map();
  function format(value, style = 'stamp') {
    if (value == null || value === '') return '';
    if (typeof value === 'string' && /^\d{4}-\d\d-\d\d$/.test(value)) return value;
    const date = value instanceof Date ? value : new Date(value);
    if (!Number.isFinite(date.getTime())) return '';
    try {
      if (!formats.has(style)) formats.set(style, new Intl.DateTimeFormat(undefined, styles[style]));
      return formats.get(style).format(date);
    } catch (_) {
      return date.toISOString().slice(0, 19).replace('T', ' ') + ' UTC';
    }
  }

  function localize(root) {
    for (const time of root.querySelectorAll('time[data-local-time]')) {
      const exact = format(time.dateTime, 'exact');
      if (!exact) continue;
      const style = time.dataset.localTime;
      time.title = exact;
      if (style === 'relative') {
        time.setAttribute('aria-label', time.textContent + ', ' + exact);
      } else if (style === 'activity') {
        const date = format(time.dateTime, 'day');
        const localClock = format(time.dateTime, 'clock');
        // If Intl is unavailable both formats return the same UTC timestamp.
        if (date === localClock) {
          time.textContent = exact;
          continue;
        }
        const span = document.createElement('span');
        span.className = 'activity-clock';
        span.textContent = localClock;
        time.replaceChildren(date + ' ', span);
      } else {
        time.textContent = style === 'exact' ? exact : format(time.dateTime, style);
      }
    }
  }

  window.KeepTime = {format, localize};
  localize(document);
})();
