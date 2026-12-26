'use strict';
// Runs in Cerys's page before her own scripts, only in the Android app, only at her own address (MainActivity.kt).
// Her pages are the ones the iPhone gets, unchanged. This gives them what Android's WebView lacks (Save, keeping the screen on, the
// safe areas, "this is the home-screen app"), tells the app when voice chat is on, and says Android where they say iPhone.
(() => {
  const port = window.cerysNative;
  if (!port || window.top !== window || window.CerysAndroid) return;

  // ---------------- to the app and back ----------------
  const waiting = new Map();
  let count = 0;
  const tell = (type, more = {}) => port.postMessage(JSON.stringify({ type, ...more }));
  const ask = (type, more) => new Promise((resolve) => { const id = ++count; waiting.set(id, resolve); tell(type, { id, ...more }); });
  port.onmessage = (e) => {
    let m;
    try { m = JSON.parse(e.data); } catch { return; }
    const done = waiting.get(m.id);
    if (done) { waiting.delete(m.id); done(m.result); }
  };
  const give = (on, name, value) => Object.defineProperty(on, name, { value, configurable: true, writable: true });

  // ---------------- what the pages ask the browser for ----------------
  give(navigator, 'standalone', true);                       // isStandalone() in app.js

  // Save (chat-files.js): the page shares one file; Android asks where to put it and writes it there. No copy stays in the app.
  const base64 = (file) => new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(',')[1] || '');
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });
  give(navigator, 'canShare', (data) => !!(data && data.files && data.files.length === 1));
  give(navigator, 'share', async (data) => {
    if (!navigator.canShare(data)) throw new TypeError('one file at a time');
    const file = data.files[0];
    const said = await ask('save', { name: file.name, mime: file.type || 'application/octet-stream', data: await base64(file) });
    if (said === 'closed') throw new DOMException('closed', 'AbortError');
    if (said !== 'saved') throw new DOMException('could not save', 'DataError');
  });

  // The screen stays on while voice chat asks for it (app.js keepAwake()).
  give(navigator, 'wakeLock', {
    request: async () => {
      tell('awake', { on: true });
      return { release: async () => tell('awake', { on: false }) };
    },
  });

  // ---------------- the back button ----------------
  // The sheets that are open, the newest last: back closes that one, the way Escape does on a computer (a page may ask first).
  const sheets = [];
  const showModal = HTMLDialogElement.prototype.showModal;
  HTMLDialogElement.prototype.showModal = function () {
    showModal.call(this);
    sheets.push(this);
  };
  function back() {
    while (sheets.length && !sheets[sheets.length - 1].open) sheets.pop();
    const sheet = sheets[sheets.length - 1];
    if (sheet) {
      if (sheet.id === 'tokenDialog') return false;           // nothing behind it: leave the app
      if (sheet.dispatchEvent(new Event('cancel', { cancelable: true }))) sheet.close();
      return true;
    }
    const drawer = document.querySelector('#drawer');
    if (drawer && drawer.classList.contains('open')) {
      document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }));
      return true;
    }
    if (document.body && document.body.dataset.view !== 'brain' && typeof window.showView === 'function') { window.showView('brain'); return true; }
    return false;                                             // at home already
  }

  // "Talk" on the home screen. Her page may have just been opened, so it waits until she is there (S and VC are app.js's own).
  async function talk() {
    if (document.body.classList.contains('voice-on')) return;
    for (let i = 0; i < 80 && !(S.token && S.cid && !S.offline); i++) await new Promise((r) => setTimeout(r, 100));
    if (S.token && !S.offline) await window.startVoiceChat();
    if (!document.body.classList.contains('voice-on')) tell('voice', { on: false });
  }
  let watching = 0, loud = 0;
  function levelNow() {                                       // only how loud, for the thread on the home screen
    const v = Math.round((VC.lvl || 0) * 50) / 50;
    if (v !== loud) { loud = v; tell('level', { v }); }
  }

  // ---------------- called by the app ----------------
  give(window, 'CerysAndroid', Object.freeze({
    back,
    insets(top, right, bottom, left) {
      const style = document.documentElement.style;
      for (const [name, v] of [['--sat', top], ['--sar', right], ['--sab', bottom], ['--sal', left]]) style.setProperty(name, `${v}px`);
    },
    endVoice() { if (typeof window.stopVoiceChat === 'function') window.stopVoiceChat(); },
    // Asked by the widgets on the home screen.
    talk, chat() { window.showView('chat'); },
    photo(type, data) {                                       // picked by the app; from here on it is like one picked in the chat
      window.showView('chat');
      const box = new DataTransfer(), input = document.querySelector('#photoInput');
      box.items.add(new File([Uint8Array.from(atob(data), (c) => c.charCodeAt(0))], 'photo', { type }));
      input.files = box.files;
      input.dispatchEvent(new Event('change', { bubbles: true }));
    },
    mute() { window.toggleMute(); },
    tap() { if (document.body.classList.contains('voice-on')) window.voiceTap(); },
    watch(on) { clearInterval(watching); watching = on ? setInterval(levelNow, 80) : 0; },
  }));

  // ---------------- told to the app ----------------
  let voice = false, light = null;
  function voiceNow() {
    const on = document.body.classList.contains('voice-on');
    if (on !== voice) { voice = on; tell('voice', { on }); if (on) stateNow(); }
  }
  function stateNow() {                                       // the panel's own label ("Listening"), never what is said
    if (!voice) return;
    const label = document.querySelector('#vcLabel').textContent;
    tell('state', { state: document.querySelector('#orb').dataset.state, label, muted: document.querySelector('#vcMute').getAttribute('aria-pressed') === 'true' });
  }
  const COLOURS = ['raised', 'overlay', 'line', 'void', 'ink', 'ink-faint', 'accent', 'accent-ink', 'danger', 'brain-node', 'brain-hear', 'brain-think', 'brain-speak'];
  function lookNow() {                                        // the widgets wear her theme
    const css = getComputedStyle(document.documentElement);
    tell('look', Object.fromEntries(COLOURS.map((c) => [c, css.getPropertyValue(`--${c}`).trim()])));
  }
  function barsNow() {                                        // dark symbols in the status bar on a light theme
    const now = getComputedStyle(document.documentElement).colorScheme.includes('light');
    if (now !== light) { light = now; tell('bars', { light }); }
  }

  // ---------------- the words ----------------
  const NOTIFY_SOON = 'Not in the Android app yet. They come next, straight from your computer to this phone.';
  const WORDS = [
    [/iPhone plays her/g, 'Android plays her'],
    [/Notification text is encrypted to your phone; Apple's push service only sees routing metadata\. This is opt-in and can be turned off here or in iOS Settings\./g, 'This is opt-in.'],
    [/Settings > Safari \(or the app\)/g, 'Settings > Apps > Cerys > Permissions'],
    [/^You're in the home-screen app\..*$/s, "You're in the Android app: she keeps listening with the screen locked and while you use other apps. A notification shows it, and ends it."],
    [/^Notifications aren.t supported in this browser\..*$/s, NOTIFY_SOON],
  ];
  function reword(node) {
    const said = node.data;
    let now = said;
    for (const [from, to] of WORDS) now = now.replace(from, to);
    if (now !== said) node.data = now;
  }
  function rewordAll(root) {
    if (root.nodeType === Node.TEXT_NODE) { reword(root); return; }
    if (root.nodeType !== Node.ELEMENT_NODE) return;
    const walk = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    while (walk.nextNode()) reword(walk.currentNode);
  }

  document.addEventListener('DOMContentLoaded', () => {
    const style = document.createElement('style');
    style.textContent = '#openSafari { display: none !important; }';
    document.head.append(style);
    // Only the settings page's own words, never the chat's: what she or they say is left exactly as it is.
    const settings = document.querySelector('#settings');
    if (settings) {
      rewordAll(settings);
      new MutationObserver((changes) => { for (const c of changes) c.addedNodes.forEach(rewordAll); }).observe(settings, { childList: true, subtree: true });
    }
    new MutationObserver(voiceNow).observe(document.body, { attributes: true, attributeFilter: ['class'] });
    const panel = new MutationObserver(stateNow);
    panel.observe(document.querySelector('#orb'), { attributes: true, attributeFilter: ['data-state'] });
    panel.observe(document.querySelector('#vcMute'), { attributes: true, attributeFilter: ['aria-pressed'] });
    new MutationObserver(() => { barsNow(); lookNow(); }).observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
    window.addEventListener('load', () => { barsNow(); lookNow(); });
    tell('ready');
  });
})();
