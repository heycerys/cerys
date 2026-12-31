<script>
  import { onMount, onDestroy, tick } from "svelte";
  import { EditorState } from "@codemirror/state";
  import {
    EditorView, keymap, lineNumbers, highlightActiveLine,
    highlightActiveLineGutter, drawSelection, dropCursor,
  } from "@codemirror/view";
  import {
    defaultKeymap, history, historyKeymap, indentWithTab, selectAll, undo, redo,
  } from "@codemirror/commands";
  import { searchKeymap, highlightSelectionMatches, openSearchPanel, gotoLine } from "@codemirror/search";
  import {
    bracketMatching, indentOnInput, foldGutter, foldKeymap,
  } from "@codemirror/language";
  import {
    closeBrackets, closeBracketsKeymap, autocompletion, completionKeymap,
  } from "@codemirror/autocomplete";
  import { lintKeymap } from "@codemirror/lint";
  import { indentUnit } from "@codemirror/language";
  import { readerFor } from "../lib/languages.js";
  import { indentOf, isProse, viewOf } from "../lib/formatted.js";
  import FormattedView from "./FormattedView.svelte";
  import TerminalPane from "./TerminalPane.svelte";
  import { ctx, copyText, askCerys, toast } from "../lib/contextmenu.js";

  let {
    theme = "moonsilk",
    visible = true,
    onInfo = async () => ({}),
    onTree = async () => ({ entries: [] }),
    onRead = async () => ({ text: "" }),
    onWrite = async () => ({}),
    onMkdir = async () => ({}),
    onRename = async () => ({}),
    onDelete = async () => ({}),
    onFiles = async () => ({ files: [] }),
    onSearch = async () => ({ hits: [] }),
    onRoots = async () => ({ roots: [] }),
    onRootSet = async () => ({}),
    onPtyOpen = async () => ({}),
    onPtyInput = async () => ({}),
    onPtyResize = async () => ({}),
    onPtyClose = async () => ({}),
    onPtySink = () => {},
    onLocked = () => {},
  } = $props();

  let root = $state("");
  let rootName = $state("");
  let tree = $state({});
  let expanded = $state({});
  let treeError = $state("");
  let treeLoading = $state(false);
  let filter = $state("");
  let selectedDir = $state("");
  let newPath = $state("");
  let newKind = $state("file");
  let newOpen = $state(false);
  let newInput = $state(null);

  let files = $state([]);
  let active = $state(-1);
  let status = $state("");
  let saving = $state(false);
  let cursor = $state("1:1");
  let lineCount = $state(1);

  let renameState = $state(null);
  let actionError = $state("");

  let quickOpen = $state(false);
  let quickQuery = $state("");
  let quickList = $state([]);
  let quickIndex = $state(0);
  let quickInput = $state(null);

  // Project search (Ctrl+Shift+F). Literal, bounded, server-side.
  let searchOpen = $state(false);
  let searchQuery = $state("");
  let searchHits = $state([]);
  let searchBusy = $state(false);
  let searchError = $state("");
  let searchTruncated = $state(false);
  let searchScanned = $state(0);
  let searchInput = $state(null);
  let searchTimer = 0;

  // Root chooser. The server only offers confined roots; the UI never types
  // an arbitrary system path.
  let rootOpen = $state(false);
  let roots = $state([]);
  let rootError = $state("");
  let rootBusy = $state(false);

  let minimapEl = $state(null);
  let minimapFrame = 0;

  let sidebarOpen = $state(true);
  let terminalOpen = $state(false);
  let terminalSeen = $state(false);
  let terminalHeight = $state(240);
  let terminalRestart = $state(0);
  let terminalState = $state("idle");
  let terminalDetail = $state("");
  let resizeStart = null;

  let host = null;
  let view = null;

  const file = $derived(files[active] || null);
  const dirty = $derived(!!file && file.text !== file.original);
  const languageLabel = $derived(file?.language || "text");
  // Markdown as a page, a CSV as a table: for each open file, until it is closed.
  let formatted = $state({});
  const canFormat = $derived(!!viewOf(file?.language));
  const showsFormatted = $derived(canFormat && !!formatted[file.path]);
  function toggleFormatted() {
    if (!canFormat) return;
    formatted = { ...formatted, [file.path]: !formatted[file.path] };
    if (!formatted[file.path]) tick().then(() => { view?.requestMeasure(); view?.focus(); scheduleMinimap(); });
  }
  const crumbs = $derived(String(file?.path || "").split("/").filter(Boolean));

  $effect(() => {
    if (file && minimapEl) tick().then(scheduleMinimap);
  });

  function flatten(path, depth, out) {
    for (const entry of tree[path] || []) {
      out.push({ ...entry, depth });
      if (entry.type === "dir" && expanded[entry.path]) {
        flatten(entry.path, depth + 1, out);
      }
    }
    return out;
  }
  const rows = $derived(flatten("", 0, []));
  const visibleRows = $derived.by(() => {
    const needle = filter.trim().toLowerCase();
    if (!needle) return rows;
    return rows.filter((row) => row.path.toLowerCase().includes(needle));
  });
  const quickFiltered = $derived.by(() => {
    const needle = quickQuery.trim().toLowerCase();
    const list = needle
      ? quickList.filter((row) => row.path.toLowerCase().includes(needle))
      : quickList;
    return list.slice(0, 60);
  });

  const editorTheme = EditorView.theme({
    "&": {
      height: "100%",
      backgroundColor: "var(--base)",
      color: "var(--ink)",
      fontSize: "12.5px",
    },
    ".cm-scroller": {
      fontFamily: '"JetBrains Mono", "Cascadia Code", Menlo, Consolas, monospace',
      lineHeight: "1.55",
      overflow: "auto",
    },
    ".cm-content": { caretColor: "var(--silk)", padding: "10px 0" },
    ".cm-gutters": {
      backgroundColor: "var(--raised)",
      color: "var(--ink-ghost)",
      borderRight: "1px solid var(--line)",
    },
    ".cm-activeLine": {
      backgroundColor: "color-mix(in srgb, var(--silk) 7%, transparent)",
    },
    ".cm-activeLineGutter": {
      backgroundColor: "transparent",
      color: "var(--ink-muted)",
    },
    ".cm-selectionBackground, &.cm-focused .cm-selectionBackground, ::selection": {
      backgroundColor: "color-mix(in srgb, var(--silk) 28%, transparent)",
    },
    ".cm-cursor": { borderLeftColor: "var(--silk)" },
    ".cm-panels": { backgroundColor: "var(--raised)", color: "var(--ink)" },
    ".cm-tooltip": {
      backgroundColor: "var(--raised)",
      border: "1px solid var(--line-strong)",
    },
    ".cm-foldPlaceholder": {
      backgroundColor: "var(--overlay)",
      border: "1px solid var(--line-strong)",
      color: "var(--ink-muted)",
    },
  });

  function destroyEditor() {
    if (view) {
      view.destroy();
      view = null;
    }
  }

  function mountEditor(target) {
    destroyEditor();
    if (!host || !target) return;
    const state = EditorState.create({
      doc: target.text,
      extensions: [
        lineNumbers(),
        highlightActiveLineGutter(),
        highlightActiveLine(),
        history(),
        foldGutter(),
        drawSelection(),
        dropCursor(),
        indentOnInput(),
        bracketMatching(),
        closeBrackets(),
        highlightSelectionMatches(),
        autocompletion(),
        keymap.of([
          ...closeBracketsKeymap, ...defaultKeymap, ...searchKeymap,
          ...historyKeymap, ...foldKeymap, ...completionKeymap,
          ...lintKeymap, indentWithTab,
        ]),
        readerFor(target.language),
        indentUnit.of(indentOf(target.language, target.text)),
        isProse(target.language) ? EditorView.lineWrapping : [],
        EditorState.tabSize.of(4),
        EditorView.updateListener.of((update) => {
          if (update.docChanged) {
            const text = update.state.doc.toString();
            files = files.map((row, index) =>
              index === active ? { ...row, text } : row);
            lineCount = update.state.doc.lines;
          }
          if (update.selectionSet || update.docChanged) {
            const head = update.state.selection.main.head;
            const line = update.state.doc.lineAt(head);
            cursor = `${line.number}:${head - line.from + 1}`;
          }
          scheduleMinimap();
        }),
        editorTheme,
      ],
    });
    view = new EditorView({ state, parent: host });
    lineCount = state.doc.lines;
    scheduleMinimap();
    view.focus();
  }

  function scheduleMinimap() {
    if (minimapFrame) return;
    minimapFrame = requestAnimationFrame(() => {
      minimapFrame = 0;
      drawMinimap();
    });
  }

  function drawMinimap() {
    const canvas = minimapEl;
    const editor = view;
    if (!canvas || !editor) return;
    const rect = canvas.getBoundingClientRect();
    if (rect.width < 4 || rect.height < 4) return;
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.max(1, Math.floor(rect.width * dpr));
    canvas.height = Math.max(1, Math.floor(rect.height * dpr));
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, rect.width, rect.height);
    const doc = editor.state.doc;
    const lines = Math.max(1, doc.lines);
    const sample = Math.max(1, Math.floor(lines / 4000));
    const color = getComputedStyle(canvas).color || "rgba(160,170,190,.5)";
    let maxLen = 40;
    for (let n = 1; n <= lines; n += sample) {
      maxLen = Math.max(maxLen, Math.min(doc.line(n).text.length, 140));
    }
    ctx.fillStyle = color;
    ctx.globalAlpha = 0.38;
    const rowH = Math.max(1, rect.height / Math.min(lines, 4000));
    for (let n = 1; n <= lines; n += sample) {
      const len = Math.min(doc.line(n).text.trimEnd().length, 140);
      if (!len) continue;
      const y = ((n - 1) / lines) * rect.height;
      const w = Math.max(1, (len / maxLen) * (rect.width - 6));
      ctx.fillRect(2, y, w, Math.max(1, rowH * 0.8));
    }
    const fromLine = doc.lineAt(editor.viewport.from).number;
    const toLine = doc.lineAt(editor.viewport.to).number;
    const y1 = ((fromLine - 1) / lines) * rect.height;
    const y2 = Math.max(y1 + 3, (toLine / lines) * rect.height);
    const silk = getComputedStyle(document.documentElement)
      .getPropertyValue("--silk").trim() || "#c9b6f0";
    ctx.globalAlpha = 0.14;
    ctx.fillStyle = silk;
    ctx.fillRect(0, y1, rect.width, y2 - y1);
    ctx.globalAlpha = 0.5;
    ctx.strokeStyle = silk;
    ctx.strokeRect(0.5, y1 + 0.5, rect.width - 1, Math.max(2, y2 - y1 - 1));
    ctx.globalAlpha = 1;
  }

  function minimapClick(event) {
    if (!view) return;
    const canvas = minimapEl;
    if (!canvas) return;
    const rect = canvas.getBoundingClientRect();
    const ratio = Math.max(0, Math.min(1, (event.clientY - rect.top) / rect.height));
    const lineNo = Math.max(1, Math.min(view.state.doc.lines,
      Math.round(ratio * (view.state.doc.lines - 1)) + 1));
    const line = view.state.doc.line(lineNo);
    view.dispatch({
      selection: { anchor: line.from },
      effects: EditorView.scrollIntoView(line.from, { y: "center" }),
    });
    view.focus();
  }

  async function loadInfo() {
    try {
      const info = await onInfo();
      root = info.root || "";
      rootName = info.name || "";
    } catch (error) {
      treeError = error?.message || "Editor root unavailable";
    }
  }

  async function loadDir(path) {
    if (tree[path] !== undefined) return;
    try {
      treeLoading = true;
      const data = await onTree(path);
      tree = { ...tree, [path]: data.entries || [] };
      if (data.root) {
        root = data.root;
        rootName = root.split("/").filter(Boolean).pop() || root;
      }
    } catch (error) {
      treeError = error?.message || "Could not list the directory";
    } finally {
      treeLoading = false;
    }
  }

  async function refreshTree() {
    const keep = { ...expanded };
    tree = {};
    treeError = "";
    await loadDir("");
    for (const path of Object.keys(keep)) {
      if (path) await loadDir(path);
    }
    expanded = keep;
  }

  async function toggleDir(row) {
    selectedDir = row.path;
    if (expanded[row.path]) {
      const next = { ...expanded };
      delete next[row.path];
      expanded = next;
      return;
    }
    await loadDir(row.path);
    expanded = { ...expanded, [row.path]: true };
  }

  async function openFile(path) {
    const existing = files.findIndex((row) => row.path === path);
    if (existing >= 0) {
      active = existing;
      await tick();
      mountEditor(files[active]);
      return;
    }
    try {
      const data = await onRead(path);
      const name = data.path.split("/").pop() || data.path;
      files = [...files, {
        path: data.path,
        name,
        text: data.text,
        original: data.text,
        language: data.language || "text",
        mtime: data.mtime || 0,
        rev: data.rev ?? null,
      }];
      active = files.length - 1;
      status = `${data.path} · ${data.bytes} bytes`;
      await tick();
      mountEditor(files[active]);
    } catch (error) {
      actionError = error?.message || "Could not open the file";
    }
  }

  async function selectTab(index) {
    if (index === active) return;
    active = index;
    mountEditor(files[index]);
  }

  async function closeTab(index) {
    const row = files[index];
    if (!row) return;
    if (row.text !== row.original && !window.confirm(`Discard unsaved changes to ${row.path}?`)) {
      return;
    }
    const next = files.filter((_, i) => i !== index);
    files = next;
    if (!next.length) {
      active = -1;
      destroyEditor();
      return;
    }
    active = Math.max(0, Math.min(index, next.length - 1));
    await tick();
    mountEditor(files[active]);
  }

  async function save() {
    const row = file;
    if (!row || saving) return;
    saving = true;
    status = `Saving ${row.path}…`;
    try {
      // The text that was sent, not what is there when the answer comes: typing goes on meanwhile.
      const text = row.text;
      let result = await onWrite(row.path, text, row.rev);
      if (result.conflict) {
        if (!window.confirm(`${row.path}: ${result.conflict}.\n\nSave yours anyway and lose what is on disk? (Cancel keeps both: yours here, the other in the file.)`)) {
          status = `Not saved: ${result.conflict}`;
          return;
        }
        result = await onWrite(row.path, text, null);
      }
      files = files.map((item) => item.path === row.path
        ? { ...item, original: text, mtime: result.mtime || item.mtime, rev: result.rev ?? item.rev }
        : item);
      status = `Saved ${row.path} · ${result.bytes} bytes`;
    } catch (error) {
      actionError = error?.message || "Save failed";
    } finally {
      saving = false;
    }
  }

  function beginNew(kind) {
    newKind = kind;
    newOpen = true;
    newPath = selectedDir ? `${selectedDir}/` : "";
    tick().then(() => newInput?.focus());
  }

  async function createPath() {
    const path = newPath.trim();
    if (!path) return;
    try {
      if (newKind === "dir") {
        await onMkdir(path);
      } else {
        const made = await onWrite(path, "", "");
        if (made.conflict) throw new Error(made.conflict);
      }
      newOpen = false;
      newPath = "";
      await refreshTree();
      if (newKind === "file") await openFile(path);
      status = `Created ${path}${newKind === "dir" ? "/" : ""}`;
    } catch (error) {
      actionError = error?.message || "Could not create the path";
    }
  }

  // Right-click menus (the shared Cockpit menu): files and folders, tabs, the code, the tree and the bar.
  function newIn(dir, kind) {
    selectedDir = dir || "";
    beginNew(kind);
  }

  function parentOf(path) {
    return path.includes("/") ? path.slice(0, path.lastIndexOf("/")) : "";
  }

  function absolute(path) {
    return root ? `${root.replace(/\/$/, "")}/${path}` : path;
  }

  const rowMenu = (row) => () => ({
    title: row.type === "dir" ? `Folder · ${row.name}` : `File · ${row.name}`,
    items: [
      row.type === "dir"
        ? { label: expanded[row.path] ? "Collapse" : "Expand", run: () => toggleDir(row) }
        : { label: file?.path === row.path ? "Opened" : "Open", disabled: file?.path === row.path, run: () => openFile(row.path) },
      { label: "New file here…", run: () => newIn(row.type === "dir" ? row.path : parentOf(row.path), "file") },
      { label: "New folder here…", run: () => newIn(row.type === "dir" ? row.path : parentOf(row.path), "dir") },
      { separator: true },
      { label: "Copy path", run: () => copyText(absolute(row.path), "Path copied") },
      { label: "Copy relative path", run: () => copyText(row.path, "Relative path copied") },
      { label: "Copy name", run: () => copyText(row.name) },
      { label: `Ask Cerys about this ${row.type === "dir" ? "folder" : "file"}`,
        run: () => askCerys(`${row.type === "dir" ? "Folder" : "File"}: ${row.path}`) },
      { separator: true },
      { label: "Rename…", run: () => beginRename(row) },
      { label: "Delete…", danger: true, run: () => deleteRow(row) },
    ],
  });

  const treeMenu = () => ({
    title: "Files",
    items: [
      { label: "New file…", run: () => newIn("", "file") },
      { label: "New folder…", run: () => newIn("", "dir") },
      { label: "Refresh", run: refreshTree },
      { label: "Switch root…", run: showRoots },
      { label: "Copy root path", disabled: !root, run: () => copyText(root, "Path copied") },
    ],
  });

  const tabMenu = (row, index) => () => ({
    title: `Tab · ${row.name}`,
    items: [
      index === active && row.text !== row.original ? { label: "Save", hint: "Ctrl+S", run: save } : null,
      { label: "Close", run: () => closeTab(index) },
      files.length > 1 ? { label: "Close others", run: () => closeOthers(index) } : null,
      { label: "Close all", run: closeAll },
      { separator: true },
      { label: "Copy path", run: () => copyText(absolute(row.path), "Path copied") },
      { label: "Copy relative path", run: () => copyText(row.path, "Relative path copied") },
      { label: "Ask Cerys about this file", run: () => askCerys(`File: ${row.path}`) },
    ],
  });

  async function closeOthers(keep) {
    const path = files[keep]?.path;
    for (let index = files.length - 1; index >= 0; index -= 1) {
      if (files[index]?.path !== path) await closeTab(index);
    }
  }

  async function closeAll() {
    for (let index = files.length - 1; index >= 0; index -= 1) await closeTab(index);
  }

  function selectionText() {
    if (!view) return "";
    const { from, to } = view.state.selection.main;
    return view.state.sliceDoc(from, to);
  }

  function replaceSelection(textValue) {
    if (!view) return;
    view.focus();
    view.dispatch(view.state.replaceSelection(textValue));
  }

  const codeMenu = () => {
    if (!view || !file) return null;
    const selected = selectionText();
    return {
      title: `Code · ${file.name}`,
      text: false,                       // the editor's own cut/copy/paste, not the page's
      items: [
        { label: "Cut", hint: "Ctrl+X", disabled: !selected,
          run: async () => { if (await copyText(selected, "Cut")) replaceSelection(""); } },
        { label: "Copy", hint: "Ctrl+C", disabled: !selected, run: () => copyText(selected) },
        { label: "Paste", hint: "Ctrl+V", run: async () => {
          try { replaceSelection(await navigator.clipboard.readText()); }
          catch { view.focus(); toast("Press Ctrl+V to paste here"); }
        } },
        { label: "Select all", hint: "Ctrl+A", run: () => { view.focus(); selectAll(view); } },
        { label: "Undo", hint: "Ctrl+Z", run: () => { view.focus(); undo(view); } },
        { label: "Redo", hint: "Ctrl+Shift+Z", run: () => { view.focus(); redo(view); } },
        { separator: true },
        { label: "Find and replace", hint: "Ctrl+F", run: () => { view.focus(); openSearchPanel(view); } },
        { label: "Go to line…", hint: "Ctrl+Alt+G", run: () => { view.focus(); gotoLine(view); } },
        { label: "Save", hint: "Ctrl+S", disabled: !dirty, run: save },
        { separator: true },
        selected ? { label: "Ask Cerys about the selection", run: () => askCerys(`${file.path}:\n${selected}`) } : null,
        { label: "Ask Cerys about this file", run: () => askCerys(`File: ${file.path}`) },
        { label: "Copy path", run: () => copyText(absolute(file.path), "Path copied") },
      ],
    };
  };

  const barMenu = () => ({
    title: "Editor",
    items: [
      { label: sidebarOpen ? "Hide sidebar" : "Show sidebar", hint: "Ctrl+B", run: () => { sidebarOpen = !sidebarOpen; } },
      { label: "Quick open…", hint: "Ctrl+P", run: showQuickOpen },
      { label: "Search the project…", hint: "Ctrl+Shift+F", run: showSearch },
      { label: terminalOpen ? "Hide terminal" : "Show terminal", hint: "Ctrl+`", run: toggleTerminal },
      canFormat ? { label: showsFormatted ? "Show the text" : "Show it formatted", hint: "Ctrl+Shift+M", run: toggleFormatted } : null,
      file ? { label: "Save", hint: "Ctrl+S", disabled: !dirty, run: save } : null,
    ],
  });

  const terminalMenu = () => ({
    title: "Terminal",
    items: [
      { label: "Restart the shell", run: () => { terminalRestart += 1; } },
      { label: "Hide terminal", hint: "Ctrl+`", run: () => { terminalOpen = false; } },
    ],
  });

  function beginRename(row) {
    renameState = { path: row.path, value: row.name, isDir: row.type === "dir" };
  }

  async function applyRename() {
    const state = renameState;
    if (!state) return;
    const name = state.value.trim();
    if (!name || name === state.path.split("/").pop()) {
      renameState = null;
      return;
    }
    const parent = state.path.includes("/")
      ? state.path.slice(0, state.path.lastIndexOf("/")) : "";
    const to = parent ? `${parent}/${name}` : name;
    try {
      await onRename(state.path, to);
      files = files.map((row) => {
        if (row.path === state.path) {
          return { ...row, path: to, name: to.split("/").pop() };
        }
        if (state.isDir && row.path.startsWith(`${state.path}/`)) {
          const next = `${to}${row.path.slice(state.path.length)}`;
          return { ...row, path: next, name: next.split("/").pop() };
        }
        return row;
      });
      renameState = null;
      await refreshTree();
      status = `Renamed to ${to}`;
    } catch (error) {
      actionError = error?.message || "Rename failed";
    }
  }

  async function deleteRow(row) {
    if (!window.confirm(`Delete ${row.path}${row.type === "dir" ? "/ (recursive)" : ""}?`)) {
      return;
    }
    try {
      await onDelete(row.path, true);
      const next = files.filter((file) =>
        file.path !== row.path && !file.path.startsWith(`${row.path}/`));
      files = next;
      if (active >= next.length) active = next.length - 1;
      if (active >= 0) {
        await tick();
        mountEditor(files[active]);
      } else {
        destroyEditor();
      }
      await refreshTree();
      status = `Deleted ${row.path}`;
    } catch (error) {
      actionError = error?.message || "Delete failed";
    }
  }

  async function showQuickOpen() {
    quickOpen = true;
    quickQuery = "";
    quickIndex = 0;
    try {
      const data = await onFiles();
      quickList = data.files || [];
    } catch (error) {
      quickList = [];
    }
    tick().then(() => quickInput?.focus());
  }

  function runQuick() {
    const row = quickFiltered[quickIndex];
    if (!row) return;
    quickOpen = false;
    openFile(row.path);
  }

  function quickKey(event) {
    if (event.key === "Escape") {
      event.preventDefault();
      quickOpen = false;
    } else if (event.key === "ArrowDown") {
      event.preventDefault();
      quickIndex = Math.min(quickIndex + 1, Math.max(0, quickFiltered.length - 1));
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      quickIndex = Math.max(0, quickIndex - 1);
    } else if (event.key === "Enter") {
      event.preventDefault();
      runQuick();
    }
  }

  function showSearch() {
    searchOpen = true;
    searchError = "";
    searchHits = [];
    searchTruncated = false;
    searchScanned = 0;
    tick().then(() => searchInput?.focus());
  }

  function searchKey(event) {
    if (event.key === "Escape") {
      event.preventDefault();
      searchOpen = false;
    } else if (event.key === "Enter") {
      event.preventDefault();
      runSearch();
    }
  }

  function searchChanged() {
    clearTimeout(searchTimer);
    const query = searchQuery.trim();
    if (query.length < 2) {
      searchHits = [];
      searchError = "";
      searchTruncated = false;
      searchScanned = 0;
      return;
    }
    searchTimer = setTimeout(runSearch, 180);
  }

  async function runSearch() {
    const query = searchQuery.trim();
    if (query.length < 2) return;
    searchBusy = true;
    searchError = "";
    try {
      const data = await onSearch(query, 200);
      searchHits = data.hits || [];
      searchTruncated = Boolean(data.truncated);
      searchScanned = data.scanned_files || 0;
    } catch (error) {
      searchHits = [];
      searchError = error?.message || "Search failed";
    } finally {
      searchBusy = false;
    }
  }

  async function openHit(hit) {
    searchOpen = false;
    await openFile(hit.path);
    await tick();
    if (!view) return;
    const lineNo = Math.max(1, Math.min(view.state.doc.lines, hit.line || 1));
    const line = view.state.doc.line(lineNo);
    const column = Math.max(0, Math.min(line.length, (hit.column || 1) - 1));
    const position = line.from + column;
    view.dispatch({
      selection: { anchor: position },
      effects: EditorView.scrollIntoView(position, { y: "center" }),
    });
    view.focus();
  }

  async function showRoots() {
    rootOpen = true;
    rootError = "";
    rootBusy = true;
    try {
      const data = await onRoots();
      roots = data.roots || [];
    } catch (error) {
      roots = [];
      rootError = error?.message || "Could not list the editor roots";
    } finally {
      rootBusy = false;
    }
  }

  async function switchRoot(path) {
    if (path === root) {
      rootOpen = false;
      return;
    }
    if (files.some((row) => row.text !== row.original)
        && !window.confirm("Discard unsaved changes and switch the editor root?")) {
      return;
    }
    rootBusy = true;
    rootError = "";
    try {
      const info = await onRootSet(path);
      root = info.root || path;
      rootName = info.name || root.split("/").filter(Boolean).pop() || root;
      files = [];
      active = -1;
      tree = {};
      expanded = {};
      selectedDir = "";
      filter = "";
      destroyEditor();
      await loadDir("");
      rootOpen = false;
      status = `Root · ${root}`;
    } catch (error) {
      rootError = error?.message || "Could not switch the editor root";
    } finally {
      rootBusy = false;
    }
  }

  async function revealDir(path) {
    filter = "";
    const parts = String(path || "").split("/").filter(Boolean);
    let acc = "";
    for (const part of parts) {
      acc = acc ? `${acc}/${part}` : part;
      await loadDir(acc);
      expanded = { ...expanded, [acc]: true };
    }
    selectedDir = path;
  }

  function openCrumb(index) {
    if (index === crumbs.length - 1) {
      if (file) openFile(file.path);
      return;
    }
    revealDir(crumbs.slice(0, index + 1).join("/"));
  }

  function toggleTerminal() {
    terminalOpen = !terminalOpen;
    if (terminalOpen) terminalSeen = true;
  }

  function startResize(event) {
    event.preventDefault();
    resizeStart = { y: event.clientY, height: terminalHeight };
    window.addEventListener("pointermove", resizeMove);
    window.addEventListener("pointerup", resizeEnd);
    window.addEventListener("pointercancel", resizeEnd);
  }

  function resizeMove(event) {
    if (!resizeStart) return;
    const delta = resizeStart.y - event.clientY;
    terminalHeight = Math.max(120, Math.min(620, resizeStart.height + delta));
  }

  function resizeEnd() {
    resizeStart = null;
    window.removeEventListener("pointermove", resizeMove);
    window.removeEventListener("pointerup", resizeEnd);
    window.removeEventListener("pointercancel", resizeEnd);
  }

  function onKey(event) {
    if (!visible) return;
    const mod = event.metaKey || event.ctrlKey;
    const inTerminal = !!event.target?.closest?.(".xterm");
    if (mod && (event.key === "`" || event.code === "Backquote")) {
      event.preventDefault();
      toggleTerminal();
      return;
    }
    if (inTerminal) return;
    if (mod && event.key.toLowerCase() === "s") {
      event.preventDefault();
      save();
    } else if (mod && event.key.toLowerCase() === "p") {
      event.preventDefault();
      showQuickOpen();
    } else if (mod && event.shiftKey && event.key.toLowerCase() === "f") {
      event.preventDefault();
      showSearch();
    } else if (mod && event.shiftKey && event.key.toLowerCase() === "m") {
      event.preventDefault();
      toggleFormatted();
    } else if (mod && event.key.toLowerCase() === "b") {
      event.preventDefault();
      sidebarOpen = !sidebarOpen;
    } else if (event.key === "Escape") {
      renameState = null;
      searchOpen = false;
      if (!rootBusy) rootOpen = false;
    }
  }

  onMount(async () => {
    window.addEventListener("keydown", onKey);
    window.addEventListener("resize", scheduleMinimap);
    await loadInfo();
    await loadDir("");
  });

  onDestroy(() => {
    window.removeEventListener("keydown", onKey);
    window.removeEventListener("resize", scheduleMinimap);
    window.removeEventListener("pointermove", resizeMove);
    window.removeEventListener("pointerup", resizeEnd);
    window.removeEventListener("pointercancel", resizeEnd);
    clearTimeout(searchTimer);
    if (minimapFrame) cancelAnimationFrame(minimapFrame);
    destroyEditor();
  });
