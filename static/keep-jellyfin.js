// A native submit checks approval again and exchanges the secret on the server.
(() => {
  const picker = document.getElementById('collection-picker');
  if (picker) {
    const update = () => {
      const count = picker.querySelectorAll('input[name="collection"]:checked').length;
      document.getElementById('selection-count').textContent = count + ' selected';
      picker.querySelector('button').disabled = count === 0;
    };
    picker.addEventListener('change', update);
    window.addEventListener('pageshow', update);
    update();
    return;
  }
  const address = document.getElementById('jellyfin-url');
  if (address) {
    const syncAddress = () => {
      address.required = address.form.elements.provider.value === 'jellyfin';
      address.disabled = !address.required;
    };
    address.form.addEventListener('change', syncAddress);
    window.addEventListener('pageshow', syncAddress);
    syncAddress();
    return;
  }
  const form = document.getElementById('quick-form');
  if (!form) return;
  const copy = document.getElementById('copy-quick-code');
  const code = document.getElementById('quick-code');
  const feedback = document.getElementById('quick-copy-status');
  let reset;
  const resetCopy = () => {
    delete code.parentElement.dataset.copy;
    feedback.textContent = 'Copy code';
  };
  code.addEventListener('blur', resetCopy);
  copy.hidden = false;
  copy.addEventListener('click', async () => {
    clearTimeout(reset);
    let copied = false;
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(code.value);
        copied = true;
      }
    } catch {
      // Some browsers expose the Clipboard API but reject writes in embedded pages.
    }
    if (!copied) {
      // Also works on LAN HTTP. Limit the native copy command to the displayed code.
      code.focus({preventScroll: true});
      code.select();
      code.setSelectionRange(0, code.value.length);
      try {
        copied = document.activeElement === code && code.selectionStart === 0 &&
          code.selectionEnd === code.value.length && document.execCommand('copy');
      } catch {
        // Leave the code selected for a manual copy.
      }
    }
    if (!copied) {
      code.parentElement.dataset.copy = 'manual';
      const shortcut = navigator.platform?.startsWith('Mac') ? '⌘C' : 'Ctrl+C';
      feedback.textContent = matchMedia('(pointer: coarse)').matches
        ? 'Touch and hold the code' : `Press ${shortcut} to copy`;
      return;
    }
    if (document.activeElement === code) {
      code.setSelectionRange(0, 0);
      copy.focus({preventScroll: true});
    }
    code.parentElement.dataset.copy = 'done';
    feedback.textContent = 'Copied';
    reset = setTimeout(resetCopy, 2200);
  });

  const passwordMethod = document.getElementById('password-method');
  const status = document.getElementById('quick-status');
  const deadline = Date.now() + 5 * 60 * 1000;
  let submitted = false;
  document.addEventListener('submit', () => { submitted = true; });
  async function poll() {
    if (submitted) return;
    if (Date.now() >= deadline) {
      status.textContent = 'Check approval manually or start again for a new code.';
      return;
    }
    if (!passwordMethod.checked && !document.hidden) {
      const body = new FormData(form);
      body.set('action', 'poll');
      try {
        // The hidden "action" field shadows form.action.
        const result = await fetch(form.getAttribute('action'), {method: 'POST', body, redirect: 'error', cache: 'no-store'});
        if (submitted) return;
        if (result.status === 200 && !passwordMethod.checked) {
          form.requestSubmit(form.querySelector('button'));
          return;
        }
        if (!result.ok) {
          status.textContent = 'Approval couldn’t be confirmed. Check manually or use your password.';
          return;
        }
      } catch {
        status.textContent = 'Connection interrupted. Check approval when you’re back online.';
        return;
      }
    }
    setTimeout(poll, 4000);
  }
  setTimeout(poll, 4000);
})();
