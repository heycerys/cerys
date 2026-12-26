'use strict';
// Files she makes: a card under her words, a sheet that shows the file, and Save.
// On a phone Save is the share sheet ("Save to Files", AirDrop, Mail...): in an app on the home screen an ordinary download can leave iOS stuck on a
// screen with no way back (WebKit 290847), so there is never a link to the file there. On a computer it is an ordinary download.
// The share sheet only opens right after a tap, so the file is fetched before: when its card comes on screen. It is kept in this page's memory only.
const ChatFiles = (() => {
  const { make } = ChatWords, W = window.CerysWords, $ = (s) => document.querySelector(s);     // api() and isStandalone() come from app.js, later
  const TYPES = { txt: 'text/plain', log: 'text/plain', md: 'text/markdown', csv: 'text/csv', json: 'application/json', pdf: 'application/pdf', png: 'image/png', jpg: 'image/jpeg', jpeg: 'image/jpeg', gif: 'image/gif', webp: 'image/webp',
    ics: 'text/calendar', vcf: 'text/vcard', html: 'text/html', svg: 'image/svg+xml', css: 'text/css', xml: 'text/xml', zip: 'application/zip' };
  const PICTURES = new Set(['png', 'jpg', 'jpeg', 'gif', 'webp']);
  const LANGS = { yml: 'yaml', conf: 'ini', cfg: 'ini', h: 'c', patch: 'diff', bat: 'dos', pyw: 'python', mjs: 'javascript', htm: 'html', log: '', txt: '', ics: '', vcf: '' };
  const SHOW_MAX = 200000;             // more than this isn't drawn, only saved
  const ending = (name) => (/[^.]\.([\w]+)$/.exec(name) || ['', ''])[1].toLowerCase();
  // A finger, and a browser that can share: the share sheet. The home-screen app never downloads, whatever it is.
  const shares = () => isStandalone() || (matchMedia('(pointer: coarse)').matches && !!navigator.share);

  const FILE_ICON = '<svg viewBox="0 0 24 24"><path d="M13.5 3.5H7A1.5 1.5 0 0 0 5.5 5v14A1.5 1.5 0 0 0 7 20.5h10a1.5 1.5 0 0 0 1.5-1.5V8.5z"/><path d="M13.5 3.5v5h5"/></svg>';

  // Saves it, on a tap. Returns what to say about it ('' when they closed the share sheet).
  async function save(name, blob) {
    const end = ending(name);
    if (!shares()) {
      const a = make('a'), url = URL.createObjectURL(blob);
      a.href = url;
      a.download = name;
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 60000);
      return 'Saved';
    }
    // Not every kind of file may be shared everywhere: then it goes as plain text, still under its own name.
    for (const type of [...new Set([TYPES[end] || 'text/plain', 'text/plain'])]) {
      const files = [new File([blob], name, { type })];
      if (!navigator.canShare || !navigator.canShare({ files })) continue;
      try { await navigator.share({ files }); return 'Saved'; } catch (e) {
        if (e.name === 'AbortError') return '';
        if (e.name === 'NotAllowedError') return 'Tap again';
      }
    }
    const text = await asText(blob);
    if (text === null || !navigator.clipboard) return "Can't save here";
    try { await navigator.clipboard.writeText(text); } catch { return "Can't save here"; }
    return 'Copied instead';
  }
  async function asText(blob) {
    const bytes = new Uint8Array(await blob.arrayBuffer());
    if (bytes.subarray(0, 8000).includes(0)) return null;
    try { return new TextDecoder('utf-8', { fatal: true }).decode(bytes); } catch { return null; }
  }
  // A Save button that says how it went, and is itself again a moment later.
  function saveButton(button, name, blob) {
    const label = button.textContent;
    let timer = null;
    button.addEventListener('click', async () => {
      clearTimeout(timer);
      let said;
      try { said = await save(name(), await blob()); } catch { said = 'Not reachable'; }
      button.textContent = said || label;
      timer = setTimeout(() => { button.textContent = label; }, 2200);
    });
  }

  // file: {id, name, kind, size} from the brain (server/attachments.py).
  function card(file) {
    const el = make('div', 'file-card'), open = make('button', 'file-open'), words = make('span', 'file-words'), saver = make('button', 'file-save', 'Save');
    open.type = saver.type = 'button';
    open.innerHTML = FILE_ICON;                                // fixed markup, never her words
    words.append(make('span', 'file-name', file.name), make('span', 'file-kind', file.id ? `${file.kind}, ${W.size(file.size)}` : file.kind));
    open.append(words);
    el.append(open);
    if (!file.id) { el.classList.add('gone'); open.disabled = true; return el; }
    let got = null;
    const blob = () => (got = got || api('/api/attachments/' + encodeURIComponent(file.id)).then((r) => r.blob()).catch((e) => { got = null; throw e; }));
    open.addEventListener('click', () => show(file, blob));
    saver.setAttribute('aria-label', `Save ${file.name}`);
    saveButton(saver, () => file.name, blob);
    el.append(saver);
    if (window.IntersectionObserver) {
      const seen = new IntersectionObserver((entries) => { if (entries.some((e) => e.isIntersecting)) { seen.disconnect(); blob().catch(() => {}); } }, { rootMargin: '200px' });
      seen.observe(el);
    }
    return el;
  }

  // What she looked at (a page she made, the screen): small pictures beside each other under her answer, a tap shows one whole.
  // image: the name of the stored picture, words: what it shows, web: one she found for them (show_image), shown larger.
  function seen(image, words, keepUrl, web = false) {
    const b = make('button', web ? 'shot web' : 'shot'), img = make('img');
    b.type = 'button';
    b.setAttribute('aria-label', web ? `Picture: ${words}` : `She looked at ${words}`);
    img.alt = '';
    let got = null;
    const blob = () => (got = got || api('/api/images/' + encodeURIComponent(image)).then((r) => r.blob()).catch((e) => { got = null; throw e; }));
    blob().then((data) => { const url = URL.createObjectURL(data); keepUrl(url); img.src = url; }, () => { b.classList.add('gone'); b.disabled = true; caption.textContent = 'Not kept any more'; });
    const caption = make('span', 'shot-words', words);
    b.append(img, caption);
    b.addEventListener('click', async () => {
      const size = await blob().then((d) => d.size, () => 0);
      show({ id: '', name: `${words.replace(/[\\/:]+/g, ' ')}.jpg`, kind: web ? 'Picture from the web' : 'What she saw', size }, blob);
    });
    return b;
  }

  // ---------------- the sheet ----------------
  const sheet = $('#fileSheet'), body = $('#fileBody');
  let now = null, picture = '';
  $('#fileClose').addEventListener('click', () => sheet.close());
  sheet.addEventListener('click', (e) => { if (e.target === sheet) sheet.close(); });
  sheet.addEventListener('close', () => { if (sheet.open) return; now = null; body.textContent = ''; if (picture) URL.revokeObjectURL(picture); picture = ''; });
  saveButton($('#fileSave'), () => now.file.name, () => now.blob());
  $('#fileKeep').addEventListener('click', async () => {
    const at = now;
    try { at.said = `It's in Files, as ${(await (await api(`/api/attachments/${at.file.id}/keep`, { method: 'POST' })).json()).name}`; } catch (e) { at.said = 'Could not keep it: ' + e.message; }
    if (now === at) $('#fileMsg').textContent = at.said;
  });

  function rowsOf(text, by) {                                  // CSV, with quotes
    const rows = [['']];
    let quoted = false;
    for (let i = 0; i < text.length && rows.length <= 501; i++) {
      const c = text[i], row = rows[rows.length - 1];
      if (quoted) { if (c !== '"') row[row.length - 1] += c; else if (text[i + 1] === '"') { row[row.length - 1] += '"'; i++; } else quoted = false; } else if (c === '"' && !row[row.length - 1]) quoted = true;
      else if (c === by) row.push('');
      else if (c === '\n') rows.push(['']);
      else if (c !== '\r') row[row.length - 1] += c;
    }
    return rows.filter((r) => r.length > 1 || r[0]);
  }
  function draw(name, text) {
    const end = ending(name), page = make('div', 'msg assistant');
    if (text.length > SHOW_MAX) return make('p', 'muted', `It's too long to show here (${W.size(text.length)}). Save it to read it.`);
    if (end === 'md' || end === 'markdown') { ChatWords.show(page, text); return page; }
    if (end === 'csv' || end === 'tsv') {
      const rows = rowsOf(text, end === 'tsv' ? '\t' : /^[^,\n]*;/.test(text) ? ';' : ','), cell = (s) => [{ t: 'text', s }];
      page.append(ChatWords.blockEl({ t: 'table', align: [], head: (rows[0] || []).map(cell), rows: rows.slice(1, 501).map((r) => r.map(cell)) }, null));
      if (rows.length > 500) page.append(make('p', 'muted', 'The first 500 rows. Save it for the rest.'));
      return page;
    }
    const lang = end in LANGS ? LANGS[end] : /^dockerfile$|^makefile$/i.test(name) ? name.toLowerCase() : end;
    if (!lang) { page.append(make('div', 'file-plain', text)); return page; }
    const block = ChatWords.codeBlock({ t: 'code', lang, s: text.replace(/\n$/, ''), open: false, live: false }, true);      // HTML and drawings too: shown as code, never opened
    page.append(block.el);
    return page;
  }
  async function show(file, blob) {
    const mine = now = { file, blob, said: '' };
    $('#fileName').textContent = file.name;
    $('#fileKind').textContent = `${file.kind}, ${W.size(file.size)}`;
    $('#fileMsg').textContent = '';
    $('#fileKeep').hidden = !file.id;
    body.textContent = 'Opening…';
    if (!sheet.open) sheet.showModal();
    try {
      const data = await blob(), end = ending(file.name);
      if (PICTURES.has(end)) {
        const img = make('img', 'file-picture');
        img.alt = file.name;
        const url = URL.createObjectURL(new Blob([data], { type: TYPES[end] }));
        if (now !== mine) { URL.revokeObjectURL(url); return; }
        img.src = picture = url;
        body.replaceChildren(img);
        return;
      }
      const text = await asText(data);
      if (now !== mine) return;
      body.replaceChildren(text === null ? make('p', 'muted', "This kind of file can't be shown here. Save it to open it.") : draw(file.name, text));
      body.scrollTop = 0;
    } catch (e) { if (now === mine) body.textContent = 'Could not open it: ' + e.message; }
  }

  return { card, seen, save, show, saveButton };
})();
