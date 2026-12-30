/* Arrange admin tools without changing their server-side form contracts. */
(() => {
  if (!document.body.classList.contains('admin-ui')) return;
  const navigation = document.querySelector('.admin-nav');
  const currentTab = navigation?.querySelector('[aria-current="page"]');
  if (currentTab) {
    const toggle = navigation.querySelector('.admin-section-toggle');
    const links = navigation.querySelector('#admin-sections');
    const heading = navigation.previousElementSibling;
    const title = heading?.querySelector('h2');
    toggle.textContent = currentTab.textContent;
    const labelSections = () => toggle.setAttribute('aria-label', 'Admin sections, ' + currentTab.textContent +
      (toggle.hasAttribute?.('data-owner-review') ? ', sections need review' : ''));
    labelSections();
    const closeSections = () => toggle.setAttribute('aria-expanded', 'false');
    const layout = () => {
      const focused = document.activeElement;
      // Measure the full tab row even if the disclosure is currently closed.
      navigation.classList.remove('compact');
      // Match Plex's phone picker while Jellyfin has fewer sections.
      const compact = links.scrollWidth > navigation.clientWidth ||
        (navigation.hasAttribute('data-phone-picker') && window.matchMedia('(max-width: 760px)').matches);
      navigation.classList.toggle('compact', compact);
      toggle.hidden = !compact;
      if (title && title.textContent.trim() === currentTab.textContent.trim()) {
        title.classList.toggle('visually-hidden', compact);
        if (compact && navigation.nextElementSibling !== heading) navigation.after(heading);
        if (!compact && navigation.previousElementSibling !== heading) navigation.before(heading);
      }
      if (!compact) closeSections();
      if (!compact && focused === toggle) currentTab.focus({preventScroll:true});
      if (compact && links.contains(focused) && toggle.getAttribute('aria-expanded') === 'false') {
        toggle.focus({preventScroll:true});
      }
    };
    toggle.addEventListener('click', () => {
      toggle.setAttribute('aria-expanded', String(toggle.getAttribute('aria-expanded') !== 'true'));
    });
    navigation.addEventListener('keydown', event => {
      if (event.key !== 'Escape' || toggle.getAttribute('aria-expanded') !== 'true') return;
      event.preventDefault();
      closeSections();
      toggle.focus();
    });
    // Keep the menu over the outgoing page until the destination is ready.
    // Close it before history caching so Back returns to a collapsed menu.
    document.addEventListener('click', event => {
      if (!navigation.contains(event.target)) closeSections();
    });
    window.addEventListener('pagehide', closeSections);
    document.addEventListener('focusin', event => {
      if (navigation.contains(event.target) || toggle.getAttribute('aria-expanded') !== 'true') return;
      // The selected link becomes hidden when unsaved edits interrupt navigation.
      event.target.closest('#unsaved-dialog')?.addEventListener('close', () => {
        if (!toggle.hidden) toggle.focus({preventScroll:true});
      }, {once:true});
      closeSections();
    });
    layout();
    // Existing background refreshes can change a decision without navigating.
    document.addEventListener('keep-review-changed', event => {
      let changed = false;
      for (const tab of links.querySelectorAll('a')) {
        const name = tab.getAttribute('href').split('/').pop();
        const pending = event.detail?.[name];
        if (typeof pending !== 'boolean' || tab.hasAttribute('data-owner-review') === pending) continue;
        tab.toggleAttribute('data-owner-review', pending);
        if (pending) tab.setAttribute('aria-label', tab.textContent + ', needs review');
        else tab.removeAttribute('aria-label');
        changed = true;
      }
      if (!changed) return;
      const any = Boolean(links.querySelector('a[data-owner-review]'));
      const menu = document.querySelector('.account-toggle');
      const admin = document.querySelector('.user-links a[href="/settings/general"]');
      for (const link of [menu, admin, toggle]) link?.toggleAttribute('data-owner-review', any);
      menu?.setAttribute('aria-label', any ? 'Account menu, Admin needs review' : 'Account menu');
      if (any) admin?.setAttribute('aria-label', 'Admin, needs review');
      else admin?.removeAttribute('aria-label');
      labelSections();
      layout();
    });
    window.addEventListener('resize', layout);
    document.fonts?.ready.then(layout);
  }
  const review = document.querySelector('[data-review-section]');
  review?.addEventListener('click', () => {
    const targets = Array.from(document.querySelectorAll('[data-review-target]'));
    if (!targets.length) return;
    for (const target of targets) {
      if (target.tagName === 'DETAILS') target.open = true;
    }
    const first = targets[0];
    const focus = first.querySelector('summary, [data-job-title]') || first;
    focus.focus({preventScroll:true});
    first.scrollIntoView({block:'start'});
  });
  const creation = document.querySelector('.creation-panel');
  const search = document.querySelector('.admin-list-search');
  if (creation && search) {
    const dialog = document.createElement('dialog'); dialog.className='admin-create-dialog'; dialog.setAttribute('aria-labelledby','create-title');
    const heading = document.createElement('h2'); heading.id='create-title'; heading.tabIndex=-1; heading.autofocus=true; heading.textContent=creation.querySelector('summary span').textContent;
    const open = document.querySelector('.admin-add-button');
    const cancel = document.createElement('button'); cancel.type='button'; cancel.className='secondary'; cancel.textContent='Cancel';
    const close = document.createElement('button'); close.type='button'; close.className='creation-close'; close.textContent='×'; close.setAttribute('aria-label','Close dialog');
    const content = creation.querySelector('.creation-content');
    dialog.append(heading,close,content,cancel); document.body.append(dialog); creation.remove();
    const form=dialog.querySelector('form');
    let notificationToast;
    const error=document.createElement('p');error.className='settings-error';error.setAttribute('role','alert');error.hidden=true;content.prepend(error);
    form.addEventListener('submit',async event=>{
      // Local invitations may return a private setup page instead of a redirect.
      if(form.classList.contains('add-user-form'))return;
      event.preventDefault();const button=form.querySelector('button[type=submit]');if(button.disabled)return;
      const label=button.textContent;button.disabled=true;button.textContent='Adding…';error.hidden=true;
      window.KeepLoading?.busy(button, true);
      try {
        const response=await fetch(form.getAttribute('action'),{method:'POST',body:new FormData(form),credentials:'same-origin'});
        const page=new DOMParser().parseFromString(await response.text(),'text/html');
        const problem=page.querySelector('.settings-error');
        if(!response.ok || problem || new URL(response.url).pathname!==location.pathname)throw Error(problem?.textContent.trim() || 'Could not confirm the request. Please try again.');
        location.assign(response.url);
      }catch(failure){
        window.KeepLoading?.busy(button, false);
        error.textContent=failure.message;error.hidden=false;button.disabled=false;button.textContent=label;
        if(document.body.classList.contains('notifications-ui') && typeof window.showToast==='function') {
          // Keep the shared toast above the modal backdrop and in its accessible subtree.
          if(dialog.open) {
            notificationToast=document.getElementById('toast');
            if(notificationToast)dialog.append(notificationToast);
          }
          error.hidden = true;
          window.showToast(failure.message,'error');
        }
      }
    });
    const values=()=>JSON.stringify([...form.elements].map(x=>[x.value,x.checked])); let initial=values();
    const dismiss=()=>{if(values()!==initial){document.dispatchEvent(new CustomEvent('keep-confirm-discard',{detail:()=>{form.reset();dialog.close();}}));return;}dialog.close();};
    open.addEventListener('click',()=>{initial=values();dialog.showModal();heading.focus({preventScroll:true});});
    cancel.addEventListener('click',dismiss);
    close.addEventListener('click',dismiss);
    dialog.addEventListener('cancel',event=>{event.preventDefault();dismiss();});
    dialog.addEventListener('close',()=>{
      if(notificationToast) {
        notificationToast.classList.remove('visible');
        document.body.append(notificationToast);
        notificationToast=null;
      }
      open.focus();
    });
    open.disabled=false;
  }
  for (const card of document.querySelectorAll('.recipient-row')) {
    const editor = card.querySelector('.user-editor');
    if (!editor.hidden) { const toggle = card.querySelector('[data-user-toggle]'); toggle.setAttribute('aria-expanded','true'); toggle.querySelector('[data-edit-label]').textContent='Close'; }
  }
})();
