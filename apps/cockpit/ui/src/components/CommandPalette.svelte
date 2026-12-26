<script>
  import { tick } from "svelte";
  import { SETTINGS_SECTIONS } from "../lib/settings.js";

  let {
    open = false,
    onClose = () => {},
    onView = () => {},
    addons = [],
    onTheme = () => {},
    onFullscreen = () => {},
    onLock = () => {},
    onVoice = () => {},
    onThinkTank = () => {},
    onModel = () => {},
    onPlanner = () => {},
    onSettings = () => {},
  } = $props();

  let query = $state("");
  let selected = $state(0);
  let inputEl = $state(null);

  const fixed = $derived([
    { id: "home", label: "Open Home", hint: "1", kind: "view", value: "home" },
    { id: "brain", label: "Open Brain", hint: "2", kind: "view", value: "brain" },
    { id: "brain-voice", label: "Brain · Talk to Cerys (voice mode)", kind: "voice" },
    { id: "thinktank", label: "Open Think Tank", hint: "3", kind: "view", value: "thinktank" },
    { id: "thinktank-run", label: "Think Tank · New run", kind: "tt", value: "overview" },
    { id: "thinktank-ideas", label: "Think Tank · Ideas", kind: "tt", value: "ideas" },
    { id: "thinktank-predictions", label: "Think Tank · Predictions", kind: "tt", value: "predictions" },
    { id: "thinktank-ask", label: "Think Tank · Ask", kind: "tt", value: "ask" },
    { id: "thinktank-council", label: "Think Tank · Council", kind: "tt", value: "council" },
    { id: "thinktank-settings", label: "Think Tank · Settings", kind: "tt", value: "settings" },
    { id: "model", label: "Open Model", hint: "4", kind: "view", value: "model" },
    { id: "model-overview", label: "Model · Overview", kind: "model", value: "overview" },
    { id: "model-models", label: "Model · Her models", kind: "model", value: "models" },
    { id: "model-serving", label: "Model · Serving", kind: "model", value: "serving" },
    { id: "model-requests", label: "Model · Requests", kind: "model", value: "requests" },
    { id: "model-engine", label: "Model · Engine", kind: "model", value: "engine" },
    { id: "model-hardware", label: "Model · Hardware", kind: "model", value: "hardware" },
    { id: "model-logs", label: "Model · Logs", kind: "model", value: "logs" },
    { id: "model-connection", label: "Model · Connection", kind: "model", value: "connection" },
    { id: "planner", label: "Open Planner", hint: "5", kind: "view", value: "planner" },
    { id: "planner-calendar", label: "Planner · Calendar", kind: "planner", value: ["calendar"] },
    { id: "planner-notes", label: "Planner · Notes", kind: "planner", value: ["notes"] },
    { id: "planner-event", label: "Planner · New event", kind: "planner", value: ["calendar", { create: true }] },
    { id: "planner-note", label: "Planner · New note", kind: "planner", value: ["notes", { create: true }] },
    { id: "agents", label: "Open Agent View", kind: "view", value: "agents" },
    { id: "editor", label: "Open Editor", hint: "6", kind: "view", value: "editor" },
    { id: "cerys", label: "Open Repl", hint: "7", kind: "view", value: "cerys" },
    ...addons.flatMap((one) => (one.palette || []).map((row) => ({ ...row, kind: "addon" }))),
    ...addons.map((one, i) => ({ id: one.tab, label: `Open ${one.label}`, hint: String(8 + i), kind: "view", value: one.tab })),
    { id: "settings", label: "Open Settings", hint: "Ctrl+,", kind: "settings", value: "general" },
    ...SETTINGS_SECTIONS.slice(1).map(([id, , label]) => (
      { id: `settings-${id}`, label: `Settings · ${label}`, kind: "settings", value: id })),
    { id: "theme", label: "Switch theme", kind: "theme" },
    { id: "fullscreen", label: "Toggle fullscreen", hint: "F11", kind: "fullscreen" },
    { id: "lock", label: "Lock session", kind: "lock" },
  ]);

  let items = $derived.by(() => {
    const needle = query.trim().toLowerCase();
    const list = fixed.filter((item) => !needle || item.label.toLowerCase().includes(needle));
    if (needle.length >= 2) {
      const words = query.trim();
      for (const one of addons.filter((x) => x.search)) {
        list.push({ id: `search-${one.tab}`, label: `${one.search[0]} “${words}”`, kind: "search", run: () => one.search[1](words) });
      }
    }
    return list;
  });

  $effect(() => {
    if (open) {
      query = "";
      selected = 0;
      tick().then(() => inputEl?.focus());
    }
  });

  $effect(() => {
    if (selected >= items.length) selected = Math.max(0, items.length - 1);
  });

  function run(item) {
    if (!item) return;
    if (item.kind === "view") onView(item.value);
    else if (item.run) item.run();
    else if (item.kind === "voice") { onView("brain"); onVoice(); }
    else if (item.kind === "tt") onThinkTank(item.value);
    else if (item.kind === "model") onModel(item.value);
    else if (item.kind === "planner") onPlanner(...item.value);
    else if (item.kind === "settings") onSettings(item.value);
    else if (item.kind === "theme") onTheme();
    else if (item.kind === "fullscreen") onFullscreen();
    else if (item.kind === "lock") onLock();
    onClose();
  }

  function keydown(event) {
    if (event.key === "Escape") { event.preventDefault(); onClose(); }
    else if (event.key === "ArrowDown") {
      event.preventDefault();
      selected = items.length ? (selected + 1) % items.length : 0;
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      selected = items.length ? (selected - 1 + items.length) % items.length : 0;
    } else if (event.key === "Enter") {
      event.preventDefault();
      run(items[selected]);
    }
  }
</script>

{#if open}
  <div class="palette" role="presentation" onclick={(event) => { if (event.target === event.currentTarget) onClose(); }}>
    <div class="palette-box" role="dialog" aria-modal="true" aria-label="Command palette">
      <input bind:this={inputEl} bind:value={query} onkeydown={keydown}
             placeholder="Type a command or search…" aria-label="Command">
      <ul>
        {#each items as item, index}
          <li>
            <button type="button" class="palette-option" class:sel={index === selected}
                    onclick={() => run(item)} onmouseenter={() => { selected = index; }}>
              <span>{item.kind === "addon" || item.kind === "tt" ? "◎" : item.kind === "model" ? "◈" : item.kind === "planner" ? "▦" : item.kind === "view" ? "◆" : item.kind === "search" ? "⌕" : item.kind === "voice" ? "◉" : "◐"}</span>
              <span>{item.label}</span>
              {#if item.hint}<span class="kbd" style="margin-left:auto">{item.hint}</span>{/if}
            </button>
          </li>
        {/each}
        {#if !items.length}
          <li class="faint">No matching command</li>
        {/if}
      </ul>
      <div class="foot">↑↓ move · ⏎ open · Esc close · everything is local</div>
    </div>
  </div>
{/if}
