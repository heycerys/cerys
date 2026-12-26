// Puts a release of highlight.js where the phone's chat loads it from: web/vendor/highlight/ (the core with its 36 common languages, and one
// file for each other language, loaded when a code block needs it). Run it on unpacked npm packages, in an empty folder:
//   npm pack @highlightjs/cdn-assets@11.13.0 highlightjs-cobol@0.3.3 highlightjs-solidity@2.0.6 highlightjs-sap-abap@0.3.0
//   (unpack each) ; node scripts/update_highlight.mjs <cdn-assets>/package <cobol>/package <solidity>/package <abap>/package
// It copies files unchanged, and writes files.js (which file has which language) and SHA256SUMS (scripts/test_words.mjs checks them).
import { createHash } from 'node:crypto';
import { copyFileSync, existsSync, mkdirSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { basename, dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const [core, ...more] = process.argv.slice(2).map((p) => resolve(p));
if (!core || !existsSync(join(core, 'highlight.min.js'))) { console.error('usage: node scripts/update_highlight.mjs <cdn-assets package> [add-on package...]'); process.exit(2); }
const out = join(dirname(fileURLToPath(import.meta.url)), '../web/vendor/highlight');
rmSync(out, { recursive: true, force: true });
mkdirSync(join(out, 'languages'), { recursive: true });
copyFileSync(join(core, 'highlight.min.js'), join(out, 'highlight.min.js'));
copyFileSync(join(core, 'LICENSE'), join(out, 'LICENSE'));

const hljs = globalThis.hljs = createRequire(import.meta.url)(join(out, 'highlight.min.js'));
const known = new Set(hljs.listLanguages());
const grammars = readdirSync(join(core, 'languages')).filter((f) => f.endsWith('.min.js')).map((f) => join(core, 'languages', f));
for (const p of more) {
  grammars.push(...readdirSync(join(p, 'dist')).filter((f) => f.endsWith('.min.js') && !f.endsWith('.es.min.js')).map((f) => join(p, 'dist', f)));
  copyFileSync(join(p, 'LICENSE'), join(out, `LICENSE.${JSON.parse(readFileSync(join(p, 'package.json'))).name}`));
}
const files = {};
for (const from of grammars) {
  const name = basename(from, '.min.js'), before = new Set(hljs.listLanguages());
  if (known.has(name)) continue;                                  // already in the core
  copyFileSync(from, join(out, 'languages', basename(from)));
  (0, eval)(readFileSync(from, 'utf8'));                          // registers itself, as it does on the page
  for (const lang of hljs.listLanguages().filter((l) => !before.has(l))) {
    for (const word of [lang, ...(hljs.getLanguage(lang).aliases || [])]) files[word.toLowerCase()] ??= name;
  }
}
for (const word of Object.keys(files)) if (known.has(word)) delete files[word];
const line = Object.entries(files).sort(([a], [b]) => (a < b ? -1 : 1)).map(([w, f]) => (w === f ? w : `${w}:${f}`)).join(' ');
writeFileSync(join(out, 'files.js'), `// Written by scripts/update_highlight.mjs: the languages that aren't in highlight.min.js, as name or name:file (languages/<file>.min.js).\nwindow.HLJS_FILES = new Map('${line}'.split(' ').map((w) => { const [name, file] = w.split(':'); return [name, file || name]; }));\n`);
const all = ['highlight.min.js', 'files.js', ...readdirSync(out).filter((f) => f.startsWith('LICENSE')), ...readdirSync(join(out, 'languages')).map((f) => `languages/${f}`)].sort();
writeFileSync(join(out, 'SHA256SUMS'), all.map((f) => `${createHash('sha256').update(readFileSync(join(out, f))).digest('hex')}  ${f}\n`).join(''));
console.log(`${hljs.listLanguages().length} languages, ${Object.keys(files).length} names in files.js, ${all.length} files`);
