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
    window.addEventListener('pageshow', () => { error.hidden = true; });
  };
  document.querySelectorAll('[data-delivery-review]').forEach(bindReview);
  document.querySelectorAll('[data-history]').forEach(list => {
    let loading = false;
    list.addEventListener('click', async event => {
      const link = event.target.closest('a[data-older]');
      if (!link || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      if (loading) return;
      loading = true;
      const label = link.textContent;
      link.textContent = 'Loading…';
      link.setAttribute('aria-disabled', 'true');
      try {
        const response = await fetch(link.href, {
          headers: { 'X-Keep-History': list.dataset.history }, redirect: 'error', cache: 'no-store'
        });
        if (!response.ok) throw new Error();
        const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
        const next = doc.querySelector('[data-history]');
        if (!next || next.dataset.history !== list.dataset.history) throw new Error();
        const first = next.firstElementChild;
        next.querySelectorAll('[data-delivery-review]').forEach(bindReview);
        const focus = document.activeElement === link;
        link.parentElement.replaceWith(...next.children);
        if (focus && first) {
          first.tabIndex = -1;
          first.focus({ preventScroll: true });
        }
      } catch {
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
