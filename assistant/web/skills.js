'use strict';
// Her skills: the list in Settings (server/skills.py), a sheet to read, write and change one, and the little menu when a message starts with "/".
// The same skills as in both Repls on that computer. Uses $, api, confirmTap and composerState from app.js.
const Skills = (() => {
  const make = ChatWords.make, sheet = $('#skillSheet');
  let items = null, now = null;

  const load = async () => { items = (await (await api('/api/skills')).json()).items; return items; };
  const call = async (method, name, path = '', json) => (await api(`/api/skills/${encodeURIComponent(name)}${path}`, { method, ...(json ? { json } : {}) })).json();
  const upper = (s) => s.charAt(0).toUpperCase() + s.slice(1);

  // ---------------- Settings ----------------
  function draw() {
    const list = $('#skillList');
    list.textContent = '';
    for (const s of items) {
      const row = make('div', 'item skill'), open = make('button', 'skill-open'), label = make('label', 'skill-on'), box = make('input');
      open.type = 'button';
      open.append(make('span', 'skill-name', '/' + s.name), make('span', 'skill-what', s.description));
      if (s.source === 'user') open.firstChild.append(make('span', 'skill-tag', 'yours'));
      if (!s.phone) open.firstChild.append(make('span', 'skill-tag', 'in the Repls'));
      open.addEventListener('click', () => edit(s));
      box.type = 'checkbox';
      box.checked = s.on;
      box.setAttribute('aria-label', `Use ${s.name}`);
      box.addEventListener('change', async () => {
        try { await call('POST', s.name, '/switch', { on: box.checked }); s.on = box.checked; } catch (e) { box.checked = s.on; say(e.message, true); }
      });
      label.append(box);
      row.append(open, label);
      list.append(row);
    }
  }
  function say(text, bad = false) { $('#skillMsg').textContent = upper(text); $('#skillMsg').classList.toggle('error', bad); }
  async function refresh() { try { await load(); draw(); } catch { say("Can't read them right now.", true); } }

  // ---------------- one skill ----------------
  function told(text, bad = false) { $('#skillSaid').textContent = upper(text); $('#skillSaid').classList.toggle('error', bad); }
  async function edit(s) {
    now = s;
    told('');
    $('#skillTitle').textContent = s ? '/' + s.name : 'New skill';
    $('#skillName').closest('label').hidden = !!s;
    $('#skillName').value = '';
    $('#skillWhen').value = s ? s.description : '';
    $('#skillText').value = s ? 'Opening…' : '';
    $('#skillDelete').hidden = !s || s.source !== 'user';
    $('#skillNote').textContent = s && s.source !== 'user' ? 'A built-in skill. Saving makes your own version, which she uses instead.' : 'She follows this whenever a task fits. Nothing secret belongs in it.';
    sheet.showModal();
    if (s) try { const full = await call('GET', s.name); if (now === s) $('#skillText').value = full.text; } catch (e) { told(e.message, true); }
  }
  $('#skillNew').addEventListener('click', () => edit(null));
  $('#skillClose').addEventListener('click', () => sheet.close());
  $('#skillSave').addEventListener('click', async () => {
    const name = now ? now.name : $('#skillName').value.trim();
    if (!name) { told('Give it a short name first.', true); return; }
    $('#skillSave').disabled = true;
    try {
      const saved = await call('PUT', name, '', { description: $('#skillWhen').value, text: $('#skillText').value, new: !now });
      sheet.close();
      say(`Saved. Use it with /${saved.name}, or she takes it when a task fits.`);
      await refresh();
    } catch (e) { told(e.message, true); }
    $('#skillSave').disabled = false;
  });
  confirmTap($('#skillDelete'), 'Tap again to delete', async () => {
    try { await call('DELETE', now.name); sheet.close(); say('Deleted.'); await refresh(); } catch (e) { told(e.message, true); }
  });

  // ---------------- "/" in the chat ----------------
  const input = $('#textInput'), menu = $('#slashMenu');
  async function offer() {
    const m = /^\/([\w-]*)$/.exec(input.value);
    if (!m) { menu.hidden = true; return; }
    if (!items) try { await load(); } catch { return; }
    if (!input.value.startsWith('/')) return;
    const want = m[1].toLowerCase(), fits = items.filter((s) => s.on && s.phone && s.name.includes(want)).sort((a, b) => b.name.startsWith(want) - a.name.startsWith(want));
    menu.replaceChildren(...fits.map((s) => {
      const b = make('button', 'slash');
      b.type = 'button';
      b.append(make('span', 'skill-name', '/' + s.name), make('span', 'skill-what', s.description));
      b.addEventListener('click', () => { input.value = `/${s.name} `; menu.hidden = true; composerState(); input.focus(); });
      return b;
    }));
    menu.hidden = !fits.length;
  }
  input.addEventListener('input', offer);
  $('#composer').addEventListener('submit', () => { menu.hidden = true; });
  document.addEventListener('cerys-view', (e) => { menu.hidden = true; if (e.detail === 'settings') { say(''); refresh(); } else items = null; });
  return { refresh };
})();
