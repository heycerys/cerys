// Her words: Markdown in, a small tree out. Nothing here touches the page, makes HTML or loads anything, so Node can test it.
// THE SAME FILE is in Cerys's repo (web/words.js, the phone) and in Cerys Desktop's (apps/cockpit/ui/src/lib/words.js): change both together
// (scripts/test_words.mjs and Cerys Desktop's ui/tests/words.mjs compare them). A plain script, because the phone has no build step.
//
// Blocks:  {t:'p',c} {t:'h',n,c} {t:'ul'|'ol',start,items:[{task,c}]} {t:'quote',c} {t:'table',align,head,rows} {t:'hr'}
//          {t:'code',lang,s,open}; at the top level also `raw` (its source) and `live` (still being written).
// Inline:  {t:'text',s} {t:'b'|'i'|'s',c} {t:'code',s} {t:'a',href,host,c} {t:'cue',s} {t:'br'}
//
// live: the text is still arriving. Something half-written looks finished at once (an open ** is bold), and a mark that can't be told
// yet ("-", "``", "[chuck") waits, so no symbols flash by.
(function (root) {
  'use strict';

  const MAX_DEPTH = 6;          // lists in quotes in lists...: deeper than this is plain text
  const MAX_INLINE = 20000;     // a "paragraph" longer than this isn't one

  // ---------------- her cues ----------------
  // [chuckle] or [sarcastic] in a spoken reply (server/expressive.py has the voice's side). Sounds and gestures show as a small italic cue,
  // tones and pauses don't show. Any other word in brackets is hers, and stays: arr[i], [name], [1].
  const SOUNDS = {
    laugh: 'laughs', laughs: 'laughs', laughing: 'laughs', laughter: 'laughs', haha: 'laughs',
    chuckle: 'chuckles', chuckles: 'chuckles', chuckling: 'chuckles', giggle: 'chuckles', giggles: 'chuckles',
    sigh: 'sighs', sighs: 'sighs', sighing: 'sighs', gasp: 'gasps', gasps: 'gasps', gasping: 'gasps',
    groan: 'groans', groans: 'groans', groaning: 'groans', sniff: 'sniffs', sniffs: 'sniffs', sniffles: 'sniffs',
    'clear throat': 'clears throat', 'clears throat': 'clears throat', cough: 'coughs', coughs: 'coughs',
    smile: 'smiles', smiles: 'smiles', grin: 'grins', grins: 'grins', smirk: 'smirks', smirks: 'smirks', wink: 'winks', winks: 'winks',
    shrug: 'shrugs', shrugs: 'shrugs', nod: 'nods', nods: 'nods', snort: 'snorts', snorts: 'snorts', yawn: 'yawns', yawns: 'yawns',
    'rolls eyes': 'rolls eyes', 'eye roll': 'rolls eyes',
  };
  const TONES = ['happy', 'excited', 'cheerful', 'delighted', 'surprised', 'surprise', 'shocked', 'sarcastic', 'sarcastically', 'dry',
    'whispering', 'whisper', 'whispers', 'softly', 'dramatic', 'angry', 'fear', 'scared', 'afraid', 'crying', 'sad', 'pause', 'pauses', 'beat'];
  const CUES = new Map([...Object.entries(SOUNDS), ...TONES.map((w) => [w, ''])]);
  const CUE = /\[([A-Za-z][A-Za-z ]{0,22})\]/y;
  const cueWord = (s) => s.toLowerCase().split(/\s+/).filter(Boolean).join(' ');
  const isWord = (ch) => !!ch && /[\p{L}\p{N}_]/u.test(ch);
  // The cue at s[i], as {s, end}; null when it isn't one ("arr[beat]", "[dry](https://...)").
  function cueAt(s, i) {
    CUE.lastIndex = i;
    const m = CUE.exec(s);
    if (!m || s[i + m[0].length] === '(' || isWord(s[i - 1]) || s[i - 1] === ']' || s[i - 1] === ')') return null;
    const shown = CUES.get(cueWord(m[1]));
    return shown === undefined ? null : { s: shown, end: i + m[0].length };
  }
  const maybeCue = (typed) => [...CUES.keys()].some((w) => w.startsWith(cueWord(typed)));

  // ---------------- lines ----------------
  const norm = (text) => String(text ?? '').replace(/\r\n?/g, '\n');
  const indentOf = (line) => { let n = 0; for (const ch of line) { if (ch === ' ') n++; else if (ch === '\t') n += 4 - (n % 4); else break; } return n; };
  function dedent(line, by) {
    let n = 0, i = 0;
    while (i < line.length && n < by) { if (line[i] === ' ') n++; else if (line[i] === '\t') n += 4 - (n % 4); else break; i++; }
    return ' '.repeat(Math.max(0, n - by)) + line.slice(i);
  }
  function fenceAt(line) {
    const m = /^(\s*)(`{3,})([^`]*)$/.exec(line) || /^(\s*)(~{3,})(.*)$/.exec(line);
    return m && { indent: indentOf(m[1]), mark: m[2], info: m[3].trim() };
  }
  const closesFence = (line, f) => { const t = line.trim(); return t.length >= f.mark.length && t === f.mark[0].repeat(t.length); };
  function langOf(info) {
    const word = info.replace(/^\{?\.?/, '').split(/[\s,{}:]/)[0].toLowerCase();
    return /^[\w+#./-]{1,24}$/.test(word) ? word : '';
  }
  const HR = /^\s*([-*_])(?:\s*\1){2,}\s*$/;
  const HEADING = /^\s*(#{1,6})\s+(.*?)(?:\s+#+)?\s*$/;
  // A last line that can still turn out to be a list, a heading, a quote, a rule or a fence.
  const HALF = /^\s*(?:#{1,6}|>[\s>]*|[-+]|[-*_](?:\s*[-*_])*|`{1,2}|~{1,2}|\d{1,3}[.)]?)\s*$/;
  function markerAt(line) {
    const m = /^(\s*)([-*+]|(\d{1,3})[.)])(?:(\s+)(.*)|)$/.exec(line);
    if (!m || HR.test(line) || (m[3] !== undefined && !m[5])) return null;
    const indent = indentOf(m[1]);
    return { indent, ordered: m[3] !== undefined, num: +m[3], rest: m[5] || '', content: indent + m[2].length + Math.min((m[4] || ' ').length, 4) };
  }
  function cells(line) {
    let s = line.trim();
    if (s.startsWith('|')) s = s.slice(1);
    const out = [''];
    for (let i = 0; i < s.length; i++) {
      if (s[i] === '\\' && s[i + 1] === '|') { out[out.length - 1] += '|'; i++; continue; }
      if (s[i] === '`') {
        const n = /^`+/.exec(s.slice(i))[0].length, e = ticks(s, i + n, n);
        if (e >= 0) { out[out.length - 1] += s.slice(i, e + n); i = e + n - 1; continue; }
      }
      if (s[i] === '|') out.push(''); else out[out.length - 1] += s[i];
    }
    if (out.length > 1 && !out[out.length - 1].trim()) out.pop();
    return out.map((c) => c.trim());
  }
  const isRule = (line) => line !== undefined && line.includes('-') && line.includes('|') && cells(line).every((c) => /^:?-+:?$/.test(c));

  // ---------------- blocks ----------------
  // nl: the last line is whole (its newline has arrived); only matters while live.
  function blocks(lines, live, nl, depth) {
    const out = [], n = lines.length;
    const lastLine = (i) => live && !nl && i === n - 1;
    const half = (i) => lastLine(i) && HALF.test(lines[i]);
    const tableAt = (i) => {
      if (!lines[i].includes('|')) return false;
      if (isRule(lines[i + 1])) return true;
      if (!live || !lines[i].trim().startsWith('|')) return false;
      return i === n - 1 || (lastLine(i + 1) && /^[\s|:-]*$/.test(lines[i + 1]));
    };
    const starts = (i) => {
      const line = lines[i], m = markerAt(line);
      return !!fenceAt(line) || HEADING.test(line) || /^\s*>/.test(line) || HR.test(line) || (m && (!m.ordered || m.num === 1)) || tableAt(i);
    };
    let i = 0;
    while (i < n) {
      if (!lines[i].trim()) { i++; continue; }
      if (half(i)) { i++; continue; }
      const start = i, line = lines[i];
      const add = (b) => { b.at = start; b.live = live && i >= n; out.push(b); };
      const fence = fenceAt(line);
      if (fence) {
        const body = [], lang = lastLine(i) ? '' : langOf(fence.info), nests = lang === 'markdown' || lang === 'md';
        let closed = false, inner = 0;
        for (i++; i < n; i++) {
          const f = nests && fenceAt(lines[i]);
          if (f && f.info) inner++;
          else if (closesFence(lines[i], fence)) { if (inner) inner--; else { closed = true; i++; break; } }
          body.push(dedent(lines[i], fence.indent));
        }
        if (!closed && live && !nl && body.length && /^\s*(?:`{1,2}|~{1,2})$/.test(body[body.length - 1])) body.pop();   // the closing fence, half typed
        while (!closed && body.length && !body[body.length - 1].trim()) body.pop();
        add({ t: 'code', lang, s: body.join('\n'), open: !closed });
        continue;
      }
      const head = HEADING.exec(line);
      if (head) { i++; const c = inline(head[2], live && i >= n && !nl, depth); if (c.length) add({ t: 'h', n: Math.min(head[1].length, 4), c }); continue; }
      if (HR.test(line)) { i++; add({ t: 'hr' }); continue; }
      if (depth < MAX_DEPTH && /^\s*>/.test(line)) {
        const inside = [];
        for (; i < n && /^\s*>/.test(lines[i]); i++) inside.push(lines[i].replace(/^\s*> ?/, ''));
        const c = blocks(inside, live && i >= n, nl, depth + 1);
        if (c.length) add({ t: 'quote', c });
        continue;
      }
      if (tableAt(i)) {
        const headCells = cells(line), rule = i + 1 < n ? cells(lines[i + 1]) : [];
        i += 2;
        const rows = [];
        for (; i < n && lines[i].trim() && lines[i].includes('|'); i++) if (!lastLine(i) || cells(lines[i]).some(Boolean)) rows.push([cells(lines[i]), i]);
        const cell = (s, k, of, ln) => inline(s, lastLine(ln) && k === of.length - 1, depth, true);
        add({ t: 'table', align: headCells.map((_, k) => { const r = rule[k] || ''; return r.endsWith(':') ? (r.startsWith(':') && r.length > 1 ? 'center' : 'right') : ''; }),
          head: headCells.map((s, k) => cell(s, k, headCells, start)), rows: rows.map(([r, ln]) => r.map((s, k) => cell(s, k, r, ln))) });
        i = Math.min(i, n);
        continue;
      }
      const first = depth < MAX_DEPTH && markerAt(line);
      if (first) {
        const list = { t: first.ordered ? 'ol' : 'ul', start: first.ordered ? first.num : undefined, items: [] };
        while (i < n) {
          const m = markerAt(lines[i]);
          if (!m || m.ordered !== first.ordered || m.indent > first.indent + 1 || half(i)) break;
          const body = [m.rest];
          let f = fenceAt(m.rest), cut = 0;
          for (i++; i < n; i++) {
            const L = lines[i];
            if (f) { body.push(dedent(L, cut || m.content)); if (closesFence(L, f)) f = null; continue; }
            if (!L.trim()) {
              let j = i;
              while (j < n && !lines[j].trim()) j++;
              if (j < n && indentOf(lines[j]) >= m.indent + 2) { while (i < j) { body.push(''); i++; } i = j - 1; continue; }
              break;
            }
            const ind = indentOf(L);
            if (ind >= m.indent + 2) { cut = cut || Math.min(ind, m.content); const s = dedent(L, cut); body.push(s); f = fenceAt(s); continue; }
            if (half(i) || markerAt(L) || starts(i)) break;
            body.push(L.trim());                              // a line that just goes on under the item
          }
          const open = live && i >= n;
          const task = /^\[([ xX])\](?:\s+(.*)|)$/.exec(body[0]);
          if (task) body[0] = task[2] || '';
          else if (open && !nl && body.length === 1 && /^\[[ xX]?$/.test(body[0])) body[0] = '';
          list.items.push({ task: task ? task[1] !== ' ' : null, c: blocks(body, open, nl, depth + 1) });
          let j = i;
          while (j < n && !lines[j].trim()) j++;
          const next = j < n && j > i && !half(j) ? markerAt(lines[j]) : null;
          if (next && next.ordered === first.ordered && next.indent <= first.indent + 1) i = j;       // a gap between two items
        }
        add(list);
        continue;
      }
      const para = [line.trim()];
      for (i++; i < n && lines[i].trim(); i++) {
        if (half(i)) { i++; break; }
        if (starts(i)) break;
        para.push(lines[i].trim());
      }
      const c = inline(para.join('\n'), live && i >= n, depth);
      if (c.length) add({ t: 'p', c });
    }
    return out;
  }

  function parse(text, live = false) {
    const lines = norm(text).split('\n');
    let nl = false;
    if (live && lines.length > 1 && !lines[lines.length - 1]) { lines.pop(); nl = true; }
    const out = blocks(lines, live, nl, 0);
    for (let k = 0; k < out.length; k++) out[k].raw = lines.slice(out[k].at, k + 1 < out.length ? out[k + 1].at : lines.length).join('\n');
    return out;
  }

  // For an answer that is still arriving: reads only from the last two blocks on (everything before them is finished) and gives the whole list.
  class Reader {
    constructor() { this.text = ''; this.blocks = []; }
    read(text, live = true) {
      text = norm(text);
      const keep = Math.max(0, this.blocks.length - 2);
      if (keep && text.startsWith(this.text)) {
        const done = this.blocks.slice(0, keep), from = this.blocks[keep].from;
        this.blocks = done.concat(place(parse(text.slice(from), live), text, from));
      } else this.blocks = place(parse(text, live), text, 0);
      this.text = text;
      return this.blocks;
    }
  }
  // Each block's place in the whole text, in characters.
  function place(list, text, from) {
    let line = 0, pos = from;
    for (const b of list) {
      while (line < b.at) { pos = text.indexOf('\n', pos) + 1; line++; }
      b.from = pos;
    }
    return list;
  }

  // ---------------- inside a line ----------------
  function ticks(s, from, n) {                                   // where a run of exactly n backticks starts, or -1
    for (let i = s.indexOf('`', from); i >= 0; i = s.indexOf('`', i)) {
      let e = i;
      while (s[e] === '`') e++;
      if (e - i === n) return i;
      i = e;
    }
    return -1;
  }
  function bracketEnd(s, i) {
    let deep = 0;
    for (let j = i; j < s.length && j < i + 500; j++) {
      if (s[j] === '\\') j++;
      else if (s[j] === '[') deep++;
      else if (s[j] === ']' && !--deep) return j;
    }
    return -1;
  }
  function linkTarget(s, i) {                                    // s[i] is "(": {href, end} or null
    const m = /^\(\s*(?:<([^<>\n]*)>|((?:[^\s()\\]|\\.|\((?:[^\s()\\]|\\.)*\))*))(?:\s+(?:"[^"]*"|'[^']*'))?\s*\)/.exec(s.slice(i, i + 2500));
    return m && { href: m[1] ?? m[2], end: i + m[0].length };
  }
  function webAddress(href) {                                    // only http(s), and the site it really goes to
    if (!/^https?:\/\//i.test(href)) return null;
    try { const u = new URL(href); return u.host && !u.username && !u.password ? { href: u.href, host: u.host.replace(/^www\./, '') } : null; } catch { return null; }
  }
  function closing(s, from, ch, k, codes) {                      // where the closing run for an opened ** starts, or -1
    for (let j = from; j < s.length;) {
      if (s[j] === '\\') { j += 2; continue; }
      if (s[j] === '`') {
        let e = j;
        while (s[e] === '`') e++;
        const n = e - j, end = codes[n] === -1 ? -1 : ticks(s, e, n);
        if (end < 0) codes[n] = -1;
        j = end < 0 ? e : end + n;
        continue;
      }
      if (s[j] !== ch) { j++; continue; }
      let r = 1;
      while (s[j + r] === ch) r++;
      const before = s[j - 1], after = s[j + r];
      const can = j > from && !/\s/.test(before) && !(ch === '_' && isWord(after)) && !(k === 1 && r === 1 && isWord(before) && isWord(after));
      if (can && (r === k || (r === 3 && k < 3))) return j + r - k;
      j += r;
    }
    return -1;
  }

  function inline(s, live, depth, cell = false) {
    const out = [];
    let buf = '';
    const flush = () => { if (buf) { out.push({ t: 'text', s: buf }); buf = ''; } };
    const push = (node) => { flush(); out.push(node); };
    const atGap = () => (buf ? /\s$/.test(buf) : !out.length || out[out.length - 1].t === 'br');
    if (s.length > MAX_INLINE || depth > MAX_DEPTH + 4) return s.trim() ? [{ t: 'text', s }] : [];
    const none = {}, codes = {};                                 // marks already known to have no partner further on
    let i = 0;
    while (i < s.length) {
      const ch = s[i];
      if (ch === '\\') {
        if (i === s.length - 1 && live) break;
        if (/[!-/:-@[-`{-~]/.test(s[i + 1] || '')) { buf += s[i + 1]; i += 2; continue; }
        if (s[i + 1] === '\n') { i++; continue; }
        buf += ch; i++; continue;
      }
      if (ch === '\n') { buf = buf.replace(/[ \t]+$/, ''); push({ t: 'br' }); i++; while (s[i] === ' ' || s[i] === '\t') i++; continue; }
      if (ch === '`') {
        let n = 1;
        while (s[i + n] === '`') n++;
        if (live && i + n === s.length) break;
        const e = codes[n] === -1 ? -1 : ticks(s, i + n, n);
        const show = (code) => push({ t: 'code', s: /^ .*[^ ].* $/s.test(code) ? code.slice(1, -1) : code });
        if (e >= 0) { show(s.slice(i + n, e).replace(/\n/g, ' ')); i = e + n; continue; }
        codes[n] = -1;
        if (live && !s.includes('\n', i)) { const code = s.slice(i + n).replace(/`+$/, '').trimStart(); if (code) push({ t: 'code', s: code }); i = s.length; break; }
        buf += s.slice(i, i + n); i += n; continue;
      }
      if (ch === '[' || (ch === '!' && s[i + 1] === '[')) {
        const open = ch === '!' ? i + 1 : i, end = bracketEnd(s, open);
        if (end > 0) {
          const label = s.slice(open + 1, end);
          if (s[end + 1] === '(') {
            const to = linkTarget(s, end + 1);
            if (to || (live && !/[\n)]/.test(s.slice(end + 1)))) {
              const c = inline(label || (ch === '!' ? 'picture' : ''), false, depth + 1), web = to && webAddress(to.href);
              if (web) push({ t: 'a', href: web.href, host: web.host, c }); else { flush(); out.push(...c); }
              if (to && !web && to.href && ch !== '!') buf += ` (${to.href})`;       // not a web address: said, not linked
              i = to ? to.end : s.length;
              continue;
            }
          }
          const cue = cueAt(s, open);
          if (cue && ch === '[') {
            const gap = atGap();
            if (cue.s) push({ t: 'cue', s: cue.s });
            i = cue.end;
            if (!cue.s && gap) while (s[i] === ' ' || s[i] === '\t') i++;
            continue;
          }
          if (live && end === s.length - 1 && !isWord(s[i - 1]) && !/^[\d\s.,-]*$/.test(label)) { flush(); out.push(...inline(label, false, depth + 1)); break; }
        } else if (live && !isWord(s[i - 1]) && !/^(?:\s*\d|.*\n)/s.test(s.slice(open + 1)) && s.length - open < 200) {
          const typed = s.slice(open + 1);
          if (!(/^[A-Za-z ]{0,23}$/.test(typed) && maybeCue(typed))) { flush(); out.push(...inline(typed, true, depth + 1)); }
          break;
        }
        buf += ch; i++; continue;
      }
      if (ch === '<') {
        const m = /^<(https?:\/\/[^\s<>]+)>/i.exec(s.slice(i, i + 2100)), web = m && webAddress(m[1]);
        if (web) { push({ t: 'a', ...web, bare: true, c: [{ t: 'text', s: m[1] }] }); i += m[0].length; continue; }
        const br = cell && /^<br\s*\/?>/i.exec(s.slice(i, i + 8));
        if (br) { push({ t: 'br' }); i += br[0].length; continue; }
        buf += ch; i++; continue;
      }
      if ((ch === 'h' || ch === 'H') && !isWord(s[i - 1])) {
        const m = /^https?:\/\/[^\s<>"`|]+/i.exec(s.slice(i, i + 2100));
        if (m) {
          let url = m[0].replace(/[.,;:!?'*_~\]}]+$/, '');
          while (url.endsWith(')') && url.split(')').length > url.split('(').length) url = url.slice(0, -1).replace(/[.,;:!?'*_~]+$/, '');
          const web = webAddress(url);
          if (web) { push({ t: 'a', ...web, bare: true, c: [{ t: 'text', s: url }] }); i += url.length; continue; }
        }
        buf += ch; i++; continue;
      }
      if (ch === '*' || ch === '_' || ch === '~') {
        let n = 1;
        while (s[i + n] === ch) n++;
        if (live && i + n === s.length) break;
        const before = s[i - 1], after = s[i + n];
        const can = after && !/\s/.test(after) && n <= 3 && (ch === '~' ? n === 2 : true) && !(ch === '_' && isWord(before)) && !(ch === '*' && n === 1 && isWord(before) && isWord(after));
        let done = false;
        for (const k of can ? (n === 3 ? [3, 2] : [n]) : []) {
          const key = ch + k, e = none[key] ? -1 : closing(s, i + k, ch, k, { ...codes });
          if (e < 0) none[key] = true;
          const wrap = (c) => (k === 3 ? { t: 'b', c: [{ t: 'i', c }] } : { t: ch === '~' ? 's' : k === 2 ? 'b' : 'i', c });
          if (e >= 0) { push(wrap(inline(s.slice(i + k, e), false, depth + 1, cell))); i = e + k; done = true; break; }
          if (live && k === n && (k > 1 || !s.includes('\n', i))) {                                    // still open: it looks finished already
            let rest = s.slice(i + k);
            const tail = new RegExp(`\\${ch}+$`).exec(rest);
            if (tail) rest = rest.slice(0, tail.index);
            const c = inline(rest, true, depth + 1, cell);
            if (c.length) push(wrap(c));
            i = s.length; done = true; break;
          }
        }
        if (done) continue;
        buf += s.slice(i, i + n); i += n; continue;
      }
      buf += ch; i++;
    }
    flush();
    const last = out[out.length - 1];
    if (last && last.t === 'text' && !live) { last.s = last.s.trimEnd(); if (!last.s) out.pop(); }
    while (out.length && out[out.length - 1].t === 'br') out.pop();
    return out;
  }

  // ---------------- the words alone ----------------
  // What is on the screen, as text (tests, and what a screen reader would say).
  function textOf(node) {
    if (Array.isArray(node)) return node.map(textOf).join('');
    switch (node.t) {
      case 'text': case 'code': return node.s;
      case 'cue': return `*${node.s}*`;
      case 'br': return '\n';
      case 'ul': case 'ol': return node.items.map((it) => it.c.map(textOf).join('\n')).join('\n');
      case 'table': return [node.head, ...node.rows].map((r) => r.map(textOf).join('\t')).join('\n');
      case 'quote': return node.c.map(textOf).join('\n');
      case 'hr': return '';
      default: return textOf(node.c);
    }
  }
  const wordsOf = (list) => list.map(textOf).filter(Boolean).join('\n');

  // Ordinary words and code, apart: calls words(text) for the first and gives code back untouched.
  function outsideCode(text, words, fenced = (block) => block) {
    const lines = norm(text).split('\n'), out = [];
    let plain = [];
    const put = () => { if (plain.length) out.push(plain.join('\n').split(/(\n\s*\n)/).map((part) => spans(part, words)).join('')); plain = []; };
    for (let i = 0; i < lines.length; i++) {
      const f = fenceAt(lines[i].replace(/^\s*(?:>\s?|[-*+]\s+|\d{1,3}[.)]\s+)+/, (m) => ' '.repeat(m.length)));
      if (!f) { plain.push(lines[i]); continue; }
      put();
      const block = [lines[i]];
      for (i++; i < lines.length; i++) { block.push(lines[i]); if (closesFence(lines[i].replace(/^\s*(?:>\s?)+/, ''), f)) break; }
      out.push(fenced(block.join('\n')));
    }
    put();
    return out.join('\n');
  }
  function spans(s, words) {
    let out = '', from = 0;
    for (let i = s.indexOf('`'); i >= 0; i = s.indexOf('`', i)) {
      let n = 1;
      while (s[i + n] === '`') n++;
      const e = ticks(s, i + n, n);
      if (e < 0) { i += n; continue; }
      out += words(s.slice(from, i)) + s.slice(i, e + n);
      i = from = e + n;
    }
    return out + words(s.slice(from));
  }
  // Her text exactly as she wrote it, without the cues in the ordinary words. This is what Copy takes.
  function withoutCues(text) {
    return outsideCode(text, (s) => {
      let out = '';
      for (let i = 0; i < s.length;) {
        const cue = s[i] === '[' && cueAt(s, i);
        if (!cue) { out += s[i++]; continue; }
        i = cue.end;
        if (!out || /\s$/.test(out)) while (s[i] === ' ' || s[i] === '\t') i++;
      }
      return out;
    }).replace(/^(?:[ \t]*\n)+/, '').trimEnd();
  }

  // ---------------- read aloud ----------------
  // Her answer on its way to her voice: what is only good to look at (code blocks, tables) is left out, and she says once that it is in the
  // chat. Links become their words, list marks go. push() gives what can be said now, flush() the rest. Cues stay: her voice does them.
  class Speech {
    constructor() { this.line = ''; this.sent = 0; this.fence = null; this.said = false; }
    push(text) {
      let out = '';
      this.line += norm(text);
      for (let e = this.line.indexOf('\n'); e >= 0; e = this.line.indexOf('\n')) {
        out += this.whole(this.line.slice(0, e));
        this.line = this.line.slice(e + 1);
        this.sent = 0;
      }
      return out + this.part();
    }
    flush() { const out = this.line ? this.whole(this.line) : ''; this.line = ''; this.sent = 0; return out; }
    skip(what) { if (this.said) return ''; this.said = true; return `The ${what} is in the chat.\n`; }
    whole(line) {
      if (this.fence) { if (closesFence(line, this.fence)) this.fence = null; return ''; }
      if (!this.sent) {
        const f = fenceAt(line);
        if (f) { this.fence = f; return this.skip('code'); }
        if (/^\s*\|/.test(line) || isRule(line)) return this.skip('table');
        if (HR.test(line)) return '';
      }
      return speakable(this.body(line).slice(this.sent)) + '\n';
    }
    body(line) { return line.replace(/^\s*(?:(?:>|[-*+]|\d{1,3}[.)]|#{1,6})\s+)+(?:\[[ xX]\]\s+)?/, ''); }
    part() {                                                     // as much of an unfinished line as is certain
      if (this.fence || (!this.sent && /^\s*(?:$|[`~]{1,2}$|[`~]{3}|\||(?:(?:>|[-*+]|\d{1,3}[.)]?|#{1,6})\s*)+(?:\[[ xX]?\]?\s*)?$|[-*_]{2,}\s*$)/.test(this.line))) return '';
      const body = this.body(this.line);
      let end = body.length;
      for (let i = this.sent; i < body.length;) {                // wait for the end of a link, a cue or a bit of code
        if (body[i] === '`') { const e = body.indexOf('`', i + 1); if (e < 0) { end = i; break; } i = e + 1; } else if (body[i] === '[') {
          const e = bracketEnd(body, i);
          if (e < 0 || e === body.length - 1) { end = i; break; }
          if (body[e + 1] === '(') { const to = linkTarget(body, e + 1); if (!to) { end = i; break; } i = to.end; } else i = e + 1;
        } else if (body[i] === '!' && i === body.length - 1) { end = i; break; } else i++;
      }
      if (body.length - end > 300) end = body.length;
      const out = speakable(body.slice(this.sent, end));
      this.sent = Math.max(this.sent, end);
      return out;
    }
  }
  function speakable(s) {
    let out = '';
    for (let i = 0; i < s.length;) {
      if (s[i] === '`') { const e = s.indexOf('`', i + 1); if (e > 0) { out += s.slice(i + 1, e).replace(/[[\](){}<>]+/g, ' '); i = e + 1; continue; } }
      if (s[i] === '[' || (s[i] === '!' && s[i + 1] === '[')) {
        const open = s[i] === '!' ? i + 1 : i, e = bracketEnd(s, open), to = e > 0 && s[e + 1] === '(' ? linkTarget(s, e + 1) : null;
        if (to) { out += s.slice(open + 1, e); i = to.end; continue; }
      }
      out += s[i++];
    }
    return out;
  }
  // The whole text at once, for the browser's own voice: no cues, no marks.
  function spoken(text) {
    const sp = new Speech();
    return withoutCues(sp.push(text) + sp.flush()).replace(/\*{1,3}|~~|(^|[^\p{L}\p{N}])_+|_+(?![\p{L}\p{N}_])/gu, '$1').trim();
  }

  // ---------------- colours ----------------
  // highlight.js does the reading, with its own grammars and its own scope names (hljs-keyword, hljs-string...), which the style sheets colour. It
  // gives its answer as HTML, and nothing here is ever used as HTML: only its spans and its five escapes are read, into a tree of strings and
  // [classes, [...]]. If anything else is in there, or the pieces don't add up to exactly the code that went in, there are no colours (null).
  const ESCAPES = { '&amp;': '&', '&lt;': '<', '&gt;': '>', '&quot;': '"', '&#x27;': "'" };
  function colours(html, code) {
    const top = [], stack = [top];
    let all = '';
    const add = (s) => { const to = stack[stack.length - 1]; all += s; if (typeof to[to.length - 1] === 'string') to[to.length - 1] += s; else to.push(s); };
    const piece = /<span class="((?:hljs|language)-[\w-]+(?: [\w-]+)*)">|(<\/span>)|(&(?:amp|lt|gt|quot|#x27);)|([^<&]+)|([^])/g;
    for (const m of String(html).matchAll(piece)) {
      if (m[1]) {
        const inside = [];
        stack[stack.length - 1].push([m[1], inside]);
        stack.push(inside);
      } else if (m[2]) { if (stack.length < 2) return null; stack.pop(); } else if (m[3]) add(ESCAPES[m[3]]); else if (m[4]) add(m[4]); else return null;
    }
    return stack.length === 1 && all === code ? top : null;
  }
  // Names people write on a code block that highlight.js knows under another one, or that are close enough to a language it has.
  const SAME = {
    fish: 'bash', ksh: 'bash', console: 'shell', terminal: 'shell', jsonl: 'json', ndjson: 'json', json5: 'javascript',
    svelte: 'xml', vue: 'xml', astro: 'xml', xslt: 'xml', xsl: 'xml', containerfile: 'dockerfile',
    tsql: 'sql', 't-sql': 'sql', plsql: 'sql', 'pl/sql': 'sql', mysql: 'sql', sqlite: 'sql', postgresql: 'pgsql', postgres: 'pgsql',
    vb6: 'vbnet', vba: 'vbnet', 'visual-basic': 'vbnet', visualbasic: 'vbnet', xojo: 'vbnet', objectpascal: 'delphi', asm: 'x86asm', assembly: 'x86asm', nasm: 'x86asm',
    systemverilog: 'verilog', wolfram: 'mathematica', octave: 'matlab', commonlisp: 'lisp', 'common-lisp': 'lisp', elisp: 'lisp', 'emacs-lisp': 'lisp', racket: 'scheme',
    cuda: 'cpp', wgsl: 'glsl', env: 'ini', dotenv: 'ini', conf: 'ini', editorconfig: 'ini', gitconfig: 'ini', systemd: 'ini',
  };
  const grammar = (lang) => SAME[lang] || lang;
  const MAX_COLOURED = 50000;
  // hljs: highlight.js, if it is there and has this language. The language is never guessed.
  function colour(hljs, lang, code) {
    if (!hljs || !lang || !code || code.length > MAX_COLOURED) return null;
    try { return hljs.getLanguage(grammar(lang)) ? colours(hljs.highlight(code, { language: grammar(lang), ignoreIllegals: true }).value, code) : null; } catch { return null; }
  }

  // A folded code block: how many of its lines show, when there are more than FOLD_OVER.
  const FOLD_OVER = 25;
  const lineCount = (code) => code.split('\n').length;
  const size = (n) => (n < 1000 ? `${n} B` : n < 1e6 ? `${(n / 1000).toFixed(n < 1e4 ? 1 : 0)} kB` : `${(n / 1e6).toFixed(1)} MB`);

  root.CerysWords = { parse, Reader, textOf, wordsOf, withoutCues, spoken, Speech, colour, colours, grammar, lineCount, size, FOLD_OVER, CUES };
})(typeof globalThis !== 'undefined' ? globalThis : window);
