// Cerys Desktop's calendar and notes in the Cerys app (server/cerys_app_api.py; sessions/p97-phone.md). The third tab, Tasks, is tasks.js.
//
// Everything is in memory only: nothing goes into the phone's storage, and what is on screen is dropped when the data locks and
// covered while the app is in the background. Text is always put in as text, never as HTML. The date logic is Cerys Desktop's own file.
// $, api, unreachable and AppData come from app.js and app-data.js.
import {
  DAY_REMINDERS, EVENT_COLORS, REMINDERS, REPEATS, addDays, addMinutes, addMonths, byDay, dayLabel, firstWeekday, fromForm, isDay,
  isTime, minutesBetween, monthGrid, monthLabel, newEvent, shortDay, splitTags, toForm, todayKey, weekdayLabels, whenLabel,
} from './planner-dates.js?v=cerys29';
import * as Tasks from './tasks.js?v=cerys29';

const SPAN = 30;                    // days in one part of the list
const SAVE_AFTER = 1200;            // ms of quiet before a note is saved

const post = async (path, json) => (await api(`/api/cerys-desktop/planner/${path}`, { method: 'POST', json })).json();
const make = (tag, cls = '', text = '') => {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text) el.textContent = text;
  return el;
};
const sentence = (err) => {
  if (unreachable(err)) return "Can't reach your computer. Nothing is kept here to send later, so leave this open and try again.";
  const text = err?.message || "That didn't work";
  return `${text[0].toUpperCase()}${text.slice(1).replace(/\.$/, '')}.`;
};
const isLocked = (err) => /^the Planner is locked/.test(err?.message || '');
const isClash = (err) => /changed somewhere else/.test(err?.message || '');

let tab = 'calendar';
let from = todayKey();              // the list's first day
let days = SPAN;
let month = from.slice(0, 7);       // the small month
let asked = 0;

const here = () => document.body.dataset.view === 'planner';

// ---------------- showing and dropping ----------------
function drop() {                   // forget what is on screen
  asked += 1;
  for (const id of ['#plDays', '#plGrid', '#plNoteList']) $(id).textContent = '';
  $('#plMessage').textContent = '';
  Tasks.drop();
}

function showLocked(isLockedNow) {
  const locked = isLockedNow && tab !== 'tasks';      // her brain keeps the tasks; Cerys Desktop's lock isn't theirs
  $('#plTasks').hidden = tab !== 'tasks';
  $('#plLocked').hidden = !locked;
  $('#plCalendar').hidden = locked || tab !== 'calendar';
  $('#plNotes').hidden = locked || tab !== 'notes';
  $('#plAdd').hidden = locked;
}

function failed(err) {
  if (isLocked(err)) { drop(); showLocked(true); AppData.refresh(); return; }
  $('#plMessage').textContent = sentence(err);
}

async function load() {
  if (!here()) return;
  showLocked(false);
  await (tab === 'calendar' ? loadCalendar() : tab === 'notes' ? loadNotes() : Tasks.load());
}

function setTab(next) {
  if (tab === 'tasks') Tasks.drop();
  tab = next;
  asked += 1;                       // an answer for the other tab doesn't write over this one's message
  for (const [id, name] of [['#plTabCalendar', 'calendar'], ['#plTabNotes', 'notes'], ['#plTabTasks', 'tasks']]) {
    $(id).classList.toggle('active', tab === name);
    $(id).setAttribute('aria-selected', String(tab === name));
  }
  $('#plAdd').setAttribute('aria-label', { calendar: 'New event', notes: 'New note', tasks: 'New task' }[tab]);
  $('#plMessage').textContent = '';
  load();
}

// ---------------- calendar ----------------
async function loadCalendar() {
  const mine = ++asked;
  const grid = monthGrid(month, firstWeekday());
  const open = !$('#plGrid').hidden;
  const last = addDays(from, days - 1);
  const wantFirst = open && grid[0] < from ? grid[0] : from;
  const wantLast = open && grid[41] > last ? grid[41] : last;
  $('#plMonth').textContent = monthLabel(month);
  try {
    const found = await post('events', { start: wantFirst, end: wantLast });
    if (mine !== asked) return;
    const map = byDay(found.events, wantFirst, wantLast);
    drawDays(map, last);
    if (open) drawGrid(map, grid);
    $('#plMessage').textContent = found.unreadable ? 'Some of the calendar on your computer can\'t be read. Those files were left as they are.' : '';
  } catch (err) { if (mine === asked) failed(err); }
}

