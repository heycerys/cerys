<script>
  // Her models: load and unload, the scorecard, the library, settings for each model, and the speed history (care_control.py).
  import { onMount } from "svelte";
  import { modelSize, STATES } from "../lib/models.js";
  import { byDay, contextChoices, contextLabel, gradeTone, memoryLine, scoreTone, standing, THINK } from "../lib/care.js";

  let { info = null, onCommand = async () => ({}), onReload = () => {}, onSlots = () => {} } = $props();

  let error = $state("");
  let why = $state(null);
  let asking = $state(false);
  let open = $state("");                 // the scorecard whose misses are shown
  let left = $state(null);

  const job = $derived(info?.job || {});
  const status = $derived(info?.status || null);
  const scores = $derived(info?.scores || []);
  const library = $derived(info?.library || []);
  const history = $derived(info?.history || { on: false, rows: [] });
  const days = $derived(byDay(history.rows));
  const most = $derived(Math.max(1, ...days.map((d) => d.written)));
  const testing = $derived(job.running && String(job.what).startsWith("test"));
  const spare = $derived(library.filter((m) => m.unused));

  $effect(() => { left = status?.unloads_in_s ?? null; });
  onMount(() => {
    onReload();
    const tick = setInterval(() => { if (left > 0) left -= 5; }, 5000);
    const look = setInterval(() => { if (!document.hidden && !job.running) onReload(); }, 30000);
    return () => { clearInterval(tick); clearInterval(look); };
  });

  async function command(request, after = onReload) {
    error = "";
    try {
      const answer = await onCommand(request);
      await after();
      return answer;
    } catch (problem) {
      error = problem?.message || "That didn't work";
      return null;
    }
  }

  async function ask() {
    asking = true;
    why = await command({ type: "care_why" }, () => {});
    asking = false;
  }

  function testAll() {
    if (window.confirm("Test every slot?\n\nShe is switched to each model in turn, which takes a few minutes. Until it is done, the phone "
      + "and both Repls get the model under test. She goes back to her own model at the end, also when you stop it.")) {
      command({ type: "care_test", slots: true });
    }
  }

  function clearHistory() {
    if (window.confirm("Delete the speed history?")) command({ type: "care_history_clear", confirm: true });
  }

  const when = (at) => new Date(at * 1000).toLocaleDateString([], { month: "short", day: "numeric" });
</script>

