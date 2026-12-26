// Her words as HTML for the Repl, /btw and the Planner's notes. words.js (the same file as on the phone) reads the Markdown; here every piece of text
// is escaped, and the only tags are the ones written below: no HTML of hers, no pictures from an address, no links that open by themselves.
import "./words.js";

const W = globalThis.CerysWords;

function esc(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

// ---- colours: highlight.js, loaded when the first code block with a language comes ----
let hljs = null;
let loading = null;
const painted = new Map();            // code already coloured, the newest MAX_PAINTED (in memory only)
const MAX_PAINTED = 80;

function spans(tree) {
  return tree.map((node) => (typeof node === "string" ? esc(node) : `<span class="${esc(node[0])}">${spans(node[1])}</span>`)).join("");
}

/** The code as escaped HTML with highlight.js's scopes, or just escaped when there is no grammar for it. */
function colour(lang, code) {
  if (!lang || !hljs || !code) return esc(code);
  const key = `${lang}\n${code}`;
  let html = painted.get(key);
  if (html === undefined) {
    const tree = W.colour(hljs, lang, code);
    html = tree ? spans(tree) : esc(code);
    if (painted.size >= MAX_PAINTED) painted.delete(painted.keys().next().value);
    painted.set(key, html);
  }
  return html;
}

export function loadColours() {
  loading ??= import("./colours.js").then((module) => {
    hljs = module.default;
    if (typeof document === "undefined") return;
    // What was drawn before it came.
    for (const code of document.querySelectorAll(".md-code-block[data-lang] code")) {
      if (!code.childElementCount) code.innerHTML = colour(code.closest(".md-code-block").dataset.lang, code.textContent);
    }
  }).catch(() => { loading = null; });
  return loading;
}

// ---- blocks ----
function inline(nodes) {
  return nodes.map((n) => {
    switch (n.t) {
      case "text": return esc(n.s);
      case "code": return `<code>${esc(n.s)}</code>`;
      case "br": return "<br>";
      case "cue": return `<em class="md-cue">${esc(n.s)}</em>`;
      case "a": {
        const host = n.bare || W.textOf(n.c).toLowerCase().includes(n.host) ? "" : ` <span class="md-host">${esc(n.host)}</span>`;
        return `<span class="md-link" title="${esc(n.href)}">${inline(n.c)}</span>${host}`;
      }
      default: { const tag = { b: "strong", i: "em", s: "del" }[n.t]; return `<${tag}>${inline(n.c)}</${tag}>`; }
    }
  }).join("");
}

function codeBlock(b) {
  const lines = W.lineCount(b.s);
  const long = lines > W.FOLD_OVER;
  let code;
  if (b.live && b.open) {                                     // still being written: colours up to the last whole line
    const at = b.s.lastIndexOf("\n") + 1;
    code = colour(b.lang, b.s.slice(0, at)) + esc(b.s.slice(at));
  } else code = colour(b.lang, b.s);
  if (b.lang && !hljs) loadColours();
  return `<div class="md-code-block${long ? " folded" : ""}"${b.lang ? ` data-lang="${esc(b.lang)}"` : ""}>` +
    `<div class="md-code-head"><span class="md-code-lang">${esc(b.lang || "code")}</span>` +
    (b.live && b.open ? "" : `<button type="button" class="md-code-copy" title="Copy this code">Copy</button>`) + `</div>` +
    `<pre><code spellcheck="false">${code}</code></pre>` +
    (long ? `<button type="button" class="md-code-more" aria-expanded="false" data-lines="${lines}">Show all ${lines} lines</button>` : "") + `</div>`;
}

function block(b, tip = "") {
  const inside = (list) => list.map((c, k) => block(c, k === list.length - 1 ? tip : "")).join("");
  switch (b.t) {
    case "h": return `<h${b.n}>${inline(b.c)}${tip}</h${b.n}>`;
    case "hr": return `<hr>${tip}`;
    case "code": return codeBlock(b) + tip;
    case "quote": return `<blockquote>${inside(b.c)}</blockquote>`;
    case "ul": case "ol": {
      const items = b.items.map((it, k) => {
        const end = k === b.items.length - 1 ? tip : "";
        const box = it.task === null ? "" : `<span class="md-box${it.task ? " ticked" : ""}" role="img" aria-label="${it.task ? "Done:" : "To do:"}"></span>`;
        // One paragraph is just the item's words; more of them keep their gaps.
        const body = it.c.map((c, n) => { const t = n === it.c.length - 1 ? end : ""; return c.t === "p" && n === 0 ? inline(c.c) + t : block(c, t); }).join("") || end;
        return `<li${box ? ' class="md-task"' : ""}>${box}${body}</li>`;
      }).join("");
      return b.t === "ol" ? `<ol${b.start === 1 ? "" : ` start="${Number(b.start)}"`}>${items}</ol>` : `<ul>${items}</ul>`;
    }
    case "table": {
      const align = (k) => (b.align[k] ? ` style="text-align:${b.align[k]}"` : "");
      const row = (cells, tag) => `<tr>${cells.map((c, k) => `<${tag}${align(k)}>${inline(c)}</${tag}>`).join("")}</tr>`;
      return `<div class="md-table-wrap"><table><thead>${row(b.head, "th")}</thead><tbody>${b.rows.map((r) => row(r, "td")).join("")}</tbody></table></div>${tip}`;
    }
    default: return `<p>${inline(b.c)}${tip}</p>`;
  }
}

/** One piece of HTML per block. `reader` (new WordsReader()) for an answer that is still arriving: only its last blocks are read again. */
export function renderBlocks(source, { reader = null, live = false, tip = "" } = {}) {
  const blocks = reader ? reader.read(String(source ?? ""), live) : W.parse(source, live);
  return blocks.map((b, k) => block(b, live && k === blocks.length - 1 ? tip : ""));
}

export function renderMarkdown(source) {
  return renderBlocks(source).join("");
}

export const WordsReader = W.Reader;
export const withoutCues = W.withoutCues;
export const sizeWords = W.size;

/** The buttons on code blocks, wherever they are drawn. `copy(text, what)` does the copying. Returns a function that takes it away again. */
export function codeButtons(copy, root = document) {
  const click = (event) => {
    const button = event.target?.closest?.(".md-code-copy, .md-code-more");
    const box = button?.closest(".md-code-block");
    if (!box) return;
    event.preventDefault();
    if (button.classList.contains("md-code-copy")) { copy(box.querySelector("pre code").textContent, "Code copied"); return; }
    const open = !box.classList.toggle("folded");
    button.setAttribute("aria-expanded", String(open));
    button.textContent = open ? "Show less" : `Show all ${Number(button.dataset.lines)} lines`;
  };
  root.addEventListener("click", click);
  return () => root.removeEventListener("click", click);
}
