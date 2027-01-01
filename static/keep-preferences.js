/* Reuse the server's authenticated, CSRF-protected preferences form. */
(() => {
  const channels = new WeakMap();
  const secrets = new WeakMap();
  const sections = new WeakMap();
  function bind(container) {
    container.querySelectorAll('[data-preference-section]').forEach(section => {
      if (sections.has(section)) { sections.get(section)(); return; }
      const summary = section.querySelector('[data-selection-summary]');
      if (!summary) return;
      const sync = () => {
        const inputs = [...section.querySelectorAll('input[type="checkbox"]')];
        const selected = inputs.filter(input => input.checked).length;
        summary.textContent = !inputs.length ? 'None available' : !selected ? 'None selected' :
          selected === inputs.length && selected > 1 ? `All ${selected} selected` : `${selected} selected`;
      };
      sections.set(section, sync);
      section.addEventListener('change', sync);
      sync();
    });
    container.querySelectorAll('[data-notification-channel]').forEach(form => {
      if (channels.has(form)) { channels.get(form)(); return; }
      const toggle = form.querySelector('[data-channel-toggle]');
      const options = [...form.querySelectorAll('[data-channel-options]')];
      if (!toggle || !options.length) return;
      const sync = () => options.forEach(group => { group.disabled = !toggle.checked; });
      channels.set(form, sync);
      toggle.addEventListener('change', sync);
      // Disabled channel choices remain saved when the channel is turned off.
      form.addEventListener('formdata', event => {
        options.filter(group => group.disabled).forEach(group => {
          group.querySelectorAll('input[type="checkbox"]:checked').forEach(input => {
            if (input.name && !input.disabled) event.formData.append(input.name, input.value);
          });
        });
      });
      sync();
    });
    container.querySelectorAll('[data-secret-control]').forEach(control => {
      if (secrets.has(control)) { secrets.get(control)(); return; }
      const mode = control.querySelector('[data-secret-mode]');
      const replacement = control.querySelector('[data-secret-replacement]');
      const input = replacement?.querySelector('input');
      if (!mode || !replacement || !input) return;
      const sync = () => {
        replacement.hidden = mode.disabled || mode.value !== 'replace';
        input.disabled = replacement.hidden;
        if (replacement.hidden) input.value = '';
      };
      secrets.set(control, sync);
      mode.addEventListener('change', sync);
      sync();
    });
  }
  window.keepBindNotificationPreferences = bind;
  bind(document);
  window.addEventListener('pageshow', () => bind(document));
  const trigger = document.getElementById('preferences-open');
  const dialog = document.getElementById('preferences-dialog');
  if (!trigger || !dialog) return;
  const content = document.getElementById('preferences-content');
  const close = dialog.querySelector('.welcome-close');
  let generation = 0;
  let saving = false;
  let savedTheme = document.documentElement.dataset.theme || 'system';
  const controls = () => [...dialog.querySelectorAll('button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), summary')].filter(item => {
    const closed = item.closest('details:not([open])');
    return !item.closest('[hidden]') && (!closed || closed.querySelector('summary') === item);
  });
  const failure = message => {
    if (content.querySelector('form') && window.showToast) {
      window.showToast(message, 'error');
      return;
    }
    let error = content.querySelector('.request-error');
    if (!error) {
      error = document.createElement('p');
      error.className = 'error request-error';
      error.setAttribute('role', 'alert');
      content.prepend(error);
    }
    error.textContent = message;
    if (!content.querySelector('form')) {
      const retry = document.createElement('button');
      retry.type = 'button'; retry.className = 'dialog-retry'; retry.textContent = 'Try again';
      retry.addEventListener('click', () => { dialog.close(); trigger.click(); });
      error.append(retry);
    }
  };
  async function render(response, token) {
    if (!response.ok || new URL(response.url).pathname !== '/preferences') throw Error('Request failed');
    const html = await response.text();
    if (token !== generation || !dialog.open) return;
    content.innerHTML = html;
    if (!content.querySelector('form[data-notification-channel]')) throw Error('Missing form');
    bind(content);
    const error = content.querySelector('.error');
    if (error && window.showToast) {
      error.hidden = true;
      window.showToast(error.textContent.trim(), 'error');
    }
    return Boolean(content.querySelector('.notice'));
  }
  trigger.addEventListener('click', async event => {
    event.preventDefault();
    if (dialog.open) return;
    savedTheme = document.documentElement.dataset.theme || 'system';
    const token = ++generation;
    content.textContent = 'Loading preferences…';
    window.KeepLoading?.panel(content, 'preferences');
    dialog.showModal();
    document.documentElement.classList.add('preferences-open');
    document.getElementById('preferences-title').focus();
    try {
      await render(await fetch('/preferences?fragment=1', { credentials: 'same-origin' }), token);
    } catch (_) {
      if (token === generation && dialog.open) {
        content.textContent = '';
        failure('Could not load preferences. Check your connection and try again.');
      }
    }
  });
  content.addEventListener('submit', async event => {
    event.preventDefault();
    if (saving) return;
    const form = event.target;
    const address = form.getAttribute('data-address-form') !== null;
    const button = address ? (event.submitter || form.querySelector('button') ||
      [...form.elements].find(control => control.type === 'submit')) : form.querySelector('.save-button');
    const draft = new Map();
    if (address) {
      for (const input of content.querySelectorAll('.notification-preferences input')) {
        if (['radio', 'checkbox'].includes(input.type)) draft.set(input.name + ':' + input.value, input.checked);
      }
    }
    if (!button || button.disabled) return;
    // A named form control (including our hidden "action" field) shadows
    // HTMLFormElement properties. Read the attribute to keep this URL stable.
    const path = new URL(form.getAttribute('action') || '', window.location.href);
    if (path.origin !== window.location.origin || path.pathname !== '/preferences') {
      failure('Could not confirm the save. Please try again.');
      return;
    }
    path.searchParams.set('fragment', '1');
    const data = new FormData(form);
    const token = generation;
    const buttonLabel = button.textContent;
    const discarding = Boolean(form.querySelector('[name="action"][value="discard-pushover-test"]'));
    const testing = discarding || Boolean(form.querySelector('[name="action"][value="test-pushover"]'));
    saving = true;
    window.KeepLoading?.busy(button, true);
    button.disabled = true;
    button.textContent = address ? (data.get('action') === 'verify-address' ? 'Verifying…' :
      data.get('action') === 'cancel-address' ? 'Cancelling…' : 'Sending…') : discarding ? 'Updating…' : testing ? 'Sending…' : 'Saving…';
    try {
      const saved = await render(await fetch(`${path.pathname}${path.search}`, { method: 'POST', body: data, credentials: 'same-origin' }), token);
      if (address && token === generation && dialog.open) {
        for (const input of content.querySelectorAll('.notification-preferences input')) {
          const key = input.name + ':' + input.value;
          if (draft.has(key)) input.checked = draft.get(key);
        }
        bind(content);
        const focus = content.querySelector('[data-address-focus]');
        if (focus?.matches('[role="status"]')) {
          focus.focus({preventScroll: true});
          content.querySelector('.preference-address').scrollIntoView({block: 'start'});
        } else {
          (focus?.closest('details:not([open])') ? content.querySelector('.address-edit summary') : focus)?.focus();
        }
      } else if (saved && !testing) {
        const selectedTheme = content.querySelector('[name="theme_mode"]:checked')?.value;
        if (['system', 'light', 'dark'].includes(selectedTheme)) {
          savedTheme = selectedTheme;
          window.keepApplyTheme(selectedTheme);
        }
        dialog.close();
        showToast('Preferences saved');
      }
      else if (token === generation && dialog.open) document.getElementById('preferences-title').focus();
    } catch (_) {
      if (token === generation && dialog.open) failure('Could not confirm the save. Please try again.');
    } finally {
      saving = false;
      window.KeepLoading?.busy(button, false);
      button.disabled = false;
      button.textContent = buttonLabel;
    }
  });
  close.addEventListener('click', () => dialog.close());
  dialog.querySelector('.preferences-cancel').addEventListener('click', () => dialog.close());
  dialog.addEventListener('keydown', event => {
    if (event.key !== 'Tab') return;
    const items = controls(), first = items[0], last = items[items.length - 1];
    if (!first || !last) return;
    if (event.shiftKey && (document.activeElement === first || document.activeElement.id === 'preferences-title')) {
      event.preventDefault(); last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault(); first.focus();
    }
  });
  dialog.addEventListener('close', () => {
    if (dialog.open) return; // A retry can reopen before the close event runs.
    generation++;
    window.keepApplyTheme(savedTheme);
    document.documentElement.classList.remove('preferences-open');
    const account = document.getElementById('account-menu');
    account.querySelector('.account-toggle').focus({ preventScroll: true });
  });
})();
