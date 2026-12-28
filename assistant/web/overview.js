// The Overview: is everything all right, and does anything need you (server/cerys_app_api.py). Memory only, like the Planner.
// $, api, unreachable, loadPending, showView and AppData come from app.js and app-data.js.
import { railWhen } from './planner-dates.js?v=cerys31';

const EVERY = 15_000;                                   // while it is on screen, never in the background
const NAMES = { thinktank: 'Think Tank run', council: 'Think Tank council' };
const STATES = { running: 'running', paused: 'paused', stopping: 'stopping', unknown: 'unknown' };

const here = () => document.body.dataset.view === 'overview' && !document.hidden;
const size = (bytes) => (bytes >= 2 ** 40 ? `${(bytes / 2 ** 40).toFixed(1)} TB` : `${Math.round(bytes / 2 ** 30)} GB`);

function row(name, value, warn = false) {
  const el = document.createElement('div');
  el.className = warn ? 'ov-row warn' : 'ov-row';
  for (const text of [name, value]) { const s = document.createElement('span'); s.textContent = text; el.append(s); }
  return el;
}
function note(text, warn = false) {
  const el = document.createElement('p');
  el.className = warn ? 'ov-note warn' : 'ov-note';
  el.textContent = text;
  return el;
}
const fill = (id, ...els) => $(id).replaceChildren(...els);

function since(stamp) {
  const minutes = Math.floor((Date.now() - Date.parse(stamp)) / 60_000);
  if (!Number.isFinite(minutes) || minutes < 1) return '';
  return minutes < 60 ? ` for ${minutes} min` : minutes < 2880 ? ` for ${Math.floor(minutes / 60)} h` : ` for ${Math.floor(minutes / 1440)} days`;
}

function drawModel(m) {
  if (!m) { fill('#ovModel', note("Can't tell which model she uses.")); return; }
  const words = { ready: m.leaves ? 'ready' : 'loaded', asleep: 'asleep, wakes with her next answer', off: "her engine isn't answering" };
  fill('#ovModel', row(m.name, words[m.state] || 'unknown', m.state === 'off'),
    m.leaves ? note(`Leaves this computer: what you say to her is sent to ${m.leaves}.`, true)
      : note('What you say to her stays on your computer.'));
}

function drawNext(next) {
  if (!next) { fill('#ovNext', note("The calendar can't be read right now.")); return; }
  if (next.locked) {
    const b = document.createElement('button');
    b.className = 'secondary';
    b.textContent = 'Unlock on this phone';
    b.addEventListener('click', () => AppData.ask(load));
    fill('#ovNext', note('Your calendar is encrypted and locked.'), b);
    return;
  }
  if (!next.events.length) { fill('#ovNext', note('Nothing in the next two weeks.')); return; }
  fill('#ovNext', ...next.events.map((e) => {
    const b = document.createElement('button');
    b.className = 'pl-item event';
    b.style.setProperty('--c', `var(--ev-${e.color})`);
    const title = document.createElement('b'), when = document.createElement('span');
    title.textContent = e.title;
    when.textContent = railWhen(e);
    b.append(title, when);
    b.addEventListener('click', () => showView('planner'));
    return b;
  }));
}

function drawRunning(data) {
  const rows = data.running.map((r) => row(r.kind === 'job' ? `Coding job: ${r.name}` : NAMES[r.kind] || r.name || r.kind,
    `${STATES[r.state] || 'unknown'}${r.state === 'unknown' ? '' : since(r.started_at)}${typeof r.progress === 'number' ? `, ${r.progress}%` : ''}`));
  if (data.running.some((r) => r.state === 'unknown')) rows.push(note("Cerys Desktop on your computer stopped reporting, so this may be old."));
  if (data.running_unknown) rows.push(note("Part of this can't be checked right now."));
  else if (!data.running.length) rows.push(note('Nothing is running.'));
  fill('#ovRunning', ...rows);
}

function drawComputer({ disk, gpu, sent }) {
  const tight = disk && disk.free / disk.total < 0.05;
  fill('#ovComputer',
    row('Disk space', disk ? `${size(disk.free)} free of ${size(disk.total)}` : 'unknown', tight),
    ...(gpu ? [row('Graphics memory', `${(gpu.used / 2 ** 30).toFixed(1)} of ${size(gpu.total)}`)] : []),
    row('Left this computer today', !sent ? 'unknown' : sent.locked ? 'locked' : `${sent.count} ${sent.count === 1 ? 'request' : 'requests'}`));
}

const cards = () => { $('#ovNoCards').hidden = $('#ovCards').children.length > 0; };
new MutationObserver(cards).observe($('#ovCards'), { childList: true });

function drop() { for (const id of ['#ovModel', '#ovNext', '#ovRunning', '#ovComputer']) $(id).textContent = ''; }

let asked = 0;
async function load() {
  if (!here()) return;
  const mine = ++asked;
  loadPending();
  HerModels.load();
  try {
    const data = await (await api('/api/cerys-desktop/overview')).json();
    if (mine !== asked || !here()) return;
    drawModel(data.model);
    drawNext(data.next);
    drawRunning(data);
    drawComputer(data.computer);
    $('#ovMessage').textContent = '';
  } catch (err) {
    if (mine !== asked) return;
    drop();                                             // old numbers must not look like new ones
    $('#ovMessage').textContent = unreachable(err) ? "Can't reach your computer." : "The overview can't be read right now.";
  }
}

document.addEventListener('cerys-view', (e) => { if (e.detail === 'overview') load(); else { asked += 1; drop(); } });
document.addEventListener('cerys-model', load);               // she changed models
document.addEventListener('cerys-desktop-state', (e) => { if (e.detail.encryption === 'locked' && here()) load(); });
document.addEventListener('visibilitychange', () => {
  $('#ovCover').hidden = !(document.hidden && document.body.dataset.view === 'overview');
  if (!document.hidden) load();
});
setInterval(load, EVERY);
