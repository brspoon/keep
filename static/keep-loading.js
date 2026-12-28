/* Loading feedback is local to the content that is waiting. All labels come
   from the caller, and only the decorative, static shapes are hidden from AT. */
(() => {
  const line = '<span class="loading-line"></span>';
  const highlight = `<span class="loading-highlight">
    <svg viewBox="0 0 64 64" width="36" height="36" fill="none" stroke="currentColor"
         stroke-width="4" stroke-linecap="round" stroke-linejoin="round">
      <g opacity=".33"><rect x="11" y="9" width="42" height="46" rx="8"/>
        <path d="M23 10v44M12 47h40M42 21 23 32 42 43"/></g>
      <g class="loading-trace"><rect x="11" y="9" width="42" height="46" rx="8" pathLength="100"/>
        <path d="M23 10v44M12 47h40M42 21 23 32 42 43" pathLength="100"/></g>
    </svg>
    <span class="loading-lines">${line.repeat(2)}</span>
  </span>`;

  function panel(host, kind) {
    const label = document.createElement('span');
    label.className = 'loading-label';
    label.textContent = host.textContent;
    const shapes = document.createElement('span');
    shapes.className = 'loading-panel loading-' + kind;
    shapes.setAttribute('aria-hidden', 'true');
    if (kind === 'details') {
      shapes.innerHTML = `${line}<span class="loading-lines">${line.repeat(4)}</span>
        <span class="loading-facts">${line.repeat(2)}</span>${highlight}${line}`;
    } else if (kind === 'status') {
      shapes.innerHTML = highlight;
    } else {
      const rows = kind === 'preferences' || kind === 'seasons' ? 5 : 3;
      shapes.innerHTML = highlight + `<span class="loading-row">${line.repeat(2)}</span>`.repeat(rows);
    }
    host.replaceChildren(label, shapes);
  }

  function busy(control, pending) {
    control.classList.toggle('loading-compact', pending);
  }
  window.KeepLoading = {panel, busy};

  // Normal form posts (including setup and sign-in) keep their native submit
  // behavior. Wait until validation and unsaved-change handlers have run.
  let submitter;
  const reset = () => {
    if (submitter) busy(submitter, false);
    submitter = null;
  };
  window.addEventListener('submit', event => {
    const button = event.submitter;
    if (!button || event.target.method === 'dialog' || button.formTarget || event.target.target) return;
    requestAnimationFrame(() => {
      if (event.defaultPrevented) return;
      reset();
      submitter = button;
      busy(button, true);
    });
  });
  window.addEventListener('pageshow', reset);
})();
