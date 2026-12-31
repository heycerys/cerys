<script>
  // Which model is Model 1, 2 and 3 (slots_control.py), and every other model on this computer with what can run it: one click
  // tests it, then she uses it. Changing an inactive slot saves a choice and nothing else.
  import { blockedReason, fitWord, modelOption, modelSize, oneClick, runsOn, STATES, usableOn, useQuestion, withConsent } from "../../lib/models.js";
  import FirstModel from "../FirstModel.svelte";
  import LightOffer from "../LightOffer.svelte";
  import ApiModels from "./ApiModels.svelte";
  import ModelSetup from "./ModelSetup.svelte";

  let { info = null, onCommand, onReload = async () => {} } = $props();

  let error = $state("");
  const job = $derived(info?.job || {});
  const setup = $derived(info?.setup || {});
  const working = $derived(!!(job.running || setup.running));
  const others = $derived((info?.models || []).filter((m) => m.status !== "ready" || oneClick(m)));
  const used = $derived((info?.models || []).filter((m) => m.runner));
  let program = $state({});               // the program chosen for a model that more than one can run

  async function use(model) {
    const ways = usableOn(model), on = program[model.name] || ways[0]?.runner;
    const how = ways.find((r) => r.runner === on)?.title || model.where;
    if (window.confirm(useQuestion(model, how))) await run({ type: "slots_use", name: model.name, on: ways.length > 1 ? on : "" });
  }
  let planned = $state("");               // the model whose setup card is open
  let path = $state("");

  async function addPlace(event) {
    event.preventDefault();
    await run({ type: "slots_place_add", path: path.trim() });
    if (!error) path = "";
  }
  const outside = $derived(info?.available && !info.active && info.current);

  async function run(request) {
    error = "";
    try { await withConsent(onCommand, request); }
    catch (e) { error = e?.message || "That didn't work"; }
    await onReload();
  }

  async function choose(event, row) {
    const box = event.currentTarget;
    const name = box.value;
    if (name === row.name) return;
    if (!name) await run({ type: "slots_clear", slot: row.number });
    else {
      const model = (info?.models || []).find((m) => m.name === name);
      const ask = !model || model.remote ? "" : `Switch Cerys to ${model.title}?\n\nShe uses this slot now. She restarts everywhere, also on your phone, and her next answer waits for the model to load.`;
      if (!row.active) await run({ type: "slots_set", slot: row.number, name });
      else if (!ask || window.confirm(ask)) await run({ type: "slots_set", slot: row.number, name, activate: true });
    }
    box.value = info?.slots?.[row.number - 1]?.name ?? "";          // what is really in the slot
  }
</script>

