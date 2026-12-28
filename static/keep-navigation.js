/* Full document navigation with immediate feedback and per-view restoration. */
(() => {
  const reset = () => {
    document.documentElement.classList.remove('navigation-pending');
    document.querySelectorAll('[data-pending]').forEach(link => link.removeAttribute('data-pending'));
  };
  const controls = document.querySelector('.browse-controls') || document.querySelector('.section-nav');
  const links = document.querySelector('.browse-controls .section-nav');
  const tools = document.querySelector('.browse-controls .media-search');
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
  const key = `keep-view:${location.pathname}`;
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
      search.value = state.query || '';
      search.dispatchEvent(new Event('input', {bubbles:true}));
      if (state.scope === 'mine') document.querySelector('[data-keep-scope="mine"]')?.click();
      const historyVisit = window.performance?.getEntriesByType('navigation')[0]?.type === 'back_forward';
      if (!location.hash) requestAnimationFrame(() => window.scrollTo(0, historyVisit ? state.scroll || 0 : 0));
    } catch (_) {}
  });
})();
