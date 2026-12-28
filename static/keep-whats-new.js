/* A meaningful release is shown once per user; any dismissal saves "seen". */
(() => {
  const dialog = document.getElementById('whats-new-dialog');
  if (!dialog) return;
  const trigger = document.getElementById('whats-new-open');
  let acknowledged = dialog.dataset.unread !== 'true';
  let manual = false;
  function openAnnouncement(fromButton) {
    if (dialog.open) return;
    manual = fromButton;
    dialog.showModal();
    dialog.scrollTop = 0;
    document.documentElement.classList.add('whats-new-open');
  }
  const close = dialog.querySelector('.welcome-close');
  const done = dialog.querySelector('.whats-new-done');
  const help = dialog.querySelector('.whats-new-help');
  const error = dialog.querySelector('.whats-new-error');
  let pending = false;
  const seen = async destination => {
    if (pending) return;
    if (acknowledged) {
      dialog.close();
      if (destination) window.location.assign(destination);
      return;
    }
    pending = true;
    close.disabled = done.disabled = true;
    window.KeepLoading?.busy(done, true);
    error.hidden = true;
    try {
      const response = await fetch('/api/announcements/seen', {
        method: 'POST', credentials: 'same-origin', keepalive: true,
        headers: {'Content-Type': 'application/json', 'X-CSRF-Token': dialog.dataset.csrf},
        body: JSON.stringify({version: dialog.dataset.version})
      });
      if (!response.ok || (await response.json()).status !== 'seen') throw new Error('Save failed');
      acknowledged = true;
      dialog.close();
      if (destination) window.location.assign(destination);
    } catch (_) {
      error.hidden = false;
    } finally {
      close.disabled = done.disabled = false;
      window.KeepLoading?.busy(done, false);
      pending = false;
    }
  };
  // A failed acknowledgement must not trap the user in a modal.
  function dismiss() {
    if (!pending && !error.hidden) return dialog.close();
    return seen();
  }
  close.addEventListener('click', dismiss);
  done.addEventListener('click', () => seen());
  help.addEventListener('click', event => {
    if (event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    return seen(help.href);
  });
  dialog.addEventListener('cancel', event => {
    event.preventDefault();
    return dismiss();
  });
  dialog.addEventListener('close', () => {
    if (dialog.open) return;
    document.documentElement.classList.remove('whats-new-open');
    if (manual) return trigger.focus({preventScroll:true});
    document.getElementById('account-menu')?.querySelector('.account-toggle')?.focus({preventScroll:true});
  });
  if (trigger) {
    trigger.hidden = false;
    trigger.addEventListener('click', () => openAnnouncement(true));
  }
  if (dialog.dataset.autoOpen === 'true') openAnnouncement(false);
})();
