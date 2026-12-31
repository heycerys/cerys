<script>
  // Setting up one new model with Strata's own setup (slots_control.py). Nothing starts before "Set up" is pressed here,
  // and nothing is downloaded before the second question, which names what it would fetch.
  import { untrack } from "svelte";
  import { modelSize } from "../../lib/models.js";

  let { name = "", setup = {}, busy = false, onCommand, onReload = async () => {}, onClose = () => {} } = $props();

  let plan = $state(null);
  let label = $state("");
  let error = $state("");
  let dismissed = $state(false);
  let card = $state(null);

  const result = $derived(dismissed ? null : setup.result);
  const failed = $derived(dismissed ? "" : setup.error);

  $effect(() => { card?.scrollIntoView({ block: "nearest" }); });

  $effect(() => {
    const wanted = name;                       // only a newly chosen model asks for a plan, not the end of a setup
    if (!wanted || untrack(() => setup.running)) return;
    plan = null;
    error = "";
    dismissed = true;
    onCommand({ type: "slots_plan", name: wanted }).then((answer) => {
      if (wanted === name) { plan = answer; label = answer.label || ""; }
    }).catch((e) => { error = e?.message || "Strata couldn't look at it"; });
  });

  async function start(which, download) {
    error = "";
    dismissed = false;
    try { await onCommand({ type: "slots_setup", name: which, label, download }); }
    catch (e) { error = e?.message || "Setup didn't start"; }
    await onReload();
  }

  async function cancel() {
    try { await onCommand({ type: "slots_setup_cancel" }); }
    catch (e) { error = e?.message || "It couldn't be cancelled"; }
  }

  function close() {
    dismissed = true;
    plan = null;
    onClose();
  }

  const total = (files) => files.reduce((sum, f) => sum + (f.size_bytes || 0), 0);
</script>

{#if name || setup.running || result || failed}
  <div class="scan-card setup-card" bind:this={card}>
    <div class="scan-card-head">
      <div class="grow"><h2>{setup.running ? `Setting up ${setup.title}` : result?.done ? `${result.title} is ready` : `Set up ${plan?.model?.title || setup.title || "a model"}`}</h2></div>
      {#if setup.running}<button class="btn sm danger" onclick={cancel}>Cancel</button>
      {:else}<button class="btn sm ghost" onclick={close}>Close</button>{/if}
    </div>

    {#if setup.running}
      <div class="live"><span class="spinner" aria-hidden="true"></span><span role="status">{setup.line || "Starting…"}</span></div>
      <p class="fine faint">This can take several minutes. It pauses while Cerys answers. You can leave this page.</p>
    {:else if result?.done}
      <p class="small muted">You can put it in a slot now. The first time she uses it, it gets a short test: if it can't answer or use tools, she
        goes back to the model she has.</p>
      {#each result.warnings || [] as warning}<p class="fine warn">{warning}</p>{/each}
    {:else if result?.needs_download}
      <div class="notice">Something is missing, and nothing was downloaded. {result.why}</div>
      {#if result.files?.length}
        <div class="table-wrap"><table><thead><tr><th>File</th><th>Size</th><th>From</th></tr></thead><tbody>
          {#each result.files as file}<tr class="still"><td class="mono">{file.name}</td><td>{modelSize(file.size_bytes) || "?"}</td><td class="mono">{file.source || "?"}</td></tr>{/each}
        </tbody></table></div>
      {:else}<p class="small muted">Strata didn't say how big it is. Its models can be tens of GB.</p>{/if}
      <div class="scan-actions after">
        <button class="btn primary" disabled={busy} onclick={() => start(setup.name, true)}>Download{result.files?.length ? ` ${modelSize(total(result.files))}` : ""} and set up</button>
        <span class="faint small">Strata downloads it. The site it comes from sees your internet address.</span>
      </div>
    {:else if failed}
      <div class="notice error" role="alert">{failed}</div>
      <p class="fine faint">Nothing was changed, and what setup had made was removed.</p>
    {:else if plan}
      {#if plan.blocked}
        <div class="notice error">{plan.blocked}</div>
      {:else}
        <label class="scan-field"><span>Name</span><input bind:value={label} maxlength="60" spellcheck="false"></label>
        <dl class="kv facts">
          <dt>Runs as</dt><dd>{plan.runs_as}</dd>
          <dt>Context</dt><dd>{plan.context.toLocaleString()} tokens, {plan.kv} cache</dd>
          <dt>Pictures</dt><dd>{plan.pictures ? "yes" : "no, there is no picture reader beside it"}</dd>
          <dt>Disk space</dt><dd>up to {modelSize(plan.need_bytes)} of {modelSize(plan.free_bytes)} free</dd>
        </dl>
        {#each plan.notes as note}<p class="fine warn">{note}</p>{/each}
        <div class="scan-actions after">
          <button class="btn primary" disabled={busy || !label.trim()} onclick={() => start(name, false)}>Set up</button>
          <span class="faint small">Uses Strata's own setup and writes to its folder. Your model files are not changed, and nothing is downloaded without asking.</span>
        </div>
      {/if}
    {:else if !error}
      <div class="live"><span class="spinner" aria-hidden="true"></span><span>Strata is looking at the files…</span></div>
    {/if}
    {#if error}<div class="notice error" role="alert">{error}</div>{/if}
  </div>
{/if}

<style>
  .setup-card { border-color:color-mix(in srgb, var(--silk) 45%, var(--line)); }
  .live { display:flex; align-items:center; gap:9px; font-size:12.5px; color:var(--ink-muted); }
  .fine { font-size:11px; line-height:1.5; margin:7px 0 0; }
  .small { font-size:11.5px; line-height:1.5; margin:0; }
  .warn { color:var(--amber); }
  .facts { margin:12px 0 0; justify-content:start; }
  .facts dd { text-align:left; }
  .after { margin-top:12px; }
  .scan-actions .small { flex:1; min-width:220px; }
  .notice { margin:0 0 10px; }
  .notice.error { border-left-color:var(--crit); color:var(--crit); }
  .still td { cursor:default; }
</style>
