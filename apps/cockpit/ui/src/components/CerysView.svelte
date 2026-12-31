<script>
  import { tick } from "svelte";
  import { diffLines } from "../lib/activity.js";
  import { ctx, copyText, deleteItem } from "../lib/contextmenu.js";
  import { sizeWords, withoutCues } from "../lib/markdown.js";
  import Words from "./Words.svelte";
  import Shots from "./Shots.svelte";

  let {
    timeline = [],
    busy = false,
    mode = "chat",
    plan = "",
    snapshot = {},
    queued = [],
    jumpTo = null,
    focusNonce = 0,
    draft = null,
    turnStartedAt = 0,
    turnBaseCompletion = 0,
    liveTurn = null,
    onClearView = () => {},
    onSend = () => {},
    onCancel = () => {},
    onMode = () => {},
    onModeSet = () => {},
    onRevert = () => {},
    onRevertAll = () => {},
    onFileSave = () => {},
    onFileFolder = () => {},
    onCommand = async () => ({}),
    onPictureSave = () => {},
    onPictureOpen = () => {},
    onUpload = async () => { throw new Error("attachments are unavailable"); },
    onDiscardUpload = async () => ({}),
    onQueuePromote = () => {},
    onQueueSendNow = () => {},
  } = $props();

  const MODE_ORDER = ["chat", "research", "plan", "build", "auto"];

  const MAX_FILE = 2 * 1024 * 1024;
  const MAX_FILES = 3;
  const MAX_TOTAL = 6 * 1024 * 1024;

  let text = $state("");
  let scroller = $state(null);
  let textarea = $state(null);
  let fileInput = $state(null);
  let attachments = $state([]);
  let attachError = $state("");
  let sending = $state(false);
  let dragging = $state(false);
  let dropDepth = 0;
  let clock = $state(Date.now());

  $effect(() => {
    timeline.length;
    if (scroller) scroller.scrollTop = scroller.scrollHeight;
  });

  // Claude-style live turn clock: elapsed seconds while Cerys is working.
  $effect(() => {
    if (!busy) return;
    clock = Date.now();
    const timer = setInterval(() => { clock = Date.now(); }, 1000);
    return () => clearInterval(timer);
  });

  function shortWorkdir(path) {
    const text = String(path || "");
    return text.length > 46 ? `…${text.slice(-45)}` : text;
  }

  function formatDuration(seconds) {
    const value = Math.max(0, Number(seconds || 0));
    if (value >= 60) return `${Math.floor(value / 60)}m ${Math.round(value % 60)}s`;
    return `${value.toFixed(1)}s`;
  }

  $effect(() => {
    const target = jumpTo?.id;
    const nonce = jumpTo?.nonce;
    if (!target || nonce < 0) return;
    tick().then(() => {
      const node = document.getElementById(`turn-${target}`);
      if (!node) return;
      const reduce = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
      node.scrollIntoView({ block: "center", behavior: reduce ? "auto" : "smooth" });
    });
  });

  $effect(() => {
    if (!focusNonce || !textarea) return;
    tick().then(() => textarea?.focus());
  });

  // Text handed over by a right-click "Ask Cerys about…" lands in the composer; the owner sends it.
  let draftSeen = 0;
  $effect(() => {
    const nonce = draft?.nonce || 0;
    if (!nonce || nonce === draftSeen) return;
    draftSeen = nonce;
    text = text.trim() ? `${text.trimEnd()}\n\n${draft.text}` : draft.text;
    tick().then(() => {
      if (!textarea) return;
      textarea.focus();
      textarea.setSelectionRange(text.length, text.length);
    });
  });

  async function send() {
    if (sending) return;
    if (!text.trim() && !attachments.length) return;
    menu = [];
    asked += 1;
    if (attachments.length) {
      await stageAndSend();
      return;
    }
    const value = text.trim();
    try {
      await onSend(value);
      text = "";
    } catch (error) {
      attachError = error?.message || "the message could not be sent";
    }
  }

  // The menu for /commands, her skills and @files (her desk knows them: mentions.py).
  let menu = $state([]);
  let chosen = $state(0);
  let asked = 0;

  async function offer() {
    const before = text.slice(0, textarea?.selectionStart ?? text.length), mine = ++asked;
    if (!/^\/[\w-]*$|^\/(?:settings|config|mcp) [^\n]*$|(?:^|[\s(\[])@(?:"[^"\n]*|[^\s@"]*)$/.test(before)) { menu = []; return; }
    try {
      const got = await onCommand({ type: "complete", text: before });
      if (mine !== asked) return;
      const items = got?.items || [];
      menu = items.length === 1 && before.endsWith(items[0].insert) ? [] : items;
      chosen = 0;
    } catch { menu = []; }
  }

  function take(item) {
    const at = textarea?.selectionStart ?? text.length, rest = text.slice(at), start = text.slice(0, at - item.back) + item.insert + (/[/ ]$/.test(item.label + item.insert) ? "" : " ");
    text = start + rest.replace(/^ /, "");
    menu = [];
    tick().then(() => { textarea?.focus(); textarea?.setSelectionRange(start.length, start.length); if (item.label.endsWith("/") || item.insert.endsWith(" ")) offer(); });
  }

  /** A picture in the clipboard goes with the message; [picture 1] stands for it. The window doesn't always get it, then her desk reads it. */
  async function paste(event) {
    const data = event.clipboardData, file = Array.from(data?.files || []).find((f) => f.type.startsWith("image/"));
    if (!file && (data?.types || []).includes("text/plain")) return;
    event.preventDefault();
    attachError = "";
    try {
      const got = await onCommand({ type: "paste_picture", ...(file ? { data: await base64Of(file) } : {}) });
      if (got?.text) {
        const at = textarea?.selectionStart ?? text.length;
        text = text.slice(0, at) + got.text + text.slice(at);
        tick().then(() => textarea?.setSelectionRange(at + got.text.length, at + got.text.length));
      }
    } catch (error) { attachError = error?.message || "that picture can't be used"; }
  }

  function keydown(event) {
    if (menu.length && !event.isComposing) {
      const move = { ArrowDown: 1, ArrowUp: -1 }[event.key];
      if (move) { event.preventDefault(); chosen = (chosen + move + menu.length) % menu.length; return; }
      if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); menu = []; return; }
      if ((event.key === "Tab" || event.key === "Enter") && !event.shiftKey) {
        event.preventDefault();
        const whole = event.key === "Enter" && text.trim() === menu[chosen].insert;
        take(menu[chosen]);
        if (whole) send();
        return;
      }
    }
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      send();
    }
  }

  function inSight(node, on) {
    const look = (now) => { if (now) node.scrollIntoView({ block: "nearest" }); };
    look(on);
    return { update: look };
  }

  function sizeLabel(bytes) {
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
    return `${(bytes / 1024 / 1024).toFixed(1)} MiB`;
  }

  function textLike(mime) {
    if (!mime) return true;
    return mime.startsWith("text/") ||
      /(json|xml|javascript|ecmascript|yaml|x-sh|x-python|x-shellscript|sql)/.test(mime);
  }

  function base64Of(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => {
        const value = String(reader.result || "");
        const comma = value.indexOf(",");
        if (comma < 0) reject(new Error("could not read the file"));
        else resolve(value.slice(comma + 1));
      };
      reader.onerror = () => reject(new Error("could not read the file"));
      reader.readAsDataURL(file);
    });
  }

  function addFiles(files) {
    attachError = "";
    const incoming = Array.from(files || []).filter(Boolean);
    if (!incoming.length) return;
    let total = attachments.reduce((sum, item) => sum + item.size, 0);
    for (const file of incoming) {
      if (attachments.length >= MAX_FILES) {
        attachError = `At most ${MAX_FILES} files per message.`;
        break;
      }
      if (file.size > MAX_FILE) {
        attachError = `${file.name} is larger than 2 MiB.`;
        continue;
      }
      if (total + file.size > MAX_TOTAL) {
        attachError = "Attachments exceed 6 MiB per message.";
        continue;
      }
      total += file.size;
      attachments = [...attachments, {
        key: (globalThis.crypto?.randomUUID?.() ||
              `${Date.now()}-${Math.random().toString(16).slice(2)}`),
        file,
        name: file.name || "attachment",
        size: file.size,
        status: "ready",
        path: "",
        error: "",
        binary: !textLike(file.type),
      }];
    }
    if (fileInput) fileInput.value = "";
  }

  async function removeAttachment(item) {
    attachments = attachments.filter((row) => row.key !== item.key);
    attachError = "";
    if (item.path) {
      try { await onDiscardUpload(item.path); } catch (error) { /* already gone */ }
    }
  }

  async function uploadOne(item, batch) {
    item.status = "uploading";
    item.error = "";
    try {
      const data = await base64Of(item.file);
      const meta = await onUpload({
        name: item.name,
        mime: item.file.type || "application/octet-stream",
        data,
        batch,
      });
      item.path = meta?.path || "";
      item.name = meta?.name || item.name;
      item.binary = !!meta?.binary || item.binary;
      if (!item.path) throw new Error("the gateway returned no attachment path");
      item.status = "ready";
      return item;
    } catch (error) {
      item.status = "error";
      item.error = error?.message || "upload failed";
      throw error;
    }
  }

  async function stageAndSend() {
    if (sending) return;
    const rows = [...attachments];
    const total = rows.reduce((sum, item) => sum + item.size, 0);
    if (rows.length > MAX_FILES) {
      attachError = `At most ${MAX_FILES} files per message.`;
      return;
    }
    if (total > MAX_TOTAL) {
      attachError = "Attachments exceed 6 MiB per message.";
      return;
    }
    sending = true;
    attachError = "";
    const batch = (globalThis.crypto?.randomUUID?.() ||
                   `batch-${Date.now()}-${Math.random().toString(16).slice(2)}`);
    const staged = [];
    try {
      for (const item of rows) {
        staged.push(await uploadOne(item, batch));
      }
      const blocks = staged.map((item) =>
        `Attached file: ${item.name}\nPath: ${item.path}\n(read it with read_file)`);
      const human = text.trim();
      const message = [
        blocks.join("\n\n"),
        human || "Please review the attached file.",
      ].filter(Boolean).join("\n\n");
      await onSend(message);
      attachments = [];
      text = "";
    } catch (error) {
      // A failed send must not leave a half-staged message behind.
      for (const item of staged) {
        if (item.path) {
          try { await onDiscardUpload(item.path); } catch (discardError) { /* gone */ }
          item.path = "";
        }
        item.status = "ready";
      }
      attachError = error?.message || "the attachment could not be sent";
    } finally {
      sending = false;
      if (textarea) tick().then(() => textarea?.focus());
    }
  }

  function pickFiles() {
    if (!busy && !sending) fileInput?.click();
  }

  function dropFiles(event) {
    event.preventDefault();
    dropDepth = 0;
    dragging = false;
    if (busy || sending) return;
    addFiles(event.dataTransfer?.files);
  }

  function dragEnter(event) {
    event.preventDefault();
    dropDepth += 1;
    if (!busy && !sending) dragging = true;
  }

  function dragLeave(event) {
    event.preventDefault();
    dropDepth = Math.max(0, dropDepth - 1);
    if (!dropDepth) dragging = false;
  }

  const tokens = $derived(snapshot?.stats?.total_tokens ?? snapshot?.stats?.tokens ?? 0);
  const contextUsed = $derived(Number(snapshot?.context?.used ?? 0));
  const contextLimit = $derived(Number(snapshot?.context?.limit ?? 0));
  const contextPct = $derived(Number(snapshot?.context?.percent ?? 0));
  const contextBudget = $derived(Number(snapshot?.context?.budget ?? 0));
  const local = $derived(snapshot?.local !== false);
  const canSend = $derived(!sending &&
    (!!text.trim() || attachments.length > 0));
  const elapsedSeconds = $derived(turnStartedAt ? Math.max(0, Math.floor((clock - turnStartedAt) / 1000)) : 0);
  const completionTokens = $derived(Number(snapshot?.stats?.completion_tokens ?? snapshot?.stats?.tokens ?? 0));
  // Strata counts the turn's tokens exactly as it generates them; the session
  // totals (and their streamed-text estimate) cover cloud providers.
  const strataTurn = $derived(liveTurn?.source === "strata" ? liveTurn : null);
  const turnTokens = $derived(strataTurn
    ? Number(strataTurn.tokens || 0)
    : Math.max(0, completionTokens - Number(turnBaseCompletion || 0)));
  const turnPhase = $derived(strataTurn?.phase || (["waiting", "reading"].includes(liveTurn?.phase) ? liveTurn.phase : "generating"));
  const turnRate = $derived(Number(strataTurn?.tok_s || 0));

  // Right-click menus: the real actions for each thing in the Repl.
  function quote(value) {
    const body = String(value || "").trim();
    if (!body) return;
    const quoted = body.split("\n").map((line) => `> ${line}`).join("\n");
    text = text.trim() ? `${text.trimEnd()}\n\n${quoted}\n\n` : `${quoted}\n\n`;
    tick().then(() => textarea?.focus());
  }

  const modeMenu = () => ({
    label: "Mode", items: MODE_ORDER.map((name) => ({ label: name, checked: mode === name, run: () => onModeSet(name) })),
  });

  const messageMenu = (item) => () => ({
    title: item.role === "user" ? "Your message" : "Cerys's reply",
    items: [
      { label: "Copy message", run: () => copyText(item.role === "assistant" ? withoutCues(item.text) : item.text, "Message copied") },
      { label: "Quote in a reply", run: () => quote(item.text) },
      item.role === "user"
        ? { label: busy ? "Send again (queued)" : "Send again", run: () => onSend(item.text) }
        : null,
    ],
  });

  const noteMenu = (item) => () => ({
    title: item.type === "error" ? "Error" : "Notice",
    items: [
      { label: "Copy text", run: () => copyText(item.text) },
      { label: "Ask Cerys about this", run: () => quote(item.text) },
    ],
  });

  const activityMenu = (item) => (event) => {
    const box = event?.target?.closest?.("details");
    const outputs = (item.tools || []).map((tool) => `${tool.name}${tool.arg ? ` ${tool.arg}` : ""}\n${tool.output || tool.diff || ""}`);
    return {
      title: "Activity",
      items: [
        box ? { label: box.open ? "Collapse" : "Expand", run: () => { box.open = !box.open; } } : null,
        { label: "Copy every call and output", run: () => copyText(outputs.join("\n\n"), "Activity copied") },
      ],
    };
  };

  const toolMenu = (tool) => () => ({
    title: tool.name || "Tool call",
    items: [
      tool.output ? { label: "Copy output", run: () => copyText(tool.output, "Output copied") } : null,
      tool.arg ? { label: "Copy argument", run: () => copyText(tool.arg) } : null,
      tool.diff ? { label: "Copy diff", run: () => copyText(tool.diff, "Diff copied") } : null,
      tool.path ? { label: "Copy path", run: () => copyText(tool.path, "Path copied") } : null,
      tool.output || tool.diff ? { label: "Ask Cerys about this", run: () => quote(tool.output || tool.diff) } : null,
      tool.diff && tool.path && !tool.reverted ? { separator: true } : null,
      tool.diff && tool.path && !tool.reverted ? { label: "Revert this edit", danger: true, run: () => onRevert(tool.path) } : null,
    ],
  });

  const diffMenu = (item) => () => ({
    title: `Diff · ${item.path || ""}`,
    items: [
      { label: "Copy diff", run: () => copyText(item.text, "Diff copied") },
      { label: "Copy path", run: () => copyText(item.path, "Path copied") },
      { label: "Ask Cerys about this edit", run: () => quote(item.text) },
      { separator: true },
      { label: "Revert this edit", danger: true, run: () => onRevert(item.path) },
    ],
  });

  const planMenu = () => ({
    title: "Plan",
    items: [
      mode === "plan" && plan && !busy ? { label: "Approve plan", run: () => onSend("/approve") } : null,
      plan ? { label: "Copy plan", run: () => copyText(plan, "Plan copied") } : null,
      snapshot?.scratchpad ? { label: "Copy scratchpad", run: () => copyText(snapshot.scratchpad) } : null,
    ],
  });

  const queuedMenu = (item) => () => ({
    title: "Queued message",
    items: [
      { label: item.priority ? "Send next (stop current turn)" : "Send now (stop current turn)",
        danger: true, run: () => onQueueSendNow(item.id) },
      { label: "Move to front of queue", disabled: item.position === 1,
        run: () => onQueuePromote(item.id) },
      { separator: true },
      { label: "Copy text", run: () => copyText(item.text) },
      deleteItem("repl_queued", item.id, { label: "Remove from the queue", name: "the queued message", ask: false }),
    ],
  });

  const fileMenu = (file) => () => ({
    title: file.name,
    items: [
      { label: "Save to downloads", run: () => onFileSave(file.id) },
      { label: "Open its folder", run: () => onFileFolder(file.id) },
      { separator: true },
      { label: "Copy path", run: () => copyText(file.path, "Path copied") },
    ],
  });

  const attachMenu = (item) => () => ({
    title: item.name,
    items: [
      { label: "Copy file name", run: () => copyText(item.name) },
      { label: "Remove attachment", danger: true, run: () => removeAttachment(item) },
    ],
  });

  const composerMenu = () => ({
    title: "Message",
    items: [
      { label: busy ? "Queue message" : "Send", hint: "Enter", disabled: !canSend, run: send },
      { label: "Attach a file…", disabled: busy || sending || attachments.length >= 3, run: pickFiles },
      text.trim() ? { label: "Clear the message", run: () => { text = ""; } } : null,
      busy ? { label: "Stop Cerys", danger: true, run: onCancel } : null,
    ],
  });

  const viewMenu = () => ({
    title: "Repl",
    items: [
      modeMenu(),
      { label: "Show context details", run: () => onSend("/context") },
      { label: "Compact the conversation", disabled: busy ? "She's working" : false, run: () => onSend("/compact") },
      { label: "Help", hint: "F1", run: () => onSend("/help") },
      { label: "Clear the transcript view", run: onClearView },
      deleteItem("repl_conversation", "current", { label: "Delete this conversation…", name: "this conversation",
        disabled: busy ? "She's working: stop her first" : false,
        detail: "Her conversation, scratchpad, plan and work log for this session go (her /clear). Edits she made to files stay." }),
      snapshot?.edits ? { separator: true } : null,
      snapshot?.edits ? { label: "Revert all edits", danger: true, run: onRevertAll } : null,
    ],
  });

  function compactTokens(value) {
    const n = Number(value || 0);
    if (n >= 1000000) return `${(n / 1000000).toFixed(2)}M`;
    if (n >= 1000) return `${(n / 1000).toFixed(1)}k`;
    return String(n);
  }
