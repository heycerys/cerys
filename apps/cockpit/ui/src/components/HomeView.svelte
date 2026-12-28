<script>
  import { ctx, copyText } from "../lib/contextmenu.js";
  import TrailRibbon from "./TrailRibbon.svelte";
  import FirstModel from "./FirstModel.svelte";
  import { bytes, relativeTime, truncate } from "../lib/format.js";

  let {
    username = "",
    snapshot = {},
    timeline = [],
    approvals = [],
    prompts = [],
    theme = "moonsilk",
    mode = "chat",
    busy = false,
    sessionStarted = Date.now(),
    privacy = null,
    modules = [],
    onAsk = () => {},
    onLock = () => {},
    models = null,                     // slots_get, until she has a model
    onUseModel = async () => {},
    onModels = () => {},
    addons = [],                       // the add-ons of this copy (lib/addons.js)
  } = $props();


  function greeting(hour) {
    if (hour < 5) return "still up";
    if (hour < 12) return "good morning";
    if (hour < 18) return "good afternoon";
    return "good evening";
  }

  const parts = $derived(addons.filter((addon) => addon.Home));
  const states = $derived(addons.map((addon) => addon.status).filter(Boolean));
  const local = $derived(snapshot?.local !== false);

  const sessionMinutes = $derived(Math.max(0, Math.round((Date.now() - Number(sessionStarted || Date.now())) / 60000)));
  const sessionLabel = $derived(sessionMinutes < 1 ? "just opened" : `${sessionMinutes}m`);
  const modulesReady = $derived(modules.filter((module) => module.ready).length);
  const privacyClasses = $derived(
    Object.entries(privacy?.classes || {})
      .filter(([, count]) => count > 0)
      .sort((a, b) => b[1] - a[1]),
  );
  const privacyPurposes = $derived((privacy?.purposes || []).slice(0, 4));
  const privacyTotal = $derived(Number(privacy?.count || 0));
  const privacyBytes = $derived(Number(privacy?.bytes || 0));

  const trail = $derived.by(() => {
    const rows = [];
    for (const prompt of prompts.slice(0, 2)) {
      rows.push({
        id: `prompt:${prompt.id}`, kind: "prompt", glyph: "✳", at: "",
        title: "input waiting", detail: truncate(prompt.question || "Cerys needs a value", 96),
        action: onAsk,
      });
    }
    for (const approval of approvals.slice(0, 2)) {
      rows.push({
        id: `approval:${approval.id}`, kind: "approval", glyph: "⌁", at: "",
        title: "approval waiting", detail: truncate(approval.question || "a human receipt is needed", 96),
        action: onAsk,
      });
    }
    for (const addon of addons) rows.push(...(addon.trail || []));
    rows.sort((a, b) => {
      if (!a.at && b.at) return -1;
      if (a.at && !b.at) return 1;
      return String(b.at).localeCompare(String(a.at));
    });
    return rows.slice(0, 12);
  });

  const pulse = $derived.by(() => {
    const rows = [];
    if (busy) rows.push({ id: "busy", kind: "cerys", text: "Cerys is working", meta: "one turn" });
    for (const item of timeline.slice(-10).reverse()) {
      if (item.type === "tool") {
        rows.push({ id: item.id, kind: "tool", text: item.name || "tool", meta: item.status || "" });
      } else if (item.type === "notice" || item.type === "error") {
        rows.push({ id: item.id, kind: item.type, text: truncate(item.text, 88), meta: "" });
      } else if (item.type === "diff") {
        rows.push({ id: item.id, kind: "edit", text: `edited ${item.path}`, meta: "" });
      }
      if (rows.length >= 6) break;
    }
    if (rows.length < 6) {
      for (const approval of approvals.slice(0, 2)) {
        rows.push({ id: `a-${approval.id}`, kind: "approval", text: "approval waiting", meta: "one use" });
      }
      for (const prompt of prompts.slice(0, 2)) {
        rows.push({ id: `p-${prompt.id}`, kind: "prompt", text: "input waiting", meta: "" });
      }
    }
    return rows.slice(0, 6);
  });

  // Right-click menus on Home.
  const homeMenu = () => ({
    title: "Home",
    items: [
      { label: "Ask Cerys", run: onAsk },
      ...addons.flatMap((addon) => addon.homeMenu || []),
      { separator: true },
      { label: "Lock", run: onLock },
    ],
  });

  const pulseMenu = (row) => () => ({
    title: "Pulse",
    items: [
      { label: "Copy", run: () => copyText(`${row.kind} ${row.text}${row.meta ? ` · ${row.meta}` : ""}`) },
      { label: "Open the Repl", run: onAsk },
    ],
  });
</script>

