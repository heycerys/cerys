<script>
  import { ctx, copyText } from "../lib/contextmenu.js";
  import ModelSwitch from "./ModelSwitch.svelte";
  import HerModels from "./HerModels.svelte";

  let {
    section = "overview",
    snapshot = null,
    loading = false,
    error = "",
    frozen = false,
    onSection = () => {},
    onRefresh = () => {},
    onFreeze = () => {},
    onReconnect = () => {},
    onKeySet = async () => ({}),
    onKeyClear = async () => ({}),
    cerysModels = null,
    onActivate = async () => {},
    onSlotSettings = () => {},
    care = null,
    onCare = () => {},
    onCommand = async () => ({}),
  } = $props();

  const SECTIONS = [
    ["overview", "Overview"], ["models", "Her models"], ["serving", "Serving"], ["requests", "Requests"],
    ["engine", "Engine"], ["hardware", "Hardware"], ["logs", "Logs"], ["connection", "Connection"],
  ];
  const STATE_LABELS = ["Idle", "Reading", "Generating", "Queued", "Error"];
  const SECTION_LABEL = Object.fromEntries(SECTIONS);

  const conn = $derived(snapshot?.connection || {});
  const overview = $derived(snapshot?.overview || {});
  const model = $derived(snapshot?.model || {});
  const instance = $derived(snapshot?.instance || {});
  const live = $derived(snapshot?.live || {});
  const work = $derived(snapshot?.work || {});
  const rates = $derived(snapshot?.rates || {});
  const totals = $derived(snapshot?.totals || {});
  const topology = $derived(snapshot?.topology || {});
  const devices = $derived(snapshot?.devices || []);
  const hardware = $derived(snapshot?.hardware || {});
  const engine = $derived(snapshot?.engine || {});
  const experts = $derived(snapshot?.experts || overview.experts || {});
  const memory = $derived(snapshot?.memory || {});
  const history = $derived(snapshot?.history || {});
  const recent = $derived(snapshot?.recent || []);
  const activity = $derived(snapshot?.activity || { available: false, last_seq: null, events: [] });
  const quality = $derived(snapshot?.quality || {});
  const tiles = $derived(overview.tiles || []);
  const cards = $derived(overview.cards || []);
  const liveRequests = $derived(work.requests || []);
  const slots = $derived(work.slots || []);
  const stages = $derived(topology.stages || []);
  const activityEvents = $derived(activity.events || []);
  const modelSlots = $derived(snapshot?.model_slots || {});
  const slotItems = $derived(modelSlots.items || []);
  const activeSlotNumber = $derived(modelSlots.active ?? null);
  const activeSlotItem = $derived(slotItems.find((item) => item.active) || null);
  const switchingSlot = $derived(modelSlots.switching === true);

  let keyWhich = $state("telemetry");
  let keyValue = $state("");
  let keyBusy = $state(false);
  let keyNote = $state("");
  let keyError = $state("");
  let requestFilter = $state("");
  let logFilter = $state("");

  const connTone = $derived.by(() => {
    if (frozen) return "warn";
    if (!snapshot) return "";
    if (conn.state === "connected") return "good";
    if (conn.state === "stale") return "warn";
    if (conn.state === "auth_required" || conn.state === "incompatible") return "crit";
    return "warn";
  });
  const stateMarker = $derived.by(() => {
    if (frozen) return "FROZEN";
    if (!snapshot) return loading ? "CONNECTING" : "CONNECTING";
    const state = conn.state || "disconnected";
    if (state === "connected") {
      return quality.telemetry === "unavailable" ? "STATUS ONLY" : "LIVE";
    }
    return { stale: "STALE", disconnected: "DISCONNECTED", auth_required: "AUTH REQUIRED",
      incompatible: "INCOMPATIBLE" }[state] || "STALE";
  });
  const modelState = $derived.by(() => {
    if (model.loaded === false) return "NO MODEL LOADED";
    if (instance.state === "draining") return "DRAINING";
    if (model.loaded === true) return "READY";
    return "UNKNOWN";
  });
  const statusMessage = $derived.by(() => {
    if (!snapshot) return error || (loading ? "Opening Strata telemetry…" : "");
    if (conn.state === "connected") return "";
    if (conn.state === "stale") return conn.error || "The telemetry sample is stale; waiting for a fresh one.";
    if (conn.state === "auth_required") return `${conn.error || "Telemetry authentication failed"} — check the credential in Connection.`;
    if (conn.state === "incompatible") return `${conn.error || "Incompatible telemetry schema"} — this cockpit expects schema 1.`;
    return conn.error || "Strata is not reachable. Start Strata or check the endpoint in Connection.";
  });
  const metricsNote = $derived.by(() => {
    if (!snapshot || conn.state !== "connected") return "";
    if (conn.metrics_status === "auth_required") {
      return "Telemetry only — /metrics details are unavailable (authorization required). Set the metrics key in Connection to see experts, KV/VRAM facts, history and per-card sensors.";
    }
    if (quality.telemetry === "unavailable") {
      return "Status only — this Strata server does not expose /metrics telemetry.";
    }
    if (conn.metrics_status === "unavailable" && conn.state !== "disconnected") {
      return `Telemetry only — /metrics details are unavailable${conn.metrics_error ? ` (${conn.metrics_error})` : ""}.`;
    }
    return "";
  });
  const progressFrac = $derived(overview?.progress?.fraction);
  const contextFrac = $derived(overview?.context?.fraction);
  const expertsFrac = $derived(experts?.fraction);
  const ramFrac = $derived(overview?.ram?.fraction);
  const filteredLive = $derived.by(() => {
    const needle = requestFilter.trim().toLowerCase();
    return liveRequests.filter((row) => !needle
      || [row.id, row.state, "live"].some((v) => String(v ?? "").toLowerCase().includes(needle)));
  });
  const filteredRecent = $derived.by(() => {
    const needle = requestFilter.trim().toLowerCase();
    return recent.filter((row) => !needle
      || [row.id, row.finish, row.finish_reason, "done"].some((v) => String(v ?? "").toLowerCase().includes(needle)));
  });
  const filteredEvents = $derived.by(() => {
    const needle = logFilter.trim().toLowerCase();
    return activityEvents.filter((row) => !needle
      || [row.request_id, row.event, row.outcome].some((v) => String(v ?? "").toLowerCase().includes(needle)));
  });
  const lifecycle = $derived.by(() => {
    const out = [];
    const byId = new Map();
    for (const row of activityEvents) {
      const id = row.request_id || "—";
      if (!byId.has(id)) {
        const item = { id, states: [] };
        byId.set(id, item);
        out.push(item);
      }
      byId.get(id).states.push(row.outcome ? `${row.event} (${row.outcome})` : row.event);
    }
    return out.slice(-12).map((row) => ({ ...row, states: row.states.slice(-8) }));
  });
  const slotCounts = $derived.by(() => {
    const counts = { reading: 0, decoding: 0, idle: 0 };
    for (const row of slots) {
      if (row.state in counts) counts[row.state] += 1;
    }
    return counts;
  });
  const stagePercents = $derived.by(() => {
    const map = new Map();
    for (const row of work.stage_in_flight || []) map.set(row.stage, row.percent);
    return map;
  });
  const replicaStagePercents = $derived.by(() => {
    const map = new Map();
    for (const sample of work.replica_stage_samples || []) {
      for (const row of sample.stage_in_flight || []) {
        map.set(`${sample.replica}:${row.stage}`, row.percent);
      }
    }
    return map;
  });
  const cpuSummaryText = $derived.by(() => {
    const parts = [];
    if (isNum(hardware.sockets) && hardware.sockets > 1) parts.push(`${num(hardware.sockets, 0)} CPUs`);
    if (isNum(hardware.cores)) parts.push(`${num(hardware.cores, 0)} cores`);
    if (isNum(hardware.threads)) parts.push(`${num(hardware.threads, 0)} threads`);
    return parts.join(" · ") || "—";
  });
  const deviceStageMap = $derived.by(() => {
    const map = new Map();
    const mode = String(topology.mode || "");
    if (mode.startsWith("replicas")) {
      for (const row of topology.replica_devices || []) {
        const plan = (topology.replica_stages || []).find((entry) => entry.replica === row.replica);
        for (const device of row.devices || []) {
          const assigned = plan ? (plan.stages || []).filter((stage) => stage.device_index === device) : [];
          map.set(device, assigned.length
            ? `Replica R${row.replica} · ` + assigned.map((stage) => `S${stage.stage}: ${stage.layer_start}-${stage.layer_end}`).join(", ")
            : `Replica R${row.replica} · configured card ${device}; stage map unavailable`);
        }
      }
    } else if (topology.resolved && stages.length) {
      for (const stage of stages) {
        if (stage.device_index == null) continue;
        const list = map.get(stage.device_index) || [];
        list.push(`S${stage.stage}: ${stage.layer_start}-${stage.layer_end}`);
        map.set(stage.device_index, list);
      }
      for (const [index, list] of map.entries()) map.set(index, `Stages ${list.join(", ")}`);
    }
    return map;
  });
  const memoryFacts = $derived.by(() => {
    const rows = [];
    if (memory.tier != null && memory.tier !== "") rows.push(["Tier", memory.tier]);
    if (isNum(memory.vram_ranks)) rows.push(["VRAM expert ranks", num(memory.vram_ranks, 0)]);
    if (isNum(memory.ram_ranks)) rows.push(["RAM expert ranks", num(memory.ram_ranks, 0)]);
    if (isNum(memory.ssd_ranks)) rows.push(["SSD expert ranks", num(memory.ssd_ranks, 0)]);
    if (isNum(memory.dyn_slots)) rows.push(["Dynamic slots", num(memory.dyn_slots, 0)]);
    if (isNum(memory.expert_slots)) rows.push(["Experts in VRAM", num(memory.expert_slots, 0)]);
    if (isNum(memory.experts)) rows.push(["Total experts", num(memory.experts, 0)]);
    if (isNum(memory.expert_cache_mib)) rows.push(["Expert cache", `${num(memory.expert_cache_mib, 0)} MiB`]);
    if (isNum(memory.expert_cache_full_mib)) rows.push(["Expert cache full", `${num(memory.expert_cache_full_mib, 0)} MiB`]);
    if (memory.kv_format) rows.push(["KV cache", `${memory.kv_format}${isNum(memory.kv_resident) ? ` · ${num(memory.kv_resident, 0)} positions resident` : ""}`]);
    if (isNum(memory.vram_free_mib)) rows.push(["VRAM free", `${num(memory.vram_free_mib, 0)} MiB`]);
    if (isNum(memory.lookahead_k)) rows.push(["Lookahead", num(memory.lookahead_k, 0)]);
    if (typeof memory.prefetch === "boolean") rows.push(["Prefetch", memory.prefetch ? "on" : "off"]);
    if (typeof memory.turbo_ssd === "boolean") rows.push(["Turbo SSD", memory.turbo_ssd ? "on" : "off"]);
    return rows;
  });
  const totalBoardPower = $derived.by(() => {
    if (!devices.length) return null;
    const powers = devices.map((d) => d.power);
    if (powers.some((p) => !isNum(p))) return null;
    return powers.reduce((a, b) => a + b, 0);
  });
  const activityOlder = $derived(isNum(activity.last_seq) && activity.last_seq > activityEvents.length);

  function isNum(value) {
    return typeof value === "number" && Number.isFinite(value);
  }
  function num(value, digits = 0, fallback = "—") {
    if (!isNum(value)) return fallback;
    return value.toLocaleString(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits });
  }
  function gib(value, digits = 1) {
    if (!isNum(value)) return "—";
    return `${num(value / (1024 ** 3), digits)} GB`;
  }
  function ratio(a, b) {
    if (!isNum(a) || !isNum(b) || b <= 0) return null;
    return a / b;
  }
  function pctWidth(frac) {
    if (!isNum(frac)) return "0%";
    return `${Math.max(0, Math.min(100, frac * 100))}%`;
  }
  function fracLabel(frac) {
    if (!isNum(frac)) return "—";
    return `${Math.round(Math.max(0, Math.min(1, frac)) * 100)}%`;
  }
  function sparkPath(values, lo, hi, width = 120, height = 26) {
    if (!Array.isArray(values) || !values.length) return "";
    const vals = values.slice(-60);
    const present = vals.filter(isNum);
    if (!present.length) return "";
    const low = isNum(lo) ? lo : Math.min(...present);
    const high = isNum(hi) ? hi : Math.max(...present);
    const span = high > low ? high - low : 1;
    const pad = 2;
    const n = vals.length;
    let d = "";
    let pen = false;
    for (let i = 0; i < n; i += 1) {
      const value = vals[i];
      if (!isNum(value)) {
        pen = false;
        continue;
      }
      const x = n === 1 ? width / 2 : pad + (i / (n - 1)) * (width - pad * 2);
      const frac = Math.max(0, Math.min(1, (value - low) / span));
      const y = height - pad - frac * (height - pad * 2);
      d += `${pen ? "L" : "M"}${x.toFixed(1)} ${y.toFixed(1)} `;
      pen = true;
    }
    return d.trim();
  }
  function tileValue(tile) {
    if (tile.key === "pcie") {
      const p = tile.pcie || overview.pcie || {};
      const gen = isNum(p.pcie_gen) ? p.pcie_gen : p.pcie_gen_max;
      if (!isNum(gen)) return "—";
      let text = `Gen${Math.trunc(gen)}`;
      if (isNum(p.pcie_width)) {
        text += ` x${Math.trunc(p.pcie_width)}`;
        if (isNum(p.pcie_width_max) && p.pcie_width_max > p.pcie_width) text += ` of x${Math.trunc(p.pcie_width_max)}`;
      }
      return text;
    }
    if (!isNum(tile.value)) return "—";
    if (tile.key === "vram") {
      const total = overview?.vram?.total_gib;
      return `${num(tile.value, tile.digits ?? 1)} / ${isNum(total) ? num(total, 0) : "—"} GB`;
    }
    if (tile.key === "power") return `${num(tile.value, 0)} W`;
    if (tile.key === "gpu_temp") return `${num(tile.value, 0)} °C`;
    if (tile.key === "gpu_load" || tile.key === "cpu") return `${num(tile.value, 0)} %`;
    if (tile.key === "disk") return `${num(tile.value, 1)} MB/s`;
    if (tile.key === "speed") return `${num(tile.value, 1)} tok/s`;
    return `${num(tile.value, tile.digits ?? 0)}${tile.unit ? ` ${tile.unit}` : ""}`;
  }
  function linkText(card) {
    const gen = isNum(card?.pcie_gen_max) ? card.pcie_gen_max : card?.pcie_gen;
    if (!isNum(gen)) return "—";
    let text = `Gen${Math.trunc(gen)}`;
    if (isNum(card.pcie_width)) {
      text += ` x${Math.trunc(card.pcie_width)}`;
      if (isNum(card.pcie_width_max) && card.pcie_width_max > card.pcie_width) {
        text += ` of x${Math.trunc(card.pcie_width_max)}`;
      }
    }
    return text;
  }
  function formatTime(ts) {
    if (!isNum(ts)) return "—";
    const date = new Date(ts * 1000);
    if (Number.isNaN(date.getTime())) return "—";
    return date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  }
  function requestSpeed(row) {
    if (!row) return null;
    if (isNum(row.decode_tok_s)) return row.decode_tok_s;
    if (isNum(row.output_tokens) && isNum(row.decode_ms) && row.output_tokens >= 2 && row.decode_ms > 0) {
      return Math.round((row.output_tokens / (row.decode_ms / 1000)) * 10) / 10;
    }
    return null;
  }
  function requestStatus(row) {
    if (row.error) return { label: "Error", tone: "crit" };
    const finish = String(row.finish_reason || row.finish || "");
    if (["stop", "length", "tool_calls"].includes(finish)) return { label: "Done", tone: "good" };
    if (["cancelled", "cancel", "error", "abort", "disconnect", "timeout"].includes(finish)) {
      return { label: "Stopped", tone: "warn" };
    }
    return { label: finish || "—", tone: finish ? "" : "" };
  }
  function queueWait(row, sampledAt) {
    if (!isNum(row?.queued_at)) return null;
    const end = isNum(row.admitted_at) ? row.admitted_at : sampledAt;
    if (!isNum(end)) return null;
    return Math.max(0, end - row.queued_at);
  }
  function deviceHistory(index) {
    const row = (history.devices || []).find((item) => item.index === index);
    return row || { util: [], vram_pct: [] };
  }
  function deviceStage(index) {
    if (!isNum(index)) return "stage map unavailable";
    if (deviceStageMap.has(index)) return deviceStageMap.get(index);
    if (String(topology.mode || "").startsWith("replicas")) return "replica card assignment unavailable";
    if (stages.length) return topology.resolved ? "not an engine stage" : "card mapping unavailable";
    return "stage map unavailable";
  }
  function eventTone(event) {
    if (["cancelled", "error", "timeout", "disconnected"].includes(event)) return "crit";
    if (["finished", "first_token"].includes(event)) return "good";
    if (["queued", "reading"].includes(event)) return "warn";
    return "";
  }
  function keySource(source) {
    if (source === "file") return "saved in owner-only file";
    if (source === "env") return "environment variable";
    if (source === "cerys") return "Cerys engine config (owner-only)";
    if (source === "invalid") return "invalid characters";
    return "not set";
  }

  async function saveKey() {
    keyNote = "";
    keyError = "";
    const value = keyValue;
    if (!value.trim()) {
      keyError = "Enter a key first.";
      return;
    }
    keyBusy = true;
    try {
      await onKeySet(keyWhich, value);
      keyValue = "";
      keyNote = `${keyWhich === "telemetry" ? "Telemetry" : "Metrics"} key saved (write-only).`;
    } catch (err) {
      keyError = err?.message || "Could not save the key";
    } finally {
      keyBusy = false;
    }
  }

  async function clearKey() {
    keyNote = "";
    keyError = "";
    keyBusy = true;
    try {
      await onKeyClear(keyWhich);
      keyNote = `${keyWhich === "telemetry" ? "Telemetry" : "Metrics"} key cleared.`;
    } catch (err) {
      keyError = err?.message || "Could not clear the key";
    } finally {
      keyBusy = false;
    }
  }

  const viewMenu = () => ({
    title: "Model",
    items: [
      { label: frozen ? "Resume live updates" : "Freeze snapshots", run: onFreeze },
      { label: "Refresh now", disabled: loading, run: onRefresh },
      { label: "Reconnect / test", run: onReconnect },
      { label: "Copy endpoint", disabled: !conn.base_url, run: () => copyText(conn.base_url || "") },
      { label: "Go to", items: SECTIONS.map(([id, label]) => ({
        label, checked: section === id, run: () => onSection(id),
      })) },
    ],
  });
