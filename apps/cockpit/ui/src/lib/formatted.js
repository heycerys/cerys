// A file as it is meant to look, beside its text: Markdown as a page, CSV and TSV as a table (components/FormattedView.svelte).
// Markdown goes through the reader her answers use (markdown.js): every letter is escaped, no HTML from a file is used as HTML, and no picture is
// fetched. READMEs often have a few HTML tags; plainer() turns the usual ones into Markdown first, so that they don't stand there as tags.
export const MAX_FORMATTED = 400_000;                   // letters
export const MAX_ROWS = 1000, MAX_COLUMNS = 60;

/** "page", "table" or "": how this kind of file can be shown. */
export const viewOf = (language) => ({ markdown: "page", csv: "table", tsv: "table" })[language] || "";

const TAGS = "a|abbr|article|aside|b|big|blockquote|br|caption|center|cite|code|dd|del|details|div|dl|dt|em|figcaption|figure|font|footer|h[1-6]|header|hr|i|img|ins|kbd|li|main|mark|nav|ol|p|"
  + "picture|pre|q|s|samp|section|small|source|span|strong|sub|summary|sup|svg|table|tbody|td|tfoot|th|thead|tr|tt|u|ul|video|wbr";
const TAG = new RegExp(`</?(?:${TAGS})(?:\\s(?:[^<>"']|"[^"]*"|'[^']*')*)?/?>`, "gi");
const attribute = (tag, name) => { const m = new RegExp(`\\s${name}\\s*=\\s*(?:"([^"]*)"|'([^']*)'|([^\\s>]+))`, "i").exec(tag); return m ? m[1] ?? m[2] ?? m[3] : ""; };
const ITSELF = /\[(`?)([^\]`\n]+)\1\]\(([^)\s]+)\)/g;                                      // [`docs/a.md`](docs/a.md): once is enough
const oneLine = (text) => text.replace(/\s+/g, " ").trim();

function tidyText(text) {
  return text
    .replace(/<!--[\s\S]*?-->/g, "")
    .replace(/<h([1-6])(?:\s[^>]*)?>([\s\S]*?)<\/h\1>/gi, (_, level, inside) => `\n\n${"#".repeat(Number(level))} ${oneLine(inside)}\n\n`)
    .replace(/<img\s[^>]*>/gi, (tag) => (attribute(tag, "alt") ? `*${oneLine(attribute(tag, "alt"))}*` : ""))
    .replace(/<a\s[^>]*>([\s\S]*?)<\/a>/gi, (tag, inside) => { const to = attribute(tag.slice(0, tag.indexOf(">") + 1), "href"); return /^https?:/.test(to) ? `[${oneLine(inside)}](${to})` : inside; })
    .replace(/<(b|strong)>([\s\S]*?)<\/\1>/gi, (_, _tag, inside) => `**${inside.trim()}**`)
    .replace(/<(i|em)>([\s\S]*?)<\/\1>/gi, (_, _tag, inside) => `*${inside.trim()}*`)
    .replace(/<(?:code|kbd|tt|samp)>([^`<]*)<\/(?:code|kbd|tt|samp)>/gi, "`$1`")
    .replace(/<summary>([\s\S]*?)<\/summary>/gi, (_, inside) => `\n\n**${oneLine(inside).replace(/\*\*/g, "")}**\n\n`)
    .replace(/<br\s*\/?>/gi, "  \n").replace(/<hr\s*\/?>/gi, "\n\n---\n\n").replace(/<li(?:\s[^>]*)?>/gi, "\n- ").replace(/<\/(?:p|div|ul|ol|table|tr|details|center)>/gi, "\n\n")
    .replace(TAG, "")
    .replace(/^(\s*>\s*)\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*$/gim, (_, quote, word) => `${quote}**${word[0].toUpperCase()}${word.slice(1).toLowerCase()}**  `)
    .replace(/\[([^\]\n]*)\]\(#[^)\s]*\)/g, "$1");                              // a jump inside the page
}

/** Markdown without the HTML around it. What stands in code stays letter for letter. */
export function plainer(source) {
  let text = String(source).replace(/\r\n?/g, "\n");
  const front = /^---\n([\s\S]*?)\n(?:---|\.\.\.)(?:\n|$)/.exec(text);
  let top = "";
  if (front && /^[\w"'-]+\s*:/m.test(front[1])) { top = `\`\`\`yaml\n${front[1]}\n\`\`\`\n\n`; text = text.slice(front[0].length); }
  // Code is set aside while the text around it is tidied, and put back after: a tag can begin before a piece of code and end behind it.
  const kept = [], aside = (code) => `\uE000${kept.push(code) - 1}\uE001`;
  text = text.replace(/[\uE000\uE001]/g, "")
    .replace(/^ *(`{3,}|~{3,})[^\n]*(?:\n[\s\S]*?(?:^ *\1[`~]*[ \t]*$|$(?![\s\S]))|$)/gm, aside)
    .replace(ITSELF, (all, tick, words, to) => (words === to ? `${tick}${words}${tick}` : all))
    .replace(/(`+)(?!`)[^\n]*?[^`\n]\1(?!`)/g, aside);
  return top + tidyText(text).replace(/\uE000(\d+)\uE001/g, (_, n) => kept[Number(n)]).replace(/\n{4,}/g, "\n\n\n");
}

