// The Planner's Tasks on the phone: what her brain runs by itself (server/scheduled.py). The same page is in Cerys Desktop, with the same words
// (planner-tasks.js is Cerys Desktop's own file). Memory only: dropped when another page or tab opens, covered in the background. Everything
// is put in as text. They aren't part of Cerys Desktop's encrypted data, so this tab needs no unlock. $, api and unreachable come from app.js.
import { KINDS, LIMITS, NOTIFY, REPEATS, WEEKDAYS, fromForm, last, moment, newForm, notifyOf, riskText, state, summary, toForm } from './planner-tasks.js?v=cerys30';

const QUICK = 2000, SLOW = 8000;    // ms between looks: while something runs or waits, and otherwise
let info = null;
let open = 0;                       // the task whose runs are shown
let busy = false;
let on = false;                     // this tab is on screen
let asked = 0;
let timer = null;

const make = (tag, cls = '', text = '') => {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text) el.textContent = text;
  return el;
};
const sentence = (err) => {
  if (unreachable(err)) return "Can't reach your computer.";
  const text = err?.message || "That didn't work";
  return `${text[0].toUpperCase()}${text.slice(1).replace(/\.$/, '')}.`;
};
const ask = async (method, path, json) => (await api(`/api/tasks${path}`, { method, ...(json ? { json } : {}) })).json();

export function drop() {
  on = false;
  asked += 1;
  clearTimeout(timer);
  info = null;
  open = 0;
  $('#tkList').textContent = $('#tkSummary').textContent = '';
}

export async function load() {
  on = true;
  clearTimeout(timer);
  const mine = ++asked;
  if (!document.hidden) {
    try {
      const got = await ask('GET', '');
      if (mine !== asked) return;
      info = { available: true, on: got.enabled, tasks: got.tasks };
      $('#plMessage').textContent = '';
      draw();
    } catch (err) {
      if (mine !== asked) return;
      $('#plMessage').textContent = sentence(err);
    }
  }
  timer = setTimeout(load, info?.tasks.some((t) => t.running || t.waiting) ? QUICK : SLOW);
}

/** One tap: do it, then show how things really stand, also after a refusal. */
async function act(work) {
  if (busy) return;
  busy = true;
  asked += 1;                       // an answer still on its way is from before this
  draw();
  let problem = '';
  try { await work(); } catch (err) { problem = sentence(err); }
  busy = false;
  if (!on) return;
  await load();
  if (problem) $('#plMessage').textContent = problem;
}
const change = (task, fields) => act(() => ask('PUT', `/${task.id}`, fields));
const run = (task) => act(async () => {
  const answer = await ask('POST', `/${task.id}/run`);
  if (answer.status === 'defer' || answer.status === 'skipped') throw new Error(answer.summary);
  open = task.id;
});

function button(text, cls, work, off = false) {
  const b = make('button', cls, text);
  b.disabled = busy || off;
  b.addEventListener('click', work);
  return b;
}

function card(task) {
  const [mode, says] = state(task, info.on);
  const [went, how] = last(task);
  const el = make('article', `tk-card ${mode}`);
  el.dataset.task = task.id;
  const head = make('button', 'tk-top');
  head.setAttribute('aria-expanded', String(open === task.id));
  const title = make('span', 'tk-head');
  title.append(make('i', 'dot'), make('b', '', task.name), make('small', '', task.kind === 'ai' ? 'Cerys' : 'Command'));
  head.append(title, make('span', 'tk-when', task.when), make('span', `tk-what ${task.kind}`, task.kind === 'ai' ? task.prompt : task.command),
    make('span', 'tk-says', says), make('span', `tk-went ${went}`, how));
  head.addEventListener('click', () => { open = open === task.id ? 0 : task.id; draw(); });
  el.append(head);
  if (task.needs_approval) {
    const box = make('div', 'tk-approve');
    box.append(make('p', '', `${riskText(task)} Read the command above; it only runs once you approve it.`),
      button('Approve and switch on', 'danger', () => change(task, { approved: true, enabled: true })));
    el.append(box);
  }
  if (open !== task.id) return el;
  if (task.last_result) el.append(make('pre', 'tk-result', task.last_result));
  if (task.log.length > 1) {
    const runs = make('ol', 'tk-runs');
    for (const past of task.log.slice(0, -1).reverse()) runs.append(make('li', past.status, `${moment(past.ts)}: ${past.summary}`));
    el.append(runs);
  }
  const row = make('div', 'row-actions');
  if (!task.needs_approval) {
    row.append(button(task.running ? 'Running…' : 'Run now', 'secondary', () => run(task), task.running),
      button(task.enabled ? 'Pause' : 'Resume', 'secondary', () => change(task, { enabled: !task.enabled })));
  }
  row.append(button('Edit', 'secondary', () => show(toForm(task))));
  el.append(row);
  return el;
}

