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
    toggle.setAttribute('aria-label', 'Admin sections, ' + currentTab.textContent);
    const closeSections = () => toggle.setAttribute('aria-expanded', 'false');
    const layout = () => {
      const focused = document.activeElement;
      // Measure the full tab row even if the disclosure is currently closed.
      navigation.classList.remove('compact');
      const compact = links.scrollWidth > navigation.clientWidth;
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
    document.addEventListener('click', event => {
      if (!navigation.contains(event.target) || links.contains(event.target)) closeSections();
    });
    document.addEventListener('focusin', event => {
      if (navigation.contains(event.target) || toggle.getAttribute('aria-expanded') !== 'true') return;
      // The selected link becomes hidden when unsaved edits interrupt navigation.
      event.target.closest('#unsaved-dialog')?.addEventListener('close', () => {
        if (!toggle.hidden) toggle.focus({preventScroll:true});
      }, {once:true});
      closeSections();
    });
    layout();
    window.addEventListener('resize', layout);
    document.fonts?.ready.then(layout);
  }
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
      try {
        const response=await fetch(form.getAttribute('action'),{method:'POST',body:new FormData(form),credentials:'same-origin'});
        const page=new DOMParser().parseFromString(await response.text(),'text/html');
        const problem=page.querySelector('.settings-error');
        if(!response.ok || problem || new URL(response.url).pathname!==location.pathname)throw Error(problem?.textContent.trim() || 'Could not confirm the request. Please try again.');
        location.assign(response.url);
      }catch(failure){
        error.textContent=failure.message;error.hidden=false;button.disabled=false;button.textContent=label;
        if(document.body.classList.contains('notifications-ui') && typeof window.showToast==='function') {
          // Keep the shared toast above the modal backdrop and in its accessible subtree.
          if(dialog.open) {
            notificationToast=document.getElementById('toast');
            if(notificationToast)dialog.append(notificationToast);
          }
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
  const select = document.querySelector('.activity-mobile-filter select');
  select?.addEventListener('change', () => {
    location.assign('/settings/activity?' + new URLSearchParams({filter: select.value}));
  });
  for (const card of document.querySelectorAll('.recipient-row')) {
    const editor = card.querySelector('.user-editor');
    if (!editor.hidden) { const toggle = card.querySelector('[data-user-toggle]'); toggle.setAttribute('aria-expanded','true'); toggle.querySelector('[data-edit-label]').textContent='Close'; }
  }
})();