</script>

<section class="editor-shell" class:sidebar-closed={!sidebarOpen} aria-label="Editor">
  <aside class="editor-side">
    <div class="editor-side-head">
      <div>
        <button class="editor-root" title={`Switch editor root · ${root}`}
                onclick={showRoots}>
          {rootName || "workspace"} <span class="root-caret">⌄</span>
        </button>
        <div class="editor-path" title={root}>{root || "loading…"}</div>
      </div>
      <div class="side-actions">
        <button class="iconbtn" title="New file (in selected folder)"
                aria-label="New file" onclick={() => beginNew("file")}>＋</button>
        <button class="iconbtn" title="Refresh" aria-label="Refresh tree"
                onclick={refreshTree}>↻</button>
      </div>
    </div>

    <input class="editor-filter" bind:value={filter} placeholder="Filter files…"
           aria-label="Filter files">

    <div class="editor-tree" role="tree" use:ctx={treeMenu}>
      {#each visibleRows as row (row.path)}
        <button class="tree-row" class:dir={row.type === "dir"}
                class:open={row.type === "dir" && expanded[row.path]}
                class:active={file?.path === row.path}
                style={`padding-left:${6 + row.depth * 14}px`}
                onclick={() => row.type === "dir" ? toggleDir(row) : openFile(row.path)}
                use:ctx={rowMenu(row)}
                title={row.path}>
          <span class="tree-glyph">
            {#if row.type === "dir"}{expanded[row.path] ? "▾" : "▸"}{:else}·{/if}
          </span>
          <span class="tree-name">{row.name}</span>
        </button>
      {:else}
        <div class="tree-empty">
          {treeLoading ? "Reading…" : filter ? "No matches." : "No files here."}
        </div>
      {/each}
    </div>

    {#if treeError}
      <div class="tree-error">{treeError}</div>
    {/if}

    {#if newOpen}
      <div class="editor-new">
        <div class="new-kind">{newKind === "dir" ? "new folder" : "new file"}</div>
        <input class="editor-filter" bind:this={newInput} bind:value={newPath}
               placeholder={newKind === "dir" ? "folder/path" : "path/to/file.ext"}
               aria-label="New path"
               onkeydown={(event) => {
                 if (event.key === "Enter") { event.preventDefault(); createPath(); }
                 if (event.key === "Escape") { newOpen = false; }
               }}>
        <div class="editor-new-actions">
          <button class="btn sm" onclick={createPath} disabled={!newPath.trim()}>
            Create
          </button>
          <button class="btn sm ghost" onclick={() => { newOpen = false; }}>
            Cancel
          </button>
        </div>
      </div>
    {/if}

    <div class="editor-side-foot">
      <button class="btn sm ghost" onclick={() => beginNew("file")}>New file</button>
      <button class="btn sm ghost" onclick={() => beginNew("dir")}>New folder</button>
    </div>
  </aside>

  <div class="editor-main">
    <div class="editor-tabs">
      {#each files as row, index}
        <div class="editor-tab" class:active={index === active} use:ctx={tabMenu(row, index)}>
          <button class="tab-label" onclick={() => selectTab(index)} title={row.path}>
            {row.name}
            {#if row.text !== row.original}<span class="dirty" aria-label="unsaved">●</span>{/if}
          </button>
          <button class="tab-close" aria-label={`Close ${row.name}`}
                  onclick={() => closeTab(index)}>×</button>
        </div>
      {/each}
      {#if !files.length}
        <div class="editor-tab placeholder">no file open</div>
      {/if}
    </div>

    <div class="editor-bar" use:ctx={barMenu}>
      <button class="iconbtn" title="Toggle sidebar (Ctrl+B)"
              aria-label="Toggle sidebar" onclick={() => { sidebarOpen = !sidebarOpen; }}>☰</button>
      <button class="iconbtn" title="Quick open (Ctrl+P)"
              aria-label="Quick open" onclick={showQuickOpen}>⌕</button>
      <button class="iconbtn" title="Project search (Ctrl+Shift+F)"
              aria-label="Project search" onclick={showSearch}>⌕*</button>
      {#if crumbs.length}
        <nav class="editor-crumbs" aria-label="Breadcrumbs">
          <button class="crumb-root" onclick={() => revealDir("")}
                  title="Workspace root">{rootName || "root"}</button>
          {#each crumbs as part, index}
            <span class="crumb-sep">/</span>
            {#if index === crumbs.length - 1}
              <span class="crumb current" title={file?.path}>{part}</span>
            {:else}
              <button class="crumb" onclick={() => openCrumb(index)}
                      title={crumbs.slice(0, index + 1).join("/")}>{part}</button>
            {/if}
          {/each}
        </nav>
      {:else}
        <span class="editor-filepath" title={file?.path || ""}>Open a file from the tree</span>
      {/if}
      <span class="spacer"></span>
      {#if file}
        <span class="editor-lang">{languageLabel}</span>
        {#if canFormat}
          <button class="btn sm ghost" class:active={showsFormatted} aria-pressed={showsFormatted} title="As it is meant to look (Ctrl+Shift+M)" onclick={toggleFormatted}>Formatted</button>
        {/if}
        <button class="btn sm" onclick={save} disabled={saving || !dirty}>
          {saving ? "Saving…" : dirty ? "Save" : "Saved"}
        </button>
      {/if}
      <button class="btn sm ghost" class:active={terminalOpen}
              title="Toggle terminal (Ctrl+`)"
              onclick={toggleTerminal}>Terminal</button>
    </div>

    {#if actionError}
      <div class="editor-error" role="alert">
        {actionError}
        <button class="link" onclick={() => { actionError = ""; }}>dismiss</button>
      </div>
    {/if}

    <div class="editor-code">
      {#if showsFormatted}<FormattedView language={file.language} text={file.text} />{/if}
      <div class="editor-host" class:away={showsFormatted} bind:this={host} use:ctx={codeMenu}>
        {#if !file}
          <div class="editor-welcome">
            <div class="editor-welcome-mark">◇</div>
            <h2>Editor · native workspace</h2>
            <p>Open a file from the tree, or press <kbd>Ctrl</kbd>+<kbd>P</kbd>
               to jump to one. Files are edited under <code>{root || "…"}</code>.
               Use the integrated <strong>Terminal</strong> for a local shell at the
               workspace root.</p>
            <div class="editor-welcome-keys">
              <span><kbd>Ctrl</kbd>+<kbd>S</kbd> save</span>
              <span><kbd>Ctrl</kbd>+<kbd>P</kbd> quick open</span>
              <span><kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>F</kbd> search</span>
              <span><kbd>Ctrl</kbd>+<kbd>`</kbd> terminal</span>
              <span><kbd>Ctrl</kbd>+<kbd>B</kbd> sidebar</span>
            </div>
          </div>
        {/if}
      </div>
      {#if file && !showsFormatted}
        <canvas class="editor-minimap" bind:this={minimapEl}
                onclick={minimapClick} title="Document overview — click to scroll"
                aria-label="Document overview"></canvas>
      {/if}
    </div>

    {#if terminalSeen}
    <div class="editor-terminal" use:ctx={terminalMenu} class:hidden={!terminalOpen}
         style={terminalOpen ? `height:${terminalHeight}px` : ""}>
      <div class="term-grip" onpointerdown={startResize} role="separator"
           aria-label="Resize terminal"></div>
      <div class="term-head">
        <span class="term-title">Terminal</span>
        <span class="term-state" title={terminalDetail}>{terminalState}{terminalDetail ? ` · ${terminalDetail}` : ""}</span>
        <span class="spacer"></span>
        <button class="btn sm ghost" onclick={() => { terminalRestart += 1; }}>Restart</button>
        <button class="btn sm ghost" onclick={() => { terminalOpen = false; }}>Hide</button>
      </div>
      <div class="term-body">
        <TerminalPane active={terminalOpen} {theme} restartNonce={terminalRestart}
                      onOpen={onPtyOpen} onInput={onPtyInput} onResize={onPtyResize}
                      onClose={onPtyClose} onSink={onPtySink}
                      onState={(next, message) => { terminalState = next; terminalDetail = message || ""; }}
                      onLocked={onLocked} />
      </div>
    </div>
    {/if}

    <div class="editor-status">
      <span>{status || (file ? "ready" : "no file")}</span>
      <span class="spacer"></span>
      {#if dirty}<span class="warn">unsaved</span>{/if}
      <span>{lineCount} lines</span>
      <span>{cursor}</span>
      <span>{rootName}</span>
    </div>
  </div>
</section>

{#if renameState}
  <div class="editor-modal-backdrop" onclick={() => { renameState = null; }}>
    <div class="editor-modal" role="dialog" aria-label="Rename"
         onclick={(event) => event.stopPropagation()}>
      <h3>Rename {renameState.isDir ? "folder" : "file"}</h3>
      <input bind:value={renameState.value} aria-label="New name"
             onkeydown={(event) => {
               if (event.key === "Enter") { event.preventDefault(); applyRename(); }
               if (event.key === "Escape") renameState = null;
             }}>
      <div class="editor-modal-actions">
        <button class="btn sm ghost" onclick={() => { renameState = null; }}>Cancel</button>
        <button class="btn sm" onclick={applyRename}>Rename</button>
      </div>
    </div>
  </div>
{/if}

{#if quickOpen}
  <div class="editor-modal-backdrop" onclick={() => { quickOpen = false; }}>
    <div class="editor-palette" role="dialog" aria-label="Quick open"
         onclick={(event) => event.stopPropagation()}>
      <input bind:this={quickInput} bind:value={quickQuery}
             placeholder="Search files by path…" aria-label="Quick open query"
             onkeydown={quickKey}>
      <div class="editor-quick-list">
        {#each quickFiltered as row, index (row.path)}
          <button class="quick-row" class:active={index === quickIndex}
                  onmouseenter={() => { quickIndex = index; }}
                  onclick={() => { quickOpen = false; openFile(row.path); }}>
            <span class="quick-name">{row.name}</span>
            <span class="quick-path">{row.path}</span>
          </button>
        {:else}
          <div class="quick-empty">No matching files.</div>
        {/each}
      </div>
      <div class="quick-hint">↑↓ move · Enter open · Esc close</div>
    </div>
  </div>
{/if}

{#if rootOpen}
  <div class="editor-modal-backdrop" onclick={() => { if (!rootBusy) rootOpen = false; }}>
    <div class="editor-modal root-modal" role="dialog" aria-label="Editor root"
         onclick={(event) => event.stopPropagation()}>
      <h3>Editor root</h3>
      <p class="root-hint">
        A root is a directory tree, not an arbitrary path. The list contains the
        current root, the repository and the user's home directories.
      </p>
      {#if rootError}<div class="editor-root-error">{rootError}</div>{/if}
      <div class="root-list">
        {#each roots as row (row.path)}
          <button class="root-row" class:current={row.current}
                  onclick={() => switchRoot(row.path)} disabled={rootBusy}>
            <span class="root-name">{row.name}{#if row.current} · current{/if}</span>
            <span class="root-path">{row.path}</span>
          </button>
        {:else}
          <div class="quick-empty">{rootBusy ? "Reading roots…" : "No roots available."}</div>
        {/each}
      </div>
      <div class="editor-modal-actions">
        <button class="btn sm ghost" disabled={rootBusy}
                onclick={() => { rootOpen = false; }}>Cancel</button>
      </div>
    </div>
  </div>
{/if}

{#if searchOpen}
  <div class="editor-modal-backdrop" onclick={() => { searchOpen = false; }}>
    <div class="editor-palette search-palette" role="dialog" aria-label="Project search"
         onclick={(event) => event.stopPropagation()}>
      <input bind:this={searchInput} bind:value={searchQuery}
             oninput={searchChanged} onkeydown={searchKey}
             placeholder="Search project (literal, case-insensitive)…"
             aria-label="Project search query">
      <div class="search-meta">
        {#if searchBusy}
          Searching…
        {:else if searchError}
          {searchError}
        {:else if searchQuery.trim().length < 2}
          Type at least 2 characters.
        {:else}
          {searchHits.length} hits · {searchScanned} files{searchTruncated ? " · truncated" : ""}
        {/if}
      </div>
      <div class="editor-quick-list">
        {#each searchHits as hit, index (hit.path + ":" + hit.line + ":" + hit.column)}
          <button class="quick-row" onclick={() => openHit(hit)}>
            <span class="quick-name">{hit.path}:{hit.line}</span>
            <span class="quick-path">{hit.text || "(blank line)"}</span>
          </button>
        {:else}
          <div class="quick-empty">{searchBusy ? "Searching…" : "No matches."}</div>
        {/each}
      </div>
      <div class="quick-hint">Enter search · Esc close
        <button class="btn sm ghost search-close"
                onclick={() => { searchOpen = false; }}>Close</button>
      </div>
    </div>
  </div>
{/if}

<style>
  .editor-shell {
    display: flex;
    height: 100%;
    min-height: 0;
    background: var(--base);
    border: 1px solid var(--line);
    border-radius: 10px;
    overflow: hidden;
  }
  .editor-side {
    width: 260px;
    min-width: 210px;
    display: flex;
    flex-direction: column;
    border-right: 1px solid var(--line);
    background: color-mix(in srgb, var(--void) 45%, var(--base));
    min-height: 0;
  }
  .editor-shell.sidebar-closed .editor-side { display: none; }
  .editor-side-head {
    display: flex;
    align-items: flex-start;
    gap: 6px;
    padding: 10px 10px 4px;
  }
  .editor-side-head > div:first-child { min-width: 0; flex: 1; }
  .editor-root {
    display: flex;
    align-items: center;
    gap: 4px;
    border: 0;
    background: transparent;
    color: var(--ink);
    font-weight: 600;
    font-size: 12.5px;
    padding: 0;
    cursor: pointer;
    text-align: left;
    max-width: 100%;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .editor-root:hover { color: var(--silk-bright); }
  .root-caret { color: var(--ink-ghost); font-size: 11px; }
  .editor-path {
    color: var(--ink-faint); font-size: 10px; margin-top: 1px;
    overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  }
  .side-actions { display: flex; gap: 4px; }
  .side-actions .iconbtn { width: 26px; height: 26px; }
  .editor-filter {
    margin: 0 10px 6px;
    padding: 6px 8px;
    border-radius: 7px;
    border: 1px solid var(--line-strong);
    background: var(--raised);
    color: var(--ink);
    font-size: 11.5px;
    outline: none;
    width: calc(100% - 20px);
    box-sizing: border-box;
  }
  .editor-filter:focus { border-color: var(--silk); }
  .editor-tree {
    flex: 1;
    overflow: auto;
    padding: 2px 6px 8px;
    min-height: 0;
  }
  .tree-row {
    display: flex;
    align-items: center;
    gap: 5px;
    width: 100%;
    border: 0;
    background: transparent;
    color: var(--ink-muted);
    text-align: left;
    padding: 4px 6px;
    border-radius: 6px;
    font-size: 11.5px;
    cursor: pointer;
  }
  .tree-row:hover { background: var(--overlay); color: var(--ink); }
  .tree-row.active { background: color-mix(in srgb, var(--silk) 18%, transparent); color: var(--silk-bright); }
  .tree-row.dir { color: var(--ink); }
  .tree-row.dir.open { color: var(--silk-bright); }
  .tree-glyph { width: 10px; color: var(--ink-ghost); flex: none; }
  .tree-name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .tree-empty, .tree-error {
    padding: 8px 6px;
    font-size: 11px;
    color: var(--ink-faint);
  }
  .tree-error { color: var(--crit); }
  .editor-new {
    border-top: 1px solid var(--line);
    padding: 8px 10px;
  }
  .editor-new .editor-filter { margin: 0 0 6px; width: 100%; }
  .new-kind {
    font-size: 9.5px; letter-spacing: .09em; text-transform: uppercase;
    color: var(--ink-faint); margin-bottom: 4px;
  }
  .editor-new-actions { display: flex; gap: 6px; }
  .editor-side-foot {
    display: flex; gap: 6px; padding: 6px 10px 10px;
    border-top: 1px solid var(--line);
  }
  .editor-side-foot .btn { flex: 1; }
  .editor-main {
    flex: 1;
    display: flex;
    flex-direction: column;
    min-width: 0;
    min-height: 0;
  }
  .editor-tabs {
    display: flex;
    align-items: stretch;
    gap: 1px;
    overflow-x: auto;
    background: var(--void);
    border-bottom: 1px solid var(--line);
    min-height: 32px;
  }
  .editor-tab {
    display: flex;
    align-items: center;
    background: var(--base);
    border-right: 1px solid var(--line);
    max-width: 220px;
    flex: none;
  }
  .editor-tab.active { background: var(--raised); }
  .editor-tab.placeholder { color: var(--ink-faint); font-size: 11px; padding: 8px 10px; }
  .tab-label {
    border: 0;
    background: transparent;
    color: var(--ink-muted);
    font-size: 11.5px;
    padding: 7px 4px 7px 10px;
    cursor: pointer;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .editor-tab.active .tab-label { color: var(--ink); }
  .dirty { color: var(--amber); margin-left: 4px; }
  .tab-close {
    border: 0;
    background: transparent;
    color: var(--ink-faint);
    cursor: pointer;
    padding: 6px 8px;
    font-size: 13px;
    line-height: 1;
  }
  .tab-close:hover { color: var(--crit); }
  .editor-bar {
    display: flex;
    align-items: center;
    gap: 7px;
    padding: 5px 9px;
    border-bottom: 1px solid var(--line);
    font-size: 11px;
    color: var(--ink-faint);
    min-height: 34px;
  }
  .editor-bar .iconbtn { width: 26px; height: 26px; }
  .editor-filepath { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .editor-crumbs {
    display: flex;
    align-items: center;
    gap: 2px;
    min-width: 0;
    overflow: hidden;
    white-space: nowrap;
  }
  .editor-crumbs .crumb-root,
  .editor-crumbs .crumb {
    border: 0;
    background: transparent;
    color: var(--silk);
    font-size: 11px;
    padding: 2px 3px;
    border-radius: 4px;
    cursor: pointer;
    flex: none;
  }
  .editor-crumbs .crumb-root:hover,
  .editor-crumbs .crumb:hover { background: var(--overlay); }
  .editor-crumbs .crumb-sep { color: var(--ink-ghost); font-size: 10px; flex: none; }
  .editor-crumbs .crumb.current {
    color: var(--ink-muted);
    overflow: hidden;
    text-overflow: ellipsis;
    padding: 2px 3px;
  }
  .editor-bar .spacer, .editor-status .spacer { flex: 1; }
  .editor-lang { text-transform: uppercase; letter-spacing: .08em; font-size: 9.5px; color: var(--ink-ghost); }
  .editor-bar .btn.active { color: var(--silk); border-color: color-mix(in srgb, var(--silk) 44%, var(--line)); }
  .editor-error {
    display: flex; align-items: center; gap: 8px;
    padding: 6px 10px; font-size: 11px; color: var(--crit);
    background: color-mix(in srgb, var(--crit) 10%, transparent);
    border-bottom: 1px solid color-mix(in srgb, var(--crit) 30%, var(--line));
  }
  .editor-error .link { margin-left: auto; border: 0; background: transparent; color: var(--ink-muted); cursor: pointer; text-decoration: underline; }
  .editor-code { flex: 1; min-height: 0; position: relative; display: flex; }
  .editor-host { flex: 1; min-width: 0; min-height: 0; position: relative; }
  .editor-code :global(.cm-editor) { height: 100%; }
  .editor-code :global(.cm-scroller) { overflow: auto; }
  .editor-minimap {
    width: 58px;
    flex: none;
    height: 100%;
    cursor: pointer;
    border-left: 1px solid var(--line);
    background: var(--void);
    color: var(--ink-ghost);
    opacity: .92;
  }
  .editor-minimap:hover { opacity: 1; border-left-color: var(--line-strong); }
  .editor-welcome {
    position: absolute;
    inset: 0;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    text-align: center;
    padding: 24px;
    color: var(--ink-muted);
  }
  .editor-welcome-mark { font-size: 34px; color: var(--silk); opacity: .8; }
  .editor-welcome h2 { margin: 8px 0 6px; font-size: 16px; color: var(--ink); }
  .editor-welcome p { max-width: 480px; font-size: 12px; line-height: 1.6; }
  .editor-welcome code { color: var(--silk); }
  .editor-welcome-keys { display: flex; flex-wrap: wrap; justify-content: center; gap: 14px; margin-top: 12px; font-size: 10.5px; color: var(--ink-faint); }
  kbd {
    border: 1px solid var(--line-strong);
    border-radius: 4px;
    padding: 1px 4px;
    background: var(--raised);
    font-size: 9.5px;
  }
  .editor-terminal {
    display: flex;
    flex-direction: column;
    flex: 0 0 auto;
    min-height: 120px;
    border-top: 1px solid var(--line-strong);
    background: var(--void);
  }
  .editor-terminal.hidden { display: none; }
  .term-grip {
    height: 6px;
    cursor: ns-resize;
    background: transparent;
    flex: none;
  }
  .term-grip:hover { background: color-mix(in srgb, var(--silk) 30%, transparent); }
  .term-head {
    display: flex; align-items: center; gap: 8px;
    padding: 2px 10px 5px; font-size: 10.5px; color: var(--ink-faint);
  }
  .term-title { color: var(--ink); font-weight: 600; letter-spacing: .04em; text-transform: uppercase; font-size: 9.5px; }
  .term-state { color: var(--ink-ghost); }
  .term-head .spacer { flex: 1; }
  .term-body { flex: 1; min-height: 0; }
  .editor-status {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 5px 10px;
    border-top: 1px solid var(--line);
    font-size: 10.5px;
    color: var(--ink-faint);
    min-height: 24px;
  }
  .editor-status .warn { color: var(--amber); }
  .editor-modal-backdrop {
    position: fixed; inset: 0; z-index: 90;
    background: color-mix(in srgb, var(--void) 62%, transparent);
    display: flex; align-items: center; justify-content: center;
  }
  .editor-modal {
    width: min(420px, 92vw);
    background: var(--raised);
    border: 1px solid var(--line-strong);
    border-radius: 10px;
    padding: 14px;
    box-shadow: var(--shadow);
  }
  .editor-modal h3 { margin: 0 0 8px; font-size: 13px; }
  .editor-modal input {
    width: 100%; box-sizing: border-box; padding: 8px 9px;
    border-radius: 7px; border: 1px solid var(--line-strong);
    background: var(--base); color: var(--ink); outline: none;
  }
  .editor-modal input:focus { border-color: var(--silk); }
  .editor-modal-actions { display: flex; justify-content: flex-end; gap: 7px; margin-top: 10px; }
  .root-modal { width: min(560px, 94vw); }
  .root-hint { margin: 0 0 9px; font-size: 10.5px; color: var(--ink-faint); line-height: 1.5; }
  .root-list { max-height: 320px; overflow: auto; display: flex; flex-direction: column; gap: 4px; }
  .root-row {
    display: flex;
    flex-direction: column;
    gap: 2px;
    border: 1px solid var(--line);
    background: var(--base);
    color: var(--ink-muted);
    text-align: left;
    border-radius: 7px;
    padding: 7px 9px;
    cursor: pointer;
  }
  .root-row:hover { border-color: var(--line-strong); color: var(--ink); }
  .root-row.current { border-color: color-mix(in srgb, var(--silk) 45%, var(--line)); }
  .root-name { font-size: 12px; color: var(--ink); }
  .root-path {
    font-size: 10px;
    color: var(--ink-ghost);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .editor-root-error {
    margin-bottom: 8px;
    color: var(--crit);
    font-size: 11px;
  }
  .search-palette { width: min(760px, 94vw); }
  .search-meta {
    padding: 5px 11px;
    border-bottom: 1px solid var(--line);
    color: var(--ink-faint);
    font-size: 10.5px;
  }
  .editor-palette {
    width: min(620px, 92vw);
    background: var(--raised);
    border: 1px solid var(--line-strong);
    border-radius: 10px;
    box-shadow: var(--shadow);
    overflow: hidden;
  }
  .editor-palette > input {
    width: 100%; box-sizing: border-box; padding: 11px 13px;
    border: 0; border-bottom: 1px solid var(--line);
    background: var(--base); color: var(--ink); outline: none; font-size: 12.5px;
  }
  .editor-quick-list { max-height: 330px; overflow: auto; padding: 5px; }
  .quick-row {
    display: flex; align-items: baseline; gap: 10px; width: 100%;
    border: 0; background: transparent; color: var(--ink-muted);
    text-align: left; padding: 6px 8px; border-radius: 6px; font-size: 11.5px;
  }
  .quick-row.active { background: color-mix(in srgb, var(--silk) 16%, transparent); color: var(--ink); }
  .quick-name { color: var(--ink); }
  .quick-path { margin-left: auto; color: var(--ink-ghost); font-size: 10px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .quick-empty { padding: 12px; color: var(--ink-faint); font-size: 11px; }
  .quick-hint { padding: 6px 10px; border-top: 1px solid var(--line); font-size: 10px; color: var(--ink-ghost); }
  .quick-hint { display: flex; align-items: center; gap: 8px; }
  .quick-hint .search-close { margin-left: auto; }
  .editor-host.away { display: none; }
</style>