function draw() {
  if (!info) return;
  $('#tkOn').checked = info.on;
  $('#tkOn').disabled = busy;
  $('#tkSummary').textContent = info.tasks.length ? summary(info)
    : 'Nothing runs by itself yet. A task is a command on your computer, or something to ask Cerys, at the times you choose. You can also ask her to set one up.';
  $('#tkList').replaceChildren(...info.tasks.map(card));
}

// ---------------- one task ----------------
const form = $('#tkForm');
let ident = null, chosen = '', opened = '';      // the task's number, the notification chosen by hand, the form as it was opened
const FIELDS = ['name', 'kind', 'command', 'cwd', 'prompt', 'repeat', 'day', 'at', 'time', 'minute', 'weekday', 'notify', 'timeout_s'];
const fill = (select, rows) => { for (const [value, label] of rows) select.append(new Option(label, value)); };
for (const [name, rows] of [['kind', KINDS], ['repeat', REPEATS], ['weekday', WEEKDAYS], ['notify', NOTIFY], ['timeout_s', LIMITS]]) fill(form.elements[name], rows);

function read() {
  const out = { id: ident, catch_up: form.catch_up.checked };
  for (const name of FIELDS) out[name] = form.elements[name].value;
  return out;
}

function fit() {
  const { kind, repeat } = read();
  if (!chosen) form.notify.value = notifyOf({ kind, notify: '' });
  $('#tkCommand').hidden = kind !== 'command';
  $('#tkPrompt').hidden = kind !== 'ai';
  $('#tkOnce').hidden = repeat !== 'once';
  $('#tkMinute').hidden = repeat !== 'hourly';
  $('#tkTime').hidden = repeat === 'once' || repeat === 'hourly';
  form.weekday.hidden = repeat !== 'weekly';
  $('#tkHint').textContent = kind === 'command'
    ? "It runs with nobody there to answer or tap. One that can delete files or send data out waits for your approval first; what a script does inside isn't checked."
    : "She answers on her own engine when the GPU is free. She has no tools then: she can't look anything up, change anything or send anything.";
}

function show(values) {
  ident = values.id;
  chosen = values.notify;
  if (![...form.timeout_s.options].some((o) => o.value === values.timeout_s)) form.timeout_s.append(new Option(`${values.timeout_s} seconds`, values.timeout_s));
  for (const name of FIELDS) form.elements[name].value = values[name];
  form.catch_up.checked = values.catch_up;
  $('#tkKind').hidden = !!ident;                  // what kind a task is never changes
  $('#tkHead').textContent = ident ? 'Task' : 'New task';
  $('#tkDelete').hidden = !ident;
  $('#tkError').textContent = '';
  fit();
  opened = JSON.stringify(read());
  if (!$('#tkSheet').open) $('#tkSheet').showModal();
}
export const create = () => show(newForm());

async function work(does) {
  const buttons = $('#tkSheet').querySelectorAll('button');
  buttons.forEach((b) => { b.disabled = true; });
  $('#tkError').textContent = '';
  try {
    await does();
    $('#tkSheet').close();
    load();
  } catch (err) { $('#tkError').textContent = sentence(err); }
  finally { buttons.forEach((b) => { b.disabled = false; }); }
}

function close() {
  if (JSON.stringify(read()) !== opened && !window.confirm('Close without saving this task?')) return;
  $('#tkSheet').close();
}

form.addEventListener('change', (e) => { if (e.target.name === 'notify') chosen = form.notify.value; fit(); });
form.addEventListener('submit', (e) => {
  e.preventDefault();
  work(async () => {
    const { kind, ...task } = fromForm(read());
    await (ident ? ask('PUT', `/${ident}`, task) : ask('POST', '', { kind, ...task }));
  });
});
$('#tkClose').addEventListener('click', close);
$('#tkSheet').addEventListener('cancel', (e) => { e.preventDefault(); close(); });
$('#tkDelete').addEventListener('click', () => {
  if (window.confirm(`Delete “${form.elements.name.value}”?\n\nWhat its runs printed goes with it. There is no undo.`)) work(() => ask('DELETE', `/${ident}`));
});
$('#tkOn').addEventListener('change', (e) => {
  const enabled = e.target.checked;               // read before act() draws what still counts
  act(() => ask('PUT', '/enabled', { enabled }));
});
document.addEventListener('visibilitychange', () => { if (on && !document.hidden) load(); });
