// The editor's colours, and a reader for shell scripts: bash (sh and zsh too) and fish. CodeMirror has none for them without another package, so this
// small one is ours. It goes line by line and knows what colours need: comments, strings and here-documents over several lines, $variables, and which
// word stands where a command stands (`if` is a word of the language there, and an ordinary word after `echo`).
import { HighlightStyle, StreamLanguage } from "@codemirror/language";
import { tags as t } from "@lezer/highlight";

const QUIET = "color-mix(in srgb, var(--ink-faint) 40%, var(--ink-muted))";
/** The same colours as the code in her answers (app.css, .hljs-…), so they fit every theme. For every language in the editor. Each kind once: a second entry
    replaces the first. */
export const codeColours = HighlightStyle.define([
  { tag: [t.keyword, t.tagName, t.modifier], color: "var(--silk)" },
  { tag: [t.string, t.regexp, t.inserted, t.url, t.special(t.string)], color: "var(--mint)" },
  { tag: [t.number, t.bool, t.null, t.atom, t.escape], color: "var(--amber)" },
  { tag: [t.definition(t.variableName), t.function(t.variableName), t.function(t.definition(t.variableName)), t.propertyName, t.attributeName, t.className], color: "var(--ice)" },
  { tag: t.heading, color: "var(--ice)", fontWeight: "600" },
  { tag: [t.typeName, t.namespace, t.standard(t.variableName), t.special(t.variableName), t.macroName], color: "var(--rose)" },
  { tag: [t.monospace, t.literal], color: "var(--mint)" },                          // `code` in Markdown
  { tag: t.labelName, color: "var(--rose)" },
  { tag: [t.meta, t.contentSeparator], color: QUIET },
  { tag: t.quote, color: QUIET, fontStyle: "italic" },
  { tag: t.comment, color: QUIET, fontStyle: "italic" },
  { tag: t.emphasis, fontStyle: "italic" },
  { tag: t.strong, fontWeight: "600" },
  { tag: t.link, color: "var(--ice)", textDecoration: "underline" },
  { tag: t.strikethrough, textDecoration: "line-through" },
  { tag: [t.deleted, t.invalid], color: "var(--crit)" },
]);

const words = (text) => new Set(text.split(" "));
const BASH = {
  name: "shell",
  keywords: words("if then elif else fi for while until do done case esac select function time coproc { } ! [["),
  again: words("if then elif else while until do time coproc { !"),           // after these a command stands again
  builtins: words(". : [ alias bg bind break builtin caller cd command compgen complete compopt continue declare dirs disown echo enable eval exec exit export false fc fg getopts hash help "
    + "history jobs kill let local logout mapfile popd printf pushd pwd read readarray readonly return set setopt shift shopt source suspend test times trap true type typeset ulimit umask "
    + "unalias unset unsetopt wait"),
  names: words("declare export local readonly typeset"),                       // what comes after these is a name
};
const FISH = {
  name: "fish",
  keywords: words("if else for while function switch case begin end and or not break continue return time !"),
  again: words("if else while begin and or not time !"),
  builtins: words(". : [ abbr alias argparse bg bind block breakpoint builtin cd cdh command commandline complete contains count dirh dirs disown echo emit eval exec exit false fg "
    + "fish_add_path fish_config funced funcsave functions help history isatty jobs kill math nextd path popd prevd printf prompt_pwd pushd pwd random read realpath set set_color source "
    + "status string suspend test trap true type ulimit umask vared wait"),
  names: words("set"),
};
const VARIABLE = "variableName.special", NAME = "variableName.definition";

/** `${name:-${other}}`: up to the brace that ends it, or what there is of it on this line. */
function braces(stream) {
  let open = 0, next;
  while ((next = stream.next())) {
    if (next === "\\") stream.next();
    else if (next === "{") open += 1;
    else if (next === "}" && !(open -= 1)) return;
  }
}

