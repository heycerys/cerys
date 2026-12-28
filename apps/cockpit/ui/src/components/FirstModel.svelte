<script>
  // She has no model yet: offers the one that is on this computer already, or says how to get one (Cerys's scripts/local_models.py,
  // first_start). Nothing is chosen, loaded or downloaded without the click.
  import { fitWord, modelSize } from "../lib/models.js";

  let { info = null, onUse = async () => {}, onModels = () => {} } = $props();

  const start = $derived(info?.start || { chosen: true });
  const offer = $derived(start.offer);
  const job = $derived(info?.job || {});
  const facts = $derived(offer ? [modelSize(offer.size_bytes), fitWord({ fit: offer.fit?.word }), offer.best_why || offer.where].filter(Boolean).join(" · ") : "");
</script>

{#if info?.available && !start.chosen}
  <div class="scan-card first-model" role="region" aria-label="Her first model">
    <div class="scan-card-head">
      <div class="grow">
        <h2>{offer ? "Cerys has no model yet, and one is here already" : "Cerys has no model yet"}</h2>
        {#if offer}<p><strong>{offer.title}</strong> <span class="faint">{facts}</span></p>
        {:else}<p class="muted">{start.hint}</p>{/if}
        {#if job.running}<p class="fine faint" role="status">{job.line || "Starting…"}</p>
        {:else if job.error}<p class="fine crit" role="alert">{job.error}</p>
        {:else if offer}<p class="fine faint">It is loaded and tested with a few fixed questions first. Nothing leaves this computer.</p>{/if}
      </div>
      {#if job.running}<span class="spinner" aria-hidden="true"></span>{/if}
      {#if offer}<button class="btn sm primary" disabled={job.running} onclick={() => onUse(offer.name)}>Use this one</button>{/if}
      <button class="btn sm" onclick={onModels}>{offer ? "See all models" : "Models"}</button>
    </div>
  </div>
{/if}

<style>
  .first-model { border-color:color-mix(in srgb, var(--silk) 45%, var(--line)); margin-bottom:16px; }
  p { font-size:12.5px; line-height:1.55; margin:5px 0 0; overflow-wrap:anywhere; }
  .fine { font-size:11px; }
  .crit { color:var(--crit); }
</style>