</script>

<section class="view repl-view" aria-label="Cerys" use:ctx={viewMenu}>
  <div class="view-head repl-head">
    <div class="repl-identity">
      <span class="repl-mark" aria-hidden="true">✳</span>
      <div class="repl-title">
        <h1>Cerys <span class="repl-mode mode-{mode}">{mode}</span></h1>
        <p class="repl-sub">
          <span class="repl-model" title={snapshot?.model || ""}>{snapshot?.model || "no model"}</span>
          <span class="sep">·</span>
          <span>{local ? "local" : "cloud"}</span>
          <span class="sep">·</span>
          <span>thinking {snapshot?.think || "default"}</span>
          {#if snapshot?.workdir}
            <span class="sep">·</span>
            <span class="repl-workdir" title={snapshot.workdir}>{shortWorkdir(snapshot.workdir)}</span>
          {/if}
        </p>
      </div>
    </div>
    <div class="head-actions">
      <select class="chip mode-select" value={mode}
              onchange={(event) => onModeSet(event.target.value)}
              title="Mode (Shift+Tab cycles)">
        {#each MODE_ORDER as name}<option value={name}>{name}</option>{/each}
      </select>
      {#if snapshot?.edits}
        <button class="btn sm danger" onclick={onRevertAll}
                title="Revert every file edit captured in this session's journal">
          Revert all edits
        </button>
      {/if}
      <span class="chip" title={`Session context: ${contextUsed.toLocaleString()} of ${contextLimit.toLocaleString()} tokens${contextBudget ? ` (compacts at ~${contextBudget.toLocaleString()})` : ""}`}>
        ctx {compactTokens(contextUsed)}{contextLimit ? ` / ${compactTokens(contextLimit)}` : ""}
        {#if contextLimit}<span class="faint">· {contextPct.toFixed(0)}%</span>{/if}
      </span>
      <span class="chip" title="Session total: prompt + completion tokens">{tokens ? `${compactTokens(tokens)} tokens` : "new session"}</span>
      <span class="chip" class:good={local} class:warn={!local}><span class="dot"></span>{local ? "local" : "leaves this computer"}</span>
    </div>
  </div>

  <div class="transcript" bind:this={scroller}>
    {#if !timeline.length}
      <div class="empty" style="max-width:780px">
        <strong>Cerys is here.</strong><br>
        One agent, one session. Ask, plan, or hand her a job.
      </div>
    {/if}

    {#each timeline as item, index (item.id ?? index)}
      {#if item.type === "message"}
        <div class="msg" id={`turn-${item.id}`} class:user={item.role === "user"} class:assistant={item.role === "assistant"}
             use:ctx={messageMenu(item)}>
          <div class="who">
            <span class="who-mark" aria-hidden="true">{item.role === "user" ? "❯" : "✳"}</span>
            {item.role === "user" ? "You" : "Cerys"}
            {#if item.time}<span class="tag">· {item.time}</span>{/if}
          </div>
          <div class="body">
            {#if item.role === "assistant"}
              <Words text={item.text} streaming={!!item.streaming} />
            {:else}
              {item.text}
            {/if}
          </div>
        </div>
      {:else if item.type === "turn_meta"}
        <div class="turn-meta">
          <span class="turn-mode mode-{item.mode}">{item.mode}</span>
          <span class="sep">·</span>
          <span class="turn-model">{item.model || snapshot?.model || "model"}</span>
          <span class="sep">·</span>
          <span>{formatDuration(item.seconds)}</span>
          {#if item.tokens > 0}
            <span class="sep">·</span>
            <span>{compactTokens(item.tokens)} tokens</span>
            {#if item.seconds > 0}
              <span class="sep">·</span>
              <span>{Math.round(item.tokens / item.seconds)} tok/s</span>
            {/if}
          {/if}
        </div>
      {:else if item.type === "attachment"}
        <div class="made-file" use:ctx={fileMenu(item.file)}>
          <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M13.5 3.5H7A1.5 1.5 0 0 0 5.5 5v14A1.5 1.5 0 0 0 7 20.5h10a1.5 1.5 0 0 0 1.5-1.5V8.5z"/><path d="M13.5 3.5v5h5"/></svg>
          <span class="made-words"><span class="made-name">{item.file.name}</span><span class="made-kind">{item.file.kind}, {sizeWords(item.file.size)}</span></span>
          <button class="btn sm" onclick={() => onFileFolder(item.file.id)}>Open folder</button>
          <button class="btn sm primary" title="Puts a copy in your downloads" onclick={() => onFileSave(item.file.id)}>Save</button>
        </div>
      {:else if item.type === "pictures"}
        <Shots shots={item.shots} {onCommand} onSave={onPictureSave} onOpen={onPictureOpen} />
      {:else if item.type === "notice"}
        <div class="notice" use:ctx={noteMenu(item)}>{item.text}</div>
      {:else if item.type === "error"}
        <div class="notice error" use:ctx={noteMenu(item)}>{item.text}</div>
      {:else if item.type === "activity"}
        <details class="activity" class:running={item.running} use:ctx={activityMenu(item)}>
          <summary>
            <span class="chev" aria-hidden="true">▸</span>
            {#if item.running}<span class="spinner"></span>{:else}<span class="dot"></span>{/if}
            <span class="activity-title">{item.running ? "working" : "activity"}</span>
            <span class="activity-counts">
              {#if item.counts?.edits}<span class="count edits">edits {item.counts.edits}</span>{/if}
              {#if item.counts?.reads}<span class="count reads">reads {item.counts.reads}</span>{/if}
              {#if item.counts?.commands}<span class="count commands">commands {item.counts.commands}</span>{/if}
              {#if item.counts?.tools}<span class="count tools">tools {item.counts.tools}</span>{/if}
            </span>
            {#if item.latest}
              <span class="activity-latest" title={item.latest.arg || ""}>
                {item.latest.name}{#if item.latest.arg} · {item.latest.arg}{/if}
              </span>
            {/if}
            <span class="activity-toggle">details</span>
          </summary>
          <div class="activity-body">
            {#each item.tools as tool (tool.id)}
              <div class="activity-tool" class:failed={tool.status === "failed"} use:ctx={toolMenu(tool)}>
                <div class="activity-tool-head">
                  <span class="tool-dot" class:running={tool.status === "running"}
                        class:failed={tool.status === "failed"}></span>
                  <span class="name">{tool.name}</span>
                  {#if tool.arg}<span class="arg" title={tool.arg}>{tool.arg}</span>{/if}
                  <span class="status" class:failed={tool.status === "failed"}>
                    {tool.reverted ? "reverted" : tool.status}
                  </span>
                </div>
                {#if tool.diff}
                  <div class="diff-inline">
                    <div class="diff-head">
                      <span class="name">{tool.path || "diff"}</span>
                      {#if tool.turn}<span class="meta">turn {tool.turn}</span>{/if}
                    </div>
                    <pre>{#each diffLines(tool.diff) as line}<span class="line {line.kind}">{line.text || " "}</span>{/each}</pre>
                    <div class="foot">
                      <button class="btn sm danger" onclick={() => onRevert(tool.path)}>Revert</button>
                    </div>
                  </div>
                {:else if tool.output}
                  <pre class="tool-output">{tool.output}</pre>
                {:else if tool.status === "running"}
                  <pre class="tool-output">running…</pre>
                {/if}
              </div>
            {/each}
          </div>
        </details>
      {:else if item.type === "tool"}
        <details class="tool" open={item.status === "running"} use:ctx={toolMenu(item)}>
          <summary>
            ◉ {item.name}{#if item.arg}  <span class="faint">{item.arg}</span>{/if}
            <span class="status" style={`color:${item.status === "failed" ? "var(--crit)" : "var(--mint)"}`}>
              {item.status}
            </span>
          </summary>
          <pre>{item.output || (item.status === "running" ? "running…" : "(no output)")}</pre>
        </details>
      {:else if item.type === "diff"}
        <div class="diff-card" use:ctx={diffMenu(item)}>
          <header>
            <span class="name">diff · {item.path}</span>
            {#if item.turn}<span class="meta">turn {item.turn}</span>{/if}
          </header>
          <pre>{item.text}</pre>
          <div class="foot">
            <button class="btn sm danger" onclick={() => onRevert(item.path)}>Revert</button>
          </div>
        </div>
      {/if}
    {/each}
  </div>

  {#if plan || snapshot?.scratchpad}
    <details class="plan-details" use:ctx={planMenu}>
      <summary>
        <span class="chip accent">plan</span>
        <span>{plan ? `${plan.split("\n").filter(Boolean).length} lines` : "no plan"}</span>
        <span class="pipe">·</span>
        <span class="plan-first">{plan ? plan.split("\n")[0] : "scratchpad only"}</span>
        {#if snapshot?.scratchpad}
          <span class="chip">{snapshot.scratchpad.split("\n").filter(Boolean).length} scratch</span>
        {/if}
        {#if mode === "plan" && plan && !busy}
          <button class="btn sm primary" onclick={(event) => {
            event.preventDefault();
            Promise.resolve(onSend("/approve")).catch(() => {});
          }}>Approve plan</button>
        {/if}
      </summary>
      {#if plan}
        <div class="fine">Plan</div>
        <pre>{plan}</pre>
      {/if}
      {#if snapshot?.scratchpad}
        <div class="fine">Scratchpad</div>
        <pre>{snapshot.scratchpad}</pre>
      {/if}
    </details>
  {/if}

  {#if busy}
    <div class="working-line" role="status" aria-live="polite">
      <!-- The Cerys, lit by mingled silver and gold.
           Light gathers into it while the prompt is read, and goes out from
           it while she writes. -->
      <svg class="cerys" class:gathering={turnPhase === "reading" || turnPhase === "waiting"}
           viewBox="-16 -16 32 32" aria-hidden="true">
        <circle class="cerys-ring" r="6" />
        <circle class="cerys-ring late" r="6" />
        <g class="cerys-star">
          <g transform="rotate(45)">
            <path class="cerys-minor" d="M0 -7 L1.2 -1.2 L7 0 L1.2 1.2 L0 7 L-1.2 1.2 L-7 0 L-1.2 -1.2Z" />
          </g>
          <path class="cerys-major" d="M0 -13 L1.7 -1.7 L13 0 L1.7 1.7 L0 13 L-1.7 1.7 L-13 0 L-1.7 -1.7Z" />
          <circle class="cerys-core" r="2" />
        </g>
      </svg>
      <span class="working-meta">
        {elapsedSeconds}s ·
        {#if turnPhase === "reading" && liveTurn?.source === "runner"}
          <span data-reading>{liveTurn.text}</span>
        {:else if turnPhase === "reading" && strataTurn}
          {#if strataTurn.prompt_read > 0}
            reading {compactTokens(strataTurn.prompt_read)} / {compactTokens(strataTurn.prompt_total)} prompt
          {:else}
            reading {compactTokens(strataTurn.prompt_total)} prompt
          {/if}
        {:else}
          ↓ {compactTokens(turnTokens)} tokens
        {/if}
        {#if turnRate > 0}· {turnRate >= 100 ? Math.round(turnRate).toLocaleString() : turnRate} tok/s{/if}
        · thinking with {snapshot?.think || "default"} effort
      </span>
      <span class="working-hint">Stop to interrupt</span>
    </div>
  {/if}

  <div class="composer-wrap"
       class:dragging
       role="region" aria-label="Message composer"
       ondragover={(event) => event.preventDefault()}
       ondragenter={dragEnter}
       ondragleave={dragLeave}
       ondrop={dropFiles}>
    {#if dragging}
      <div class="attach-drop" aria-hidden="true">Drop files to attach</div>
    {/if}
    <div class="composer" use:ctx={composerMenu}>
      {#if queued.length}
        <div class="queued-list" aria-label="Queued messages">
          {#each queued as item (item.id)}
            <div class="queued-chip" class:priority={item.priority} title={item.text}
                 use:ctx={queuedMenu(item)}>
              <span class="queued-tag">{item.priority ? "next" : "queued"}</span>
              <span class="queued-text">{item.text}</span>
              <button class="queued-now" type="button"
                      title="Send now — stop the current turn and run this message next"
                      onclick={(event) => {
                        event.stopPropagation();
                        onQueueSendNow(item.id);
                      }}>send now</button>
            </div>
          {/each}
        </div>
      {/if}
      {#if attachments.length}
        <div class="attach-list" aria-label="Attachments">
          {#each attachments as item (item.key)}
            <div class="attach-chip" use:ctx={attachMenu(item)} class:error={item.status === "error"}
                 class:uploading={item.status === "uploading"}>
              <span class="attach-glyph" aria-hidden="true">▣</span>
              <span class="attach-name" title={item.name}>{item.name}</span>
              <span class="attach-size">{sizeLabel(item.size)}</span>
              {#if item.binary}<span class="attach-tag">binary</span>{/if}
              {#if item.status === "uploading"}<span class="attach-tag">uploading…</span>{/if}
              {#if item.error}<span class="attach-error" title={item.error}>{item.error}</span>{/if}
              <button class="attach-remove" type="button"
                      aria-label={`Remove ${item.name}`}
                      title="Remove"
                      onclick={() => removeAttachment(item)}>×</button>
            </div>
          {/each}
        </div>
      {/if}
      {#if menu.length}
        <div class="offer" role="listbox" aria-label="What you can type">
          {#each menu as item, index (item.label)}
            <button type="button" role="option" aria-selected={index === chosen} class:chosen={index === chosen}
                    use:inSight={index === chosen} onmousedown={(event) => { event.preventDefault(); take(item); }}>
              <span class="offer-label">{item.label}</span><span class="offer-hint">{item.hint}</span></button>
          {/each}
        </div>
      {/if}
      <textarea rows="2" bind:this={textarea} bind:value={text} onkeydown={keydown} oninput={offer} onpaste={paste} onblur={() => { menu = []; }}
                placeholder={busy ? "Cerys is working… queue a message, or /btw <question> for a side answer"
                                  : "Message Cerys…  / for commands and skills, @ for a file, ! to run something yourself"}
                aria-label="Message Cerys" disabled={sending}></textarea>
      <input class="attach-input" type="file" multiple bind:this={fileInput}
             onchange={(event) => addFiles(event.currentTarget.files)}
             tabindex="-1" aria-hidden="true">
      <div class="composer-row">
        <button class="chip accent" onclick={onMode}>{mode}</button>
        <button class="chip attach-btn" type="button" onclick={pickFiles}
                disabled={busy || sending || attachments.length >= 3}
                title="Attach a file (2 MiB each, up to 3)">Attach</button>
        <span class="hint">Enter send · Shift+Tab mode · Ctrl K commands</span>
        {#if busy}
          <button class="btn danger" onclick={onCancel}
                  title="Stop the current turn; a queued message still runs next">Stop</button>
          <button class="btn primary" onclick={send} disabled={!canSend}
                  title="Queue this message; it runs as soon as the current turn finishes">
            {sending ? "Queueing…" : "Queue"}
          </button>
        {:else}
          <button class="btn primary" onclick={send} disabled={!canSend}>
            {sending ? "Sending…" : "Send"}
          </button>
        {/if}
      </div>
      {#if attachError}
        <div class="attach-note error" role="alert">{attachError}</div>
      {:else if attachments.length}
        <div class="attach-note">Attachments stay local until Cerys reads them; a cloud model sees them only then.</div>
      {:else}
        <div class="attach-note">Attach text or logs up to 2 MiB. Cerys reads them locally with her tools.</div>
      {/if}
    </div>
  </div>
</section>

<style>
  .offer { max-height: 232px; overflow-y: auto; margin: -2px -3px 0; border-bottom: 1px solid var(--line); padding-bottom: 5px; }
  .offer button { display: flex; align-items: baseline; gap: 12px; width: 100%; padding: 5px 8px; border: 0; border-radius: 7px; background: none; color: var(--ink); text-align: left; cursor: pointer; }
  .offer button.chosen { background: var(--overlay); }
  .offer-label { flex: none; font-family: var(--mono, monospace); font-size: 12px; color: var(--mint); }
  .offer-hint { min-width: 0; font-size: 11.5px; color: var(--ink-muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .composer-wrap { position: relative; }
  .composer-wrap.dragging .composer {
    border-color: var(--silk);
    box-shadow: 0 0 0 3px color-mix(in srgb, var(--silk) 18%, transparent);
  }
  .attach-drop {
    position: absolute; inset: 4px 18px 10px; z-index: 4;
    display: grid; place-items: center; border: 1px dashed var(--silk);
    border-radius: 12px; color: var(--silk); font-weight: 600;
    background: color-mix(in srgb, var(--base) 82%, transparent);
    pointer-events: none;
  }
  .attach-list { display: flex; flex-wrap: wrap; gap: 6px; padding: 8px 10px 0; }
  .attach-chip {
    display: inline-flex; align-items: center; gap: 6px; max-width: 100%;
    border: 1px solid var(--line-strong); background: var(--overlay);
    border-radius: 8px; padding: 3px 6px 3px 8px; font-size: 11px;
    color: var(--ink-muted); min-width: 0;
  }
  .attach-chip.error { border-color: color-mix(in srgb, var(--crit) 55%, var(--line)); }
  .attach-chip.uploading { opacity: .72; }
  .attach-glyph { color: var(--silk); }
  .attach-name {
    max-width: 210px; overflow: hidden; text-overflow: ellipsis;
    white-space: nowrap; color: var(--ink);
  }
  .attach-size { color: var(--ink-ghost); white-space: nowrap; }
  .attach-tag {
    border: 1px solid var(--line); border-radius: 999px; padding: 0 6px;
    font-size: 9.5px; color: var(--ink-faint); white-space: nowrap;
  }
  .attach-error {
    max-width: 220px; overflow: hidden; text-overflow: ellipsis;
    white-space: nowrap; color: var(--crit);
  }
  .attach-remove {
    border: 0; background: transparent; color: var(--ink-faint);
    padding: 0 2px; line-height: 1; font-size: 15px; border-radius: 4px;
  }
  .attach-remove:hover { color: var(--crit); background: var(--raised); }
  .attach-input {
    position: absolute; width: 1px; height: 1px; opacity: 0;
    pointer-events: none; left: -9999px;
  }
  .attach-btn { cursor: pointer; }
  .attach-btn:disabled { opacity: .45; cursor: not-allowed; }
  .attach-note {
    padding: 5px 4px 0; font-size: 10.5px; color: var(--ink-ghost);
  }
  .attach-note.error { color: var(--crit); }
  .queued-list { display: flex; flex-direction: column; gap: 5px; padding: 2px 2px 4px; }
  .queued-chip {
    display: flex; align-items: center; gap: 8px; min-width: 0;
    border: 1px dashed var(--line-strong); border-radius: 8px;
    padding: 4px 8px; background: var(--overlay);
  }
  .queued-tag {
    font-size: 9px; letter-spacing: .12em; text-transform: uppercase;
    color: var(--amber); flex: 0 0 auto;
  }
  .queued-text {
    color: var(--ink-muted); font-size: 11.5px; overflow: hidden;
    text-overflow: ellipsis; white-space: nowrap; flex: 1 1 auto; min-width: 0;
  }
  .queued-chip.priority {
    border-style: solid; border-color: color-mix(in srgb, var(--amber) 55%, var(--line-strong));
    background: color-mix(in srgb, var(--amber) 7%, var(--overlay));
  }
  .queued-chip.priority .queued-tag { color: var(--mint); }
  .queued-now {
    flex: 0 0 auto; border: 1px solid var(--line-strong); border-radius: 6px;
    background: var(--raised); color: var(--ink-muted); cursor: pointer;
    font-size: 10px; padding: 2px 6px; line-height: 1.3;
  }
  .queued-now:hover { color: var(--ink); border-color: var(--amber); }
  .mode-select {
    padding: 3px 7px; border-radius: 7px; border: 1px solid var(--line-strong);
    background: var(--raised); color: var(--ink); font-size: 11px;
    outline: none; cursor: pointer;
  }
  .mode-select:focus { border-color: var(--silk); }
  .plan-details {
    margin: 0 24px 8px; padding: 6px 9px; border: 1px solid var(--line);
    border-radius: 8px; background: var(--base);
  }
  .plan-details summary {
    display: flex; align-items: center; gap: 7px; cursor: pointer;
    list-style: none; font-size: 11.5px; color: var(--ink-muted);
  }
  .plan-details summary::-webkit-details-marker { display: none; }
  .plan-details .plan-first {
    flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
    color: var(--ink-faint);
  }
  .plan-details pre {
    margin: 6px 0 0; max-height: 240px; overflow: auto; white-space: pre-wrap;
    font-size: 11px; color: var(--ink-muted);
  }
</style>