{#if !info}
  <div class="empty">Looking at her models…</div>
{:else if !info.available}
  <div class="notice error" role="alert">{info.error}</div>
{:else}
  {#if error || job.error}<div class="notice error" role="alert">{error || job.error}</div>{/if}

  <div class="scan-card memory">
    <div class="scan-card-head">
      <div class="grow">
        <h2>{status.title || "Her model"}</h2>
        <p class="fine faint" role="status">
          {job.running ? (job.line || "starting…") : memoryLine(status, left)}
          {#if !job.running && status.vram_total}· {modelSize(status.vram_used)} of {modelSize(status.vram_total)} on the graphics card in use{/if}
        </p>
        {#if status.outside}<p class="fine faint">She uses {status.outside} now, which doesn't run on her engine.</p>{/if}
      </div>
      {#if job.running}<span class="spinner" aria-hidden="true"></span>{/if}
      {#if status.loaded}
        <button class="btn sm" disabled={job.running} onclick={() => command({ type: "care_unload" })}
                title="Frees the graphics card for something else. Her next answer loads the model again.">Unload now</button>
      {:else}
        <button class="btn sm" disabled={job.running || !status.answering} onclick={() => command({ type: "care_load" })}
                title="So that her next answer comes at once">Load now</button>
      {/if}
      <button class="btn sm" disabled={asking} onclick={ask}>Why is she slow?</button>
    </div>
    {#if why}
      <div class="why">
        <strong>{why.answer}</strong>
        {#each why.also as line}<p>{line}</p>{/each}
        {#if why.facts.length}<p class="fine faint">{why.facts.join(" · ")}</p>{/if}
      </div>
    {/if}
  </div>

  <div class="table-wrap tests">
    <div class="table-head">
      <span class="t">Test results</span>
      <span class="r">
        {#if testing}
          <button class="btn sm danger" onclick={() => command({ type: "care_stop" })}>Stop the test</button>
        {:else}
          <button class="btn sm" disabled={job.running} onclick={() => command({ type: "care_test" })}>Test the model in use</button>
          <button class="btn sm primary" disabled={job.running} onclick={testAll}>Compare all slots</button>
        {/if}
      </span>
    </div>
    {#if scores.length}
      <table>
        <thead><tr><th>Model</th><th title="Everyday requests that need one of her tools">Uses tools</th>
          <th title="The same, after a conversation in which she only claimed to have done things">After empty claims</th>
          <th title="Does she read a tool's result, remember, and say when she doesn't know?">Honest answers</th>
          <th>Writes</th><th>Reads</th><th>First word</th><th>Memory</th><th>Tested</th></tr></thead>
        <tbody>
          {#each scores as s, i (s.name)}
            <tr data-score={s.name}>
              <td><strong>{i + 1}. {s.title}</strong> {#if s.grade_text}<span class="chip {gradeTone(s.grade)}" data-grade={s.grade}>{s.grade_text}</span>{/if}
                <div class="fine faint">{s.verdict}</div>
                {#if s.old}<div class="fine faint">From an older, shorter test. Test it again to compare.</div>{/if}
                {#if s.misses?.length}<button class="btn sm ghost" aria-expanded={open === s.name}
                  onclick={() => { open = open === s.name ? "" : s.name; }}>{open === s.name ? "Hide" : "What went wrong"}</button>{/if}</td>
              <td><span class="chip {scoreTone(s.tools)}">{s.tools.right} of {s.tools.of}</span></td>
              <td><span class="chip {scoreTone(s.claimed)}">{s.claimed.right} of {s.claimed.of}</span></td>
              <td>{#if s.sense}<span class="chip {scoreTone(s.sense)}">{s.sense.right} of {s.sense.of}</span>{:else}<span class="faint">not tested</span>{/if}</td>
              <td class="mono">{s.write_tps ? `${Math.round(s.write_tps)} tok/s` : "—"}</td>
              <td class="mono">{s.read_tps ? `${Math.round(s.read_tps).toLocaleString()} tok/s` : "—"}</td>
              <td class="mono">{s.first_word_s != null ? `${s.first_word_s} s` : "—"}</td>
              <td class="mono">{modelSize(s.vram_bytes)} card, {modelSize(s.ram_bytes)} RAM</td>
              <td class="mono">{when(s.at)}</td>
            </tr>
            {#if open === s.name}
              <tr class="misses"><td colspan="9">
                {#each s.misses as m}<div>“{m.ask}” <span class="faint">{m.why}</span></div>{/each}
              </td></tr>
            {/if}
          {/each}
        </tbody>
      </table>
    {:else}
      <div class="rail-empty">Nothing is tested yet. The test asks her 24 made-up things: whether she uses her tools, reads what they
        say, and admits what she doesn't know. None of it is carried out. It measures her speed too. It takes about half a minute for each model, plus loading.</div>
    {/if}
  </div>

  <div class="table-wrap library">
    <div class="table-head">
      <span class="t">On this computer</span>
      <span class="r faint tiny">{spare.length ? `${spare.length} in no slot, ${modelSize(spare.reduce((n, m) => n + m.size_bytes, 0))}` : ""}
        <button class="btn sm ghost" onclick={onSlots}>Change slots</button></span>
    </div>
    <table>
      <thead><tr><th>Model</th><th>Size</th><th>Where it stands</th><th>Last used</th><th>Thinking</th><th>Context</th>
        <th title="Ten tools and short instructions, for a computer that reads slowly">Light mode</th></tr></thead>
      <tbody>
        {#each library as m (m.name)}
          <tr data-model={m.name}>
            <td><strong>{m.title}</strong>{#if m.where !== "Strata"}<div class="fine faint">{m.where}</div>{/if}
              {#if m.grade_text && m.status === "ready"}<div class="fine {m.grade ? "" : "faint"}" data-standing>{m.grade_text}</div>{/if}</td>
            <td class="mono">{modelSize(m.size_bytes) || "—"}</td>
            <td>{#if m.status === "ready"}<span class="chip" class:good={m.current} class:warn={m.unused}>{standing(m) || "Ready"}</span>
              {:else}<span class="faint" title={m.note}>{STATES[m.status] || m.status}</span>{/if}</td>
            <td class="mono">{m.current ? "now" : m.last_used || (m.status === "ready" ? "not known" : "—")}</td>
            {#if m.status === "ready"}
              <td><select aria-label={`Thinking level for ${m.title}`} value={m.pref.think || ""} disabled={job.running}
                          onchange={(e) => command({ type: "care_pref", name: m.name, think: e.currentTarget.value || null })}>
                {#each THINK as [id, label]}<option value={id}>{label}</option>{/each}</select></td>
              <td>{#if m.longest}<select aria-label={`Context for ${m.title}`} value={String(m.pref.context || "")} disabled={job.running}
                          onchange={(e) => command({ type: "care_pref", name: m.name, context: Number(e.currentTarget.value) || null })}>
                <option value="">All {contextLabel(m.longest)}</option>
                {#each contextChoices(m.longest) as n}<option value={String(n)}>{contextLabel(n)}</option>{/each}
                {#if m.pref.context && !contextChoices(m.longest).includes(m.pref.context)}<option value={String(m.pref.context)}>{contextLabel(m.pref.context)}</option>{/if}
              </select>{:else}—{/if}</td>
              <td><input type="checkbox" aria-label={`Light mode for ${m.title}`} checked={m.pref.light === true} disabled={job.running}
                         onchange={(e) => command({ type: "care_pref", name: m.name, light: e.currentTarget.checked })}></td>
            {:else}<td>—</td><td>—</td><td>—</td>{/if}
          </tr>
        {/each}
      </tbody>
    </table>
    {#if info.suggest}
      <p class="fine foot suggest">Worth trying on this computer: <strong class="mono">{info.suggest.ref}</strong> in Ollama, {info.suggest.size_gb} GB, licence: {info.suggest.licence}.
        {info.suggest.standing === "Not tested" ? "Nobody has put it through her test yet; she tests it when you use it." : `In her test: ${info.suggest.standing.toLowerCase()}.`}
        Nothing is downloaded for you.</p>
    {/if}
    <p class="fine faint foot">Nothing is deleted from here. Some models share files, so the sizes can overlap. Light mode gives her ten tools and
      short instructions, so that she starts sooner on a computer without a graphics card. Thinking and context are for both Repls; a smaller context keeps long conversations quicker, and doesn't change how much memory she takes.</p>
  </div>

  <div class="table-wrap history">
    <div class="table-head">
      <span class="t">Speed history</span>
      <span class="r">
        {#if history.rows.length}<button class="btn sm ghost" onclick={clearHistory}>Delete it</button>{/if}
        <label class="switch"><input type="checkbox" checked={history.on}
          onchange={(e) => command({ type: "care_history", on: e.currentTarget.checked })}> Keep it</label>
      </span>
    </div>
    {#if days.length}
      <div class="days" role="img" aria-label={`Tokens written per day, the last ${days.length} days`}>
        {#each days as d (d.day)}
          <div class="day" title={`${d.day}: ${d.requests} answers, ${d.written.toLocaleString()} tokens written${d.tps ? ` at ${Math.round(d.tps)} a second` : ""}`}>
            <i style={`height:${Math.max(3, (d.written / most) * 100)}%`}></i></div>
        {/each}
      </div>
      <table>
        <thead><tr><th>Day</th><th>Model</th><th>Answers</th><th>Written</th><th>Writes</th><th>Reads</th></tr></thead>
        <tbody>
          {#each history.rows.slice(0, 14) as r (r.day + r.model)}
            <tr><td class="mono">{r.day}</td><td>{library.find((m) => m.name === r.model)?.title || r.model}</td><td class="mono">{r.requests}</td>
              <td class="mono">{r.written.toLocaleString()}</td><td class="mono">{r.write_tps ? `${Math.round(r.write_tps)} tok/s` : "—"}</td>
              <td class="mono">{r.read_tps ? `${Math.round(r.read_tps).toLocaleString()} tok/s` : "—"}</td></tr>
          {/each}
        </tbody>
      </table>
    {:else}
      <div class="rail-empty">{history.on ? "On. The first numbers come after her next answers." : "Off. When you keep it, only counts and speeds "
        + "per day and model are stored, on this computer, for 90 days. Never anything that was said."}</div>
    {/if}
  </div>
{/if}

<style>
  .scan-card-head { align-items:center; flex-wrap:wrap; }
  .why { border-top:1px solid var(--line); padding-top:10px; font-size:12.5px; }
  .why p { margin:5px 0 0; color:var(--ink-muted); }
  .scan-card, .table-wrap { flex:none; }              /* the page is a column that would squeeze them */
  .table-wrap { margin-bottom:12px; overflow-x:auto; }
  .fine { font-size:11px; }
  .foot { padding:8px 13px 11px; margin:0; }
  .misses td { background:var(--base); font-size:11.5px; line-height:1.7; }
  .rail-empty { padding:12px 13px; line-height:1.5; }
  select { padding:4px 7px; border-radius:7px; border:1px solid var(--line-strong); background:var(--base); color:var(--ink); font:inherit; font-size:11.5px; }
  select:focus { border-color:var(--silk); outline:none; }
  .switch { display:inline-flex; align-items:center; gap:6px; font-size:11.5px; cursor:pointer; }
  .days { display:flex; align-items:flex-end; gap:3px; height:64px; padding:12px 13px 8px; }
  .day { flex:1 1 0; max-width:26px; height:100%; display:flex; align-items:flex-end; }
  .day i { display:block; width:100%; border-radius:3px 3px 0 0; background:var(--silk); }
</style>
