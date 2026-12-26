<script>
  import { ctx, copyText, askCerys, deleteItem } from "../../lib/contextmenu.js";
  import { relativeTime } from "../../lib/format.js";

  let {
    overview = null,
    live = null,
    section = "overview",
    selectedRun = "",
    onSection = () => {},
    onRun = () => {},
    onRefresh = () => {},
  } = $props();

  const SECTIONS = [
    ["ask", "?", "Ask", null],
    ["overview", "◇", "Research", null],
    ["runs", "▤", "Runs", "runs"],
    ["ideas", "✦", "Ideas", "ideas"],
    ["signals", "≋", "Signals", "signals"],
    ["predictions", "↗", "Predictions", "predictions"],
    ["council", "⚖", "Council", "councils"],
    ["settings", "⚙", "Settings", null],
  ];
  const TONE = { completed: "var(--mint)", partial: "var(--amber)", failed: "var(--crit)", running: "var(--silk)" };

  const stats = $derived(overview?.stats || {});
  const runs = $derived(overview?.runs || []);
  const provider = $derived.by(() => {
    const set = [...new Set(Object.values(overview?.routes || {}).map((r) => r.provider))];
    if (set.length !== 1) return set.length ? "mixed models" : "no model";
    return set[0] === "cerys" ? "Cerys's brain" : set[0] === "api" ? "an API" : "Ollama";
  });
</script>

<div class="rail-pinned">
  <h2>Think Tank</h2>
  <div class="rail-status">
    <span class="live-dot" class:busy={live?.running}
          style={live?.running ? "" : overview?.elsewhere ? "background:var(--amber)" : ""}></span>
    {#if live?.running}
      <span>running · {live.industry} · {live.progress || 0}%</span>
    {:else if overview?.elsewhere}
      <span>a run is going in {overview.elsewhere.where}</span>
    {:else}
      <span>idle · on {provider}</span>
    {/if}
  </div>
  {#if overview?.council?.running}
    <button class="rail-status rail-council" onclick={() => onSection("council")} title="Open the Council">
      <span class="live-dot busy" style="background:var(--rose)"></span>
      <span>council {overview.council.paused ? "paused" : "in session"} · {overview.council.motion}</span>
    </button>
  {/if}
  {#if overview && overview.available === false}
    <div class="rail-empty">{overview.error}</div>
  {:else if !overview}
    <div class="rail-empty">Opening the think-tank…</div>
  {/if}
</div>

<div class="rail-scroll">
  {#each SECTIONS as [id, glyph, label, count]}
    <button class="rail-item" class:active={section === id} onclick={() => onSection(id)}>
      <span class="glyph">{glyph}</span>{label}
      {#if count && stats[count] != null}<span class="meta">{stats[count]}</span>{/if}
    </button>
  {/each}

  <div class="rail-sep"></div>
  <div class="rail-section-head">
    <h2>Recent runs <span class="rail-count">{stats.runs ?? 0}</span></h2>
    <button class="rail-link" onclick={onRefresh}>Refresh</button>
  </div>
  {#if live?.running}
    <button class="rail-case" class:active={selectedRun && selectedRun === live.run_id}
            onclick={() => live.run_id ? onRun(live.run_id) : onSection("overview")}>
      <span class="swatch" style="background:var(--silk)"></span>
      <span class="label">{live.industry}</span>
      <span class="id">now</span>
    </button>
  {/if}
  {#each runs.slice(0, 10) as r (r.id)}
    {#if !(live?.running && r.id === live.run_id)}
      <button class="rail-case" class:active={selectedRun === r.id} onclick={() => onRun(r.id)}
              use:ctx={() => ({ title: `Run · ${r.industry}`, items: [
                { label: "Open the run", run: () => onRun(r.id) },
                { label: "Copy industry", run: () => copyText(r.industry) },
                { separator: true },
                deleteItem("thinktank_run", r.id, { label: "Delete run…", name: `the ${r.industry} run`,
                  disabled: r.status === "running" ? "The run is going: stop it first" : false,
                  detail: "Its ideas (and your ratings), signals, predictions, sources and report files go with it." }),
              ] })}
              title={`${r.industry} · ${r.status}`}>
        <span class="swatch" style={`background:${TONE[r.status] || "var(--ink-ghost)"}`}></span>
        <span class="label">{r.industry}</span>
        <span class="id">{relativeTime(r.started_at)}</span>
      </button>
    {/if}
  {:else}
    {#if overview?.available}<div class="rail-empty">No runs yet.</div>{/if}
  {/each}
</div>

<style>
  .rail-council { width:100%; border:0; background:transparent; border-radius:8px; text-align:left;
    color:var(--ink-muted); cursor:pointer; }
  .rail-council:hover { background:var(--raised); color:var(--ink); }
  .rail-council span:last-child { min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
</style>
