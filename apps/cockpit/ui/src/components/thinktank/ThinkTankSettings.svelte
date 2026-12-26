<script>
  // The think-tank's own settings (data/config.json), edited here and checked by the think-tank when saved.
  // Keys are write-only: the form can set or clear one, and only ever learns whether it is set.
  let {
    settings = null,
    onSave = async () => ({}),
    onKeySet = async () => ({}),
    onTest = async () => ({}),
  } = $props();

  const PROVIDER_LABELS = { cerys: "Cerys's brain", ollama: "Local Ollama", api: "OpenAI-compatible API" };
  const ROLE_LABELS = { scout: "Scout", forecaster: "Forecaster", inventor: "Inventor", critic: "Critic", judge: "Judge" };
  const SCORE_LABELS = {
    buildability: "Buildability", timing: "Timing", newness: "Newness",
    competition: "Competition", market_size: "Market size", helps_people: "Helps people",
  };
  const RUN_NUMBERS = [
    ["run", "ideas_per_report", "Ideas per report", 1, 10, 1],
    ["run", "predictions", "Predictions", 1, 8, 1],
    ["run", "ideas_per_inventor", "Ideas per inventor", 1, 4, 1],
    ["run", "max_ideas", "Most ideas judged", 1, 20, 1],
    ["search", "max_queries", "Search queries", 1, 16, 1],
    ["search", "results_per_query", "Results per query", 1, 10, 1],
    ["search", "max_pages", "Pages read", 1, 16, 1],
    ["search", "max_signals", "Signals kept", 1, 40, 1],
    ["run", "max_llm_calls", "Model call cap", 1, 500, 1],
    ["run", "max_tokens", "Token cap", 1000, 2000000, 1000],
    ["run", "temperature", "Temperature", 0, 1.5, 0.05],
  ];

  let form = $state(null);
  let industriesText = $state("");
  let dirty = $state(false);
  let saving = $state(false);
  let message = $state("");
  let error = $state("");
  let testing = $state(false);
  let testResult = $state(null);
  let apiKey = $state("");
  let tavilyKey = $state("");
  let secrets = $state({});

  $effect(() => {
    const cfg = settings?.config;
    if (cfg && !dirty) {
      form = JSON.parse(JSON.stringify(cfg));
      delete form.secrets_status;
      industriesText = (cfg.run?.industries || []).join("\n");
      secrets = cfg.secrets_status || {};
    }
  });

  const roles = $derived(settings?.roles || Object.keys(ROLE_LABELS));
  const searchProviders = $derived(settings?.search_providers || ["auto"]);
  const weightSum = $derived(form ? Object.values(form.run.scoring_weights || {})
    .reduce((acc, v) => acc + (Number(v) || 0), 0) : 0);

  function touch() { dirty = true; message = ""; }

  async function save() {
    if (!form) return;
    saving = true;
    error = "";
    message = "";
    try {
      const payload = JSON.parse(JSON.stringify(form));
      payload.run.industries = industriesText.split("\n").map((s) => s.trim()).filter(Boolean);
      for (const [section, key] of RUN_NUMBERS) {
        payload[section][key] = Number(payload[section][key]);
      }
      for (const key of Object.keys(payload.run.scoring_weights || {})) {
        payload.run.scoring_weights[key] = Number(payload.run.scoring_weights[key]) || 0;
      }
      payload.api.input_cost_per_mtok = Number(payload.api.input_cost_per_mtok) || 0;
      payload.api.output_cost_per_mtok = Number(payload.api.output_cost_per_mtok) || 0;
      await onSave(payload);
      dirty = false;
      message = "Saved. The think-tank's dashboard and run.py use these too.";
    } catch (e) {
      error = e?.message || "Couldn't save the settings";
    } finally {
      saving = false;
    }
  }

  async function setKey(name, value) {
    error = "";
    try {
      const res = await onKeySet(name, value);
      if (res?.secrets_status) secrets = res.secrets_status;
      if (name === "api_key") apiKey = ""; else tavilyKey = "";
      message = value ? "Key saved (it isn't shown again)." : "Key cleared.";
    } catch (e) {
      error = e?.message || "Couldn't save the key";
    }
  }

  async function test() {
    if (dirty) await save();
    testing = true;
    testResult = null;
    try {
      testResult = await onTest(form?.provider);
    } catch (e) {
      testResult = { ok: false, error: e?.message || "The test failed" };
    } finally {
      testing = false;
    }
  }
