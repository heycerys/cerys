'use strict';
// Assistant PWA. Plain JS, no build step.
// Voice path: MediaRecorder (audio/mp4 on iOS) -> /api/stt (faster-whisper) -> /api/chat (SSE)
//             -> sentence chunks -> /api/tts (Kokoro) -> one reused <audio> element.
// Three views: her brain (home: tap her to talk, hands-free), the chat, and settings, reached from the
// menu at the top left. The brain is Cerys Desktop's brain (brain.js) and lights up from the same live feed (GET /api/activity).

const $ = (s) => document.querySelector(s);
const store = {
  get(k, d) { try { const v = localStorage.getItem(k); return v === null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch {} },
  del(k) { try { localStorage.removeItem(k); } catch {} },
};

const Words = window.CerysWords;         // words.js reads her Markdown, chat-words.js draws it
const S = {
  token: store.get('token', ''),
  cid: null,
  phase: 'idle',
  speak: store.get('speak', true),
  // Her voice is one shared choice on the brain (set here or in Cerys Desktop's Brain module). A voice this phone chose before
  // that is moved to the brain once (loadVoices) and then forgotten here.
  oldVoice: store.get('voice', null),
  speed: store.get('speed', null),
  volume: store.get('volume', 100),   // Settings → Cerys's volume, percent
  aac: store.get('ttsAac', true),     // smaller AAC audio; off falls back to WAV
  barge: store.get('vcBarge', false),
  chatAbort: null,
  turn: null,        // timing info for the current turn
  photo: null,       // photo waiting to be sent: { dataUrl, url }
  location: null,    // { lat, lon, accuracy } attached to the next message only
  locSeq: 0,
  offline: false,    // home (the workstation) didn't answer; see "Fallback" below
  view: 'brain',     // brain (home) | chat | settings
};

// ---------------- API ----------------
async function api(path, opts = {}) {
  const headers = Object.assign({}, opts.headers || {}, { Authorization: 'Bearer ' + S.token });
  if (opts.json !== undefined) { headers['Content-Type'] = 'application/json'; opts.body = JSON.stringify(opts.json); }
  const res = await fetch(path, Object.assign({}, opts, { headers }));
  if (res.status === 401) { showTokenDialog('Token rejected. Enter it again.'); throw new Error('unauthorized'); }
  if (!res.ok) {
    let msg = res.status + '';
    try { const j = await res.json(); msg = j.detail || j.error || msg; } catch {}
    throw new Error(msg);
  }
  return res;
}

// ---------------- Her brain (home) ----------------
// brain.js draws Cerys Desktop's brain. What lights it up: her activity from the brain's live feed (GET /api/activity, kinds
// only, never words; the same feed Cerys Desktop's Brain watches), and this phone's own voice chat (your mic level, her voice's
// loudness). When the feed isn't connected, this phone's own turns light it instead (localAct). Nothing is kept.
const Brain = (() => {
  let b = null;
  let drawing = false;
  try {
    const reduced = matchMedia('(prefers-reduced-motion: reduce)').matches;
    if (window.CerysBrain) b = window.CerysBrain.create($('#brainCanvas'), { reducedMotion: reduced });
  } catch (e) { console.warn('brain:', e); b = null; }
  const safe = (fn) => { try { fn(); } catch {} };
  return {
    activity(ev) { if (b) safe(() => b.activity(ev)); },
    voice(ev) { if (b) safe(() => b.voice(ev)); },
    theme() { if (b) safe(() => b.theme()); },
    run(on) { drawing = !!(b && on); if (b) safe(() => b.run(on)); },
    drawing: () => drawing,
  };
})();
const Feed = { abort: null, live: false, timer: null, delay: 2000 };
const BV = { notice: '', timer: null, tokN: 0, tokTimer: null };

// ---------------- UI helpers ----------------
const msgs = $('#messages');
// The chat follows her words only while you're at the end of it; scroll up to read and it stays put (a button goes back).
let atEnd = true;
const isEmpty = () => !!msgs.querySelector('.empty');       // an empty chat is read from the top
function scrollDown(force = false) {
  if (force) atEnd = true;
  if (atEnd) msgs.scrollTop = isEmpty() ? 0 : msgs.scrollHeight;
  $('#toLatest').hidden = atEnd || isEmpty();
}
msgs.addEventListener('scroll', () => {
  if (S.view !== 'chat' || isEmpty()) return;
  atEnd = msgs.scrollHeight - msgs.scrollTop - msgs.clientHeight < 60;
  $('#toLatest').hidden = atEnd;
}, { passive: true });
if (window.ResizeObserver) new ResizeObserver(() => scrollDown()).observe(msgs);   // the keyboard, a taller capsule
$('#toLatest').addEventListener('click', () => scrollDown(true));
function addEl(cls, text) {
  msgs.querySelector('.empty')?.remove();
  const el = document.createElement('div');
  el.className = cls;
  if (text !== undefined) el.textContent = text;
  msgs.appendChild(el);
  scrollDown();
  if (S.view === 'brain' && text && /\berror\b/.test(cls)) brainSay(text);
  return el;
}
// Web lookups take a few seconds; she says one of these first so a voice turn isn't silent meanwhile.
const WEB_TOOLS = new Set(['web_search', 'fetch_url', 'show_image']);
const FILLERS = ['One sec, checking.', 'Let me look that up.', 'On it, checking now.'];
const TOOL_FILLERS = ['One sec.', 'On it.', 'Doing that now.'];
const TOOL_LABEL = {
  web_search: 'Searched the web', fetch_url: 'Read a web page', show_image: 'Found a picture', save_note: 'Saved a note',
  read_note: 'Read a note', list_notes: 'Listed notes', write_file: 'Wrote a file',
  read_file: 'Read a file', list_files: 'Listed files', make_attachment: 'Made a file', attach_file: 'Sent a file', remember: 'Saved to memory',
  set_reminder: 'Set a reminder', list_reminders: 'Listed reminders', cancel_reminder: 'Cancelled a reminder',
  get_weather: 'Checked the weather', start_job: 'Started a coding job', stop_job: 'Stopped a coding job',
  start_new_project: 'New project',
  planner_agenda: 'Checked the calendar', planner_notes: 'Checked the Planner notes', planner_add: 'Added to the Planner',
  planner_change: 'A change in the Planner', planner_delete: 'Deleting from the Planner',
  job_status: 'Checked a coding job', job_logs: 'Read job logs', list_jobs: 'Listed coding jobs',
  list_projects: 'Listed projects',
  list_dir: 'Looked in a folder', read_host_file: 'Read a file on the desktop', search_files: 'Searched files',
  run_command: 'Ran a command', look_at: 'Looked at it', screenshot: 'Looked at the screen', load_skill: 'Used a skill', save_skill: 'Kept a skill',
  schedule_task: 'Set up a scheduled task', list_scheduled_tasks: 'Checked scheduled tasks',
};
// ---------------- The thread ----------------
// What she does while she answers: one node per step on one thread, in the colour that part of her brain lights up in on
// the home screen. toolKind is brain.js toolRegion() by name (scripts/test_chat_page.py keeps the two the same).
const FOLD_OVER = 4;                 // a finished thread longer than this folds to one line
function toolKind(name) {
  const n = String(name || '');
  if (/^(web_search|fetch_url|web_fetch|deep_research|research)/.test(n) || /(image|photo|vision|screenshot|look_at)/.test(n)) return 'web';
  if (/^(remember|recall)/.test(n) || /(note|memory|rag_|skill)/.test(n)) return 'memory';
  if (/^(run_|start_|stop_|job_|list_jobs|list_projects|open_terminal|tool_module|module\.)/.test(n) || /(command|shell|python)/.test(n)) return 'hands';
  if (/(plan|reminder|weather|subagent|peer)/.test(n)) return 'think';
  return 'files';
}
function addStep(name, text, state = '', before = null) {
  msgs.querySelector('.empty')?.remove();
  let trail = before ? before.previousElementSibling : msgs.lastElementChild;
  if (!trail || !trail.classList.contains('trail')) {
    trail = document.createElement('div');
    trail.className = 'trail';
    msgs.insertBefore(trail, before);
  }
  const step = document.createElement('div');
  step.dataset.kind = toolKind(name);
  trail.appendChild(step);
  setStep(step, text, state);
  return step;
}
function setStep(step, text, state = '') {
  step.className = 'chip' + (state ? ' ' + state : '');
  step.textContent = text;
}
function foldTrail(trail) {
  if (!trail || !trail.classList.contains('trail') || trail.querySelector('.trail-more, .running')) return;
  const n = trail.querySelectorAll('.chip').length;
  if (n <= FOLD_OVER) return;
  const more = document.createElement('button');
  more.type = 'button';
  more.className = 'trail-more chip';
  const fold = (on) => {
    trail.classList.toggle('folded', on);
    more.setAttribute('aria-expanded', String(!on));
    more.textContent = on ? `Took ${n} steps` : `Hide the ${n} steps`;
  };
  more.addEventListener('click', () => fold(!trail.classList.contains('folded')));
  trail.prepend(more);
  fold(true);
}

// Her pictures of one answer are one strip under it (and under its file cards). Returns the last thing under the answer.
function addShot(p, last, answer) {
  let strip = last && last.classList.contains('shots') ? last : null;
  if (!strip) {
    strip = document.createElement('div');
    strip.className = 'shots';
    if (last || answer) (last || answer).after(strip); else msgs.appendChild(strip);
  }
  strip.appendChild(ChatFiles.seen(p.image, p.words || 'What she saw', (url) => photoUrls.push(url), p.web));
  strip.scrollLeft = strip.scrollWidth;
  return strip;
}

// The line under an answer: copy it, and (for one that just came in) how long it took, once that's known (answerTook).
function answerLine(el, text) {
  text = text || '';
  const again = ChatWords.iconButton('again', 'again', 'Try again');      // only the last answer shows it (styles.css)
  again.addEventListener('click', tryAgain);
  const line = document.createElement('div');
  line.className = 'after';
  text = Words.withoutCues(text || '');
  if (text && navigator.clipboard) line.appendChild(ChatWords.copyButton('Copy this answer', () => text));
  if (text) line.appendChild(again);
  if (el && el.isConnected) el.after(line); else msgs.appendChild(line);
  scrollDown();
  return line;
}
// The last message once more: her answer goes, here and at home, and she gives a new one.
function tryAgain() {
  const mine = [...msgs.querySelectorAll('.msg.user')].pop();
  if (!mine || S.offline || S.phase === 'recording') return;
  interrupt();
  while (mine.nextElementSibling) mine.nextElementSibling.remove();
  unlockAudio();
  sendMessage('', { again: true }).then(loadPending);
}
function answerTook(line, text) {
  if (!text) return;
  const t = document.createElement('span');
  t.className = 'timing';
  t.textContent = text[0].toUpperCase() + text.slice(1);
  line.appendChild(t);
  scrollDown();
}

// An empty chat: things she can answer straight away. Each only reads something; the node is the part of her that will.
const STARTERS = [['planner_agenda', "What's on my calendar this week?"], ['web_search', "What's in the news today?"],
  ['list_jobs', 'How are my coding jobs doing?'], ['recall', 'What do you remember about me?']];
// Her first line in a new chat: one or two words that fit the hour.
function greeting(hour = new Date().getHours()) {
  return hour < 5 ? 'Still up?' : hour < 12 ? 'Morning.' : hour < 17 ? 'Afternoon.' : hour < 22 ? 'Evening.' : 'Still up?';
}
function renderEmpty() {
  if (msgs.children.length) return;
  const el = addEl('empty');
  const hello = document.createElement('h2');
  hello.className = 'hello';
  hello.textContent = greeting();
  const how = document.createElement('p');
  how.textContent = 'Type below, tap the mic to say it, or tap the wave to talk hands-free.';
  el.append(hello, how);
  for (const [tool, text] of STARTERS) {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'chip';
    b.dataset.kind = toolKind(tool);
    b.textContent = text;
    b.addEventListener('click', () => { unlockAudio(); sendMessage(text); });
    el.appendChild(b);
  }
  scrollDown(true);
}
function setPhase(p) {
  S.phase = p;
  $('#talk').dataset.phase = p;
  $('#composer').dataset.phase = p;
  $('#talk').setAttribute('aria-label', { idle: 'Talk', recording: 'Send what you said', transcribing: 'Writing down what you said', thinking: 'Stop', speaking: 'Stop' }[p]);
  $('#hint').textContent = { recording: 'Listening', transcribing: 'Writing it down…', speaking: 'Speaking' }[p] || '';
  recClock(p === 'recording');
  threads();
  // Voice chat follows the reply: stop listening while Cerys thinks and talks, listen again after.
  // With barge-in on, the mic stays open so the user can interrupt (at call volume).
  if (VC.on) {
    if (p === 'thinking' || p === 'speaking') {
      setVoiceState(p);
      if (VC.barge) bargeListen(); else { pauseListening(); releaseMic(); }
    } else if (p === 'idle') { clearTimeout(VC.resumeTimer); VC.resumeTimer = setTimeout(listen, 60); }
  }
}
function setStatus(ok) {
  $('#statusDot').className = 'dot ' + (ok ? 'ok' : 'bad');
  $('#drawerStatus .dot').className = 'dot ' + (ok ? 'ok' : 'bad');
  $('#drawerStatus span:last-child').textContent = ok ? 'Home is reachable' : "Can't reach home";
}

// ---------------- Audio output ----------------
const player = $('#player');
// 0.1 s of silence; played inside the first tap to unlock the <audio> element on iOS.
const SILENT = 'data:audio/wav;base64,UklGRmQGAABXQVZFZm10IBAAAAABAAEAQB8AAIA+AAACABAAZGF0YUAGAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA';
let audioUnlocked = false;
function unlockAudio() {
  if (audioUnlocked) return;
  audioUnlocked = true;
  player.src = SILENT;
  player.play().catch(() => { audioUnlocked = false; });
}
function setAudioSession(type) {
  try { if (navigator.audioSession) navigator.audioSession.type = type; } catch {}
}

class Speaker {
  constructor() { this.queue = []; this.playing = false; this.gen = 0; this.onIdle = null; this.onFirstAudio = null; this.onFiller = null; }
  // opts.filler: a holding line ("One sec, checking.") that isn't part of the answer, so it doesn't
  // count as first audio and doesn't switch the phase to speaking.
  enqueue(text, opts = {}) {
    text = text.trim();
    if (!text) return;
    const gen = this.gen;
    const t0 = performance.now();
    const job = fetchSpeech(text).then((r) => (gen === this.gen ? Object.assign(r, { t0 }) : null), () => ({ fallback: true }));
    this.queue.push({ job, text, filler: !!opts.filler });
    if (!this.playing) this._next(gen);
  }
  async _next(gen) {
    if (gen !== this.gen) return;
    const item = this.queue.shift();
    if (!item) { this.playing = false; this.onIdle && this.onIdle(); return; }
    this.playing = true;
    let r = null;
    try { r = await item.job; } catch { r = { fallback: true }; }
    if (gen !== this.gen) return;
    if (r && r.url) {
      // During voice chat the mic stays open, so the session must stay play-and-record.
      setAudioSession(VC.on && VC.stream ? 'play-and-record' : 'playback');
      player.src = r.url;
      player.playbackRate = 1;
      try {
        await player.play();
        brainHearHer(r);
        if (item.filler) { if (this.onFiller) { this.onFiller(r); this.onFiller = null; } }
        else if (this.onFirstAudio) { this.onFirstAudio(r); this.onFirstAudio = null; }
        await new Promise((res) => {
          // Safety net: never wait forever for "ended" (voice chat would stop listening for good).
          const secs = Number.isFinite(player.duration) ? player.duration : 30;
          const guard = setTimeout(res, (secs + 3) * 1000);
          const done = () => { clearTimeout(guard); res(); };
          player.onended = done; player.onerror = done;
          player.onpause = () => { if (player.ended || gen !== this.gen) done(); };
        });
      } catch (e) { await speakFallback(item.text); }
      URL.revokeObjectURL(r.url);
    } else {
      await speakFallback(item.text);
    }
    this._next(gen);
  }
  stop() {
    this.gen++;
    this.queue = [];
    this.playing = false;
    player.pause();
    try { speechSynthesis.cancel(); } catch {}
    Brain.voice({ event: 'hush' });
  }
  get busy() { return this.playing || this.queue.length > 0; }
}
const speaker = new Speaker();

// The server brings every sentence to the same loudness and scales it by this (iOS ignores the
// volume a web page sets on audio, so it can't be done here). Squared: the slider feels even.
const volumeAmp = () => Math.max(0.03, (S.volume / 100) ** 2);

const AAC_OK = (() => {
  try { return !!document.createElement('audio').canPlayType('audio/mp4; codecs="mp4a.40.2"'); }
  catch { return false; }
})();

async function fetchSpeech(text) {
  const body = { text, format: S.aac && AAC_OK ? 'aac' : 'wav' };   // no voice: the brain's shared choice
  if (S.speed) body.speed = S.speed;
  body.volume = volumeAmp();
  const res = await api('/api/tts', { method: 'POST', json: body });
  const blob = await res.blob();
  // Her brain's speaking region follows her voice: its loudness every 40 ms, worked out here (only while the brain is
  // on screen), in memory, then dropped with the clip.
  const env = Brain.drawing() ? envelope(blob) : null;
  return { url: URL.createObjectURL(blob), ms: +res.headers.get('X-TTS-ms') || null, env };
}

async function envelope(blob) {
  try {
    const Ctx = window.OfflineAudioContext || window.webkitOfflineAudioContext;
    if (!Ctx) return null;
    const ctx = new Ctx(1, 1, 22050);
    const data = await blob.arrayBuffer();
    const buf = await new Promise((resolve, reject) => {
      const p = ctx.decodeAudioData(data, resolve, reject);
      if (p && p.then) p.then(resolve, reject);
    });
    const ch = buf.getChannelData(0);
    const step = Math.max(1, Math.round(buf.sampleRate * 0.04));
    const env = [];
    let peak = 0;
    for (let i = 0; i < ch.length && env.length < 1500; i += step) {
      let sum = 0;
      const end = Math.min(ch.length, i + step);
      for (let j = i; j < end; j += 4) sum += ch[j] * ch[j];
      const rms = Math.sqrt(sum / Math.max(1, (end - i) / 4));
      env.push(rms);
      if (rms > peak) peak = rms;
    }
    return peak > 0 ? env.map((v) => Math.min(1, (v / peak) * 1.1)) : null;
  } catch { return null; }
}

function speakFallback(text) {
  text = Words.spoken(text);                              // the browser's own voice would read "[chuckle]" out
  return new Promise((resolve) => {
    const guard = setTimeout(resolve, 3000 + text.length * 90); // some browsers never fire onend
    const done = () => { clearTimeout(guard); resolve(); };
    try {
      const u = new SpeechSynthesisUtterance(text);
      u.volume = volumeAmp();
      u.onend = u.onerror = done;
      speechSynthesis.speak(u);
    } catch { done(); }
  });
}

// Splits streamed text into speakable chunks: the first sentence goes out alone (fast first
// audio); later sentences are grouped to ~120 chars to keep the number of TTS calls down.
const CLAUSE_STARTERS = new Set(['and', 'but', 'so', 'then', 'or', 'yet', 'because', 'while', 'which',
  'that', 'with', 'plus', 'also', 'though', 'although', 'however', 'after', 'before', 'when', 'if']);
class Chunker {
  constructor() { this.buf = ''; this.first = true; this.speech = new Words.Speech(); }
  push(text) {
    this.buf += this.speech.push(text);                   // code and tables are for the eyes: she says they're in the chat
    const out = [];
    for (;;) {
      if (this.first) {
        // Start speaking a long first clause at a comma before a real clause starter.
        const c = this.buf.match(/^([^\n.!?…:;]*?,)(\s+)(\w+)/);
        if (c && c[1].trim().length >= 12 && CLAUSE_STARTERS.has(c[3].toLowerCase())) {
          out.push(c[1].trim());
          this.buf = this.buf.slice(c[1].length + c[2].length);
          this.first = false;
          continue;
        }
      }
      const m = this.buf.match(/^([\s\S]*?[.!?…:;]["')\]]*)(\s+)|^([\s\S]*?)\n+/);
      if (!m) break;
      const sentence = (m[1] || m[3] || '').trim();
      const minLen = this.first ? 12 : 120;
      if (sentence.length < minLen && !m[3]) {
        // too short to send alone: wait for more text unless we already have a lot buffered
        const nextBoundary = this.buf.slice(m[0].length).search(/[.!?…]["')\]]*\s|\n/);
        if (nextBoundary < 0) break;
        const joined = this.buf.slice(0, m[0].length + nextBoundary + 1);
        out.push(joined.trim());
        this.buf = this.buf.slice(joined.length);
      } else {
        if (sentence) out.push(sentence);
        this.buf = this.buf.slice(m[0].length);
      }
      this.first = false;
    }
    return out;
  }
  flush() { const r = (this.buf + this.speech.flush()).trim(); this.buf = ''; return r ? [r] : []; }
}

// ---------------- Recording ----------------
let rec = null, recStream = null, recChunks = [], recStart = 0;

async function startRecording() {
  setAudioSession('play-and-record');
  recStream = await navigator.mediaDevices.getUserMedia({
    audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
  });
  const type = ['audio/mp4', 'audio/webm;codecs=opus', 'audio/webm'].find((t) => window.MediaRecorder && MediaRecorder.isTypeSupported(t));
  rec = new MediaRecorder(recStream, type ? { mimeType: type } : undefined);
  recChunks = [];
  rec.ondataavailable = (e) => { if (e.data && e.data.size) recChunks.push(e.data); };
  rec.start();
  recStart = performance.now();
  setPhase('recording');
  warmUp();
}

function stopRecording() {
  return new Promise((resolve) => {
    rec.onstop = () => {
      // Release the mic so iOS routes playback back to the loud speaker, not the earpiece.
      recStream.getTracks().forEach((t) => t.stop());
      setAudioSession('playback');
      resolve(new Blob(recChunks, { type: rec.mimeType || 'audio/mp4' }));
    };
    rec.stop();
  });
}

// The time on the capsule while you talk.
let recTimer = null;
function recClock(on) {
  clearInterval(recTimer);
  if (!on) return;
  const show = () => { const s = Math.floor((performance.now() - recStart) / 1000); $('#recTime').textContent = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`; };
  show();
  recTimer = setInterval(show, 250);
}
// Throw the recording away and close the mic: nothing is sent.
function dropRecording() {
  stopRecording().catch(() => {});
  recChunks = [];
}

async function finishRecording() {
  setPhase('transcribing');
  const blob = await stopRecording();
  const tStop = performance.now();
  if (performance.now() - recStart < 400 || blob.size < 1000) { setPhase('idle'); $('#hint').textContent = 'Too short. Tap, talk, then tap again.'; return; }
  const ext = (blob.type.includes('webm') ? 'webm' : 'm4a');
  const fd = new FormData();
  fd.append('audio', blob, 'speech.' + ext);
  if (S.cid) fd.append('conversation_id', S.cid);
  let r;
  try {
    r = await (await api('/api/stt', { method: 'POST', body: fd })).json();
  } catch (e) {
    setPhase('idle');
    if (unreachable(e)) {
      setOffline(true);
      addEl('msg error', "Can't reach home, so I can't hear you right now. Type it instead and it sends when she's back.");
    } else addEl('msg error', 'Could not transcribe: ' + e.message);
    return;
  }
  const sttRoundtrip = Math.round(performance.now() - tStop);
  if (!r.text) { setPhase('idle'); $('#hint').textContent = "Didn't catch that. Try again."; return; }
  await sendMessage(r.text, { voice: true, tStop, sttRoundtrip, stt: r.timings });
}

// ---------------- Chat ----------------
// ---------------- Fallback: when home can't be reached ----------------
// The phone has no brain of its own. When home (the workstation, over Tailscale) doesn't answer, the app says so,
// holds what you type, and sends it by itself once home answers again (checked with backoff, when the phone comes back
// online and when the app comes to the front). Held messages live in this page's memory only. Keeping them across an
// app restart means storing them on the phone, so that is an opt-in setting (Settings → Privacy, off by default; at
// most 20, for 24 hours; sent ones are removed at once; Forget everything clears them). Photos and locations are
// never held.
const QUEUE_MAX = 20;
const QUEUE_TTL_MS = 24 * 3600 * 1000;
const Q = { items: [], persist: store.get('queuePersist', false), timer: null, delay: 3000, flushing: false };
function queueSave() {
  if (Q.persist && Q.items.length) store.set('queue', Q.items.map(({ text, at, cid }) => ({ text, at, cid })));
  else store.del('queue');
}
function queueLoad() {
  if (!Q.persist) { store.del('queue'); return; }
  const now = Date.now();
  Q.items = (store.get('queue', []) || []).filter((i) => i && i.text && now - i.at < QUEUE_TTL_MS).slice(-QUEUE_MAX);
  queueSave();
}
const changingModels = (e) => /^she is changing models/.test(String(e && e.message));
function unreachable(e) { return e instanceof TypeError || changingModels(e) || /^50[234]$/.test(String(e && e.message)); }
function updateBanner() {
  const b = $('#offlineBanner');
  if (!b) return;
  const n = Q.items.length;
  const msgsTxt = `${n} message${n > 1 ? 's' : ''}`;
  b.hidden = !S.offline && !n;
  b.textContent = S.offline
    ? `${S.changing ? 'She is changing models.' : "Can't reach home right now."} ${n ? `${msgsTxt} will send when she's back.` : "Type anyway: it sends when she's back."}`
    : (n ? `Back home. Sending ${msgsTxt}…` : '');
}
function setOffline(on) {
  const was = S.offline;
  S.offline = on;
  if (!on) S.changing = false;
  setStatus(!on);
  updateBanner();
  if (on && !was) { Q.delay = 3000; scheduleReconnect(); }
  if (on !== was) {
    Brain.activity({ kind: 'status', brain: on ? 'away' : 'ok' });
    if (!on) feedSync();
    brainCaption();
  }
}
function scheduleReconnect(now = false) {
  clearTimeout(Q.timer);
  Q.timer = setTimeout(reconnectHome, now ? 0 : Q.delay);
  if (!now) Q.delay = Math.min(Q.delay * 2, 60000);
}
async function homeAnswers() {
  try {
    const r = await fetch('/api/health', { headers: { Authorization: 'Bearer ' + S.token }, cache: 'no-store' });
    if (r.status >= 500) return false;
    S.changing = r.ok && (await r.json()).switching === true;
    if (S.changing) updateBanner();
    return !S.changing;
  } catch { return false; }
}
async function reconnectHome() {
  if (!S.offline) return;
  if (await homeAnswers()) { setOffline(false); flushQueue(); } else scheduleReconnect();
}
function markHeld(el, held) {
  if (!el) return;
  el.classList.toggle('held', held);
  let tag = el.querySelector('.held-tag');
  if (held && !tag) { tag = document.createElement('div'); tag.className = 'held-tag'; tag.textContent = 'Waiting to send'; el.appendChild(tag); }
  if (!held && tag) tag.remove();
  scrollDown();
}
function holdMessage(text, el, cid) {
  Q.items.push({ text, at: Date.now(), cid: cid ?? S.cid, el });
  while (Q.items.length > QUEUE_MAX) { const old = Q.items.shift(); markHeld(old.el, false); old.el?.classList.add('dropped'); }
  markHeld(el, true);
  scrollDown(true);
  queueSave();
  updateBanner();
}
async function flushQueue() {
  if (Q.flushing) return;
  Q.flushing = true;
  try {
    while (Q.items.length && !S.offline) {
      const item = Q.items[0];
      if (Date.now() - item.at > QUEUE_TTL_MS) {
        Q.items.shift(); markHeld(item.el, false); item.el?.classList.add('dropped'); queueSave(); continue;
      }
      if (!item.el) { item.el = addUserMsg(item.text); }
      const sent = await sendMessage(item.text, { held: item });
      if (!sent) break;
      Q.items.shift();
      queueSave();
      updateBanner();
    }
  } finally { Q.flushing = false; updateBanner(); }
}
window.addEventListener('online', () => { if (S.offline) scheduleReconnect(true); });
document.addEventListener('visibilitychange', () => { if (!document.hidden && S.offline) scheduleReconnect(true); });

async function sendMessage(text, meta = {}) {
  text = text.trim();
  // meta.continueAfter: a confirmation card was just tapped; she reports the outcome (no new message from you).
  // meta.held: a message held while home was unreachable, sent now (its bubble is already on screen).
  // Returns true when the message reached home, false when it didn't (and was held, if it can be).
  const cont = meta.continueAfter || (meta.again ? 'again' : null);      // nothing new from you, either way
  const held = meta.held || null;
  const photo = (cont || held) ? null : S.photo;
  const location = (cont || held) ? null : S.location;
  if (!cont && !held) {
    if (!text && !photo && !location) return false;
    if (!text) text = photo ? "What's in this photo?" : "What's the weather here?";
    if (S.offline && !photo) {           // home is known to be away: hold it now, check again right away
      clearLocation(false);
      holdMessage(text, addUserMsg(text));
      scheduleReconnect(true);
      return false;
    }
    clearPhoto(false);
    clearLocation(false);
  }
  speaker.stop();
  let userEl = null;
  if (!cont && !held) userEl = addUserMsg(text, photo && photo.url, location);
  scrollDown(true);
  if (held) markHeld(held.el, false);
  const bubble = addEl('msg assistant pending', '');
  const answer = ChatWords.live(bubble, () => scrollDown());
  setPhase('thinking');
  const speak = S.speak || VC.on;
  const chunker = new Chunker();
  const t0 = performance.now();
  const turn = { first_token_ms: null, first_audio_ms: null, tts_first_ms: null, model_total_ms: null };
  if (meta.sttRoundtrip) { turn.stt_roundtrip_ms = meta.sttRoundtrip; turn.stt_ms = meta.stt?.stt_ms; turn.audio_s = meta.stt?.audio_s; }
  if (meta.voiceChat) turn.vc_end_silence_ms = meta.stt?.end_silence_ms;
  const tOrigin = meta.tStop || t0;
  speaker.onFirstAudio = (r) => {
    turn.first_audio_ms = Math.round(performance.now() - tOrigin);
    turn.tts_first_ms = r.ms;
    setPhase('speaking');
  };
  speaker.onFiller = () => { turn.filler_audio_ms = Math.round(performance.now() - tOrigin); };
  let fillerSaid = false;
  let fillerTimer = null;
  let fillerTool = '';
  const cancelFiller = () => { if (fillerTimer) { clearTimeout(fillerTimer); fillerTimer = null; } };
  const sayFiller = (toolName) => {
    if (!speak || fillerSaid || full.trim() || abort.signal.aborted) return;
    fillerSaid = true;
    const pool = WEB_TOOLS.has(toolName) ? FILLERS : TOOL_FILLERS;
    speaker.enqueue(pool[Math.floor(Math.random() * pool.length)], { filler: true });
  };
  const scheduleFiller = (toolName) => {
    if (fillerSaid || full.trim() || fillerTimer) return;
    fillerTool = toolName;
    fillerTimer = setTimeout(() => { fillerTimer = null; sayFiller(fillerTool); }, 400);
  };
  let chatDone = false;
  speaker.onIdle = () => { if (chatDone && S.phase !== 'recording') setPhase('idle'); };
  const chips = {};
  const abort = new AbortController();
  S.chatAbort = abort;
  let full = '', finished = false, lastCard = null;

  const doneReading = () => {
    const step = chips.reading, trail = step?.parentElement;
    if (!step) return;
    delete chips.reading;
    step.remove();
    if (trail && !trail.children.length) trail.remove();
  };
  localAct({ kind: 'turn', phase: 'start' });
  const handle = (ev) => {
    if (ev.type === 'start') {
      const was = S.cid;
      S.cid = ev.conversation_id;
      if (ev.new_for) addEl('note', `New conversation. ${ev.new_for} runs outside your computer, so nothing said before was sent.`);
      if (VC.on && S.cid && S.cid !== was) {
        vcSend({ type: 'config', end_silence_ms: VC.silenceMs, conversation_id: S.cid });
      }
    }
    else if (ev.type === 'reading') {               // a computer without a graphics card: it says how long her first word takes
      const words = ev.text[0].toUpperCase() + ev.text.slice(1);
      if (chips.reading) setStep(chips.reading, words, 'running');
      else chips.reading = addStep('reading', words, 'running', bubble);
      scrollDown();
    }
    else if (ev.type === 'token') {
      doneReading();
      cancelFiller();
      if (turn.first_token_ms === null) turn.first_token_ms = Math.round(performance.now() - t0);
      localTokens();
      full += ev.text;
      answer.set(full.trimStart());
      if (speak) chunker.push(ev.text).forEach((s) => speaker.enqueue(s));
    } else if (ev.type === 'tool') {
      doneReading();
      localAct({ kind: 'tool', phase: ev.phase === 'start' ? 'start' : 'done', name: ev.name, ok: ev.ok });
      if (ev.phase === 'start') {
        if (speak && !fillerSaid && !full.trim()) {
          if (WEB_TOOLS.has(ev.name)) sayFiller(ev.name);
          else scheduleFiller(ev.name);
        }
        chips[ev.name] = addStep(ev.name, (ev.status || ev.name) + '…', 'running', bubble);
      } else if (chips[ev.name]) setStep(chips[ev.name], ev.summary || TOOL_LABEL[ev.name] || ev.name, ev.ok ? '' : 'failed');
      scrollDown();
    } else if (ev.type === 'attachment') {
      const card = ChatFiles.card(ev);
      (lastCard || bubble).after(card);
      lastCard = card;
      scrollDown();
    } else if (ev.type === 'picture') {
      lastCard = addShot(ev, lastCard, bubble);
      scrollDown();
    } else if (ev.type === 'sources') {
      const chips_ = ChatWords.sources(ev.items);
      (lastCard || bubble).after(chips_);
      lastCard = chips_;
      scrollDown();
    } else if (ev.type === 'pending') {
      localAct({ kind: 'pending', name: ev.tool });
      if (chips[ev.tool]) { setStep(chips[ev.tool], 'Waiting for your OK', 'waiting'); chips[ev.tool].dataset.pending = ev.id; }
      renderPending(ev);
    } else if (ev.type === 'error') {
      doneReading();
      localAct({ kind: 'error' });
      addEl('msg error', 'Error: ' + ev.message);
    } else if (ev.type === 'done') {
      doneReading();
      finished = true;
      turn.model_total_ms = ev.timings?.model_total_ms;
      turn.server_first_token_ms = ev.timings?.first_token_ms;
      turn.tool_ms = ev.timings?.tool_ms;
    }
  };

  try {
    const spoken = !!(meta.voice || meta.voiceChat);
    const res = await api('/api/chat', { method: 'POST', json: meta.again ? { conversation_id: S.cid, again: true } : cont ? { conversation_id: S.cid, continue_after: cont } : {
      conversation_id: held ? (held.cid ?? S.cid) : S.cid, text, voice: spoken ? true : undefined,
      image: photo ? photo.dataUrl : undefined,
      queued_at: held ? held.at : undefined,
      location: location ? { lat: location.lat, lon: location.lon, accuracy: location.accuracy } : undefined,
    }, signal: abort.signal });
    const reader = res.body.getReader();
    const dec = new TextDecoder();
    let buf = '';
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let i;
      while ((i = buf.indexOf('\n\n')) >= 0) {
        const block = buf.slice(0, i); buf = buf.slice(i + 2);
        for (const line of block.split('\n')) {
          if (line.startsWith('data:')) { try { handle(JSON.parse(line.slice(5))); } catch {} }
        }
      }
    }
  } catch (e) {
    cancelFiller();
    if (e.name !== 'AbortError' && e.message !== 'unauthorized') {
      if (unreachable(e) && !full.trim()) {
        // Home didn't answer before she said anything: hold the message (text only) and keep checking.
        S.chatAbort = null;
        bubble.remove();
        S.changing = changingModels(e);
        setOffline(true);
        if (held) markHeld(held.el, true);
        else if (!cont && !photo) holdMessage(text, userEl);
        else if (photo) addEl('msg error', `${S.changing ? 'She is changing models' : "Can't reach home"}, so the photo didn't send. Send it again when she's back.`);
        if (S.phase !== 'recording') setPhase('idle');
        localAct({ kind: 'turn', phase: 'end' });
        return false;
      }
      addEl('msg error', 'Connection problem: ' + e.message);
      if (unreachable(e)) setOffline(true);
    }
  }
  doneReading();
  cancelFiller();
  S.chatAbort = null;
  localAct({ kind: 'turn', phase: 'end' });
  answer.done(full.trimStart(), !finished);
  bubble.classList.remove('pending');
  for (const step of Object.values(chips)) if (step.classList.contains('running')) setStep(step, step.textContent.replace(/…$/, ''));   // stopped half-way
  foldTrail(bubble.previousElementSibling);
  const line = answerLine(lastCard || bubble, full);
  if (!full.trim()) { bubble.remove(); line.remove(); }
  if (speak && !abort.signal.aborted) chunker.flush().forEach((s) => speaker.enqueue(s));
  chatDone = true;
  if (!speaker.busy && S.phase !== 'recording') setPhase('idle');
  // Timing line under the reply, filled in once audio starts (or right away when not speaking).
  const showTiming = () => {
    const parts = [];
    if (turn.stt_roundtrip_ms) parts.push(`STT ${fmt(turn.stt_roundtrip_ms)}`);
    if (turn.first_token_ms !== null) parts.push(`first word ${fmt(turn.first_token_ms)}`);
    if (turn.tool_ms) parts.push(`tools ${fmt(turn.tool_ms)}`);
    if (turn.filler_audio_ms) parts.push(`"one sec" ${fmt(turn.filler_audio_ms)}`);
    if (turn.first_audio_ms) parts.push(`first audio ${fmt(turn.first_audio_ms)}${meta.voiceChat ? ' after your turn ended' : meta.tStop ? ' after you stopped' : ''}`);
    if (!abort.signal.aborted) answerTook(line, parts.join(', '));
    api('/api/timings', { method: 'POST', json: { data: Object.fromEntries(Object.entries(turn).filter(([, v]) => typeof v === 'number')) } }).catch(() => {});
  };
  if (speak && speaker.busy && turn.first_audio_ms === null) {
    const prev = speaker.onFirstAudio;
    speaker.onFirstAudio = (r) => { prev && prev(r); showTiming(); };
  } else showTiming();
  return true;
}
const fmt = (ms) => (ms / 1000).toFixed(1) + 's';

function interrupt() {
  speaker.stop();
  if (S.chatAbort) S.chatAbort.abort();
  if (S.phase === 'recording') dropRecording();      // a new chat, or voice chat, must not leave the mic open
  setPhase('idle');
}

// A tool that needs the user's confirmation (coding jobs) can't run from model output. The server
// queues it; this card is the only way to approve it. It shows in the chat and over her brain (the home screen), and
// both copies act as one: a tap on either decides it.
const shownPending = new Set();
const CARD_TITLE = {
  run_command: 'Run this command?', fetch_url: 'Open this web page?', start_new_project: 'Start this new project?',
  start_job: 'Start this coding job?', stop_job: 'Stop this coding job?',
};
function pendingCopy(el, p) {
  el.classList.add('pending-card');
  const title = document.createElement('div');
  title.className = 'pending-title';
  title.textContent = CARD_TITLE[p.tool] || 'She needs your OK for this';
  const from = document.createElement('div');
  from.className = 'pending-from';
  from.textContent = 'Asked on Telegram. If that wasn\'t you, cancel it and unpair Telegram in Settings.';
  from.hidden = p.via !== 'telegram';
  const detail = document.createElement('div');
  detail.className = 'muted';
  const a = p.args || {};
  if (a._shown?.question) {            // built by the server from what is really stored, or what would be sent
    detail.style.whiteSpace = 'pre-line';
    detail.style.wordBreak = 'break-word';
    detail.style.maxHeight = '40vh';
    detail.style.overflow = 'auto';
    detail.textContent = a._shown.question;
  } else if (p.tool === 'start_new_project') {
    const planned = Array.isArray(a.files) ? a.files.join(', ') : (a.files || 'as needed');
    detail.style.whiteSpace = 'pre-line';
    detail.style.wordBreak = 'break-word';
    detail.textContent = [
      `New folder: ${a.path || '?'}`,
      `Planned files: ${planned}`,
      `Agent: ${a.agent || '?'}`,
      `What: ${a.description || ''}`,
      'A new git repository will be created there.',
    ].join('\n');
  } else if (p.tool === 'fetch_url') {
    detail.style.whiteSpace = 'pre-line';
    detail.style.wordBreak = 'break-all';
    detail.textContent = [
      `Open this web page: ${a.url || '?'}`,
      'She read your files earlier in this answer, so check the address carries nothing private.',
    ].join('\n');
  } else if (p.tool === 'run_command') {
    const cmd = document.createElement('code');
    cmd.className = 'cmd';
    cmd.textContent = a.command || '?';
    detail.append(cmd, `On ${a.host || 'desktop'}, in ${a.cwd || '~ (home)'}. Runs as you, stopped after 2 minutes.`);
  } else {
    detail.textContent = p.summary || (a.project ? `Project ${a.project}, agent ${a.agent || '?'}` : 'Waiting for approval.');
  }
  const actions = document.createElement('div');
  actions.className = 'row-actions';
  const yes = document.createElement('button');
  yes.className = 'primary'; yes.textContent = 'Confirm';
  const no = document.createElement('button');
  no.className = 'secondary'; no.textContent = 'Cancel';
  actions.append(yes, no);
  el.append(title, from, detail, actions);
  return { el, title, detail, actions, yes, no };
}
const pendingGone = new Map();       // open cards, by id
function renderPending(p, loaded = false) {
  if (shownPending.has(p.id)) return;
  shownPending.add(p.id);
  const copies = [pendingCopy(addEl('pending-card'), p)];
  const onBrain = pendingCopy(document.createElement('div'), p);
  $('#brainCards').appendChild(onBrain.el);
  copies.push(onBrain);
  const onOverview = pendingCopy(document.createElement('div'), p);      // "Waiting for you" there
  $('#ovCards').appendChild(onOverview.el);
  copies.push(onOverview);
  pendingGone.set(p.id, () => {                      // answered on another device: the card here can't do anything any more
    if (!decided) settle('Already answered somewhere else', '');
    pendingGone.delete(p.id);
  });
  let decided = false;
  const settle = (title, detail) => {
    decided = true;
    for (const c of copies) { c.title.textContent = title; c.detail.textContent = detail; c.actions.remove(); c.el.classList.add('decided'); }
    msgs.querySelectorAll('.chip.waiting').forEach((step) => { if (step.dataset.pending === String(p.id)) setStep(step, 'Asked you first'); });
    pendingGone.delete(p.id);
    setTimeout(() => { onBrain.el.remove(); onOverview.el.remove(); }, 3500);     // over her brain it goes away; the chat keeps it
  };
  let asking = false;
  const confirm = async () => {
    if (decided || asking) return;
    asking = true;
    for (const c of copies) c.detail.textContent = 'Confirming…';
    let r;
    try { r = await (await api(`/api/pending/${p.id}/confirm`, { method: 'POST' })).json(); } finally { asking = false; }
    settle(r.ok ? 'Confirmed' : 'Confirmation failed', (r.summary || r.result || '').slice(0, 500));
    if (r.file && r.conversation_id === S.cid) { msgs.appendChild(ChatFiles.card(r.file)); scrollDown(); }
    if (p.tool === 'start_new_project' || /job/i.test(p.tool || '')) loadJobs().catch(() => {});
    // She tells you how it went (and answers from a page you let her open), in the conversation on screen.
    if (r.can_continue && r.conversation_id && r.conversation_id === S.cid) sendMessage('', { continueAfter: p.id });
  };
  const cancel = async (e) => {
    e.preventDefault(); e.stopPropagation();
    if (decided) return;
    try { await api(`/api/pending/${p.id}/cancel`, { method: 'POST' }); } catch (err) {
      if (/^too late/.test(err.message)) { for (const c of copies) c.detail.textContent = 'Too late to cancel: it is already running.'; return; }
    }
    settle('Cancelled', '');
  };
  for (const c of copies) {
    confirmTap(c.yes, 'Tap again to confirm', confirm);
    c.no.addEventListener('click', cancel);
  }
  if (loaded) copies[0].el.dataset.loaded = '1';
}
async function loadPending() {
  try {
    const j = await (await api('/api/pending')).json();
    for (const p of j.items) renderPending(p, true);
    const waiting = new Set(j.items.map((p) => p.id));
    for (const [id, gone] of [...pendingGone]) if (!waiting.has(id)) gone();
  } catch {}
}

// ---------------- Voice chat (hands-free) ----------------
// The mic stays open for the whole session and streams 16 kHz PCM to /api/voice, which decides
// when you have finished talking and sends back the text. Half duplex: nothing is sent while
// Cerys thinks or talks, so she never hears herself. iOS cuts the mic of a home-screen web app
// when it goes to the background (a Safari tab keeps it); if that happens she says so out loud.
const VC = {
  on: false, state: 'off', lvl: 0, ws: null, ctx: null, workletCtx: null, stream: null, src: null, node: null,
  sending: false, userMuted: false, micLost: false, warned: false, lastPcm: 0,
  retries: 0, resumeTimer: null, pingTimer: null, wakeLock: null, tTurnEnd: 0,
  silenceMs: store.get('vcSilence', 700),
  keepAwake: store.get('vcAwake', true),
  loud: store.get('vcLoud', true),   // close the mic while she thinks/talks, so she plays at full volume
  barge: store.get('vcBarge', false), // keep the mic open while she talks so the user can interrupt
  micReleased: false, reopening: null,
};
const VC_LABEL = {
  connecting: 'Connecting…', listening: 'Listening', hearing: 'Hearing you…', transcribing: 'Got it…',
  thinking: 'Thinking… tap to interrupt', speaking: 'Speaking… tap to interrupt', muted: 'Mic muted',
  lost: "Can't hear you. Tap to resume", reconnecting: 'Reconnecting…',
};
const VC_CLOSE = { 4401: 'access token rejected', 4403: 'not allowed from this device',
  4429: 'voice chat is already open on another device', 4408: 'timed out' };
const LOST_LINE = "I can't hear you while I'm in the background. Open me again to keep talking.";
const isStandalone = () => navigator.standalone === true || matchMedia('(display-mode: standalone)').matches;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function setVoiceState(s) {
  VC.state = s;
  $('#orb').dataset.state = s;
  $('#vcLabel').textContent = VC_LABEL[s] || '';
  $('#vcMute').textContent = VC.userMuted ? 'Unmute' : 'Mute';
  $('#vcMute').setAttribute('aria-pressed', String(VC.userMuted));
  Brain.voice({ event: 'state', state: s });
  brainCaption();
  threads();
}
function vcSend(obj) { if (VC.ws && VC.ws.readyState === 1) VC.ws.send(JSON.stringify(obj)); }

async function listen() {
  clearTimeout(VC.resumeTimer);
  if (!VC.on) return;
  if (VC.userMuted) { VC.sending = false; setVoiceState('muted'); return; }
  if (VC.micReleased) {
    try { await reopenMic(); }
    catch { VC.micReleased = false; closeMic(); micLost(); setVoiceState('lost'); return; }
    if (!VC.on || S.phase !== 'idle') return;   // things moved on while the mic was opening
  }
  if (VC.micLost) { VC.sending = false; setVoiceState('lost'); return; }
  if (!VC.ws || VC.ws.readyState !== 1) return; // the reconnect calls listen() when it's back
  vcSend({ type: 'resume' });
  VC.sending = true;
  setVoiceState('listening');
}
// iOS treats an open mic like a phone call: her voice drops to call volume. Voice chat is half
// duplex anyway, so the mic is closed while she thinks and talks (her voice then plays at full
// media volume, like tap-to-talk) and opened again to listen. Not when the page is hidden: iOS
// won't open the mic from the background, so there she keeps it open and plays at call volume.
function releaseMic() {
  if (VC.barge || !VC.loud || document.hidden || !VC.stream || VC.micLost || VC.reopening) return;
  closeMic();
  VC.micReleased = true;
  setAudioSession('playback');
}
function reopenMic() {
  if (!VC.reopening) {
    VC.reopening = (async () => {
      try {
        if (VC.ctx && VC.ctx.state !== 'running') await VC.ctx.resume();
        await openMic();
        VC.micReleased = false;
      } finally { VC.reopening = null; }
    })();
  }
  return VC.reopening;
}
// Barge-in: keep the mic streaming while she thinks/talks, without changing the label to "Listening".
function bargeListen() {
  if (!VC.on || VC.userMuted || VC.micLost) return;
  if (VC.micReleased) {
    reopenMic().then(() => { if (VC.on && VC.barge) bargeListen(); }, () => micLost());
    return;
  }
  if (!VC.ws || VC.ws.readyState !== 1) return;
  vcSend({ type: 'resume' });
  VC.sending = true;
}

function pauseListening() {
  clearTimeout(VC.resumeTimer);
  VC.sending = false;
  vcSend({ type: 'pause' });
}

async function startVoiceChat() {
  if (VC.on) return;
  unlockAudio();
  // The audio context must be created inside the tap: iOS only starts audio from a user gesture.
  try {
    VC.ctx = new (window.AudioContext || window.webkitAudioContext)();
    VC.ctx.resume().catch(() => {});
    if (!VC.ctx.audioWorklet) throw new Error('this browser is too old for voice chat');
  } catch (e) { VC.ctx = null; addEl('msg error', 'Voice chat could not start: ' + e.message); return; }
  interrupt();
  Object.assign(VC, { on: true, userMuted: false, micLost: false, warned: false, retries: 0,
                      barge: S.barge });
  document.body.classList.add('voice-on');
  setVoiceState('connecting');
  try {
    await openMic();
    await connectVoice();
    earcon('on');
    keepAwake();
  } catch (e) {
    stopVoiceChat();
    addEl('msg error', e.name === 'NotAllowedError'
      ? 'Microphone permission was denied. Allow it in Settings > Safari (or the app) and try again.'
      : 'Voice chat could not start: ' + e.message);
    if (/token/.test(e.message)) showTokenDialog('Token rejected. Enter it again.');
  }
}

async function openMic() {
  setAudioSession('play-and-record');
  const stream = await navigator.mediaDevices.getUserMedia({
    audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
  });
  if (!VC.on) { stream.getTracks().forEach((t) => t.stop()); return; } // ended while the prompt was up
  const ctx = VC.ctx;
  if (VC.workletCtx !== ctx) { await ctx.audioWorklet.addModule('/voice-worklet.js'); VC.workletCtx = ctx; }
  VC.stream = stream;
  const track = stream.getAudioTracks()[0];
  track.onmute = () => micLost();
  track.onunmute = () => micBack();
  track.onended = () => micLost();
  VC.src = ctx.createMediaStreamSource(stream);
  VC.node = new AudioWorkletNode(ctx, 'cerys-capture');
  VC.node.port.onmessage = (e) => onPcm(e.data);
  const sink = ctx.createGain();
  sink.gain.value = 0; // the worklet only runs when connected to the output; keep it silent
  VC.src.connect(VC.node);
  VC.node.connect(sink);
  sink.connect(ctx.destination);
  ctx.onstatechange = () => {
    if (!VC.on || VC.ctx !== ctx) return;
    if (ctx.state === 'running') micBack(); else if (ctx.state !== 'closed' && !VC.micReleased) micLost();
  };
  if (ctx.state !== 'running') await ctx.resume();
  VC.lastPcm = performance.now();
}

function closeMic() {
  try { VC.src && VC.src.disconnect(); VC.node && VC.node.disconnect(); } catch {}
  if (VC.node) VC.node.port.onmessage = null;
  VC.src = VC.node = null;
  if (VC.stream) VC.stream.getTracks().forEach((t) => { t.onmute = t.onunmute = t.onended = null; t.stop(); });
  VC.stream = null;
}

function onPcm({ pcm, level }) {
  VC.lastPcm = performance.now();
  const live = VC.sending && !VC.userMuted && !VC.micLost;
  const lvl = live ? Math.min(1, level * 8) : 0;
  VC.lvl = lvl;
  Brain.voice({ event: 'level', v: lvl });
  if (!live) return;
  const ws = VC.ws;
  if (ws && ws.readyState === 1 && ws.bufferedAmount < 256 * 1024) ws.send(pcm);
}

function connectVoice() {
  return new Promise((resolve, reject) => {
    const ws = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/api/voice');
    ws.binaryType = 'arraybuffer';
    VC.ws = ws;
    let ready = false;
    ws.onopen = () => {
      ws.send(JSON.stringify({ type: 'auth', token: S.token }));
      const cfg = { type: 'config', end_silence_ms: VC.silenceMs };
      if (S.cid) cfg.conversation_id = S.cid;
      ws.send(JSON.stringify(cfg));
    };
    ws.onmessage = (e) => {
      let m;
      try { m = JSON.parse(e.data); } catch { return; }
      if (m.type === 'ready') {
        ready = true;
        VC.retries = 0;
        startPings();
        resolve();
        warmUp(true);
        if (S.phase === 'idle') listen();
        else {
          setVoiceState(S.phase === 'speaking' ? 'speaking' : 'thinking');
          if (VC.barge) bargeListen();
        }
      } else onVoiceEvent(m);
    };
    ws.onclose = (e) => {
      if (VC.ws !== ws) return; // a socket we already replaced
      VC.ws = null;
      stopPings();
      if (!ready) reject(new Error(VC_CLOSE[e.code] || 'could not reach the server'));
      else onVoiceClosed(e);
    };
  });
}

function onVoiceEvent(m) {
  if (!VC.on) return;
  switch (m.type) {
    case 'speech_start':
      localAct({ kind: 'hear' });
      if (VC.state === 'listening' || VC.state === 'hearing') setVoiceState('hearing');
      else if (VC.barge && (S.phase === 'thinking' || S.phase === 'speaking')) {
        interrupt();            // stop her mid-sentence; the server will send the new transcript
        setVoiceState('hearing');
      }
      warmUp(true);
      break;
    case 'noise': if (VC.state === 'hearing') setVoiceState('listening'); break;
    case 'transcribing':
      localAct({ kind: 'stt', phase: 'start' });
      VC.sending = false;
      VC.tTurnEnd = performance.now();
      setVoiceState('transcribing');
      earcon('heard');
      break;
    case 'ignored': localAct({ kind: 'stt', phase: 'done' }); listen(); break;
    case 'transcript':
      localAct({ kind: 'stt', phase: 'done' });
      sendMessage(m.text, { voiceChat: true, tStop: VC.tTurnEnd,
        sttRoundtrip: Math.round(performance.now() - VC.tTurnEnd), stt: m.timings });
      break;
    case 'timeout': stopVoiceChat('Voice chat turned off after a quiet spell.'); break;
    case 'error': console.warn('voice:', m.message); break;
  }
}

function onVoiceClosed(e) {
  if (!VC.on) return;
  if (e.code === 4408) { stopVoiceChat('Voice chat turned off after a quiet spell.'); return; }
  if (VC_CLOSE[e.code]) {
    stopVoiceChat();
    addEl('msg error', 'Voice chat stopped: ' + VC_CLOSE[e.code]);
    if (e.code === 4401) showTokenDialog('Token rejected. Enter it again.');
    return;
  }
  reconnect();
}

async function reconnect() {
  VC.sending = false;
  while (VC.on && VC.retries < 6) {
    setVoiceState('reconnecting');
    await sleep(Math.min(8000, 500 * 2 ** VC.retries++));
    if (!VC.on) return;
    try { await connectVoice(); return; } catch (e) { if (/token|allowed|another device/.test(e.message)) break; }
  }
  if (VC.on) { stopVoiceChat(); addEl('msg error', 'Voice chat lost the connection to the server.'); }
}

function startPings() {
  stopPings();
  VC.pingTimer = setInterval(() => {
    vcSend({ type: 'ping' });
    // Audio stopped arriving without iOS telling us (suspended in the background): treat as lost.
    if (VC.sending && performance.now() - VC.lastPcm > 4000) micLost();
  }, 10000);
}
function stopPings() { clearInterval(VC.pingTimer); VC.pingTimer = null; }

function micLost() {
  if (!VC.on || VC.micLost) return;
  VC.micLost = true;
  VC.sending = false;
  vcSend({ type: 'pause' });
  if (['listening', 'hearing', 'transcribing'].includes(VC.state)) setVoiceState('lost');
  if (document.hidden && !VC.warned) {
    VC.warned = true;
    speaker.enqueue(LOST_LINE); // the screen isn't visible, so say it
  }
}

function micBack() {
  if (!VC.on || !VC.micLost) return;
  const track = VC.stream && VC.stream.getAudioTracks()[0];
  if (!track || track.readyState !== 'live' || track.muted || !VC.ctx || VC.ctx.state !== 'running') return;
  VC.micLost = false;
  if (S.phase === 'idle') listen(); else setVoiceState(S.phase === 'speaking' ? 'speaking' : 'thinking');
}

async function resumeMic() {
  try {
    if (VC.ctx.state !== 'running') await VC.ctx.resume();
    const track = VC.stream && VC.stream.getAudioTracks()[0];
    if (!track || track.readyState !== 'live' || track.muted) { closeMic(); await openMic(); }
    VC.micLost = false;
    VC.micReleased = false;
    if (S.phase === 'idle') listen();
  } catch (e) {
    addEl('msg error', 'Could not get the microphone back: ' + e.message);
  }
}

function toggleMute() {
  if (!VC.on) return;
  VC.userMuted = !VC.userMuted;
  if (VC.userMuted) {
    pauseListening();
    setVoiceState(['listening', 'hearing'].includes(VC.state) ? 'muted' : VC.state);
  } else if (S.phase === 'idle') listen();
  else setVoiceState(VC.state);
}

function stopVoiceChat(msg) {
  if (!VC.on) return;
  earcon('off');
  VC.on = false;
  VC.sending = false;
  clearTimeout(VC.resumeTimer);
  stopPings();
  const ws = VC.ws;
  VC.ws = null;
  if (ws) { try { ws.close(1000); } catch {} }
  closeMic();
  VC.micReleased = false;
  const ctx = VC.ctx;
  VC.ctx = null;
  if (ctx) setTimeout(() => ctx.close().catch(() => {}), 400); // let the "off" chime finish
  releaseWake();
  document.body.classList.remove('voice-on');
  threads();
  VC.state = 'off';
  Brain.voice({ event: 'state', state: 'off' });
  interrupt(); // she stops mid-sentence too
  setAudioSession('playback');
  if (msg) { $('#hint').textContent = msg; brainSay(msg); }
  brainCaption();
}

async function keepAwake() {
  if (!VC.on || !VC.keepAwake || document.hidden || !('wakeLock' in navigator)) return;
  try { VC.wakeLock = await navigator.wakeLock.request('screen'); } catch {}
}
function releaseWake() { try { VC.wakeLock && VC.wakeLock.release(); } catch {} VC.wakeLock = null; }

// Short tones so you know what's happening without looking: on, off, and "heard you".
function earcon(kind) {
  Brain.voice({ event: 'earcon', kind });
  const ctx = VC.ctx;
  if (!ctx || ctx.state !== 'running') return;
  const notes = { on: [[523, 0], [784, 0.1]], off: [[784, 0], [523, 0.1]], heard: [[988, 0]] }[kind];
  const peak = kind === 'heard' ? 0.05 : 0.12;
  for (const [freq, at] of notes) {
    const o = ctx.createOscillator();
    const g = ctx.createGain();
    const t = ctx.currentTime + at;
    o.type = 'sine';
    o.frequency.value = freq;
    g.gain.setValueAtTime(0.0001, t);
    g.gain.exponentialRampToValueAtTime(peak, t + 0.02);
    g.gain.exponentialRampToValueAtTime(0.0001, t + 0.18);
    o.connect(g);
    g.connect(ctx.destination);
    o.start(t);
    o.stop(t + 0.2);
  }
}

$('#voiceChat').addEventListener('click', startVoiceChat);
$('#vcEnd').addEventListener('click', () => stopVoiceChat());
$('#vcMute').addEventListener('click', toggleMute);
// A tap on the orb (chat) or on her brain (home) while voice chat is on.
function voiceTap() {
  unlockAudio();
  if (VC.state === 'listening' || VC.state === 'hearing') vcSend({ type: 'flush' }); // "I'm done, answer now"
  else if (VC.state === 'thinking' || VC.state === 'speaking') interrupt();
  else if (VC.state === 'muted') toggleMute();
  else if (VC.state === 'lost') resumeMic();
}
$('#orb').addEventListener('click', voiceTap);
document.addEventListener('visibilitychange', () => {
  if (!VC.on || document.hidden) return;
  keepAwake(); // iOS drops the wake lock whenever the page hides
  if (VC.ctx && VC.ctx.state !== 'running') VC.ctx.resume().then(micBack, () => {});
  else micBack();
});

// ---------------- The living thread (voice chat, and while you record) ----------------
// Two strands of nodes, like the ones in her brain. In voice chat they move with your voice (the mic level already
// worked out for the brain; nothing more is read or kept) and take the colour of what she's doing. Drawn only while on
// screen; one still picture per state with reduced motion.
const LOOKS = {                      // colour, how far it moves, how fast
  listening: ['--brain-node', .16, .7], hearing: ['--brain-hear', .24, 1.5], transcribing: ['--brain-think', .2, 2],
  thinking: ['--brain-think', .3, 1.1], speaking: ['--brain-speak', .62, 1.7], recording: ['--rec', .42, 1.2],
  muted: ['--ink-faint', 0, 0], lost: ['--danger', 0, 0], connecting: ['--ink-faint', .12, .7], reconnecting: ['--ink-faint', .12, .7],
};
const STILL = matchMedia('(prefers-reduced-motion: reduce)');
function makeThread(canvas, stateOf, levelOf) {
  const N = 26, g = canvas.getContext('2d');
  const jit = Array.from({ length: N * 2 }, (_, i) => Math.abs(Math.sin(i * 12.9898) * 43758.5453) % 1);
  let raf = 0, amp = 0, phase = 0, last = 0, color = '', shown = '';
  function draw(now) {
    raf = 0;
    const state = stateOf();
    if (!state) { amp = 0; shown = ''; return; }
    const [token, reach, speed] = LOOKS[state] || LOOKS.connecting;
    if (state !== shown) { color = getComputedStyle(document.documentElement).getPropertyValue(token).trim() || '#888'; shown = state; }
    const w = canvas.clientWidth, h = canvas.clientHeight, dpr = Math.min(3, devicePixelRatio || 1);
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) { canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr); }
    const dt = Math.min(.05, (now - last) / 1000 || 0); last = now;
    const want = STILL.matches ? reach : Math.min(1, reach + levelOf() * .8);
    amp += (want - amp) * (STILL.matches ? 1 : Math.min(1, dt * (want > amp ? 16 : 5)));
    phase += dt * speed * 2.4;
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, w, h);
    const y = (i, strand) => {
      const x = i / (N - 1), side = strand ? -1 : 1;
      const wave = Math.sin(x * 9 + phase + strand * .9) * .62 + Math.sin(x * 17 - phase * 1.4 + strand * 2) * .38;
      return h / 2 + side * wave * Math.sin(Math.PI * x) * amp * (h / 2 - 7) + (jit[i + strand * N] - .5) * 5 * Math.sin(Math.PI * x);
    };
    const x = (i, strand) => 5 + (w - 10) * (i / (N - 1)) + (i && i < N - 1 ? (jit[i + strand * N] - .5) * (w / N) * .7 : 0);
    g.strokeStyle = g.fillStyle = color;
    for (const strand of [0, 1]) {
      g.globalAlpha = strand ? .38 : .7; g.lineWidth = strand ? 1 : 1.4;
      g.beginPath();
      for (let i = 0; i < N; i++) g.lineTo(x(i, strand), y(i, strand));
      g.stroke();
    }
    g.globalAlpha = .2; g.lineWidth = 1; g.beginPath();
    for (let i = 0; i < N; i++) {          // loose links across, never rungs
      const j = i + Math.round(jit[i] * 8 - 4);
      if (jit[i + N] > .3 && j >= 0 && j < N) { g.moveTo(x(i, 0), y(i, 0)); g.lineTo(x(j, 1), y(j, 1)); }
    }
    g.stroke();
    const runs = state === 'thinking' || state === 'transcribing';      // a spark runs along it while she thinks
    for (const strand of [0, 1]) for (let i = 0; i < N; i++) {
      const spark = runs && !STILL.matches ? Math.exp(-(((i / N - (phase * .22) % 1.3) * 9) ** 2)) : 0;
      g.globalAlpha = Math.min(1, (strand ? .55 : .95) + spark);
      g.beginPath(); g.arc(x(i, strand), y(i, strand), 1.3 + jit[i + strand * N] * 1.3 + spark * 2.4, 0, 7); g.fill();
    }
    g.globalAlpha = 1;
    if (!STILL.matches) raf = requestAnimationFrame(draw);
  }
  return () => { if (!raf) raf = requestAnimationFrame(draw); };
}
const inChat = () => S.view === 'chat' && !document.hidden;
const vcThread = makeThread($('#vcThread'), () => (VC.on && inChat() ? VC.state : ''), () => (VC.state === 'hearing' || VC.state === 'listening' ? VC.lvl : 0));
const recThread = makeThread($('#recThread'), () => (S.phase === 'recording' && !VC.on && inChat() ? 'recording' : ''), () => 0);
function threads() { vcThread(); recThread(); }
document.addEventListener('visibilitychange', () => { if (!document.hidden) threads(); });

// ---------------- Talk button ----------------
$('#recCancel').addEventListener('click', interrupt);
$('#talk').addEventListener('click', async () => {
  unlockAudio();
  try {
    if (S.phase === 'idle') await startRecording();
    else if (S.phase === 'recording') await finishRecording();
    else if (S.phase === 'thinking' || S.phase === 'speaking') interrupt();
  } catch (e) {
    setPhase('idle');
    const why = e.name === 'NotAllowedError' ? 'Microphone permission was denied. Allow it in Settings > Safari (or the app) and try again.' : e.message;
    addEl('msg error', why);
  }
});

// The writing space grows with what's in it; the wave becomes the send button once there is something to send.
function composerState() {
  const t = $('#textInput'), c = $('#composer');
  t.style.height = '';
  if (t.value) t.style.height = Math.min(168, t.scrollHeight) + 'px';
  c.toggleAttribute('data-ready', !!(t.value.trim() || S.photo || S.location));
}
$('#textInput').addEventListener('input', composerState);
$('#textInput').addEventListener('keydown', (e) => {
  if (e.key !== 'Enter' || e.shiftKey || e.isComposing) return;      // as before: the keyboard's send key sends
  e.preventDefault();
  if ($('#composer').hasAttribute('data-ready')) $('#sendBtn').click();
});
$('#textInput').addEventListener('focus', warmUp);
$('#composer').addEventListener('submit', (e) => {
  e.preventDefault();
  unlockAudio();
  const text = $('#textInput').value;
  $('#textInput').value = '';
  composerState();
  $('#textInput').blur();
  if (S.phase === 'thinking' || S.phase === 'speaking') interrupt();
  sendMessage(text);
});

// ---------------- Photos ----------------
// The photo is redrawn on a canvas and re-encoded as JPEG here, which drops EXIF (GPS location
// included) before anything leaves the phone; the server re-encodes it again and caps its size.
async function preparePhoto(file) {
  const MAX = 1600;
  let src;
  try { src = await createImageBitmap(file, { imageOrientation: 'from-image' }); }
  catch {
    src = await new Promise((res, rej) => {
      const i = new Image(); const u = URL.createObjectURL(file);
      i.onload = () => { URL.revokeObjectURL(u); res(i); };
      i.onerror = () => { URL.revokeObjectURL(u); rej(new Error("that file isn't a photo I can read")); };
      i.src = u;
    });
  }
  const k = Math.min(1, MAX / Math.max(src.width, src.height));
  const c = document.createElement('canvas');
  c.width = Math.round(src.width * k); c.height = Math.round(src.height * k);
  c.getContext('2d').drawImage(src, 0, 0, c.width, c.height);
  const blob = await new Promise((res) => c.toBlob(res, 'image/jpeg', 0.85));
  if (!blob) throw new Error("that file isn't a photo I can read");
  const dataUrl = await new Promise((res) => { const r = new FileReader(); r.onload = () => res(r.result); r.readAsDataURL(blob); });
  return { dataUrl, url: URL.createObjectURL(blob) };
}
function clearPhoto(revoke = true) {
  if (revoke && S.photo) URL.revokeObjectURL(S.photo.url);
  S.photo = null;
  $('#photoPreview').hidden = true;
  $('#photoThumb').removeAttribute('src');
  composerState();
}
const photoUrls = [];   // object URLs of photos shown in the chat, freed when it's cleared
function locationLabel(loc) {
  if (!loc) return '';
  const lat = Number(loc.lat).toFixed(3), lon = Number(loc.lon).toFixed(3);
  return `Location shared (${lat}, ${lon}${loc.accuracy != null ? ` ±${Math.round(loc.accuracy)}\u00a0m` : ''})`;
}

function addUserMsg(text, image, location) {
  const el = addEl('msg user');
  if (location) {
    const l = document.createElement('div');
    l.className = 'loc-chip';
    l.textContent = locationLabel(location);
    el.appendChild(l);
  }
  if (image) {
    const img = document.createElement('img');
    img.className = 'photo'; img.alt = 'Photo you sent';
    img.onload = () => scrollDown();
    if (image.startsWith('blob:')) { img.src = image; photoUrls.push(image); }
    else {
      api('/api/images/' + encodeURIComponent(image)).then((r) => r.blob()).then((b) => {
        const u = URL.createObjectURL(b); photoUrls.push(u); img.src = u;
      }).catch(() => { img.alt = 'Photo no longer available'; img.classList.add('gone'); });
    }
    el.appendChild(img);
  }
  const t = document.createElement('div'); t.textContent = text; el.appendChild(t);
  return el;
}
function clearChat() { msgs.innerHTML = ''; photoUrls.splice(0).forEach((u) => URL.revokeObjectURL(u)); }
const pickPhoto = () => { unlockAudio(); $('#photoInput').click(); };
$('#photoBtn').addEventListener('click', pickPhoto);
$('#vcPhoto').addEventListener('click', pickPhoto);
$('#photoRemove').addEventListener('click', () => clearPhoto());

function clearLocation() {
  S.locSeq++;
  S.location = null;
  $('#locationPreview').hidden = true;
  composerState();
}
async function pickLocation() {
  unlockAudio();
  if (!navigator.geolocation) {
    addEl('msg error', "This browser can't share a location.");
    return;
  }
  const seq = ++S.locSeq;
  $('#locationText').textContent = 'Getting your location…';
  $('#locationPreview').hidden = false;
  navigator.geolocation.getCurrentPosition((pos) => {
    if (seq !== S.locSeq) return;   // the user removed/replaced it while the fix was pending
    S.location = { lat: pos.coords.latitude, lon: pos.coords.longitude, accuracy: pos.coords.accuracy };
    $('#locationText').textContent = locationLabel(S.location) + ', for this message only.';
    composerState();
  }, (err) => {
    if (seq !== S.locSeq) return;
    S.location = null;
    $('#locationPreview').hidden = true;
    addEl('msg error', 'Could not get your location: ' + (err.message || 'permission denied'));
  }, { enableHighAccuracy: false, timeout: 15000, maximumAge: 60000 });
}
const pickLocationSafe = () => { pickLocation().catch((e) => addEl('msg error', 'Could not get your location: ' + e.message)); };
$('#locBtn').addEventListener('click', pickLocationSafe);
$('#locationRemove').addEventListener('click', clearLocation);
$('#photoInput').addEventListener('change', async (e) => {
  const file = e.target.files && e.target.files[0];
  e.target.value = '';
  if (!file) return;
  try {
    const p = await preparePhoto(file);
    clearPhoto();
    S.photo = p;
    $('#photoThumb').src = p.url;
    $('#photoPreview').hidden = false;
    composerState();
    warmUp();
  } catch (err) { addEl('msg error', 'Could not use that photo: ' + err.message); }
});

// ---------------- Warm-up ----------------
// Tells the server the user is about to ask something, so it can load the model and read this
// conversation while they're still talking (see llm.warm). At most every 15 s per conversation.
let lastWarm = { cid: null, at: 0 };
function warmUp(force = false) {
  if (!S.token) return;
  const now = Date.now();
  if (!force && lastWarm.cid === S.cid && now - lastWarm.at < 15000) return;
  lastWarm = { cid: S.cid, at: now };
  api('/api/warm', { method: 'POST', json: { conversation_id: S.cid || null } }).catch(() => {});
}

// ---------------- Conversations ----------------
async function loadConversation(cid) {
  const r = await (await api(`/api/conversations/${cid}/messages`)).json();
  S.cid = r.id;
  clearChat();
  let files = [];                                        // cards wait for her words, and go under them
  const cards = (after) => { for (const f of files) { if (f.role === 'picture') { after = addShot(f, after, null); continue; } const c = ChatFiles.card(f); if (after) after.after(c); else msgs.appendChild(c); after = c; } files = []; return after; };
  for (const m of r.messages) {
    if (m.role === 'user') cards(null);
    if (m.role === 'attachment' || m.role === 'picture') files.push(m);
    else if (m.role === 'sources') { const line = msgs.lastElementChild; if (line && line.classList.contains('after')) line.before(ChatWords.sources(m.items)); }
    else if (m.role === 'tool') addStep(m.name, TOOL_LABEL[m.name] || m.name);
    else if (m.role === 'user') {
      let loc = null;
      try { loc = m.location ? (typeof m.location === 'string' ? JSON.parse(m.location) : m.location) : null; } catch {}
      addUserMsg(m.text, m.image, loc);
    } else {
      const el = addEl('msg ' + m.role + (m.partial ? ' interrupted' : ''), m.role === 'assistant' ? '' : m.text);
      if (m.role === 'assistant') ChatWords.show(el, m.text || '', !!m.partial);
      if (m.partial) {
        const n = document.createElement('span');
        n.className = 'partial-note';
        n.textContent = 'Interrupted. The rest was not received.';
        el.appendChild(n);
      }
      if (m.role === 'assistant') answerLine(cards(el), m.text);
    }
  }
  cards(null);
  msgs.querySelectorAll('.trail').forEach(foldTrail);
  renderEmpty();
  scrollDown(true);
  warmUp();
}

async function newConversation() {
  interrupt();
  const r = await (await api('/api/conversations', { method: 'POST' })).json();
  S.cid = r.id;
  clearChat();
  renderEmpty();
}
$('#newChat').addEventListener('click', () => newConversation().catch((e) => addEl('msg error', 'Could not start a new conversation: ' + e.message)));

// ---------------- Settings ----------------
// Filled each time Settings is shown (showView).
async function loadSettings() {
  $('#speakToggle').checked = S.speak;
  $('#vcSilence').value = VC.silenceMs / 1000;
  $('#vcSilenceOut').textContent = (VC.silenceMs / 1000).toFixed(1) + ' s';
  $('#vcAwake').checked = VC.keepAwake;
  $('#vcLoud').checked = VC.loud;
  $('#vcBarge').checked = VC.barge;
  $('#ttsAac').checked = S.aac;
  $('#volRange').value = S.volume;
  $('#volOut').textContent = S.volume + '%';
  const standalone = isStandalone();
  $('#vcWhere').textContent = standalone
    ? "You're in the home-screen app. iOS turns its mic off when you switch apps (Cerys will tell you). To keep talking while you use other apps, open Cerys in Safari and start voice chat there."
    : "You're in Safari: Cerys should keep listening while you use other apps. If Safari keeps asking for the mic, tap aA > Website Settings > Microphone > Allow.";
  $('#openSafari').hidden = !standalone;
  $('#openSafari').href = 'x-safari-https://' + location.host + '/';
  $('#siteAddr').textContent = location.origin;
  loadVoices();
  loadMemory(); loadReminders(); loadJobs(); updateNotifyStatus(); loadModelStatus(); HerModels.load(); AppData.refresh();
  api('/api/system_prompt').then((r) => r.json()).then((j) => { $('#promptText').value = j.text; }).catch(() => {});
  $('#forgetMsg').textContent = '';
  api('/api/privacy').then((r) => r.json()).then((p) => {
    const keep = (d) => (d > 0 ? `${d} days` : 'until you delete them');
    $('#retentionInfo').textContent = 'Everything stays on your workstation, and Cerys deletes it on her own after a while. '
      + `Conversations: ${p.conversation_days > 0 ? p.conversation_days + ' days after you last use them' : 'until you delete them'}. `
      + `Tool log: ${keep(p.tool_log_days)}. Latency numbers: ${keep(p.timings_days)}. `
      + `Old versions of notes and files: ${keep(p.backup_days)}. Photos: with their conversation. `
      + `Reminders: ${keep(p.reminder_days)} after due. Pending confirmations: ${p.pending_hours} hours. `
      + `Coding jobs: ${keep(p.job_days)} after they finish. `
      + `Messages with desktop Cerys: ${keep(p.peer_days)}, at most ${p.peer_max}. `
      + 'Background reply scratch: removed after each reply (swept after an hour).';
  }).catch(() => {});
  loadSettingsLists();
}

function loadSettingsLists() {
  loadConvList();
  api('/api/timings?limit=30').then((r) => r.json()).then((j) => {
    const list = $('#timingList'); list.innerHTML = '';
    const turns = j.items.filter((t) => t.kind === 'turn');
    if (!turns.length) { list.textContent = 'No voice turns yet.'; return; }
    const avg = (k) => { const v = turns.map((t) => t[k]).filter((x) => typeof x === 'number'); return v.length ? fmt(v.reduce((a, b) => a + b, 0) / v.length) : '–'; };
    const head = document.createElement('div');
    head.className = 'item';
    head.textContent = `avg  STT ${avg('stt_roundtrip_ms')} | first word ${avg('first_token_ms')} | TTS ${avg('tts_first_ms')} | first audio ${avg('first_audio_ms')}`;
    list.appendChild(head);
    for (const t of turns) {
      const el = document.createElement('div');
      el.className = 'item';
      const f = (k) => (typeof t[k] === 'number' ? fmt(t[k]) : '–');
      el.textContent = `${new Date(t.ts * 1000).toLocaleTimeString()}  STT ${f('stt_roundtrip_ms')} | word ${f('first_token_ms')} | model ${f('model_total_ms')} | TTS ${f('tts_first_ms')} | audio ${f('first_audio_ms')}`;
      list.appendChild(el);
    }
  }).catch(() => {});
  api('/api/log?limit=50').then((r) => r.json()).then((j) => {
    const list = $('#toolLog'); list.innerHTML = '';
    if (!j.items.length) { list.textContent = 'No tool calls yet.'; return; }
    for (const t of j.items) {
      const el = document.createElement('div');
      el.className = 'item';
      el.textContent = `${new Date(t.ts * 1000).toLocaleString()}  ${t.ok ? '✓' : '✗'} ${t.tool}  ${t.summary}  (${t.ms} ms)`;
      list.appendChild(el);
    }
  }).catch(() => {});
}

// One conversation as Markdown, made here on the phone from what is on the screen anyway.
async function chatAsMarkdown(c) {
  const r = await (await api(`/api/conversations/${c.id}/messages`)).json(), out = [`# ${c.title}`, new Date(c.updated * 1000).toLocaleString()];
  for (const m of r.messages) {
    if (m.role === 'user') out.push(`**You:** ${m.text}${m.image ? ' (with a photo)' : ''}`);
    else if (m.role === 'assistant') out.push(`**Cerys:** ${Words.withoutCues(m.text)}${m.partial ? ' (interrupted)' : ''}`);
    else if (m.role === 'attachment') out.push(`(A file: ${m.name})`);
    else if (m.role === 'sources') out.push(`Sources: ${m.items.map((s) => `<${s.url}>`).join(', ')}`);
  }
  return new Blob([out.join('\n\n') + '\n']);
}
function loadConvList() {
  api('/api/conversations').then((r) => r.json()).then((j) => {
    const list = $('#convList'); list.innerHTML = '';
    for (const c of j.items) {
      const el = document.createElement('div');
      el.className = 'item conv' + (c.id === S.cid ? ' current' : '');
      const title = document.createElement('span');
      title.className = 'conv-title';
      title.textContent = c.title + ' · ' + new Date(c.updated * 1000).toLocaleDateString();
      title.onclick = () => { interrupt(); loadConversation(c.id).then(() => showView('chat'), () => {}); };
      const del = document.createElement('button');
      del.className = 'conv-del';
      del.textContent = 'Delete';
      del.setAttribute('aria-label', 'Delete conversation: ' + c.title);
      confirmTap(del, 'Sure?', async () => {
        const wasCurrent = c.id === S.cid;
        if (wasCurrent) interrupt();
        const r = await (await api(`/api/conversations/${c.id}`, { method: 'DELETE' })).json();
        if (wasCurrent) await loadConversation(r.current);
        loadConvList(); loadReminders(); loadJobs();
      });
      const keep = document.createElement('button');
      keep.className = 'conv-del conv-save';
      keep.textContent = 'Save';
      keep.setAttribute('aria-label', 'Save conversation: ' + c.title);
      let text = null;
      ChatFiles.saveButton(keep, () => `${(c.title || 'Conversation').replace(/[\\/:*?"<>|\x00-\x1f\s]+/g, ' ').trim().slice(0, 60) || 'Conversation'}.md`,
        () => (text = text || chatAsMarkdown(c).catch((e) => { text = null; throw e; })));
      el.append(title, keep, del);
      list.appendChild(el);
    }
  }).catch(() => {});
}

// Destructive buttons need two taps: the first arms the button for 4 s, the second does it.
function confirmTap(btn, armedLabel, action) {
  const label = btn.textContent;
  let timer = null;
  const disarm = () => { clearTimeout(timer); btn.classList.remove('armed'); btn.textContent = label; };
  btn.addEventListener('click', async (e) => {
    e.preventDefault(); e.stopPropagation();
    if (btn.disabled) return;
    if (!btn.classList.contains('armed')) {
      btn.classList.add('armed'); btn.textContent = armedLabel;
      timer = setTimeout(disarm, 4000);
      return;
    }
    disarm();
    btn.disabled = true;
    try { await action(); } catch (err) { addEl('msg error', 'Could not delete: ' + err.message); }
    btn.disabled = false;
  });
}

confirmTap($('#forgetAll'), 'Tap again to delete it all', async () => {
  interrupt();
  const r = await (await api('/api/forget', { method: 'POST', json: { confirm: true } })).json();
  S.cid = r.current;
  clearChat();
  clearPhoto();
  clearLocation();
  shownPending.clear();
  Q.items = [];
  store.del('queue');
  updateBanner();
  renderEmpty();
  $('#forgetMsg').textContent = 'Done. Conversations, photos, logs, latency numbers, reminders, pending actions, coding jobs, what scheduled tasks printed, messages with desktop Cerys and background-reply scratch are gone, and what the Repls kept: saved chats, undo copies, command output, web searches and pictures. Your notes, memory, files, scheduled tasks and new project folders are still there. Telegram is unpaired; the chat over there is yours to delete.'
    + (r.removed?.peer_messages_locked ? ' Messages with desktop Cerys are NOT deleted: they are encrypted and Cerys Desktop is locked. Log in to Cerys Desktop on the PC, then do this again.' : '');
  loadReminders(); loadJobs(); updateNotifyStatus(); Telegram.load();
  loadSettingsLists();
});

// Before voices were shared, each phone kept its own choice. Move it to the brain once (if nothing is chosen there
// yet), then forget it here. Returns the voice it set, if any.
async function moveOldVoice(j) {
  if (!S.oldVoice) return null;
  let set = null;
  if (!j.chosen && j.voices.includes(S.oldVoice) && S.oldVoice !== (j.current || j.default)) {
    set = (await (await api('/api/voices/current', { method: 'PUT', json: { voice: S.oldVoice } })).json()).current;
  }
  S.oldVoice = null;
  store.del('voice');
  return set;
}

let voicesLoaded = false;
async function loadVoices() {
  const sel = $('#voiceSelect');
  const range = $('#speedRange');
  try {
    const j = await (await api('/api/voices')).json();
    if (!voicesLoaded) {
      sel.innerHTML = '';
      for (const v of j.voices) {
        const o = document.createElement('option');
        o.value = v;
        const accent = v[0] === 'b' ? 'British' : 'American';
        const gender = v[1] === 'f' ? 'female' : 'male';
        o.textContent = `${v.slice(3)} (${accent} ${gender})`;
        sel.appendChild(o);
      }
      voicesLoaded = true;
    }
    const current = (await moveOldVoice(j)) || j.current || j.default;
    sel.value = current;
    sel.dataset.current = current;
    range.value = S.speed || j.speed || 1;
  } catch {
    sel.innerHTML = '<option>Server voice unavailable</option>';
  }
  $('#speedOut').textContent = (+range.value).toFixed(2) + '×';
}
// One voice everywhere: picking it here changes it in Cerys Desktop's Brain module too (and the other way round).
$('#voiceSelect').addEventListener('change', async (e) => {
  const sel = e.target;
  try {
    const j = await (await api('/api/voices/current', { method: 'PUT', json: { voice: sel.value } })).json();
    sel.value = sel.dataset.current = j.current;
  } catch { sel.value = sel.dataset.current || sel.value; }
});
$('#speedRange').addEventListener('input', (e) => { S.speed = +e.target.value; store.set('speed', S.speed); $('#speedOut').textContent = S.speed.toFixed(2) + '×'; });
$('#speakToggle').addEventListener('change', (e) => { S.speak = e.target.checked; store.set('speak', S.speak); });
$('#queuePersist').checked = Q.persist;
$('#queuePersist').addEventListener('change', (e) => {
  Q.persist = e.target.checked;
  store.set('queuePersist', Q.persist);
  queueSave();   // off: anything stored is removed now; on: what's held now is kept
});
$('#vcSilence').addEventListener('input', (e) => {
  VC.silenceMs = Math.round(+e.target.value * 1000);
  store.set('vcSilence', VC.silenceMs);
  $('#vcSilenceOut').textContent = (VC.silenceMs / 1000).toFixed(1) + ' s';
  vcSend({ type: 'config', end_silence_ms: VC.silenceMs });
});
$('#vcLoud').addEventListener('change', (e) => { VC.loud = e.target.checked; store.set('vcLoud', VC.loud); });
$('#ttsAac').addEventListener('change', (e) => { S.aac = e.target.checked; store.set('ttsAac', S.aac); });
$('#vcBarge').addEventListener('change', (e) => {
  VC.barge = e.target.checked; S.barge = VC.barge; store.set('vcBarge', VC.barge);
  if (VC.barge && VC.on) {
    if (S.phase === 'thinking' || S.phase === 'speaking') bargeListen();
    else if (S.phase === 'idle') listen();
  }
});
$('#volRange').addEventListener('input', (e) => {
  S.volume = +e.target.value;
  store.set('volume', S.volume);
  $('#volOut').textContent = S.volume + '%';
});
$('#vcAwake').addEventListener('change', (e) => {
  VC.keepAwake = e.target.checked;
  store.set('vcAwake', VC.keepAwake);
  if (VC.keepAwake) keepAwake(); else releaseWake();
});
$('#previewVoice').addEventListener('click', () => {
  unlockAudio();
  speaker.stop();
  speaker.enqueue("Cerys here. This is how I sound on your phone. What do you need?");
});
$('#savePrompt').addEventListener('click', async () => {
  try {
    await api('/api/system_prompt', { method: 'PUT', json: { text: $('#promptText').value } });
    $('#promptSaved').textContent = 'Saved. Applies to the next message.';
  } catch (e) { $('#promptSaved').textContent = 'Could not save: ' + e.message; }
});
$('#resetToken').addEventListener('click', () => { store.del('token'); S.token = ''; feedClose(); showTokenDialog(''); });

// ---------------- Memory, reminders, notifications, notes/files, jobs ----------------

async function loadModelStatus() {
  try {
    const m = await (await api('/api/model')).json();
    $('#modelStatus').textContent = m.api
      ? `${m.name}${m.leaves ? `: runs at ${m.leaves}, so what you say leaves your computer` : ''}.`
      : m.loaded
      ? `Loaded in memory${m.size_vram ? ` (${Math.round(m.size_vram / 1e9)} GB on the GPU)` : ''}.`
      : `Not loaded right now${m.error ? ` (${m.error})` : ''}; the next warm-up will load it.`;
  } catch (e) { $('#modelStatus').textContent = 'Could not check the model: ' + e.message; }
}
$('#preloadModel').addEventListener('click', async () => {
  warmUp();
  $('#modelStatus').textContent = 'Preloading…';
  setTimeout(loadModelStatus, 1500);
});

async function loadMemory() {
  try {
    const j = await (await api('/api/memory')).json();
    $('#memoryText').value = j.text || '';
  } catch {}
}
$('#saveMemory').addEventListener('click', async () => {
  try {
    await api('/api/memory', { method: 'PUT', json: { text: $('#memoryText').value } });
    $('#memoryMsg').textContent = 'Saved. Applies to the next message.';
  } catch (e) { $('#memoryMsg').textContent = 'Could not save: ' + e.message; }
});
confirmTap($('#clearMemory'), 'Tap again to clear', async () => {
  await api('/api/memory', { method: 'PUT', json: { text: '' } });
  $('#memoryText').value = '';
  $('#memoryMsg').textContent = 'Memory cleared.';
});

async function loadReminders() {
  const list = $('#reminderList');
  try {
    const j = await (await api('/api/reminders')).json();
    list.innerHTML = '';
    if (!j.items.length) { list.textContent = 'No upcoming reminders.'; return; }
    for (const r of j.items) {
      const el = document.createElement('div');
      el.className = 'item';
      const text = document.createElement('div');
      text.textContent = `${r.kind === 'alarm' ? 'Alarm' : r.kind === 'timer' ? 'Timer' : 'Reminder'} · ${new Date(r.due * 1000).toLocaleString()}\n${r.text}`;
      text.style.whiteSpace = 'pre-wrap';
      const acts = document.createElement('div');
      acts.className = 'row-actions';
      if (r.due <= Date.now() / 1000) {
        const done = document.createElement('button');
        done.className = 'secondary'; done.textContent = 'Done';
        done.addEventListener('click', async () => {
          await api(`/api/reminders/${r.id}/ack`, { method: 'POST' }).catch(() => {});
          loadReminders();
        });
        acts.appendChild(done);
      }
      const del = document.createElement('button');
      del.className = 'conv-del'; del.textContent = 'Delete';
      confirmTap(del, 'Sure?', async () => { await api(`/api/reminders/${r.id}`, { method: 'DELETE' }); loadReminders(); });
      acts.appendChild(del);
      el.append(text, acts);
      list.appendChild(el);
    }
  } catch { list.textContent = 'Could not load reminders.'; }
}

function b64ToUint8(base64) {
  const pad = '='.repeat((4 - base64.length % 4) % 4);
  const raw = atob((base64 + pad).replace(/-/g, '+').replace(/_/g, '/'));
  return Uint8Array.from(raw, (c) => c.charCodeAt(0));
}

async function swReady() {
  if (!('serviceWorker' in navigator)) throw new Error('service workers are not supported');
  await navigator.serviceWorker.register('/sw.js');
  return navigator.serviceWorker.ready;
}

async function updateNotifyStatus() {
  const el = $('#notifyStatus');
  if (!('Notification' in window) || !('PushManager' in window) || !('serviceWorker' in navigator)) {
    el.textContent = 'Notifications aren’t supported in this browser. On iPhone, use iOS 16.4+ and the home-screen app.';
    $('#notifyEnable').hidden = true;
    return;
  }
  try {
    const reg = await swReady();
    const sub = await reg.pushManager.getSubscription();
    const server = await (await api('/api/push/status')).json();
    if (Notification.permission === 'granted' && sub && server.subscriptions > 0) {
      el.textContent = 'Notifications are on for this device.';
      $('#notifyEnable').textContent = 'Notifications enabled';
    } else if (Notification.permission === 'granted' && sub) {
      el.textContent = 'This device is subscribed, but the server has no subscription after a reset. Tap Enable to register it again.';
      $('#notifyEnable').textContent = 'Enable notifications';
    } else {
      el.textContent = isStandalone()
        ? 'Notifications are off. Enable them to hear about reminders and finished jobs.'
        : 'Open Cerys from the home screen to enable notifications (Safari tabs cannot receive them).';
      $('#notifyEnable').textContent = 'Enable notifications';
    }
  } catch (e) { el.textContent = 'Notifications unavailable: ' + e.message; }
}

async function enableNotifications() {
  try {
    // Ask first, while this click is still a user gesture (iOS requires that).
    if (Notification.permission !== 'granted') {
      const permission = await Notification.requestPermission();
      if (permission !== 'granted') { $('#notifyStatus').textContent = 'Notification permission was denied.'; return; }
    }
    const reg = await swReady();
    const key = (await (await api('/api/push/key')).json()).public_key;
    let sub = await reg.pushManager.getSubscription();
    if (!sub) sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64ToUint8(key) });
    const json = sub.toJSON();
    await api('/api/push/subscribe', { method: 'POST', json: { endpoint: json.endpoint, keys: json.keys } });
    $('#notifyStatus').textContent = 'Notifications are on for this device.';
    $('#notifyEnable').textContent = 'Notifications enabled';
  } catch (e) {
    $('#notifyStatus').textContent = 'Could not enable notifications: ' + e.message;
  }
}
$('#notifyEnable').addEventListener('click', enableNotifications);
$('#notifyTest').addEventListener('click', async () => {
  try { await api('/api/push/test', { method: 'POST' }); $('#notifyStatus').textContent = 'Test sent.'; }
  catch (e) { $('#notifyStatus').textContent = 'Could not send a test: ' + e.message; }
});

// ---- Notes and files ----
const LIB = { mode: 'notes', path: '', selected: '' };
function libMsg(text) { $('#libMsg').textContent = text || ''; }
function libSetTab(mode) {
  LIB.mode = mode; LIB.path = ''; LIB.selected = '';
  $('#libTabNotes').classList.toggle('active', mode === 'notes');
  $('#libTabFiles').classList.toggle('active', mode === 'files');
  $('#libTitle').textContent = mode === 'notes' ? 'Notes' : 'Files';
  libMsg('');
  loadLibrary();
}
async function openLibrary(mode) {
  $('#library').showModal();
  libSetTab(mode);
}
$('#openNotes').addEventListener('click', () => openLibrary('notes'));
$('#openFiles').addEventListener('click', () => openLibrary('files'));
$('#libClose').addEventListener('click', () => $('#library').close());
$('#libTabNotes').addEventListener('click', () => libSetTab('notes'));
$('#libTabFiles').addEventListener('click', () => libSetTab('files'));

function libItem(label, sub, selected, onOpen, actions = []) {
  const el = document.createElement('div');
  el.className = 'item' + (selected ? ' sel' : '');
  const grow = document.createElement('div');
  grow.className = 'grow'; grow.textContent = label;
  el.appendChild(grow);
  if (sub) { const t = document.createElement('span'); t.className = 'tag'; t.textContent = sub; el.appendChild(t); }
  for (const a of actions) el.appendChild(a);
  el.addEventListener('click', (e) => { if (!e.target.closest('button')) onOpen(); });
  return el;
}

async function loadLibrary() {
  const list = $('#libList');
  list.innerHTML = '';
  libMsg('');
  try {
    if (LIB.mode === 'notes') {
      $('#libBreadcrumb').textContent = 'workspace/notes';
      const j = await (await api('/api/notes')).json();
      if (!j.items.length) list.textContent = 'No notes yet.';
      for (const n of j.items) {
        const el = libItem(n.name, new Date(n.updated * 1000).toLocaleDateString(), LIB.selected === n.name,
          () => loadNote(n.name));
        list.appendChild(el);
      }
    } else {
      $('#libBreadcrumb').textContent = 'workspace/files/' + LIB.path;
      const j = await (await api('/api/files?path=' + encodeURIComponent(LIB.path))).json();
      if (LIB.path) {
        const parent = LIB.path.split('/').slice(0, -1).join('/');
        list.appendChild(libItem('..', '', false, () => { LIB.path = parent; libMsg(''); loadLibrary(); }));
      }
      if (!j.items.length) list.appendChild(libItem('(empty folder)', '', false, () => {}));
      for (const f of j.items) {
        const el = libItem(f.name, f.dir ? 'folder' : `${f.size} B`, LIB.selected === f.path,
          () => { if (f.dir) { LIB.path = f.path; libMsg(''); loadLibrary(); } else loadFile(f.path); });
        list.appendChild(el);
      }
    }
  } catch (e) { list.textContent = 'Could not load: ' + e.message; }
}

async function loadNote(name) {
  try {
    const j = await (await api('/api/notes/' + encodeURIComponent(name))).json();
    LIB.selected = name;
    $('#libName').value = name;
    $('#libText').value = j.text;
    libMsg('');
    loadLibrary();
  } catch (e) { libMsg('Could not open: ' + e.message); }
}
async function loadFile(path) {
  try {
    const j = await (await api('/api/files/content?path=' + encodeURIComponent(path))).json();
    LIB.selected = path;
    $('#libName').value = path;
    $('#libText').value = j.text;
    libMsg('');
    loadLibrary();
  } catch (e) { libMsg('Could not open: ' + e.message); }
}

$('#libNew').addEventListener('click', () => {
  LIB.selected = '';
  $('#libName').value = LIB.mode === 'files' && LIB.path ? LIB.path + '/' : '';
  $('#libText').value = '';
  libMsg('New ' + (LIB.mode === 'notes' ? 'note' : 'file') + ': give it a name and save.');
});
$('#libSave').addEventListener('click', async () => {
  const name = $('#libName').value.trim();
  const text = $('#libText').value;
  if (!name) { libMsg('Give it a name first.'); return; }
  try {
    if (LIB.mode === 'notes') await api('/api/notes/' + encodeURIComponent(name), { method: 'PUT', json: { text } });
    else await api('/api/files/content', { method: 'PUT', json: { path: name, text } });
    LIB.selected = name;
    libMsg('Saved.');
    loadLibrary();
  } catch (e) { libMsg('Could not save: ' + e.message); }
});
$('#libShare').addEventListener('click', async () => {
  const name = $('#libName').value.trim().split('/').pop();
  if (!name) { libMsg('Select something to save.'); return; }
  libMsg(await ChatFiles.save(LIB.mode === 'notes' ? `${name}.md` : name, new Blob([$('#libText').value])));
});
confirmTap($('#libDelete'), 'Tap again to delete', async () => {
  if (!LIB.selected) { libMsg('Select something to delete.'); return; }
  try {
    if (LIB.mode === 'notes') await api('/api/notes/' + encodeURIComponent(LIB.selected), { method: 'DELETE' });
    else await api('/api/files?path=' + encodeURIComponent(LIB.selected), { method: 'DELETE' });
    LIB.selected = '';
    $('#libName').value = ''; $('#libText').value = '';
    libMsg('Deleted (a backup was kept).');
    loadLibrary();
  } catch (e) { libMsg('Could not delete: ' + e.message); }
});

// ---- Coding jobs ----
let jobStream = null;        // { id, abort } while the Logs sheet is open

const JOB_STATUS = {
  starting: 'Starting…', running: 'Running', done: 'Done', failed: 'Failed',
  stopped: 'Stopped', timeout: 'Timed out', unknown: 'Unknown', steered: 'Steered',
};

function jobRunning(status) { return status === 'starting' || status === 'running'; }

function setJobLive(status) {
  $('#jobLiveStatus').textContent = JOB_STATUS[status] || status || '—';
  const live = jobRunning(status);
  $('#jobLiveDot').hidden = !live;
  $('#jobSteerRow').hidden = !live;
  $('#jobSteerInput').disabled = !live;
  $('#jobSteerBtn').disabled = !live;
}

function closeJobStream() {
  if (jobStream) {
    try { jobStream.abort.abort(); } catch {}
    jobStream = null;
  }
}

async function openJobLogs(job) {
  closeJobStream();
  $('#jobLogsTitle').textContent = `Job #${job.id} logs`;
  const pre = $('#jobLogsText');
  pre.textContent = '';
  $('#jobSteerInput').value = '';
  $('#jobSteerMsg').textContent = '';
  setJobLive(job.status);
  if (!$('#jobLogsDialog').open) $('#jobLogsDialog').showModal();
  const abort = new AbortController();
  jobStream = { id: job.id, abort };
  try {
    const res = await api(`/api/jobs/${job.id}/stream`, { signal: abort.signal });
    const reader = res.body.getReader();
    const dec = new TextDecoder();
    let buf = '';
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let i;
      while ((i = buf.indexOf('\n\n')) >= 0) {
        const block = buf.slice(0, i); buf = buf.slice(i + 2);
        let event = 'message', data = '';
        for (const line of block.split('\n')) {
          if (line.startsWith('event:')) event = line.slice(6).trim();
          else if (line.startsWith('data:')) data += line.slice(5).trim();
        }
        if (event === 'end') { await reader.cancel().catch(() => {}); loadJobs(); return; }
        if (!data) continue;
        let ev; try { ev = JSON.parse(data); } catch { continue; }
        if (ev.text) {
          const near = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 30;
          pre.appendChild(document.createTextNode(ev.text));
          if (near) pre.scrollTop = pre.scrollHeight;
        }
        if (ev.status) setJobLive(ev.status);
      }
    }
  } catch (e) {
    if (e.name !== 'AbortError' && e.message !== 'unauthorized') {
      pre.textContent += (pre.textContent ? '\n' : '') + '[stream stopped: ' + e.message + ']';
    }
  } finally {
    const mine = jobStream && jobStream.id === job.id;
    if (mine) jobStream = null;
    if (mine && !pre.textContent) pre.textContent = '(no output yet)';
  }
}

async function loadJobs() {
  const plist = $('#jobProjectList');
  const jlist = $('#jobList');
  try {
    const p = await (await api('/api/jobs/projects')).json();
    plist.innerHTML = '';
    if (!p.items.length) plist.textContent = 'No projects allowed yet.';
    for (const project of p.items) {
      const el = document.createElement('div');
      el.className = 'item';
      const grow = document.createElement('div'); grow.className = 'grow'; grow.textContent = `${project.name} — ${project.path}`;
      const del = document.createElement('button'); del.className = 'conv-del'; del.textContent = 'Remove';
      confirmTap(del, 'Sure?', async () => { await api('/api/jobs/projects/' + encodeURIComponent(project.name), { method: 'DELETE' }); loadJobs(); });
      el.append(grow, del); plist.appendChild(el);
    }
    const j = await (await api('/api/jobs')).json();
    jlist.innerHTML = '';
    if (!j.items.length) jlist.textContent = 'No coding jobs yet.';
    for (const job of j.items) {
      const el = document.createElement('div');
      el.className = 'item job-row';
      const grow = document.createElement('div'); grow.className = 'grow';
      grow.textContent = `#${job.id} ${job.status} · ${job.project} · ${job.agent}`;
      el.appendChild(grow);
      const logs = document.createElement('button'); logs.className = 'conv-del'; logs.textContent = 'Logs';
      logs.addEventListener('click', () => openJobLogs(job));
      el.appendChild(logs);
      if (job.status === 'running' || job.status === 'starting') {
        const stop = document.createElement('button'); stop.className = 'conv-del'; stop.textContent = 'Stop';
        confirmTap(stop, 'Sure?', async () => { await api(`/api/jobs/${job.id}/stop`, { method: 'POST' }); loadJobs(); });
        el.appendChild(stop);
      } else {
        const rm = document.createElement('button'); rm.className = 'conv-del'; rm.textContent = 'Remove';
        confirmTap(rm, 'Sure?', async () => { await api(`/api/jobs/${job.id}`, { method: 'DELETE' }); loadJobs(); });
        el.appendChild(rm);
      }
      jlist.appendChild(el);
    }
  } catch (e) { jlist.textContent = 'Could not load jobs: ' + e.message; }
}
$('#jobAdd').addEventListener('click', async () => {
  const name = $('#jobNameInput').value.trim();
  const path = $('#jobPathInput').value.trim();
  $('#jobMsg').textContent = '';
  try {
    await api('/api/jobs/projects', { method: 'POST', json: { name, path } });
    $('#jobNameInput').value = ''; $('#jobPathInput').value = '';
    $('#jobMsg').textContent = 'Project allowed.';
    loadJobs();
  } catch (e) { $('#jobMsg').textContent = 'Could not add: ' + e.message; }
});
$('#jobLogsClose').addEventListener('click', () => { closeJobStream(); $('#jobLogsDialog').close(); });
$('#jobLogsDialog').addEventListener('close', closeJobStream);
$('#jobSteerInput').addEventListener('keydown', (e) => {
  if (e.key === 'Enter') { e.preventDefault(); $('#jobSteerBtn').click(); }
});
confirmTap($('#jobSteerBtn'), 'Tap again to stop & steer', async () => {
  const stream = jobStream;
  const instruction = $('#jobSteerInput').value.trim();
  if (!stream) { $('#jobSteerMsg').textContent = 'Open a running job first.'; return; }
  if (!instruction) { $('#jobSteerMsg').textContent = 'Type an instruction for the follow-up.'; $('#jobSteerInput').focus(); return; }
  $('#jobSteerMsg').textContent = 'Stopping and starting a follow-up…';
  try {
    const r = await (await api(`/api/jobs/${stream.id}/steer`, { method: 'POST', json: { instruction } })).json();
    $('#jobLogsText').textContent = '';
    openJobLogs(r.job);
    loadJobs();
  } catch (e) {
    $('#jobSteerMsg').textContent = 'Could not steer: ' + e.message;
  }
});

// ---------------- Her brain: what lights it, what it says ----------------
// This phone's own activity, only while the shared feed isn't connected (otherwise the feed already carries it).
function localAct(ev) { if (!Feed.live) Brain.activity(Object.assign({ src: 'app' }, ev)); }
// Words being written, coalesced like the brain's own feed (at most every 100 ms).
function localTokens() {
  BV.tokN++;
  if (BV.tokTimer) return;
  BV.tokTimer = setTimeout(() => { localAct({ kind: 'tokens', n: BV.tokN }); BV.tokN = 0; BV.tokTimer = null; }, 100);
}
// Her voice started playing: her speaking region follows its loudness.
function brainHearHer(r) {
  localAct({ kind: 'speak' });
  if (!r || !r.env) return;
  r.env.then((env) => {
    if (env && !player.paused) Brain.voice({ event: 'clip', env, step_ms: 40, elapsed_s: player.currentTime || 0 });
  }, () => {});
}

// The one line under her brain: voice chat's state, a short notice, or that home can't be reached. Idle: nothing.
function brainCaption() {
  let text = '';
  if (BV.notice) text = BV.notice;
  else if (VC.on) text = VC_LABEL[VC.state] || '';
  else if (S.offline) text = "Can't reach home right now";
  $('#brainCaption').textContent = text;
  $('#brainMute').textContent = VC.userMuted ? 'Unmute' : 'Mute';
  $('#brainMute').setAttribute('aria-pressed', String(VC.userMuted));
  $('#brainTap').setAttribute('aria-label', VC.on ? 'Voice chat. Tap to answer now, or to interrupt Cerys' : 'Talk to Cerys');
}
function brainSay(text) {
  BV.notice = String(text || '').slice(0, 160);
  clearTimeout(BV.timer);
  BV.timer = setTimeout(() => { BV.notice = ''; brainCaption(); }, 4500);
  brainCaption();
}

$('#brainTap').addEventListener('click', () => {
  unlockAudio();
  Brain.voice({ event: 'touch' });
  if (VC.on) voiceTap();
  else if (S.offline) brainSay("Can't reach home right now. The chat holds typed messages until she's back.");
  else startVoiceChat();
});
$('#brainMute').addEventListener('click', toggleMute);
$('#brainEnd').addEventListener('click', () => stopVoiceChat());

// The shared feed, watched only while her brain is on screen and the app is in front. The server keeps at most two
// phone watchers (a newer one replaces the oldest), so a phone that slept without closing it never blocks Cerys Desktop.
function feedWanted() { return S.view === 'brain' && !document.hidden && !!S.token; }
function feedSync() { if (feedWanted()) feedOpen(); else feedClose(); }
function feedClose() {
  clearTimeout(Feed.timer);
  if (Feed.abort) { Feed.abort.abort(); Feed.abort = null; }
  Feed.live = false;
}
async function feedOpen() {
  clearTimeout(Feed.timer);
  if (Feed.abort || !feedWanted()) return;
  const abort = new AbortController();
  Feed.abort = abort;
  try {
    const res = await api('/api/activity', { headers: { 'X-Cerys-Client': 'phone' }, signal: abort.signal });
    Feed.live = true;
    Feed.delay = 2000;
    if (S.offline) scheduleReconnect(true);   // home answers again: the fallback check sends what it held
    const reader = res.body.getReader();
    const dec = new TextDecoder();
    let buf = '';
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let i;
      while ((i = buf.indexOf('\n\n')) >= 0) {
        const block = buf.slice(0, i); buf = buf.slice(i + 2);
        for (const line of block.split('\n')) {
          if (!line.startsWith('data:')) continue;
          let ev;
          try { ev = JSON.parse(line.slice(5)); } catch { continue; }
          // her own forms (core, lattice, constellation) follow her activity; Cerys Desktop's shape requests stay Cerys Desktop's
          if (ev && ev.type === 'activity' && ev.kind !== 'form') Brain.activity(ev);
        }
      }
    }
  } catch (e) {
    if (!abort.signal.aborted && unreachable(e)) Brain.activity({ kind: 'status', brain: 'away' });
  } finally {
    if (Feed.abort === abort) { Feed.abort = null; Feed.live = false; }
  }
  if (!abort.signal.aborted && feedWanted()) {
    Feed.timer = setTimeout(feedOpen, Feed.delay);
    Feed.delay = Math.min(Feed.delay * 2, 60000);
  }
}

// ---------------- Views and the menu ----------------
const VIEWS = { brain: '#brainView', chat: '#chatView', overview: '#overviewView', planner: '#plannerView', activity: '#activityView', agents: '#agentsView', settings: '#settings' };
function showView(v) {
  if (!VIEWS[v]) v = 'brain';
  const was = S.view;
  S.view = v;
  document.body.dataset.view = v;
  if (was !== v) {
    const el = $(VIEWS[v]);
    el.classList.remove('arrive');
    void el.offsetWidth;
    el.classList.add('arrive');
  }
  document.querySelectorAll('.nav-item').forEach((b) => {
    if (b.dataset.go === v) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current');
  });
  Brain.run(v === 'brain' && !document.hidden);
  feedSync();
  brainCaption();
  if (v === 'settings' && was !== 'settings') loadSettings();
  if (v === 'chat') { scrollDown(true); threads(); }
  document.dispatchEvent(new CustomEvent('cerys-view', { detail: v }));      // planner.js and later pages listen
}

const drawer = $('#drawer');
const scrim = $('#scrim');
let drawerTimer = null;
function openDrawer() {
  clearTimeout(drawerTimer);
  scrim.hidden = false;
  drawer.inert = false;
  $('#app').inert = true;
  requestAnimationFrame(() => { scrim.classList.add('show'); drawer.classList.add('open'); });
  $('#menuBtn').setAttribute('aria-expanded', 'true');
  loadRecent();
  AppData.refresh();
  setTimeout(() => (drawer.querySelector('[aria-current="page"]') || drawer.querySelector('.nav-item')).focus({ preventScroll: true }), 60);
}
function closeDrawer() {
  if (!drawer.classList.contains('open')) return;
  drawer.classList.remove('open');
  scrim.classList.remove('show');
  drawer.inert = true;
  $('#app').inert = false;
  $('#menuBtn').setAttribute('aria-expanded', 'false');
  drawerTimer = setTimeout(() => { scrim.hidden = true; }, 300);
}
$('#menuBtn').addEventListener('click', () => (drawer.classList.contains('open') ? closeDrawer() : openDrawer()));
scrim.addEventListener('click', closeDrawer);
document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeDrawer(); });
drawer.querySelectorAll('.nav-item').forEach((b) => b.addEventListener('click', () => { showView(b.dataset.go); closeDrawer(); }));
$('#drawerNew').addEventListener('click', async () => {
  closeDrawer();
  try { await newConversation(); showView('chat'); } catch (e) { addEl('msg error', 'Could not start a new conversation: ' + e.message); }
});
// A swipe to the left closes the menu.
(() => {
  let x0 = null, y0 = 0;
  drawer.addEventListener('touchstart', (e) => { x0 = e.touches[0].clientX; y0 = e.touches[0].clientY; }, { passive: true });
  drawer.addEventListener('touchmove', (e) => {
    if (x0 === null) return;
    const dx = e.touches[0].clientX - x0, dy = e.touches[0].clientY - y0;
    if (dx < -50 && Math.abs(dx) > Math.abs(dy) * 1.5) { x0 = null; closeDrawer(); }
  }, { passive: true });
  drawer.addEventListener('touchend', () => { x0 = null; }, { passive: true });
})();

// Looking through all conversations: at home, and what you type is kept nowhere.
let findTimer = null, findSeq = 0;
$('#findChats').addEventListener('input', () => { clearTimeout(findTimer); findTimer = setTimeout(findChats, 220); });
async function findChats() {
  const words = $('#findChats').value.trim(), list = $('#recentList'), seq = ++findSeq;
  if (words.length < 2) { loadRecent(); return; }
  let items;
  try { items = (await (await api('/api/conversations/search', { method: 'POST', json: { words } })).json()).items; } catch (e) { items = null; }
  if (seq !== findSeq) return;
  list.textContent = '';
  if (!items || !items.length) list.appendChild(ChatWords.make('div', 'recent-empty', items ? 'Nothing found.' : 'Could not search.'));
  for (const c of items || []) {
    const b = ChatWords.make('button', 'recent-item found');
    b.append(ChatWords.make('span', 'found-title', c.title || 'Untitled'), ChatWords.make('span', 'found-text', `${c.who === 'you' ? 'You: ' : ''}${c.text}`));
    b.addEventListener('click', async () => {
      closeDrawer();
      interrupt();
      showView('chat');
      try { if (c.id !== S.cid) await loadConversation(c.id); } catch (e) { addEl('msg error', 'Could not open it: ' + e.message); return; }
      const first = words.split(/\s+/)[0].toLowerCase(), hit = [...msgs.querySelectorAll('.msg')].reverse().find((m) => m.textContent.toLowerCase().includes(first));
      if (hit) { atEnd = false; hit.scrollIntoView({ block: 'center' }); hit.classList.add('hit'); setTimeout(() => hit.classList.remove('hit'), 1800); }
    });
    list.appendChild(b);
  }
}

async function loadRecent() {
  const list = $('#recentList');
  if ($('#findChats').value.trim().length >= 2) return;
  try {
    const j = await (await api('/api/conversations')).json();
    list.innerHTML = '';
    if (!j.items.length) {
      const e = document.createElement('div'); e.className = 'recent-empty'; e.textContent = 'No conversations yet.';
      list.appendChild(e);
      return;
    }
    for (const c of j.items.slice(0, 8)) {
      const b = document.createElement('button');
      b.className = 'recent-item' + (c.id === S.cid ? ' current' : '');
      b.textContent = c.title || 'Untitled';
      if (c.id === S.cid) b.setAttribute('aria-current', 'true');
      b.addEventListener('click', () => {
        closeDrawer();
        if (c.id !== S.cid) { interrupt(); loadConversation(c.id).catch((e) => addEl('msg error', 'Could not open it: ' + e.message)); }
        showView('chat');
      });
      list.appendChild(b);
    }
  } catch { list.innerHTML = ''; }
}

// ---------------- Themes ----------------
// The owner's own: Cerys Desktop's (widow, moonsilk, graphite, parchment) and the desktop's. Kept on this phone only (a name).
const THEMES = [['widow', 'Widow'], ['moonsilk', 'Moonsilk'], ['graphite', 'Graphite'], ['parchment', 'Parchment'],
  ['stardrift', 'Stardrift'], ['nullroute', 'Nullroute'], ['fernlight', 'Fernlight'], ['phosphor', 'Phosphor'],
  ['redline', 'Redline']];
function applyTheme(name, save = true) {
  if (!THEMES.some(([id]) => id === name)) name = 'widow';
  document.documentElement.dataset.theme = name;
  if (save) store.set('theme', name);
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.content = getComputedStyle(document.documentElement).getPropertyValue('--void').trim() || '#000000';
  Brain.theme();
  document.querySelectorAll('.theme-card').forEach((c) => c.setAttribute('aria-checked', String(c.dataset.theme === name)));
}
(() => {
  const grid = $('#themeGrid');
  for (const [id, label] of THEMES) {
    const b = document.createElement('button');
    b.className = 'theme-card';
    b.dataset.theme = id;
    b.setAttribute('role', 'radio');
    const sw = document.createElement('span'); sw.className = 'swatches';
    sw.append(document.createElement('i'), document.createElement('i'), document.createElement('i'));
    const text = document.createElement('span');
    const name = document.createElement('span'); name.className = 'name'; name.textContent = label;
    const her = document.createElement('span'); her.className = 'her'; her.textContent = 'Hello.';
    text.append(name, document.createElement('br'), her);
    b.append(sw, text);
    b.addEventListener('click', () => applyTheme(id));
    grid.appendChild(b);
  }
  applyTheme(store.get('theme', 'widow'), false);
})();

// ---------------- Token ----------------
function showTokenDialog(err) {
  const d = $('#tokenDialog');
  $('#tokenError').textContent = err || '';
  if (!d.open) d.showModal();
}
$('#tokenForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  S.token = $('#tokenInput').value.trim();
  try {
    await api('/api/auth/check');
    store.set('token', S.token);
    $('#tokenDialog').close();
    start();
    feedSync();
  } catch (err) {
    if (err.message !== 'unauthorized') $('#tokenError').textContent = 'Could not reach the server: ' + err.message;
  }
});
$('#tokenDialog').addEventListener('cancel', (e) => e.preventDefault());

