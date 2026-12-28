// One right-click menu for every Cockpit module.
//
// A module marks anything clickable with `use:ctx={provider}`. The provider returns the real actions for that thing:
//   provider(event, target) -> [item, ...] | { title, items, text: false } | null
// An item is { label, run, hint?, danger?, disabled?, checked?, items? (a submenu) }, or { separator: true }.
// A right-click (or the Menu key / Shift+F10 on the focused element) gathers every provider from the clicked element up
// to the page: the nearest thing first, then what contains it (a row, then its list, then its module). Text actions
// (copy, cut, paste, ask Cerys) are added for selections and fields, and App adds the global section last.
// Shift+right-click still opens the webview's own menu.

const providers = new WeakMap();
let host = null;            // the ContextMenu component: { open(x, y, sections, returnFocus) }
let globalProvider = null;  // App: navigation, palette, lock…
let askProvider = null;     // App: hand text to Cerys's Repl
let notify = () => {};      // App's toast

/** Svelte action: `use:ctx={() => items}` (or an items array). */
export function ctx(node, provider) {
  providers.set(node, provider);
  node.setAttribute("data-ctx", "");
  return {
    update(next) { providers.set(node, next); },
    destroy() { providers.delete(node); },
  };
}

export function registerHost(next) { host = next; }
export function setGlobalMenu(provider) { globalProvider = provider; }
export function setAskCerys(fn) { askProvider = fn; }
export function setNotifier(fn) { notify = typeof fn === "function" ? fn : () => {}; }

/** Hand text to Cerys's Repl composer (quoted, never sent by itself). Modules use it for "Ask Cerys about…". */
export function askCerys(text) { if (askProvider) askProvider(String(text || "")); }
export const canAskCerys = () => !!askProvider;
/** A short toast, from anywhere. */
export function toast(message) { notify(message); }

// Delete (owner): everything that can be deleted has a "Delete…" in its menu. App registers the deleter
// (the gateway's data_delete, or the item's own older command), which also refreshes that module.
let deleter = null;
export function setDeleter(fn) { deleter = typeof fn === "function" ? fn : null; }

const short = (text, n = 70) => {
  const s = String(text ?? "").replace(/\s+/g, " ").trim();
  return s.length > n ? `${s.slice(0, n - 1)}…` : s;
};

/** Ask first, then delete one thing; says what happened either way. Resolves true when it was deleted. */
export async function deleteThing(what, id, { name = "this", detail = "", extra = {}, done, ask = true } = {}) {
  if (!deleter) return false;
  const label = short(name);
  const question = `Delete ${label}?${detail ? `\n\n${detail}` : ""}\n\nThis can't be undone.`;
  if (ask && !window.confirm(question)) return false;
  try {
    const result = await deleter(what, id, extra);
    notify(`Deleted ${label}`);
    if (typeof done === "function") done(result);
    return true;
  } catch (error) {
    notify(error?.message || `Couldn't delete ${label}`);
    return false;
  }
}

/** The menu item: `deleteItem("thinktank_idea", idea.id, { name: "the idea “…”", detail })`. */
export function deleteItem(what, id, options = {}) {
  const { label = "Delete…", disabled = false } = options;
  return { label, danger: true, disabled: disabled || !deleter, run: () => deleteThing(what, id, options) };
}

function resolve(provider, event, target) {
  try {
    const out = typeof provider === "function" ? provider(event, target) : provider;
    if (!out) return null;
    if (Array.isArray(out)) return { items: out };
    if (Array.isArray(out.items)) return out;
  } catch (error) {
    console.warn("context menu provider failed", error);
  }
  return null;
}

function clean(items) {
  const out = [];
  for (const item of items || []) {
    if (!item) continue;
    if (item.separator) {
      if (out.length && !out[out.length - 1].separator) out.push({ separator: true });
      continue;
    }
    if (item.items) {
      const sub = clean(item.items);
      if (!sub.length) continue;
      out.push({ ...item, items: sub });
    } else if (item.label && (typeof item.run === "function" || item.disabled)) {
      out.push(item);
    }
  }
  while (out.length && out[out.length - 1].separator) out.pop();
  return out;
}

function editableOf(target) {
  const el = target instanceof Element ? target.closest("input, textarea, [contenteditable='true'], [contenteditable='']") : null;
  if (!el) return null;
  if (el instanceof HTMLInputElement) {
    const kinds = ["text", "search", "url", "email", "tel", "password", "number", ""];
    if (!kinds.includes(el.type)) return null;
  }
  return el;
}

function fieldSelection(el) {
  if (el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement) {
    try {
      const start = el.selectionStart ?? 0;
      const end = el.selectionEnd ?? 0;
      return { start, end, text: el.value.slice(start, end) };
    } catch {
      return { start: 0, end: 0, text: "" };   // number inputs have no selection API
    }
  }
  return { start: 0, end: 0, text: String(window.getSelection?.() || "") };
}

