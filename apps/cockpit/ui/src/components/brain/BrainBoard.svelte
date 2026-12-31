<script>
  // The sketchboard: a semi-translucent window over her brain to write and draw together.
  // It saves to one owner-only file through brain_control (brain_board_*); nothing reaches her until Send, which
  // shows her the text and the drawing (as a picture) in her chat. Her answer is written back here.
  import Words from "../Words.svelte";
  import { onMount, tick } from "svelte";
  import { ctx, copyText, askCerys, toast } from "../../lib/contextmenu.js";

  let {
    open = false,
    onCommand = async () => ({}),
    onClose = () => {},
    onStrokes = () => {},
    onBecome = () => {},
    onSink = () => {},
  } = $props();

  const W = 1000;
  const H = 640;
  const COLORS = [
    ["#e3d6ff", "Silk"], ["#9ccfd8", "Ice"], ["#93d9b8", "Mint"], ["#e8c07d", "Amber"], ["#ee8fa8", "Rose"],
  ];

  let text = $state("");
  let strokes = $state.raw([]);     // raw: a stroke's points are pushed in place while drawing
  let thread = $state([]);
  let tool = $state("pen");
  let color = $state(COLORS[0][0]);
  let width = $state(3);
  let includeDrawing = $state(true);
  let sending = $state(false);
  let status = $state("");
  let error = $state("");
  let collapsed = $state(false);
  let showThread = $state(false);
  let loaded = $state(false);
  let pos = $state({ x: null, y: null });
  let canvas = $state(null);
  let panel = $state(null);
  let threadEl = $state(null);
  let drawing = null;
  let saveTimer = null;
  let dirty = false;
  let drag = null;

  const lastReply = $derived([...thread].reverse().find((item) => item.who === "cerys") || null);
  const hasSketch = $derived(strokes.some((s) => !s.e));
  const canSend = $derived(!sending && (!!text.trim() || (includeDrawing && hasSketch)));

  function prefsLoad() {
    try {
      const saved = JSON.parse(localStorage.getItem("app.brain.board") || "{}");
      if (typeof saved.collapsed === "boolean") collapsed = saved.collapsed;
      if (Number.isFinite(saved.x) && Number.isFinite(saved.y)) pos = { x: saved.x, y: saved.y };
    } catch { /* a private window or blocked storage: defaults are fine */ }
  }

  function prefsSave() {
    try {
      localStorage.setItem("app.brain.board", JSON.stringify({ collapsed, x: pos.x, y: pos.y }));
    } catch { /* not kept: fine */ }
  }

  let opening = null;         // the saved board, while it is being read

  function load() {
    return (opening ??= read().finally(() => { opening = null; }));
  }

  async function read() {
    if (loaded) return;
    try {
      const r = await onCommand({ type: "brain_board" });
      // What was written or drawn in the meantime stays, below what was there.
      text = [r?.board?.text, text].filter(Boolean).join("\n");
      strokes = [...(r?.board?.strokes || []), ...strokes];
      thread = r?.board?.thread || [];
      sending = !!r?.sending;
      loaded = true;
      if (dirty) scheduleSave();
      onStrokes(strokes);
      await tick();
      redraw();
    } catch (err) {
      error = err?.message || "The board isn't available";
    }
  }

  function scheduleSave(what = {}) {
    dirty = true;
    status = "";
    clearTimeout(saveTimer);
    saveTimer = setTimeout(() => save(what), 700);
  }

  async function save() {
    if (!dirty) return;
    if (!loaded) await load();
    if (!loaded) return;      // it couldn't be read: this must not be written over it
    dirty = false;
    try {
      await onCommand({ type: "brain_board_save", text, strokes });
      status = "saved";
      error = "";
    } catch (err) {
      error = err?.message || "Couldn't save the board";
    }
  }

  // -- drawing --------------------------------------------------------
  function toBoard(event) {
    const box = canvas.getBoundingClientRect();
    return [
      Math.max(0, Math.min(W, ((event.clientX - box.left) / box.width) * W)),
      Math.max(0, Math.min(H, ((event.clientY - box.top) / box.height) * H)),
    ];
  }

  function down(event) {
    if (event.button !== 0) return;
    try { canvas.setPointerCapture?.(event.pointerId); } catch { /* a synthetic or lost pointer: draw anyway */ }
    const p = toBoard(event).map((v) => Math.round(v * 10) / 10);
    drawing = { c: color, w: tool === "eraser" ? Math.max(14, width * 4) : width, e: tool === "eraser", p: [p] };
    strokes = [...strokes, drawing];
    redraw();
  }

  function move(event) {
    if (!drawing) return;
    const p = toBoard(event).map((v) => Math.round(v * 10) / 10);
    const last = drawing.p[drawing.p.length - 1];
    if (Math.hypot(p[0] - last[0], p[1] - last[1]) < 1.5) return;
    drawing.p.push(p);
    redraw();
  }

  function up() {
    if (!drawing) return;
    drawing = null;
    strokes = [...strokes];
    onStrokes(strokes);
    scheduleSave();
  }

  function paint(g, scaleX, scaleY, background = null) {
    if (background) {
      g.fillStyle = background;
      g.fillRect(0, 0, W * scaleX, H * scaleY);
    }
    g.lineCap = "round";
    g.lineJoin = "round";
    for (const s of strokes) {
      g.globalCompositeOperation = s.e ? (background ? "source-over" : "destination-out") : "source-over";
      g.strokeStyle = s.e ? (background || "#000") : s.c;
      g.lineWidth = s.w * scaleX;
      g.beginPath();
      s.p.forEach(([x, y], i) => (i ? g.lineTo(x * scaleX, y * scaleY) : g.moveTo(x * scaleX, y * scaleY)));
      if (s.p.length === 1) g.lineTo(s.p[0][0] * scaleX + 0.1, s.p[0][1] * scaleY);
      g.stroke();
    }
    g.globalCompositeOperation = "source-over";
  }

  function redraw() {
    if (!canvas) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const box = canvas.getBoundingClientRect();
    const cw = Math.max(1, Math.round(box.width * dpr));
    const ch = Math.max(1, Math.round(box.height * dpr));
    if (canvas.width !== cw || canvas.height !== ch) {
      canvas.width = cw;
      canvas.height = ch;
    }
    const g = canvas.getContext("2d");
    if (!g) return;
    g.clearRect(0, 0, cw, ch);
    paint(g, cw / W, ch / H);
  }

  function snapshot() {
    const off = document.createElement("canvas");
    off.width = W;
    off.height = H;
    const g = off.getContext("2d");
    if (!g) return "";
    paint(g, 1, 1, "#0d0b18");
    return off.toDataURL("image/png");
  }

  function undo() {
    if (!strokes.length) return;
    strokes = strokes.slice(0, -1);
    onStrokes(strokes);
    redraw();
    scheduleSave();
  }

  async function clear(what) {
    const labels = { all: "everything on the board, including her answers", text: "the text", sketch: "the drawing",
      thread: "the conversation with her" };
    if (!window.confirm(`Clear ${labels[what]}?`)) return;
    try {
      const r = await onCommand({ type: "brain_board_clear", what });
      text = r?.board?.text ?? text;
      strokes = r?.board?.strokes ?? strokes;
      thread = r?.board?.thread ?? thread;
      onStrokes(strokes);
      redraw();
      status = what === "all" ? "cleared" : `${what} cleared`;
    } catch (err) {
      error = err?.message || "Couldn't clear the board";
    }
  }

  async function send() {
    if (!canSend) return;
    clearTimeout(saveTimer);
    await save();
    if (!loaded) return;
    error = "";
    sending = true;
    status = "she's reading…";
    try {
      const image = includeDrawing && hasSketch ? snapshot() : null;
      const r = await onCommand({ type: "brain_board_send", text, image });
      if (r?.thread && sending) thread = r.thread;        // not when her answer was faster: this one is from before it
    } catch (err) {
      sending = false;
      status = "";
      error = err?.message || "Couldn't show her the board";
    }
  }

  // her answers (and errors) arrive as brain_board events
  function sink(ev) {
    if (!ev || ev.type !== "brain_board") return;
    if (ev.event === "sending") {
      sending = true;
      if (ev.thread) thread = ev.thread;
    } else if (ev.event === "reply") {
      sending = false;
      if (ev.thread) thread = ev.thread;
      status = ev.error ? "" : "she answered";
      error = ev.error || "";
      tick().then(() => threadEl?.scrollTo?.({ top: threadEl.scrollHeight }));
    } else if (ev.event === "error") {
      sending = false;
      status = "";
      error = ev.text || "Something went wrong on her side";
    }
  }

  // -- the window: drag by its title, collapse, remember where it was ---
  function startDrag(event) {
    if (event.button !== 0 || event.target.closest("button")) return;
    const box = panel.getBoundingClientRect();
    const host = panel.offsetParent?.getBoundingClientRect() || { left: 0, top: 0 };
    drag = { dx: event.clientX - box.left, dy: event.clientY - box.top, host };
    try { event.currentTarget.setPointerCapture?.(event.pointerId); } catch { /* drag without capture */ }
  }

  function onDrag(event) {
    if (!drag) return;
    const host = panel.offsetParent?.getBoundingClientRect();
    if (!host) return;
    const x = Math.max(0, Math.min(host.width - 120, event.clientX - host.left - drag.dx));
    const y = Math.max(0, Math.min(host.height - 40, event.clientY - host.top - drag.dy));
    pos = { x, y };
  }

  function endDrag() {
    if (!drag) return;
    drag = null;
    prefsSave();
  }

  function toggleCollapsed() {
    collapsed = !collapsed;
    prefsSave();
    if (!collapsed) tick().then(redraw);
  }

  function keydown(event) {
    // Inside the board the Brain's own keys (Space talks, M mutes, Esc ends voice) wait; the board has its own.
    if ([" ", "m", "M", "Escape", "y", "Y", "n", "N", "Enter"].includes(event.key) && !(event.ctrlKey || event.metaKey)) {
      event.stopPropagation();
    }
    if (event.key === "Escape") {
      event.preventDefault();
      toggleCollapsed();
    } else if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
      event.preventDefault();
      send();
    } else if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "z" && event.target === canvas) {
      event.preventDefault();
      undo();
    }
  }

  // -- right-click ------------------------------------------------------
  const sketchMenu = () => ({
    title: "Sketch",
    text: false,
    items: [
      { label: "Pen", checked: tool === "pen", run: () => { tool = "pen"; } },
      { label: "Eraser", checked: tool === "eraser", run: () => { tool = "eraser"; } },
      { label: "Colour", items: COLORS.map(([c, name]) => ({ label: name, checked: color === c, run: () => { color = c; tool = "pen"; } })) },
      { label: "Undo", hint: "Ctrl+Z", disabled: !strokes.length, run: undo },
      { separator: true },
      { label: "Become my sketch", disabled: !hasSketch, run: () => onBecome("sketch") },
      { label: "Send to Cerys", hint: "Ctrl+Enter", disabled: !canSend, run: send },
      { separator: true },
      { label: "Clear the drawing…", danger: true, disabled: !strokes.length, run: () => clear("sketch") },
    ],
  });

  const boardMenu = () => ({
    title: "Sketchboard",
    items: [
      { label: collapsed ? "Expand" : "Collapse", hint: "Esc", run: toggleCollapsed },
      { label: showThread ? "Show the board" : `Conversation (${thread.length})`, run: () => { showThread = !showThread; } },
      { label: "Send to Cerys", hint: "Ctrl+Enter", disabled: !canSend, run: send },
      { label: "Include the drawing", checked: includeDrawing, run: () => { includeDrawing = !includeDrawing; } },
      { label: "Clear", items: [
        { label: "The text", disabled: !text, run: () => clear("text") },
        { label: "The drawing", disabled: !strokes.length, run: () => clear("sketch") },
        { label: "The conversation", disabled: !thread.length, run: () => clear("thread") },
        { label: "Everything (deletes the board)", danger: true, run: () => clear("all") },
      ] },
      { label: "Close the board", run: onClose },
    ],
  });

  const entryMenu = (item) => () => ({
    title: item.who === "cerys" ? "Her answer" : "You sent",
    items: [
      { label: "Copy", run: () => copyText(item.text) },
      { label: "Put it on the board", run: () => { text = text ? `${text.trimEnd()}\n${item.text}` : item.text; scheduleSave(); } },
      { label: "Continue in the Repl", run: () => askCerys(item.text) },
      { separator: true },
      { label: "Delete this entry…", danger: true, run: () => forgetEntry(item) },
    ],
  });

  // One entry of the board's conversation (owner). The server checks the entry's time, so a stale menu
  // never deletes a neighbour.
  async function forgetEntry(item) {
    const index = thread.indexOf(item);
    if (index < 0) return;
    if (!window.confirm(`Delete this ${item.who === "cerys" ? "answer of hers" : "message of yours"} from the board?\n\nThis can't be undone.`)) return;
    try {
      const r = await onCommand({ type: "data_delete", what: "brain_board_entry", id: index, at: item.at, confirm: true });
      thread = r?.board?.thread ?? thread.filter((x) => x !== item);
      toast("Deleted from the board");
    } catch (error) {
      toast(error?.message || "Couldn't delete that entry");
    }
  }

  $effect(() => {
    if (open && !loaded) load();
  });

  $effect(() => {
    if (open && !collapsed && !showThread) tick().then(redraw);
  });

  onMount(() => {
    prefsLoad();
    onSink(sink);
    const resize = () => redraw();
    window.addEventListener("resize", resize);
    let observer = null;
    if (typeof ResizeObserver !== "undefined" && panel) {
      observer = new ResizeObserver(() => redraw());
      observer.observe(panel);
    }
    return () => {
      onSink(null);
      window.removeEventListener("resize", resize);
      observer?.disconnect();
      if (dirty) save();
      clearTimeout(saveTimer);
    };
  });