// A notification can name the conversation it is about (/#chat=12): an answer to something they asked on Telegram.
const chatInHash = (url) => Number((/#chat=(\d{1,12})$/.exec(url || '') || [])[1]) || 0;
if ('serviceWorker' in navigator) navigator.serviceWorker.addEventListener('message', (e) => {
  const cid = chatInHash(e.data?.open);
  if (!cid) return;
  loadPending();
  if (S.chatAbort && cid !== S.cid) return;                    // she is answering them here: that isn't cut off for it
  loadConversation(cid).then(() => showView('chat'), () => {});
});

// ---------------- Boot ----------------
async function start() {
  setPhase('idle');
  queueLoad();
  try {
    const j = await (await api('/api/conversations')).json();
    setStatus(true);
    const asked = chatInHash(location.href);
    await loadConversation(asked && j.items.some((c) => c.id === asked) ? asked : j.current);
    if (asked) { history.replaceState(null, '', location.pathname); showView('chat'); }
    loadPending();
    if (S.oldVoice) api('/api/voices').then((r) => r.json()).then(moveOldVoice).catch(() => {});
    for (const item of Q.items) { item.el = addUserMsg(item.text); markHeld(item.el, true); }
    flushQueue();
  } catch (e) {
    setStatus(false);
    if (unreachable(e)) {
      for (const item of Q.items) { item.el = addUserMsg(item.text); markHeld(item.el, true); }
      setOffline(true);
    } else if (e.message !== 'unauthorized') addEl('msg error', 'Server unreachable: ' + e.message);
  }
}

document.addEventListener('visibilitychange', () => { if (!document.hidden) warmUp(); });
document.addEventListener('visibilitychange', () => { Brain.run(S.view === 'brain' && !document.hidden); feedSync(); });
document.addEventListener('visibilitychange', () => {
  if (document.hidden && S.phase === 'recording') { interrupt(); try { rec.stop(); recStream.getTracks().forEach((t) => t.stop()); } catch {} }
});

if ('serviceWorker' in navigator) navigator.serviceWorker.register('/sw.js').catch(() => {});
showView('brain');     // home is her brain
if (!S.token) showTokenDialog('');
else start();
