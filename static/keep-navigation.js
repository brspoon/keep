/* Full document navigation with immediate feedback and per-view restoration. */
(() => {
  const reset = () => {
    document.documentElement.classList.remove('navigation-pending');
    document.querySelectorAll('[data-pending]').forEach(link => link.removeAttribute('data-pending'));
  };
  const controls = document.querySelector('.browse-controls') || document.querySelector('.section-nav');
  const links = document.querySelector('.browse-controls .section-nav');
  const tools = document.querySelector('.browse-controls .media-search');
  // Inline shortcuts give their space back to search. If they wrap above it,
  // use that row for the result count so the Kept switch stays in place.
  if (controls?.dataset?.kept !== undefined && links && links.childElementCount > 1) {
    const measureLinks = () => {
      // Measure the full row even when resizing with a filter already applied.
      const hidden = [links, ...links.children].filter(node => node.hidden);
      controls.removeAttribute('data-wrapped-links');
      controls.style.setProperty('--kept-links-space', '100%');
      hidden.forEach(node => { node.hidden = false; });
      const row = links.getBoundingClientRect();
      const search = tools.getBoundingClientRect();
      const wrapped = Math.abs(row.top - search.top) > 1;
      controls.style.setProperty('--kept-links-space', (wrapped ? 0 : search.left - row.left) + 'px');
      if (wrapped) {
        const inset = parseFloat(getComputedStyle(links).paddingBottom);
        controls.style.setProperty('--kept-links-height', `${row.height - inset}px`);
      }
      hidden.forEach(node => { node.hidden = true; });
      controls.toggleAttribute('data-wrapped-links', wrapped);
    };
    measureLinks();
    window.addEventListener('resize', measureLinks);
  }
  const resize = () => {
    if (!controls) return;
    // On short screens the wrapper has no box. Measure its rows there so
    // switching to links alone doesn't make the toolbar immediately stick again.
    const height = getComputedStyle(controls).display === 'contents'
      ? (links?.getBoundingClientRect().height || 0) + (tools?.getBoundingClientRect().height || 0)
      : controls.getBoundingClientRect().height;
    const scrollAway = height > window.innerHeight / 4;
    controls.toggleAttribute('data-scroll-away', scrollAway);
    const sticky = scrollAway ? links : controls;
    const style = sticky && getComputedStyle(sticky);
    const stickyHeight = style?.position === 'sticky' ? sticky.getBoundingClientRect().height : 0;
    // A lone heading still has to clear the status bar when all tools scroll away.
    const offset = stickyHeight ? stickyHeight + (parseFloat(style.top) || 0)
      : parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--browse-safe-top')) || 0;
    document.documentElement.style.setProperty('--browse-offset', `${offset}px`);
  };
  resize();
  window.addEventListener('resize', resize);
  if (controls && window.ResizeObserver) {
    // Changing the sticky rows can itself resize the observed wrapper.
    const observer = new ResizeObserver(() => requestAnimationFrame(resize));
    [controls, links, tools].filter(Boolean).forEach(row => observer.observe(row));
  }
  const scope = document.querySelector('.header-views')?.dataset.countScope || '';
  const library = document.querySelector('[data-prepare-library]');
  if (library && !window.navigator?.connection?.saveData) {
    // Only prepare a visible owner's destination. Let the current page paint
    // first. A pointer or keyboard approach can start the same request sooner.
    const key = 'keep-library-ready:' + scope;
    let lastAttempt = 0;
    const prepare = () => {
      const now = Date.now();
      if (document.hidden || now - lastAttempt < 30000) return;
      try {
        if (now - Number(sessionStorage.getItem(key)) < 30000) return;
        sessionStorage.setItem(key, String(now));
      } catch (_) { /* Storage may be disabled. */ }
      lastAttempt = now;
      fetch('/api/library/prepare', {
        headers: {'X-Keep-Prepare':'library'}, priority:'low', cache:'no-store'
      }).catch(() => {}); // Navigation always works without preparation.
    };
    for (const event of ['pointerenter', 'focus', 'touchstart']) {
      library.addEventListener(event, prepare, {once:true, passive:true});
    }
    window.addEventListener('load', () => {
      requestAnimationFrame(() => requestAnimationFrame(prepare));
    }, {once:true});
  }
  const key = `keep-view:${scope}:${location.pathname}`;
  const search = document.getElementById('media-search');
  document.addEventListener('click', event => {
    const link = event.target.closest('a[href]');
    if (!link || event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || link.target || link.hasAttribute('download')) return;
    const url = new URL(link.href, location.href);
    if (url.origin !== location.origin || url.pathname === location.pathname || link.getAttribute('aria-haspopup') === 'dialog') return;
    document.documentElement.classList.add('navigation-pending');
    link.setAttribute('data-pending', '');
    // A later handler can intercept this click, e.g. to ask about unsaved edits.
    requestAnimationFrame(() => { if (event.defaultPrevented) reset(); });
  });
  window.addEventListener('pagehide', () => {
    if (!search) return;
    try { sessionStorage.setItem(key, JSON.stringify({query:search.value, scroll:window.scrollY, scope:document.querySelector('[data-keep-scope][aria-pressed="true"]')?.dataset.keepScope})); } catch (_) {}
  });
  window.addEventListener('pageshow', event => {
    reset();
    if (!search || controls?.hidden || event.persisted) return;
    try {
      const state = JSON.parse(sessionStorage.getItem(key) || 'null');
      if (!state) return;
      if (search.value !== (state.query || '')) {
        search.value = state.query || '';
        search.dispatchEvent(new Event('input', {bubbles:true}));
      }
      if (state.scope === 'mine') document.querySelector('[data-keep-scope="mine"]')?.click();
      const historyVisit = window.performance?.getEntriesByType('navigation')[0]?.type === 'back_forward';
      if (!location.hash) requestAnimationFrame(() => window.scrollTo(0, historyVisit ? state.scroll || 0 : 0));
    } catch (_) {}
  });
})();
