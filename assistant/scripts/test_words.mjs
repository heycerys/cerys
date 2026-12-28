// Her words: the reader the phone and Cerys Desktop's Repl share (web/words.js). No browser.   node scripts/test_words.mjs
import { createHash } from 'node:crypto';
import { existsSync, readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { homedir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const require = createRequire(import.meta.url);
require('../web/words.js');
const W = globalThis.CerysWords;
let passed = 0, failed = 0;
const check = (ok, what, detail = '') => { ok ? passed++ : failed++; console.log((ok ? 'ok   ' : 'FAIL ') + what + (ok ? '' : `  (${typeof detail === 'string' ? detail : JSON.stringify(detail)})`)); };
const same = (got, want, what) => check(JSON.stringify(got) === JSON.stringify(want), what, `got ${JSON.stringify(got)}, wanted ${JSON.stringify(want)}`);

// A short way to write a tree down: p(b(bold) and `code`)
const show = (n) => Array.isArray(n) ? n.map(show).join('') : ({
  text: () => n.s, code: () => (n.open === undefined ? `\`${n.s}\`` : `{${n.lang}${n.open ? '…' : ''}|${n.s}}`), cue: () => `*${n.s}*`, br: () => '⏎', hr: () => '——',
  a: () => `a(${show(n.c)}→${n.host})`, ul: () => `ul(${n.items.map(item).join('; ')})`, ol: () => `ol${n.start}(${n.items.map(item).join('; ')})`,
  table: () => `table[${n.align.map((a) => a[0] || '-').join('')}](${[n.head, ...n.rows].map((r) => r.map(show).join('|')).join(' / ')})`, h: () => `h${n.n}(${show(n.c)})`,
}[n.t] || (() => `${n.t}(${n.c.map(show).join('')})`))();
const item = (it) => (it.task === null ? '' : it.task ? '[x]' : '[ ]') + it.c.map(show).join(' ');
const tree = (text, live) => W.parse(text, live).map(show).join(' ');
const is = (text, want, what = text) => same(tree(text), want, `reads: ${what.replace(/\n/g, '⏎').slice(0, 70)}`);
const live = (text, want, what = text) => same(tree(text, true), want, `half-written: ${what.replace(/\n/g, '⏎').slice(0, 60)}`);

// --- each kind of block
is('One.\nTwo.\n\nThree.', 'p(One.⏎Two.) p(Three.)');
is('# Big\n### Small ###\n#hashtag', 'h1(Big) h3(Small) p(#hashtag)');
is('- a\n- b\n\n- c', 'ul(p(a); p(b); p(c))');
is('- a\n  - b\n    - c\n- d', 'ul(p(a) ul(p(b) ul(p(c))); p(d))');
is('1. a\n  - b\n    - c\n2. d', 'ol1(p(a) ul(p(b) ul(p(c))); p(d))', 'two spaces under a number still nest');
is('1. Do this:\n```sh\nls\n```\n2. Then that', 'ol1(p(Do this:)) {sh|ls} ol2(p(Then that))', 'numbers go on after a code block');
is('1. Do this:\n   ```sh\n   ls\n     x\n   ```\n2. That', 'ol1(p(Do this:) {sh|ls\n  x}; p(That))');
is('- [x] done\n- [ ] not', 'ul([x]p(done); [ ]p(not))');
is('> a\n> - b\n\nc', 'quote(p(a)ul(p(b))) p(c)');
is('a\n\n---\n\n* * *\nb', 'p(a) —— —— p(b)');
is('| A | B |\n|:--|--:|\n| `x|y` | 2 |\n| a \\| b |\nafter', 'table[-r](A|B / `x|y`|2 / a | b) p(after)');
is('A | B\n--|:-:\n1 | <br>2', 'table[-c](A|B / 1|⏎2)');
is('a | b', 'p(a | b)');
is('```python\nx = [i]\n\n**no**\n```\nend', '{python|x = [i]\n\n**no**} p(end)');
is('~~~\n```\n~~~', '{|```}');
is('```md\n# T\n```js\n1\n```\nx\n```\nend', '{md|# T\n```js\n1\n```\nx} p(end)', 'a code block inside a Markdown block');
is('```js x```', 'p(`js x`)');
is('```c\nint a;', '{c…|int a;}', 'an answer that stopped inside a code block');
is('Born in\n1990. It was', 'p(Born in⏎1990. It was)');
is('42', 'p(42)');

// --- inside a line
is('**b** *i* ***bi*** ~~s~~ `c` __b__ _i_', 'p(b(b) i(i) b(i(bi)) s(s) `c` b(b) i(i))');
is('snake_case_name 2*3*4 a * b * c 5~6', 'p(snake_case_name 2*3*4 a * b * c 5~6)');
is('**bold *both***', 'p(b(bold i(both)))');
is('*a **b** c*', 'p(i(a b(b) c))');
is('**a `**` b**', 'p(b(a `**` b))');
is('`` a`b `` and ` `', 'p(`a`b` and ` `)');
is('\\*not\\* **open', 'p(*not* **open)');
is('[the docs](https://docs.python.org/3/) x', 'p(a(the docs→docs.python.org) x)');
is('see https://a.example/x_(y), ok', 'p(see a(https://a.example/x_(y)→a.example), ok)');
is('[a](https://e.example/x_(y) "t") <https://b.example>', 'p(a(a→e.example) a(https://b.example→b.example))');
is('[x](javascript:alert(1)) [f](file:///etc/passwd)', 'p(x (javascript:alert(1)) f (file:///etc/passwd))', 'only web addresses are links');
is('[b](https://bank.example@evil.example/)', 'p(b (https://bank.example@evil.example/))', 'an address that hides where it goes is no link');
is('![cat](https://e.example/c.png)', 'p(a(cat→e.example))', 'a picture from an address is only a link');

// --- her cues, and brackets that aren't
is('[happy] Ha! It works.', 'p(Ha! It works.)');
is('Oh, again? [chuckle] Bold move.', 'p(Oh, again? *chuckles* Bold move.)');
is('Fine. [sarcastic] Great idea.', 'p(Fine. Great idea.)');
is('[smiles] Sure. [1] stays, [name] too.', 'p(*smiles* Sure. [1] stays, [name] too.)');
is('arr[i] * row[index] + rest[pause]', 'p(arr[i] * row[index] + rest[pause])');
is('`[sigh]` [dry](https://d.example)', 'p(`[sigh]` a(dry→d.example))');
is('[pause]', '', 'only a tone: nothing to show');

// --- never HTML of her own
for (const evil of ['<script>alert(1)</script>', '<img src=x onerror=alert(1)>', '"><svg/onload=1>']) {
  for (const t of [evil, `**${evil}**`, `\`${evil}\``, `- ${evil}`, `| ${evil} |\n|---|\n| ${evil} |`, `\`\`\`${evil}\n${evil}\n\`\`\``, `[${evil}](https://e.example)`, `# ${evil}`]) {
    if (!W.wordsOf(W.parse(t)).includes(evil)) check(false, 'her HTML stays text', t);
  }
}
const kinds = (n, all = new Set()) => { if (Array.isArray(n)) n.forEach((x) => kinds(x, all)); else if (n) { all.add(n.t); for (const k of ['c', 'head', 'rows']) if (n[k]) kinds(n[k], all); (n.items || []).forEach((x) => kinds(x.c, all)); } return all; };
check([...kinds(W.parse('<b>x</b> <a href="https://e.example">y</a>'))].every((t) => ['p', 'text', 'a'].includes(t)), 'tags are words here');
same(W.parse('```<img/onerror=1>\nx\n```')[0].lang, '', "a language's name can't be anything else");

// --- while she is writing
live('**bol', 'p(b(bol))'); live('**bold*', 'p(b(bold))'); live('a `co', 'p(a `co`)'); live('*', ''); live('a **', 'p(a )');
live('```', '{…|}'); live('```pyth', '{…|}'); live('```python\nx = 1\n``', '{python…|x = 1}'); live('``', '');
live('Ha, wait [chuck', 'p(Ha, wait )'); live('see [the docs](https://e.exa', 'p(see the docs)'); live('see [the do', 'p(see the do)'); live('arr[i', 'p(arr[i)');
live('| A | B', 'table[--](A|B)'); live('| A | B |\n|--', 'table[--](A|B)'); live('- a\n-', 'ul(p(a))'); live('text\n1', 'p(text)'); live('- [', 'ul()'); live('-', ''); live('##', '');

const SAMPLE = `Sure, **here it is**. [chuckle] It uses \`arr[i]\` and a_long_name, with *care* and ~~haste~~.

## Steps

1. Open \`config.toml\` and find **the \`[tts]\` part**
2. Then:
   - change \`speed\`
     - not \`volume\`
   - save it
3. Restart

\`\`\`python
def pick(rows, i):
    """Return **one** row."""
    return rows[i] * 2   # [sigh]
\`\`\`

- [x] done
- [ ] not yet

| Mode | What it means |
|------|--------------:|
| \`600\` | only **you** |
| \`644\` | everyone reads |

> A quote with [the docs](https://docs.example/path?x=1) in it,
> on two lines.

---

Last: see https://e.example/page. [happy] Done!`;
const whole = W.wordsOf(W.parse(SAMPLE)), reader = new W.Reader();
let bad = '', slow = 0;
for (let n = 0; n <= SAMPLE.length; n++) {
  const part = SAMPLE.slice(0, n), t = performance.now();
  let inc;
  try { inc = reader.read(part); } catch (e) { bad = bad || `error at ${n}: ${e.message}`; break; }
  slow = Math.max(slow, performance.now() - t);
  const now = W.wordsOf(inc), full = W.parse(part, true);
  if (JSON.stringify(inc.map(show)) !== JSON.stringify(full.map(show)) || inc.some((b, k) => b.raw !== full[k].raw || b.live !== full[k].live)) bad = bad || `the short way differs at ${n}: ${JSON.stringify(part.slice(-30))}`;
  if (!whole.startsWith(now.trimEnd())) bad = bad || `flashes at ${n}: ${JSON.stringify(part.slice(-30))} shows ${JSON.stringify(now.slice(-30))}`;
}
check(!bad, `every one of ${SAMPLE.length} half-written versions shows only finished words, nothing twice`, bad);
check(reader.blocks.length === W.parse(SAMPLE).length, 'and ends as the whole');
for (const text of ['*'.repeat(4000), '`a'.repeat(4000), '[a'.repeat(3000), '**a '.repeat(3000), '_a_*b'.repeat(2500), '> '.repeat(3000), '- '.repeat(3000), '|'.repeat(5000), '\\'.repeat(5001), '`'.repeat(3) + 'x'.repeat(9000), '[](('.repeat(2000), '- a\n'.repeat(4000), '***a'.repeat(3000)]) {
  const t = performance.now();
  W.parse(text, true); W.parse(text); W.withoutCues(text); W.spoken(text);
  const ms = performance.now() - t;
  if (ms > 1000) check(false, 'strange text is read quickly', `${JSON.stringify(text.slice(0, 8))}: ${Math.round(ms)} ms`);
}
check(true, 'strange text (thousands of open marks) is read without trouble');

// --- Copy
same(W.withoutCues('[chuckle] Two things. [sarcastic] Great.'), 'Two things. Great.', 'Copy leaves the cues out');
same(W.withoutCues('[sigh] Here:\n\n```js\nif (a[i] * row[index]) return x[pause]; // [sigh]\n```\n\n- [x] done, see [the docs](https://e.example) and `b[beat]`'), 'Here:\n\n```js\nif (a[i] * row[index]) return x[pause]; // [sigh]\n```\n\n- [x] done, see [the docs](https://e.example) and `b[beat]`', 'and nothing else: code, tasks and links are as she wrote them');

// --- read aloud
const say = (text, step = 3) => { const s = new W.Speech(); let out = ''; for (let i = 0; i < text.length; i += step) out += s.push(text.slice(i, i + step)); return out + s.flush(); };
const code = "Here's one:\n\n```python\ndef f(): pass\n```\n\nIt does nothing. [chuckle]\n\n```sh\nls\n```\n| a | b |\n|---|---|\n| 1 | 2 |\n\nBye.";
for (const step of [1, 2, 7, 500]) same(say(code, step).replace(/\s*\n\s*/g, ' ').trim(), "Here's one: The code is in the chat. It does nothing. [chuckle] Bye.", `code and tables aren't read out (${step} characters at a time)`);
same(say('- one\n- [the docs](https://e.example/a) two\n1. `a[i]`\n# Title').replace(/\s*\n\s*/g, ' / ').trim(), 'one / the docs two / a i / Title /', 'nor list marks and addresses');
same(say('Just words, said as they come. [sigh] Yes: 3 of 4.', 1).trim(), 'Just words, said as they come. [sigh] Yes: 3 of 4.', 'ordinary words are said as they are');
same(new W.Speech().push('Hello the'), 'Hello the', 'and at once');
same(W.spoken('Oh, **again**? [chuckle] Bold_move here.'), 'Oh, again? Bold_move here.', "the browser's own voice gets plain words");

// --- colours: highlight.js as the phone loads it (the core, then one file for a further language)
const VENDOR = join(ROOT, 'web/vendor/highlight');
const hljs = globalThis.hljs = require('../web/vendor/highlight/highlight.min.js');
globalThis.window = globalThis;
require('../web/vendor/highlight/files.js');
const load = (lang) => { const f = globalThis.HLJS_FILES.get(W.grammar(lang)); if (!hljs.getLanguage(W.grammar(lang)) && f) (0, eval)(readFileSync(join(VENDOR, `languages/${f}.min.js`), 'utf8')); return !!hljs.getLanguage(W.grammar(lang)); };
const flat = (t) => t.map((n) => (typeof n === 'string' ? n : flat(n[1]))).join('');
const scopes = (t) => t.flatMap((n) => (typeof n === 'string' ? [] : [n[0], ...scopes(n[1])]));
const py = 'def f(a):\n    """<b>doc</b>"""\n    return a[0] & 1  # note';
const painted = W.colour(hljs, 'python', py);
check(painted && flat(painted) === py && JSON.stringify(painted).includes('["hljs-keyword",["def"]]') && scopes(painted).includes('hljs-comment'), "code gets highlight.js's scopes, and stays exactly the same code", painted);
same([W.colour(hljs, '', py), W.colour(hljs, 'nosuch', py), W.colour(null, 'python', py), W.colour(hljs, 'python', 'x = 1\n'.repeat(9000))], [null, null, null, null], 'no language, an unknown one, no highlighter, or very long: plain');
same([W.colours('<span class="hljs-keyword">a</span>', 'b'), W.colours('<img src=x>', '<img src=x>'), W.colours('<span class="hljs-a" onclick="x">a</span>', 'a'), W.colours('<span class="evil">a</span>', 'a'), W.colours('<span class="hljs-string">a', 'a'), W.colours('a</span>', 'a'), W.colours('&nbsp;', '&nbsp;')], [null, null, null, null, null, null, null], "anything that isn't one of its spans is refused");
// The TIOBE index's top 50 of December 2026, by the names people put on a code block. Not here: Scratch, Ladder Logic and LabVIEW are drawn, not
// written, and there is no grammar for Visual FoxPro.
const TOP = {
  python: 'def a(): return 1', c: 'int a = 1;', java: 'class A { int a = 1; }', cpp: 'auto a = 1;', csharp: 'var a = 1;', javascript: 'const a = 1;', r: 'a <- function(x) TRUE', sql: 'SELECT 1', rust: 'let a = 1;',
  php: '<?php echo 1;', vb: 'Dim a As Integer = 1', go: 'func a() {}', matlab: 'if a, end', perl: 'my $a = 1;', swift: 'let a = 1', fortran: 'integer :: a', dart: 'final a = 1;', asm: 'mov eax, 1', delphi: 'begin a := 1; end.',
  sas: 'data a; run;', vb6: 'Dim a As Integer', lua: 'local a = 1', ada: 'begin null; end;', abap: 'DATA a TYPE i.', julia: 'function a() 1 end', vbscript: 'Dim a', plsql: 'SELECT 1 FROM dual;', objectivec: '@interface A', cobol: 'MOVE 1 TO A.',
  prolog: 'a(X) :- b(X, "c").', ruby: 'def a; 1; end', lisp: '(defun a () 1)', kotlin: 'val a = 1', ml: 'let a = 1', scala: 'val a = 1', wolfram: 'Plot[a, {x, 0, 1}]', d: 'int a = 1;', ocaml: 'let a = 1', haskell: 'data A = B Int', typescript: 'let a: number = 1',
  xojo: 'Dim a As Integer = 1', xslt: '<xsl:if test="a"/>', bat: '@echo off', tsql: 'SELECT TOP 1 a FROM b', solidity: 'contract A { uint a = 1; }', systemverilog: 'module a; endmodule',
};
const MORE = {
  bash: 'if true; then echo "$a"; fi', fish: 'if test 1; end', zsh: 'export A=1', powershell: 'Get-Item $a', html: '<a href="x">b</a>', css: 'a { color: #fff }', scss: '$a: 1px;', json: '{"a": 1}', yaml: 'a: 1', toml: '[a]\nb = 1', ini: '[a]\nb=1', xml: '<a/>',
  markdown: '# a', dockerfile: 'FROM a', makefile: 'a: b\n\techo $(C)', nix: '{ a = "b"; }', nginx: 'server { listen 80; }', graphql: 'query { a }', protobuf: 'message A { string b = 1; }', groovy: 'def a = 1', elixir: 'def a, do: 1', erlang: 'a() -> "b".',
  clojure: '(defn a [] 1)', fsharp: 'let a = 1', scheme: '(define a 1)', tcl: 'set a 1', awk: '/a/ { print $1 }', nim: 'proc a() = discard', crystal: 'def a; end', vim: 'set number', latex: '\\section{a}', cmake: 'set(A 1)', diff: '-a\n+b', glsl: 'uniform vec3 a;',
  vhdl: 'entity a is end;', svelte: '<p>{a}</p>', vue: '<p>a</p>', http: 'GET / HTTP/1.1', django: '{% if a %}',
};
const plain = (set) => Object.entries(set).filter(([lang, src]) => { load(lang); const t = W.colour(hljs, lang, src); return !t || flat(t) !== src || !scopes(t).length; }).map(([l]) => l);
same(plain(TOP), [], `all ${Object.keys(TOP).length} languages of the top 50 that are written as text and have a grammar get colours`);
same(plain(MORE), [], `and ${Object.keys(MORE).length} more`);
const files = [...new Set(globalThis.HLJS_FILES.values())];
check(files.every((f) => existsSync(join(VENDOR, `languages/${f}.min.js`)) && load(f)), `every language file loads (${hljs.listLanguages().length} in all)`);

// --- the files themselves
const sums = readFileSync(join(VENDOR, 'SHA256SUMS'), 'utf8').trim().split('\n').map((l) => l.split('  '));
check(sums.length > 160 && sums.every(([sum, f]) => createHash('sha256').update(readFileSync(join(VENDOR, f))).digest('hex') === sum), 'highlight.js is the files that were checked', sums.length);
const desk_app = join(process.env.CERYS_APP_ROOT || join(ROOT, '..'), 'apps/cockpit/ui/src/lib/words.js');
if (existsSync(desk_app)) check(readFileSync(desk_app, 'utf8') === readFileSync(join(ROOT, 'web/words.js'), 'utf8'), "Cerys Desktop's copy of words.js is the same", desk_app);
else console.log("skip: Cerys Desktop's words.js isn't on this computer");

console.log(`\n${passed}/${passed + failed} passed`);
process.exit(failed ? 1 : 0);