function drawDays(map, last) {
  const box = $('#plDays');
  box.textContent = '';
  const today = todayKey();
  for (let day = from; day <= last; day = addDays(day, 1)) {
    const events = map.get(day) || [];
    if (!events.length && day !== from) continue;
    const part = make('section', 'pl-day');
    part.append(make('h3', day === today ? 'today' : '', day === today ? `Today, ${dayLabel(day)}` : dayLabel(day)));
    if (!events.length) part.append(make('p', 'muted', 'Nothing on this day.'));
    for (const event of events) {
      const item = make('button', 'pl-item event');
      item.style.setProperty('--c', `var(--ev-${event.color})`);
      item.append(make('b', '', event.title), make('span', '', [whenLabel(event), event.location].filter(Boolean).join(' · ')));
      item.addEventListener('click', () => openEvent(event));
      part.append(item);
    }
    box.append(part);
  }
}

function drawGrid(map, grid) {
  const box = $('#plGrid');
  box.textContent = '';
  for (const name of weekdayLabels(firstWeekday())) box.append(make('span', 'wd', name));
  for (const day of grid) {
    const cell = make('button', '', String(Number(day.slice(8))));
    cell.classList.toggle('other', !day.startsWith(month));
    cell.classList.toggle('today', day === todayKey());
    cell.setAttribute('aria-pressed', String(day === from));
    const events = map.get(day) || [];
    cell.setAttribute('aria-label', `${dayLabel(day)}, ${events.length || 'no'} event${events.length === 1 ? '' : 's'}`);
    const dots = make('span', 'pl-dots');
    for (const event of events.slice(0, 3)) {
      const dot = make('i');
      dot.style.setProperty('--c', `var(--ev-${event.color})`);
      dots.append(dot);
    }
    cell.append(dots);
    cell.addEventListener('click', () => goTo(day));
    box.append(cell);
  }
}

function goTo(day) {
  from = day;
  days = SPAN;
  month = day.slice(0, 7);
  loadCalendar();
}

function moveMonth(count) {
  month = addMonths(month, count);
  if ($('#plGrid').hidden) goTo(month === todayKey().slice(0, 7) ? todayKey() : `${month}-01`);
  else loadCalendar();
}

// ---------------- one event ----------------
const form = $('#plEventForm');
let current = null;                 // the event as it was opened
let opened = '';                    // the form as it was opened, to know whether anything changed

const fill = (select, rows) => { for (const [value, label] of rows) select.append(new Option(label, value)); };
fill(form.repeat, REPEATS);
fill(form.remind, REMINDERS);
fill(form.remind_day, DAY_REMINDERS);
for (const [id, label] of EVENT_COLORS) {
  const button = make('button');
  button.type = 'button';
  button.dataset.color = id;
  button.style.setProperty('--c', `var(--ev-${id})`);
  button.setAttribute('role', 'radio');
  button.setAttribute('aria-label', label);
  button.addEventListener('click', () => setColor(id));
  $('#plColors').append(button);
}

function setColor(id) {
  form.dataset.color = id;
  for (const b of $('#plColors').children) b.setAttribute('aria-checked', String(b.dataset.color === id));
}

const FIELDS = ['title', 'start_day', 'start_time', 'end_day', 'end_time', 'repeat', 'until', 'remind', 'remind_day', 'remind_time', 'location', 'details'];
function readForm() {
  const out = { all_day: form.all_day.checked, color: form.dataset.color };
  for (const name of FIELDS) out[name] = form.elements[name].value;
  return out;
}

function fitForm() {
  const allDay = form.all_day.checked;
  form.start_time.hidden = form.end_time.hidden = allDay;
  $('#plUntil').hidden = form.repeat.value === 'none';
  $('#plRemind').hidden = allDay;
  $('#plRemindDay').hidden = !allDay;
  form.remind_time.hidden = form.remind_day.value === 'none';
}

function openEvent(event) {
  current = event;
  const values = toForm(event);
  form.all_day.checked = values.all_day;
  for (const name of FIELDS) form.elements[name].value = values[name];
  setColor(values.color);
  fitForm();
  const repeats = !!event.id && event.repeat !== 'none';
  $('#plEventHead').textContent = event.id ? 'Event' : 'New event';
  $('#plSeries').hidden = !repeats;
  $('#plEventSkip').hidden = !(repeats && event.day);
  if (event.day) $('#plEventSkip').textContent = `Remove ${shortDay(event.day)} only`;
  $('#plEventDelete').hidden = !event.id;
  $('#plEventDelete').textContent = repeats ? 'Delete all…' : 'Delete…';
  eventError(null);
  opened = JSON.stringify(readForm());
  before = startStamp();
  if (!$('#plEvent').open) $('#plEvent').showModal();
}

