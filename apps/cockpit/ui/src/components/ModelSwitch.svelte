<script>
  // Which of Cerys's three slots is in use. It always means her own engine, whatever server the Model tab watches.
  import { slotOption } from "../lib/models.js";

  let { info = null, onActivate = async () => {}, onSettings = () => {} } = $props();

  let box = $state(null);
  const job = $derived(info?.job || {});
  const outside = $derived(info?.available && !info.active && info.current);

  // The box shows what she really runs: also after a refusal, and when something else switched her.
  const shown = $derived(job.running && job.slot ? String(job.slot) : info?.active ? String(info.active) : "");
  $effect(() => { if (box) box.value = shown; });

  async function pick(event) {
    const slot = Number(event.currentTarget.value);
    await onActivate(slot);
    if (box) box.value = shown;
  }
</script>

{#if info?.available}
  <div class="model-switch">
    <span class="faint label">Cerys uses</span>
    <select id="model-switch" bind:this={box} value={shown} onchange={pick} disabled={job.running}
            aria-label="Which of Cerys's models is in use" title="Cerys's own engine. The same as /model 1, 2 or 3.">
      {#if !shown}<option value="" disabled>{outside ? `${info.current_title} (in no slot)` : "no model"}</option>{/if}
      {#each info.slots as row (row.number)}
        <option value={String(row.number)} disabled={row.status !== "ready"} title={row.note}>{slotOption(row)}</option>
      {/each}
    </select>
    {#if job.running}
      <span class="spinner" aria-hidden="true"></span><span class="fine faint" role="status">{job.line || "switching…"}</span>
    {:else}
      <button class="btn sm ghost" onclick={onSettings}>Change slots</button>
    {/if}
  </div>
  {#if job.error && !job.running}<div class="notice error" role="alert">{job.error}</div>{/if}
{/if}

<style>
  .model-switch { display:flex; align-items:center; gap:9px; flex-wrap:wrap; }
  .label { font-size:11.5px; }
  .fine { font-size:11px; }
  select { padding:6px 9px; border-radius:7px; border:1px solid var(--line-strong); background:var(--base); color:var(--ink);
    outline:none; font:inherit; font-size:12px; max-width:min(440px, 60vw); }
  select:focus { border-color:var(--silk); }
  .notice.error { margin-top:8px; border-left-color:var(--crit); color:var(--crit); }
</style>
