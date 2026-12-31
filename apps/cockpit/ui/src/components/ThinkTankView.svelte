<script>
  // The Think Tank: the owner's ~/cerys/think-tank in Cerys Desktop. Pick an industry; it hunts the web for early signs of trouble,
  // forecasts what breaks, pitches software ideas, lets a critic attack them and a judge rank the survivors.
  // It runs on Cerys's brain unless its settings say otherwise. Everything here comes through typed thinktank_*
  // commands (thinktank_control.py); web addresses are text to copy, never links.
  import { relativeTime } from "../lib/format.js";
  import { ctx, copyText, askCerys, deleteItem, toast } from "../lib/contextmenu.js";
  import IdeaCard from "./thinktank/IdeaCard.svelte";
  import ThinkTankSettings from "./thinktank/ThinkTankSettings.svelte";
  import AskView from "./thinktank/AskView.svelte";
  import AskAnswer from "./thinktank/AskAnswer.svelte";
  import SearchAsk from "./thinktank/SearchAsk.svelte";
  import CouncilView from "./thinktank/CouncilView.svelte";

  let {
    section = "overview",
    overview = null,
    live = null,
    run = null,
    runs = null,
    ideas = null,
    signals = null,
    predictions = null,
    settings = null,
    loading = false,
    error = "",
    councilFocus = "",
    onSection = () => {},
    onRefresh = () => {},
    onStart = async () => {},
    onStop = async () => {},
    onAsk = async () => {},
    onSearch = async () => {},
    onRun = () => {},
    onBack = () => {},
    onFeedback = async () => ({}),
    onSave = async () => ({}),
    onKeySet = async () => ({}),
    onTest = async () => ({}),
    onCouncil = async () => ({}),
    onCouncilSink = () => {},
    onCouncilFocusConsumed = () => {},
    onOpenCouncil = () => {},
  } = $props();

  const SECTIONS = [
    ["ask", "Ask"], ["overview", "Research"], ["runs", "Runs"], ["ideas", "Ideas"],
    ["signals", "Signals"], ["predictions", "Predictions"], ["council", "Council"], ["settings", "Settings"],
  ];
  const PROVIDER_LABELS = { cerys: "Cerys's brain", ollama: "Ollama", api: "API" };
  const STATUS_TONE = { completed: "good", partial: "warn", running: "accent", failed: "crit", stopped: "warn", busy: "warn" };

  let industry = $state("");
  let ideasPerReport = $state("");
  let starting = $state(false);
  let startError = $state("");
  let ideaQuery = $state("");
  let ideaStatus = $state("all");
  let ideaRun = $state("");
  let signalQuery = $state("");
  let signalKind = $state("all");
  let predQuery = $state("");
  let copied = $state("");

  const stats = $derived(overview?.stats || {});
  const stages = $derived(live?.stages?.length ? live.stages : overview?.stages || []);
  const routes = $derived(overview?.routes || {});
  const providers = $derived([...new Set(Object.values(routes).map((r) => r.provider))]);
  const modelLabel = $derived(providers.length === 1 ? (PROVIDER_LABELS[providers[0]] || providers[0])
    : providers.length ? "mixed models" : "no model set");
  const running = $derived(!!live?.running);
  const recent = $derived(overview?.runs || []);
  const allRuns = $derived(runs || recent);
  const counts = $derived({
    runs: stats.runs, ideas: stats.ideas, signals: stats.signals, predictions: stats.predictions,
    council: stats.councils,
  });

  const shownIdeas = $derived.by(() => {
    const needle = ideaQuery.trim().toLowerCase();
    return (ideas || []).filter((i) =>
      (ideaStatus === "all" || i.status === ideaStatus)
      && (!ideaRun || i.run_id === ideaRun)
      && (!needle || [i.title, i.problem, i.who_has_it, i.solution, i.run_industry]
        .some((v) => String(v || "").toLowerCase().includes(needle))));
  });
  const shownSignals = $derived.by(() => {
    const needle = signalQuery.trim().toLowerCase();
    return (signals || []).filter((s) => (signalKind === "all" || s.kind === signalKind)
      && (!needle || [s.title, s.summary, s.category, s.run_industry]
        .some((v) => String(v || "").toLowerCase().includes(needle))));
  });
  const shownPredictions = $derived.by(() => {
    const needle = predQuery.trim().toLowerCase();
    return (predictions || []).filter((p) => !needle || [p.what_breaks, p.who_it_hits, p.reasoning, p.run_industry]
      .some((v) => String(v || "").toLowerCase().includes(needle)));
  });

  let industrySeeded = false;
  $effect(() => {
    const def = overview?.default_industry;
    if (!industrySeeded && def) {
      industrySeeded = true;
      if (!industry) industry = def;
    }
  });

  function stageState(key) {
    if (!live) return "";
    const idx = stages.findIndex((s) => s.key === key);
    const cur = stages.findIndex((s) => s.key === live.stage);
    if (!live.running && live.status && live.status !== "failed") return "done";
    if (idx < cur) return "done";
    if (idx === cur) return live.running ? "active" : "done";
    return "";
  }

  function domain(url) {
    try { return new URL(url).hostname.replace(/^www\./, ""); } catch { return ""; }
  }

  async function copy(url) {
    try {
      await navigator.clipboard.writeText(url);
      copied = url;
      setTimeout(() => { if (copied === url) copied = ""; }, 1400);
    } catch { /* the address is in the tooltip */ }
  }

  async function start() {
    startError = "";
    starting = true;
    try {
      await onStart(industry.trim(), ideasPerReport ? Number(ideasPerReport) : null);
    } catch (e) {
      startError = e?.message || "The run couldn't start";
    } finally {
      starting = false;
    }
  }

  async function debate(id) {
    await onCouncil("thinktank_council_start", { run_id: id });
    onSection("council");
  }

  async function convene(idea) {
    try {
      await onCouncil("thinktank_council_start", { idea_id: idea.id });
      onSection("council");
    } catch (e) {
      toast(e?.message || "The council couldn't start");
    }
  }

  // Right-click menus: the Think Tank's real actions for whatever was clicked.
  const viewMenu = () => ({
    title: "Think Tank",
    items: [
      running ? { label: live?.stopping ? "Stopping…" : "Stop the run", danger: true, disabled: !!live?.stopping, run: onStop }
        : { label: "New run…", run: () => onSection("overview") },
      live?.run_id && !running ? { label: "Open the last run", run: () => onRun(live.run_id) } : null,
      { label: "Refresh", disabled: loading, run: onRefresh },
      { label: "Go to", items: SECTIONS.map(([id, label]) => ({ label, checked: section === id, run: () => onSection(id) })) },
    ],
  });

  const runMenu = (r) => () => ({
    title: `Run · ${r.industry}`,
    items: [
      { label: "Open the run", run: () => onRun(r.id) },
      { label: "Run this industry again", disabled: running ? "A run is going" : r.kind === "ask" ? "This was a question" : false,
        run: () => { industry = r.industry; onSection("overview"); } },
      { label: "Copy industry", run: () => copyText(r.industry) },
      r.summary?.top_ideas?.[0]?.title ? { label: "Copy the top idea", run: () => copyText(r.summary.top_ideas[0].title) } : null,
      { label: "Ask Cerys about this run", run: () => askCerys(`Think Tank run: ${r.industry} · ${r.status} · top idea: ${r.summary?.top_ideas?.[0]?.title || "—"}`) },
      { separator: true },
      deleteItem("thinktank_run", r.id, {
        label: "Delete run…", name: `the ${r.industry} run`,
        disabled: r.status === "running" || (running && live?.run_id === r.id) ? "The run is going: stop it first" : false,
        detail: "Its ideas (and your ratings), signals, predictions, sources and report files go with it." }),
    ],
  });

  const signalMenu = (sig) => () => ({
    title: `Signal · ${sig.kind || "signal"}`,
    items: [
      sig.run_id && section !== "runs" ? { label: "Open its run", run: () => onRun(sig.run_id) } : null,
      { label: "Copy title", run: () => copyText(sig.title) },
      sig.summary ? { label: "Copy summary", run: () => copyText(sig.summary) } : null,
      sig.source_url ? { label: "Copy source address", run: () => copyText(sig.source_url, "Address copied") } : null,
      { label: "Ask Cerys about this signal", run: () => askCerys(`Think Tank signal (${sig.kind || "signal"}, ${sig.category || "—"}): ${sig.title}\n${sig.summary || ""}`) },
      { separator: true },
      deleteItem("thinktank_signal", sig.id, { label: "Delete signal…", name: `the signal “${sig.title || "untitled"}”` }),
    ],
  });

  const predictionMenu = (pr) => () => ({
    title: "Prediction",
    items: [
      { label: "Copy", run: () => copyText(`${pr.what_breaks || "Prediction"}${pr.who_it_hits ? ` · hits ${pr.who_it_hits}` : ""}${pr.horizon ? ` · ${pr.horizon}` : ""}`) },
      pr.reasoning ? { label: "Copy the reasoning", run: () => copyText(pr.reasoning) } : null,
      { label: "Ask Cerys about this prediction", run: () => askCerys(`Think Tank prediction: ${pr.what_breaks || ""}\n${pr.reasoning || ""}`) },
      { separator: true },
      deleteItem("thinktank_prediction", pr.id, { label: "Delete prediction…", name: `the prediction “${pr.what_breaks || "untitled"}”` }),
    ],
  });

  const sourceMenu = (src) => () => ({
    title: "Source",
    items: [
      src.url ? { label: "Copy address", run: () => copyText(src.url, "Address copied") } : null,
      src.title ? { label: "Copy title", run: () => copyText(src.title) } : null,
    ],
  });

  const industryMenu = (name) => () => ({
    title: "Industry",
    items: [
      { label: "Use for a new run", disabled: running ? "A run is going" : false, run: () => { industry = name; } },
      { label: "Copy", run: () => copyText(name) },
    ],
  });

  const liveMenu = () => live && ({
    title: "Live run",
    items: [
      live.running ? { label: live.stopping ? "Stopping…" : "Stop", danger: true, disabled: !!live.stopping, run: onStop } : null,
      !live.running && live.run_id ? { label: "Open the run", run: () => onRun(live.run_id) } : null,
      live.log?.length ? { label: "Copy the log", run: () => copyText(live.log.map((e) => (typeof e === "string" ? e : e.message || e.text || JSON.stringify(e))).join("\n"), "Log copied") } : null,
    ],
  });

  function tokens(n) {
    const v = Number(n || 0);
    return v >= 1000 ? `${(v / 1000).toFixed(1)}k` : String(v);
  }

  function pct(v) {
    return `${Math.round(Math.max(0, Math.min(1, Number(v) || 0)) * 100)}%`;
  }
