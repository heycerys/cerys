'use strict';
// Cerys Desktop's data in this app: whether it is encrypted, and opening it for this phone (server/cerys_app_unlock.py). The password goes
// to the computer once and its field is emptied; nothing of it, or of the data, is stored here. Uses $ and api from app.js.
const AppData = (() => {
  let state = { app: false, encryption: 'none', minutes_left: 0 };
  let before = null;                                 // a page with something unsaved writes it first
  let after = null;                                  // what to do once it is open

  function show() {
    const locked = state.encryption === 'locked', open = state.encryption === 'open', mine = state.by === 'phone';
    $('#appGroup').hidden = !state.app;
    $('#appUnlock').hidden = !locked;
    $('#appLock').hidden = $('#drawerLock').hidden = !(open && mine);
    $('#appStatus').textContent = locked ? 'Encrypted, and locked on this phone.'
      : open && !mine ? 'Open, because Cerys Desktop is unlocked on your computer.'
      : open ? `Open on this phone. Locks in ${state.minutes_left} min unless you use it.`
      : 'Not encrypted on your computer, so there is nothing to unlock.';
    document.dispatchEvent(new CustomEvent('cerys-desktop-state', { detail: state }));
  }

  async function refresh() {
    try { state = await (await api('/api/cerys-desktop/state')).json(); show(); } catch { /* the rest of the app says it can't reach home */ }
    return state;
  }

  function ask(then = null) {
    after = then;
    $('#appPassword').value = '';
    $('#appError').textContent = '';
    if (!$('#appDialog').open) $('#appDialog').showModal();
    $('#appPassword').focus();
  }

  async function submit(e) {
    e.preventDefault();
    const field = $('#appPassword'), button = $('#appSubmit');
    const password = field.value;
    field.value = '';
    if (!password || button.disabled) return;
    button.disabled = true;
    button.textContent = 'Unlocking…';
    $('#appError').textContent = '';
    try {
      state = await (await api('/api/cerys-desktop/unlock', { method: 'POST', json: { password } })).json();
      $('#appDialog').close();
      show();
      if (after) after();
    } catch (err) {
      const text = err.message || 'It could not be unlocked';
      $('#appError').textContent = text[0].toUpperCase() + text.slice(1) + '.';
    } finally {
      button.disabled = false;
      button.textContent = 'Unlock';
    }
  }

  async function lock() {
    try { if (before) await before(); } catch { /* locking never waits on something that can't be saved */ }
    try { state = await (await api('/api/cerys-desktop/lock', { method: 'POST' })).json(); show(); }
    catch (err) { $('#appStatus').textContent = "It couldn't be locked: " + err.message; }
  }

  $('#appForm').addEventListener('submit', submit);
  $('#appCancel').addEventListener('click', () => $('#appDialog').close());
  $('#appDialog').addEventListener('close', () => { $('#appPassword').value = ''; });
  $('#appUnlock').addEventListener('click', () => ask());
  $('#appLock').addEventListener('click', lock);
  $('#drawerLock').addEventListener('click', lock);
  return { refresh, ask, lock, beforeLock(fn) { before = fn; }, get state() { return state; } };
})();