</script>

<div class="board" class:collapsed class:hidden={!open} bind:this={panel} aria-label="Sketchboard with Cerys"
         role="dialog" tabindex="-1"
         style={pos.x != null ? `left:${pos.x}px;top:${pos.y}px;right:auto` : ""}
         onkeydown={keydown} use:ctx={boardMenu}>
  <header class="board-head" role="toolbar" tabindex="-1" aria-label="Sketchboard: drag to move"
          onpointerdown={startDrag} onpointermove={onDrag} onpointerup={endDrag}
          onpointercancel={endDrag}>
    <span class="board-title">Sketchboard</span>
    <span class="board-sub">{sending ? "she's reading…" : error ? "" : status || "with Cerys"}</span>
    <span class="spacer"></span>
    <button class="board-ghost" onclick={() => { showThread = !showThread; if (collapsed) toggleCollapsed(); }}
            aria-pressed={showThread} title="Your conversation on the board">
      {thread.length ? `thread ${thread.length}` : "thread"}
    </button>
    <button class="board-ghost" onclick={toggleCollapsed} aria-expanded={!collapsed}
            aria-label={collapsed ? "Expand the sketchboard" : "Collapse the sketchboard"}>{collapsed ? "▸" : "▾"}</button>
    <button class="board-ghost" onclick={onClose} aria-label="Close the sketchboard">×</button>
  </header>

  {#if !collapsed}
    <div class="board-body">
      {#if showThread}
        <div class="board-thread" bind:this={threadEl} aria-label="The conversation on the board">
          {#each thread as item, index (index)}
            <div class="entry" class:her={item.who === "cerys"} use:ctx={entryMenu(item)}>
              <div class="who">{item.who === "cerys" ? "Cerys" : "You"}{#if item.sketch}<span> · with a sketch</span>{/if}</div>
              {#if item.who === "cerys"}<div class="said her-words"><Words text={item.text} /></div>{:else}<div class="said">{item.text}</div>{/if}
            </div>
          {:else}
            <div class="board-empty">Nothing sent yet. Write or draw, then Send to Cerys.</div>
          {/each}
        </div>
      {:else}
        <textarea class="board-text" bind:value={text} rows="3" maxlength="20000" spellcheck="true"
                  placeholder="Write here… she reads it when you press Send"
                  aria-label="Board text" oninput={() => scheduleSave()}></textarea>
        <div class="board-canvas-wrap" use:ctx={sketchMenu}>
          <canvas bind:this={canvas} class="board-canvas" tabindex="0" aria-label="Drawing area"
                  class:eraser={tool === "eraser"}
                  onpointerdown={down} onpointermove={move} onpointerup={up} onpointercancel={up}></canvas>
          {#if !strokes.length}<div class="board-hint">draw here</div>{/if}
        </div>
        <div class="board-tools" role="toolbar" aria-label="Drawing tools">
          <button class="board-ghost" class:on={tool === "pen"} aria-pressed={tool === "pen"}
                  onclick={() => { tool = "pen"; }}>pen</button>
          <button class="board-ghost" class:on={tool === "eraser"} aria-pressed={tool === "eraser"}
                  onclick={() => { tool = "eraser"; }}>eraser</button>
          {#each COLORS as [c, name] (c)}
            <button class="swatch" class:on={color === c && tool === "pen"} style={`--c:${c}`}
                    aria-label={`${name} ink`} aria-pressed={color === c}
                    onclick={() => { color = c; tool = "pen"; }}></button>
          {/each}
          <input class="board-width" type="range" min="1" max="12" step="1" bind:value={width}
                 aria-label="Line width">
          <button class="board-ghost" onclick={undo} disabled={!strokes.length} title="Undo (Ctrl+Z)">undo</button>
        </div>
        {#if lastReply}
          <div class="board-reply" use:ctx={entryMenu(lastReply)} aria-live="polite">
            <span class="who">Cerys</span><div class="her-words"><Words text={lastReply.text} /></div>
          </div>
        {/if}
      {/if}
      {#if error}<div class="board-error" role="alert">{error}</div>{/if}
      <footer class="board-foot">
        <label class="board-check" title="Send the drawing as a picture with the text">
          <input type="checkbox" bind:checked={includeDrawing} disabled={!hasSketch}> drawing
        </label>
        <span class="spacer"></span>
        <button class="board-send" onclick={send} disabled={!canSend} title="Show her the board (Ctrl+Enter)">
          {sending ? "Sending…" : "Send to Cerys"}
        </button>
      </footer>
    </div>
  {/if}
</div>

<style>
  .board {
    position: absolute; top: 52px; right: 16px; width: min(440px, calc(100% - 32px)); height: min(560px, 72%);
    min-width: 260px; min-height: 44px; max-width: calc(100% - 16px); max-height: calc(100% - 64px);
    display: flex; flex-direction: column; resize: both; overflow: hidden; z-index: 4;
    background: rgba(17, 15, 30, 0.52); color: #e6e2f7;
    border: 1px solid rgba(190, 175, 255, 0.16); border-radius: 14px;
    backdrop-filter: blur(16px) saturate(1.15);
    box-shadow: 0 18px 70px rgba(0, 0, 0, 0.45), inset 0 1px 0 rgba(255, 255, 255, 0.04);
    user-select: text;
  }
  .board.hidden { display: none; }
  .board.collapsed { height: auto !important; resize: none; }
  .board-head {
    display: flex; align-items: center; gap: 8px; padding: 8px 10px 7px 14px; cursor: grab;
    border-bottom: 1px solid rgba(190, 175, 255, 0.08); user-select: none; touch-action: none;
  }
  .board.collapsed .board-head { border-bottom: 0; }
  .board-head:active { cursor: grabbing; }
  .board-title { font-size: 10px; letter-spacing: .16em; text-transform: uppercase; color: rgba(225, 220, 250, .72); }
  .board-sub { font-size: 10.5px; color: rgba(225, 220, 250, .42); }
  .spacer { flex: 1; }
  .board-ghost {
    border: 0; background: transparent; color: rgba(225, 220, 250, .5); font-size: 11px; padding: 3px 6px;
    border-radius: 6px; letter-spacing: .04em; text-transform: lowercase;
  }
  .board-ghost:hover:not(:disabled), .board-ghost:focus-visible, .board-ghost.on, .board-ghost[aria-pressed="true"] {
    color: rgba(245, 243, 255, .95); background: rgba(190, 175, 255, .08);
  }
  .board-ghost:disabled { opacity: .35; cursor: default; }
  .board-body { flex: 1; min-height: 0; display: flex; flex-direction: column; gap: 8px; padding: 10px 12px 10px; }
  .board-text {
    flex: 0 0 auto; resize: vertical; min-height: 52px; max-height: 40%; border-radius: 9px; padding: 8px 10px;
    background: rgba(8, 7, 16, .35); border: 1px solid rgba(190, 175, 255, .12); color: #ece9f6;
    font: 12.5px/1.5 ui-sans-serif, Inter, system-ui, sans-serif;
  }
  .board-text:focus { outline: none; border-color: rgba(190, 175, 255, .38); }
  .board-canvas-wrap {
    position: relative; flex: 1; min-height: 120px; border-radius: 10px; overflow: hidden;
    background: rgba(8, 7, 16, .28); border: 1px solid rgba(190, 175, 255, .1);
    background-image: radial-gradient(rgba(190, 175, 255, .09) 1px, transparent 1px); background-size: 18px 18px;
  }
  .board-canvas { position: absolute; inset: 0; width: 100%; height: 100%; cursor: crosshair; touch-action: none; }
  .board-canvas.eraser { cursor: cell; }
  .board-canvas:focus-visible { outline: 1px solid rgba(190, 175, 255, .45); outline-offset: -1px; }
  .board-hint {
    position: absolute; inset: 0; display: grid; place-items: center; pointer-events: none;
    font-size: 10px; letter-spacing: .2em; text-transform: uppercase; color: rgba(225, 220, 250, .2);
  }
  .board-tools { display: flex; align-items: center; gap: 4px; flex-wrap: wrap; }
  .swatch {
    width: 14px; height: 14px; border-radius: 50%; border: 1px solid rgba(255, 255, 255, .18); padding: 0;
    background: var(--c); opacity: .62; margin: 0 1px;
  }
  .swatch.on, .swatch:hover, .swatch:focus-visible { opacity: 1; box-shadow: 0 0 0 2px rgba(255, 255, 255, .22), 0 0 10px var(--c); }
  .board-width { width: 72px; accent-color: #b9a9ff; margin: 0 4px; }
  .board-reply, .entry {
    font-size: 12px; line-height: 1.5; color: #ddd8f2; padding: 8px 10px; border-radius: 9px;
    background: rgba(185, 169, 255, .07); border: 1px solid rgba(185, 169, 255, .12);
    max-height: 30%; overflow: auto; white-space: pre-wrap; word-break: break-word;
  }
  .board-reply .who, .entry .who {
    display: block; font-size: 9.5px; letter-spacing: .14em; text-transform: uppercase; color: rgba(225, 205, 255, .6);
    margin-bottom: 3px;
  }
  .board-thread { flex: 1; min-height: 0; overflow: auto; display: flex; flex-direction: column; gap: 8px; }
  .entry { max-height: none; background: rgba(255, 255, 255, .03); border-color: rgba(255, 255, 255, .06); }
  .entry.her { background: rgba(185, 169, 255, .08); border-color: rgba(185, 169, 255, .16); }
  .entry .who span { text-transform: none; letter-spacing: 0; color: rgba(225, 220, 250, .4); }
  .board-empty { margin: auto; font-size: 11.5px; color: rgba(225, 220, 250, .4); text-align: center; }
  .board-error { font-size: 11px; color: #ffb4c2; }
  .board-foot { display: flex; align-items: center; gap: 8px; }
  .board-check { display: inline-flex; align-items: center; gap: 5px; font-size: 10.5px; color: rgba(225, 220, 250, .5); }
  .board-send {
    border: 1px solid rgba(185, 169, 255, .32); background: rgba(185, 169, 255, .12); color: #f1edff;
    font-size: 11.5px; padding: 5px 12px; border-radius: 8px; letter-spacing: .02em;
  }
  .board-send:hover:not(:disabled) { background: rgba(185, 169, 255, .22); }
  .board-send:disabled { opacity: .4; cursor: default; }
  @media (prefers-reduced-transparency: reduce) { .board { backdrop-filter: none; background: rgba(17, 15, 30, .9); } }
</style>