{#if !info}
  <div class="empty">Reading her models…</div>
{:else if !info.available}
  <div class="empty">{info.error || "Her models aren't available."}</div>
{:else}
  <FirstModel {info} onUse={(name) => run({ type: "slots_use", name })}
              onModels={() => document.querySelector(".others")?.scrollIntoView({ block: "start", behavior: "smooth" })} />
  <LightOffer {info} onAnswer={run} />
  <p class="intro muted">Three models stay ready and Cerys uses one of them, the same one in Cerys Desktop and on your phone. You can also
    change which one she uses in the Model tab, or with <code>/model 1</code>, <code>2</code> or <code>3</code>.</p>
  {#if error}<div class="notice error" role="alert">{error}</div>{/if}
  {#if job.error && !job.running}<div class="notice error" role="alert">{job.error}</div>{/if}
  {#if outside}<div class="notice">She runs {info.current_title} now, which is in no slot.</div>{/if}

  {#each info.slots as row (row.number)}
    {@const switching = job.running && job.slot === row.number}
    <div class="scan-card slot" class:active={row.active} class:remote={row.remote} data-slot={row.number}>
      <div class="scan-card-head">
        <div class="grow"><h2>Model {row.number}</h2></div>
        {#if switching}<span class="chip accent"><span class="dot"></span>switching</span>
        {:else if row.active}<span class="chip" class:good={!row.remote} class:warn={row.remote}><span class="dot"></span>Active</span>
        {:else}<button class="btn sm" disabled={working || row.status !== "ready"}
                       onclick={() => run({ type: "slots_activate", slot: row.number })}>Make active</button>{/if}
      </div>
      <label class="scan-field"><span>Model in this slot</span>
        <select value={row.name} disabled={working} onchange={(e) => choose(e, row)}>
          {#if !row.active}<option value="">Empty</option>{/if}
          {#if row.name && !info.models.some((m) => m.name === row.name)}<option value={row.name}>{row.title} · files missing</option>{/if}
          {#each info.models.filter((m) => m.status === "ready" || m.name === row.name) as model (model.name)}
            <option value={model.name} disabled={model.name !== row.name && !!blockedReason(model, row.number)}
                    title={model.note}>{modelOption(model, row.number)}</option>
          {/each}
        </select></label>
      {#if switching}<p class="fine faint" role="status">{job.line || "Starting…"}</p>
      {:else if row.note && row.status !== "empty"}<p class="fine warn">{row.note}</p>
      {:else if row.remote}<p class="fine warn">Leaves this computer: it runs at {row.where}.</p>
      {:else if row.name}<p class="fine faint"><span class="mono">{row.name}</span></p>{/if}
    </div>
  {/each}

  {#if info.previous && info.previous !== info.current}
    <div class="scan-actions">
      <button class="btn sm" disabled={working} onclick={() => run({ type: "slots_undo" })}>Undo the last switch</button>
      <span class="faint small">Back to {info.models.find((m) => m.name === info.previous)?.title || info.previous}</span>
    </div>
  {/if}

  <div class="scan-card others">
    <div class="scan-card-head"><div class="grow"><h2>Other models on this computer</h2>
      <p class="fine faint">From Ollama, Strata and the places below, with the programs that can run them. The first "Use" tests a model; after that
        it can go in a slot. Whether it fits is an estimate.</p></div></div>
    {#if job.running && !job.slot}<p class="fine faint" role="status">{job.line || "Starting…"}</p>{/if}
    {#if others.length}
      <div class="table-wrap"><table>
        <thead><tr><th>Model</th><th>Size</th><th>Runs on</th><th>State</th><th></th></tr></thead>
        <tbody>{#each others as model (model.name)}
          <tr class="still" data-model={model.name}>
            <td><div class="title">{model.title}</div>
              <div class="fine faint">{model.status === "can_use" ? [fitWord(model), model.best_why].filter(Boolean).join(". ")
                : oneClick(model) ? model.first || (model.tested ? "She has used it before." : "") : model.note}</div></td>
            <td class="nowrap">{modelSize(model.size_bytes) || "—"}</td>
            <td>{#if model.status === "can_use" && usableOn(model).length > 1}
                <select class="program" aria-label={`Program for ${model.title}`} disabled={working} value={program[model.name] || usableOn(model)[0].runner}
                        onchange={(e) => { program[model.name] = e.currentTarget.value; }}>
                  {#each usableOn(model) as way (way.runner)}<option value={way.runner}>{way.title}</option>{/each}</select>
              {:else}{runsOn(model) || "—"}{/if}</td>
            <td class="nowrap"><span class="chip" class:good={oneClick(model)} class:accent={model.status === "not_set_up"}
              class:warn={["missing", "failed", "not_running"].includes(model.status)}>{oneClick(model) ? STATES.can_use : STATES[model.status] || "Can't use"}</span></td>
            <td class="end">
              {#if oneClick(model)}<button class="btn sm" class:primary={!info.start?.chosen} disabled={working} onclick={() => use(model)}>Use</button>{/if}
              {#if model.setup}<button class="btn sm" class:ghost={model.status === "can_use"} disabled={working || planned === model.name}
                onclick={() => { planned = model.name; }}>Set up</button>
              {:else if model.status === "failed"}<button class="btn sm" disabled={working}
                onclick={() => run({ type: "slots_retry", name: model.name })}>Try again</button>{/if}</td>
          </tr>
        {/each}</tbody>
      </table></div>
    {:else}<div class="empty">No other models found.</div>{/if}
  </div>

  {#if used.length}
    <div class="scan-card used">
      <div class="scan-card-head"><div class="grow"><h2>Tested and ready, with Ollama or llama.cpp</h2>
        <p class="fine faint">Taking one off her list leaves the model where it is.</p></div></div>
      <div class="table-wrap"><table>
        <thead><tr><th>Model</th><th>Size</th><th>Runs on</th><th>Tools</th><th></th></tr></thead>
        <tbody>{#each used as model (model.name)}
          <tr class="still" data-used={model.name}>
            <td><div class="title">{model.title}</div>{#if model.note}<div class="fine warn">{model.note}</div>{/if}</td>
            <td class="nowrap">{modelSize(model.size_bytes) || "—"}</td>
            <td>{model.where}</td>
            <td>{{ yes: "uses them", help: "with help", no: "only talks" }[model.tools] || "—"}</td>
            <td class="end">{#if model.active}<span class="chip good"><span class="dot"></span>In use</span>{:else}
              <button class="btn sm" disabled={working || model.status !== "ready"} onclick={() => run({ type: "slots_use", name: model.name })}>Use</button>
              <button class="btn sm ghost" disabled={working} onclick={() => run({ type: "slots_forget", name: model.name })}>Take off</button>{/if}</td>
          </tr>
        {/each}</tbody>
      </table></div>
    </div>
  {/if}

  {#if setup.running || setup.error || setup.result || planned}
    <ModelSetup name={planned} {setup} busy={!!job.running} {onCommand} {onReload} onClose={() => { planned = ""; }} />
  {/if}

  <ApiModels apis={info.apis || []} current={info.current} {working} {onCommand} {onReload} />

  <div class="scan-card">
    <div class="scan-card-head"><div class="grow"><h2>Where to look</h2>
      <p class="fine faint">Add a folder with models, or one .gguf file. Cerys Desktop reads only the first lines of each file, and never searches your
        home folder by itself.</p></div></div>
    {#each info.places as place (place)}
      <div class="place"><span class="mono">{place}</span>
        <button class="btn sm ghost" disabled={working} onclick={() => run({ type: "slots_place_remove", path: place })}>Remove</button></div>
    {/each}
    <form class="toolbar-row after" onsubmit={addPlace}>
      <input class="input" bind:value={path} placeholder="~/models" aria-label="Folder or file to add" spellcheck="false">
      <button class="btn" type="submit" disabled={!path.trim() || working}>Add</button>
    </form>
  </div>
{/if}

<style>
  .others, .used { margin-top:18px; }
  .others td, .used td { vertical-align:top; }
  .program { padding:4px 7px; border-radius:7px; border:1px solid var(--line-strong); background:var(--base); color:var(--ink); font:inherit; font-size:11.5px; }
  .title { color:var(--ink); overflow-wrap:anywhere; }
  .title + .fine { margin-top:2px; }
  .nowrap { white-space:nowrap; }
  .end { text-align:right; }
  .still td { cursor:default; }
  .place { display:flex; align-items:center; gap:10px; padding:3px 0; font-size:12px; color:var(--ink-muted); }
  .place .mono { flex:1; min-width:0; overflow-wrap:anywhere; }
  .after { margin:10px 0 0; }
  .intro { font-size:12px; line-height:1.55; margin:0 0 12px; }
  .fine { font-size:11px; line-height:1.5; margin:7px 0 0; overflow-wrap:anywhere; }
  .small { font-size:11.5px; }
  .warn { color:var(--amber); }
  .slot.active.remote { border-color:color-mix(in srgb, var(--amber) 55%, var(--line)); }
  .slot.active:not(.remote) { border-color:color-mix(in srgb, var(--mint) 45%, var(--line)); }
  .notice { margin:0 0 12px; }
  .notice.error { border-left-color:var(--crit); color:var(--crit); }
  code { font-size:11px; color:var(--mint); }
</style>