function eventError(err) {
  $('#plEventError').textContent = err ? (isClash(err) ? 'This event was changed somewhere else since you opened it. Yours is still here.'
    : isLocked(err) ? 'Your data was locked meanwhile. Unlock it to save.' : sentence(err)) : '';
  $('#plEventClash').hidden = !isClash(err);
}

// Moving the start moves the end with it, so the length stays the same.
const startStamp = () => `${form.start_day.value}T${form.all_day.checked ? '00:00' : form.start_time.value}`;
let before = '';
function moveStart() {
  const now = startStamp();
  const end = `${form.end_day.value}T${form.all_day.checked ? '00:00' : form.end_time.value}`;
  const good = (s) => isDay(s.slice(0, 10)) && isTime(s.slice(11));
  if (good(before) && good(now) && good(end)) {
    const moved = addMinutes(now, Math.max(0, minutesBetween(before, end)));
    form.end_day.value = moved.slice(0, 10);
    if (!form.all_day.checked) form.end_time.value = moved.slice(11);
  }
  if (good(now)) before = now;
}

async function eventWork(work) {
  const buttons = $('#plEvent').querySelectorAll('button');
  buttons.forEach((b) => { b.disabled = true; });
  eventError(null);
  try {
    await work();
    $('#plEvent').close();
    load();
  } catch (err) {
    eventError(err);
    if (isLocked(err)) AppData.ask(() => $('#plEventError').textContent = 'Unlocked. Tap Save again.');
  } finally { buttons.forEach((b) => { b.disabled = false; }); }
}

const saveEvent = () => eventWork(() => post('event/save', { id: current.id, event: fromForm(readForm()), updated: current.updated }));

function closeEvent() {
  if (JSON.stringify(readForm()) !== opened && !window.confirm('Close without saving this event?')) return;
  $('#plEvent').close();
}

async function eventClash(choice) {
  try {
    const { event } = await post('event', { id: current.id });
    if (choice === 'theirs') openEvent(event);
    else { current = { ...current, updated: event.updated }; saveEvent(); }
  } catch (err) { eventError(err); }
}

// ---------------- notes ----------------
let draft = null;                   // { id, rev } of the open note
let dirty = false;
let saving = null;                  // the save on its way
let timer = null;
let clash = false;
let searchTimer = null;

async function loadNotes() {
  const mine = ++asked;
  try {
    const found = await post('notes', { query: $('#plSearch').value });
    if (mine !== asked) return;
    const box = $('#plNoteList');
    box.textContent = '';
    for (const note of found.notes) {
      const item = make('button', 'pl-item note');
      const tags = note.tags.map((t) => `#${t}`).join(' ');
      item.append(make('b', '', (note.pinned ? '⌃ ' : '') + (note.title || 'Untitled')));
      if (note.preview) item.append(make('span', '', note.preview));
      if (tags) item.append(make('span', '', tags));
      item.addEventListener('click', () => openNote(note.id));
      box.append(item);
    }
    $('#plMessage').textContent = found.unreadable ? 'Some notes on your computer can\'t be read. Those files were left as they are.'
      : found.notes.length ? '' : $('#plSearch').value.trim() ? 'No notes match.' : 'No notes yet.';
  } catch (err) { if (mine === asked) failed(err); }
}

function showNote(note) {
  clearTimeout(timer);
  draft = { id: note.id || '', rev: note.rev || '' };
  $('#plNoteTitle').value = note.title || '';
  $('#plNoteBody').value = note.body || '';
  $('#plNoteTags').value = (note.tags || []).join(', ');
  $('#plNotePin').checked = !!note.pinned;
  $('#plNoteDelete').hidden = !note.id;
  dirty = false;
  noteError(null);
  $('#plNoteState').textContent = note.id ? 'Saved' : 'New note';
  setPreview(false);
  if (!$('#plNote').open) $('#plNote').showModal();
}

async function openNote(id) {
  try { showNote((await post('note', { id })).note); } catch (err) { failed(err); }
}

function noteError(err) {
  clash = isClash(err);
  $('#plNoteError').textContent = err ? (clash ? 'This note was changed somewhere else since you opened it. Yours is still here.'
    : isLocked(err) ? 'Your data was locked meanwhile. Unlock it to save.' : sentence(err)) : '';
  $('#plNoteClash').hidden = !clash;
  if (err) $('#plNoteState').textContent = 'Not saved';
}

