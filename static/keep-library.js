(() => {
  const search = document.getElementById('media-search');
  const clear = document.getElementById('search-clear');
  const status = document.getElementById('search-status');
  const empty = document.getElementById('search-empty');
  const browseEmpty = document.getElementById('browse-empty');
  const view = document.querySelector('.media-view');
  const sectionNav = document.querySelector('.section-nav');
  const sectionLinks = [...document.querySelectorAll('.section-nav a')];
  const dialog = document.getElementById('delete-media-dialog');
  const confirm = dialog?.querySelector('.confirm-delete');
  const cancel = dialog?.querySelector('.delete-cancel');
  const close = dialog?.querySelector('.welcome-close');
  const error = dialog?.querySelector('.welcome-error');
  let opener = null, armed = false, timer = null, pending = false;
  const focusable = () => [...dialog.querySelectorAll('button:not(:disabled), [href], input:not(:disabled), [tabindex]:not([tabindex="-1"])')]
    .filter(element => !element.hidden && element.getClientRects().length);

  const filters = window.KeepLibraryFilters?.(() => {
    applySearch();
    window.KeepAlphabet?.refresh();
  });
  let appliedQuery;
  function applySearch() {
    appliedQuery = search.value;
    const match = filters?.predicate();
    const query = search.value.trim().toLocaleLowerCase();
    clear.hidden = !search.value;
    const filtering = Boolean(query || match);
    let matches = 0, total = 0;
    document.querySelectorAll('.media-view section').forEach(section => {
      let sectionMatches = 0, bytes = 0;
      const cards = [...section.querySelectorAll('.card')];
      cards.forEach(card => {
        const visible = (!match || match(card.dataset)) && (!query || `${card.dataset.title} ${card.dataset.year}`.toLocaleLowerCase().includes(query));
        // WebKit recalculates relationships on each hidden attribute change.
        card.classList.toggle('filtered-out', !visible);
        if (visible) {
          sectionMatches++;
          bytes += card.dataset.bytes ? Number(card.dataset.bytes) : NaN;
        }
      });
      section.hidden = sectionMatches === 0;
      sectionLinks.forEach(link => {
        if (link.getAttribute('href') === `#${section.id}`) link.hidden = section.hidden;
      });
      section.querySelector('.count').textContent = sectionMatches;
      window.KeepStorage?.heading(section, sectionMatches, bytes);
      total += bytes;
      matches += sectionMatches;
    });
    empty.hidden = !filtering || matches > 0;
    if (sectionNav) sectionNav.hidden = sectionLinks.every(link => link.hidden);
    if (browseEmpty) browseEmpty.hidden = filtering || matches > 0 || view?.dataset.libraryUnavailable === 'true';
    status.textContent = filtering ? `${matches} ${matches === 1 ? 'title' : 'titles'} found` : '';
    filters?.results(matches, total);
  }
  search?.addEventListener('input', applySearch);
  clear?.addEventListener('click', () => { search.value = ''; applySearch(); search.focus({preventScroll:true}); });
  if (search) {
    window.addEventListener('pageshow', () => {
      if (search.value !== appliedQuery) applySearch();
    });
    applySearch();
  }

  const sort = document.getElementById('library-sort');
  if (sort) {
    const feedback = document.getElementById('library-sort-status');
    const message = feedback.querySelector('span');
    const retry = document.getElementById('library-sort-retry');
    const loading = 'Loading Leaving estimates… The order may change as dates arrive.';
    const original = new Map([...view.querySelectorAll('.card')].map((card, i) => [card, i]));
    let dates = {}, loadedUntil = 0, activeRequest = null, notice = '';
    const byLeaving = () => sort.value === 'soonest' || sort.value === 'latest';
    function rank(card) {
      const {state, timestamp, mediaKey} = card.dataset;
      const time = timestamp ? Number(timestamp) : null;
      if (state === 'leaving') return [0, time];
      if (state === 'kept') return [time === null ? 3 : 2, time];
      return Number.isFinite(dates[mediaKey]) ? [1, dates[mediaKey]] : [4, null];
    }
    function arrange() {
      const alphabetical = sort.value === 'title';
      const showEstimates = byLeaving();
      const direction = sort.value === 'latest' ? -1 : 1;
      for (const grid of view.querySelectorAll('.grid')) {
        const cards = [...grid.querySelectorAll('.card')];
        for (const card of cards) {
          const label = card.querySelector('.library-estimate');
          if (!label) continue;
          const estimate = dates[card.dataset.mediaKey];
          // Toggling hidden on thousands of labels stalls WebKit. Empty labels take no space.
          const text = showEstimates && Number.isFinite(estimate)
            ? `May qualify ${window.KeepTime.format(estimate * 1000, 'day')}` : '';
          if (label.textContent !== text) label.textContent = text;
        }
        cards.sort((a, b) => {
          const tie = original.get(a) - original.get(b);
          if (alphabetical) return tie;
          if (!showEstimates) {
            const x = a.dataset.bytes, y = b.dataset.bytes;
            if (!x || !y) return Boolean(y) - Boolean(x) || tie;
            return (sort.value === 'large' ? y - x : x - y) || tie;
          }
          const [groupA, dateA] = rank(a), [groupB, dateB] = rank(b);
          if (groupA !== groupB) return groupA - groupB;
          if (dateA === null || dateB === null) return (dateA === null) - (dateB === null) || tie;
          return direction * (dateA - dateB) || tie;
        });
        if (cards.every((card, i) => grid.children[i] === card)) continue;
        const focused = grid.contains(document.activeElement) ? document.activeElement : null;
        for (const card of cards) grid.append(card);
        focused?.focus({preventScroll:true});
      }
      window.KeepAlphabet?.setEnabled(alphabetical);
    }
    function updateSort() {
      const fresh = Date.now() < loadedUntil;
      if (!fresh) dates = {};
      arrange();
      retry.hidden = true;
      message.textContent = '';
      window.KeepLoading?.busy(feedback, false);
      if (!byLeaving()) return;
      if (fresh) {
        message.textContent = notice;
        return;
      }
      if (!view.querySelector('.card[data-state=""]')) return;
      message.textContent = loading;
      window.KeepLoading?.busy(feedback, true);
      return loadDates();
    }

    async function loadDates() {
      if (activeRequest) return;
      const controller = new AbortController();
      activeRequest = controller;
      try {
        const started = Date.now();
        const deadline = started + 150000;
        for (let attempt = 0; Date.now() < deadline; attempt++) {
          if (controller.signal.aborted) return;
          const response = await fetch('/api/library/forecasts', {
            signal:controller.signal, cache:'no-store', priority:byLeaving() ? 'auto' : 'low'
          });
          if (!response.ok) throw new Error();
          const result = await response.json();
          if (controller.signal.aborted) return;
          if (result.state === 'pending' || result.state === 'busy') {
            // Check promptly while the user is waiting, then back off for long jobs.
            if (!byLeaving() && (result.state === 'busy' || document.hidden)) return;
            if (byLeaving() && Date.now() - started >= 5000 && message.textContent === loading) {
              message.textContent = 'Still checking estimates. You can browse while titles update.';
            }
            const delay = result.state === 'busy' ? 2000 : Math.min(2000, 250 * (1 + Math.floor(attempt / 4)));
            await new Promise(resolve => setTimeout(resolve, delay));
            continue;
          }
          if (!['ready', 'partial'].includes(result.state)) throw new Error();
          dates = result.dates;
          loadedUntil = Date.now() + 60000;
          notice = result.state === 'partial' ? 'Some Leaving estimates are unavailable.' : '';
          if (byLeaving()) {
            arrange();
            message.textContent = notice;
          }
          return;
        }
        throw new Error();
      } catch {
        if (!controller.signal.aborted && byLeaving()) {
          message.textContent = 'Couldn’t load Leaving estimates.';
          retry.hidden = false;
        }
      } finally {
        if (activeRequest === controller) {
          activeRequest = null;
          window.KeepLoading?.busy(feedback, false);
        }
      }
    }
    retry.addEventListener('click', () => {
      const trigger = sort.closest('.keep-select')?.querySelector('.keep-select-trigger') || sort;
      trigger.focus({preventScroll:true});
      return updateSort();
    });
    sort.addEventListener('change', updateSort);
    // The server already renders title order. A restored non-default sort
    // still needs to run, including refreshes of time-sensitive estimates.
    window.addEventListener('pageshow', event => {
      if (sort.value !== 'title' || event.persisted) return updateSort();
    });
    window.addEventListener('pagehide', () => {
      activeRequest?.abort();
      activeRequest = null;
      window.KeepLoading?.busy(feedback, false);
    });
    // Let the grid paint before starting optional work. A sort can take over
    // an in-flight lookup without launching a second job or moving titles early.
    requestAnimationFrame(() => requestAnimationFrame(() => {
      if (!document.hidden && sort.value === 'title' && Date.now() >= loadedUntil &&
          view.querySelector('.card[data-state=""]')) loadDates();
    }));
  }

  function resetConfirmation() {
    clearTimeout(timer); armed = false;
    if (confirm) { confirm.textContent = 'Delete'; confirm.disabled = false; }
  }
  function dismiss() { if (!pending) dialog.close(); }
  document.querySelectorAll('.delete-media-button').forEach(button => button.addEventListener('click', () => {
    opener = button; resetConfirmation(); error.hidden = true; error.textContent = '';
    dialog.querySelector('h2').textContent = `Delete ${button.dataset.title}?`;
    dialog.querySelector('[data-delete-library]').textContent = button.dataset.libraryName;
    dialog.showModal(); confirm.focus();
  }));
  confirm?.addEventListener('click', async () => {
    if (!opener || pending) return;
    if (!armed) {
      armed = true; confirm.textContent = 'Delete forever?';
      timer = setTimeout(resetConfirmation, 4000); return;
    }
    clearTimeout(timer); pending = true; confirm.disabled = true; cancel.disabled = true; close.disabled = true;
    confirm.textContent = 'Deleting…'; error.hidden = true;
    window.KeepLoading?.busy(confirm, true);
    try {
      const response = await fetch('/api/library/delete', {method:'POST', credentials:'same-origin',
        headers:{'Content-Type':'application/json','X-CSRF-Token':dialog.dataset.csrf},
        body:JSON.stringify({service:opener.dataset.service,itemId:Number(opener.dataset.itemId),libraryKey:opener.dataset.libraryKey})});
      const result = await response.json().catch(() => ({error:'Could not confirm deletion. Reload the library to check its current state.'}));
      if (!response.ok || result.status !== 'deleted') throw new Error(result.error || 'Could not confirm deletion. Reload the library to check its current state.');
      const card = opener.closest('.card'), section = opener.closest('section');
      const nextFocus = card.nextElementSibling?.querySelector('.delete-media-button') || card.previousElementSibling?.querySelector('.delete-media-button');
      card.remove();
      const remaining = section.querySelectorAll('.card').length;
      section.querySelector('.count').textContent = remaining;
      window.showToast?.(`${result.title} deleted`); dialog.close(); applySearch();
      (nextFocus || search)?.focus({preventScroll:true});
    } catch (failure) { error.textContent = failure.message; error.hidden = false; resetConfirmation(); }
    finally {
      window.KeepLoading?.busy(confirm, false);
      pending = false; cancel.disabled = false; close.disabled = false;
    }
  });
  cancel?.addEventListener('click', dismiss); close?.addEventListener('click', dismiss);
  dialog?.addEventListener('cancel', event => { if (pending) event.preventDefault(); });
  dialog?.addEventListener('keydown', event => {
    if (event.key !== 'Tab') return;
    const controls = focusable();
    if (!controls.length) return;
    if (event.shiftKey && document.activeElement === controls[0]) {
      event.preventDefault(); controls.at(-1).focus();
    } else if (!event.shiftKey && document.activeElement === controls.at(-1)) {
      event.preventDefault(); controls[0].focus();
    }
  });
  dialog?.addEventListener('close', () => {
    resetConfirmation();
    if (opener?.isConnected) opener.focus({preventScroll:true});
  });

})();
