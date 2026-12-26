// Agent View: every AI agent at work, live, on any of your computers (server/agents.py). Reading only, and memory only: dropped when
// another page opens, covered in the background. The stream is open only while this page is on screen. Everything is put in as text.
// $, api and unreachable come from app.js.
const STATE = { working: 'Working', waiting: 'Needs you', quiet: 'Running', idle: 'Resting', ended: 'Finished' };
const ORDER = ['waiting', 'working', 'quiet', 'idle', 'ended'];
const HEADS = { waiting: 'Needs you', working: 'Working', quiet: 'Running, says nothing', idle: 'Resting', ended: 'Finished' };

let agents = new Map(), settings = null, skew = 0, open = '', abort = null, timer = null, delay = 1000;
const here = () => document.body.dataset.view === 'agents' && !document.hidden;
const make = (tag, cls = '', text = '') => {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text) el.textContent = text;
  return el;
};
const now = () => Date.now() / 1000 + skew;                 // the computer's clock, not the phone's
function span(from) {
  const s = Math.max(0, now() - from);
  if (s < 60) return `${Math.floor(s)} s`;
  if (s < 3600) return `${Math.floor(s / 60)} min`;
  return s < 172800 ? `${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} min` : `${Math.floor(s / 86400)} days`;
}
const cap = (t) => (t ? t[0].toUpperCase() + t.slice(1) : t);

function words(a) {
  if (a.state === 'idle') return a.doing ? cap(a.doing) : 'Resting';
  if (a.state === 'ended') return 'Finished';
  if (a.state === 'quiet') return a.how === 'seen' ? 'Running (it doesn’t report what it does)' : 'Nothing new for a while';
  return cap(a.doing || 'working') + (a.detail ? `: ${a.detail}` : '');
}

function card(a) {
  const el = make('div', `ag-card ${a.state}`);
  const top = make('button', 'ag-top');
  top.type = 'button';
  top.setAttribute('aria-expanded', String(open === a.id));
  const head = make('span', 'ag-head');
  head.append(make('i', 'ag-dot'), make('b', '', a.name), make('span', 'ag-device', a.device));
  const meta = [a.project, a.tools ? `${a.tools} step${a.tools === 1 ? '' : 's'}` : '', a.helpers ? `${a.helpers} helper${a.helpers === 1 ? '' : 's'}` : ''].filter(Boolean).join(' · ');
  const time = make('span', 'ag-time', span(a.since));
  time.dataset.since = a.since;
  const does = make('span', 'ag-does', words(a));
  const line = make('span', 'ag-meta');
  line.append(make('span', '', meta || STATE[a.state] || ''), time);
  top.append(head, does, line);
  if (typeof a.progress === 'number') { const bar = make('span', 'ag-bar'), fill = make('i'); fill.style.width = `${Math.min(100, a.progress)}%`; bar.append(fill); top.append(bar); }
  top.addEventListener('click', () => { open = open === a.id ? '' : a.id; draw(); });
  el.append(top);
  if (open === a.id) {
    const list = make('ol', 'ag-steps');
    for (const s of a.steps) {
      const li = make('li', s.ok === false ? 'bad' : '');
      li.append(make('span', '', cap(s.doing) + (s.detail ? `: ${s.detail}` : '')), make('time', '', new Date(s.at * 1000).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })));
      list.append(li);
    }
    el.append(a.steps.length ? list : make('p', 'ov-note', 'No steps yet.'));
    if (a.project) {
      const hide = make('button', 'secondary', `Never show ${a.project}`);
      hide.addEventListener('click', () => choose({ hidden: [...settings.hidden, a.project] }));
      el.append(hide);
    }
  }
  return el;
}

function draw() {
  if (!settings) return;
  $('#agOn').checked = settings.on;
  $('#agDetails').checked = settings.details;
  $('#agHidden').replaceChildren(...settings.hidden.map((name) => {
    const row = make('div', 'ov-row'), b = make('button', 'secondary', 'Show again');
    b.addEventListener('click', () => choose({ hidden: settings.hidden.filter((h) => h !== name) }));
    row.append(make('span', '', name), b);
    return row;
  }));
  const rows = [...agents.values()], count = (s) => rows.filter((a) => a.state === s).length;
  $('#agSummary').textContent = !settings.on ? 'Agent View is off. Switch it on below.'
    : !rows.length ? 'No agent is at work on your computers.'
    : [count('waiting') ? `${count('waiting')} need${count('waiting') === 1 ? 's' : ''} you` : '', `${count('working')} working`].filter(Boolean).join(', ');
  const parts = [];
  for (const state of ORDER) {
    const mine = rows.filter((a) => a.state === state).sort((x, y) => y.seen - x.seen);
    if (mine.length) parts.push(make('h3', 'ag-group', HEADS[state]), ...mine.map(card));
  }
  $('#agList').replaceChildren(...parts);
}

async function choose(change) {
  try {
    settings = (await (await api('/api/agents/settings', { method: 'PUT', json: change })).json()).settings;
    $('#agMessage').textContent = '';
  } catch (err) { $('#agMessage').textContent = unreachable(err) ? "Can't reach your computer." : `${cap(err.message)}.`; }
  draw();
}

function take(ev) {
  if (typeof ev.now === 'number') skew = ev.now - Date.now() / 1000;
  if (ev.type === 'all') { agents = new Map(ev.agents.map((a) => [a.id, a])); settings = ev.settings; }
  else if (ev.type === 'changes') { for (const a of ev.changed) agents.set(a.id, a); for (const id of ev.gone) agents.delete(id); }
  else return;
  draw();
}

function stop() {
  clearTimeout(timer);
  const was = abort;
  abort = null;
  was?.abort();
}
function drop() {
  stop();
  agents = new Map();
  settings = null;
  open = '';
  $('#agList').textContent = $('#agSummary').textContent = $('#agMessage').textContent = '';
}

async function watch() {
  if (abort || !here()) return;
  const mine = new AbortController();
  abort = mine;
  let why = '';
  try {
    const res = await api('/api/agents/stream', { signal: mine.signal });
    const reader = res.body.getReader(), dec = new TextDecoder();
    let buf = '';
    $('#agMessage').textContent = '';
    delay = 1000;
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let i;
      while ((i = buf.indexOf('\n\n')) >= 0) {
        const block = buf.slice(0, i);
        buf = buf.slice(i + 2);
        if (mine === abort && block.startsWith('data:')) { try { take(JSON.parse(block.slice(5))); } catch { /* a half line */ } }
      }
    }
  } catch (err) { why = unreachable(err) ? "Can't reach your computer." : err?.message ? `${cap(err.message)}.` : ''; }
  if (mine !== abort) return;                                   // left on purpose
  abort = null;
  if (!here()) return;
  if (why) { agents = new Map(); $('#agList').textContent = $('#agSummary').textContent = ''; $('#agMessage').textContent = why; }  // old news must not look live
  timer = setTimeout(watch, delay);
  delay = Math.min(delay * 2, 30_000);
}

$('#agOn').addEventListener('change', (e) => choose({ on: e.target.checked }));
$('#agDetails').addEventListener('change', (e) => choose({ details: e.target.checked }));
document.addEventListener('cerys-view', (e) => { if (e.detail === 'agents') { delay = 1000; watch(); } else drop(); });
document.addEventListener('visibilitychange', () => {
  $('#agCover').hidden = !(document.hidden && document.body.dataset.view === 'agents');
  if (document.hidden) stop(); else { delay = 1000; watch(); }
});
setInterval(() => { if (here()) for (const t of document.querySelectorAll('.ag-time')) t.textContent = span(Number(t.dataset.since)); }, 1000);
