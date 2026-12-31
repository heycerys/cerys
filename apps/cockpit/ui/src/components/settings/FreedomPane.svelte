<script>
  // How free she is (freedom_control.py): three presets and the owner's own list, one choice for the app, the phone and the terminal.
  // The words come from Cerys, so every page says the same.
  let { onCommand } = $props();

  const DOES = { block: "Block", ask: "Ask first", allow: "Allow" };
  const KINDS = { command: ["A command", "git push"], folder: ["A folder", "~/Documents/Taxes"], site: ["A website", "example.com"], ability: ["Something she can do", ""] };

  let info = $state(null);
  let error = $state("");
  let said = $state("");
  let busy = $state(false);
  let row = $state({ do: "block", kind: "command", value: "" });

  const order = $derived(info?.presets?.map((p) => p.id) || []);

  $effect(() => { load(); });

  async function load() {
    try { info = await onCommand({ type: "freedom_get" }); } catch (e) { info = { available: false, error: e?.message || "Couldn't look" }; }
  }

  async function run(request, done) {
    busy = true;
    error = said = "";
    try { info = await onCommand(request); said = done; return true; } catch (e) { error = e?.message || "That didn't work"; await load(); return false; } finally { busy = false; }
  }

  function choose(preset) {
    if (preset.id === info.preset) return;
    const freer = order.indexOf(preset.id) > order.indexOf(info.preset);
    if (freer && !window.confirm(`${preset.name}: ${preset.text}\n\n${info.yours}\n\nDo that?`)) return;
    run({ type: "freedom_set", preset: preset.id, confirm: freer }, "Saved. It counts from her next answer on, here, on the phone and in the terminal.");
  }

  async function add(event) {
    event.preventDefault();
    const value = row.value.trim(), same = info.rules.find((r) => r.kind === row.kind && r.value === value);
    const looser = row.do === "allow" || same?.do === "block";
    if (looser && !window.confirm(`${DOES[row.do]}: ${value}\n\nThat takes a limit away. Do that?`)) return;
    if (await run({ type: "freedom_add", do: row.do, kind: row.kind, value, confirm: looser }, "It is on your list.")) row.value = "";
  }

  function remove(rule) {
    const looser = rule.do !== "allow";
    if (looser && !window.confirm(`Take "${DOES[rule.do]}: ${rule.text}" off your list?\n\nThat takes a limit away.`)) return;
    run({ type: "freedom_remove", id: rule.id, confirm: looser }, "It is off your list.");
  }
</script>

{#if !info}<div class="empty">Reading…</div>
{:else if !info.available}<div class="empty">{info.error}</div>
{:else}
  {#if error}<div class="notice error" role="alert">{error}</div>{/if}
  {#if info.problem}<div class="notice error" role="alert">{info.problem}</div>{/if}
  <div class="scan-card">
    <div class="scan-card-head"><div class="grow"><h2>How free she is</h2>
      <p class="fine faint">One choice for all of Cerys: this app, the phone and the terminal.</p></div></div>
    <div class="presets" role="radiogroup" aria-label="How free she is">
      {#each info.presets as preset (preset.id)}
        <button class="preset" role="radio" aria-checked={preset.id === info.preset} disabled={busy} data-preset={preset.id} onclick={() => choose(preset)}>
          <strong>{preset.name}</strong><span>{preset.text}</span></button>
      {/each}
    </div>
    <p class="yours">{info.yours}</p>
    <p class="fine faint">{info.always}</p>
    {#if said.startsWith("Saved")}<p class="fine" role="status">{said}</p>{/if}
  </div>
  <div class="scan-card">
    <div class="scan-card-head"><div class="grow"><h2>Your own list</h2><p class="fine faint">{info.about_list}</p></div></div>
    <form class="own" onsubmit={add}>
      <select id="freedom-do" aria-label="She should" bind:value={row.do}>{#each Object.entries(DOES) as [id, name]}<option value={id}>{name}</option>{/each}</select>
      <select id="freedom-kind" aria-label="What it is about" bind:value={row.kind} onchange={() => { row.value = row.kind === "ability" ? (info.abilities?.[0]?.id || "") : ""; }}>
        {#each Object.entries(KINDS) as [id, [name]]}<option value={id}>{name}</option>{/each}</select>
      {#if row.kind === "ability"}
        <select id="freedom-value" class="grow" aria-label="Which" bind:value={row.value}>{#each info.abilities as one (one.id)}<option value={one.id}>{one.name}</option>{/each}</select>
      {:else}
        <input id="freedom-value" class="mono grow" type="text" maxlength="300" spellcheck="false" autocomplete="off" aria-label="Which" placeholder={KINDS[row.kind][1]} bind:value={row.value}>
      {/if}
      <button class="btn primary" type="submit" disabled={busy || !row.value.trim()}>Add</button>
    </form>
    {#if said && !said.startsWith("Saved")}<p class="fine" role="status">{said}</p>{/if}
    {#if !info.rules.length}<div class="empty">Nothing on it.</div>{/if}
    {#each info.rules as rule (rule.id)}
      <div class="own-row" data-rule={rule.value}>
        <span class="chip" class:warn={rule.do === "block"} class:good={rule.do === "allow"}>{DOES[rule.do]}</span>
        <span class="what" class:mono={rule.kind !== "ability"}>{rule.text}</span>
        <button class="btn sm ghost" disabled={busy} aria-label={`Remove ${DOES[rule.do]}: ${rule.text}`} onclick={() => remove(rule)}>Remove</button>
      </div>
    {/each}
  </div>
{/if}

<style>
  .presets { display: flex; flex-direction: column; gap: 8px; margin: 8px 0 12px; }
  .preset { display: flex; flex-direction: column; gap: 4px; padding: 11px 13px; text-align: left; border: 1px solid var(--line-strong); border-radius: 9px; background: transparent; color: var(--ink); font: inherit; }
  .preset span { color: var(--ink-muted); font-size: 12px; line-height: 1.5; }
  .preset:hover { background: var(--raised); }
  .preset[aria-checked="true"] { border-color: var(--accent); box-shadow: inset 0 0 0 1px var(--accent); }
  .yours { font-size: 12.5px; line-height: 1.5; margin: 0 0 8px; }
  .own { display: flex; flex-wrap: wrap; gap: 8px; margin: 10px 0; }
  .own .grow { flex: 1 1 200px; min-width: 0; }
  .own select, .own input { padding: 6px 8px; border-radius: 7px; border: 1px solid var(--line-strong); background: var(--base); color: var(--ink); font: inherit; font-size: 12px; }
  .own-row { display: flex; align-items: center; gap: 10px; padding: 8px 4px; border-top: 1px solid var(--line); }
  .what { flex: 1; min-width: 0; overflow-wrap: anywhere; }
  .fine { font-size: 11.5px; }
</style>
