// The editor's colours for each kind of file: node ui/tests/languages.mjs
// With files after it, it says how much of each has a colour: node ui/tests/languages.mjs *.toml
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { basename } from "node:path";
import { execFileSync } from "node:child_process";
import { highlightTree } from "@lezer/highlight";
import { EditorState } from "@codemirror/state";
import { ensureSyntaxTree } from "@codemirror/language";
import hljs from "../src/lib/colours.js";
import { codeColours } from "../src/lib/shell.js";
import { hasReader, pieces, readerFor } from "../src/lib/languages.js";

const here = new URL("../../", import.meta.url).pathname;
const python = (code, ...args) => JSON.parse(execFileSync("python3", ["-c", `import json,sys; sys.path[:0]=[${JSON.stringify(`${here}../..`)}]\nfrom apps.cockpit import editor_data as e\n${code}`, ...args], { encoding: "utf8" }));

/** {text: classes} of the pieces with a colour, whoever gives it. */
function colours(language, code) {
  const out = [];
  if (!hasReader(language)) return pieces(hljs, language, code).map(([from, to, name]) => [code.slice(from, to), name]);
  const state = EditorState.create({ doc: code, extensions: readerFor(language) });
  highlightTree(ensureSyntaxTree(state, code.length, 5000), codeColours, (from, to, name) => out.push([code.slice(from, to), name]));
  return out;
}

if (process.argv.length > 2) {
  const files = process.argv.slice(2), kinds = python("print(json.dumps([e._language(n.rpartition('/')[2], open(n, errors='replace').read(200)) for n in sys.argv[1:]]))", ...files);
  files.forEach((file, i) => {
    const code = readFileSync(file, "utf8"), covered = new Uint8Array(code.length);
    let at = 0;
    for (const [text] of kinds[i] === "text" ? [] : colours(kinds[i], code)) { at = code.indexOf(text, hasReader(kinds[i]) ? at : 0); if (at >= 0) covered.fill(1, at, at + text.length); }
    console.log(`${String(Math.round((100 * covered.reduce((a, b) => a + b, 0)) / Math.max(1, code.replace(/\s/g, "").length))).padStart(4)}%  ${kinds[i].padEnd(11)} ${basename(file)}`);
  });
  process.exit(0);
}

// Every kind that editor_data.py can name has colours.
const kinds = python("print(json.dumps(sorted(set(e.LANGUAGES.values()) | set(e.NAMES.values()) | set(e.SCRIPTS.values()))))");
for (const kind of kinds) if (kind !== "csv" && kind !== "tsv") assert.ok(hasReader(kind) || hljs.getLanguage(kind), `nothing colours ${kind}`);
assert.ok(kinds.length > 60);

const has = (language, code, ...wanted) => { const got = colours(language, code).map(([text]) => text); for (const w of wanted) assert.ok(got.includes(w), `${JSON.stringify(w)} in ${language}\n${got.join(" | ")}`); };
has("toml", '# a note\n[tool.x]\nname = "a"\nn = 5\nok = true\n[[row]]\nlist = [1, "b"]\nlong = """\none\ntwo"""\n', "# a note", "[tool.x]", "name", '"a"', "5", "true", '"""\none\ntwo"""');
has("ini", "; note\n[Unit]\nDescription=x\n", "; note", "[Unit]", "Description");
has("nim", "# note\nproc f(x: int): string =\n  return \"a\"\n", "# note", "proc", '"a"');
has("dockerfile", "FROM ubuntu:24.04\n# note\nRUN echo hi\n", "FROM", "# note", "RUN");
has("xml", '<a b="c"><!-- n --></a>', "<!-- n -->", '"c"');
has("kotlin", "fun f(a: Int): String = \"x\" // n", "fun", "// n");
has("markdown", "# Title\n\nSome `code` and [a](https://x.y).\n\n- one\n- [x] done\n\n> said\n\n```sh\nif true; then echo hi; fi\n```\n\n```zzz\nplain\n```\n\n| a | b |\n|---|---|\n| 1 | 2 |\n",
  " Title", "code", "https://x.y", "-", "[x]", "if", "then", "plain", "sh");
has("yaml", "# n\nname: release\non: { a: [1] }\n", "# n", "name", "on");
const twice = colours("toml", 'a = "x"\n'.repeat(3)).length;
assert.equal(twice, 6, "each line of the same text gets its own colours");
assert.deepEqual(pieces(hljs, "no-such-language", "x"), []);
assert.deepEqual(pieces(null, "toml", "x"), []);
assert.deepEqual(readerFor("text"), []);
for (const [from, to] of pieces(hljs, "toml", '[a]\nx = "<b>&amp;</b>"\n')) assert.ok(from < to);
const tricky = 'x = "<script>alert(1)</script> &amp; \'"\n', piece = pieces(hljs, "toml", tricky).find(([, , name]) => name === "hljs-string");
assert.equal(tricky.slice(piece[0], piece[1]), '"<script>alert(1)</script> &amp; \'"', "what looks like HTML is counted letter by letter");
console.log(`languages: OK (${kinds.length} kinds of file)`);
