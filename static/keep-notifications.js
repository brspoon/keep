/* Native form submissions preserve the ordinary settings redirects and CSRF checks. */
(() => {
  const isNotifications = document.body.classList.contains('notifications-ui') ||
    Boolean(document.querySelector?.('[data-history="activity"]'));
  const showError = message => {
    if (!isNotifications || !message || typeof window.showToast !== 'function') return false;
    window.showToast(message, 'error');
    return true;
  };
  const errorNotice = isNotifications && document.getElementById('settings-error-notice');
  if (errorNotice && showError(errorNotice.textContent.trim())) errorNotice.hidden = true;

  document.querySelectorAll('details.notification-provider').forEach(provider => {
    // Reveal invalid controls before the browser tries to focus them.
    provider.addEventListener('invalid', () => { provider.open = true; }, true);
  });
  document.querySelectorAll('.notification-owner-preferences').forEach(form => {
    const group = form.querySelector('#push-collections');
    const error = group.querySelector('#push-collections-error');
    const validate = () => {
      const missing = form.querySelector('[data-channel-toggle]').checked &&
        !group.querySelector('input:checked');
      const kind = missing && (form.querySelector('[data-collection-event="keep"]:checked') ||
        form.querySelector('[data-collection-event="media"]:checked'))?.dataset.collectionEvent;
      error.hidden = !kind || typeof window.showToast === 'function';
      error.textContent = kind ? error.dataset[kind] : '';
      if (kind) group.setAttribute('aria-invalid', 'true');
      else group.removeAttribute('aria-invalid');
      return !kind;
    };
    form.addEventListener('change', () => { if (!error.hidden || group.getAttribute?.('aria-invalid') === 'true') validate(); });
    form.addEventListener('submit', event => {
      if (validate()) return;
      event.preventDefault();
      const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
      showError(error.textContent);
      group.scrollIntoView({ behavior: reduced ? 'instant' : 'smooth', block: 'center' });
      group.querySelector('input')?.focus({ preventScroll: true });
    }, true);
  });
  document.querySelectorAll('.subscriptions').forEach(form => {
    const topics = [...form.querySelectorAll('input[name="collection_id"]')];
    const error = form.querySelector('.subscription-error');
    const validate = () => {
      const valid = topics.some(input => !input.disabled && input.checked);
      if (valid) form.removeAttribute?.('aria-invalid');
      else form.setAttribute?.('aria-invalid', 'true');
      form.classList.toggle('invalid', !valid);
      if (error) error.hidden = valid || typeof window.showToast === 'function';
      return valid;
    };
    topics.forEach(input => input.addEventListener('change', () => { if (form.getAttribute?.('aria-invalid') === 'true' || form.classList.contains?.('invalid')) validate(); }));
    // Validate before the shared Save handler records a pending submission.
    form.addEventListener('submit', event => {
      if (validate()) return;
      event.preventDefault();
      showError(error?.textContent?.trim() || 'Choose at least one email topic.');
      const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
      (form.scrollIntoView ? form : error)?.scrollIntoView({ behavior: reduced ? 'instant' : 'smooth', block: 'center' });
      topics.find(input => !input.disabled)?.focus({ preventScroll: true });
    }, true);
  });
  document.querySelectorAll('[data-secret-control]').forEach(control => {
    const mode = control.querySelector('[data-secret-mode]');
    const replacement = control.querySelector('[data-secret-replacement]');
    const input = replacement?.querySelector('input');
    if (!mode || !replacement || !input) return;
    const sync = () => {
      replacement.hidden = mode.disabled || mode.value !== 'replace';
      input.disabled = replacement.hidden;
      if (replacement.hidden) input.value = '';
    };
    mode.addEventListener('change', sync);
    window.addEventListener('pageshow', sync);
    sync();
  });
  const bindReview = form => {
    const confirm = form.querySelector('[data-review-confirm]');
    const retry = form.querySelector('[data-review-retry]');
    const error = form.querySelector('.notification-review-error');
    if (!confirm || !retry || !error) return;
    confirm.addEventListener('change', () => { if (confirm.checked) error.hidden = true; });
    form.addEventListener('submit', event => {
      if (event.submitter !== retry || confirm.checked) return;
      event.preventDefault();
      error.hidden = false;
      showError(error.textContent?.trim() || 'Confirm the possible duplicate before resending.');
      confirm.focus({ preventScroll: true });
    });
  };
  window.addEventListener('pageshow', () => {
    document.querySelectorAll('[data-delivery-review]').forEach(form => {
      const error = form.querySelector('.notification-review-error');
      if (error) error.hidden = true;
    });
  });
  document.querySelectorAll('[data-delivery-review]').forEach(bindReview);
  const historyPage = async (url, history, signal) => {
    const response = await fetch(url, {
      headers: { 'X-Keep-History': history }, redirect: 'error', cache: 'no-store', signal
    });
    if (!response.ok) throw new Error();
    const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
    const next = doc.querySelector('[data-history]');
    if (!next || next.dataset.history !== history) throw new Error();
    window.KeepTime?.localize(next);
    return next;
  };
  const bindActivity = (form, list) => {
    const search = form.querySelector('[name=q]');
    const clear = form.querySelector('.keep-search-clear');
    const filters = [...form.querySelectorAll('[name=filter]')];
    const all = form.querySelector('.activity-filters a');
    const toggle = form.querySelector('.activity-toggle');
    const status = form.querySelector('[role=status]');
    const summary = document.querySelector('[data-activity-summary]');
    const submit = form.querySelector('[type=submit]');
    let timer, current;
    const sync = () => {
      const selected = filters.filter(input => input.checked);
      const params = new URLSearchParams();
      if (search.value.trim()) params.set('q', search.value.trim());
      clear.hidden = !search.value;
      all.href = '/settings/activity' + (params.toString() ? '?' + params : '');
      if (selected.length) all.removeAttribute('aria-current');
      else all.setAttribute('aria-current', 'true');
      toggle.textContent = selected.length ? 'Filters (' + selected.length + ')' : 'Filters';
      for (const input of selected) params.append('filter', input.value);
      return '/settings/activity' + (params.toString() ? '?' + params : '');
    };
    const refresh = (delay = 0) => {
      clearTimeout(timer);
      current?.abort();
      const controller = new AbortController();
      current = controller;
      const url = sync();
      list.setAttribute('aria-busy', 'true');
      timer = setTimeout(async () => {
        try {
          const next = await historyPage(url, 'activity', controller.signal);
          if (controller.signal.aborted) return;
          next.querySelectorAll('[data-delivery-review]').forEach(bindReview);
          list.replaceChildren(...next.children);
          if (summary) summary.hidden = filters.every(input => input.checked === (input.value === 'review'));
          if (location.protocol === 'https:' || location.protocol === 'http:') {
            history.replaceState(history.state, '', url);
          }
          status.textContent = list.querySelector('.empty')?.textContent || 'Activity updated.';
          submit.hidden = true;
        } catch {
          if (controller.signal.aborted) return;
          submit.hidden = false;
          const message = 'Could not refresh activity. Showing previous results. Select Search to retry.';
          if (!showError(message)) status.textContent = message;
        } finally {
          if (!controller.signal.aborted) list.removeAttribute('aria-busy');
        }
      }, delay);
    };
    toggle.addEventListener('click', () => {
      toggle.setAttribute('aria-expanded', String(toggle.getAttribute('aria-expanded') !== 'true'));
    });
    form.addEventListener('submit', event => { event.preventDefault(); refresh(); });
    search.addEventListener('input', event => { if (!event.isComposing) refresh(220); });
    clear.addEventListener('click', () => { search.value = ''; search.focus(); refresh(); });
    filters.forEach(input => input.addEventListener('change', () => refresh()));
    all.addEventListener('click', event => {
      if (event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
      event.preventDefault();
      filters.forEach(input => { input.checked = false; });
      refresh();
    });
    sync();
    submit.hidden = true;
    toggle.hidden = false;
  };

  document.querySelectorAll('[data-history]').forEach(list => {
    const form = list.dataset.history === 'activity' && document.querySelector('.activity-tools');
    if (form) bindActivity(form, list);
    let loading = false;
    list.addEventListener('click', async event => {
      const link = event.target.closest('a[data-older]');
      if (!link || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      if (loading || list.hasAttribute('aria-busy')) return;
      loading = true;
      const label = link.textContent;
      link.textContent = 'Loading…';
      link.setAttribute('aria-disabled', 'true');
      try {
        const next = await historyPage(link.href, list.dataset.history);
        if (!list.contains(link)) return;
        next.querySelectorAll('[data-delivery-review]').forEach(bindReview);
        const focus = document.activeElement === link;
        let first = next.firstElementChild;
        if (list.dataset.history === 'activity') {
          // Keep a single table and header as older pages arrive.
          const rows = next.querySelector('tbody');
          first = rows?.firstElementChild;
          if (rows) list.querySelector('tbody').append(...rows.children);
          const more = next.querySelector('.history-more');
          if (more) link.parentElement.replaceWith(more);
          else link.parentElement.remove();
        } else {
          link.parentElement.replaceWith(...next.children);
        }
        if (focus && first) {
          first.tabIndex = -1;
          first.focus({ preventScroll: true });
        }
      } catch {
        if (!list.contains(link)) return;
        link.textContent = label;
        link.removeAttribute('aria-disabled');
        const message = 'Could not load older entries. Please try again.';
        if (window.showToast) window.showToast(message, 'error');
        else link.textContent = message;
      } finally {
        loading = false;
      }
    });
  });
  document.querySelectorAll('[data-notification-test]').forEach(form => {
    const button = form.querySelector('button[type="submit"]');
    if (!button) return;
    const label = button.textContent;
    const disabled = button.disabled;
    let submitting = false;
    form.addEventListener('submit', event => {
      if (submitting || disabled) { event.preventDefault(); return; }
      submitting = true;
      button.disabled = true;
      button.textContent = 'Sending…';
    });
    window.addEventListener('pageshow', () => {
      submitting = false;
      button.disabled = disabled;
      button.textContent = label;
    });
  });
})();
