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
  copy.hidden = false;
  copy.addEventListener('click', async () => {
    clearTimeout(reset);
    const selectCode = () => {
      code.focus({preventScroll: true});
      code.select();
      code.setSelectionRange(0, code.value.length);
    };
    let copied = false;
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(code.value);
        copied = true;
      } else {
        // LAN HTTP can lack the Clipboard API. Only copy the selected six characters.
        selectCode();
        copied = document.execCommand('copy');
      }
    } catch {
      // The browser can deny clipboard access. Leave a native selection for manual copy.
    }
    if (!copied) {
      code.parentElement.dataset.copy = 'manual';
      feedback.textContent = 'Select Copy on your device';
      selectCode();
      return;
    }
    if (document.activeElement === code) copy.focus({preventScroll: true});
    code.parentElement.dataset.copy = 'done';
    feedback.textContent = 'Copied';
    reset = setTimeout(() => {
      delete code.parentElement.dataset.copy;
      feedback.textContent = 'Copy code';
    }, 2200);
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
        const result = await fetch(form.action, {method: 'POST', body, redirect: 'error', cache: 'no-store'});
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