function reader(lang) {
  const fish = lang === FISH;

  /** Something that begins with $, in a string or outside. */
  function dollar(stream, state) {
    stream.next();
    if (!fish && stream.match("((")) state.open.push("((");
    else if (stream.eat("(")) state.open.push("(");
    else if (!fish && stream.peek() === "{") { braces(stream); return VARIABLE; }
    else { stream.match(fish ? /^\$*\w+/ : /^(?:\w+|[@*#?$!-])/); return VARIABLE; }
    state.command = true;
    return "operator";
  }

  function string(stream, state, quote) {
    const plain = quote === "'" && !fish;                                       // in bash nothing is special between single quotes
    while (!stream.eol()) {
      const next = stream.peek();
      if (next === "\\" && !plain) { stream.next(); stream.next(); continue; }
      if (next === quote[quote.length - 1]) { stream.next(); state.open.pop(); return "string"; }
      if (quote === '"' && next === "$" && /^\$[\w({@*#?$!-]/.test(stream.string.slice(stream.pos))) {
        if (stream.pos > stream.start) return "string";
        return dollar(stream, state);
      }
      stream.next();
    }
    return "string";
  }

  function word(stream, state) {
    const all = stream.string, from = stream.pos, first = state.command;
    if (state.assigned && stream.string[stream.pos - 1] !== "=" && stream.match(/^\+?=/)) return "operator";
    if ((first || state.names) && !fish) {
      if (stream.match(/^[A-Za-z_]\w*(?:\[[^\]]*\])?(?=\+?=)/)) { state.command = false; state.assigned = true; return NAME; }
      if (first && stream.match(/^[^\s;|&<>()'"`$\\#=]+(?=\s*\(\s*\))/)) { state.command = false; return NAME; }
    }
    stream.match(/^(?:[^\s;|&<>()'"`$\\]|(?<=[^\s])#)+/) || stream.next();
    const text = all.slice(from, stream.pos);
    state.command = false;
    if (state.define) { state.define = false; return NAME; }
    if (first && lang.keywords.has(text)) {
      state.command = lang.again.has(text);
      state.define = text === "function" || text === "for" || text === "select";
      state.within = text === "for" || text === "select" || !fish && text === "case";
      return "keyword";
    }
    if (state.within && text === "in") { state.within = false; return "keyword"; }
    if (text === "]]" && !fish) return "keyword";
    if (first && lang.builtins.has(text)) { state.names = lang.names.has(text); return "variableName.standard"; }
    if (/^-{1,2}[A-Za-z?]/.test(text) && !first) return "attributeName";
    if (/^-?\d+(?:\.\d+)?$/.test(text)) return "number";
    if (state.names && /^[A-Za-z_]\w*$/.test(text)) { if (fish) state.names = false; return NAME; }
    return null;
  }

  return {
    name: lang.name,
    startState: () => ({ open: [], waiting: [], until: null, command: true, more: false, define: false, within: false, names: false, assigned: false, first: true }),
    blankLine(state) { state.more = state.first = false; },
    token(stream, state) {
      const inside = state.open[state.open.length - 1];
      if (stream.sol()) {
        if (state.first && stream.match(/^#!.*/)) { state.first = false; return "meta"; }
        state.first = false;
        if (!state.until && state.waiting.length && !/['"]$/.test(inside || "")) state.until = state.waiting.shift();
        if (state.until) {
          const line = stream.string;
          stream.skipToEnd();
          if ((state.until.tabs ? line.replace(/^\t+/, "") : line) !== state.until.word) return "string";
          state.until = state.waiting.shift() || null;
          return "keyword";
        }
        if (!state.more && !/['"]$/.test(inside || "")) { state.command = true; state.names = state.define = state.assigned = false; }
        state.more = false;
      }
      if (/['"]$/.test(inside || "")) return string(stream, state, inside);
      if (stream.eatSpace()) {
        if (state.assigned) { state.command = !state.names; state.assigned = false; }      // `A=1 command`
        return null;
      }
      const next = stream.peek(), before = stream.string[stream.pos - 1];
      if (next === "#" && inside !== "((" && (before === undefined || /[\s;&|()`]/.test(before))) { stream.skipToEnd(); return "comment"; }
      if (next === "\\") {
        stream.next();
        if (stream.eol()) state.more = true; else { stream.next(); state.command = false; }
        return "escape";
      }
      if (next === "'" || next === '"') { state.command = false; stream.next(); state.open.push(next); return string(stream, state, next); }
      if (next === "$") {
        if (!fish && /^\$['"]/.test(stream.string.slice(stream.pos))) {                     // $'a\n' has escapes, 'a' has none
          stream.next(); state.command = false;
          const quote = stream.next(); state.open.push(quote === "'" ? "$'" : '"');
          return string(stream, state, state.open[state.open.length - 1]);
        }
        state.command = false;
        return dollar(stream, state);
      }
      if (next === "`" && !fish) {
        stream.next();
        if (inside === "`") { state.open.pop(); state.command = false; } else { state.open.push("`"); state.command = true; }
        return "operator";
      }
      const here = !fish && inside !== "((" && stream.match(/^<<(-?)\s*(?:'([^']+)'|"([^"]+)"|\\?([A-Za-z_][\w.-]*))/);
      if (here) { state.waiting.push({ word: here[2] || here[3] || here[4], tabs: !!here[1] }); return "operator"; }
      if (/[<>]/.test(next) && !fish && stream.match(/^[<>]\(/)) { state.open.push("("); state.command = true; return "operator"; }
      if (stream.match(/^(?:&>>?|\d*(?:>>|>\||>\?|<<<|<>|[<>])(?:&(?:\d+|-))?)/)) return "operator";
      if (stream.match(/^(?:&&|\|\||;;&?|;&|\|&|[;|&])/)) { state.command = true; state.names = state.define = state.within = state.assigned = false; return "operator"; }
      if (next === "(") {
        stream.next();
        const list = before === "=";
        if (!fish && !list && state.command && !/^\([A-Za-z_]\w*\s+(?:["'$/\w]|-{1,2}[A-Za-z])/.test(stream.string.slice(stream.pos)) && stream.eat("(")) state.open.push("((");      // `((a + 1))`, but not `((gzip -c x) | y)`
        else { state.open.push("("); state.command = !list; }
        state.assigned = false;
        return "operator";
      }
      if (next === ")") {
        stream.next();
        if (inside === "((" && stream.eat(")") || inside === "(") { state.open.pop(); state.command = before === "("; }      // `name() {`: a command follows
        else if (inside !== "((") state.command = true;                                     // `pattern)` of a case: a command follows
        return "operator";
      }
      return word(stream, state);
    },
    languageData: { commentTokens: { line: "#" }, closeBrackets: { brackets: ["(", "[", "{", "'", '"', "`"].slice(0, fish ? 5 : 6) } },
  };
}

export const bash = StreamLanguage.define(reader(BASH));
export const fish = StreamLanguage.define(reader(FISH));
