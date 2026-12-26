'use strict';
// Draws her words in the chat: takes the tree words.js reads out of her Markdown and builds elements from it.
// Every bit of her text goes in as text (textContent), never as HTML; links only go to http(s) and open outside the app; nothing in her
// answer is ever loaded by itself. While she writes, finished blocks are left alone and only the last one is drawn again.
const ChatWords = (() => {
  const W = window.CerysWords;
  const HLJS = '/vendor/highlight/';
  const FOLDED = 20;                   // lines that show of a folded block (it folds above W.FOLD_OVER)
  const FADE_MS = 320;                 // new words fade in (styles.css, .in)
  const COLOUR_MS = 300;               // an unfinished code block gets its colours at most this often

  function make(tag, cls, text) {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    if (text !== undefined) el.textContent = text;
    return el;
  }
  // Fixed drawings, never her words.
  const ICON = {
    copy: '<svg class="idle" viewBox="0 0 24 24"><rect x="8.5" y="8.5" width="11" height="11" rx="2.5"/><path d="M15.5 5.5a2 2 0 0 0-2-2h-7a3 3 0 0 0-3 3v7a2 2 0 0 0 2 2"/></svg><svg class="done" viewBox="0 0 24 24"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>',
    again: '<svg viewBox="0 0 24 24"><path d="M19 12a7 7 0 1 1-2.2-5.1"/><path d="M19.5 3.5v4.5H15"/></svg>',
    wrap: '<svg viewBox="0 0 24 24"><path d="M4 6h16M4 12h12.5a3.5 3.5 0 0 1 0 7H12M4 18h3.5"/><path d="M14.5 16.5 12 19l2.5 2.5"/></svg>',
  };
  function iconButton(cls, icon, label) {
    const b = make('button', cls);
    b.type = 'button';
    b.innerHTML = ICON[icon];
    b.setAttribute('aria-label', label);
    return b;
  }
  // Copies on a tap, and says so with a tick.
  function copyButton(label, text) {
    const b = iconButton('copy', 'copy', label);
    b.addEventListener('click', async () => {
      try { await navigator.clipboard.writeText(text()); } catch { return; }
      b.classList.add('copied');
      b.setAttribute('aria-label', 'Copied');
      setTimeout(() => { b.classList.remove('copied'); b.setAttribute('aria-label', label); }, 1600);
    });
    return b;
  }

  // ---------------- colours ----------------
  // highlight.js, from this app's own files (vendor/README.md): the core at the first code block, a further language when a block names it.
  const asked = new Map();                                     // file -> promise
  function script(file) {
    if (!asked.has(file)) {
      asked.set(file, new Promise((ok, no) => {
        const s = make('script');
        s.src = `${HLJS}${file}?v=11.13.0`;
        s.onload = ok;
        s.onerror = () => { asked.delete(file); s.remove(); no(new Error('not loaded')); };      // home is away: plain code, and another try later
        document.head.appendChild(s);
      }));
    }
    return asked.get(file);
  }
  const ready = (lang) => !!(window.hljs && window.hljs.getLanguage(W.grammar(lang)));
  async function loadLanguage(lang) {
    await Promise.all([script('highlight.min.js'), script('files.js')]);
    const file = window.HLJS_FILES.get(W.grammar(lang));
    if (file && !ready(lang)) await script(`languages/${file}.min.js`);
    return ready(lang);
  }
  function paint(parent, tree) {
    for (const node of tree) {
      if (typeof node === 'string') parent.append(node);
      else { const el = make('span', node[0]); paint(el, node[1]); parent.append(el); }
    }
  }

  // ---------------- a code block ----------------
  // The same element grows while she writes it, so its scroll place, wrapping and folding stay as you set them.
  function codeBlock(block, opened = false) {
    const el = make('div', 'code'), top = make('div', 'code-top'), lang = make('span', 'lang'), pre = make('pre'), code = make('code');
    const more = make('button', 'code-more');
    let text = '', drawn = '', name = '', tried = '', paintedAt = 0;
    const wrap = iconButton('wrap', 'wrap', 'Wrap long lines');
    wrap.setAttribute('aria-pressed', 'false');
    wrap.addEventListener('click', () => { const on = el.classList.toggle('wrapped'); wrap.setAttribute('aria-pressed', String(on)); });
    pre.tabIndex = 0;
    pre.setAttribute('translate', 'no');
    code.spellcheck = false;
    pre.append(code);
    more.type = 'button';
    more.addEventListener('click', () => { opened = !opened; fold(); });
    top.append(lang, wrap);
    if (navigator.clipboard) top.append(copyButton('Copy this code', () => text));
    el.append(top, pre, more);
    function fold() {
      const n = W.lineCount(text), long = n > W.FOLD_OVER;
      more.hidden = !long;
      el.classList.toggle('folded', long && !opened);
      more.textContent = opened ? 'Show less' : `Show all ${n} lines`;
      more.setAttribute('aria-expanded', String(opened));
    }
    const colourNow = () => {
      const tree = W.colour(window.hljs, name, text);
      code.textContent = tree ? '' : text;
      if (tree) paint(code, tree);
      paintedAt = performance.now();
      drawn = text;
    };
    function update(b) {
      const changed = b.s !== text || b.lang !== name, now = performance.now();
      text = b.s;
      name = b.lang;
      lang.textContent = name || 'code';
      wrap.hidden = !text.split('\n').some((l) => l.length > 38);
      el.classList.toggle('open', !!(b.live && b.open));
      if (name && name !== tried && !ready(name)) { tried = name; loadLanguage(name).then((ok) => { if (ok) colourNow(); }, () => { tried = ''; }); }
      if (!(b.live && b.open) || now - paintedAt > COLOUR_MS || !text.startsWith(drawn)) { if (changed || drawn !== text || !b.live) colourNow(); } else if (text !== drawn) { code.append(text.slice(drawn.length)); drawn = text; }
      fold();
    }
    el.style.setProperty('--lines', FOLDED);
    update(block);
    return { el, update };
  }

  // ---------------- everything else ----------------
  // New words fade in. A block is drawn again for every few letters, so each piece remembers when it came and goes on from there.
  class Ink {
    constructor() { this.known = 0; this.marks = []; }
    start() { this.pos = 0; this.now = performance.now(); this.marks = this.marks.filter((m) => this.now - m.at < FADE_MS); }
    put(parent, s) {
      const from = this.pos, to = (this.pos += s.length);
      let at = from;
      const upTo = (end, came) => {
        if (end <= at) return;
        const piece = s.slice(at - from, end - from);
        if (came === null) parent.append(piece);
        else { const el = make('span', 'in', piece); el.style.animationDelay = `${Math.round(came - this.now)}ms`; parent.append(el); }
        at = end;
      };
      upTo(Math.min(to, this.marks.length ? this.marks[0].from : this.known), null);
      for (const m of this.marks) upTo(Math.min(to, m.to), m.at);
      upTo(to, this.now);
    }
    end() { if (this.pos > this.known) { this.marks.push({ from: this.known, to: this.pos, at: this.now }); this.known = this.pos; } }
  }
  const put = (parent, s, ink) => { if (ink) ink.put(parent, s); else parent.append(s); };

  function inline(parent, nodes, ink) {
    for (const n of nodes) {
      if (n.t === 'text') put(parent, n.s, ink);
      else if (n.t === 'br') parent.append(make('br'));
      else if (n.t === 'cue') parent.append(make('i', 'cue', n.s));
      else if (n.t === 'code') { const c = make('code'); c.spellcheck = false; put(c, n.s, ink); parent.append(c); } else if (n.t === 'a') {
        const a = make('a');
        a.href = n.href;                                       // only ever http(s): words.js, webAddress
        a.target = '_blank';
        a.rel = 'noopener noreferrer';
        inline(a, n.c, ink);
        if (!n.bare && !W.textOf(n.c).toLowerCase().includes(n.host)) a.append(make('span', 'host', n.host));
        parent.append(a);
      } else { const el = make({ b: 'strong', i: 'em', s: 'del' }[n.t]); inline(el, n.c, ink); parent.append(el); }
    }
  }
  function blockEl(b, ink) {
    switch (b.t) {
      case 'h': { const el = make('p', `head${b.n < 3 ? ' big' : ''}`); el.setAttribute('role', 'heading'); el.setAttribute('aria-level', String(b.n + 1)); inline(el, b.c, ink); return el; }
      case 'hr': return make('hr');
      case 'code': return codeBlock(b).el;
      case 'quote': { const el = make('blockquote'); el.append(...b.c.map((c) => blockEl(c, ink))); return el; }
      case 'ul': case 'ol': {
        const el = make(b.t);
        if (b.t === 'ol' && b.start !== 1) el.start = b.start;
        for (const it of b.items) {
          const li = make('li');
          if (it.task !== null) {
            const box = make('span', 'box' + (it.task ? ' ticked' : ''));
            box.setAttribute('role', 'img');
            box.setAttribute('aria-label', it.task ? 'Done:' : 'To do:');
            li.className = 'task';
            li.append(box);
          }
          li.append(...it.c.map((c) => blockEl(c, ink)));
          el.append(li);
        }
        return el;
      }
      case 'table': {
        const box = make('div', 'table'), table = make('table'), head = make('thead'), body = make('tbody');
        const row = (cells, tag) => { const tr = make('tr'); cells.forEach((c, k) => { const td = make(tag); if (b.align[k]) td.style.textAlign = b.align[k]; inline(td, c, ink); tr.append(td); }); return tr; };
        head.append(row(b.head, 'th'));
        body.append(...b.rows.map((r) => row(r, 'td')));
        table.append(head, body);
        box.tabIndex = 0;                                      // it scrolls sideways by itself
        box.append(table);
        return box;
      }
      default: { const el = make('p'); inline(el, b.c, ink); return el; }
    }
  }
  // The glowing dot sits where her next word will come.
  function tipPlace(el) {
    if (el.classList.contains('code')) return el.querySelector('.code-top');
    if (el.classList.contains('table')) return [...el.querySelectorAll('th, td')].pop() || el;
    if (el.tagName === 'HR') return null;
    const last = el.lastElementChild;
    return last && /^(UL|OL|LI|BLOCKQUOTE)$/.test(el.tagName) && !last.classList.contains('box') ? tipPlace(last) : el;
  }

  // One answer. set() while it arrives (drawn at most once per frame), done() when it is all there, or `cut` when it stopped half-way: then what
  // is still open (a **bold word, a code block) keeps looking the way it did.
  class Answer {
    constructor(el, drawn = () => {}) { this.el = el; this.drawn = drawn; this.reader = new W.Reader(); this.slots = []; this.text = ''; this.frame = 0; this.tip = null; }
    set(text) {
      this.text = text;
      if (this.frame) return;
      const later = () => { this.frame = 0; this.draw(true); };
      this.frame = document.hidden ? setTimeout(later, 200) : requestAnimationFrame(later);
      this.hidden = document.hidden;
    }
    done(text = this.text, cut = false) {
      if (this.frame) { if (this.hidden) clearTimeout(this.frame); else cancelAnimationFrame(this.frame); this.frame = 0; }
      this.text = text;
      this.draw(false, cut);
    }
    draw(live, cut = false) {
      if (this.tip) { this.tip.remove(); this.tip = null; }
      const blocks = this.reader.read(this.text, live || cut);
      if (cut) blocks.forEach((b) => { b.live = false; });
      blocks.forEach((b, k) => {
        const old = this.slots[k];
        if (old && old.raw === b.raw && old.live === b.live && old.t === b.t) return;
        if (old && old.code && b.t === 'code') { old.code.update(b); Object.assign(old, { raw: b.raw, live: b.live }); return; }
        const ink = this.fade ? (old && old.ink) || new Ink() : null;
        const slot = { raw: b.raw, live: b.live, t: b.t, ink, code: null };
        if (b.t === 'code') { slot.code = codeBlock(b); slot.el = slot.code.el; } else {
          if (ink) ink.start();
          slot.el = blockEl(b, ink);
          if (ink) ink.end();
        }
        if (old) old.el.replaceWith(slot.el); else if (k) this.slots[k - 1].el.after(slot.el); else this.el.prepend(slot.el);
        this.slots[k] = slot;
      });
      this.slots.splice(blocks.length).forEach((s) => s.el.remove());
      if (live && this.slots.length) {
        this.tip = make('i', 'tip');
        this.tip.setAttribute('aria-hidden', 'true');
        const last = this.slots[this.slots.length - 1].el;
        (tipPlace(last) || this.el).append(this.tip);
      }
      this.drawn();
    }
  }
  function show(el, text, cut) { new Answer(el).done(text, cut); }
  function live(el, drawn) { const a = new Answer(el, drawn); a.fade = true; return a; }

  // The sites behind an answer. Names only: fetching their icons would tell each of them about them.
  function sources(items) {
    const el = make('div', 'sources');
    for (const s of items || []) {
      if (!/^https?:\/\//i.test(s.url)) continue;
      const a = make('a', '', s.host);
      a.href = s.url;
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
      el.append(a);
    }
    return el;
  }

  return { sources, show, live, make, iconButton, copyButton, codeBlock, blockEl };
})();
