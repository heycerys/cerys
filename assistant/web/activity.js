// Activity: the Think Tank's runs and councils, and what Cerys Desktop's add-ons found (server/cerys_app_api.py). Reading only.
// Memory only, like the Planner: dropped when Cerys Desktop locks or another page opens, covered in the background. Everything is put in
// as text, and an address in it can't be tapped. $, api, unreachable and AppData come from app.js and app-data.js.
const EVERY = 30_000;
const STATE = { completed: 'finished', done: 'finished', running: 'running', stopped: 'stopped before the end', failed: 'failed', partial: 'partly finished' };
const SCORES = { buildability: 'Buildable', timing: 'Timing', newness: 'New', competition: 'Competition', market_size: 'Market', helps_people: 'Helps people' };

let tab = 'tank', data = null, asked = 0;
const here = () => document.body.dataset.view === 'activity' && !document.hidden;
const make = (tag, cls = '', text = '') => {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text) el.textContent = text;
  return el;
};
const day = (stamp) => {
  const d = new Date(stamp);
  return Number.isNaN(d.getTime()) ? '' : d.toLocaleString([], { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
};
const many = (n, one, more = `${one}s`) => `${n} ${n === 1 ? one : more}`;
const score = (n) => (typeof n === 'number' ? n.toFixed(1) : '');
const percent = (n) => (typeof n === 'number' ? `${Math.round(n * 100)}%` : '');
const state = (s) => STATE[s] || s || 'unknown';
const note = (text) => make('p', 'ov-note', text);
const head = (text) => make('h3', '', text);

function item(title, lines, open = null) {
  const el = make(open ? 'button' : 'div', 'pl-item');
  el.append(make('b', '', title));
  for (const [text, bad] of lines) if (text) el.append(make('span', bad ? 'bad' : '', text));
  if (open) el.addEventListener('click', open);
  return el;
}
function row(name, value) {
  const el = make('div', 'ov-row');
  el.append(make('span', '', name), make('span', '', String(value)));
  return el;
}

// ---------------- the three parts ----------------
function drawTank(t) {
  if (!t.there) return [note("The Think Tank isn't on your computer.")];
  const out = [head('Runs')];
  if (!t.runs.length) out.push(note('No runs yet. Start one in Cerys Desktop on your computer.'));
  for (const r of t.runs) {
    const going = r.status === 'running' ? `running${r.stage ? `: ${r.stage}` : ''}${r.progress === null ? '' : `, ${Math.round(r.progress)}%`}` : state(r.status);
    const best = r.top[0];
    out.push(item(r.industry, [
      [`${day(r.started_at)} · ${going}`, r.status === 'failed'],
      [best ? `Best: ${best.title}${score(best.score) ? ` (${score(best.score)})` : ''}` : ''],
      [r.kept === null ? '' : `${many(r.kept, 'idea')} kept, ${r.cut ?? 0} cut, ${many(r.predictions ?? 0, 'prediction')}`],
    ], () => openRun(r)));
  }
  out.push(head('Councils'));
  if (!t.councils.length) out.push(note('No councils yet.'));
  for (const c of t.councils) {
    out.push(item(c.about, [[`${day(c.started_at)} · ${c.verdict || state(c.status)}`], [c.headline]], c.verdict ? () => openCouncil(c) : null));
  }
  return out;
}

// An add-on of Cerys Desktop's says itself what its page holds (its phone.py): notes, headings, numbers and items. Everything goes in as text.
const BLOCKS = { note, head, row, item };
const drawAddon = (part) => part.blocks.filter(([kind]) => Object.hasOwn(BLOCKS, kind)).map(([kind, ...rest]) => BLOCKS[kind](...rest));

const NAMES = { thinktank: ['tank', 'A run is going.'], council: ['tank', 'A council is in session.'] };
const nameOf = (kind) => NAMES[kind] || (data.addons || []).filter((a) => a.name === kind).map((a) => [a.name, a.doing || `${a.label} is running.`])[0] || [];
function live() {
  if (data.running === null) return [note("What is running now can't be checked.")];
  return data.running.filter((r) => nameOf(r.kind)[0] === tab)
    .map((r) => note(r.state === 'running' ? `${nameOf(r.kind)[1]}${typeof r.progress === 'number' ? ` ${r.progress}%` : ''}`
      : r.state === 'unknown' ? "Cerys Desktop on your computer stopped reporting, so it isn't known if this still runs." : `${nameOf(r.kind)[1].split(' is ')[0]}: ${r.state}.`));
}

// A tab for each add-on this copy has; the public one has none.
function tabs() {
  const list = document.querySelector('[data-act="tank"]').parentElement, wanted = data.addons || [];
  for (const b of list.querySelectorAll('[data-addon]')) if (!wanted.some((a) => a.name === b.dataset.act)) b.remove();
  for (const a of wanted) {
    if ([...list.children].some((b) => b.dataset.act === a.name)) continue;
    const b = make('button', 'tab', a.label);
    b.dataset.act = b.dataset.addon = a.name;
    b.setAttribute('role', 'tab');
    b.addEventListener('click', () => { tab = a.name; draw(); });
    list.append(b);
  }
  if (tab !== 'tank' && !wanted.some((a) => a.name === tab)) tab = 'tank';
}

function draw() {
  if (data) tabs();
  for (const b of document.querySelectorAll('[data-act]')) {
    const on = b.dataset.act === tab;
    b.classList.toggle('active', on);
    b.setAttribute('aria-selected', String(on));
  }
  if (!data) return;
  const addon = (data.addons || []).find((a) => a.name === tab);
  const part = addon ? addon.blocks && drawAddon(addon) : data.tank && drawTank(data.tank);
  $('#acBody').replaceChildren(...live(), ...(part || [note("This part can't be read right now.")]));
}

// ---------------- one run, one council ----------------
const say = (label, text) => { if (!text) return []; const p = make('p'); p.append(make('b', '', label), text); return [p]; };
function fold(title, parts) {
  const d = make('details');
  d.append(make('summary', '', title), ...parts.flat());
  return d;
}
function sheet(title, parts) {
  $('#acHead').textContent = title;
  $('#acDetail').replaceChildren(...parts.flat());
  if (!$('#acSheet').open) $('#acSheet').showModal();
}

function idea(i) {
  const scores = Object.entries(i.scores).filter(([, n]) => typeof n === 'number').map(([k, n]) => `${SCORES[k] || k} ${score(n)}`).join(' · ');
  return fold(`${i.title}${score(i.score) ? ` · ${score(i.score)}` : ''}`, [say('Problem', i.problem), say('Who has it', i.who_has_it),
    say('Solution', i.solution), say('How software does it', i.software_angle), say('Why now', i.why_now), say('Scores', scores),
    say('The judge', i.rationale), say('The critic', i.critic), say('What could go wrong', i.problems.join(' · '))]);
}
async function openRun(r) {
  const mine = ++asked;
  sheet(r.industry, [note('Loading…')]);
  try {
    const run = await (await api('/api/cerys-desktop/activity/run', { method: 'POST', json: { id: r.id } })).json();
    if (mine !== asked || !$('#acSheet').open) return;
    const kept = run.ideas.filter((i) => i.status !== 'cut'), cut = run.ideas.filter((i) => i.status === 'cut');
    sheet(run.industry, [note(`${day(run.started_at)} · ${state(run.status)}`), run.error ? [note(run.error)] : [], run.notes.map(note),
      head(`Ideas (${kept.length})`), kept.map(idea), kept.length ? [] : [note('None.')],
      head(`Predictions (${run.all_predictions.length})`),
      run.all_predictions.map((p) => fold(`${p.what_breaks}${percent(p.confidence) ? ` · ${percent(p.confidence)}` : ''}`,
        [say('Who it hits', p.who_it_hits), say('When', p.horizon), say('Check back', p.check_back_date), say('Outcome', p.outcome), say('Why', p.reasoning)])),
      cut.length ? [head(`Cut by the critic (${cut.length})`), ...cut.map(idea)] : []]);
  } catch (err) { if (mine === asked) failed(err, true); }
}
function openCouncil(c) {
  sheet(c.verdict, [note(c.about), say('In short', c.headline), say('Why', c.reasoning), say('What should change', c.changes.join(' · ')),
    say('Best point for it', c.for), say('Best point against it', c.against), say('The Pragmatist', c.pragmatist)]);
}

// ---------------- loading and dropping ----------------
function drop() {
  asked += 1;
  data = null;
  $('#acBody').textContent = $('#acMessage').textContent = '';
  $('#acUnlock').hidden = true;
  if ($('#acSheet').open) $('#acSheet').close();
}
function failed(err, inSheet = false) {
  const text = err?.message || '';
  if (/^Cerys Desktop is locked/.test(text)) {
    drop();
    $('#acMessage').textContent = "Cerys Desktop's data is encrypted and locked.";
    $('#acUnlock').hidden = false;
    return;
  }
  const words = unreachable(err) ? "Can't reach your computer." : text ? `${text[0].toUpperCase()}${text.slice(1)}.` : "This can't be read right now.";
  if (inSheet) { $('#acDetail').replaceChildren(note(words)); return; }
  drop();                                                // old results must not look like new ones
  $('#acMessage').textContent = words;
}
let turn = 0;
async function load() {
  if (!here()) return;
  const mine = ++turn;
  try {
    const got = await (await api('/api/cerys-desktop/activity')).json();
    if (mine !== turn || !here()) return;
    data = got;
    $('#acMessage').textContent = '';
    $('#acUnlock').hidden = true;
    draw();
  } catch (err) { if (mine === turn && here()) failed(err); }
}

for (const b of document.querySelectorAll('[data-act]')) b.addEventListener('click', () => { tab = b.dataset.act; draw(); });
$('#acUnlock').addEventListener('click', () => AppData.ask(load));
$('#acClose').addEventListener('click', () => $('#acSheet').close());
$('#acSheet').addEventListener('close', () => { $('#acHead').textContent = $('#acDetail').textContent = ''; });
document.addEventListener('cerys-view', (e) => { if (e.detail === 'activity') load(); else { turn += 1; drop(); } });
document.addEventListener('cerys-desktop-state', (e) => { if (e.detail.encryption === 'locked' && here()) load(); });
document.addEventListener('visibilitychange', () => {
  $('#acCover').hidden = !(document.hidden && document.body.dataset.view === 'activity');
  if (!document.hidden) load();
});
setInterval(load, EVERY);
