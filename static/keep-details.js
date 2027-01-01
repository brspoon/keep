/* One title dialog shared by every browsing view. */
(() => {
  let dialog, content, opener, controller, generation = 0;
  let nextAction = null, forecastTimer;
  const seasonWaitMs = 500;

  const available = action => action?.isConnected && !action.disabled && !action.hidden;
  function addActions(card, pending = false) {
    // Use only this card's authorized actions, in the order shown on the card.
    if (!card) return;
    const actions = card.querySelectorAll(
      '.new-keep-button, .keep-manage-button, .season-manage-button, .delete-media-button'
    );
    const footer = document.createElement('div');
    footer.className = 'details-actions';
    for (const action of actions) {
      if (!available(action)) continue;
      const button = document.createElement('button');
      button.type = 'button';
      button.disabled = pending;
      button.textContent = action.textContent.trim();
      for (const attr of ['aria-label', 'aria-haspopup', 'aria-controls']) {
        const value = action.getAttribute(attr);
        if (value) button.setAttribute(attr, value);
      }
      button.addEventListener('click', () => {
        nextAction = action;
        dialog.close();
      });
      footer.append(button);
    }
    if (footer.children.length) content.append(footer);
  }

  function create() {
    dialog = document.createElement('dialog');
    dialog.className = 'title-details-dialog';
    dialog.setAttribute('aria-label', 'Title details');
    const close = document.createElement('button');
    close.type = 'button'; close.className = 'details-close';
    close.setAttribute('aria-label', 'Close title details'); close.textContent = '×';
    close.addEventListener('click', () => dialog.close());
    content = document.createElement('div'); content.className = 'details-content';
    dialog.append(close, content); document.body.append(dialog);
    dialog.addEventListener('keydown', event => {
      if (event.key !== 'Tab') return;
      const controls = [...dialog.querySelectorAll('button:not(:disabled), a[href], details:not([hidden]) > summary, .details-scroll[tabindex]')];
      const first = controls[0], last = controls[controls.length - 1];
      if (!controls.includes(document.activeElement) ||
          (event.shiftKey && document.activeElement === first) ||
          (!event.shiftKey && document.activeElement === last)) {
        event.preventDefault(); (event.shiftKey ? last : first)?.focus();
      }
    });
    dialog.addEventListener('click', event => { if (event.target === dialog) {
      const rect = dialog.getBoundingClientRect();
      if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) dialog.close();
    }});
    dialog.addEventListener('close', () => {
      // close events are queued. Ignore a prior close after a rapid reopen.
      if (dialog.open) return;
      generation++; controller?.abort();
      if (forecastTimer) clearTimeout(forecastTimer);
      document.documentElement.classList.remove('title-details-open');
      const action = nextAction;
      nextAction = null;
      if (available(action)) {
        // Let the existing dialog own focus and cancellation. For a temporary-only
        // account the second confirmation happens on the card itself.
        action.focus();
        if (action.dataset.confirming !== 'true') action.click();
      } else {
        opener?.focus({preventScroll:true});
      }
    });
  }
  async function markup(url, signal) {
    const response = await fetch(url, {credentials:'same-origin', priority:'high', signal});
    if (!response.ok || response.redirected) throw Error('Unavailable');
    return response.text();
  }
  function localizeDetails(host) {
    if (forecastTimer) clearTimeout(forecastTimer);
    window.KeepTime?.localize(host);
    const estimate = host.querySelector('time[data-local-time^="forecast"]');
    if (!estimate) return;
    const now = new Date(), eligible = new Date(estimate.dateTime);
    const condition = host.querySelector('[data-forecast-condition]');
    if (condition) condition.hidden = eligible <= now;
    if (eligible > now) {
      const midnight = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1);
      forecastTimer = setTimeout(() => localizeDetails(host), Math.min(midnight, eligible) - now + 25);
    }
  }
  async function loadStatus(host, token, signal, retryControl) {
    host.setAttribute('aria-busy', 'true');
    const pending = host.querySelector('[role="status"]');
    if (pending) window.KeepLoading?.panel(pending, 'status');
    // Give the forecast a short head start. Once Seasons is usable, never
    // insert a late result or a retry above it, even while it's expanded.
    const seasons = content.querySelector('.details-season-disclosure');
    let revealTimer;
    if (seasons && !retryControl && !content.querySelector('.details-state-badge.leaving')) {
      seasons.hidden = true;
      revealTimer = setTimeout(() => { seasons.hidden = false; }, seasonWaitMs);
    }
    try {
      const html = await markup(host.dataset.statusUrl, signal);
      if (token !== generation || !dialog.open) return;
      const restoreFocus = retryControl && document.activeElement === retryControl;
      host.innerHTML = html;
      const facts = host.querySelector('.details-facts');
      if (facts) host.parentElement.querySelector(':scope > .details-facts')?.replaceWith(facts);
      if (seasons?.hidden && host.querySelector('[data-leaving-forecast]')) {
        host.after(seasons);
      } else if (host.nextElementSibling) {
        // A retry without a season list is shown up front, next to the facts.
        host.parentElement.append(host);
      }
      localizeDetails(host);
      host.setAttribute('aria-busy', 'false');
      if (restoreFocus) { host.tabIndex = -1; host.focus({preventScroll:true}); }
    } catch (error) {
      if (token !== generation || error.name === 'AbortError' || !dialog.open) return;
      host.setAttribute('aria-busy', 'false');
      const status = document.createElement('p'); status.className = 'details-muted';
      status.setAttribute('role', 'alert');
      status.textContent = 'Keep status and watch history are currently unavailable.';
      const retry = document.createElement('button'); retry.type = 'button';
      retry.className = 'dialog-retry details-status-retry'; retry.textContent = 'Try again';
      retry.addEventListener('click', () => {
        retry.disabled = true;
        status.setAttribute('role', 'status'); status.textContent = 'Checking Keep status and watch history…';
        loadStatus(host, token, signal, retry);
      });
      const restoreFocus = retryControl && document.activeElement === retryControl;
      host.replaceChildren(status, retry);
      if (!seasons) content.querySelector('.details-facts')?.after(host);
      if (restoreFocus) retry.focus({preventScroll:true});
    } finally {
      if (revealTimer !== undefined) {
        clearTimeout(revealTimer);
        seasons.hidden = false;
      }
    }
  }
  async function load(button) {
    const token = ++generation;
    controller?.abort(); controller = new AbortController();
    const signal = controller.signal;
    content.replaceChildren();
    const card = button.closest('.card');
    const poster = card?.querySelector('img.poster');
    let image;
    if (poster && !poster.hidden) {
      image = document.createElement('img');
      image.className = 'details-poster'; image.alt = ''; image.src = poster.currentSrc || poster.src;
      image.addEventListener('error', () => { image?.remove(); image = null; }); content.append(image);
    }
    // The card's already-visible title and artwork open synchronously. Private
    // metadata is still fetched afresh after the server's current access checks.
    const copy = document.createElement('div'); copy.className = 'details-copy';
    const eyebrow = document.createElement('p'); eyebrow.className = 'details-eyebrow';
    const kind = card?.dataset?.kind;
    const year = card?.dataset?.year;
    eyebrow.textContent = [kind, year].filter(Boolean).join(' · ');
    const heading = document.createElement('h2'); heading.tabIndex = -1;
    heading.textContent = card?.querySelector('.title')?.textContent.trim() || 'Title details';
    const status = document.createElement('p'); status.className = 'details-muted';
    status.setAttribute('role', 'status'); status.textContent = 'Loading title details…';
    const body = document.createElement('div'); body.className = 'details-scroll';
    window.KeepLoading?.panel(status, 'details');
    body.append(status); copy.append(eyebrow, heading, body);
    content.append(copy);
    addActions(card, true);
    heading.focus({preventScroll:true});
    try {
      const url = button.dataset.detailsUrl;
      const html = await markup(url + (url.includes('?') ? '&' : '?') + 'view=core', signal);
      if (token !== generation || !dialog.open) return;
      const restoreHeadingFocus = document.activeElement === heading;
      content.innerHTML = html;
      localizeDetails(content);
      if (image) content.prepend(image);
      addActions(card);
      if (restoreHeadingFocus) content.querySelector('h2')?.focus({preventScroll:true});
      const live = content.querySelector('[data-status-url]');
      if (live) loadStatus(live, token, signal);
    } catch (error) {
      if (token !== generation || error.name === 'AbortError' || !dialog.open) return;
      status.textContent = 'Could not load this title. It may have moved, or the service may be unavailable.';
      status.setAttribute('role', 'alert');
      const retry = document.createElement('button'); retry.type = 'button'; retry.className = 'dialog-retry details-status-retry';
      retry.textContent = 'Try again'; retry.addEventListener('click', () => load(button)); body.append(retry);
    }
  }
  document.addEventListener('click', event => {
    const button = event.target.closest('[data-details-url]');
    if (!button) return;
    event.preventDefault();
    if (!dialog) create();
    nextAction = null;
    opener = button;
    dialog.scrollTop = 0;
    if (!dialog.open) dialog.showModal();
    document.documentElement.classList.add('title-details-open');
    load(button);
  });
})();
