/* Filter the already authorized grid. Only explicit choices start metadata lookups. */
window.KeepLibraryFilters = (applySearch) => {
  const get = id => document.getElementById(id);
  const panel = get('filters'), toggle = get('filter'), applied = get('applied');
  const clearApplied = get('clear-applied');
  const shade = get('shade');
  const feedback = get('filter-feedback'), retry = get('filter-retry');
  const small = matchMedia('(max-width:760px)');
  const reduced = matchMedia('(prefers-reduced-motion: reduce)');
  const states = [...get('states').querySelectorAll('button')];
  const resolutions = [...get('res').querySelectorAll('button')];
  const groups = [...states, ...resolutions];
  const pressed = button => button.getAttribute('aria-pressed') === 'true';
  const set = (button, value) => button.setAttribute('aria-pressed', String(value));
  const checked = id => Boolean(get(id)?.checked);
  const value = id => get(id).value;
  const data = new Map();
  const needed = key => key === 'resolution' ? resolutions.some(pressed) : checked(key);
  let invalid = false;

  async function load(key) {
    const entry = {pending: true, values: {}, controller: new AbortController()};
    data.set(key, entry);
    try {
      const started = Date.now();
      // Check fast watch lookups promptly, then back off for longer histories.
      let interval = 100;
      while (Date.now() - started < 180000 && data.get(key) === entry) {
        const response = await fetch('/api/library/filters/' + key,
          {cache:'no-store', signal:entry.controller.signal});
        if (!response.ok || response.redirected) throw new Error();
        const result = await response.json();
        if (result.state === 'pending') {
          const delay = key !== 'resolution' && Date.now() - started < 5000 ? interval : 1250;
          await new Promise(resolve => setTimeout(resolve, delay));
          interval = Math.min(interval + 150, 600);
          continue;
        }
        if (!['ready', 'partial'].includes(result.state) || !result.values) throw new Error();
        entry.values = result.values;
        entry.partial = result.state === 'partial';
        return;
      }
      throw new Error();
    } catch {
      entry.partial = true;
    } finally {
      entry.pending = false;
      if (data.get(key) === entry && needed(key)) {
        // If a notice changes the sheet height, keep the last checkbox in
        // view without pulling someone back down after they've scrolled away.
        const body = panel.querySelector('.filter-body');
        const atEnd = !shade.hidden && (checked('unseen') || checked('personal')) &&
          body.scrollHeight - body.scrollTop - body.clientHeight < 44;
        applySearch();
        if (atEnd) body.scrollTop = body.scrollHeight;
      }
    }
  }

  function metadata() {
    const notices = [], missing = [];
    for (const [key, label] of [['unseen','watch history'], ['personal','your watch status'], ['resolution','resolutions']]) {
      const entry = data.get(key);
      if (!needed(key)) {
        if (entry && (entry.pending || key !== 'resolution')) {
          data.delete(key);
          entry.controller.abort();
        }
        continue;
      }
      if (!entry) load(key);
      if (data.get(key).pending) notices.push('Checking ' + label + '…');
      else if (entry.partial) missing.push(label);
    }
    const pendingCount = notices.length;
    if (missing.length) notices.push('Some titles were excluded because ' + missing.join(' and ') +
      ' could not be verified.');
    if (states.slice(1).some(pressed) && document.querySelector('[data-status-unavailable]')) {
      notices.push('Status is unavailable. Reload to try again.');
    }
    // The mobile results button already announces a pending lookup.
    feedback.classList.toggle('progress-only', notices.length === pendingCount);
    window.KeepLoading?.busy(feedback, pendingCount > 0);
    feedback.hidden = !notices.length;
    feedback.querySelector('span').textContent = notices.join(' ');
    retry.hidden = !missing.length;
  }

  // Do calendar arithmetic on the viewer's year/month/day. A day need not
  // contain 24 hours, and a date input has no time zone to convert.
  function calendarDay(date) {
    return new Date(Date.UTC(date.getFullYear(), date.getMonth(), date.getDate()));
  }
  function addedDay(value) {
    if (!value || /^\d{4}-\d\d-\d\d$/.test(value)) return value;
    const day = calendarDay(new Date(value));
    return Number.isFinite(day.getTime()) ? day.toISOString().slice(0, 10) : '';
  }
  function dates() {
    const choice = value('added');
    if (!choice) return [];
    if (choice === 'range') return [value('from'), value('to')];
    const date = calendarDay(new Date());
    const stamp = () => date.toISOString().slice(0, 10);
    if (choice === '30' || choice === '90') {
      const today = stamp();
      date.setUTCDate(date.getUTCDate() - Number(choice) + 1);
      return [stamp(), today];
    }
    // Clamp month ends, then exclude the anniversary itself for "older than".
    const day = date.getUTCDate();
    date.setUTCMonth(date.getUTCMonth() - ({'6m':6,'1y':12,'2y':24})[choice] + 1, 0);
    date.setUTCDate(Math.min(day, date.getUTCDate()) - 1);
    return ['', stamp()];
  }

  function predicate() {
    const low = value('min'), high = value('max'), [from, to] = dates();
    const sizeError = !get('min').validity.valid || !get('max').validity.valid ||
      Boolean(low && high && Number(low) > Number(high));
    const dateError = value('added') === 'range' && (!get('from').validity.valid ||
      !get('to').validity.valid || Boolean(from && to && from > to));
    get('size-error').hidden = !sizeError;
    get('date-error').hidden = !dateError;
    invalid = sizeError || dateError;
    const status = states.slice(1).filter(pressed).map(b => b.value);
    const bins = resolutions.filter(pressed).map(b => b.value);
    const mine = checked('mine'), unseen = checked('unseen'), personal = checked('personal');
    metadata();
    if (invalid) return () => false;
    if (!low && !high && !from && !to && !mine && !unseen && !personal && !status.length && !bins.length) return null;
    const min = Number(low) * 1024 ** 3, max = high ? Number(high) * 1024 ** 3 : Infinity;
    return row => {
      if ((low || high) && (!row.bytes || !(row.bytes >= min && row.bytes <= max))) return false;
      if (from || to) {
        const added = addedDay(row.added);
        if (!added || (from && added < from) || (to && added > to)) return false;
      }
      if (status.length && (row.statusUnavailable || !status.includes(row.state || 'neither'))) return false;
      if (mine && row.requested !== 'true') return false;
      if (personal && data.get('personal').values[row.mediaKey] !== true) return false;
      if (unseen && data.get('unseen').values[row.mediaKey] !== true) return false;
      return !bins.length || bins.some(bin => data.get('resolution').values[row.mediaKey]?.includes(bin));
    };
  }

  function results(count, bytes) {
    const button = get('show-results');
    const pending = [...data.values()].some(entry => entry.pending);
    button.disabled = invalid || pending;
    window.KeepLoading?.busy(button, pending && !invalid);
    button.textContent = invalid ? 'Check filters' : pending ? 'Checking…' :
      'Show ' + count + (count === 1 ? ' title' : ' titles');
    if (!button.disabled && count) {
      const total = document.createElement('span');
      total.textContent = window.KeepStorage.format(bytes);
      button.append(total);
    }
    if (pending || invalid) {
      get('search-empty').hidden = true;
      get('search-status').textContent = '';
    }
  }

  function summary() {
    const chips = [], low = value('min'), high = value('max');
    if (low || high) chips.push([low && high ? low + '–' + high + ' GB' :
      low ? low + ' GB and up' : 'Up to ' + high + ' GB', () => { get('min').value = get('max').value = ''; }]);
    for (const button of groups) {
      if (pressed(button) && button.value !== 'all') chips.push([button.textContent, () => set(button,false)]);
    }
    if (value('added')) {
      const range = value('added') === 'range' && (value('from') || value('to'));
      const text = range ? (value('from') || 'Any date') + ' – ' + (value('to') || 'Any date') :
        get('added').selectedOptions[0].textContent;
      chips.push([text, () => { get('added').value = ''; }]);
    }
    for (const [id,label] of [['mine','Requested by me'], ['personal','Not watched by me'], ['unseen','Never watched']]) {
      if (checked(id)) chips.push([label, () => { get(id).checked = false; }]);
    }
    toggle.querySelector('span').textContent = 'Filters' + (chips.length ? ' (' + chips.length + ')' : '');
    toggle.classList.toggle('on', Boolean(chips.length));
    applied.hidden = !panel.hidden || !chips.length;
    get('clear-desk').disabled = get('clear-phone').disabled = !chips.length && !invalid;
    if (applied.hidden) {
      applied.replaceChildren(clearApplied);
      return;
    }
    const tags = chips.map(([label, remove], i) => {
      const button = document.createElement('button'), x = document.createElement('span');
      button.textContent = label;
      button.setAttribute('aria-label', 'Remove ' + label);
      button.className = 'tag';
      x.textContent = '×';
      x.setAttribute('aria-hidden', 'true');
      button.append(x);
      button.onclick = () => {
        remove();
        update();
        (applied.hidden ? toggle : applied.children[i]).focus({preventScroll:true});
      };
      return button;
    });
    applied.replaceChildren(...tags, clearApplied);
  }

  let motion;
  function slide(direction) {
    // Hold the last frame until we hide the sheet, even if onfinish runs late.
    const timing = {duration:220, easing:'ease-out', direction, fill:'both'};
    return {
      panel: panel.animate([{transform:'translateY(100%)'}, {transform:'translateY(0)'}], timing),
      shade: shade.animate([{opacity:0}, {opacity:1}], timing)
    };
  }

  function dismiss() {
    if (!motion || reduced.matches) return setOpen(false);
    if (motion.closing) return;
    // Reverse an interrupted entrance in place. Reversing an already finished
    // animation can briefly seek to the wrong end in WebKit.
    if (motion.panel.playState === 'finished') {
      motion.panel.cancel();
      motion.shade.cancel();
      motion = slide('reverse');
    } else {
      motion.panel.reverse();
      motion.shade.reverse();
    }
    motion.closing = true;
    motion.panel.onfinish = () => setOpen(false);
  }

  function setOpen(open) {
    const wasSheet = !shade.hidden;
    if (motion) {
      motion.panel.onfinish = null;
      motion.panel.cancel();
      motion.shade.cancel();
      motion = null;
    }
    panel.hidden = !open;
    const sheet = small.matches && open;
    shade.hidden = !sheet;
    document.body.classList.toggle('sheet', sheet);
    const rail = document.querySelector('.alphabet-side-navigation');
    if (rail) rail.inert = open;
    get(open ? 'filter-actions' : 'filter-summary').append(get('search-status'));
    panel.setAttribute('role', sheet ? 'dialog' : 'region');
    if (sheet) panel.setAttribute('aria-modal', 'true');
    else panel.removeAttribute('aria-modal');
    if (sheet) panel.querySelector('.sheet-foot').before(feedback);
    else panel.before(feedback);
    for (const node of document.querySelectorAll('header,.page-heading,.library-warning,.browse-controls,#library-sort-status,.media-view,#search-empty,.skip-link,#back-to-top')) {
      node.inert = sheet;
    }
    toggle.setAttribute('aria-expanded', String(open));
    summary();
    if (open) panel.querySelector('.filter-body').scrollTop = 0;
    if (sheet && !reduced.matches && panel.animate) motion = slide('normal');
    if (sheet) get('dismiss').focus({preventScroll:true});
    else if (!open || wasSheet) toggle.focus({preventScroll:true});
    if (open && !sheet && panel.getBoundingClientRect().top < 55) {
      window.scrollTo(0, scrollY + panel.getBoundingClientRect().top - 82);
    }
  }

  function update() {
    set(states[0], !states.slice(1).some(pressed));
    panel.querySelector('.dates').hidden = value('added') !== 'range';
    applySearch();
    summary();
  }

  function resetFilters() {
    for (const button of groups) set(button,false);
    for (const id of ['min','max','added','from','to']) get(id).value = '';
    for (const box of panel.querySelectorAll('input[type=checkbox]')) box.checked = false;
    update();
  }

  for (const button of groups) button.onclick = () => {
    if (button.value === 'all') states.forEach(el => set(el,false));
    else set(button,!pressed(button));
    if (states.slice(1).every(pressed)) states.slice(1).forEach(el => set(el,false));
    update();
  };
  for (const input of panel.querySelectorAll('input')) input.addEventListener('input', update);
  get('added').onchange = update;
  toggle.onclick = () => panel.hidden ? setOpen(true) : dismiss();
  for (const id of ['shade','show-results','dismiss']) get(id).onclick = dismiss;
  for (const id of ['clear-desk','clear-phone']) get(id).onclick = resetFilters;
  clearApplied.onclick = () => { resetFilters(); toggle.focus({preventScroll:true}); };
  retry.onclick = () => {
    for (const [key, entry] of data) if (entry.partial) data.delete(key);
    update();
  };
  small.addEventListener('change', () => {
    if (!panel.hidden) setOpen(!motion?.closing);
  });
  document.addEventListener('keydown', event => {
    if (panel.hidden || document.querySelector('dialog[open]')) return;
    if (event.key === 'Escape') dismiss();
    if (event.key === 'Tab' && small.matches) {
      const visible = [...panel.querySelectorAll('button,input,select')].filter(el => el.offsetWidth && !el.disabled);
      if (event.shiftKey && document.activeElement === visible[0]) {
        event.preventDefault();
        visible.at(-1).focus();
      } else if (!event.shiftKey && document.activeElement === visible.at(-1)) {
        event.preventDefault();
        visible[0].focus();
      }
    }
  });
  window.addEventListener('pageshow', event => {
    if (event.persisted) {
      for (const entry of data.values()) entry.controller.abort();
      data.clear();
      update();
    }
  });
  summary();
  return {predicate, results};
};
