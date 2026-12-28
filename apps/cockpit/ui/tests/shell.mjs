// The editor's reader for bash and fish: node ui/tests/shell.mjs
// With files after it, it only says for each whether everything that was opened is closed at the end: node ui/tests/shell.mjs *.sh
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { highlightTree, classHighlighter } from "@lezer/highlight";
import { StringStream } from "@codemirror/language";
import { bash, fish } from "../src/lib/shell.js";

/** The pieces that got a colour: "keyword:if". */
function colours(lang, code) {
  const out = [];
  highlightTree(lang.parser.parse(code), classHighlighter, (from, to, cls) => out.push(`${cls.split(" ").map((c) => c.replace("tok-", "")).join(".")}:${code.slice(from, to)}`));
  return out;
}
/** What is still open after the last line. */
function open(lang, code) {
  const { startState, token, blankLine } = lang.streamParser, state = startState();
  for (const line of code.split("\n")) {
    const stream = new StringStream(line, 4, 4);
    if (!line) blankLine(state, 4);
    while (!stream.eol()) {
      stream.start = stream.pos;
      const at = stream.pos, had = state.open.length;
      token(stream, state);
      assert.ok(stream.pos > at || state.open.length !== had, `it stands still at ${line}`);
    }
  }
  return [...state.open, ...state.waiting.map((h) => h.word), ...(state.until ? [state.until.word] : [])];
}

if (process.argv.length > 2) {
  let bad = 0;
  const files = process.argv.slice(2);
  for (const file of files) {
    const left = open(file.endsWith(".fish") ? fish : bash, readFileSync(file, "utf8"));
    if (left.length) { bad += 1; console.log(`${file}: still open: ${left.join(" ")}`); }
  }
  console.log(`${files.length - bad} of ${files.length} end closed`);
  process.exit(bad ? 1 : 0);
}

const has = (lang, code, ...wanted) => { const got = colours(lang, code); for (const w of wanted) assert.ok(got.includes(w), `${w} in ${code}\n${got.join("  ")}`); };
const not = (lang, code, ...wanted) => { const got = colours(lang, code); for (const w of wanted) assert.ok(!got.includes(w), `no ${w} in ${code}\n${got.join("  ")}`); };

has(bash, "#!/usr/bin/env bash\n# a note", "meta:#!/usr/bin/env bash", "comment:# a note");
has(bash, 'if [ -n "$PID" ]; then', "keyword:if", "keyword:then", "variableName2:$PID");
not(bash, "echo if then done", "keyword:if", "keyword:then", "keyword:done");
has(bash, "for f in *.sh; do echo hi; done", "keyword:for", "variableName.definition:f", "keyword:in", "keyword:do", "keyword:done");
has(bash, "WORK=$(mktemp -d)", "variableName.definition:WORK");
has(bash, "A=1 if", "variableName.definition:A", "number:1");
has(bash, "local one two=3", "variableName.definition:one", "variableName.definition:two");
has(bash, "cleanup() {\n  rm x\n}", "variableName.definition:cleanup", "keyword:{", "keyword:}");
not(bash, "echo a#b $# ${#x}", "comment:#b", "comment:# ${#x}");
has(bash, 'cd "$(dirname "$0")/.."', "variableName2:$0", 'string:/.."');
has(bash, "x='it # is' # note", "string:'it # is'", "comment:# note");
has(bash, "cat <<'END' && echo x\nif $a\nEND\nif true; then", "string:if $a", "keyword:END", "keyword:if");
has(bash, "cat <<-END\n\tone\n\tEND\ndone", "string:\tone", "keyword:done");
has(bash, 'echo "one\ntwo" three', 'string:two"');
has(bash, "echo ${A:-${B:-c}} d", "variableName2:${A:-${B:-c}}");
has(bash, "case $1 in\n  -h|--help) if x; then y; fi ;;\nesac", "keyword:case", "keyword:in", "keyword:if", "keyword:esac");
has(bash, "echo a \\\n  if", "string2:\\");
not(bash, "echo a \\\n  if", "keyword:if");
for (const line of ["(( n << 2 )); echo $((1 << x)); fi", "cat <<< word; fi", "FLAGS=(--a 'b' $(c)); fi", "x=$'a\\'b'; fi", "diff <(a) <(b); fi", "echo `date`; fi", "a 2>&1 >/dev/null; fi", "((gzip -c \"$a\") | cat); fi"]) {
  has(bash, line, "keyword:fi");
  assert.deepEqual(open(bash, line), [], line);
}

has(fish, "function greet --description 'Says hi'\n  if not test -n \"$argv[1]\"; return 1; end\nend", "keyword:function", "variableName.definition:greet", "keyword:if", "keyword:not", "string:'Says hi'",
  "variableName2:$argv", "keyword:return", "keyword:end");
has(fish, "set -gx EDITOR vim", "variableName.definition:EDITOR");
not(fish, "set -gx EDITOR vim", "variableName.definition:vim");
has(fish, "for x in (ls); echo $x; end", "keyword:for", "variableName.definition:x", "keyword:in", "keyword:end");
has(fish, "echo 'it\\'s' # note", "string:'it\\'s'", "comment:# note");
has(fish, "switch $x\n  case '*'\n    and true\nend", "keyword:switch", "keyword:case", "keyword:and");
not(fish, "echo <<END\nend", "string:end");
assert.deepEqual(open(bash, 'echo "still $(open'), ['"', "("]);
assert.deepEqual(open(bash, "cat <<X\nstill"), ["X"]);

const before = Date.now();
colours(bash, 'if [ "$a" = "$(b "$c")" ]; then echo "${d:-e}" # f\n'.repeat(4000));
colours(bash, "$".repeat(20000) + "(".repeat(20000));
assert.ok(Date.now() - before < 4000, "long files stay quick");
console.log("shell: ok");
