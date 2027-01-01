(() => {
  const root = document.querySelector('.keep-address');
  if (!root) return;
  const find = id => root.querySelector('#ka-' + id);
  const form = find('form'), edit = find('edit'), save = find('save'), test = find('test');
  const domain = find('domain'), result = find('result'), inputs = form.elements;
  const local = () => inputs.mode.value === 'local';
  const initial = !edit;
  const unchanged = () => {
    if (local()) return root.dataset.local === root.dataset.current;
    try {
      return new URL(domain.value).origin === root.dataset.current;
    } catch { return false; }
  };
  let checking, verified = '', reviewing = false;

  function message(text, status = '') {
    result.textContent = text;
    result.dataset.status = status;
    domain.setAttribute('aria-invalid', String(status === 'error' && !local()));
  }

  function controls() {
    const ready = local() || domain.value.trim();
    const direct = initial && local();
    test.hidden = local() && (initial || unchanged());
    test.disabled = !!checking || !ready;
    test.textContent = checking ? 'Testing…' : 'Test connection';
    save.disabled = !!checking || !ready || (!direct && (!verified || unchanged()));
  }

  function reset() {
    checking?.abort();
    checking = null;
    inputs.key.value = inputs.proof.value = verified = '';
    find('local').hidden = !local();
    find('public').hidden = domain.hidden = domain.disabled = local();
    message(local() ? '' : 'Test that the HTTPS address opens this Keep installation.');
    controls();
  }

  function editor(open) {
    form.reset();
    reviewing = false;
    find('fields').hidden = false;
    find('review').hidden = true;
    find('current').hidden = edit.hidden = open;
    form.hidden = !open;
    save.textContent = 'Review change';
    reset();
    (open ? form.querySelector('input:checked') : edit).focus();
  }

  async function check(returned) {
    reset();
    const controller = new AbortController();
    checking = controller;
    controls();
    const timeout = setTimeout(() => controller.abort(), 12000);
    const failed = 'Couldn’t verify this address. Check the domain, certificate and proxy settings.';
    async function requestCheck(action) {
      const data = new URLSearchParams(new FormData(form));
      data.set('action', action);
      const response = await fetch('/keep-address', {
        method: 'POST', body: data, signal: controller.signal, redirect: 'error'
      });
      const body = await response.json();
      if (!response.ok) throw new Error(body.error || failed);
      return body;
    }
    try {
      let key, proof;
      if (returned) {
        [key, proof] = returned;
      } else {
        const challenge = await requestCheck('test');
        if (checking !== controller) return;
        if (local()) {
          // Use a top-level navigation for the return from HTTPS to HTTP.
          location.assign(challenge.url);
          return;
        }
        key = challenge.key;
        const response = await fetch(challenge.url, {
          signal: controller.signal, credentials: 'omit', redirect: 'error',
          referrerPolicy: 'no-referrer', cache: 'no-store'
        });
        if (!response.ok) throw new Error(failed);
        proof = (await response.json()).proof;
      }
      if (checking !== controller) return;
      inputs.key.value = key;
      inputs.proof.value = proof;
      const confirmed = await requestCheck('verify');
      if (checking !== controller) return;
      verified = confirmed.target;
      message('This address reaches your Keep installation.', 'ok');
    } catch (error) {
      if (checking !== controller) return;
      const reason = error.constructor === Error ? error.message : failed;
      message(reason + (initial ? '' : ' Your current address is unchanged.'), 'error');
    } finally {
      clearTimeout(timeout);
      if (checking === controller) {
        checking = null;
        controls();
      }
    }
  }

  for (const button of root.querySelectorAll('[data-copy]')) {
    let timeout, attempt = 0;
    button.addEventListener('click', async () => {
      const current = ++attempt;
      const value = button.previousElementSibling;
      const feedback = button.parentElement.nextElementSibling;
      let copied = false;
      clearTimeout(timeout);
      feedback.textContent = '';
      try {
        await navigator.clipboard.writeText(value.textContent);
        copied = true;
      } catch {
        if (current !== attempt) return;
        const selection = window.getSelection();
        try {
          selection.selectAllChildren(value);
          copied = selection.toString() === value.textContent && document.execCommand('copy');
        } catch { /* Leave the address selected for manual copying. */ }
        if (copied) selection.removeAllRanges();
      }
      if (current !== attempt) return;
      button.toggleAttribute('data-copied', copied);
      feedback.classList.toggle('ka-confirmed', copied);
      if (copied) {
        feedback.textContent = 'Address copied.';
      } else {
        const shortcut = /Mac/.test(navigator.platform) ? '⌘C' : 'Ctrl+C';
        feedback.textContent = matchMedia('(pointer: coarse)').matches
          ? 'Touch and hold the address to copy it.' : 'Press ' + shortcut + ' to copy.';
      }
      timeout = setTimeout(() => {
        button.removeAttribute('data-copied');
        feedback.textContent = '';
      }, copied ? 1800 : 4000);
    });
  }

  form.addEventListener('input', reset);
  test.addEventListener('click', () => check());
  edit?.addEventListener('click', () => editor(true));
  find('cancel')?.addEventListener('click', () => editor(false));
  form.addEventListener('submit', event => {
    if (save.disabled) return event.preventDefault();
    if (!initial && !reviewing) {
      event.preventDefault();
      reviewing = true;
      find('fields').hidden = true;
      find('next').textContent = verified;
      find('review').hidden = false;
      save.textContent = save.dataset.confirm;
      save.focus();
    }
  });
  reset();
  const returned = /^#local-check=([\w-]{43})\.([\w-]{43})$/.exec(location.hash);
  if (edit && returned) {
    history.replaceState(null, '', location.pathname);
    editor(true);
    inputs.mode.value = 'local';
    check(returned.slice(1));
  }
})();
