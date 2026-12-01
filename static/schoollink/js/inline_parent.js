/* Phase 27 â€” independent guardian dialog; the unfinished admission stays intact. */
(function () {
  'use strict';
  const form = document.getElementById('slInlineParentForm');
  const select = document.getElementById('id_parent_guardian');
  const dialog = document.getElementById('slAddParentModal');
  const launch = document.getElementById('slInlineParentLaunch');
  const errors = document.getElementById('slInlineParentErrors');
  const submit = document.getElementById('slInlineParentSubmit');
  const confirmation = document.getElementById('slInlineParentConfirmation');
  if (!form || !select || !dialog || !launch || !errors || !submit) return;
  const sw = document.documentElement.lang.toLowerCase().startsWith('sw');
  const t = (en, kis) => sw ? kis : en;
  let busy = false;
  // Native choices in the small dialog prevent hidden required select inputs.
  form.querySelectorAll('select').forEach(el => el.setAttribute('data-no-search', ''));
  function message(text) {
    errors.textContent = text; errors.hidden = false;
    errors.scrollIntoView({block:'nearest'});
  }
  function closeDialog() {
    if (busy) return;
    if (typeof dialog.close === 'function' && dialog.open) dialog.close();
    else dialog.removeAttribute('open');
    launch.focus();
  }
  launch.addEventListener('click', () => {
    errors.hidden = true;
    if (!dialog.open) {
      if (typeof dialog.showModal === 'function') dialog.showModal();
      else { dialog.setAttribute('open',''); dialog.scrollIntoView({block:'center'}); }
    }
    const name = form.querySelector('[name="quick-full_name"]');
    if (name) name.focus();
  });
  dialog.querySelectorAll('[data-parent-close]').forEach(b => b.addEventListener('click', closeDialog));
  dialog.addEventListener('cancel', e => { e.preventDefault(); closeDialog(); });
  function errorText(data) {
    const lines = [];
    Object.entries(data || {}).forEach(([field, issues]) => {
      const label = form.querySelector('label[for="id_quick-' + field + '"]');
      const title = label ? label.textContent.trim().replace(/\*$/, '').trim() : field;
      (Array.isArray(issues) ? issues : []).forEach(issue => lines.push(title + ': ' + (issue.message || issue)));
    });
    return lines.join('\n') || form.dataset.saveError;
  }
  function selectParent(id, label) {
    const enhanced = select.tomselect;
    if (enhanced) {
      try {
        enhanced.addOption({value:id,text:label});
        enhanced.setValue(id);
        if (String(select.value) === id) return;
      } catch (_) { /* fall back to native select */ }
      try { enhanced.destroy(); } catch (_) { /* native option still set below */ }
    }
    if (!Array.from(select.options).some(o => o.value === id)) select.add(new Option(label,id));
    select.value = id;
    select.dispatchEvent(new Event('change',{bubbles:true}));
  }
  form.addEventListener('submit', async e => {
    e.preventDefault(); if (busy) return;
    errors.hidden = true;
    if (!form.reportValidity()) return;
    busy = true; submit.disabled = true;
    const label = submit.textContent; submit.textContent = form.dataset.savingLabel;
    let saved = null;
    try {
      const fd = new FormData(form);
      const response = await fetch(form.action,{method:'POST',body:fd,credentials:'same-origin',headers:{'Accept':'application/json','X-CSRFToken':fd.get('csrfmiddlewaretoken'),'X-Requested-With':'XMLHttpRequest'}});
      const data = await response.json().catch(() => null);
      if (!response.ok || !data || !data.ok) {
        message(data && data.errors ? errorText(data.errors) : form.dataset.saveError); return;
      }
      saved = data;
      selectParent(String(data.id),String(data.label));
      form.reset();
      if (confirmation) {confirmation.textContent = form.dataset.parentSaved + ' ' + data.label; confirmation.hidden = false;}
      busy = false; closeDialog();
    } catch (_) {
      if (saved) message(t('Parent was saved. Search for this parent in the list; do not create another record.','Mzazi amehifadhiwa. Mtafute kwenye orodha; usiunde rekodi nyingine.'));
      else message(t('Could not confirm the save. Check the parent list before trying again.','Imeshindikana kuthibitisha uhifadhi. Hakiki orodha ya wazazi kabla ya kujaribu tena.'));
    } finally {busy=false; submit.disabled=false; submit.textContent=label;}
  });
})();