export async function copyText(text, what = "Copied") {
  const value = String(text ?? "");
  try {
    await navigator.clipboard.writeText(value);
    notify(what);
    return true;
  } catch {
    // Older webviews: a hidden textarea and the legacy command.
    const area = document.createElement("textarea");
    area.value = value;
    area.setAttribute("readonly", "");
    area.style.cssText = "position:fixed;left:-9999px;top:0;opacity:0";
    document.body.appendChild(area);
    area.select();
    let ok = false;
    try { ok = document.execCommand("copy"); } catch { ok = false; }
    area.remove();
    notify(ok ? what : "Couldn't reach the clipboard here");
    return ok;
  }
}

function insertInto(el, text, start, end) {
  el.focus();
  if (el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement) {
    el.setRangeText(text, start, end, "end");
    el.dispatchEvent(new Event("input", { bubbles: true }));
  } else {
    document.execCommand("insertText", false, text);
  }
}

function textSection(target, event) {
  const field = editableOf(target);
  const items = [];
  if (field) {
    const sel = fieldSelection(field);
    const readOnly = field.readOnly || field.disabled || field.getAttribute?.("aria-readonly") === "true";
    const secret = field instanceof HTMLInputElement && field.type === "password";
    items.push({
      label: "Cut", hint: "Ctrl+X", disabled: !sel.text || readOnly || secret,
      run: async () => { if (await copyText(sel.text, "Cut")) insertInto(field, "", sel.start, sel.end); },
    });
    items.push({
      label: "Copy", hint: "Ctrl+C", disabled: !sel.text || secret,
      run: () => copyText(sel.text),
    });
    items.push({
      label: "Paste", hint: "Ctrl+V", disabled: readOnly,
      run: async () => {
        try {
          const clip = await navigator.clipboard.readText();
          insertInto(field, clip, sel.start, sel.end);
        } catch {
          field.focus();
          notify("Press Ctrl+V to paste here");
        }
      },
    });
    items.push({
      label: "Select all", hint: "Ctrl+A",
      run: () => {
        field.focus();
        if (typeof field.select === "function") field.select();
        else document.execCommand("selectAll");
      },
    });
    if (sel.text && askProvider && !secret) {
      items.push({ separator: true });
      items.push({ label: "Ask Cerys about the selection", run: () => askProvider(sel.text) });
    }
    return { title: "Text", items };
  }
  const range = window.getSelection?.();
  const under = range && !range.isCollapsed && target instanceof Node && range.containsNode(target, true);
  const selected = under ? String(range).trim() : "";
  if (selected) {
    items.push({ label: "Copy", hint: "Ctrl+C", run: () => copyText(selected) });
    if (askProvider) items.push({ label: "Ask Cerys about the selection", run: () => askProvider(selected) });
  }
  const link = target instanceof Element ? target.closest("a[href]") : null;
  if (link) {
    items.push({ label: "Copy link address", run: () => copyText(link.getAttribute("href") || "", "Link copied") });
  }
  return items.length ? { title: "Selection", items } : null;
}

/** Gather every section for a right-click on `target`: nearest thing first, then its containers, text, global. */
export function collect(target, event = null) {
  const sections = [];
  let allowText = true;
  for (let el = target instanceof Element ? target : target?.parentElement; el; el = el.parentElement) {
    if (!providers.has(el)) continue;
    const section = resolve(providers.get(el), event, target);
    if (!section) continue;
    if (section.text === false) allowText = false;
    const items = clean(section.items);
    if (items.length) sections.push({ title: section.title || "", items });
  }
  if (allowText) {
    // What's under the pointer comes first: the field's or the selection's text actions.
    const text = textSection(target, event);
    const items = text ? clean(text.items) : [];
    if (items.length) sections.unshift({ title: text.title, items });
  }
  if (globalProvider) {
    const section = resolve(globalProvider, event, target);
    const items = section ? clean(section.items) : [];
    if (items.length) sections.push({ title: section.title || "Cerys Desktop", items });
  }
  return sections;
}

/** Open the menu for an element (keyboard: the focused element), anchored at its box. */
export function openFor(el) {
  if (!host || !el) return false;
  const sections = collect(el, null);
  if (!sections.length) return false;
  const box = el.getBoundingClientRect();
  host.open(Math.round(box.left + Math.min(24, box.width / 2)), Math.round(box.top + Math.min(box.height, 28)),
    sections, el);
  return true;
}

/** The window-level handlers ContextMenu installs once. */
export function onContextMenu(event) {
  if (!host || event.shiftKey) return;           // Shift+right-click: the webview's own menu
  const sections = collect(event.target, event);
  event.preventDefault();
  if (!sections.length) return;
  host.open(event.clientX, event.clientY, sections, document.activeElement);
}

export function onMenuKey(event) {
  if (!host) return;
  if (event.key === "ContextMenu" || (event.key === "F10" && event.shiftKey)) {
    const el = document.activeElement && document.activeElement !== document.body ? document.activeElement : null;
    if (el && openFor(el)) event.preventDefault();
  }
}
