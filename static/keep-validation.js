/* Delegate so refreshed user cards and the Preferences dialog behave like full pages. */
(() => {
  const marked = new WeakMap();
  const visibleControl = field => field.closest('.keep-select')?.querySelector('.keep-select-trigger') || field;

  function clear(target) {
    target.removeAttribute('aria-invalid');
    target.removeAttribute('data-validation-error');
    marked.delete(target);
  }

  function mark(target, corrected) {
    target.setAttribute('aria-invalid', 'true');
    target.setAttribute('data-validation-error', '');
    marked.set(target, corrected);
  }

  function report(target, message) {
    for (let parent = target.parentElement; parent; parent = parent.parentElement) {
      if (parent.tagName === 'DETAILS') parent.open = true;
    }
    const focus = target.matches('fieldset,form,div,label')
      ? target.querySelector('input:enabled:not([type=hidden]),button:enabled,select:enabled') : target;
    if (focus) visibleControl(focus).focus();
    else target.scrollIntoView({block:'center'});
    // Wait for newly opened disclosures to lay out before positioning focus.
    requestAnimationFrame(() => {
      if (target.isConnected && marked.has(target)) {
        const section = target.closest('.preference-section');
        // On small screens a long event list can extend past both edges when centered.
        const block = section && section.offsetHeight > window.innerHeight ? 'start' : 'center';
        (section || focus || target).scrollIntoView({block});
      }
    });
    window.showToast(message, 'error');
  }

  function recheck(event) {
    const form = event.target.form || event.target.closest('form');
    if (!form) return;
    for (const target of [form, ...form.querySelectorAll('[data-validation-error]')]) {
      const corrected = marked.get(target);
      if (corrected && (target.matches(':disabled') || corrected(event.target))) clear(target);
    }
  }
  for (const name of ['input', 'change']) document.addEventListener(name, recheck);
  document.addEventListener('reset', event => {
    for (const target of [event.target, ...event.target.querySelectorAll('[data-validation-error]')]) {
      if (marked.has(target)) clear(target);
    }
  }, true);

  // Browsers emit one invalid event per control. Announce just the first.
  let pending = false;
  document.addEventListener('invalid', event => {
    const field = event.target;
    if (!field.form || !window.showToast) return;
    event.preventDefault();
    const target = field.type === 'radio' ? field.closest('fieldset') || field : visibleControl(field);
    mark(target, () => field.validity.valid || field.matches(':disabled'));
    if (pending) return;
    pending = true;
    const message = field.validationMessage;
    queueMicrotask(() => {
      pending = false;
      if (target.isConnected && marked.has(target)) report(target, message);
    });
  }, true);

  function problems(form, submitter) {
    const errors = [];
    const check = (target, valid, message) => {
      if (target && !valid()) errors.push({target, valid, message});
    };
    const find = selector => form.querySelector(selector);
    const has = selector => Boolean(find(selector));
    const email = find('input[type=email][name=email]');
    if (form.matches('.local-fields, .add-form')) {
      check(email, () => /^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email.value.trim()), 'Enter a valid email address.');
    }
    if (form.matches('.local-fields')) {
      const group = find('[data-local-libraries]');
      const manage = find('[name="can_delete_media"]');
      const override = find('[name="can_delete_any"]');
      const link = find('[name="seerr_id"]');
      const valid = () => !manage?.checked || override?.checked || !!link?.value;
      const message = find('[data-requester-warning]')?.textContent;
      const selected = () => has('[name="library_key"]:checked');
      check(group, selected, 'Select at least one library for this user.');
      if (selected()) check(group, () => !manage?.checked || has('[data-managed]:checked'),
        'Select a Plex library mapped to Radarr or Sonarr, or turn off Manage Library access.');
      check(link && visibleControl(link), valid, message);
      check(override?.closest('label'), valid, message);
    }
    const password = find('[name="password"]');
    const confirm = find('[name="confirm_password"]');
    if (confirm && password) check(confirm, () => password.value === confirm.value, 'Passwords must match.');
    for (const input of form.querySelectorAll('input[required][type=text], input[required]:not([type])')) {
      check(input, () => !!input.value.trim(), 'Enter a value for this field.');
    }
    for (const port of form.querySelectorAll('.connection-port input:enabled, #SMTP_PORT:enabled')) {
      check(port, () => !port.value || (+port.value >= 1 && +port.value <= 65535), 'Enter a port from 1 to 65535.');
    }
    for (const host of form.querySelectorAll('[data-service-address] input[name$="_host"]:not([readonly])')) {
      const address = host.closest('[data-service-address]');
      const port = address.querySelector('input[name$="_port"]');
      const path = address.querySelector('input[name$="_path"]');
      check(host, () => {
        const value = host.value.trim();
        if (!value) return true;
        if (/[\\\s/@?#]/.test(value)) return false;
        if (!value.includes(':')) return true;
        try { return new URL('http://' + (value.startsWith('[') ? value : '[' + value + ']')).hostname.endsWith(']'); }
        catch { return false; }
      }, 'Enter a hostname or IP address without a port or path.');
      check(port, () => !host.value.trim() || !!port.value.trim(), 'Enter a port for this host.');
      check(path, () => !host.value.trim() || !/[?#\\\s]/.test(path.value.trim()), 'Enter a base path without spaces, a query or a fragment.');
    }
    const sender = find('[name="SMTP_FROM"]:not([readonly])');
    check(sender, () => !sender.value.trim() || /^[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+$/.test(sender.value.trim()), 'Enter a valid sender email address.');
    const smtp = find('[name="SMTP_HOST"]:not([readonly])');
    check(smtp, () => !smtp.value.trim() || /^[A-Za-z0-9.:-]+$/.test(smtp.value.trim()), 'Enter a valid SMTP hostname.');
    const machine = find('[name="PLEX_MACHINE_IDENTIFIER"]:not([readonly])');
    check(machine, () => !!machine.value.trim(), 'Enter a Plex machine identifier.');
    const scopes = find('[name="scope"]')?.closest('fieldset');
    check(scopes, () => has('[name="scope"]:checked'), 'Select at least one allowed operation.');
    if (form.matches('.notification-preferences')) {
      const enabled = () => has('[name="receive_email"]:checked');
      const events = find('.notification-events');
      check(events, () => !enabled() || has('[name="email_event"]:checked'),
        'Select at least one event or turn off email notifications.');
      const media = () => !events || has('[name="email_event"][value="MEDIA_ADDED_TO_COLLECTION"]:checked, [name="email_event"][value="MEDIA_ABOUT_TO_BE_HANDLED"]:checked');
      check(find('[id$="email-topics"]'), () => !enabled() || !media() || has('[name="collection_id"]:checked'),
        'Select at least one collection or turn off email delivery.');
    }
    const push = () => has('[name="receive_pushover"]:checked');
    if (form.matches('.notification-owner-preferences')) {
      const key = find('[name="user_key"]');
      const mode = find('[name="key_mode"]');
      check(mode && mode.value === 'clear' ? visibleControl(mode) : key, () => !push() || has('[name="key_mode"] option:checked[value="keep"]') ||
        (has('[name="key_mode"] option:checked[value="replace"]') && !!key.value.trim()),
        'Choose a user key or turn off Pushover.');
      check(find('#push-events'), () => !push() || has('[name="pushover_event"]:checked:not([value="INCLUDE_OWN_KEEPS"])'),
        'Select at least one notification event or turn off Pushover.');
    }
    const retry = find('[data-review-confirm]');
    if (submitter?.matches('[data-review-retry]')) {
      check(retry?.closest('label'), () => retry.checked, 'Confirm the possible duplicate before resending.');
    }
    return errors;
  }

  document.addEventListener('submit', event => {
    const form = event.target;
    if (event.defaultPrevented || form.noValidate || event.submitter?.formNoValidate) return;
    const errors = problems(form, event.submitter);
    if (!errors.length) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    for (const {target, valid} of errors) mark(target, valid);
    report(errors[0].target, errors[0].message);
  }, true);

  // Server-only errors such as an account already in use are cleared on edit.
  for (const field of document.querySelectorAll('[data-server-invalid]')) {
    const target = visibleControl(field);
    if (target !== field) field.removeAttribute('aria-invalid');
    mark(target, changed => changed === field || field.contains(changed));
    const editor = field.closest('.user-editor[hidden]');
    if (editor) editor.closest('.user-card, .recipient-row')?.querySelector('[data-user-toggle]')?.click();
  }
})();
