// Her words in the Repl, /btw and the Planner's notes: node ui/tests/words.mjs   (the reader itself: assistant/scripts/test_words.mjs)
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { existsSync, readFileSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";
import { loadColours, renderBlocks, renderMarkdown as md, withoutCues, WordsReader } from "../src/lib/markdown.js";

const here = new URL("../", import.meta.url).pathname;
// The phone has the same reader.
const phone = join(process.env.CERYS_APP_DESK_DIR || join(import.meta.dirname, "../../../../assistant/desk"), "../web/words.js");
if (existsSync(phone)) assert.equal(readFileSync(join(here, "src/lib/words.js"), "utf8"), readFileSync(phone, "utf8"), `words.js differs from ${phone}`);
else console.log("words: skip, the phone's words.js isn't on this computer");

assert.equal(md("# A\n\nHi `x` **b** *i* ~~s~~\nnext"), "<h1>A</h1><p>Hi <code>x</code> <strong>b</strong> <em>i</em> <del>s</del><br>next</p>");
assert.equal(md("- a\n  - b\n- [x] c"), '<ul><li>a<ul><li>b</li></ul></li><li class="md-task"><span class="md-box ticked" role="img" aria-label="Done:"></span>c</li></ul>');
assert.equal(md("3. a\n4. b"), '<ol start="3"><li>a</li><li>b</li></ol>');
assert.equal(md("| a | b |\n|--:|---|\n| 1 | `2` |"), '<div class="md-table-wrap"><table><thead><tr><th style="text-align:right">a</th><th>b</th></tr></thead><tbody><tr><td style="text-align:right">1</td><td><code>2</code></td></tr></tbody></table></div>');
assert.equal(md("[docs](https://e.example/a?b=1&c=2) [x](javascript:alert(1))"), '<p><span class="md-link" title="https://e.example/a?b=1&amp;c=2">docs</span> <span class="md-host">e.example</span> x (javascript:alert(1))</p>');
assert.equal(md("Ha. [chuckle] arr[i] [happy] ok"), '<p>Ha. <em class="md-cue">chuckles</em> arr[i] ok</p>');
assert.equal(md(""), "");
assert.equal(withoutCues("[sigh] a[i]"), "a[i]");

// Nothing of hers is ever a tag: every tag in the output is one of ours.
const evil = '<img src=x onerror="alert(1)"><script>1</script>';
const OURS = /^<\/?(?:p|h[1-4]|ul|ol|li|strong|em|del|code|pre|br|hr|blockquote|table|thead|tbody|tr|th|td|div|span|button)(?: (?:class|title|style|start|data-lang|data-lines|type|role|aria-label|aria-expanded|spellcheck)="[^"<>]*")*>$/;
await loadColours();
for (const text of [evil, `**${evil}**`, `\`${evil}\``, `- ${evil}`, `> ${evil}`, `| ${evil} |\n|---|\n| ${evil} |`, `\`\`\`${evil}\n${evil}\n\`\`\``, `\`\`\`html\n${evil}\n\`\`\``, `[${evil}](https://e.example/"onclick=1)`, `# ${evil}`, `![${evil}](https://e.example/a.png)`]) {
  for (const html of [md(text), renderBlocks(text, { live: true }).join("")]) {
    for (const tag of html.match(/<[^>]*>/g) || []) assert.match(tag, OURS, `${tag} from ${text}`);
  }
}

// Colours: the whole of highlight.js, and three more languages.
const block = (lang, code) => md(`\`\`\`${lang}\n${code}\n\`\`\``);
assert.match(block("python", "def f(a): pass"), /<span class="hljs-keyword">def<\/span>/);
for (const [lang, code] of Object.entries({ rust: "let a = 1;", haskell: "data A = B Int", cobol: "MOVE 1 TO A.", abap: "DATA a TYPE i.", solidity: "contract A {}", fortran: "integer :: a", julia: "function a() 1 end", xslt: '<xsl:if test="a"/>', wolfram: "Plot[a, {x, 0, 1}]", toml: "a = 1", fish: "if test 1; end" })) assert.match(block(lang, code), /<span class="hljs-/, lang);
assert.ok(!block("nosuch", "a").includes("hljs-") && !block("", "a").includes("hljs-"));
assert.match(block("x\" onclick=\"1", "a"), /class="md-code-lang">x&quot;|class="md-code-lang">code</);

// Long blocks fold; one that is still being written has no Copy yet.
const long = Array.from({ length: 84 }, (_, n) => `a${n}`).join("\n");
assert.match(block("", long), /class="md-code-block folded".*Show all 84 lines<\/button>/s);
assert.ok(!block("", "a\nb").includes("md-code-more"));
const half = renderBlocks("Hi\n\n```python\ndef f():\n    ret", { live: true, tip: "<i></i>" });
assert.equal(half.length, 2);
assert.ok(half[1].includes("hljs-keyword") && half[1].includes("    ret</code>") && !half[1].includes("md-code-copy") && half[1].endsWith("<i></i>"));
assert.equal(renderBlocks("- a\n- **bo", { live: true, tip: "|" })[0], "<ul><li>a</li><li><strong>bo</strong>|</li></ul>");

// Finished blocks stay exactly the same text while the rest arrives, so the page keeps their elements.
const text = `One.\n\n${"```js\nlet a = 1;\n```\n\n- x\n- y\n\nWords **here**.\n\n".repeat(6)}`;
const reader = new WordsReader();
let before = [];
for (let n = 0; n <= text.length; n += 3) {
  const now = renderBlocks(text.slice(0, n), { reader, live: true });
  assert.deepEqual(now.slice(0, Math.max(0, before.length - 1)), before.slice(0, -1));
  before = now;
}
assert.equal(renderBlocks(text, { reader }).join(""), md(text));

for (const line of readFileSync(join(here, "src/vendor/highlight/SHA256SUMS"), "utf8").trim().split("\n")) {
  const [sum, file] = line.split("  ");
  assert.equal(createHash("sha256").update(readFileSync(join(here, "src/vendor/highlight", file))).digest("hex"), sum, file);
}
console.log("words: OK");
