<script>
  import { ctx } from "../lib/contextmenu.js";
  let {
    view = "home",
    username = "",
    mode = "chat",
    theme = "moonsilk",
    addons = [],
    fullscreen = false,
    modules = [],
    approvalsCount = 0,
    promptsCount = 0,
    voiceOn = false,
    local = true,
    model = "",
    onModels = () => {},
    onView = () => {},
    onApprovals = () => {},
    onTheme = () => {},
    onSettings = () => {},
    onFullscreen = () => {},
    onLock = () => {},
    onPalette = () => {},
  } = $props();

  const fallback = {
    cerys: "Repl",
    editor: "Editor",
  };

  const tabs = $derived.by(() => {
    const byId = new Map((modules || []).map((module) => [module.id, module]));
    return [
      ["home", "Home", true, ""],
      ["brain", "Brain", true, ""],
      ["thinktank", "Think Tank", true, ""],
      ["model", "Model", true, ""],
      ["planner", "Planner", true, ""],
      ["agents", "Agents", true, ""],
      ...["editor", "cerys", ...addons.map((one) => one.tab)].map((id) => {
        const module = byId.get(id);
        return [id, module?.label || fallback[id] || addons.find((one) => one.tab === id)?.label, module ? module.ready : true,
                module?.hint || ""];
      }),
    ];
  });
</script>

<header class="topbar">
  <div class="brand">
    <span class="mark" aria-hidden="true">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"
           stroke-linecap="round" stroke-linejoin="round">
        <circle cx="12" cy="12" r="8.6"/><circle cx="12" cy="12" r="2.4"/><path d="M12 3.4v6.2M12 14.4v6.2M4.6 7.7l5.3 3.1M14.1 13.2l5.3 3.1M4.6 16.3l5.3-3.1M14.1 10.8l5.3-3.1"/>
      </svg>
    </span>
    <div>
      <div class="word">Cerys Desktop</div>
      <div class="sub">local cockpit</div>
    </div>
  </div>

  <div class="tabs" role="tablist" aria-label="Modules">
    {#each tabs as [id, label, ready, hint]}
      <button class="tab" class:unavailable={!ready} role="tab" aria-selected={view === id}
              title={ready ? label : `${label} is unavailable${hint ? `: ${hint}` : ""}`}
              onclick={() => onView(id)}
              use:ctx={() => ({ title: label, items: [
                { label: view === id ? `On ${label}` : `Open ${label}`, disabled: view === id, run: () => onView(id) },
              ] })}>
        <span class="dot"></span>{label}
      </button>
    {/each}
  </div>

  <div class="topmeta">
    <button class="chip" onclick={onPalette} title="Command palette (Ctrl/Cmd+K)"
            style="cursor:pointer">⌘K</button>
    {#if voiceOn}
      <button class="chip crit" onclick={() => onView("brain")}
              title="Voice mode is on: the mic is live. Open the Brain to end it.">
        <span class="dot"></span>mic live
      </button>
    {/if}
    {#if approvalsCount || promptsCount}
      <button class="chip warn" onclick={onApprovals}
              title="Cerys is waiting for you: approvals or a prompt">
        waiting · {approvalsCount + promptsCount}
      </button>
    {/if}
    {#if local}
      <span class="chip good" title="What you say to Cerys stays on this computer"><span class="dot"></span>local</span>
    {:else}
      <button class="chip warn" onclick={onModels} title="What you say to Cerys is sent there. Click to change her model.">
        <span class="dot"></span>leaves this computer · {model}</button>
    {/if}
    {#each addons as one}
      {#if one.chip}<span class="chip" title={one.chip.title}>{one.chip.text}</span>{/if}
    {/each}
    <span class="chip">{mode}</span>
    <button class="iconbtn" onclick={onFullscreen} aria-pressed={fullscreen}
            aria-label={fullscreen ? "Exit fullscreen" : "Enter fullscreen"}
            title={fullscreen ? "Exit fullscreen (F11)" : "Fullscreen (F11)"}>
      {#if fullscreen}
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor"
             stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">
          <path d="M9 3v4a2 2 0 0 1-2 2H3M15 3v4a2 2 0 0 0 2 2h4M9 21v-4a2 2 0 0 0-2-2H3M15 21v-4a2 2 0 0 1 2-2h4"/>
        </svg>
      {:else}
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor"
             stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">
          <path d="M8 3H5a2 2 0 0 0-2 2v3M16 3h3a2 2 0 0 1 2 2v3M8 21H5a2 2 0 0 1-2-2v-3M16 21h3a2 2 0 0 0 2-2v-3"/>
        </svg>
      {/if}
    </button>
    <button class="iconbtn" onclick={onTheme} aria-label="Switch theme"
            title="Switch theme ({theme})">
      <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor"
           stroke-width="1.7" stroke-linecap="round">
        <circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M2 12h2M20 12h2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M19.1 4.9l-1.4 1.4M6.3 17.7l-1.4 1.4"/>
      </svg>
    </button>
    <button class="iconbtn" onclick={onSettings} aria-label="Settings" aria-pressed={view === "settings"}
            title="Settings (Ctrl+,)">
      <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor"
           stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">
        <circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .34 1.87l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.7 1.7 0 0 0-2.88 1.2V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-2.9-1.2l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06A1.7 1.7 0 0 0 3.1 14H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.2-2.9l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06A1.7 1.7 0 0 0 10 3.1V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 2.9 1.2l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.7 1.7 0 0 0 1.2 2.87H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/>
      </svg>
    </button>
    <button class="iconbtn" onclick={onLock} aria-label="Lock session"
            title={username ? `Lock session (${username})` : "Lock session"}>
      <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor"
           stroke-width="1.7" stroke-linecap="round">
        <rect x="5" y="11" width="14" height="9" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>
      </svg>
    </button>
  </div>
</header>