</script>

<div class="view model-view" use:ctx={viewMenu}>
  <div class="view-head">
    <div class="sect-head">
      <div class="grow">
        <h1>Model</h1>
        <p>
          live Strata telemetry · {conn.base_url || "local loopback"} · {model.id || "no model reported"}
          {snapshot?.demo ? " · demo" : ""}
        </p>
      </div>
    </div>
    <div class="head-actions">
      <span class="chip {connTone}"><span class="dot"></span>{stateMarker}</span>
      {#if overview?.state}<span class="chip">{overview.state}</span>{/if}
      {#if conn.sample_age_s != null}
        <span class="chip" title="Age of the server's telemetry sample">age {num(conn.sample_age_s, 1)} s</span>
      {/if}
      {#if loading}<span class="spinner" aria-label="Refreshing"></span>{/if}
      <button class="btn sm" class:primary={frozen} onclick={onFreeze}
              aria-pressed={frozen} title="Pause applying snapshots without leaving the tab">
        {frozen ? "Resume" : "Freeze"}
      </button>
      <button class="btn sm" onclick={onRefresh} disabled={loading}>Refresh</button>
    </div>
  </div>

  {#if cerysModels?.available}
    <div class="switch-row"><ModelSwitch info={cerysModels} {onActivate} onSettings={onSlotSettings} />
      {#if conn.config_exists}<p class="fine faint">Cerys's own engine. This tab is watching another server.</p>{/if}</div>
  {/if}

  <div class="sect-nav" role="tablist" aria-label="Model sections">
    {#each SECTIONS as [id, label]}
      <button class="sect-tab" class:active={section === id} role="tab" aria-selected={section === id}
              onclick={() => onSection(id)}>{label}</button>
    {/each}
  </div>

  <div class="sect-scroll model-scroll">
    {#if statusMessage}
      <div class="notice error model-notice">{statusMessage}</div>
    {/if}
    {#if error && snapshot && !statusMessage}
      <div class="notice error model-notice">{error}</div>
    {/if}
    {#if metricsNote}
      <div class="notice model-notice">{metricsNote}</div>
    {/if}
    {#if section === "models"}
      <HerModels info={care} {onCommand} onReload={onCare} onSlots={onSlotSettings} />
    {:else if !snapshot}
      <div class="empty">{loading ? "Opening Strata telemetry…" : (error || "No telemetry snapshot yet. Open Connection to check the endpoint.")}</div>
    {:else if section === "overview"}
      <div class="scan-card model-state-card">
        <div class="scan-card-head">
          <div class="grow">
            <h2>
              {#if activeSlotNumber != null}<span class="model-slot-tag">Model {activeSlotNumber}</span>{/if}
              {activeSlotItem?.label || model.id || "Model"}
              <span class="chip {connTone}">{modelState}</span>
            </h2>
            <p class="fine faint">
              {#if activeSlotItem?.id && activeSlotItem.id !== activeSlotItem.label}<span class="mono">{activeSlotItem.id}</span> · {/if}
              {overview.phase_text || overview.state || "State unavailable"}
              {#if model.context != null} · {num(model.context, 0)} token context{/if}
              {#if engine.version} · engine v{engine.version}{/if}
              {#if switchingSlot} · switching to Model {activeSlotNumber}…{/if}
            </p>
          </div>
          <div class="model-state-right">
            {#if overview?.progress?.done != null && overview?.progress?.total != null}
              <span class="mono faint">{num(overview.progress.done, 0)} / {num(overview.progress.total, 0)} tokens · {overview.progress.percent != null ? `${num(overview.progress.percent, 1)}%` : "—"}</span>
            {:else if isNum(work.queued) && work.queued > 0}
              <span class="mono faint">{num(work.queued, 0)} queued</span>
            {:else}
              <span class="mono faint">No live progress</span>
            {/if}
          </div>
        </div>
        <div class="model-state-chips">
          {#each STATE_LABELS as label}
            <span class="tt-stage" class:active={overview.state === label}
                  class:done={overview.state !== label}>{label}</span>
          {/each}
        </div>
        <div class="scan-progress"><i style={`width:${pctWidth(progressFrac)}`}></i></div>
        <div class="model-state-foot">
          <span class="faint tiny">
            {instance.state === "draining" ? "Instance draining" : instance.state === "ready" ? "Instance ready" : "Instance state —"}
            {#if model.vision === true} · vision{/if}
            {#if snapshot?.source} · source {snapshot.source}{/if}
          </span>
          <span class="faint tiny">
            {#if live.elapsed_s != null}elapsed {num(live.elapsed_s, 1)} s · {/if}
            {#if live.reused != null}reused {num(live.reused, 0)} · {/if}
            queued {work.queued != null ? num(work.queued, 0) : "—"} · waiting {work.waiting != null ? num(work.waiting, 0) : "—"}
          </span>
        </div>
      </div>

      <div class="model-tiles">
        {#each tiles as tile (tile.key)}
          <div class="stat model-tile" class:model-tile-pcie={tile.key === "pcie"}>
            <div class="model-tile-label">{tile.label}</div>
            <div class="model-tile-value">{tileValue(tile)}</div>
            {#if tile.note}<div class="model-tile-note" title={tile.note}>{tile.note}</div>{/if}
            <div class="model-spark" class:tone-warn={tile.key === "gpu_temp"} aria-hidden="true">
              {#if sparkPath(tile.series, tile.lo, tile.hi)}
                <svg viewBox="0 0 120 26" preserveAspectRatio="none">
                  <path d={sparkPath(tile.series, tile.lo, tile.hi)} fill="none"
                        stroke="currentColor" stroke-width="1.6" vector-effect="non-scaling-stroke" />
                </svg>
              {:else}
                <span class="faint tiny">no samples</span>
              {/if}
            </div>
          </div>
        {/each}
      </div>

      <div class="model-two-col">
        <div class="card model-bars">
          <h3>Capacity</h3>
          <div class="model-meter-row">
            <div class="model-meter-head">
              <span>Context fill</span>
              <span class="mono">
                {overview?.context?.used != null ? num(overview.context.used, 0) : "—"} /
                {overview?.context?.max != null ? num(overview.context.max, 0) : "—"}
                {#if contextFrac != null}<span class="faint"> · {fracLabel(contextFrac)}</span>{/if}
              </span>
            </div>
            <div class="meter"><i style={`width:${pctWidth(contextFrac)}`}></i></div>
          </div>
          <div class="model-meter-row">
            <div class="model-meter-head">
              <span>Experts in VRAM</span>
              <span class="mono">
                {experts.slots != null ? num(experts.slots, 0) : "—"}
                {#if experts.total != null}<span class="faint"> / {num(experts.total, 0)}</span>{/if}
                {#if experts.cache_gib != null}<span class="faint"> · {num(experts.cache_gib, 1)} GB</span>{/if}
                {#if expertsFrac != null}<span class="faint"> · {fracLabel(expertsFrac)}</span>{/if}
              </span>
            </div>
            <div class="meter"><i style={`width:${pctWidth(expertsFrac)}`}></i></div>
          </div>
          <div class="model-meter-row">
            <div class="model-meter-head">
              <span>System RAM</span>
              <span class="mono">
                {overview?.ram?.used_gib != null ? `${num(overview.ram.used_gib, 1)} GB` : "—"} /
                {overview?.ram?.total_gib != null ? `${num(overview.ram.total_gib, 0)} GB` : "—"}
                {#if ramFrac != null}<span class="faint"> · {fracLabel(ramFrac)}</span>{/if}
              </span>
            </div>
            <div class="meter" class:crit-fill={ramFrac != null && ramFrac > 0.9}>
              <i style={`width:${pctWidth(ramFrac)}`}></i>
            </div>
          </div>
        </div>

        <div class="card model-memory-facts">
          <h3>Memory placement &amp; engine facts</h3>
          {#if memoryFacts.length}
            <dl class="kv">
              {#each memoryFacts as [label, value]}
                <dt>{label}</dt><dd title={String(value)}>{value}</dd>
              {/each}
            </dl>
          {:else}
            <p class="muted tiny" style="margin:0">The engine did not report expert-tier, cache or KV placement facts.</p>
          {/if}
          {#if memory.last_request}
            <div class="divider"></div>
            <div class="faint tiny">Last request engine facts</div>
            <dl class="kv">
              {#if isNum(memory.last_request.expert_hit_rate)}<dt>expert hit rate</dt><dd>{num(memory.last_request.expert_hit_rate * 100, 1)}%</dd>{/if}
              {#if isNum(memory.last_request.lookahead_hit_rate)}<dt>lookahead hit rate</dt><dd>{num(memory.last_request.lookahead_hit_rate * 100, 1)}%</dd>{/if}
              {#if isNum(memory.last_request.h2d_mb_per_tok)}<dt>H2D</dt><dd>{num(memory.last_request.h2d_mb_per_tok, 1)} MB/token</dd>{/if}
              {#if isNum(memory.last_request.ssd_mb_per_tok)}<dt>SSD</dt><dd>{num(memory.last_request.ssd_mb_per_tok, 1)} MB/token</dd>{/if}
            </dl>
          {/if}
        </div>
      </div>

      {#if cards.length >= 2}
        <div class="card model-cards-strip">
          <h3>Cards <span class="faint">· {cards.length} devices</span></h3>
          <div class="model-card-list">
            {#each cards as card}
              <div class="model-card-row">
                <span class="mono model-card-name" title={card.name || ""}>GPU {card.index != null ? card.index : "?"} · {card.name || "graphics card"}</span>
                <span class="model-card-load">
                  <span class="bar"><i style={`width:${pctWidth(isNum(card.util) ? card.util / 100 : null)}`}></i></span>
                  {card.util != null ? `${num(card.util, 0)}%` : "—"}
                </span>
                <span class="mono">{card.mem_used_gib != null ? num(card.mem_used_gib, 1) : "—"} / {card.mem_total_gib != null ? num(card.mem_total_gib, 0) : "—"} GB</span>
                <span class="mono">{card.temp != null ? `${num(card.temp, 0)} °C` : "—"}</span>
                <span class="mono">{card.power != null ? `${num(card.power, 0)} W` : "—"}</span>
                <span class="mono faint">{linkText(card)}</span>
              </div>
            {/each}
          </div>
        </div>
      {/if}

      <div class="table-wrap">
        <div class="table-head">
          <span class="t">Recent requests</span>
          <span class="r faint tiny">finished summaries · no prompt text</span>
        </div>
        {#if recent.length}
          <table>
            <thead><tr><th>Time</th><th>Status</th><th>Prompt</th><th>Reused</th><th>Output</th><th>Tok/s</th><th>Duration</th></tr></thead>
            <tbody>
              {#each recent.slice(0, 6) as row, index}
                {@const status = requestStatus(row)}
                <tr class="tt-static">
                  <td class="mono">{formatTime(row.time)}</td>
                  <td><span class="chip {status.tone}">{status.label}</span></td>
                  <td class="mono">{row.prompt_tokens != null ? num(row.prompt_tokens, 0) : "—"}</td>
                  <td class="mono">{row.reused != null ? num(row.reused, 0) : "—"}</td>
                  <td class="mono">{row.output_tokens != null ? num(row.output_tokens, 0) : "—"}</td>
                  <td class="mono">{requestSpeed(row) != null ? num(requestSpeed(row), 1) : "—"}</td>
                  <td class="mono">{row.duration_s != null ? `${num(row.duration_s, 1)} s` : "—"}</td>
                </tr>
              {/each}
            </tbody>
          </table>
        {:else}
          <div class="rail-empty">No finished request summaries reported.</div>
        {/if}
      </div>

    {:else if section === "serving"}
      <div class="model-kpi-grid">
        <div class="stat"><div class="n">{num(work.active, 0)}</div><div class="l">Active</div><div class="d">engine running</div></div>
        <div class="stat"><div class="n">{work.occupied_slots != null ? num(work.occupied_slots, 0) : "—"} / {work.slots_effective != null ? num(work.slots_effective, 0) : "—"}</div><div class="l">Slots</div><div class="d">occupied / effective</div></div>
        <div class="stat"><div class="n">{num(work.waiting, 0)}</div><div class="l">Engine wait</div><div class="d">admitted queue {num(work.queued, 0)}</div></div>
        <div class="stat"><div class="n">{rates.aggregate_output_tok_s != null ? `${num(rates.aggregate_output_tok_s, 1)} tok/s` : "—"}</div><div class="l">All output</div><div class="d">answer {rates.answer_tok_s != null ? `${num(rates.answer_tok_s, 1)} tok/s` : "—"}</div></div>
      </div>

      <div class="model-two-col">
        <div class="card">
          <h3>Request pressure</h3>
          <dl class="kv">
            <dt>topology</dt><dd>{topology.mode || "—"}</dd>
            <dt>active</dt><dd>{num(work.active, 0)}</dd>
            <dt>slots occupied</dt><dd>{work.occupied_slots != null ? num(work.occupied_slots, 0) : "—"} / {work.slots_effective != null ? num(work.slots_effective, 0) : "—"}</dd>
            <dt>engine waiting</dt><dd>{num(work.waiting, 0)}</dd>
            <dt>pre-admit</dt><dd>{num(work.queued, 0)} / cap {num(work.max_queue, 0)}</dd>
            <dt>oldest wait</dt><dd>{work.oldest_queue_s != null ? `${num(work.oldest_queue_s, 1)} s` : "—"}</dd>
            <dt>wait limit</dt><dd>{work.queue_timeout_s != null ? `${num(work.queue_timeout_s, 1)} s` : "—"}</dd>
            <dt>timed out</dt><dd>{num(work.queue_timeouts, 0)}</dd>
            <dt>disconnect cancels</dt><dd>{num(work.client_disconnect_cancels, 0)}</dd>
            <dt>admission</dt><dd>{num(work.admission_reserved, 0)} / {num(work.admission_limit, 0)} · rejected {num(work.admission_rejected, 0)}</dd>
            <dt>requests omitted</dt><dd>{num(work.requests_omitted, 0)}</dd>
          </dl>
        </div>

        <div class="card">
          <h3>Batching / admission</h3>
          <dl class="kv">
            <dt>rows/window</dt><dd>{num(work.effective_rows_window, 1)} processed / {num(work.batch_active_rows_window, 1)} active</dd>
            <dt>sample</dt><dd>{num(work.batch_sample_windows, 0)} windows · {num(work.batch_sample_span_s, 1)} s · age {num(work.batch_sample_age_s, 1)} s</dd>
            <dt>groups</dt><dd>{num(work.groups, 0)}</dd>
            <dt>slot phases</dt><dd>prefill {slotCounts.reading} · decode {slotCounts.decoding} · idle {slotCounts.idle}</dd>
            <dt>source</dt><dd>{quality.batch_window_source || "—"}</dd>
          </dl>
          <div class="divider"></div>
          <div class="model-meter-row">
            <div class="model-meter-head">
              <span>Pre-admit queue</span>
              <span class="mono">{work.queued != null ? num(work.queued, 0) : "—"} / {work.max_queue != null ? num(work.max_queue, 0) : "—"}</span>
            </div>
            <div class="meter"><i style={`width:${pctWidth(ratio(work.queued, work.max_queue))}`}></i></div>
          </div>
          {#if work.replica_batches?.length}
            <div class="divider"></div>
            {#each work.replica_batches as row}
              <div class="model-fact-row">
                <span>Replica {row.replica}</span>
                <span class="mono">{num(row.effective_rows_window, 1)} processed / {num(row.batch_active_rows_window, 1)} active · age {num(row.batch_sample_age_s, 1)} s</span>
              </div>
            {/each}
          {/if}
        </div>
      </div>

      <div class="table-wrap">
        <div class="table-head">
          <span class="t">Request flow</span>
          <span class="r faint tiny">{liveRequests.length} live · no prompt bodies</span>
        </div>
        {#if liveRequests.length}
          <table>
            <thead><tr><th>ID</th><th>State</th><th>Route</th><th>Prompt</th><th>Progress</th><th>Wait</th><th>First token</th></tr></thead>
            <tbody>
              {#each liveRequests as row}
                <tr class="tt-static">
                  <td class="mono">{row.id || "—"}</td>
                  <td><span class="chip" class:warn={row.state === "queued" || row.state === "reading"}
                        class:good={row.state === "decoding" || row.state === "generating"}>{row.state || "—"}</span></td>
                  <td class="mono">{row.replica != null ? `R${row.replica}/` : ""}{row.slot != null ? `S${row.slot}` : "—"}{row.group != null ? ` · G${row.group}` : ""}</td>
                  <td class="mono">{row.prompt_tokens != null ? num(row.prompt_tokens, 0) : "—"}</td>
                  <td class="mono">{row.state === "reading" ? `read ${num(row.prompt_read, 0)} new` : `out ${num(row.generated, 0)}`}</td>
                  <td class="mono">{queueWait(row, snapshot.sampled_at) != null ? `${num(queueWait(row, snapshot.sampled_at), 1)} s` : "—"}</td>
                  <td class="mono">{row.first_engine_token_s != null ? `${num(row.first_engine_token_s, 3)} s` : "—"}</td>
                </tr>
              {/each}
            </tbody>
          </table>
        {:else}
          <div class="rail-empty">{work.requests?.length === 0 ? "No live request summaries reported." : "Request identities unavailable; showing engine slots below."}</div>
        {/if}
      </div>

      <div class="table-wrap">
        <div class="table-head">
          <span class="t">Engine slots / context</span>
          <span class="r faint tiny">groups are pipeline batch groups, not GPU assignments</span>
        </div>
        {#if slots.length}
          <table>
            <thead><tr><th>Slot</th><th>Group</th><th>State</th><th>Request</th><th>Held / context</th><th>Slot tok/s</th><th>Elapsed</th></tr></thead>
            <tbody>
              {#each slots as row}
                <tr class="tt-static">
                  <td class="mono">{row.replica != null ? `R${row.replica} ` : ""}S{row.slot != null ? row.slot : "—"}</td>
                  <td class="mono">G{row.group != null ? row.group : "—"}</td>
                  <td><span class="chip" class:good={row.state === "decoding"} class:warn={row.state === "reading"}>{row.state || "—"}</span></td>
                  <td class="mono">{row.request_id || "—"}</td>
                  <td class="mono">{row.held_tokens != null ? num(row.held_tokens, 0) : "—"} / {overview?.context?.max != null ? num(overview.context.max, 0) : "—"}</td>
                  <td class="mono">{row.tok_s != null ? num(row.tok_s, 1) : "—"}</td>
                  <td class="mono">{row.elapsed_s != null ? `${num(row.elapsed_s, 1)} s` : "—"}</td>
                </tr>
              {/each}
            </tbody>
          </table>
        {:else}
          <div class="rail-empty">Slot detail unavailable.</div>
        {/if}
      </div>

      {#if work.group_occupancy}
        <div class="card">
          <h3>Occupied slots by group</h3>
          <div class="chips">
            {#each work.group_occupancy as group}
              <span class="chip">G{group.group} {group.busy}/{group.total}</span>
            {/each}
          </div>
        </div>
      {/if}

      {#if stages.length || topology.replica_stages?.length}
        <div class="card">
          <h3>Stages / host span</h3>
          {#if topology.replica_stages?.length}
            {#each topology.replica_stages as entry}
              <div class="faint tiny">Replica {entry.replica} {entry.resolved ? "resolved" : "partial mapping"}</div>
              {#each entry.stages as stage}
                {@const pct = replicaStagePercents.get(`${entry.replica}:${stage.stage}`)}
                <div class="model-fact-row">
                  <span class="mono">S{stage.stage} · GPU {stage.device_index != null ? stage.device_index : "—"} · L{stage.layer_start}-{stage.layer_end}</span>
                  <span class="mono faint">{pct != null ? `${num(pct, 0)}% in-flight` : "—"}</span>
                </div>
              {/each}
            {/each}
          {:else}
            {#each stages as stage}
              <div class="model-fact-row">
                <span class="mono">S{stage.stage} · engine GPU {stage.engine_ordinal} · device {stage.device_index != null ? stage.device_index : "—"} · layers {stage.layer_start}-{stage.layer_end}</span>
                <span class="mono faint">{stagePercents.has(stage.stage) ? `${num(stagePercents.get(stage.stage), 0)}% in-flight` : "—"}</span>
              </div>
            {/each}
          {/if}
          {#if work.stage_sample_age_s != null || work.stage_sample_span_s != null}
            <div class="fine faint">Host sample span {num(work.stage_sample_span_s, 1)} s · age {num(work.stage_sample_age_s, 1)} s · includes host poll delay, not GPU kernel occupancy.</div>
          {/if}
        </div>
      {/if}

      {#if devices.length}
        <div class="card">
          <h3>GPU fleet</h3>
          {#each devices as card}
            <div class="model-fact-row">
              <span class="mono">GPU {card.index != null ? card.index : "?"} · {card.name || "graphics card"}</span>
              <span class="mono faint">{card.util != null ? `${num(card.util, 0)}%` : "—"} · {gib(card.mem_used)} / {gib(card.mem_total)} · {card.temp != null ? `${num(card.temp, 0)} °C` : "—"}</span>
            </div>
          {/each}
        </div>
      {/if}

    {:else if section === "requests"}
      <div class="model-kpi-grid">
        <div class="stat"><div class="n">{liveRequests.length}</div><div class="l">Live</div><div class="d">in flight</div></div>
        <div class="stat"><div class="n">{recent.length}</div><div class="l">Recent</div><div class="d">finished summaries</div></div>
        <div class="stat"><div class="n">{num(work.queued, 0)}</div><div class="l">Pre-admit</div><div class="d">{num(work.waiting, 0)} engine wait</div></div>
        <div class="stat"><div class="n">{rates.answer_tok_s != null ? `${num(rates.answer_tok_s, 1)}` : "—"}</div><div class="l">Answer tok/s</div><div class="d">window {rates.answer_window_s != null ? `${num(rates.answer_window_s, 1)} s` : "—"}</div></div>
      </div>
      <div class="toolbar-row">
        <input class="input" bind:value={requestFilter} placeholder="Filter by request id, state or finish…" aria-label="Filter requests">
        <span class="faint tiny">No prompt or output text is collected.</span>
      </div>
      <div class="table-wrap">
        <div class="table-head">
          <span class="t">In flight</span>
          <span class="r faint tiny">{filteredLive.length} shown</span>
        </div>
        {#if filteredLive.length}
          <table>
            <thead><tr><th>ID</th><th>State</th><th>Route</th><th>Prompt</th><th>Output / read</th><th>Queue wait</th><th>First engine token</th></tr></thead>
            <tbody>
              {#each filteredLive as row}
                <tr class="tt-static">
                  <td class="mono">{row.id || "—"}</td>
                  <td><span class="chip" class:warn={row.state === "queued" || row.state === "reading"} class:good={row.state === "decoding" || row.state === "generating"}>{row.state || "—"}</span></td>
                  <td class="mono">{row.replica != null ? `R${row.replica} ` : ""}{row.slot != null ? `S${row.slot}` : "—"} {row.group != null ? `G${row.group}` : ""}</td>
                  <td class="mono">{row.prompt_tokens != null ? num(row.prompt_tokens, 0) : "—"}</td>
                  <td class="mono">{row.state === "reading" ? `read ${num(row.prompt_read, 0)} new` : `out ${num(row.generated, 0)}`}</td>
                  <td class="mono">{queueWait(row, snapshot.sampled_at) != null ? `${num(queueWait(row, snapshot.sampled_at), 1)} s` : "—"}</td>
                  <td class="mono">{row.first_engine_token_s != null ? `${num(row.first_engine_token_s, 3)} s` : "—"}</td>
                </tr>
              {/each}
            </tbody>
          </table>
        {:else}
          <div class="rail-empty">{requestFilter ? "No live requests match this filter." : "No live request summaries reported."}</div>
        {/if}
      </div>
      <div class="table-wrap">
        <div class="table-head">
          <span class="t">Recently finished</span>
          <span class="r faint tiny">{filteredRecent.length} shown</span>
        </div>
        {#if filteredRecent.length}
          <table>
            <thead><tr><th>ID</th><th>Finish</th><th>Prompt</th><th>Cached</th><th>Output</th><th>Prompt ms</th><th>Decode ms</th><th>Duration</th><th>Tok/s</th><th>First token</th></tr></thead>
            <tbody>
              {#each filteredRecent as row, index}
                {@const status = requestStatus(row)}
                <tr class="tt-static">
                  <td class="mono">{row.id || `#${index + 1}`}</td>
                  <td><span class="chip {status.tone}">{status.label}</span></td>
                  <td class="mono">{row.prompt_tokens != null ? num(row.prompt_tokens, 0) : "—"}</td>
                  <td class="mono">{row.reused != null ? num(row.reused, 0) : "—"}</td>
                  <td class="mono">{row.output_tokens != null ? num(row.output_tokens, 0) : "—"}</td>
                  <td class="mono">{row.prompt_ms != null ? num(row.prompt_ms, 1) : "—"}</td>
                  <td class="mono">{row.decode_ms != null ? num(row.decode_ms, 1) : "—"}</td>
                  <td class="mono">{row.duration_s != null ? `${num(row.duration_s, 1)} s` : "—"}</td>
                  <td class="mono">{requestSpeed(row) != null ? num(requestSpeed(row), 1) : "—"}</td>
                  <td class="mono">{row.first_engine_token_s != null ? `${num(row.first_engine_token_s, 3)} s` : "—"}</td>
                </tr>
              {/each}
            </tbody>
          </table>
        {:else}
          <div class="rail-empty">{requestFilter ? "No finished requests match this filter." : "No completed request summaries retained."}</div>
        {/if}
      </div>

    {:else if section === "engine"}
      <div class="model-kpi-grid">
        <div class="stat"><div class="n">{num(work.occupied_slots, 0)} / {num(work.slots_effective, 0)}</div><div class="l">Slots</div><div class="d">{num(work.groups, 0)} batch groups</div></div>
        <div class="stat"><div class="n">{rates.answer_tok_s != null ? `${num(rates.answer_tok_s, 1)} tok/s` : "—"}</div><div class="l">Answer rate</div><div class="d">window {rates.answer_window_s != null ? `${num(rates.answer_window_s, 1)} s` : "—"}</div></div>
        <div class="stat"><div class="n">{rates.prefill_tok_s != null ? `${num(rates.prefill_tok_s, 1)} tok/s` : "—"}</div><div class="l">Prompt rate</div><div class="d">engine reported</div></div>
        <div class="stat"><div class="n">{model.context != null ? num(model.context, 0) : "—"}</div><div class="l">Context</div><div class="d">tokens per slot</div></div>
      </div>

      <div class="model-two-col">
        <div class="card">
          <h3>Engine facts</h3>
          <dl class="kv">
            <dt>model</dt><dd>{engine.model || model.id || "—"}</dd>
            <dt>engine version</dt><dd>{engine.version || "—"}</dd>
            <dt>engine binary</dt><dd>{engine.engine || "—"}</dd>
            <dt>context capacity</dt><dd>{engine.max_context != null ? num(engine.max_context, 0) : "—"}</dd>
            <dt>KV cache</dt><dd>{engine.kv || "—"}{engine.kv_resident != null ? ` · ${num(engine.kv_resident, 0)} positions resident` : ""}</dd>
            <dt>experts in VRAM</dt><dd>{engine.expert_slots != null ? num(engine.expert_slots, 0) : "—"}{engine.experts != null ? ` / ${num(engine.experts, 0)}` : ""}</dd>
            <dt>expert cache</dt><dd>{engine.expert_cache_mib != null ? `${num(engine.expert_cache_mib, 0)} MiB` : "—"}{engine.expert_cache_full_mib != null ? ` of ${num(engine.expert_cache_full_mib, 0)} MiB` : ""}</dd>
            <dt>VRAM free</dt><dd>{engine.vram_free_mib != null ? `${num(engine.vram_free_mib, 0)} MiB` : "—"}</dd>
            <dt>engine generation</dt><dd>{num(engine.gen, 0)}</dd>
            <dt>images</dt><dd>{engine.images === true ? "on" : engine.images === false ? "off" : "—"}</dd>
          </dl>
          {#if engine.vram && Object.keys(engine.vram).length}
            <div class="divider"></div>
            <div class="faint tiny">VRAM facts</div>
            <dl class="kv">
              {#each Object.entries(engine.vram) as [key, value]}
                <dt>{key.replaceAll("_", " ")}</dt><dd>{typeof value === "boolean" ? (value ? "yes" : "no") : num(value, 0)}</dd>
              {/each}
            </dl>
          {/if}
        </div>

        <div class="card">
          <h3>Experts &amp; memory tiers</h3>
          <dl class="kv">
            <dt>tier</dt><dd>{experts.tier || "—"}</dd>
            <dt>VRAM ranks</dt><dd>{num(experts.tiers?.vram_ranks, 0)}</dd>
            <dt>RAM ranks</dt><dd>{num(experts.tiers?.ram_ranks, 0)}</dd>
            <dt>SSD ranks</dt><dd>{num(experts.tiers?.ssd_ranks, 0)}</dd>
            <dt>dynamic slots</dt><dd>{num(experts.tiers?.dyn_slots, 0)}</dd>
            <dt>lookahead k</dt><dd>{num(experts.lookahead_k, 0)}</dd>
            <dt>prefetch</dt><dd>{experts.prefetch === true ? "on" : experts.prefetch === false ? "off" : "—"}</dd>
            <dt>turbo SSD</dt><dd>{experts.turbo_ssd === true ? "on" : experts.turbo_ssd === false ? "off" : "—"}</dd>
            <dt>spec / MTP</dt><dd>{experts.spec || "—"}{engine.ling32?.mtp?.on === true ? " · MTP on" : engine.ling32?.mtp?.on === false ? " · MTP off" : ""}</dd>
            {#if isNum(engine.ling32?.h2d_gbps)}<dt>H2D bandwidth</dt><dd>{num(engine.ling32.h2d_gbps, 1)} GB/s</dd>{/if}
          </dl>
          {#if experts.last_request}
            <div class="divider"></div>
            <div class="faint tiny">Last request</div>
            <dl class="kv">
              <dt>expert hits</dt><dd>{num(experts.last_request.expert_hits, 0)} / {num(experts.last_request.expert_lookups, 0)}{experts.last_request.expert_hit_rate != null ? ` · ${num(experts.last_request.expert_hit_rate * 100, 1)}%` : ""}</dd>
              <dt>lookahead hit</dt><dd>{experts.last_request.lookahead_hit_rate != null ? `${num(experts.last_request.lookahead_hit_rate * 100, 1)}%` : "—"}</dd>
              <dt>H2D / token</dt><dd>{experts.last_request.h2d_mb_per_tok != null ? `${num(experts.last_request.h2d_mb_per_tok, 1)} MB` : "—"}</dd>
              <dt>SSD / token</dt><dd>{experts.last_request.ssd_mb_per_tok != null ? `${num(experts.last_request.ssd_mb_per_tok, 1)} MB` : "—"}</dd>
              <dt>decode tok/s</dt><dd>{experts.last_request.decode_tok_s != null ? num(experts.last_request.decode_tok_s, 1) : "—"}</dd>
              <dt>prefill tok/s</dt><dd>{experts.last_request.prefill_tok_s != null ? num(experts.last_request.prefill_tok_s, 1) : "—"}</dd>
            </dl>
          {/if}
        </div>
      </div>

      <div class="card">
        <h3>Topology &amp; stages</h3>
        <dl class="kv">
          <dt>mode</dt><dd>{topology.mode || "—"}</dd>
          <dt>configured split</dt><dd>{topology.configured_split || "—"}</dd>
          <dt>selected devices</dt><dd>{topology.selected_devices?.length ? topology.selected_devices.join(", ") : "—"}</dd>
          <dt>source</dt><dd>{topology.source || "—"}</dd>
          <dt>mapping</dt><dd>{topology.resolved ? "resolved" : stages.length ? "partial" : "unavailable"}</dd>
        </dl>
        {#if topology.replica_stages?.length}
          <div class="divider"></div>
          {#each topology.replica_stages as entry}
            <div class="faint tiny">Replica {entry.replica} {entry.resolved ? "· resolved" : "· partial mapping"}{#if entry.stages?.length} · {entry.stages.length} stages{/if}</div>
            {#each entry.stages as stage}
              {@const pct = replicaStagePercents.get(`${entry.replica}:${stage.stage}`)}
              <div class="model-fact-row">
                <span class="mono">S{stage.stage} · GPU {stage.device_index != null ? stage.device_index : "—"} · layers {stage.layer_start}-{stage.layer_end}</span>
                <span class="mono faint">in-flight {pct != null ? `${num(pct, 0)}%` : "—"}</span>
              </div>
            {/each}
          {/each}
        {:else if stages.length}
          <div class="divider"></div>
          <div class="table-wrap">
            <table>
              <thead><tr><th>Stage</th><th>Engine GPU</th><th>Device</th><th>Layers</th><th>In-flight</th></tr></thead>
              <tbody>
                {#each stages as stage}
                  <tr class="tt-static">
                    <td class="mono">S{stage.stage}</td>
                    <td class="mono">{stage.engine_ordinal}</td>
                    <td class="mono">{stage.device_index != null ? stage.device_index : "—"}</td>
                    <td class="mono">{stage.layer_start}-{stage.layer_end}</td>
                    <td class="mono">{stagePercents.has(stage.stage) ? `${num(stagePercents.get(stage.stage), 0)}%` : "—"}</td>
                  </tr>
                {/each}
              </tbody>
            </table>
          </div>
        {:else}
          <p class="muted tiny" style="margin:9px 0 0">Stage/layer mapping unavailable.</p>
        {/if}
        {#if work.stage_in_flight?.length || work.replica_stage_samples?.length}
          <p class="fine faint">
            Stage in-flight includes host poll delay and is not GPU kernel occupancy.
            {#if work.stage_sample_span_s != null} Span {num(work.stage_sample_span_s, 1)} s · age {num(work.stage_sample_age_s, 1)} s.{/if}
          </p>
        {/if}
      </div>

      <div class="card">
        <h3>Slot contexts</h3>
        {#if slots.length}
          {#each slots as row}
            <div class="model-slot-row">
              <span class="mono">S{row.slot != null ? row.slot : "—"} · {row.state || "—"}</span>
              <div class="meter"><i style={`width:${pctWidth(ratio(row.held_tokens, overview?.context?.max))}`}></i></div>
              <span class="mono faint">{row.held_tokens != null ? num(row.held_tokens, 0) : "—"} / {overview?.context?.max != null ? num(overview.context.max, 0) : "—"} · {row.request_id || "—"}</span>
            </div>
          {/each}
        {:else}
          <p class="muted tiny" style="margin:0">Complete slot map unavailable.</p>
        {/if}
        <p class="fine faint">Layer ranges come from the engine start log when available; pipeline groups are concurrency partitions, not GPU assignments.</p>
      </div>

    {:else if section === "hardware"}
      <div class="model-kpi-grid">
        <div class="stat"><div class="n">{hardware.gpu_count != null ? num(hardware.gpu_count, 0) : devices.length || "—"}</div><div class="l">GPU devices</div><div class="d">{hardware.gpu_name || "—"}</div></div>
        <div class="stat"><div class="n">{totalBoardPower != null ? `${num(totalBoardPower, 0)} W` : "—"}</div><div class="l">Total board power</div><div class="d">reported sensors</div></div>
        <div class="stat"><div class="n">{hardware.cpu_pct != null ? `${num(hardware.cpu_pct, 0)}%` : "—"}</div><div class="l">CPU load</div><div class="d">{cpuSummaryText}</div></div>
        <div class="stat"><div class="n">{hardware.ram_total != null ? gib(hardware.ram_total, 0) : "—"}</div><div class="l">Host RAM</div><div class="d">{hardware.ram_used != null ? `${gib(hardware.ram_used, 1)} used` : "—"}</div></div>
      </div>

      {#if hardware.gpu_note}
        <div class="notice model-notice">{hardware.gpu_note}</div>
      {/if}

      <div class="model-two-col">
        <div class="card">
          <h3>Host</h3>
          <dl class="kv">
            <dt>CPU</dt><dd>{hardware.cpu_name || "—"}</dd>
            <dt>sockets / cores / threads</dt><dd>{num(hardware.sockets, 0)} / {num(hardware.cores, 0)} / {num(hardware.threads, 0)}</dd>
            <dt>NUMA nodes</dt><dd>{num(hardware.numa_nodes, 0)}</dd>
            <dt>CPU load</dt><dd>{hardware.cpu_pct != null ? `${num(hardware.cpu_pct, 0)}%` : "—"}</dd>
            <dt>RAM used / total</dt><dd>{hardware.ram_used != null ? gib(hardware.ram_used, 1) : "—"} / {hardware.ram_total != null ? gib(hardware.ram_total, 1) : "—"}</dd>
            <dt>disk read</dt><dd>{hardware.disk_read_mb != null ? `${num(hardware.disk_read_mb, 1)} MB/s` : "—"}</dd>
            <dt>disk write</dt><dd>{hardware.disk_write_mb != null ? `${num(hardware.disk_write_mb, 1)} MB/s` : "—"}</dd>
          </dl>
          <div class="divider"></div>
          <div class="model-meter-row">
            <div class="model-meter-head"><span>System RAM</span><span class="mono">{fracLabel(ratio(hardware.ram_used, hardware.ram_total))}</span></div>
            <div class="meter" class:crit-fill={ratio(hardware.ram_used, hardware.ram_total) > 0.9}><i style={`width:${pctWidth(ratio(hardware.ram_used, hardware.ram_total))}`}></i></div>
          </div>
        </div>
        <div class="card">
          <h3>History</h3>
          {#if history.gpu_util?.length || history.cpu?.length || history.disk_read_mb?.length}
            <div class="model-history-row"><span>GPU load</span><span class="model-history-spark"><svg viewBox="0 0 120 26" preserveAspectRatio="none"><path d={sparkPath(history.gpu_util, 0, 100)} fill="none" stroke="currentColor" stroke-width="1.6" vector-effect="non-scaling-stroke" /></svg></span><span class="mono faint">{history.gpu_util?.length || 0} samples</span></div>
            <div class="model-history-row"><span>CPU load</span><span class="model-history-spark"><svg viewBox="0 0 120 26" preserveAspectRatio="none"><path d={sparkPath(history.cpu, 0, 100)} fill="none" stroke="currentColor" stroke-width="1.6" vector-effect="non-scaling-stroke" /></svg></span><span class="mono faint">{history.cpu?.length || 0} samples</span></div>
            <div class="model-history-row"><span>Disk read</span><span class="model-history-spark"><svg viewBox="0 0 120 26" preserveAspectRatio="none"><path d={sparkPath(history.disk_read_mb)} fill="none" stroke="currentColor" stroke-width="1.6" vector-effect="non-scaling-stroke" /></svg></span><span class="mono faint">{history.disk_read_mb?.length || 0} samples</span></div>
          {:else}
            <p class="muted tiny" style="margin:0">No server history series reported (the metrics detail may be unavailable).</p>
          {/if}
          <p class="fine faint" style="margin-top:8px">Gaps in a sparkline mark missing samples.</p>
        </div>
      </div>

      <div class="card">
        <h3>Graphics cards</h3>
        {#if devices.length}
          <div class="model-hw-grid">
            {#each devices as card}
              {@const dh = deviceHistory(card.index)}
              <div class="model-hw-card">
                <div class="model-hw-head">
                  <strong title={card.name || ""}>GPU {card.index != null ? card.index : "?"} · {card.name || "graphics card"}</strong>
                  <span class="mono faint">{linkText(card)}</span>
                </div>
                <div class="model-hw-values">
                  <span>Load <strong>{card.util != null ? `${num(card.util, 0)}%` : "—"}</strong></span>
                  <span>VRAM <strong>{gib(card.mem_used)} / {gib(card.mem_total)}</strong></span>
                  <span>Temp <strong>{card.temp != null ? `${num(card.temp, 0)} °C` : "—"}</strong></span>
                  <span>Power <strong>{card.power != null ? `${num(card.power, 0)} W` : "—"}</strong>{card.power_limit != null ? ` of ${num(card.power_limit, 0)} W` : ""}</span>
                </div>
                <div class="meter"><i style={`width:${pctWidth(isNum(card.util) ? card.util / 100 : null)}`}></i></div>
                <div class="meter"><i style={`width:${pctWidth(ratio(card.mem_used, card.mem_total))}`}></i></div>
                <div class="model-hw-history">
                  <span class="faint tiny">util trend</span>
                  <span class="model-history-spark"><svg viewBox="0 0 120 26" preserveAspectRatio="none"><path d={sparkPath(dh.util, 0, 100)} fill="none" stroke="currentColor" stroke-width="1.6" vector-effect="non-scaling-stroke" /></svg></span>
                  <span class="faint tiny">VRAM trend</span>
                  <span class="model-history-spark"><svg viewBox="0 0 120 26" preserveAspectRatio="none"><path d={sparkPath(dh.vram_pct, 0, 100)} fill="none" stroke="currentColor" stroke-width="1.6" vector-effect="non-scaling-stroke" /></svg></span>
                </div>
                <div class="fine faint">
                  Placement {topology.mode || "—"} · configured split {topology.configured_split || "—"} · {deviceStage(card.index)}
                </div>
              </div>
            {/each}
          </div>
        {:else}
          <p class="muted tiny" style="margin:0">Per-device sensor readings unavailable.</p>
        {/if}
      </div>

    {:else if section === "logs"}
      <div class="model-kpi-grid">
        <div class="stat"><div class="n">{activity.available ? activityEvents.length : "—"}</div><div class="l">Retained events</div><div class="d">{activity.available ? `sequence ${activity.last_seq != null ? activity.last_seq : "—"}` : "unavailable"}</div></div>
        <div class="stat"><div class="n">{filteredEvents.length}</div><div class="l">Visible</div><div class="d">after filter</div></div>
        <div class="stat"><div class="n">{lifecycle.length}</div><div class="l">Request lifecycles</div><div class="d">recent ring</div></div>
        <div class="stat"><div class="n">{quality.request_correlation || "—"}</div><div class="l">Correlation</div><div class="d">telemetry contract</div></div>
      </div>
      <div class="toolbar-row">
        <input class="input" bind:value={logFilter} placeholder="Filter by request id, event or outcome…" aria-label="Filter activity">
        <span class="faint tiny">Redacted lifecycle only · no prompt or tool content</span>
      </div>
      {#if !activity.available}
        <div class="empty">Request activity unavailable on this server.</div>
      {:else}
        <div class="table-wrap">
          <div class="table-head">
            <span class="t">Recent event timeline</span>
            <span class="r faint tiny">{activityEvents.length}/{activityEvents.length} retained{#if activityOlder} · older omitted{/if} · last seq {activity.last_seq != null ? activity.last_seq : "—"}</span>
          </div>
          <table>
            <thead><tr><th>Seq</th><th>Time</th><th>Request ID</th><th>Event</th><th>Outcome</th></tr></thead>
            <tbody>
              {#each filteredEvents.slice().reverse() as row}
                <tr class="tt-static">
                  <td class="mono">#{row.seq}</td>
                  <td class="mono">{formatTime(row.at)}</td>
                  <td class="mono">{row.request_id}</td>
                  <td><span class="chip {eventTone(row.event)}">{row.event}</span></td>
                  <td class="mono">{row.outcome || "—"}</td>
                </tr>
              {:else}
                <tr class="tt-static"><td colspan="5" class="faint">No request transitions match this filter.</td></tr>
              {/each}
            </tbody>
          </table>
        </div>
        <div class="card">
          <h3>Request lifecycles</h3>
          {#if lifecycle.length}
            {#each lifecycle as item}
              <div class="model-fact-row">
                <span class="mono">{item.id}</span>
                <span class="mono faint">{item.states.join(" → ")}</span>
              </div>
            {/each}
          {:else}
            <p class="muted tiny" style="margin:0">No request lifecycle available.</p>
          {/if}
          <p class="fine faint">This is a recent telemetry ring, not durable server logs. Sequence gaps mean events were missed.</p>
        </div>
      {/if}

    {:else if section === "connection"}
      <div class="model-two-col">
        <div class="card">
          <h3>Endpoint &amp; status</h3>
          <dl class="kv">
            <dt>state</dt><dd><span class="chip {connTone}">{stateMarker}</span></dd>
            <dt>endpoint</dt><dd title={conn.base_url || ""}>{conn.base_url || "—"}</dd>
            {#if conn.discovered}<dt>discovery</dt><dd>Cerys's Strata engine config (read-only)</dd>{/if}
            {#if activeSlotNumber != null}<dt>active model</dt><dd>Model {activeSlotNumber} · {activeSlotItem?.label || model.id || "—"}</dd>{/if}
            <dt>URL</dt><dd>{conn.url || "—"}</dd>
            <dt>prefix</dt><dd>{conn.prefix || "—"}</dd>
            <dt>timeout</dt><dd>{conn.timeout_s != null ? `${num(conn.timeout_s, 1)} s` : "—"}</dd>
            <dt>sample age</dt><dd>{conn.sample_age_s != null ? `${num(conn.sample_age_s, 1)} s` : "—"}</dd>
            <dt>telemetry source</dt><dd>{snapshot?.source || "—"}</dd>
            <dt>metrics details</dt><dd><span class="chip" class:good={conn.metrics_status === "available"} class:warn={conn.metrics_status === "auth_required"}>{conn.metrics_status || "unavailable"}</span></dd>
            {#if conn.error}<dt>last error</dt><dd>{conn.error}</dd>{/if}
            {#if conn.metrics_error}<dt>metrics error</dt><dd>{conn.metrics_error}</dd>{/if}
          </dl>
          <div class="actions" style="display:flex;gap:7px;margin-top:11px;flex-wrap:wrap">
            <button class="btn primary sm" onclick={onReconnect} disabled={loading}>
              {loading ? "Testing…" : "Reconnect / test"}
            </button>
            <button class="btn sm" onclick={onRefresh} disabled={loading}>Refresh snapshot</button>
          </div>
          <p class="fine faint">The connection file is owner-only (0600 in 0700). It stores env-var names and never a credential value. Both files refuse symlinks.</p>
        </div>

        <div class="card">
          <h3>Credentials · write-only</h3>
          <dl class="kv">
            <dt>telemetry key</dt>
            <dd>
              <span class="chip" class:good={conn.telemetry_key_set} class:warn={!conn.telemetry_key_set}>{conn.telemetry_key_set ? "set" : "unset"}</span>
              <span class="faint tiny"> · {keySource(conn.telemetry_key_source)}</span>
              <div class="mono faint tiny">env {conn.telemetry_credential_env || "STRATA_TELEMETRY_KEY"} · used for /v1/telemetry</div>
            </dd>
            <dt>metrics key</dt>
            <dd>
              <span class="chip" class:good={conn.metrics_key_set} class:warn={!conn.metrics_key_set}>{conn.metrics_key_set ? "set" : "unset"}</span>
              <span class="faint tiny"> · {keySource(conn.metrics_key_source)}</span>
              <div class="mono faint tiny">env {conn.metrics_credential_env || "STRATA_API_KEY"} · used for /metrics &amp; /v1/status</div>
            </dd>
          </dl>
          <div class="divider"></div>
          <div class="model-key-form">
            <label class="scan-field">
              <span>Credential slot</span>
              <select bind:value={keyWhich} disabled={keyBusy} aria-label="Credential slot">
                <option value="telemetry">Telemetry (/v1/telemetry)</option>
                <option value="metrics">Metrics (/metrics &amp; /v1/status)</option>
              </select>
            </label>
            <label class="scan-field">
              <span>New key value</span>
              <input type="password" bind:value={keyValue} disabled={keyBusy} autocomplete="off"
                     spellcheck="false" placeholder="Write-only — never shown again"
                     onkeydown={(event) => { if (event.key === "Enter") saveKey(); }}
                     aria-label="New key value">
            </label>
            <div class="actions" style="display:flex;gap:7px;flex-wrap:wrap">
              <button class="btn primary sm" onclick={saveKey} disabled={keyBusy || !keyValue.trim()}>
                {keyBusy ? "Saving…" : "Set key"}
              </button>
              <button class="btn sm danger" onclick={clearKey} disabled={keyBusy}>Clear key</button>
            </div>
            {#if keyNote}<div class="fine good-text">{keyNote}</div>{/if}
            {#if keyError}<div class="fine error-text">{keyError}</div>{/if}
            <p class="fine faint">The key is written to an owner-only file and only sent as an <span class="mono">Authorization: Bearer</span> header to the configured loopback Strata server. It is never returned to this view, logged, put in a URL, or passed in argv.</p>
          </div>
        </div>
      </div>

      <div class="card">
        <h3>Privacy &amp; scope</h3>
        <p class="muted tiny" style="margin:0 0 6px">
          The dashboard is local-only and read-only. Only the box with Cerys's models, at the top, changes something. It talks to Strata over loopback (127.0.0.1, localhost or ::1)
          with no proxy, no redirects and no remote assets, and it never writes to Strata, launches processes or tunes weights.
        </p>
        <p class="fine faint" style="margin:0">
          Only bounded, redacted telemetry fields are read: model and engine facts, counts, rates, sensors, redacted
          request ids/lifecycle and recent request summaries. Prompt bodies, output text and tool content are never
          requested or displayed. No telemetry, analytics or egress ledger rows are added because nothing leaves this machine.
        </p>
      </div>
    {/if}
  </div>
</div>

<style>
  .model-scroll { gap: 12px; }
  .model-notice { max-width: none; }
  .model-state-card { margin-bottom: 0; }
  .model-slot-tag { display: inline-flex; align-items: center; margin-right: 7px; padding: 2px 8px;
    border-radius: 999px; border: 1px solid color-mix(in srgb, var(--silk) 42%, var(--line));
    color: var(--silk); background: color-mix(in srgb, var(--silk) 10%, transparent);
    font-size: 10.5px; font-weight: 650; letter-spacing: .07em; text-transform: uppercase; vertical-align: middle; }
  .switch-row { padding: 10px 24px; border-bottom: 1px solid var(--line); background: var(--base); }
  .switch-row p { margin: 5px 0 0; }
  .model-state-right { display: flex; align-items: center; gap: 8px; flex: 0 0 auto; }
  .model-state-chips { display: flex; flex-wrap: wrap; gap: 4px; margin: 8px 0; }
  .model-state-chips .tt-stage { font-size: 10px; padding: 2px 8px; border-radius: 999px;
    border: 1px solid var(--line); color: var(--ink-ghost); background: var(--base); }
  .model-state-chips .tt-stage.active { color: var(--silk); border-color: color-mix(in srgb, var(--silk) 50%, var(--line));
    background: color-mix(in srgb, var(--silk) 8%, var(--base)); }
  .model-state-chips .tt-stage.done { color: var(--ink-faint); }
  .model-state-foot { display: flex; justify-content: space-between; gap: 10px; flex-wrap: wrap; margin-top: 8px; }
  .model-tiles { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; }
  .model-tile { display: flex; flex-direction: column; min-width: 0; }
  .model-tile-label { color: var(--ink-faint); font-size: 10px; letter-spacing: .08em; text-transform: uppercase; }
  .model-tile-value { margin-top: 3px; font-size: 17px; font-weight: 620; letter-spacing: -.02em;
    overflow-wrap: anywhere; }
  .model-tile-note { margin-top: 3px; color: var(--ink-ghost); font-size: 10.5px; min-height: 15px;
    overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .model-spark { height: 28px; margin-top: 7px; color: var(--mint); display: flex; align-items: center; }
  .model-spark svg, .model-history-spark svg { display: block; width: 100%; height: 26px; }
  .model-spark.tone-warn { color: var(--amber); }
  .model-two-col { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 11px; align-items: start; }
  .model-two-col > .card { margin-bottom: 0; }
  .model-bars { margin-bottom: 0; }
  .model-meter-row { margin: 9px 0 11px; }
  .model-meter-row:last-child { margin-bottom: 0; }
  .model-meter-head { display: flex; align-items: baseline; justify-content: space-between; gap: 8px;
    font-size: 11.5px; color: var(--ink-muted); }
  .model-meter-head .mono { white-space: nowrap; }
  .model-bars .meter, .model-two-col .meter { height: 6px; }
  .meter.crit-fill i { background: var(--crit); }
  .model-fact-row { display: flex; align-items: baseline; justify-content: space-between; gap: 10px;
    padding: 5px 0; border-bottom: 1px solid color-mix(in srgb, var(--line) 55%, transparent);
    font-size: 11.5px; color: var(--ink-muted); flex-wrap: wrap; }
  .model-fact-row:last-child { border-bottom: 0; }
  .model-cards-strip { margin-bottom: 0; }
  .model-card-list { display: flex; flex-direction: column; gap: 6px; }
  .model-card-row { display: grid; grid-template-columns: minmax(150px, 1.4fr) minmax(100px, 1fr) repeat(4, minmax(62px, auto));
    align-items: center; gap: 8px; font-size: 11px; color: var(--ink-muted); padding: 5px 0;
    border-bottom: 1px solid color-mix(in srgb, var(--line) 50%, transparent); }
  .model-card-row:last-child { border-bottom: 0; }
  .model-card-name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--ink); }
  .model-card-load { display: inline-flex; align-items: center; gap: 6px; }
  .model-card-load .bar { flex: 1; width: auto; min-width: 36px; }
  .model-kpi-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 10px; }
  .model-kpi-grid .stat .n { font-size: 17px; overflow-wrap: anywhere; }
  .model-hw-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 10px; }
  .model-hw-card { border: 1px solid var(--line); background: var(--base); border-radius: 10px; padding: 11px; }
  .model-hw-head { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; }
  .model-hw-head strong { font-size: 12px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .model-hw-values { display: flex; flex-wrap: wrap; gap: 4px 12px; margin: 8px 0 6px; font-size: 11px; color: var(--ink-faint); }
  .model-hw-values strong { color: var(--ink-muted); font-weight: 600; }
  .model-hw-card .meter { margin-top: 5px; }
  .model-hw-history { display: grid; grid-template-columns: auto minmax(0, 1fr); align-items: center; gap: 4px 8px; margin: 8px 0 4px; }
  .model-history-row { display: grid; grid-template-columns: 72px minmax(0, 1fr) auto; align-items: center; gap: 8px;
    margin: 6px 0; font-size: 11px; color: var(--ink-muted); }
  .model-history-spark { display: block; min-width: 0; color: var(--mint); }
  .model-key-form { display: flex; flex-direction: column; gap: 9px; }
  .model-key-form .scan-field input, .model-key-form .scan-field select { width: 100%; padding: 8px 10px;
    border-radius: 8px; border: 1px solid var(--line-strong); background: var(--base); color: var(--ink); outline: none; }
  .model-key-form .scan-field input:focus, .model-key-form .scan-field select:focus { border-color: var(--silk); }
  .good-text { color: var(--mint); }
  .error-text { color: var(--crit); }
  .model-slot-row { display: grid; grid-template-columns: 140px minmax(80px, 1fr) minmax(0, 1.4fr);
    align-items: center; gap: 9px; padding: 5px 0; font-size: 11px; }
  .model-slot-row .meter { margin-top: 0; }
  .fine { font-size: 11px; line-height: 1.5; margin: 4px 0 0; }
  @media (max-width: 1050px) {
    .model-tiles { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    .model-two-col { grid-template-columns: 1fr; }
    .model-card-row { grid-template-columns: minmax(130px, 1.4fr) minmax(90px, 1fr) repeat(2, minmax(60px, auto)); }
  }
  @media (max-width: 620px) {
    .model-tiles { grid-template-columns: 1fr; }
    .model-card-row { grid-template-columns: 1fr 1fr; }
    .model-slot-row { grid-template-columns: 1fr; }
  }
</style>