/** The rows of a CSV or TSV: quotes, quotes in quotes, and line ends inside them. */
export function rowsOf(source, separator = ",") {
  const rows = [], text = String(source);
  let row = [], cell = "", quoted = false, total = 0;
  const line = () => { row.push(cell); cell = ""; if (row.length > 1 || row[0]) { total += 1; if (rows.length <= MAX_ROWS) rows.push(row.slice(0, MAX_COLUMNS)); } row = []; };
  for (let i = 0; i < text.length; i += 1) {
    const c = text[i];
    if (quoted) { if (c !== '"') cell += c; else if (text[i + 1] === '"') { cell += c; i += 1; } else quoted = false; }
    else if (c === '"' && !cell) quoted = true;
    else if (c === separator) { row.push(cell); cell = ""; }
    else if (c === "\n") line();
    else if (c !== "\r") cell += c;
  }
  if (cell || row.length) line();
  return { rows, total };
}
/** What stands between the cells: a tab in .tsv, and in .csv whatever the first line has most of (German Excel writes semicolons). */
export function separatorOf(language, source) {
  if (language === "tsv") return "\t";
  const first = String(source).split("\n", 1)[0].replace(/"[^"]*"/g, "");
  return [",", ";", "\t", "|"].map((c) => [first.split(c).length, c]).sort((a, b) => b[0] - a[0])[0][1];
}

const TABS = new Set(["makefile", "go", "gitconfig"]), FOUR = new Set("python rust java kotlin csharp c cpp php swift objectivec groovy scala powershell fish sql solidity toml perl".split(" "));
/** What one step to the right is in this file: what it uses already, else what is usual for its kind. A Makefile doesn't work with spaces. */
export function indentOf(language, source) {
  if (language === "makefile") return "\t";
  let tabs = 0, before = 0;
  const steps = new Map();
  for (const line of String(source).slice(0, 60_000).split("\n")) {
    if (!line.trim() || /^\s*[*#/]/.test(line)) continue;
    if (line[0] === "\t") { tabs += 1; continue; }
    const now = line.length - line.trimStart().length, step = now - before;
    if (step > 1 && step <= 8) steps.set(step, (steps.get(step) || 0) + 1);
    before = now;
  }
  const [width, times] = [...steps].sort((a, b) => b[1] - a[1])[0] || [0, 0];
  if (tabs > times && tabs) return "\t";
  if (times) return " ".repeat(width);
  return TABS.has(language) ? "\t" : " ".repeat(FOUR.has(language) ? 4 : 2);
}
/** Text to read, whose lines go on in the next one instead of off the page. */
export const isProse = (language) => ["markdown", "text", "asciidoc", "latex"].includes(language);
