'use strict';
// Her models, on the Overview and in Settings (server/model_switch.py): her slots, and what else the computer can run. One switch, and it is everyone's: this app,
// Cerys Desktop and the programs that use her. Uses $, api, S, unreachable, loadModelStatus and scheduleReconnect from app.js.
const HerModels = (() => {
  let slots = [], others = [], start = { chosen: true }, now = '', all = false, job = { running: false, error: '' }, note = '', timer = null, asked = 0, chosen = null;

  const el = (tag, text, cls) => { const e = document.createElement(tag); if (cls) e.className = cls; e.textContent = text; return e; };
  const sentence = (t) => (t ? t[0].toUpperCase() + t.slice(1) + (/[.!?]$/.test(t) ? '' : '.') : '');

  const size = (m) => `${Math.max(1, Math.round(m.size_bytes / 2 ** 30))} GB`;

  // A model on the computer that is in none of her slots (Strata, Ollama or llama.cpp runs it): one tap tests it the first time, then she uses it.
  function other(m) {
    const box = el('div', '', 'hm-row'), text = el('div', '', 'hm-text'), b = el('button', 'Use', 'secondary');
    text.append(el('b', m.title), el('span', `${m.size_bytes ? `${size(m)}, runs` : 'Runs'} on ${m.runs_on}. ${m.note}`));
    b.disabled = job.running;
    b.setAttribute('aria-label', `Use ${m.title}`);
    b.addEventListener('click', () => ask({ ...m, other: true }));
    box.append(text, b);
    return box;
  }

  function more() {
    if (!others.length) return [];
    const offered = start.offer ? others.filter((m) => m.name === start.offer) : [], open = all || !!offered.length;
    const b = el('button', all ? 'Show fewer' : `${offered.length ? 'All' : 'Other'} models on your computer (${others.length})`, 'secondary hm-more');
    b.addEventListener('click', () => { all = !all; draw(); });
    return [...(open ? (all ? others : offered).map(other) : []), ...(others.length > offered.length || all ? [b] : [])];
  }

  function row(s) {
    const box = el('div', '', 'hm-row'), text = el('div', '', 'hm-text');
    text.append(el('b', s.name ? s.title : 'Empty'));
    const where = s.remote ? `Leaves this computer: ${s.where}` : s.size_bytes ? `${size(s)}, on your computer${s.runs_on && s.runs_on !== 'Strata' ? ` with ${s.runs_on}` : ''}` : '';
    text.append(el('span', `Model ${s.slot}${where ? ` · ${where}` : ''}`, s.remote ? 'far' : ''));
    if (s.name && (s.status !== 'ready' || s.tools === 'no')) text.append(el('span', s.note || s.status));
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
      if (!start.chosen) rows.unshift(el('p', start.offer ? 'She has no model yet. This one is on your computer already:' : `She has no model yet. ${start.hint}`, 'hm-note'));
      else if (now) rows.push(el('p', `She uses ${now} now, which is in no slot.`, 'hm-note'));
      rows.push(...more());
      if (job.running) rows.push(el('p', `Switching to ${job.title}${job.line ? `: ${job.line}` : ''}…`, 'hm-note'));
      else if (job.error) rows.push(el('p', `The last switch failed: ${sentence(job.error)}`, 'hm-note warn'));
      if (!job.running && job.light) rows.push(lightCard(job.light));
      if (note) rows.push(el('p', note, 'hm-note'));
      home.replaceChildren(...rows);
    }
  }

  // After the test of a model that reads slowly on the computer: light mode, yes or no. Asked once.
  function lightCard(offer) {
    const card = el('div', '', 'hm-note hm-ask');
    card.setAttribute('role', 'region');
    card.setAttribute('aria-label', 'Light mode');
    const answer = (words, on) => {
      const b = el('button', words, 'secondary');
      b.type = 'button';
      b.addEventListener('click', async () => {
        card.querySelectorAll('button').forEach((x) => { x.disabled = true; });
        try { job = (await (await api('/api/models/light', { method: 'POST', json: { name: offer.name, on } })).json()).job; }
        catch (err) { note = unreachable(err) ? "Can't reach your computer." : sentence(err.message); }
        draw();
      });
      return b;
    };
    card.append(el('p', `${offer.text} Use light mode with ${offer.title}?`), answer('Use light mode', true), answer('Keep all tools', false));
    return card;
  }

  async function load() {
    clearTimeout(timer);
    const mine = ++asked, was = job.running;
    try {
      const data = await (await api('/api/models')).json();
      if (mine !== asked) return;
      ({ slots, job } = data);
      others = data.others || [];
      start = data.start || { chosen: true };
      now = data.now || '';
      note = '';
      if (was && !job.running) {                          // done, or back on the old one
        loadModelStatus();
        if (S.offline) scheduleReconnect(true);           // what was typed meanwhile goes out now
        document.dispatchEvent(new CustomEvent('cerys-model'));
      }
    } catch (err) {
      if (mine !== asked) return;
      note = unreachable(err) ? "Can't reach your computer." : "Her models can't be listed right now.";
      slots = []; others = [];
    }
    draw();
    if (job.running) timer = setTimeout(load, document.hidden ? 15_000 : 2000);
  }

  function ask(s) {
    chosen = s.other ? { name: s.name, other: true } : { slot: s.slot, name: s.name, agreed: false };
    const test = s.other && !s.tested;
    $('#modelHead').textContent = s.other ? `Use ${s.title}?` : `Switch to ${s.title}?`;
    $('#modelText').textContent = s.remote ? '' : test ? 'Your computer loads it and tests it with a few fixed questions: does it answer, does it use tools, does it see '
      + 'pictures. Then she uses it everywhere. If it doesn\'t work, she keeps the model she has.' : 'She changes everywhere: in this app, in Cerys Desktop and for programs that use her. Her engine restarts, '
      + 'so she can\'t answer for a moment, and her first answer takes longer while the model loads.';
    $('#modelYes').textContent = test ? 'Test and use' : 'Switch';
    $('#modelError').textContent = '';
    if (s.remote) go(); else $('#modelDialog').showModal();       // a model elsewhere: the computer says what would leave
  }

  async function go() {
    const button = $('#modelYes'), want = chosen;
    if (!want || button.disabled) return;
    button.disabled = true;
    try {
      const data = await (await api(want.other ? '/api/models/use' : '/api/models/activate', { method: 'POST', json: want.other ? { name: want.name } : want })).json();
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
