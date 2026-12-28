'use strict';
// How free she is, and the owner's own list, in Settings (GET/PUT /api/freedom, scripts/freedom.py): one choice for the phone, Cerys Desktop and the Repls.
// The words come from the server, so they are the same everywhere. What takes a limit away asks first. Uses $, api and ChatWords.make.
(() => {
  const make = ChatWords.make, DOES = { allow: 'Allow', ask: 'Ask first', block: 'Block' };
  const KINDS = { command: ['A command', 'git push'], folder: ['A folder', '~/Documents/Taxes'], site: ['A website', 'example.com'], ability: ['Something she can do', ''] };
  const ORDER = ['careful', 'moderate', 'free'];
  let info = null, waiting = null;

  const say = (text, bad = false) => { $('#frMsg').textContent = text; $('#frMsg').classList.toggle('error', bad); };

  // Asks in the page itself: iOS closes a confirm() box in the home-screen app now and then.
  function ask(text, work) {
    waiting = work;
    $('#frAskText').textContent = text;
    $('#frAsk').hidden = false;
    $('#frAskYes').focus();
  }
  function answered() { waiting = null; $('#frAsk').hidden = true; }
  $('#frAskNo').addEventListener('click', () => { answered(); draw(); });
  $('#frAskYes').addEventListener('click', () => { const work = waiting; answered(); if (work) run(work); });

  async function run(work, done = 'Saved. It counts from now on.') {
    try { info = await (await work()).json(); say(done); } catch (e) { say(e.message, true); }
    draw();
  }
  const change = (method, path, json) => () => api('/api/freedom' + path, { method, ...(json ? { json } : {}) });

  function draw() {
    if (!info) return;
    const box = $('#frPresets');
    box.replaceChildren(...info.presets.map((p) => {
      const b = make('button', 'fr-preset');
      b.type = 'button';
      b.setAttribute('role', 'radio');
      b.setAttribute('aria-checked', String(p.id === info.preset));
      b.append(make('strong', '', p.name), make('span', '', p.text));
      b.addEventListener('click', () => {
        if (p.id === info.preset) return;
        const work = change('PUT', '', { preset: p.id, confirm: true });
        if (ORDER.indexOf(p.id) > ORDER.indexOf(info.preset)) ask(`${p.name}: ${p.text} ${info.yours}`, work); else run(work);
      });
      return b;
    }));
    $('#frYours').textContent = info.yours;
    $('#frAlways').textContent = info.always;
    $('#frAbout').textContent = info.about_list;
    $('#frProblem').textContent = info.problem;
    $('#frProblem').hidden = !info.problem;
    $('#frRules').replaceChildren(...info.rules.map((r) => {
      const row = make('div', 'item conv'), gone = make('button', 'conv-del', 'Remove');
      gone.type = 'button';
      gone.setAttribute('aria-label', `Remove: ${DOES[r.do]} ${r.text}`);
      gone.addEventListener('click', () => {
        const work = change('DELETE', `/rules/${encodeURIComponent(r.id)}?confirm=true`);
        if (r.do === 'allow') run(work, 'Removed.'); else ask(`That takes a limit away: ${DOES[r.do]}, ${r.text}.`, work);
      });
      row.append(make('span', 'conv-title', `${DOES[r.do]}: ${r.text}`), gone);
      return row;
    }));
    $('#frRules').hidden = !info.rules.length;
  }

  function kind() {
    const now = $('#frKind').value, can = now === 'ability';
    $('#frValue').hidden = can;
    $('#frAbility').hidden = !can;
    $('#frValue').placeholder = KINDS[now][1];
  }
  $('#frDo').replaceChildren(...Object.entries(DOES).reverse().map(([id, name]) => new Option(name, id)));
  $('#frKind').replaceChildren(...Object.entries(KINDS).map(([id, [name]]) => new Option(name, id)));
  $('#frKind').addEventListener('change', kind);
  kind();
  $('#frAdd').addEventListener('click', () => {
    const row = { do: $('#frDo').value, kind: $('#frKind').value, confirm: true };
    row.value = row.kind === 'ability' ? $('#frAbility').value : $('#frValue').value.trim();
    if (!row.value) { say('Write what it is about first.', true); return; }
    const same = info?.rules.find((r) => r.kind === row.kind && r.value === row.value);
    const work = change('POST', '/rules', row), add = () => work().then((r) => { $('#frValue').value = ''; return r; });
    if (row.do === 'allow' || same?.do === 'block') ask(`${DOES[row.do]}: ${row.kind === 'ability' ? $('#frAbility').selectedOptions[0].text : row.value}. That takes a limit away.`, add);
    else run(add);
  });

  async function refresh() {
    answered();
    say('');
    try {
      info = await (await api('/api/freedom')).json();
      $('#frAbility').replaceChildren(...info.abilities.map((a) => new Option(a.name, a.id)));
      draw();
    } catch { say("Can't read it right now.", true); }
  }
  document.addEventListener('cerys-view', (e) => { if (e.detail === 'settings') refresh(); });
})();
