// The editor's colours for each kind of file. editor_data.py says what a file is; readerFor() gives what colours it:
//   - a reader of CodeMirror's or our own (shell.js), which also knows how to fold and indent,
//   - or, for everything else, highlight.js: the same one, with the same colours, that the code in her answers has. It is loaded when the first
//     such file is opened, and it comes with the app: nothing is fetched.
import { EditorState, Prec, StateEffect, StateField } from "@codemirror/state";
import { Decoration, EditorView, ViewPlugin } from "@codemirror/view";
import { HighlightStyle, syntaxHighlighting, syntaxTree } from "@codemirror/language";
import { styleTags, tags as t } from "@lezer/highlight";
import { javascript } from "@codemirror/lang-javascript";
import { python } from "@codemirror/lang-python";
import { json } from "@codemirror/lang-json";
import { markdown, markdownLanguage } from "@codemirror/lang-markdown";
import { html } from "@codemirror/lang-html";
import { css } from "@codemirror/lang-css";
import { rust } from "@codemirror/lang-rust";
import { cpp } from "@codemirror/lang-cpp";
import { sql } from "@codemirror/lang-sql";
import { yaml, yamlLanguage } from "@codemirror/lang-yaml";
import { bash, codeColours, fish } from "./shell.js";
import "./words.js";

const READERS = {
  javascript: () => javascript(), jsx: () => javascript({ jsx: true }), typescript: () => javascript({ typescript: true }), tsx: () => javascript({ typescript: true, jsx: true }),
  python: () => python(), json: () => json(), html: () => html(), css: () => css(), rust: () => rust(), c: () => cpp(), cpp: () => cpp(), sql: () => sql(),
  yaml: () => [yaml(), yamlValues], markdown: () => [markdown({ base: markdownLanguage, codeLanguages: block, extensions: [marks] }), sizes],
  shell: () => bash, fish: () => fish,
};

// ---- Markdown: tables and task lists too, bullets that show, and the code in a block in its own colours ----
const marks = { props: [styleTags({ ListMark: t.atom })] };
const sizes = syntaxHighlighting(HighlightStyle.define([{ tag: t.heading1, fontSize: "1.45em" }, { tag: t.heading2, fontSize: "1.25em" }, { tag: t.heading3, fontSize: "1.1em" }], { scope: markdownLanguage }));
const SHORT = { js: "javascript", mjs: "javascript", node: "javascript", ts: "typescript", py: "python", python3: "python", sh: "shell", bash: "shell", zsh: "shell", console: "shell",
  htm: "html", svelte: "html", vue: "html", xml: "html", scss: "css", rs: "rust", h: "c", "c++": "cpp", yml: "yaml", jsonc: "json", jsonl: "json", postgresql: "sql", sqlite: "sql" };
function block(info) {
  const name = info.trim().toLowerCase().split(/[\s{,:]/)[0], language = SHORT[name] || name;
  if (!Object.hasOwn(READERS, language) || language === "markdown") return null;
  const reader = READERS[language]();
  return (Array.isArray(reader) ? reader[0] : reader).language || reader;
}

// ---- YAML: its reader gives every plain value the same name. Here a word is a string, and a number or `true` is what it is ----
const PLAIN = /^(?:true|false|yes|no|on|off|null|~|[-+]?(?:\d[\d_]*(?:\.\d+)?(?:[eE][-+]?\d+)?|0x[\da-fA-F]+|\.inf|\.nan))$/i;
const literal = Decoration.mark({ class: "hljs-literal" });
const yamlValues = [
  syntaxHighlighting(HighlightStyle.define([{ tag: t.content, color: "var(--mint)" }], { scope: yamlLanguage })),
  Prec.highest(ViewPlugin.fromClass(class {               // inside the colour that the reader gives: that one is "high"
    constructor(view) { this.decorations = this.look(view); }
    update(u) { if (u.docChanged || u.viewportChanged || syntaxTree(u.startState) !== syntaxTree(u.state)) this.decorations = this.look(u.view); }
    look({ state, visibleRanges }) {
      const found = [];
      for (const { from, to } of visibleRanges) {
        syntaxTree(state).iterate({ from, to, enter: (n) => {
          if (n.name === "Literal" && n.node.parent?.name !== "Key" && n.to - n.from < 40 && PLAIN.test(state.sliceDoc(n.from, n.to))) found.push(literal.range(n.from, n.to));
        } });
      }
      return Decoration.set(found, true);
    }
  }, { decorations: (plugin) => plugin.decorations })),
];

// ---- everything else: highlight.js ----
const MAX_PAINTED = 1_000_000;                          // letters; a longer file has colours up to there
const WAIT_MS = 120;                                    // after the last key
let hljs = null, loading = null;
const load = () => (loading ??= import("./colours.js").then((module) => { hljs = module.default; }).catch(() => { loading = null; }));

/** [from, to, classes] for each piece that has a colour, the outer one before what is in it; none when highlight.js doesn't have the language. */
export function pieces(engine, language, code) {
  if (!engine?.getLanguage(language)) return [];
  let tree;
  try { tree = globalThis.CerysWords.colours(engine.highlight(code, { language, ignoreIllegals: true }).value, code); } catch { return []; }
  const out = [];
  let at = 0;
  const walk = (nodes) => {
    for (const node of nodes) {
      if (typeof node === "string") { at += node.length; continue; }
      const piece = [at, at, node[0]];
      out.push(piece);
      walk(node[1]);
      piece[1] = at;
    }
  };
  walk(tree || []);
  return out.filter(([from, to]) => to > from);
}

const paint = StateEffect.define();
const painted = StateField.define({
  create: () => Decoration.none,
  update(now, change) {
    now = now.map(change.changes);                      // while one types, the colours move along
    for (const effect of change.effects) if (effect.is(paint)) now = effect.value;
    return now;
  },
  provide: (field) => EditorView.decorations.from(field),
});
const painter = (language) => ViewPlugin.fromClass(class {
  constructor(view) { this.view = view; load().then(() => this.paint()); }
  update(change) {
    if (!change.docChanged) return;
    clearTimeout(this.timer);
    this.timer = setTimeout(() => this.paint(), WAIT_MS);
  }
  paint() {
    if (this.gone || !hljs) return;
    const code = this.view.state.sliceDoc(0, MAX_PAINTED);
    this.view.dispatch({ effects: paint.of(Decoration.set(pieces(hljs, language, code).map(([from, to, name]) => Decoration.mark({ class: name }).range(from, to)), true)) });
  }
  destroy() { this.gone = true; clearTimeout(this.timer); }
});

// How a line becomes a comment (Ctrl+/) where highlight.js does the colours.
const LINE = {
  "#": "toml ini nim ruby perl r makefile cmake dockerfile nix graphql elixir julia tcl awk powershell properties nginx apache yaml crystal",
  "//": "go java kotlin swift php csharp dart scala scss less groovy gradle protobuf glsl objectivec fsharp typescript solidity",
  "--": "lua haskell elm ada vhdl", "%": "latex erlang matlab", ";": "lisp clojure scheme x86asm", '"': "vim",
};
const comment = (language) => Object.keys(LINE).find((sign) => LINE[sign].split(" ").includes(language));

/** What makes an editor for this kind of file show colours. */
export function readerFor(language) {
  if (!language || language === "text") return [];
  if (Object.hasOwn(READERS, language)) return [syntaxHighlighting(codeColours), READERS[language]()];
  const line = comment(language);
  return [painted, painter(language), line ? EditorState.languageData.of(() => [{ commentTokens: { line } }]) : []];
}
export const hasReader = (language) => Object.hasOwn(READERS, language);