<section class="home" aria-label="Home" use:ctx={homeMenu}>
  <div class="home-scroll">
    <FirstModel info={models} onUse={onUseModel} {onModels} />
    <header class="home-hero">
      <div class="hero-copy">
        <div class="hero-kicker">cerys desktop · local cockpit</div>
        <h1>{greeting(new Date().getHours())}, {username || "owner"}</h1>
        <p class="hero-meta">
          <span class="hero-local">{local ? "local" : "cloud"}</span>
          <span>{snapshot?.model || "no model"}</span>
          {#each states as text}<span>{text}</span>{/each}
          <span>session {sessionLabel}</span>
          <span>{mode}</span>
        </p>
        <div class="hero-actions">
          <button class="btn primary" onclick={onAsk}>Ask Cerys</button>
          {#each parts as part}<part.Home addon={part} part="actions" />{/each}
          <button class="btn ghost" onclick={onLock}>Lock</button>
        </div>
      </div>

      <div class="hero-art" aria-hidden="true">
        <svg class="hero-tree" viewBox="0 0 120 120" fill="none" stroke="currentColor"
             stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round">
          <path d="M60 108V52"></path>
          <path d="M60 74c-12-2-20-10-23-24 12 1 20 9 23 24Z"></path>
          <path d="M60 66c11-2 18-9 21-21-11 1-18 8-21 21Z"></path>
          <path d="M60 52c-9-3-14-10-15-21 9 2 14 9 15 21Z"></path>
          <path d="M60 52c9-3 14-10 15-21-9 2-14 9-15 21Z"></path>
          <circle cx="60" cy="26" r="3"></circle>
          <circle cx="43" cy="40" r="2"></circle>
          <circle cx="78" cy="38" r="2"></circle>
        </svg>
        <div class="hero-glow"></div>
      </div>

      {#each parts as part}<part.Home addon={part} part="hero" />{/each}
    </header>

    {#each parts as part}<part.Home addon={part} part="since" />{/each}

    <TrailRibbon events={trail} />

    {#each parts as part}<part.Home addon={part} part="body" />{/each}

    <div class="home-grid">
      <section class="home-panel" aria-label="Pulse">
        <div class="home-panel-head">
          <h2>Pulse</h2>
          <span class="sub">{busy ? "cerys working" : "quiet"}</span>
        </div>
        {#if pulse.length}
          <div class="pulse-list">
            {#each pulse as row (row.id)}
              <div class="pulse-row" use:ctx={pulseMenu(row)}>
                <span class="pulse-kind kind-{row.kind}">{row.kind}</span>
                <span class="pulse-text">{row.text}</span>
                {#if row.meta}<span class="pulse-meta">{row.meta}</span>{/if}
              </div>
            {/each}
          </div>
        {:else}
          <div class="home-empty">Nothing moving. Ask Cerys.</div>
        {/if}
      </section>

      <section class="home-panel" aria-label="System">
        <div class="home-panel-head">
          <h2>System</h2>
          <span class="sub">read-only</span>
        </div>
        <dl class="system-kv">
          <dt>runtime</dt><dd>{local ? "local · no network" : "cloud · configured"}</dd>
          <dt>cerys model</dt><dd>{snapshot?.model || "no model"}</dd>
          <dt>provider</dt><dd>{snapshot?.provider || "—"}</dd>
          <dt>theme</dt><dd>{theme}</dd>
          <dt>mode</dt><dd>{mode}</dd>
          <dt>modules</dt><dd>{modules.length ? `${modulesReady}/${modules.length} ready` : "registry unavailable"}</dd>
          <dt>workdir</dt><dd class="mono" title={snapshot?.workdir || ""}>{snapshot?.workdir || "—"}</dd>
          <dt>plan</dt><dd>{snapshot?.plan ? `${snapshot.plan.split("\n").filter(Boolean).length} lines` : "none"}</dd>
        </dl>
      </section>
    </div>

    <div class="home-grid">
      <section class="home-panel" aria-label="Privacy">
        <div class="home-panel-head">
          <h2>Privacy</h2>
          <span class="sub">egress · last 7 segments</span>
          <span class="spacer"></span>
          <span class="chip">{privacyTotal} row{privacyTotal === 1 ? "" : "s"}</span>
        </div>
        {#if privacy?.missed}
          <div class="review-note warn">{privacy.missed} request{privacy.missed === 1 ? " was" : "s were"} not recorded because your data was locked.</div>
        {/if}
        {#if !privacy?.available}
          <div class="home-empty">{privacy?.error || "The local ledger is unavailable."}</div>
        {:else if !privacyTotal}
          <div class="home-empty">No external egress recorded. Local model calls and denied actions leave no row.</div>
        {:else}
          <div class="chips" style="display:flex;flex-wrap:wrap;gap:5px;margin-bottom:10px">
            {#each privacyClasses as [name, count]}
              <span class="chip" class:warn={name === "private" || name === "secret"}>{name} {count}</span>
            {/each}
            <span class="chip">{bytes(privacyBytes)}</span>
          </div>
          <dl class="system-kv">
            <dt>latest</dt><dd class="mono" title={privacy.latest?.destination || ""}>{privacy.latest?.destination || "—"}</dd>
            <dt>when</dt><dd>{relativeTime(privacy.latest?.ts)}</dd>
          </dl>
          {#if privacyPurposes.length}
            <div class="pulse-list">
              {#each privacyPurposes as row (row.purpose)}
                <div class="pulse-row">
                  <span class="pulse-kind">{row.purpose}</span>
                  <span class="pulse-text">{row.count} request{row.count === 1 ? "" : "s"}</span>
                </div>
              {/each}
            </div>
          {/if}
        {/if}
      </section>

      <section class="home-panel" aria-label="Egress ledger">
        <div class="home-panel-head">
          <h2>Egress ledger</h2>
          <span class="sub">local · metadata only</span>
        </div>
        <div class="home-empty" style="text-align:left">
          <p style="margin:0 0 8px">Requests Cerys Desktop and Cerys make to the outside each write one owner-only row:
            destination, purpose, class, bytes, task/receipt and outcome. For a program that goes online by itself,
            like a coding job, the local search or curl in a command of Cerys's, the row names the program.</p>
          <p style="margin:0 0 8px">No URLs, payloads, DNS names in filenames or credentials are stored.
            A denied authorization writes no row because nothing left the machine. Her commands are
            recognised by their text, so a program Cerys Desktop doesn't know can be missing, and so is what you type yourself.</p>
          <p style="margin:0">Read it from a terminal with <code>cerys-desktop egress</code> or
            <code>cerys-desktop egress --summary</code>.</p>
        </div>
      </section>
    </div>
  </div>
</section>