</script>

{#if !form}
  <div class="empty">Reading the think-tank's settings…</div>
{:else}
  <div class="scan-card">
    <div class="scan-card-head">
      <div class="grow">
        <h2>Model</h2>
        <p class="fine faint">Who thinks for the think-tank. Cerys's brain is her one model on this computer; switching
          it with <span class="mono">/model</span> changes it here too.</p>
      </div>
    </div>
    <div class="tt-seg" role="radiogroup" aria-label="Model provider">
      {#each settings?.providers || ["cerys", "ollama", "api"] as p}
        <button class="sect-tab" class:active={form.provider === p} role="radio" aria-checked={form.provider === p}
                onclick={() => { form.provider = p; touch(); }}>{PROVIDER_LABELS[p] || p}</button>
      {/each}
    </div>

    <div class="scan-form tt-provider-form">
      {#if form.provider === "cerys"}
        <label class="scan-field"><span>Model door</span>
          <input bind:value={form.cerys.base_url} oninput={touch} placeholder="http://127.0.0.1:8190/v1"
                 spellcheck="false"></label>
        <label class="scan-field"><span>Key file <span class="fine">(made by scripts/model_keys.py add thinktank)</span></span>
          <input bind:value={form.cerys.key_file} oninput={touch} spellcheck="false"
                 placeholder="~/.config/cerys/keys/thinktank.key"></label>
      {:else if form.provider === "ollama"}
        <label class="scan-field"><span>Ollama address</span>
          <input bind:value={form.ollama.base_url} oninput={touch} spellcheck="false"></label>
        <label class="scan-field"><span>Default model</span>
          <input bind:value={form.ollama.default_model} oninput={touch} spellcheck="false"></label>
        <p class="fine faint scan-wide">Ollama loads its own big model on the GPU: not while Cerys's engine is loaded.</p>
      {:else}
        <label class="scan-field"><span>API address</span>
          <input bind:value={form.api.base_url} oninput={touch} spellcheck="false"></label>
        <label class="scan-field"><span>Default model</span>
          <input bind:value={form.api.default_model} oninput={touch} spellcheck="false"></label>
        <label class="scan-field"><span>API key <span class="fine">{secrets.api_key_set ? "· set" : "· not set"}</span></span>
          <div class="tt-key">
            <input type="password" bind:value={apiKey} autocomplete="new-password" placeholder="Paste to set or replace">
            <button class="btn sm" disabled={!apiKey.trim()} onclick={() => setKey("api_key", apiKey)}>Set</button>
            <button class="btn sm ghost" disabled={!secrets.api_key_in_file} onclick={() => setKey("api_key", "")}>Clear</button>
          </div></label>
        <div class="scan-form tt-costs">
          <label class="scan-field"><span>$ / 1M in</span>
            <input type="number" min="0" step="0.01" bind:value={form.api.input_cost_per_mtok} oninput={touch}></label>
          <label class="scan-field"><span>$ / 1M out</span>
            <input type="number" min="0" step="0.01" bind:value={form.api.output_cost_per_mtok} oninput={touch}></label>
        </div>
        <p class="fine faint scan-wide">An API sends the research and prompts to that provider: off this computer.</p>
      {/if}
    </div>

    <div class="tt-sub-head">Model per role <span class="fine faint">blank = the choice above</span></div>
    <div class="tt-roles">
      {#each roles as role}
        <div class="tt-role">
          <span>{ROLE_LABELS[role] || role}</span>
          <select bind:value={form.role_providers[role]} onchange={touch}>
            <option value="">Same as above</option>
            {#each settings?.providers || [] as p}<option value={p}>{PROVIDER_LABELS[p] || p}</option>{/each}
          </select>
          {#if (form.role_providers[role] || form.provider) === "cerys"}
            <span class="faint fine">her model</span>
          {:else}
            <input bind:value={form.role_models[role]} oninput={touch} placeholder="Default model" spellcheck="false">
          {/if}
        </div>
      {/each}
    </div>

    <div class="scan-actions">
      <button class="btn sm" onclick={test} disabled={testing}>{testing ? "Testing…" : "Test the model"}</button>
      {#if testResult}
        <span class="chip" class:good={testResult.ok} class:crit={!testResult.ok}>
          {testResult.ok ? `answered in ${testResult.latency_s}s` : "failed"}
        </span>
        {#if !testResult.ok && testResult.error}<span class="fine faint">{testResult.error}</span>{/if}
      {/if}
    </div>
  </div>

  <div class="scan-card">
    <div class="scan-card-head"><div class="grow"><h2>Research</h2>
      <p class="fine faint">Web searches and the pages they read leave this computer; nothing else does.</p></div></div>
    <div class="scan-form">
      <label class="scan-field"><span>Search engine</span>
        <select bind:value={form.search.provider} onchange={touch}>
          {#each searchProviders as p}<option value={p}>{p}</option>{/each}
        </select></label>
      <label class="scan-field"><span>Tavily key <span class="fine">{secrets.tavily_api_key_set ? "· set" : "· not set"}</span></span>
        <div class="tt-key">
          <input type="password" bind:value={tavilyKey} autocomplete="new-password" placeholder="Optional">
          <button class="btn sm" disabled={!tavilyKey.trim()} onclick={() => setKey("tavily_api_key", tavilyKey)}>Set</button>
          <button class="btn sm ghost" disabled={!secrets.tavily_api_key_in_file}
                  onclick={() => setKey("tavily_api_key", "")}>Clear</button>
        </div></label>
      <label class="scan-field"><span>Default industry</span>
        <input bind:value={form.run.default_industry} oninput={touch}></label>
      <label class="scan-field"><span>Suggested industries <span class="fine">(one per line)</span></span>
        <textarea bind:value={industriesText} oninput={touch} rows="4"></textarea></label>
    </div>
    <div class="tt-numbers">
      {#each RUN_NUMBERS as [section, key, label, min, max, step]}
        <label class="scan-field"><span>{label}</span>
          <input type="number" {min} {max} {step} bind:value={form[section][key]} oninput={touch}></label>
      {/each}
    </div>
    <div class="scan-flags">
      <label><input type="checkbox" bind:checked={form.run.include_wildcard} onchange={touch}>
        Wildcard: one idea from outside the industry</label>
    </div>
  </div>

  <div class="scan-card">
    <div class="scan-card-head"><div class="grow"><h2>Scoring</h2>
      <p class="fine faint">How the judge weighs an idea. Weights are scaled to add up (now {weightSum.toFixed(2)}).</p></div></div>
    <div class="tt-numbers">
      {#each Object.keys(SCORE_LABELS) as key}
        <label class="scan-field"><span>{SCORE_LABELS[key]}</span>
          <input type="number" min="0" step="0.05" bind:value={form.run.scoring_weights[key]} oninput={touch}></label>
      {/each}
    </div>
  </div>

  <div class="tt-save">
    {#if error}<div class="notice error">{error}</div>{/if}
    {#if message}<span class="fine faint">{message}</span>{/if}
    <button class="btn primary" onclick={save} disabled={saving || !dirty}>{saving ? "Saving…" : "Save settings"}</button>
  </div>
{/if}

<style>
  .fine { font-size:11px; line-height:1.5; margin:4px 0 0; }
  .notice { margin:4px 0; }
  .notice.error { border-left-color:var(--crit); color:var(--crit); }
  .tt-sub-head .fine { text-transform:none; letter-spacing:0; font-weight:400; margin:0; }
  .tt-seg { display:flex; gap:4px; margin:0 0 12px; flex-wrap:wrap; }
  .tt-provider-form { margin-bottom:12px; }
  .tt-costs { grid-column:1 / -1; }
  .tt-key { display:flex; gap:6px; align-items:center; }
  .tt-key input { flex:1; }
  .tt-sub-head { font-size:10.5px; letter-spacing:.1em; text-transform:uppercase; color:var(--ink-faint); font-weight:650;
    margin:4px 0 8px; display:flex; gap:8px; align-items:baseline; }
  .tt-roles { display:flex; flex-direction:column; gap:6px; margin-bottom:12px; }
  .tt-role { display:grid; grid-template-columns:110px 170px minmax(0,1fr); gap:8px; align-items:center; font-size:12px;
    color:var(--ink-muted); }
  .tt-role select, .tt-role input { padding:6px 9px; border-radius:7px; border:1px solid var(--line-strong);
    background:var(--base); color:var(--ink); outline:none; font:inherit; font-size:12px; }
  .tt-numbers { display:grid; grid-template-columns:repeat(auto-fill, minmax(150px, 1fr)); gap:10px; margin:10px 0; }
  .tt-save { display:flex; align-items:center; justify-content:flex-end; gap:10px; padding:4px 0 10px; }
  .tt-save .notice { margin-right:auto; }
</style>
