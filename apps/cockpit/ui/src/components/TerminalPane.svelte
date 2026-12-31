<script>
  import { onMount, onDestroy, tick } from "svelte";
  import "@xterm/xterm/css/xterm.css";
  import { ctx, copyText, askCerys, toast } from "../lib/contextmenu.js";

  let {
    active = false,
    theme = "moonsilk",
    restartNonce = 0,
    onOpen = async () => ({}),
    onInput = async () => ({}),
    onResize = async () => ({}),
    onClose = async () => ({}),
    onSink = () => {},
    onState = () => {},
    onLocked = () => {},
  } = $props();

  let host = null;
  let term = null;
  let fit = null;
  let observer = null;
  let sessionId = $state(null);
  let state = $state("idle");
  let detail = $state("");
  let pending = [];
  let pendingInput = [];
  let inputQueue = Promise.resolve();
  let lastRestart = 0;
  let startedOnce = false;
  let cols = 80;
  let rows = 24;
  let disposed = false;

  function token(name) {
    return getComputedStyle(document.documentElement)
      .getPropertyValue(name).trim();
  }

  function terminalTheme() {
    return {
      background: token("--void") || "#000000",
      foreground: token("--ink") || "#d4d4d4",
      cursor: token("--silk") || "#ffffff",
      cursorAccent: token("--void") || "#000000",
      selectionBackground: token("--overlay") || "#333333",
      black: token("--void") || "#000000",
      red: token("--crit") || "#ff1e3c",
      green: token("--mint") || "#8fa88f",
      yellow: token("--amber") || "#c9a66b",
      blue: token("--ice") || "#7f9a9a",
      magenta: token("--silk") || "#c9b6f0",
      cyan: token("--ice") || "#9ccfd8",
      white: token("--ink") || "#d4d4d4",
      brightBlack: token("--ink-ghost") || "#6a6a6a",
      brightRed: token("--crit") || "#ff1e3c",
      brightGreen: token("--mint") || "#8fa88f",
      brightYellow: token("--sand") || "#e0c08a",
      brightBlue: token("--ice") || "#9ccfd8",
      brightMagenta: token("--silk-bright") || "#e3d6ff",
      brightCyan: token("--ice") || "#9ccfd8",
      brightWhite: token("--ink") || "#ffffff",
    };
  }

  function setState(next, message = "") {
    state = next;
    detail = message;
    onState(next, message);
  }

  function decode(data) {
    if (!data) return new Uint8Array(0);
    const binary = atob(data);
    const bytes = new Uint8Array(binary.length);
    for (let index = 0; index < binary.length; index += 1) {
      bytes[index] = binary.charCodeAt(index);
    }
    return bytes;
  }

  function handlePty(event) {
    if (!event) return;
    if (!sessionId) {
      pending.push(event);
      return;
    }
    if (event.id && event.id !== sessionId) return;
    if (event.type === "pty_output") {
      term?.write(decode(event.data));
    } else if (event.type === "pty_exit") {
      const code = event.code === null || event.code === undefined
        ? "unknown" : event.code;
      sessionId = null;
      pendingInput = [];
      setState("exited", `shell exited (${code})`);
      term?.write(`\r\n\x1b[2m[shell exited: ${code}]\x1b[0m\r\n`);
    }
  }

  // Right-click: the terminal's own copy/paste (xterm keeps its selection off the page's).
  const termMenu = () => {
    if (!term) return null;
    const selected = term.hasSelection() ? term.getSelection() : "";
    return {
      title: "Shell",
      text: false,
      items: [
        { label: "Copy", hint: "Ctrl+Shift+C", disabled: !selected, run: () => copyText(selected) },
        { label: "Paste", hint: "Ctrl+Shift+V", disabled: !sessionId, run: async () => {
          try { term.paste(await navigator.clipboard.readText()); }
          catch { toast("Press Ctrl+Shift+V to paste here"); }
          focusTerminal();
        } },
        { label: "Select all", run: () => term.selectAll() },
        { label: "Clear the screen", run: () => { term.clear(); focusTerminal(); } },
        selected ? { label: "Ask Cerys about the selection", run: () => askCerys(selected) } : null,
      ],
    };
  };

  function focusTerminal() {
    try { term?.focus(); } catch (error) { /* not mounted yet */ }
  }

  function queueInput(data) {
    const id = sessionId;
    if (!id) {
      // The shell is still starting; keep the keystrokes in order and replay
      // them once the PTY is open.
      pendingInput.push(data);
      return;
    }
    // One key per write used to race over HTTP: the gateway is threaded, so
    // two POSTs could reach the PTY out of order and produce "YEcho eOECNS".
    // Chain every write per session so the shell sees what the human typed.
    inputQueue = inputQueue.then(async () => {
      if (sessionId !== id) return;
      try {
        await onInput(id, data);
        if (state === "error") setState("running", "");
      } catch (error) {
        const message = error?.message || "input failed";
        if (message === "locked") {
          setState("locked", "session locked");
          onLocked();
          return;
        }
        if (/not found|not open|closed|expired/i.test(message)) {
          // The gateway lost the PTY (host restart, lock, or a stale id).
          // Clear it once instead of repeating an error on every keystroke.
          sessionId = null;
          pendingInput = [];
          setState("exited", "the shell session ended; press Restart");
          return;
        }
        setState("error", message);
      }
    });
  }

  function flushPending() {
    const ready = pending;
    pending = [];
    for (const event of ready) {
      if (!event.id || event.id === sessionId) handlePty(event);
    }
  }

  function geometry() {
    if (!fit || !host) return { cols: cols || 80, rows: rows || 24 };
    try { fit.fit(); } catch (error) { /* hidden */ }
    return {
      cols: Math.max(2, term?.cols || cols || 80),
      rows: Math.max(2, term?.rows || rows || 24),
    };
  }

  async function start() {
    if (!term || state === "starting" || state === "running" || disposed) return;
    startedOnce = true;
    setState("starting", "Starting the local shell…");
    term.reset();
    term.write("\x1b[2mCerys Desktop · local shell\x1b[0m\r\n");
    const size = geometry();
    try {
      const opened = await onOpen("shell", size.cols, size.rows);
      if (!opened?.id) throw new Error("the shell did not open a session");
      if (disposed) {
        onClose(opened.id).catch(() => {});
        return;
      }
      sessionId = opened.id;
      cols = opened.cols || size.cols;
      rows = opened.rows || size.rows;
      setState("running", opened.shell || "");
      flushPending();
      const queuedInput = pendingInput;
      pendingInput = [];
      for (const data of queuedInput) queueInput(data);
      focusTerminal();
    } catch (error) {
      sessionId = null;
      pendingInput = [];
      setState("error", error?.message || "Could not start the shell");
      term?.write(`\r\n\x1b[31m${detail || "shell unavailable"}\x1b[0m\r\n`);
    }
  }

  async function stop() {
    const id = sessionId;
    sessionId = null;
    pending = [];
    pendingInput = [];
    if (id) {
      try { await onClose(id); } catch (error) { /* already gone */ }
    }
    setState("idle", "Shell stopped");
  }

  async function restart() {
    if (state === "starting") return;
    await stop();
    term?.reset();
    await start();
  }

  function refit() {
    if (!active || !term || !host?.offsetWidth) return;
    try { fit.fit(); } catch (error) { return; }
    cols = term.cols;
    rows = term.rows;
    if (sessionId) onResize(sessionId, cols, rows).catch(() => {});
  }

  onMount(() => {
    let cleanup = () => {};
    (async () => {
      let Terminal;
      let FitAddon;
      try {
        const modules = await Promise.all([
          import("@xterm/xterm"),
          import("@xterm/addon-fit"),
        ]);
        Terminal = modules[0].Terminal;
        FitAddon = modules[1].FitAddon;
      } catch (error) {
        setState("error", "The terminal renderer could not load");
        return;
      }
      if (disposed) return;
      term = new Terminal({
        allowTransparency: true,
        convertEol: false,
        cursorBlink: true,
        fontFamily: '"JetBrains Mono", "Cascadia Code", Menlo, Consolas, monospace',
        fontSize: 12.5,
        lineHeight: 1.2,
        scrollback: 5000,
        theme: terminalTheme(),
      });
      fit = new FitAddon();
      term.loadAddon(fit);
      term.open(host);
      fit.fit();
      cols = term.cols;
      rows = term.rows;
      onSink(handlePty);
      const disposable = term.onData((data) => queueInput(data));
      host.addEventListener("pointerdown", focusTerminal, { passive: true });
      observer = new ResizeObserver(() => refit());
      observer.observe(host);
      cleanup = () => {
        onSink(null);
        try { disposable.dispose(); } catch (error) { /* disposed */ }
        try { host.removeEventListener("pointerdown", focusTerminal); } catch (error) { /* disposed */ }
        try { observer?.disconnect(); } catch (error) { /* disposed */ }
        const id = sessionId;
        sessionId = null;
        if (id) onClose(id).catch(() => {});
        try { term?.dispose(); } catch (error) { /* disposed */ }
        term = null;
        fit = null;
      };
      if (active) start();
    })();
    return () => {
      disposed = true;
      cleanup();
    };
  });

  $effect(() => {
    theme;
    if (term) term.options.theme = terminalTheme();
  });

  $effect(() => {
    if (!active) return;
    tick().then(() => {
      refit();
      if (sessionId) focusTerminal();
      // Start once when the panel first becomes visible and xterm is ready. Do not
      // auto-restart after an exit, a lock or an explicit stop; Restart is explicit.
      if (!startedOnce && term) {
        start();
      }
    });
  });

  $effect(() => {
    const nonce = restartNonce;
    if (nonce === lastRestart) return;
    lastRestart = nonce;
    if (term) restart();
  });

  onDestroy(() => { disposed = true; });
</script>

<div class="terminal-pane" aria-label="Integrated terminal">
  <div class="terminal-host" bind:this={host} use:ctx={termMenu}></div>
</div>

<style>
  .terminal-pane {
    height: 100%;
    min-height: 0;
    background: var(--void);
    overflow: hidden;
  }
  .terminal-host {
    height: 100%;
    width: 100%;
    padding: 4px 2px 0 6px;
    box-sizing: border-box;
  }
  .terminal-host :global(.xterm) { height: 100%; }
  .terminal-host :global(.xterm-viewport) { overflow-y: auto; }
</style>
