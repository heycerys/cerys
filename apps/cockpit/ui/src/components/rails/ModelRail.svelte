<script>
  let {
    snapshot = null,
    section = "overview",
    frozen = false,
    onSection = () => {},
    onRefresh = () => {},
  } = $props();

  const SECTIONS = [
    ["overview", "◈", "Overview"],
    ["models", "✦", "Her models"],
    ["serving", "≋", "Serving"],
    ["requests", "↔", "Requests"],
    ["engine", "⚙", "Engine"],
    ["hardware", "▤", "Hardware"],
    ["logs", "≡", "Logs"],
    ["connection", "⌁", "Connection"],
  ];

  const conn = $derived(snapshot?.connection || {});
  const model = $derived(snapshot?.model || {});
  const overview = $derived(snapshot?.overview || {});
  const live = $derived(snapshot?.live || {});
  const work = $derived(snapshot?.work || {});
  const quality = $derived(snapshot?.quality || {});
  const modelSlots = $derived(snapshot?.model_slots || {});
  const slotItems = $derived(modelSlots.items || []);
  const activeSlotNumber = $derived(modelSlots.active ?? null);
  const activeSlotItem = $derived(slotItems.find((item) => item.active) || null);
  const statusModel = $derived(activeSlotNumber != null
    ? `model ${activeSlotNumber}${activeSlotItem?.label ? ` · ${activeSlotItem.label}` : ""}`
    : (model.id || ""));
  const stateLabel = $derived.by(() => {
    if (frozen) return "FROZEN";
    if (!snapshot) return "CONNECTING";
    const s = conn.state || "disconnected";
    if (s === "connected") return quality.telemetry === "unavailable" ? "STATUS ONLY" : "LIVE";
    return { stale: "STALE", disconnected: "DISCONNECTED", auth_required: "AUTH REQUIRED",
      incompatible: "INCOMPATIBLE" }[s] || "STALE";
  });
  const stateTone = $derived.by(() => {
    if (frozen) return "warn";
    if (!snapshot) return "";
    if (conn.state === "connected") return "good";
    if (conn.state === "stale") return "warn";
    if (conn.state === "auth_required" || conn.state === "incompatible") return "crit";
    return "warn";
  });
</script>

<div class="rail-pinned">
  <h2>Model</h2>
  <div class="rail-status">
    <span class="live-dot" class:busy={conn.state !== "connected" || frozen}
          style={conn.state === "connected" && !frozen ? "" : "background:var(--amber)"}></span>
    <span title={model.id || ""}>{stateLabel.toLowerCase()}{#if statusModel} · {statusModel}{/if}</span>
  </div>
  {#if snapshot?.overview?.state}
    <div class="rail-status">
      <span class="rail-chip accent">{overview.state}</span>
      {#if live.tok_s != null}<span>· {Number(live.tok_s).toFixed(1)} tok/s</span>{/if}
      {#if work.queued}<span>· {work.queued} queued</span>{/if}
    </div>
  {/if}
  {#if quality.metrics === "auth_required"}
    <div class="rail-note">
      <div class="rail-note-top"><span class="rail-flag">metrics auth</span></div>
      <div class="rail-note-preview">Telemetry only; /metrics details need a key.</div>
    </div>
  {:else if snapshot && conn.state !== "connected" && conn.state !== "stale"}
    <div class="rail-note">
      <div class="rail-note-top"><span class="rail-flag">{stateLabel}</span></div>
      <div class="rail-note-preview">{conn.error || "Strata telemetry is unavailable."}</div>
    </div>
  {/if}
</div>

<div class="rail-scroll">
  {#each SECTIONS as [id, glyph, label]}
    <button class="rail-item" class:active={section === id} onclick={() => onSection(id)}>
      <span class="glyph">{glyph}</span>{label}
    </button>
  {/each}

  {#if slotItems.length}
    <div class="rail-sep"></div>
    <div class="rail-section-head">
      <h2>Model choices <span class="rail-count">{slotItems.length}</span></h2>
    </div>
    {#each slotItems as item (item.number)}
      <div class="rail-case model-slot-choice" class:active={item.active} title={item.id}>
        <span class="swatch" style={item.active ? "background:var(--accent)" : "background:var(--ink-ghost)"}></span>
        <span class="label">{item.number}. {item.label}</span>
        {#if item.active}<span class="id">active</span>{/if}
      </div>
    {/each}
  {/if}

  <div class="rail-sep"></div>
  <div class="rail-section-head">
    <h2>Telemetry</h2>
    <button class="rail-link" onclick={onRefresh}>Refresh</button>
  </div>
  <dl class="rail-kv">
    <dt>endpoint</dt><dd title={conn.base_url || ""}>{conn.base_url || "—"}</dd>
    <dt>source</dt><dd>{snapshot?.source || "—"}</dd>
    <dt>sample age</dt><dd>{conn.sample_age_s != null ? `${Number(conn.sample_age_s).toFixed(1)} s` : "—"}</dd>
    <dt>metrics</dt><dd>{conn.metrics_status || quality.metrics || "—"}</dd>
    <dt>model</dt><dd title={model.id || ""}>{model.id || "—"}</dd>
    <dt>context</dt><dd>{model.context != null ? Number(model.context).toLocaleString() : "—"}</dd>
  </dl>
  <div class="rail-sep"></div>
  <div class="rail-note">
    <div class="rail-note-top">Read-only · local</div>
    <div class="rail-note-preview">
      Strata telemetry over loopback only. No writes, no tuning, no remote fetch, no prompt text.
    </div>
  </div>
</div>

<style>
  .model-slot-choice { cursor: default; }
  .model-slot-choice:hover { background: transparent; color: var(--ink-muted); }
  .model-slot-choice.active:hover { background: var(--overlay); color: var(--ink); }
</style>