function edited() {
  dirty = true;
  $('#plNoteState').textContent = 'Not saved yet';
  if (clash) return;                // the owner chooses first
  clearTimeout(timer);
  timer = setTimeout(saveNote, SAVE_AFTER);
}

const blank = () => !draft?.id && !$('#plNoteTitle').value.trim() && !$('#plNoteBody').value.trim();

/** Save the open note. True when there is nothing left to save. */
async function saveNote() {
  clearTimeout(timer);
  while (saving) await saving;
  if (!draft || !dirty || clash) return !dirty;
  if (blank()) { dirty = false; return true; }
  const mine = draft;
  dirty = false;
  $('#plNoteState').textContent = 'Saving…';
  saving = post('note/save', {
    id: mine.id, rev: mine.rev, title: $('#plNoteTitle').value, body: $('#plNoteBody').value,
    tags: splitTags($('#plNoteTags').value), pinned: $('#plNotePin').checked,
  }).then(({ note }) => {
    mine.id = note.id;
    mine.rev = note.rev;
    if (draft !== mine) return;
    noteError(null);
    $('#plNoteDelete').hidden = false;
    $('#plNoteState').textContent = dirty ? 'Not saved yet' : 'Saved';
  }, (err) => {
    if (draft !== mine) return;
    dirty = true;
    noteError(err);
    if (isLocked(err)) AppData.ask(saveNote);
  });
  await saving;
  saving = null;
  return !dirty;
}

async function closeNote() {
  if (!(await saveNote()) && !window.confirm("This note isn't saved. Close it and lose the changes?")) return;
  endNote();
  loadNotes();
}

function endNote() {
  clearTimeout(timer);
  draft = null;
  dirty = clash = false;
  for (const id of ['#plNoteTitle', '#plNoteBody', '#plNoteTags']) $(id).value = '';
  $('#plNoteView').textContent = '';
  if ($('#plNote').open) $('#plNote').close();
}

async function noteClash(choice) {
  try {
    const { note } = await post('note', { id: draft.id });
    if (choice === 'theirs') { showNote(note); return; }
    draft.rev = note.rev;
    clash = false;
    dirty = true;
    saveNote();
  } catch (err) { noteError(err); }
}

async function deleteNote() {
  if (!draft?.id || !window.confirm(`Delete “${$('#plNoteTitle').value || 'Untitled'}”?\n\nThere is no undo.`)) return;
  clearTimeout(timer);
  while (saving) await saving;
  try {
    await post('note/delete', { id: draft.id, rev: draft.rev, confirm: true });
    endNote();
    loadNotes();
  } catch (err) { noteError(err); }
}

