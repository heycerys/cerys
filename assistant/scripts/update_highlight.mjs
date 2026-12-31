// Puts a release of highlight.js where the phone's chat loads it from: web/vendor/highlight/ (the core with its 36 common languages, and one
// file for each other language, loaded when a code block needs it). Run it on npm tarballs, in an empty folder:
//   npm pack @highlightjs/cdn-assets@11.13.0 highlightjs-cobol@0.3.3 highlightjs-solidity@2.0.6 highlightjs-sap-abap@0.3.0
//   node scripts/update_highlight.mjs cdn-assets-11.13.0.tgz highlightjs-cobol-0.3.3.tgz highlightjs-solidity-2.0.6.tgz highlightjs-sap-abap-0.3.0.tgz
// Every tarball is checked against its pinned npm integrity (sha512) before anything is unpacked or evaluated. It copies files
// unchanged, and writes files.js (which file has which language) and SHA256SUMS (scripts/test_words.mjs checks them).
import { createHash } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { basename, dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

// Exact npm tarballs (from `npm view <name>@<version> dist.integrity`). Anything else is refused before its JS can run.
const PACKAGES = {
  '@highlightjs/cdn-assets@11.13.0': 'sha512-MLjGCvvXhQmBPuCFA0UWl7FGwL8mAsHASG6XJ2PdEq2ZGy/bVwEZRejnUIWzvfbtxUFR0ULNYU0jaw6pHjYJPg==',
  'highlightjs-cobol@0.3.3': 'sha512-sdEHzA1UQM9Fjx6wMkWLq8VN70SHascq84aFJJzenOF2TwHE4nwtKCbhHGzOWQKN0AUnn0yAHfXQqaH8i2C8YA==',
  'highlightjs-solidity@2.0.6': 'sha512-DySXWfQghjm2l6a/flF+cteroJqD4gI8GSdL4PtvxZSsAHie8m3yVe2JFoRg03ROKT6hp2Lc/BxXkqerNmtQYg==',
  'highlightjs-sap-abap@0.3.0': 'sha512-nSiUvEOCycjtFA3pHaTowrbAAk5+lciBHyoVkDsd6FTRBtW9sT2dt42o2jAKbXjZVUidtacdk+j0Y2xnd233Mw==',
};

const tarballs = process.argv.slice(2).map((p) => resolve(p));
if (!tarballs.length) {
  console.error('usage: node scripts/update_highlight.mjs <verified npm .tgz> [...]');
  process.exit(2);
}

const staging = mkdtempSync(join(tmpdir(), 'cerys-highlight-'));
let out = '';
try {
  const verified = [];
  for (const file of tarballs) {
    if (!existsSync(file) || !file.endsWith('.tgz')) throw new Error(`not an npm tarball: ${file}`);
    const integrity = 'sha512-' + createHash('sha512').update(readFileSync(file)).digest('base64');
    const dir = mkdtempSync(join(staging, 'pkg-'));
    execFileSync('tar', ['-xzf', file, '-C', dir], { stdio: ['ignore', 'ignore', 'pipe'] });
    const pkgDir = join(dir, 'package');
    const meta = JSON.parse(readFileSync(join(pkgDir, 'package.json'), 'utf8'));
    const key = `${meta.name}@${meta.version}`;
    if (PACKAGES[key] !== integrity) {
      throw new Error(`${basename(file)} (${key}) is not the pinned npm package (checksum mismatch)`);
    }
    verified.push({ key, dir: pkgDir });
  }
  const core = verified.find((p) => p.key.startsWith('@highlightjs/cdn-assets@'));
  if (!core || !existsSync(join(core.dir, 'highlight.min.js'))) {
    throw new Error('the @highlightjs/cdn-assets core tarball is required');
  }
  const more = verified.filter((p) => p !== core);

  out = join(dirname(fileURLToPath(import.meta.url)), '../web/vendor/highlight');
  rmSync(out, { recursive: true, force: true });
  mkdirSync(join(out, 'languages'), { recursive: true });
  copyFileSync(join(core.dir, 'highlight.min.js'), join(out, 'highlight.min.js'));
  copyFileSync(join(core.dir, 'LICENSE'), join(out, 'LICENSE'));

  const hljs = globalThis.hljs = createRequire(import.meta.url)(join(out, 'highlight.min.js'));
  const known = new Set(hljs.listLanguages());
  const grammars = readdirSync(join(core.dir, 'languages')).filter((f) => f.endsWith('.min.js')).map((f) => join(core.dir, 'languages', f));
  for (const p of more) {
    grammars.push(...readdirSync(join(p.dir, 'dist')).filter((f) => f.endsWith('.min.js') && !f.endsWith('.es.min.js')).map((f) => join(p.dir, 'dist', f)));
    copyFileSync(join(p.dir, 'LICENSE'), join(out, `LICENSE.${JSON.parse(readFileSync(join(p.dir, 'package.json'))).name}`));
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
} finally {
  rmSync(staging, { recursive: true, force: true });
}
