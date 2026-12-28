<script>
  // Agent View: every AI agent at work, live, on any of the owner's computers (agents_control.py). Asked for only while it is on screen.
  import { onMount } from "svelte";
  import { ctx } from "../lib/contextmenu.js";
  import { does, grouped, meta, span, stepText, summary } from "../lib/agents.js";

  let { onCommand = async () => ({}) } = $props();

  let info = $state(null);
  let error = $state("");
  let device = $state("");
  let clock = $state(Date.now() / 1000);
  let skew = 0, asking = false, asked = 0;

  const devices = $derived([...new Set((info?.agents || []).map((a) => a.device))].sort());
  const groups = $derived(grouped(info?.agents || [], devices.includes(device) ? device : ""));
  const settings = $derived(info?.settings || { on: true, details: false, hidden: [] });

  async function load() {
    if (asking || document.hidden) return;
    asking = true;
    const mine = ++asked;
    try {
      const got = await onCommand({ type: "agents_get" });
      if (mine === asked) { info = got; skew = got.now - Date.now() / 1000; clock = got.now; }
    } catch (problem) {
      if (mine === asked) info = { available: false, error: problem?.message || "Agent View can't be read", agents: [], settings };
    } finally { asking = false; }
  }

  async function choose(change) {
    error = "";
    asked += 1;                          // an answer still on its way is from before this
    try { await onCommand({ type: "agents_set", ...change }); } catch (problem) { error = problem?.message || "That didn't work"; }
    asking = false;
    await load();
  }

  onMount(() => {
    load();
    const look = setInterval(load, 1500), tick = setInterval(() => { clock = Date.now() / 1000 + skew; }, 1000);
    return () => { clearInterval(look); clearInterval(tick); };
  });

  const menu = (a) => () => ({ title: a.name, items: [
    a.project ? { label: `Never show ${a.project}`, run: () => choose({ hidden: [...settings.hidden, a.project] }) } : null,
    { label: `Only ${a.device}`, run: () => { device = a.device; } },
  ] });
  const time = (at) => new Date(at * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit", second: "2-digit" });
</script>

<div class="view agents-view">
  <div class="view-head">
    <div class="grow">
      <h1>Agent View</h1>
      <p role="status">{summary(info)}</p>
    </div>
    <div class="head-actions">
      {#if devices.length > 1}
        <div class="devices" role="group" aria-label="Computer">
          <button class="chip" class:accent={!device} aria-pressed={!device} onclick={() => { device = ""; }}>All computers</button>
          {#each devices as d}<button class="chip" class:accent={device === d} aria-pressed={device === d} onclick={() => { device = d; }}>{d}</button>{/each}
        </div>
      {/if}
    </div>
  </div>

  <div class="scroll">
    {#if error}<div class="notice error" role="alert">{error}</div>{/if}
    {#each groups as [state, title, rows] (state)}
      <h2 class="group-title">{title}</h2>
      <div class="cards">
        {#each rows as a (a.id)}
          <article class="agent {state}" data-agent={a.kind} use:ctx={menu(a)}>
            <header><i class="dot"></i><strong>{a.name}</strong><span class="chip">{a.device}</span></header>
            <p class="does">{does(a)}</p>
            <p class="meta"><span>{meta(a)}</span><span class="mono">{span(clock - a.since)}</span></p>
            {#if typeof a.progress === "number"}<div class="scan-progress"><i style={`width:${Math.min(100, a.progress)}%`}></i></div>{/if}
            {#if a.steps.length && state !== "ended"}
              <ol>
                {#each a.steps.slice(0, state === "idle" ? 3 : 6) as s}<li class:bad={s.ok === false}><span>{stepText(s)}</span><time>{time(s.at)}</time></li>{/each}
              </ol>
            {/if}
          </article>
        {/each}
      </div>
    {/each}
    {#if info?.available && settings.on && !groups.length}
      <div class="empty">Nobody is at work. Claude Code, OpenCode, Cerys, the Think Tank and what else runs in Cerys Desktop show up here as soon as they start.</div>
    {/if}

    <div class="scan-card shown">
      <label><input id="ag-on" type="checkbox" checked={settings.on} onchange={(e) => choose({ on: e.currentTarget.checked })}> Agent View</label>
      <label><input id="ag-details" type="checkbox" checked={settings.details} onchange={(e) => choose({ details: e.currentTarget.checked })}> Names of the files they work on</label>
      {#each settings.hidden as name}
        <span class="chip">{name} is hidden <button class="btn sm ghost" onclick={() => choose({ hidden: settings.hidden.filter((h) => h !== name) })}>Show again</button></span>
      {/each}
      <p class="faint">Which agent, on which computer, in which project, and what kind of thing it is doing. Never prompts, answers, commands or what is in a file.
        Nothing is stored. The phone app shows the same.</p>
    </div>
  </div>
</div>

<style>
  .agents-view { display:flex; flex-direction:column; min-height:0; height:100%; }
  .scroll { flex:1; min-height:0; overflow:auto; padding:4px 24px 24px; }
  .devices { display:flex; gap:6px; flex-wrap:wrap; }
  .devices .chip { cursor:pointer; }
  .group-title { margin:18px 0 9px; font-size:11px; letter-spacing:.1em; text-transform:uppercase; color:var(--ink-faint); font-weight:650; }
  .cards { display:grid; grid-template-columns:repeat(auto-fill, minmax(300px, 1fr)); gap:12px; align-items:start; }
  .agent { border:1px solid var(--line); border-radius:12px; background:var(--raised); padding:13px 14px; min-width:0; }
  .agent.waiting { border-color:var(--amber); }
  .agent.idle, .agent.ended, .agent.quiet { background:transparent; }
  header { display:flex; align-items:center; gap:8px; font-size:12.5px; }
  header strong { min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  header .chip { margin-left:auto; flex:none; }
  .dot { flex:none; width:8px; height:8px; border-radius:50%; background:var(--ink-ghost); }
  .working .dot { background:var(--mint); animation:pulse 1.6s ease-in-out infinite; }
  .waiting .dot { background:var(--amber); }
  .does { margin:9px 0 5px; font-size:16px; color:var(--ink); overflow-wrap:anywhere; }
  .idle .does, .ended .does, .quiet .does { font-size:13px; color:var(--ink-muted); }
  .meta { display:flex; justify-content:space-between; gap:10px; margin:0; font-size:11.5px; color:var(--ink-faint); }
  .meta span:first-child { min-width:0; overflow-wrap:anywhere; }
  .scan-progress { margin-top:9px; }
  ol { list-style:none; margin:10px 0 0; padding:8px 0 0; border-top:1px solid var(--line); }
  li { display:flex; justify-content:space-between; gap:10px; padding:2.5px 0; font-size:11.5px; color:var(--ink-faint); }
  li:first-child { color:var(--ink-muted); }
  li span { min-width:0; overflow-wrap:anywhere; }
  li.bad span { color:var(--crit); }
  time { flex:none; font-size:10.5px; font-variant-numeric:tabular-nums; }
  .shown { margin-top:22px; display:flex; flex-wrap:wrap; gap:8px 20px; align-items:center; font-size:12.5px; }
  .shown label { display:inline-flex; gap:7px; align-items:center; cursor:pointer; }
  .shown p { flex-basis:100%; margin:0; font-size:11.5px; }
  @keyframes pulse { 50% { opacity:.35; } }
  @media (prefers-reduced-motion: reduce) { .working .dot { animation:none; } }
</style>