// ---------------- Markdown, as elements ----------------
const INLINE = /(`[^`\n]+`)|(\*\*[^*\n]+\*\*)|(\*[^*\s][^*\n]*\*|_[^_\s][^_\n]*_)|(~~[^~\n]+~~)/g;
function inline(el, text) {
  let at = 0;
  for (const m of text.matchAll(INLINE)) {
    el.append(text.slice(at, m.index));
    const [tag, cut] = m[1] ? ['code', 1] : m[2] ? ['strong', 2] : m[3] ? ['em', 1] : ['s', 2];
    el.append(make(tag, '', m[0].slice(cut, -cut)));
    at = m.index + m[0].length;
  }
  el.append(text.slice(at));
  return el;
}

/** A small, safe part of Markdown. Links stay text: nothing in a note can open a page. */
export function markdown(text) {
  const out = document.createDocumentFragment();
  const lines = text.split('\n');
  let list = null, para = null;
  const end = () => { list = para = null; };
  for (let i = 0; i < lines.length; i += 1) {
    const line = lines[i];
    let m;
    if (/^\s*```/.test(line)) {
      const code = [];
      for (i += 1; i < lines.length && !/^\s*```/.test(lines[i]); i += 1) code.push(lines[i]);
      const pre = make('pre');
      pre.append(make('code', '', code.join('\n')));
      out.append(pre);
      end();
    } else if ((m = /^(#{1,4})\s+(.*)$/.exec(line))) {
      out.append(inline(make(`h${m[1].length + 1}`), m[2]));
      end();
    } else if ((m = /^\s*(?:([-*+])|\d+[.)])\s+(?:\[([ xX])\]\s+)?(.*)$/.exec(line))) {
      const kind = m[1] ? 'UL' : 'OL';
      if (list?.tagName !== kind) { list = make(kind.toLowerCase()); out.append(list); }
      const item = make('li', m[2] ? 'task' : '');
      if (m[2]) item.append(m[2] === ' ' ? '☐ ' : '☑ ');
      list.append(inline(item, m[3]));
      para = null;
    } else if ((m = /^>\s?(.*)$/.exec(line))) {
      out.append(inline(make('blockquote'), m[1]));
      end();
    } else if (!line.trim()) end();
    else if (para) { para.append(make('br')); inline(para, line); }
    else { list = null; para = inline(make('p'), line); out.append(para); }
  }
  return out;
}

function setPreview(on) {
  $('#plNotePreview').setAttribute('aria-pressed', String(on));
  $('#plNotePreview').textContent = on ? 'Edit' : 'Preview';
  $('#plNoteBody').hidden = on;
  $('#plNoteView').hidden = !on;
  $('#plNoteView').textContent = '';
  if (on) $('#plNoteView').append(markdown($('#plNoteBody').value));
}

// ---------------- wiring ----------------
$('#plTabCalendar').addEventListener('click', () => setTab('calendar'));
$('#plTabNotes').addEventListener('click', () => setTab('notes'));
$('#plTabTasks').addEventListener('click', () => setTab('tasks'));
$('#plUnlock').addEventListener('click', () => AppData.ask(load));
$('#plPrev').addEventListener('click', () => moveMonth(-1));
$('#plNext').addEventListener('click', () => moveMonth(1));
$('#plToday').addEventListener('click', () => goTo(todayKey()));
$('#plMonth').addEventListener('click', () => {
  $('#plGrid').hidden = !$('#plGrid').hidden;
  $('#plMonth').setAttribute('aria-expanded', String(!$('#plGrid').hidden));
  loadCalendar();
});
$('#plMore').addEventListener('click', () => { days = Math.min(days + SPAN, 360); loadCalendar(); });
$('#plAdd').addEventListener('click', () => (tab === 'calendar' ? openEvent(newEvent(from)) : tab === 'notes' ? showNote({}) : Tasks.create()));
$('#plSearch').addEventListener('input', () => { clearTimeout(searchTimer); searchTimer = setTimeout(loadNotes, 250); });

form.addEventListener('submit', (e) => { e.preventDefault(); saveEvent(); });
form.addEventListener('change', (e) => {
  if (['start_day', 'start_time'].includes(e.target.name)) moveStart();
  fitForm();
});
$('#plEventClose').addEventListener('click', closeEvent);
$('#plEvent').addEventListener('cancel', (e) => { e.preventDefault(); closeEvent(); });
$('#plEventSkip').addEventListener('click', () => eventWork(() => post('event/skip', { id: current.id, day: current.day, updated: current.updated })));
$('#plEventDelete').addEventListener('click', () => {
  const all = current.repeat !== 'none' ? '\n\nIt repeats: every day it is on goes, past and future.' : '\n\nThere is no undo.';
  if (window.confirm(`Delete “${current.title}”?${all}`)) {
    eventWork(() => post('event/delete', { id: current.id, updated: current.updated, confirm: true }));
  }
});
$('#plEventClash').addEventListener('click', (e) => { if (e.target.dataset.clash) eventClash(e.target.dataset.clash); });

for (const id of ['#plNoteTitle', '#plNoteBody', '#plNoteTags']) $(id).addEventListener('input', edited);
$('#plNotePin').addEventListener('change', edited);
$('#plNoteClose').addEventListener('click', closeNote);
$('#plNote').addEventListener('cancel', (e) => { e.preventDefault(); closeNote(); });
$('#plNotePreview').addEventListener('click', () => setPreview($('#plNoteView').hidden));
$('#plNoteDelete').addEventListener('click', deleteNote);
$('#plNoteClash').addEventListener('click', (e) => { if (e.target.dataset.clash) noteClash(e.target.dataset.clash); });

AppData.beforeLock(saveNote);
document.addEventListener('cerys-view', (e) => { if (e.detail === 'planner') load(); else drop(); });
document.addEventListener('cerys-desktop-state', (e) => {
  if (e.detail.encryption !== 'locked') return;
  drop();
  if (here()) showLocked(true);
  if (!dirty) endNote();                                    // an unsaved note stays open until it is saved or closed
  if ($('#plEvent').open && JSON.stringify(readForm()) === opened) $('#plEvent').close();
});
document.addEventListener('visibilitychange', () => {
  $('#cover').hidden = !(document.hidden && here());
  if (document.hidden) { if (dirty) saveNote(); return; }
  if (here()) AppData.refresh().then((s) => { if (s.encryption !== 'locked' && !$('#plNote').open && !$('#plEvent').open) load(); });
});
// What is on screen goes when the time is up, also when the phone is just lying there.
setInterval(() => { if (here() && !document.hidden) AppData.refresh(); }, 60_000);