</script>

{#snippet livePanel(l)}
  <div class="scan-live tt-live" use:ctx={liveMenu}>
    <div class="scan-live-head">
      <span class="live-dot" class:busy={l.running}></span>
      <strong>{l.industry || "Run"}</strong>
      <span class="chip {STATUS_TONE[l.status] || ''}">{l.stopping ? "stopping" : l.status || "starting"}</span>
      <span class="spacer"></span>
      <span class="mono faint">{l.progress || 0}%</span>
      {#if l.running}
        <button class="btn sm danger" onclick={onStop} disabled={l.stopping}
                title="End it at the next step; the report keeps what it found">
          {l.stopping ? "Stopping…" : "Stop"}</button>
      {:else if l.run_id}
        <button class="btn sm" onclick={() => onRun(l.run_id)}>Open the run</button>
      {/if}
    </div>
    <div class="tt-track">
      {#each stages as s}
        <span class="tt-stage {stageState(s.key)}">{s.label}</span>
      {/each}
    </div>
    <div class="scan-progress"><i style={`width:${l.progress || 0}%`}></i></div>
    {#if l.running && l.search_request}<SearchAsk request={l.search_request} {onSearch} />{/if}
    {#if l.error}<div class="notice error">{l.error}</div>{/if}
    {#if l.summary && !l.running}
      <div class="chips titles tt-summary">
        {#if l.kind !== "ask"}<span class="chip">{l.summary.signals ?? 0} signals</span>
        <span class="chip">{l.summary.predictions ?? 0} predictions</span>{/if}
        <span class="chip">{l.summary.ideas ?? 0} ideas</span>
        {#each l.summary.top_ideas || [] as t}
          <span class="chip accent">#{t.rank} {t.title}{t.score != null ? ` · ${Number(t.score).toFixed(1)}` : ""}</span>
        {/each}
      </div>
    {/if}
    {#if l.log?.length}
      <div class="scan-feed tt-log mono">
        {#each l.log.slice(-40) as entry}
          <div class="tt-log-line {entry.level}"><span class="faint">{entry.stage}</span> {entry.message}</div>
        {/each}
      </div>
    {/if}
  </div>
{/snippet}

{#snippet predictionCard(p)}
  <div class="card tt-pred" use:ctx={predictionMenu(p)}>
    <div class="tt-pred-head">
      <strong>{p.what_breaks || "Prediction"}</strong>
      <span class="chip" class:warn={p.outcome === "pending"} class:good={p.outcome === "right"}
            class:crit={p.outcome === "wrong"}>{p.outcome || "pending"}</span>
    </div>
    <div class="kv tt-kv">
      {#if p.who_it_hits}<dt>Who it hits</dt><dd>{p.who_it_hits}</dd>{/if}
      {#if p.horizon}<dt>Horizon</dt><dd>{p.horizon}</dd>{/if}
      {#if p.check_back_date}<dt>Check back</dt><dd>{p.check_back_date}</dd>{/if}
      <dt>Confidence</dt><dd><span class="conf"><span class="bar"><i style={`width:${pct(p.confidence)}`}></i></span>{pct(p.confidence)}</span></dd>
      {#if p.run_industry}<dt>Run</dt><dd>{p.run_industry} · {relativeTime(p.run_started_at)}</dd>{/if}
    </div>
    {#if p.reasoning}<p class="muted tt-p">{p.reasoning}</p>{/if}
    {#if p.evidence?.length}
      <div class="chips titles">{#each p.evidence as ev}<span class="chip" title={ev.url || ""}>{ev.signal_id || ev.id} · {ev.title}</span>{/each}</div>
    {/if}
  </div>
{/snippet}

<div class="view tt-view" use:ctx={viewMenu}>
  <div class="view-head">
    <div>
      <h1>Think Tank</h1>
      <p>ask it anything · research an industry · let the council argue · {modelLabel}{overview?.demo ? " · demo" : ""}</p>
    </div>
    <div class="head-actions">
      {#if running}<span class="chip accent"><span class="dot"></span>running · {live.progress || 0}%</span>{/if}
      {#if providers.includes("cerys")}<span class="chip good" title="Her one model, on this computer">her brain</span>{/if}
      {#if providers.includes("api")}<span class="chip warn" title="Prompts go to that API provider">API</span>{/if}
      <button class="btn sm" onclick={onRefresh} disabled={loading}>Refresh</button>
    </div>
  </div>

  <div class="sect-nav" role="tablist" aria-label="Think Tank sections">
    {#each SECTIONS as [id, label]}
      <button class="sect-tab" class:active={section === id} role="tab" aria-selected={section === id}
              onclick={() => onSection(id)}>
        {label}{#if counts[id] != null}<span class="sect-count">{counts[id]}</span>{/if}
      </button>
    {/each}
  </div>

  <div class="sect-scroll">
    {#if error}<div class="notice error">{error}</div>{/if}
    {#if !overview}
      <div class="empty">Opening the think-tank…</div>
    {:else if overview.available === false}
      <div class="card">
        <h3>The think-tank isn't here</h3>
        <p class="muted">{overview.error}</p>
        <p class="fine faint">Cerys Desktop reads the think-tank in place (default <span class="mono">~/cerys/think-tank</span>; set
          <span class="mono">CERYS_APP_THINKTANK_ROOT</span> for another folder).</p>
      </div>
    {:else if section === "ask"}
      {#if live?.running}{@render livePanel(live)}{/if}
      <AskView busy={running} elsewhere={overview.elsewhere} demo={!!overview.demo} {onAsk} />
      {#if live && !live.running && live.status}{@render livePanel(live)}{/if}
      {#if recent.some((r) => r.kind === "ask")}
        <div class="table-wrap"><div class="table-head"><span class="t">Asked before</span></div>
          <table><tbody>
            {#each recent.filter((r) => r.kind === "ask") as r}
              <tr onclick={() => onRun(r.id)} use:ctx={runMenu(r)}><td class="tt-ind">{r.industry}</td>
                <td>{r.summary?.top_ideas?.[0]?.title || "—"}</td><td>{relativeTime(r.started_at)}</td></tr>
            {/each}
          </tbody></table></div>
      {/if}
    {:else if section === "overview"}
      <div class="scan-card">
        <div class="scan-card-head">
          <div class="grow">
            <h2>New run</h2>
            <p class="fine faint">One industry, seven steps: research, forecast, invent, wildcard, critic, judge, report.
              On {modelLabel}; its web searches are the only thing that leaves this computer, and you see them first.</p>
          </div>
        </div>
        <div class="tt-start">
          <input class="tt-industry" bind:value={industry} maxlength="100" placeholder="An industry, e.g. farming"
                 disabled={running} onkeydown={(event) => { if (event.key === "Enter" && !running) start(); }}
                 aria-label="Industry">
          <select class="tt-ideas" bind:value={ideasPerReport} disabled={running} aria-label="Ideas per report"
                  title="Ideas in the report (blank: the setting)">
            <option value="">ideas: default</option>
            {#each [3, 5, 7, 10] as n}<option value={String(n)}>{n} ideas</option>{/each}
          </select>
          {#if running}
            <button class="btn" disabled>Running…</button>
          {:else}
            <button class="btn primary" onclick={start}
                    disabled={starting || industry.trim().length < 2 || !!overview.elsewhere}>
              {starting ? "Starting…" : "Start run"}</button>
          {/if}
        </div>
        {#if overview.industries?.length}
          <div class="chips tt-suggest">
            {#each overview.industries as name}
              <button class="chip" class:accent={industry === name} disabled={running}
                      onclick={() => { industry = name; }} use:ctx={industryMenu(name)}>{name}</button>
            {/each}
          </div>
        {/if}
        {#if startError}<div class="notice error">{startError}</div>{/if}
        {#if overview.elsewhere}
          <div class="notice">A run is going in {overview.elsewhere.where || "another window"}
            ({overview.elsewhere.industry || overview.elsewhere.run_id}). One at a time: wait, or stop it there.</div>
        {/if}
        {#if live && (live.running || live.status)}{@render livePanel(live)}{/if}
      </div>

      <div class="stat-row">
        <div class="stat"><div class="n">{stats.runs ?? 0}</div><div class="l">Runs</div>
          <div class="d">{stats.last_run ? `last ${relativeTime(stats.last_run.started_at)}` : "none yet"}</div></div>
        <div class="stat"><div class="n">{stats.signals ?? 0}</div><div class="l">Signals</div></div>
        <div class="stat"><div class="n">{stats.predictions ?? 0}</div><div class="l">Predictions</div></div>
        <div class="stat"><div class="n">{stats.ideas ?? 0}</div><div class="l">Ideas</div>
          <div class="d">{stats.top_ideas ?? 0} top</div></div>
        <div class="stat"><div class="n">{stats.feedback ?? 0}</div><div class="l">Feedback</div></div>
      </div>

      <div class="table-wrap">
        <div class="table-head"><span class="t">Recent runs</span>
          <span class="r"><button class="btn sm ghost" onclick={() => onSection("runs")}>All runs</button></span></div>
        {#if recent.length}
          <table>
            <thead><tr><th>Industry</th><th>Status</th><th>Top idea</th><th>Calls</th><th>When</th></tr></thead>
            <tbody>
              {#each recent as r}
                <tr onclick={() => onRun(r.id)} use:ctx={runMenu(r)}>
                  <td class="tt-ind">{r.industry}</td>
                  <td><span class="chip {STATUS_TONE[r.status] || ''}">{r.status}</span></td>
                  <td>{r.summary?.top_ideas?.[0]?.title || "—"}</td>
                  <td class="mono">{r.calls ?? 0}</td>
                  <td>{relativeTime(r.started_at)}</td>
                </tr>
              {/each}
            </tbody>
          </table>
        {:else}
          <div class="rail-empty">No runs yet. Pick an industry above.</div>
        {/if}
      </div>

      <div class="card">
        <h3>Who thinks for it</h3>
        <div class="tt-routes">
          {#each Object.entries(routes) as [role, r]}
            <div class="tt-route"><span class="faint">{role}</span>
              <span class="chip" class:good={r.provider === "cerys"} class:warn={r.provider === "api"}>
                {r.provider === "cerys" ? "Cerys's brain" : `${PROVIDER_LABELS[r.provider] || r.provider} · ${r.model || "no model"}`}</span></div>
          {/each}
        </div>
        <p class="fine faint">Change it in <button class="linkish" onclick={() => onSection("settings")}>Settings</button>.</p>
      </div>

    {:else if section === "runs"}
      {#if run}
        <div class="section-head">
          <button class="btn sm ghost" onclick={onBack}>← Runs</button>
          <h2>{run.industry}</h2>
          <span class="chip {STATUS_TONE[run.live ? 'running' : run.status] || ''}">{run.live ? "running" : run.status}</span>
          <span class="sub">{relativeTime(run.started_at)} · {run.id}</span>
        </div>
        {#if run.live}{@render livePanel(run.live)}{/if}
        {#each run.notes || [] as note}<div class="notice">{note}</div>{/each}
        {#if run.error}<div class="notice error">{run.error}</div>{/if}
        {#if run.ask}<AskAnswer ask={run.ask} canDebate={!run.live && (run.ideas || []).some((i) => i.status !== "cut")} onDebate={() => debate(run.id)} />{:else}
        <div class="stat-row">
          <div class="stat"><div class="n">{run.signals?.length ?? 0}</div><div class="l">Signals</div>
            <div class="d">{run.summary?.leading_signals ?? 0} leading · {run.summary?.lagging_signals ?? 0} lagging</div></div>
          <div class="stat"><div class="n">{run.predictions?.length ?? 0}</div><div class="l">Predictions</div></div>
          <div class="stat"><div class="n">{(run.ideas || []).filter((i) => i.status !== "cut").length}</div>
            <div class="l">Ideas kept</div><div class="d">{(run.ideas || []).filter((i) => i.status === "cut").length} cut by the critic</div></div>
          <div class="stat"><div class="n">{run.calls ?? 0}</div><div class="l">Model calls</div>
            <div class="d">{tokens(run.tokens)} tokens</div></div>
        </div>
        {/if}

        <div class="section-head"><h2>{run.ask ? "The answers" : "Ideas"}</h2><span class="sub">ranked by the judge</span></div>
        <div class="tt-ideas-list">
          {#each (run.ideas || []).filter((i) => i.status !== "cut") as idea, n (idea.id)}
            <IdeaCard {idea} criteria={run.ask?.frame?.criteria} open={n === 0} {onFeedback} onConvene={convene} {onOpenCouncil} />
          {:else}
            <div class="rail-empty">No ideas survived this run.</div>
          {/each}
        </div>
        {#if (run.ideas || []).some((i) => i.status === "cut")}
          <details class="tt-details">
            <summary>Cut by the critic ({(run.ideas || []).filter((i) => i.status === "cut").length})</summary>
            <div class="tt-ideas-list">
              {#each (run.ideas || []).filter((i) => i.status === "cut") as idea (idea.id)}
                <IdeaCard {idea} {onFeedback} onConvene={convene} {onOpenCouncil} />
              {/each}
            </div>
          </details>
        {/if}

        {#if run.predictions?.length}
          <div class="section-head"><h2>Predictions</h2><span class="sub">what breaks, and when to check</span></div>
          <div class="tt-preds">{#each run.predictions as p (p.id)}{@render predictionCard(p)}{/each}</div>
        {/if}

        {#if run.signals?.length}
          <div class="table-wrap">
            <div class="table-head"><span class="t">Signals</span></div>
            <table>
              <thead><tr><th>Kind</th><th>Signal</th><th>Category</th><th>Source</th></tr></thead>
              <tbody>
                {#each run.signals as s (s.id)}
                  <tr class="tt-static" use:ctx={signalMenu(s)}>
                    <td><span class="chip" class:accent={s.kind === "leading"}>{s.kind || "—"}</span></td>
                    <td><div class="tt-ind">{s.title}</div><div class="faint tt-small">{s.summary}</div></td>
                    <td>{s.category || "—"}</td>
                    <td>{#if s.source_url}<button class="tt-copy mono" title={s.source_url}
                          onclick={() => copy(s.source_url)}>{copied === s.source_url ? "copied" : domain(s.source_url)}</button>{/if}</td>
                  </tr>
                {/each}
              </tbody>
            </table>
          </div>
        {/if}

        {#if run.sources?.length}
          <details class="tt-details">
            <summary>Sources read ({run.sources.length})</summary>
            <div class="tt-sources">
              {#each run.sources as src}
                <div class="tt-link-row" use:ctx={sourceMenu(src)}>
                  <span class="mono faint">{src.source_key}</span>
                  <span>{src.title || domain(src.url)}</span>
                  {#if !src.fetched}<span class="chip warn">snippet only</span>{/if}
                  {#if src.url}<button class="tt-copy mono" title={src.url} onclick={() => copy(src.url)}>
                    {copied === src.url ? "copied" : domain(src.url)}</button>{/if}
                </div>
              {/each}
            </div>
          </details>
        {/if}

        <div class="card">
          <h3>Models used</h3>
          <div class="tt-routes">
            {#each Object.entries(run.models || {}) as [role, m]}
              <div class="tt-route"><span class="faint">{role}</span>
                <span class="chip" class:good={m.provider === "cerys"}>
                  {m.provider === "cerys" ? "Cerys's brain" : `${m.provider} · ${m.model}`}</span></div>
            {/each}
          </div>
          {#if run.report_html}<p class="fine faint">Full report file: <span class="mono">reports/{run.report_html}</span></p>{/if}
        </div>

        {#if run.log?.length}
          <details class="tt-details">
            <summary>Run log ({run.log.length})</summary>
            <div class="scan-feed tt-log mono">
              {#each run.log as entry}
                <div class="tt-log-line {entry.level}"><span class="faint">{entry.stage}</span> {entry.message}</div>
              {/each}
            </div>
          </details>
        {/if}
      {:else}
        <div class="table-wrap">
          <div class="table-head"><span class="t">All runs</span></div>
          {#if allRuns.length}
            <table>
              <thead><tr><th>Industry</th><th>Status</th><th>Top idea</th><th>Ideas</th><th>Calls</th><th>Tokens</th><th>When</th></tr></thead>
              <tbody>
                {#each allRuns as r (r.id)}
                  <tr onclick={() => onRun(r.id)} use:ctx={runMenu(r)}>
                    <td class="tt-ind">{r.industry}</td>
                    <td><span class="chip {STATUS_TONE[r.status] || ''}">{r.status}</span></td>
                    <td>{r.summary?.top_ideas?.[0]?.title || "—"}</td>
                    <td class="mono">{r.summary?.ideas ?? "—"}</td>
                    <td class="mono">{r.calls ?? 0}</td>
                    <td class="mono">{tokens(r.tokens)}</td>
                    <td>{relativeTime(r.started_at)}</td>
                  </tr>
                {/each}
              </tbody>
            </table>
          {:else}
            <div class="rail-empty">No runs yet.</div>
          {/if}
        </div>
      {/if}

    {:else if section === "ideas"}
      <div class="toolbar-row">
        <input class="input" bind:value={ideaQuery} placeholder="Search ideas…" aria-label="Search ideas">
        <select class="select" bind:value={ideaStatus} aria-label="Which ideas">
          <option value="all">All ideas</option><option value="top">Top</option>
          <option value="survivor">Survivors</option><option value="cut">Cut</option>
        </select>
        <select class="select" bind:value={ideaRun} aria-label="Run">
          <option value="">All runs</option>
          {#each allRuns as r}<option value={r.id}>{r.industry} · {relativeTime(r.started_at)}</option>{/each}
        </select>
      </div>
      {#if !ideas}
        <div class="empty">Reading ideas…</div>
      {:else}
        <div class="tt-ideas-list">
          {#each shownIdeas as idea (idea.id)}
            <IdeaCard {idea} showRun {onFeedback} onConvene={convene} {onOpenCouncil} />
          {:else}
            <div class="rail-empty">No ideas match.</div>
          {/each}
        </div>
      {/if}

    {:else if section === "council"}
      <CouncilView ideas={ideas} focus={councilFocus || ""} onCouncil={onCouncil} onSink={onCouncilSink}
                   onSection={onSection} onFocusConsumed={onCouncilFocusConsumed} />

    {:else if section === "signals"}
      <div class="toolbar-row">
        <input class="input" bind:value={signalQuery} placeholder="Search signals…" aria-label="Search signals">
        <select class="select" bind:value={signalKind} aria-label="Kind">
          <option value="all">Leading and lagging</option><option value="leading">Leading</option>
          <option value="lagging">Lagging</option>
        </select>
      </div>
      {#if !signals}
        <div class="empty">Reading signals…</div>
      {:else}
        <div class="table-wrap">
          <table>
            <thead><tr><th>Kind</th><th>Signal</th><th>Category</th><th>Date</th><th>Run</th><th>Source</th></tr></thead>
            <tbody>
              {#each shownSignals as s (s.id)}
                <tr class="tt-static" use:ctx={signalMenu(s)}>
                  <td><span class="chip" class:accent={s.kind === "leading"}>{s.kind || "—"}</span></td>
                  <td><div class="tt-ind">{s.title}</div><div class="faint tt-small">{s.summary}</div></td>
                  <td>{s.category || "—"}</td>
                  <td class="mono">{s.date || "—"}</td>
                  <td><button class="linkish" onclick={() => onRun(s.run_id)}>{s.run_industry}</button></td>
                  <td>{#if s.source_url}<button class="tt-copy mono" title={s.source_url}
                        onclick={() => copy(s.source_url)}>{copied === s.source_url ? "copied" : domain(s.source_url)}</button>{/if}</td>
                </tr>
              {:else}
                <tr class="tt-static"><td colspan="6" class="faint">No signals match.</td></tr>
              {/each}
            </tbody>
          </table>
        </div>
      {/if}

    {:else if section === "predictions"}
      <div class="toolbar-row">
        <input class="input" bind:value={predQuery} placeholder="Search predictions…" aria-label="Search predictions">
      </div>
      {#if !predictions}
        <div class="empty">Reading predictions…</div>
      {:else}
        <div class="tt-preds">
          {#each shownPredictions as p (p.id)}{@render predictionCard(p)}{:else}<div class="rail-empty">No predictions match.</div>{/each}
        </div>
      {/if}

    {:else if section === "settings"}
      <ThinkTankSettings {settings} {onSave} {onKeySet} {onTest} />
    {/if}
  </div>
</div>

<style>
  .fine { font-size:11px; line-height:1.5; margin:4px 0 0; }
  .notice { margin:4px 0; }
  .notice.error { border-left-color:var(--crit); color:var(--crit); }
  .tt-view { min-height:0; }
  .tt-start { display:flex; gap:8px; align-items:center; flex-wrap:wrap; }
  .tt-industry { flex:1; min-width:220px; padding:9px 11px; border-radius:9px; border:1px solid var(--line-strong);
    background:var(--base); color:var(--ink); outline:none; font-size:13px; }
  .tt-industry:focus { border-color:var(--silk); box-shadow:0 0 0 3px color-mix(in srgb, var(--silk) 12%, transparent); }
  .tt-ideas { padding:8px 10px; border-radius:9px; border:1px solid var(--line-strong); background:var(--base);
    color:var(--ink); outline:none; }
  .tt-suggest { margin-top:9px; }
  .tt-suggest .chip { cursor:pointer; }
  .tt-live { margin-top:12px; }
  .tt-track { display:flex; gap:4px; flex-wrap:wrap; margin:9px 0; }
  .tt-stage { font-size:10.5px; padding:3px 8px; border-radius:999px; border:1px solid var(--line); color:var(--ink-ghost);
    background:var(--base); }
  .tt-stage.done { color:var(--mint); border-color:color-mix(in srgb, var(--mint) 40%, var(--line)); }
  .tt-stage.active { color:var(--amber); border-color:color-mix(in srgb, var(--amber) 55%, var(--line));
    box-shadow:0 0 0 3px color-mix(in srgb, var(--amber) 14%, transparent); animation:tt-pulse 1.6s ease-in-out infinite; }
  @keyframes tt-pulse { 50% { box-shadow:0 0 0 5px color-mix(in srgb, var(--amber) 6%, transparent); } }
  @media (prefers-reduced-motion: reduce) { .tt-stage.active { animation:none; } }
  .tt-summary { margin:9px 0 2px; }
  .tt-log { font-size:11px; line-height:1.6; background:var(--void); border:1px solid var(--line); border-radius:8px;
    padding:8px 10px; }
  .tt-log-line { white-space:pre-wrap; overflow-wrap:anywhere; color:var(--ink-muted); }
  .tt-log-line.warn { color:var(--amber); }
  .tt-log-line.error { color:var(--crit); }
  .tt-ind { color:var(--ink); }
  .tt-small { font-size:11px; margin-top:2px; line-height:1.45; }
  .tt-static td { cursor:default; }
  .tt-routes { display:flex; flex-direction:column; gap:6px; margin-bottom:8px; }
  .tt-route { display:flex; align-items:center; gap:10px; font-size:12px; }
  .tt-route .faint { width:90px; }
  .tt-ideas-list { display:flex; flex-direction:column; gap:8px; }
  .tt-preds { display:grid; grid-template-columns:repeat(auto-fill, minmax(320px, 1fr)); gap:10px; }
  .tt-pred { margin-bottom:0; display:flex; flex-direction:column; gap:8px; }
  .tt-pred-head { display:flex; align-items:flex-start; gap:8px; }
  .tt-pred-head strong { font-size:13px; font-weight:600; flex:1; }
  .tt-kv dd { text-align:left; }
  .tt-p { margin:0; font-size:12px; line-height:1.55; }
  .tt-details { border:1px solid var(--line); background:var(--base); border-radius:12px; padding:9px 13px; }
  .tt-details summary { cursor:pointer; color:var(--ink-muted); font-size:12px; }
  .tt-details[open] summary { margin-bottom:10px; }
  .tt-sources { display:flex; flex-direction:column; gap:5px; }
  .tt-link-row { display:flex; align-items:center; gap:7px; font-size:12px; color:var(--ink-muted); flex-wrap:wrap; }
  .tt-copy { border:1px solid var(--line); background:var(--base); color:var(--ink-faint); border-radius:6px;
    padding:1px 7px; font-size:10.5px; }
  .tt-copy:hover { color:var(--silk); border-color:var(--line-strong); }
</style>
