// A file as it is meant to look: node ui/tests/formatted.mjs
import assert from "node:assert/strict";
import { indentOf, plainer, rowsOf, separatorOf, viewOf } from "../src/lib/formatted.js";
import { renderMarkdown } from "../src/lib/markdown.js";

const page = (text) => renderMarkdown(plainer(text));
const has = (text, ...wanted) => { const got = page(text); for (const w of wanted) assert.ok(got.includes(w), `${w}\n${got}`); };
const not = (text, ...wanted) => { const got = page(text); for (const w of wanted) assert.ok(!got.includes(w), `no ${w}\n${got}`); };

has("# A\n\nSome **bold** `code`.\n\n- [x] done\n- one\n\n| a | b |\n|---|---|\n| 1 | 2 |\n", "<h1>A</h1>", "<strong>bold</strong>", "<code>code</code>", "md-box ticked", "<table>");
// The HTML that READMEs have.
const readme = '<!-- a note -->\n<p align="center">\n<img src="docs/icon.png" width="112" alt="A round icon">\n</p>\n\n<h1 align="center">Cerys</h1>\n\n<p align="center"><b>Yours.</b><br>\nOne memory.</p>\n\n<details><summary>More</summary>\n\nhidden\n\n</details>\n';
has(readme, "<h1>Cerys</h1>", "<em>A round icon</em>", "<strong>Yours.</strong>", "<strong>More</strong>", "hidden");
not(readme, "&lt;", "a note", "align", "<img");
has('<a href="https://x.y/z">there</a>', 'title="https://x.y/z"', ">there<");
has("> [!IMPORTANT]\n> Read it.\n", "<strong>Important</strong>", "Read it.");
not("[What](#what) and [`docs/a.md`](docs/a.md)", "#what", "(docs/a.md)");
has("---\ntitle: x\n---\n\n# A\n", 'data-lang="yaml"', "<h1>A</h1>");
has("---\n\njust a line\n\n---\n", "<hr>");
// Nothing in code is touched, and a word in angle brackets that isn't a tag stays.
has("`<b>x</b>` and <name> and\n\n```html\n<p align=\"center\"><!-- kept --></p>\n```\n\n<div>out</div>", "<code>&lt;b&gt;x&lt;/b&gt;</code>", "&lt;name&gt;", "&lt;!-- kept --&gt;", "out");
has("~~~\n```\n<b>\n~~~\n\n<b>b</b>", "&lt;b&gt;", "<strong>b</strong>");
has("```sh\nnever closed <b>\n", "never closed &lt;b&gt;");
has("<p>\n`a` and `b`\n</p>", "<code>a</code> and <code>b</code>");
// And nothing of a file is ever HTML here.
for (const bad of ['<script>alert(1)</script>', '<img src=x onerror="alert(1)">', '<a href="javascript:alert(1)">x</a>', '<svg onload=alert(1)>', '<iframe src="https://x.y"></iframe>', '<h1><script>x</script></h1>', '[x](javascript:alert(1))',
  '<img alt="<script>x</script>" src="https://x.y/z.png">', '<b><script>x</script></b>', '`<script>`', '\uE0000\uE001 \u0001x\u0001', '<p title="><script>">x</p>']) {
  const got = page(bad);
  assert.ok(!/<(?:script|img|iframe|svg|a)\b|\son\w+=(?!&)|href=/i.test(got), `${bad}\n${got}`);
}
assert.ok(page("x\n".repeat(20000) + "<p>".repeat(20000)).length > 0);
const slow = performance.now(); page(("<b".repeat(5000) + "`".repeat(3000) + "[a](".repeat(3000) + "\n").repeat(3)); assert.ok(performance.now() - slow < 3000, "odd text doesn't hang the window");

assert.deepEqual(rowsOf('a,b\n"x, y","they said ""hi"""\r\n"two\nlines",3\n\n').rows, [["a", "b"], ["x, y", 'they said "hi"'], ["two\nlines", "3"]]);
assert.deepEqual(rowsOf("a\tb\n1\t", "\t").rows, [["a", "b"], ["1", ""]]);
assert.equal(rowsOf("x,y\n".repeat(5000)).total, 5000);
assert.ok(rowsOf("x,y\n".repeat(5000)).rows.length <= 1001);
assert.equal(separatorOf("csv", 'a;b;c\n1,5;2;3'), ";");
assert.equal(separatorOf("csv", '"a;b;c",d\n'), ",");
assert.equal(separatorOf("tsv", "a,b"), "\t");
assert.deepEqual(["markdown", "csv", "tsv", "python", ""].map(viewOf), ["page", "table", "table", "", ""]);

assert.equal(indentOf("makefile", "all:\n    x"), "\t");
assert.equal(indentOf("go", ""), "\t");
assert.equal(indentOf("python", ""), "    ");
assert.equal(indentOf("yaml", ""), "  ");
assert.equal(indentOf("yaml", "a:\n    b: 1\n    c:\n        d: 2\n"), "    ");
assert.equal(indentOf("python", "def f():\n  x\n  if y:\n    z\n"), "  ");
assert.equal(indentOf("javascript", "f() {\n\tx\n\t\ty\n}"), "\t");
console.log("formatted: OK");
