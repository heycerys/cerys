'use strict';
// Her three model slots, on the Overview and in Settings (server/model_switch.py). One switch, and it is everyone's: this app,
// the app and the programs that use her. Uses $, api, S, unreachable, loadModelStatus and scheduleReconnect from app.js.
const HerModels = (() => {
  let slots = [], job = { running: false, error: '' }, note = '', timer = null, asked = 0, chosen = null;

  const el = (tag, text, cls) => { const e = document.createElement(tag); if (cls) e.className = cls; e.textContent = text; return e; };
  const sentence = (t) => (t ? t[0].toUpperCase() + t.slice(1) + (/[.!?]$/.test(t) ? '' : '.') : '');

  function row(s) {
    const box = el('div', '', 'hm-row'), text = el('div', '', 'hm-text');
    text.append(el('b', s.name ? s.title : 'Empty'));
    const where = s.remote ? `Leaves this computer: ${s.where}` : s.size_bytes ? `${Math.round(s.size_bytes / 2 ** 30)} GB, on your computer` : '';
    text.append(el('span', `Model ${s.slot}${where ? ` · ${where}` : ''}`, s.remote ? 'far' : ''));
    if (s.name && s.status !== 'ready') text.append(el('span', s.note || s.status));
    box.append(text);
    if (s.active) box.append(el('span', 'Active', 'hm-active'));
    else if (s.status === 'ready') {
      const b = el('button', job.running && job.slot === s.slot ? 'Switching…' : 'Switch', 'secondary');
      b.disabled = job.running;
      b.setAttribute('aria-label', `Switch to ${s.title}`);
      b.addEventListener('click', () => ask(s));
      box.append(b);
    }
    return box;
  }

  function draw() {
    for (const home of document.querySelectorAll('.her-models')) {
      const rows = slots.map(row);
      if (job.running) rows.push(el('p', `Switching to ${job.title}${job.line ? `: ${job.line}` : ''}…`, 'hm-note'));
      else if (job.error) rows.push(el('p', `The last switch failed: ${sentence(job.error)}`, 'hm-note warn'));
      if (note) rows.push(el('p', note, 'hm-note'));
      home.replaceChildren(...rows);
    }
  }

  async function load() {
    clearTimeout(timer);
    const mine = ++asked, was = job.running;
    try {
      const data = await (await api('/api/models')).json();
      if (mine !== asked) return;
      ({ slots, job } = data);
      note = '';
      if (was && !job.running) {                          // done, or back on the old one
        loadModelStatus();
        if (S.offline) scheduleReconnect(true);           // what was typed meanwhile goes out now
        document.dispatchEvent(new CustomEvent('cerys-model'));
      }
    } catch (err) {
      if (mine !== asked) return;
      note = unreachable(err) ? "Can't reach your computer." : "Her models can't be listed right now.";
      slots = [];
    }
    draw();
    if (job.running) timer = setTimeout(load, document.hidden ? 15_000 : 2000);
  }

  function ask(s) {
    chosen = { slot: s.slot, name: s.name, agreed: false };
    $('#modelHead').textContent = `Switch to ${s.title}?`;
    $('#modelText').textContent = s.remote ? '' : 'She changes everywhere: in this app, in the app and for programs that use her. Her engine restarts, '
      + 'so she can\'t answer for a moment, and her first answer takes longer while the model loads.';
    $('#modelYes').textContent = 'Switch';
    $('#modelError').textContent = '';
    if (s.remote) go(); else $('#modelDialog').showModal();       // a model elsewhere: the computer says what would leave
  }

  async function go() {
    const button = $('#modelYes'), want = chosen;
    if (!want || button.disabled) return;
    button.disabled = true;
    try {
      const data = await (await api('/api/models/activate', { method: 'POST', json: want })).json();
      if (want !== chosen) return;
      if (data.needs_consent) {
        $('#modelText').textContent = data.needs_consent;
        button.textContent = 'Agree and switch';
        want.agreed = true;                                // only for the next tap, on exactly this text
        if (!$('#modelDialog').open) $('#modelDialog').showModal();
        return;
      }
      job = data.job;
      $('#modelDialog').close();
      load();
    } catch (err) {
      if (want !== chosen) return;
      $('#modelError').textContent = unreachable(err) ? "Can't reach your computer." : sentence(err.message);
      if (!$('#modelDialog').open) $('#modelDialog').showModal();
      load();
    } finally { button.disabled = false; }
  }

  $('#modelYes').addEventListener('click', go);
  $('#modelNo').addEventListener('click', () => $('#modelDialog').close());
  $('#modelDialog').addEventListener('close', () => { chosen = null; });
  return { load };
})();
