<script>
  // The Council: a live argument inside the Think Tank. Three seats (Champion, Devil's Advocate, Scribe) and an
  // optional Pragmatist argue an idea or any motion; the Scribe chairs and delivers the verdict. The owner holds
  // the gavel (button or G) to pause, speak to a seat or set a constraint, resume, adjourn or stop.
  // All state comes through thinktank_council_* commands and the thinktank_council event stream (thinktank_control.py).
  import { onDestroy, onMount, tick } from "svelte";
  import { relativeTime } from "../../lib/format.js";
  import { ctx, copyText, askCerys, deleteItem, deleteThing, toast } from "../../lib/contextmenu.js";
  import SeatShape from "./SeatShape.svelte";

  let {
    ideas = null,
    focus = "",
    onCouncil = async () => ({}),
    onSink = () => {},
    onSection = () => {},
    onFocusConsumed = () => {},
  } = $props();

  const SEAT_KEYS = ["champion", "advocate", "pragmatist", "scribe"];
  const SEAT_TONES = { champion: "silk", advocate: "rose", pragmatist: "amber", scribe: "ice" };
  const PROVIDER_LABELS = { cerys: "Cerys's brain", ollama: "Local Ollama", api: "API" };
  const VERDICT_LABELS = { adopt: "Adopt", amend: "Adopt with changes", kill: "Kill" };
  const VERDICT_TONES = { adopt: "good", amend: "warn", kill: "crit" };
  const STATUS_TONES = { running: "accent", completed: "good", adjourned: "warn", stopped: "warn",
    partial: "warn", failed: "crit", busy: "warn" };
  const STATUS_LABELS = { running: "in session", completed: "completed", adjourned: "adjourned",
    stopped: "stopped", partial: "partial", failed: "failed", busy: "busy" };

  function idleLive() {
    return { running: false, council_id: null, motion: "", idea_id: null, status: "", seats: [], rounds: 0,
      phase: "", round: 0, phase_label: "", paused: false, ending: "", lines: [], current: null, usage: {},
      verdict: null, notes: [], error: "", warning: "", started_at: null, log: [] };
  }

  function normalizeLive(raw) {
    const base = idleLive();
    if (!raw || typeof raw !== "object") return base;
    return {
      ...base, ...raw,
      lines: Array.isArray(raw.lines) ? raw.lines : [],
      seats: Array.isArray(raw.seats) ? raw.seats : [],
      notes: Array.isArray(raw.notes) ? raw.notes : [],
      log: Array.isArray(raw.log) ? raw.log : [],
      usage: raw.usage && typeof raw.usage === "object" ? raw.usage : {},
    };
  }

  function mergeLive(prev, next) {
    const incoming = normalizeLive(next);
    if (!prev || !prev.council_id || !incoming.council_id || prev.council_id !== incoming.council_id) {
      return incoming;
    }
    const bySeq = new Map();
    for (const line of prev.lines || []) bySeq.set(line.seq, line);
    for (const line of incoming.lines || []) bySeq.set(line.seq, line);
    const lines = [...bySeq.values()].sort((a, b) => (a.seq || 0) - (b.seq || 0));
    let current = incoming.current || null;
    if (prev.current && (!current || prev.current.seq === current.seq)) {
      if (!current || (prev.current.text || "").length > (current.text || "").length) current = prev.current;
    }
    const out = { ...incoming, lines, current };
    const prevDone = !prev.running && prev.status && prev.status !== "running";
    const nextLive = incoming.running || incoming.status === "running";
    if (prevDone && nextLive) {
      out.running = false;
      out.status = prev.status;
    }
    return out;
  }

  function copyCouncilSettings(defaults) {
    const d = defaults || {};
    const providers = { ...(d.seat_providers || {}) };
    const models = { ...(d.seat_models || {}) };
    const temps = { ...(d.seat_temperatures || {}) };
    for (const key of SEAT_KEYS) {
      providers[key] = providers[key] || "";
      models[key] = models[key] || "";
      if (temps[key] == null) temps[key] = key === "champion" ? 0.9 : key === "advocate" ? 0.6 : key === "pragmatist" ? 0.4 : 0.2;
    }
    return {
      rounds: Number(d.rounds) || 2,
      pragmatist: !!d.pragmatist,
      words_per_turn: Number(d.words_per_turn) || 80,
      max_llm_calls: Number(d.max_llm_calls) || 20,
      max_tokens: Number(d.max_tokens) || 80000,
      seat_providers: providers,
      seat_models: models,
      seat_temperatures: temps,
    };
  }

  let page = $state(null);
  let live = $state(idleLive());
  let detail = $state(null);
  let loading = $state(true);
  let error = $state("");
  let actionError = $state("");
  let detailLoading = $state(false);

  // convene form
  let motion = $state("");
  let ideaChoice = $state("");
  let constraint = $state("");
  let rounds = $state(2);
  let pragmatist = $state(false);
  let starting = $state(false);
  let startError = $state("");
  let formSynced = false;

  // the floor
  let floorTarget = $state("all");
  let floorText = $state("");
  let sending = $state(false);

  // council settings
  let settingsOpen = $state(false);
  let settingsForm = $state(null);
  let settingsDirty = $state(false);
  let settingsSaving = $state(false);
  let settingsMessage = $state("");
  let settingsError = $state("");

  // transcript
  let transcriptEl = $state(null);
  let stick = $state(true);

  let eventCount = 0;
  let lastFocus = "";

  const meta = $derived(page?.meta || null);
  const councils = $derived(page?.councils || []);
  const defaults = $derived(meta?.defaults || {});
  const previewSeats = $derived((meta?.seats || []).filter((s) => s.key !== "pragmatist" || pragmatist));
  const chamberSeats = $derived(live.seats?.length ? live.seats : previewSeats);
  const previewWarning = $derived(pragmatist ? (meta?.warning_with_pragmatist || meta?.warning || "")
    : (meta?.warning || ""));
  const showChamber = $derived(!!(live.running || live.council_id || live.lines?.length || live.verdict));
  const canStart = $derived(!!(ideaChoice || motion.trim().length >= 8));
  const usage = $derived(live.usage || {});
  const selectedIdea = $derived((ideas || []).find((i) => String(i.id) === String(ideaChoice)) || null);

  const shownLines = $derived.by(() => decorateLines(live.lines || [], live.current || null));
  const detailLines = $derived.by(() => decorateLines(detail?.lines || [], null));

  function phaseKey(line) {
    if (!line || line.kind === "floor") return "";
    if (line.kind === "verdict" || line.phase === "verdict") return "verdict:0";
    if (["opening", "rebuttal", "closing"].includes(line.phase)) return `${line.phase}:${line.round || 0}`;
    return "";
  }

  function decorateLines(lines, current) {
    const out = [];
    let lastKey = "";
    let seen = new Set();
    for (const line of lines || []) {
      const key = phaseKey(line);
      const showPhase = !!key && key !== lastKey;
      if (key) lastKey = key;
      if (line.seq != null) seen.add(line.seq);
      out.push({ ...line, showPhase, streaming: false });
    }
    if (current && !seen.has(current.seq)) {
      const line = { ...current, text: current.text || "" };
      const key = phaseKey(line);
      const showPhase = !!key && key !== lastKey;
      out.push({ ...line, showPhase, streaming: true });
    }
    return out;
  }

  function phaseTitle(line) {
    if (!line) return "";
    if (line.kind === "verdict" || line.phase === "verdict") return "The verdict";
    if (line.phase === "opening") return "Opening statements";
    if (line.phase === "rebuttal") {
      const total = live.rounds || detail?.rounds || 0;
      return `Rebuttal · round ${line.round || 1}${total ? ` of ${total}` : ""}`;
    }
    if (line.phase === "closing") return "Closing statements";
    return line.phase || "";
  }

  function seatByKey(key) {
    return (live?.seats || []).find((s) => s.key === key)
      || (detail?.seats || []).find((s) => s.key === key)
      || (meta?.seats || []).find((s) => s.key === key)
      || null;
  }

  function speakerLabel(key) {
    if (!key) return "";
    if (key === "owner") return "You";
    const seat = seatByKey(key);
    return seat?.label || key;
  }

  function verdictLabel(word) {
    return meta?.verdicts?.[word] || VERDICT_LABELS[word] || word || "";
  }

  function statusLabel(status) {
    return STATUS_LABELS[status] || status || "";
  }

  function tokens(n) {
    const v = Number(n || 0);
    return v >= 1000 ? `${(v / 1000).toFixed(1)}k` : String(v);
  }

  function usagePct(used, max) {
    const u = Number(used || 0);
    const m = Number(max || 0);
    return m > 0 ? Math.min(100, Math.round((u / m) * 100)) : 0;
  }

  function touchSettings() {
    settingsDirty = true;
    settingsMessage = "";
  }

  async function loadPage() {
    loading = true;
    error = "";
    try {
      const data = await onCouncil("thinktank_council");
      page = data || null;
      live = mergeLive(live, data?.live);
      if (page?.meta) {
        if (!settingsForm || !settingsDirty) settingsForm = copyCouncilSettings(page.meta.defaults);
        if (!formSynced) {
          const d = page.meta.defaults || {};
          rounds = Number(d.rounds) || 2;
          pragmatist = !!d.pragmatist;
          formSynced = true;
        }
      }
    } catch (e) {
      error = e?.message || "Couldn't read the council";
    } finally {
      loading = false;
    }
  }

  async function start() {
    startError = "";
    actionError = "";
    if (!canStart) {
      startError = "Write a motion (at least a few words) or pick an idea.";
      return;
    }
    starting = true;
    detail = null;
    const payload = { rounds: Number(rounds), pragmatist: !!pragmatist };
    if (constraint.trim()) payload.constraint = constraint.trim();
    if (ideaChoice) payload.idea_id = Number(ideaChoice);
    else payload.motion = motion.trim();
    try {
      const res = await onCouncil("thinktank_council_start", payload);
      if (!live.running && res?.live) live = normalizeLive(res.live);
      if (!live.motion) live.motion = selectedIdea?.title || motion.trim().split("\n")[0].slice(0, 160) || "Council";
      motion = "";
      constraint = "";
      ideaChoice = "";
      stick = true;
    } catch (e) {
      startError = e?.message || "The council couldn't start";
    } finally {
      starting = false;
    }
  }

  async function sendCmd(cmd, extra = {}) {
    actionError = "";
    sending = true;
    try {
      await onCouncil("thinktank_council_cmd", { cmd, ...extra });
      return true;
    } catch (e) {
      actionError = e?.message || "The council didn't take that";
      toast(actionError);
      return false;
    } finally {
      sending = false;
    }
  }

  async function gavel() {
    if (!live.running || live.ending) return;
    if (live.paused) return resume();
    await sendCmd("gavel");
  }

  async function resume() {
    if (!live.running || live.ending) return;
    await sendCmd("resume");
  }

  async function speak() {
    if (!live.running || live.ending) return;
    const text = floorText.trim();
    if (text.length < 2) return;
    const ok = await sendCmd("address", { to: floorTarget || "all", text });
    if (ok) floorText = "";
  }

  async function adjourn() {
    if (!live.running || live.ending) return;
    await sendCmd("adjourn");
  }

  async function stopCouncil() {
    if (!live.running || live.ending) return;
    await sendCmd("stop");
  }

  async function saveSettings() {
    if (!settingsForm) return;
    settingsSaving = true;
    settingsError = "";
    settingsMessage = "";
    try {
      const payload = {
        rounds: Number(settingsForm.rounds),
        pragmatist: !!settingsForm.pragmatist,
        words_per_turn: Number(settingsForm.words_per_turn),
        max_llm_calls: Number(settingsForm.max_llm_calls),
        max_tokens: Number(settingsForm.max_tokens),
        seat_providers: { ...settingsForm.seat_providers },
        seat_models: { ...settingsForm.seat_models },
        seat_temperatures: Object.fromEntries(SEAT_KEYS.map((k) => [k, Number(settingsForm.seat_temperatures[k])])),
      };
      const res = await onCouncil("thinktank_council_settings_set", { council: payload });
      if (res?.meta) page = { ...(page || {}), meta: res.meta };
      settingsForm = copyCouncilSettings(res?.meta?.defaults || res?.council || payload);
      settingsDirty = false;
      settingsMessage = "Saved. New councils use these settings.";
      if (!live.running) {
        rounds = Number(res?.council?.rounds) || rounds;
        pragmatist = !!res?.council?.pragmatist;
      }
      toast(settingsMessage);
    } catch (e) {
      settingsError = e?.message || "Couldn't save the council settings";
    } finally {
      settingsSaving = false;
    }
  }

  function handleEvent(ev) {
    if (!ev || typeof ev !== "object") return;
    const kind = ev.event;
    eventCount += 1;
    if (kind === "deleted") {
      if (detail?.id === ev.id) detail = null;
      loadPage();
      return;
    }
    if (kind === "launch") return;
    if (kind === "exit") {
      live.running = false;
      live.paused = false;
      live.current = null;
      if (ev.status) live.status = ev.status;
      if (ev.error) live.error = ev.error;
      loadPage();
      return;
    }
    if (!live) live = idleLive();
    switch (kind) {
      case "created":
        live.council_id = ev.council_id || live.council_id;
        live.motion = ev.motion || live.motion;
        live.idea_id = ev.idea_id ?? live.idea_id;
        live.seats = ev.seats || [];
        live.rounds = ev.rounds || live.rounds;
        live.warning = ev.warning || "";
        live.usage = ev.usage || live.usage;
        live.started_at = ev.started_at || live.started_at;
        live.running = true;
        live.status = "running";
        break;
      case "phase":
        live.phase = ev.phase || "";
        live.round = ev.round || 0;
        live.phase_label = ev.label || "";
        if (ev.rounds) live.rounds = ev.rounds;
        break;
      case "turn":
        live.current = { seq: ev.seq, speaker: ev.speaker || "", kind: ev.kind || "speech",
          phase: ev.phase || "", round: ev.round || 0, cut_in: !!ev.cut_in,
          answering_owner: !!ev.answering_owner, text: "" };
        break;
      case "delta":
        if (live.current && live.current.seq === ev.seq) {
          live.current.text = (live.current.text || "") + (ev.text || "");
        }
        break;
      case "line": {
        const line = { ...ev };
        delete line.event;
        if (!live.lines.some((l) => l.seq === line.seq)) {
          live.lines.push(line);
          if (live.lines.length > 300) live.lines.splice(0, live.lines.length - 300);
        }
        if (live.current && live.current.seq === line.seq) live.current = null;
        break;
      }
      case "drop":
        if (live.current && live.current.seq === ev.seq) live.current = null;
        break;
      case "gavel":
        live.paused = true;
        break;
      case "resumed":
        live.paused = false;
        break;
      case "ending":
        live.ending = ev.how === "stop" ? "stop" : "adjourn";
        live.paused = false;
        break;
      case "verdict":
        live.verdict = ev.verdict || null;
        break;
      case "usage":
        live.usage = { calls: ev.calls ?? 0, tokens: ev.tokens ?? 0,
          max_calls: ev.max_calls ?? live.usage?.max_calls ?? 0,
          max_tokens: ev.max_tokens ?? live.usage?.max_tokens ?? 0 };
        break;
      case "log":
        live.log = [...(live.log || []), { level: ev.level || "info", message: ev.message || "" }].slice(-20);
        break;
      case "done":
        live.status = ev.status || "completed";
        live.verdict = ev.verdict || live.verdict;
        live.notes = Array.isArray(ev.notes) ? ev.notes : [];
        live.error = ev.error || "";
        if (ev.usage) live.usage = ev.usage;
        live.running = false;
        live.paused = false;
        live.current = null;
        break;
      case "error":
      case "busy":
        live.error = ev.message || "";
        live.status = kind === "error" ? "failed" : "busy";
        break;
      default:
        break;
    }
  }

  async function openCouncil(id) {
    if (!id) return;
    if (live.running && live.council_id === id) {
      detail = null;
      return;
    }
    actionError = "";
    detailLoading = true;
    try {
      const res = await onCouncil("thinktank_council_get", { id });
      detail = res?.council || null;
      if (!detail) throw new Error("That council isn't there");
      stick = false;
      tick().then(() => { if (transcriptEl) transcriptEl.scrollTop = 0; });
    } catch (e) {
      detail = null;
      toast(e?.message || "Couldn't open that council");
    } finally {
      detailLoading = false;
    }
  }

  async function downloadCouncil(id) {
    try {
      let council = detail && detail.id === id ? detail : null;
      if (!council || !council.transcript) {
        council = (await onCouncil("thinktank_council_get", { id }))?.council || null;
      }
      const text = council?.transcript || "";
      if (!text) throw new Error("The transcript is empty");
      const blob = new Blob([text], { type: "text/markdown;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `council-${id}.md`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      toast("Transcript downloaded");
    } catch (e) {
      toast(e?.message || "Couldn't download the transcript");
    }
  }

  const councilMenu = (c) => () => ({
    title: `Council · ${c.motion || "Untitled"}`,
    items: [
      { label: "Open", run: () => openCouncil(c.id) },
      { label: "Download Markdown", run: () => downloadCouncil(c.id) },
      { label: "Copy motion", run: () => copyText(c.motion || "") },
      c.verdict_detail?.headline ? { label: "Copy the verdict", run: () => copyText(c.verdict_detail.headline) } : null,
      { label: "Ask Cerys about this council",
        run: () => askCerys(`Council on "${c.motion || ""}": ${verdictLabel(c.verdict) || c.status}${c.verdict_detail?.headline ? ` — ${c.verdict_detail.headline}` : ""}`) },
      { separator: true },
      deleteItem("thinktank_council", c.id, {
        label: "Delete council…", name: `the council on “${c.motion || "untitled"}”`,
        disabled: c.status === "running" ? "The council is in session: stop it first" : false,
        detail: "Its whole argument and verdict go.",
        done: () => { if (detail?.id === c.id) detail = null; loadPage(); },
      }),
    ],
  });

  async function deleteDetail() {
    if (!detail) return;
    const c = detail;
    await deleteThing("thinktank_council", c.id, {
      name: `the council on “${c.motion || "untitled"}”`,
      detail: "Its whole argument and verdict go.",
      done: () => { if (detail?.id === c.id) detail = null; loadPage(); },
    });
  }

  function onTranscriptScroll() {
    if (!transcriptEl) return;
    stick = transcriptEl.scrollHeight - transcriptEl.scrollTop - transcriptEl.clientHeight < 48;
  }

  function onKey(event) {
    if (!live.running || detail) return;
    if (event.metaKey || event.ctrlKey || event.altKey) return;
    const target = event.target;
    if (target instanceof HTMLElement && (["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName)
      || target.isContentEditable)) return;
    if (document.querySelector(".palette, .ctx-menu, .lightbox")) return;
    if (event.key === "g" || event.key === "G") {
      event.preventDefault();
      if (live.paused) resume();
      else gavel();
    }
  }

  $effect(() => {
    // open a specific council when asked from an idea card
    const target = focus;
    if (!target || target === lastFocus || !page) return;
    lastFocus = target;
    openCouncil(target);
    onFocusConsumed();
  });

  $effect(() => {
    // auto-follow the live transcript while the owner hasn't scrolled up
    const key = `${live?.lines?.length || 0}:${live?.current?.seq || ""}:${live?.current?.text?.length || 0}:${detail?.id || ""}`;
    if (!key || !stick) return;
    tick().then(() => {
      if (transcriptEl) transcriptEl.scrollTop = transcriptEl.scrollHeight;
    });
  });

  onMount(async () => {
    await loadPage();
    onSink(handleEvent);
    window.addEventListener("keydown", onKey);
  });

  onDestroy(() => {
    onSink(null);
    window.removeEventListener("keydown", onKey);
  });
</script>

{#snippet councilLine(line, streaming)}
  <div class="cv-line" class:owner={line.speaker === "owner"} class:chair={line.kind === "chair"}
       class:verdict={line.kind === "verdict"} class:streaming={streaming} class:interrupted={line.interrupted}>
    <div class="cv-line-head">
      <span class="cv-speaker">{speakerLabel(line.speaker)}</span>
      {#if line.kind === "chair"}<span class="chip">chairing</span>{/if}
      {#if line.kind === "verdict"}<span class="chip accent">verdict</span>{/if}
      {#if line.cut_in}<span class="chip accent">cuts in</span>{/if}
      {#if line.answering_owner}<span class="chip good">answers you</span>{/if}
      {#if line.speaker === "owner" && line.addressed}
        <span class="chip">{line.addressed === "all" || line.addressed === "" ? "to everyone" : `to the ${speakerLabel(line.addressed)}`}</span>
      {/if}
      {#if line.interrupted}<span class="chip warn">cut off by the gavel</span>{/if}
    </div>
    <p class="cv-line-text">{line.text}{#if streaming}<span class="cv-cursor"></span>{/if}</p>
  </div>
{/snippet}

{#snippet verdictPanel(v, notes, err, status)}
  {#if v}
    <div class="cv-verdict {VERDICT_TONES[v.verdict] || ''}">
      <div class="cv-verdict-head">
        <span class="cv-verdict-word">{verdictLabel(v.verdict)}</span>
        <span class="chip {VERDICT_TONES[v.verdict] || ''}">the verdict</span>
      </div>
      {#if v.headline}<h3>{v.headline}</h3>{/if}
      {#if v.reasoning}<p class="cv-reasoning">{v.reasoning}</p>{/if}
      {#if v.changes?.length}
        <div class="cv-verdict-sub">Changes</div>
        <ul class="cv-changes">{#each v.changes as change}<li>{change}</li>{/each}</ul>
      {/if}
      <div class="cv-points">
        {#if v.strongest_for?.point}
          <div><span class="faint">Strongest point for{#if v.strongest_for.seat} ({speakerLabel(v.strongest_for.seat)}){/if}:</span>
            {v.strongest_for.point}</div>
        {/if}
        {#if v.strongest_against?.point}
          <div><span class="faint">Strongest point against{#if v.strongest_against.seat} ({speakerLabel(v.strongest_against.seat)}){/if}:</span>
            {v.strongest_against.point}</div>
        {/if}
        {#if v.pragmatist}
          <div><span class="faint">Pragmatist's bottom line:</span> {v.pragmatist}</div>
        {/if}
        {#if v.passed_because}
          <div><span class="faint">Why we passed:</span> {v.passed_because}</div>
        {/if}
      </div>
    </div>
  {:else if !status || status === "running"}
    <div class="empty">The Scribe is writing the verdict…</div>
  {:else}
    <div class="notice">No verdict ({statusLabel(status)}).</div>
  {/if}
  {#each notes || [] as note}<div class="notice">{note}</div>{/each}
  {#if err}<div class="notice error">{err}</div>{/if}
{/snippet}

<div class="cv-root">
  {#if error}<div class="notice error">{error}</div>{/if}
  {#if actionError}<div class="notice error">{actionError}</div>{/if}

  {#if detail}
    <div class="cv-detail">
      <div class="section-head">
        <button class="btn sm ghost" onclick={() => { detail = null; stick = true; }}>← Council</button>
        <h2>{detail.motion || "Council"}</h2>
        {#if detail.verdict}<span class="chip {VERDICT_TONES[detail.verdict] || ''}">{verdictLabel(detail.verdict)}</span>{/if}
        <span class="chip {STATUS_TONES[detail.status] || ''}">{statusLabel(detail.status)}</span>
        <span class="sub">{relativeTime(detail.finished_at || detail.started_at)} · {detail.calls ?? 0} calls ·
          {tokens(detail.tokens)} tokens</span>
        <span class="spacer"></span>
        <button class="btn sm" onclick={() => downloadCouncil(detail.id)}>Download Markdown</button>
        {#if detail.transcript}
          <button class="btn sm" onclick={() => copyText(detail.transcript, "Transcript copied")}>Copy</button>
        {/if}
      </div>
      {#if detail.idea_title}
        <p class="fine faint">Idea: {detail.idea_title}{detail.run_industry ? ` · ${detail.run_industry}` : ""}</p>
      {/if}
      {#if detail.brief}
        <details class="tt-details cv-brief-wrap"><summary>The motion</summary>
          <pre class="cv-brief">{detail.brief}</pre></details>
      {/if}
      <div class="cv-seats">
        {#each detail.seats || [] as seat (seat.key)}
          <div class="cv-seat">
            <SeatShape form={seat.form || "core"} speaking={false} tone={SEAT_TONES[seat.key] || "silk"} size={48} />
            <div class="cv-seat-info">
              <strong>{seat.label}</strong>
              <span class="faint">{seat.duty}</span>
              <span class="cv-route mono">{seat.provider}/{seat.model}{seat.temperature != null ? ` · t ${seat.temperature}` : ""}</span>
            </div>
          </div>
        {/each}
      </div>
      <div class="cv-transcript cv-detail-transcript" bind:this={transcriptEl} onscroll={onTranscriptScroll}>
        {#if !detailLines.length}<div class="cv-empty">No lines were recorded.</div>{/if}
        {#each detailLines as line (line.seq)}
          {#if line.showPhase}<div class="cv-phase">{phaseTitle(line)}</div>{/if}
          {@render councilLine(line, false)}
        {/each}
      </div>
      {@render verdictPanel(detail.verdict_detail, detail.notes || [], detail.error || "", detail.status || "")}
      <div class="cv-controls">
        <button class="btn sm danger" onclick={deleteDetail}>Delete council…</button>
      </div>
    </div>
  {:else}
    <div class="section-head">
      <h2>The Council</h2>
      <span class="sub">a live argument · you hold the gavel</span>
      <span class="spacer"></span>
      <button class="btn sm" onclick={loadPage} disabled={loading}>{loading ? "Refreshing…" : "Refresh"}</button>
    </div>

    {#if page?.elsewhere}
      <div class="notice">A council is in session from {page.elsewhere.where || "elsewhere"}
        ({page.elsewhere.motion || page.elsewhere.council_id}). One at a time: wait for it, or stop it there.</div>
    {/if}

    {#if detailLoading}<div class="loading"><span class="spinner"></span>Opening the council…</div>{/if}

    {#if showChamber}
      <div class="cv-chamber" class:paused={live.paused} class:ended={!live.running}>
        <div class="cv-chamber-head">
          <div class="cv-title">
            <span class="live-dot" class:busy={live.running} style={live.running ? "background:var(--rose)" : ""}></span>
            <strong>{live.motion || "Council"}</strong>
            <span class="chip {STATUS_TONES[live.status] || ''}">{statusLabel(live.status || (live.running ? "running" : ""))}</span>
            {#if live.running && live.phase_label}<span class="chip accent">{live.phase_label}</span>{/if}
            {#if live.paused}<span class="chip warn">paused · you hold the floor</span>{/if}
            {#if live.ending}<span class="chip warn">{live.ending === "stop" ? "stopping…" : "adjourning…"}</span>{/if}
          </div>
          <div class="cv-usage">
            <span class="chip">calls {usage.calls ?? 0}/{usage.max_calls || "—"}</span>
            <span class="chip">tokens {tokens(usage.tokens)}/{usage.max_tokens ? tokens(usage.max_tokens) : "—"}</span>
          </div>
        </div>
        {#if live.warning}<div class="notice">{live.warning}</div>{/if}
        <div class="cv-budget">
          <div class="meter" title={`${usage.calls ?? 0} of ${usage.max_calls || "?"} model calls`}>
            <i style={`width:${usagePct(usage.calls, usage.max_calls)}%`}></i>
          </div>
          <div class="meter" title={`${usage.tokens ?? 0} of ${usage.max_tokens || "?"} tokens`}>
            <i style={`width:${usagePct(usage.tokens, usage.max_tokens)}%`}></i>
          </div>
        </div>

        <div class="cv-seats">
          {#each chamberSeats as seat (seat.key)}
            {@const speaking = !!(live.running && !live.paused && !live.ending && live.current?.speaker === seat.key)}
            <div class="cv-seat" class:speaking class:chair={seat.key === "scribe"}>
              <SeatShape form={seat.form || "core"} {speaking} tone={SEAT_TONES[seat.key] || "silk"} size={64} />
              <div class="cv-seat-info">
                <strong>{seat.label}</strong>
                <span class="faint">{seat.duty}</span>
                <span class="cv-route mono">{seat.provider}/{seat.model}{seat.temperature != null ? ` · t ${seat.temperature}` : ""}</span>
              </div>
            </div>
          {/each}
        </div>

        <div class="cv-transcript" bind:this={transcriptEl} onscroll={onTranscriptScroll}>
          {#if !shownLines.length}
            <div class="cv-empty">The chamber is convening…</div>
          {/if}
          {#each shownLines as line (line.seq)}
            {#if line.showPhase}<div class="cv-phase">{phaseTitle(line)}</div>{/if}
            {@render councilLine(line, line.streaming)}
          {/each}
        </div>

        {#if live.log?.length}
          <details class="tt-details cv-log-wrap"><summary>Council log ({live.log.length})</summary>
            <div class="scan-feed tt-log mono">
              {#each live.log as entry}
                <div class="tt-log-line {entry.level}">{entry.message}</div>
              {/each}
            </div>
          </details>
        {/if}

        {#if live.verdict || !live.running}
          {@render verdictPanel(live.verdict, live.notes || [], live.error || "", live.status || "")}
        {/if}

        {#if live.running}
          {#if live.paused}
            <div class="cv-floor">
              <div class="cv-floor-title">You hold the floor.</div>
              <p class="fine faint">Speak to one seat and it answers first, or set a new constraint for everyone.
                Your words bind every later turn.</p>
              <div class="cv-floor-row">
                <select bind:value={floorTarget} aria-label="Who to address" disabled={sending || !!live.ending}>
                  <option value="all">Everyone (a constraint)</option>
                  {#each chamberSeats as seat}<option value={seat.key}>{seat.label}</option>{/each}
                </select>
                <textarea bind:value={floorText} maxlength="600" rows="2"
                  disabled={sending || !!live.ending}
                  placeholder={floorTarget === "all" ? "A new constraint for every seat…"
                    : `Say something to the ${speakerLabel(floorTarget)}…`}
                  onkeydown={(event) => {
                    if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); speak(); }
                  }}></textarea>
                <button class="btn primary sm" onclick={speak}
                        disabled={sending || !!live.ending || floorText.trim().length < 2}>
                  {sending ? "Speaking…" : "Speak"}</button>
              </div>
              <div class="cv-controls">
                <button class="btn sm" onclick={resume} disabled={sending || !!live.ending}>Resume <span class="kbd">G</span></button>
                <button class="btn sm" onclick={adjourn} disabled={sending || !!live.ending}>Adjourn → verdict</button>
                <button class="btn sm danger" onclick={stopCouncil} disabled={sending || !!live.ending}>Stop</button>
              </div>
            </div>
          {:else}
            <div class="cv-controls">
              <button class="btn sm" onclick={gavel} disabled={sending || !!live.ending}>⚖ Gavel <span class="kbd">G</span></button>
              <button class="btn sm" onclick={adjourn} disabled={sending || !!live.ending}>Adjourn → verdict</button>
              <button class="btn sm danger" onclick={stopCouncil} disabled={sending || !!live.ending}>Stop</button>
              <span class="fine faint">The gavel pauses the chamber mid-sentence; you can then speak to a seat or set a constraint.</span>
            </div>
          {/if}
        {:else}
          <div class="cv-controls">
            <button class="btn sm" onclick={() => { live = idleLive(); detail = null; stick = true; }}>New council</button>
            {#if live.council_id}
              <button class="btn sm" onclick={() => openCouncil(live.council_id)}>Open saved council</button>
            {/if}
          </div>
        {/if}
      </div>
    {:else}
      <div class="scan-card cv-convene">
        <div class="scan-card-head">
          <div class="grow">
            <h2>Convene a council</h2>
            <p class="fine faint">Pick an idea from a run, or write any motion. The Champion makes the best case, the
              Devil's Advocate attacks it, the Scribe chairs and gives the verdict; the Pragmatist is an optional fourth seat.</p>
          </div>
        </div>
        <div class="cv-form">
          <label class="scan-field scan-wide"><span>Argue an idea <span class="fine">(or leave blank to write a motion)</span></span>
            <select bind:value={ideaChoice} disabled={starting || live.running || !!page?.elsewhere}>
              <option value="">Write a motion below</option>
              {#each ideas || [] as idea (idea.id)}
                <option value={String(idea.id)}>#{idea.id} · {idea.title}{idea.run_industry ? ` — ${idea.run_industry}` : ""}{idea.status === "cut" ? " (cut)" : ""}</option>
              {/each}
            </select>
          </label>
          {#if selectedIdea}
            <div class="callout callout-info scan-wide">
              <strong>{selectedIdea.title}</strong>
              {#if selectedIdea.problem}<div>{selectedIdea.problem}</div>{/if}
              {#if selectedIdea.council}
                <div class="fine">Last verdict: {verdictLabel(selectedIdea.council.verdict)}
                  {selectedIdea.council.headline ? ` — ${selectedIdea.council.headline}` : ""}</div>
              {/if}
            </div>
          {:else}
            <label class="scan-field scan-wide"><span>The motion</span>
              <textarea bind:value={motion} maxlength="4000" rows="2" disabled={starting || live.running || !!page?.elsewhere}
                placeholder="e.g. Build a phone app that fills a small farm's monthly water-use report from meter photos"></textarea>
            </label>
          {/if}
          <label class="scan-field scan-wide"><span>A constraint for every seat <span class="fine">(optional)</span></span>
            <input bind:value={constraint} maxlength="600" disabled={starting || live.running || !!page?.elsewhere}
                   placeholder="e.g. keep it under two weeks of work">
          </label>
          <label class="scan-field"><span>Rebuttal rounds</span>
            <select bind:value={rounds} disabled={starting || live.running || !!page?.elsewhere}>
              {#each [1, 2, 3, 4] as n}<option value={n}>{n}</option>{/each}
            </select>
          </label>
          <div class="scan-field"><span>Seats</span>
            <div class="scan-flags">
              <label><input type="checkbox" bind:checked={pragmatist}
                            disabled={starting || live.running || !!page?.elsewhere}> Seat the Pragmatist (costs it out)</label>
            </div>
          </div>
        </div>
        {#if startError}<div class="notice error">{startError}</div>{/if}
        {#if previewWarning}<div class="notice">{previewWarning}</div>{/if}
        <div class="scan-actions cv-convene-actions">
          <button class="btn primary" onclick={start}
                  disabled={starting || live.running || !!page?.elsewhere || !canStart}>
            {starting ? "Convening…" : "Convene"}</button>
          <span class="fine faint">One council at a time. Nothing leaves this computer except the model calls to your
            configured provider.</span>
        </div>
      </div>

      <div class="scan-card">
        <div class="scan-card-head">
          <div class="grow">
            <h2>The seats</h2>
            <p class="fine faint">Each seat has its own brief and temperature, and can have its own model in the council
              settings below.</p>
          </div>
        </div>
        <div class="cv-seats">
          {#each previewSeats as seat (seat.key)}
            <div class="cv-seat" class:chair={seat.key === "scribe"}>
              <SeatShape form={seat.form || "core"} speaking={false} tone={SEAT_TONES[seat.key] || "silk"} size={56} />
              <div class="cv-seat-info">
                <strong>{seat.label}</strong>
                <span class="faint">{seat.duty}</span>
                <span class="cv-route mono">{seat.provider}/{seat.model}{seat.temperature != null ? ` · t ${seat.temperature}` : ""}</span>
              </div>
            </div>
          {/each}
        </div>
      </div>
    {/if}

    <div class="table-wrap">
      <div class="table-head"><span class="t">Past councils</span>
        <span class="r"><span class="fine faint">{councils.length}</span></span></div>
      {#if councils.length}
        <table>
          <thead><tr><th>Motion</th><th>Verdict</th><th>Status</th><th>Rounds</th><th>Calls</th><th>Tokens</th><th>When</th></tr></thead>
          <tbody>
            {#each councils as c (c.id)}
              <tr onclick={() => openCouncil(c.id)} use:ctx={councilMenu(c)}>
                <td><div class="cv-ind">{c.motion || "Untitled"}</div>
                  {#if c.idea_title}<div class="faint tt-small">idea: {c.idea_title}</div>{/if}</td>
                <td>{#if c.verdict}<span class="chip {VERDICT_TONES[c.verdict] || ''}">{verdictLabel(c.verdict)}</span>
                  {:else}<span class="faint">—</span>{/if}</td>
                <td><span class="chip {STATUS_TONES[c.status] || ''}">{statusLabel(c.status)}</span></td>
                <td class="mono">{c.rounds ?? "—"}</td>
                <td class="mono">{c.calls ?? 0}</td>
                <td class="mono">{tokens(c.tokens)}</td>
                <td>{relativeTime(c.finished_at || c.started_at)}</td>
              </tr>
            {/each}
          </tbody>
        </table>
      {:else}
        <div class="rail-empty">No councils yet. Convene one on an idea or a motion.</div>
      {/if}
    </div>

    <details class="tt-details cv-settings" bind:open={settingsOpen}>
      <summary>Council settings <span class="fine faint">· rounds, budget, a model per seat</span></summary>
      {#if settingsForm}
        <div class="cv-settings-body">
          <div class="cv-settings-grid">
            <label class="scan-field"><span>Rebuttal rounds</span>
              <input type="number" min="1" max="4" step="1" bind:value={settingsForm.rounds} oninput={touchSettings}></label>
            <label class="scan-field"><span>Words per turn</span>
              <input type="number" min="30" max="200" step="5" bind:value={settingsForm.words_per_turn} oninput={touchSettings}></label>
            <label class="scan-field"><span>Model call cap</span>
              <input type="number" min="6" max="80" step="1" bind:value={settingsForm.max_llm_calls} oninput={touchSettings}></label>
            <label class="scan-field"><span>Token cap</span>
              <input type="number" min="5000" max="500000" step="1000" bind:value={settingsForm.max_tokens} oninput={touchSettings}></label>
          </div>
          <div class="scan-flags">
            <label><input type="checkbox" bind:checked={settingsForm.pragmatist} onchange={touchSettings}>
              Seat the Pragmatist by default</label>
          </div>
          <div class="tt-sub-head">Model per seat <span class="fine faint">blank = its role's route; providers and keys live in Think Tank Settings</span></div>
          <div class="cv-seat-settings">
            {#each meta?.seats || [] as seat (seat.key)}
              <div class="cv-seat-setting">
                <div class="cv-seat-setting-name">
                  <strong>{seat.label}</strong>
                  <span class="faint fine">{seat.duty}</span>
                </div>
                <select bind:value={settingsForm.seat_providers[seat.key]} onchange={touchSettings}
                        aria-label={`${seat.label} provider`}>
                  <option value="">Its role's route</option>
                  {#each ["cerys", "ollama", "api"] as p}
                    <option value={p}>{PROVIDER_LABELS[p] || p}</option>
                  {/each}
                </select>
                {#if (settingsForm.seat_providers[seat.key] || seat.provider) === "cerys"}
                  <span class="faint fine">her model</span>
                {:else}
                  <input bind:value={settingsForm.seat_models[seat.key]} oninput={touchSettings}
                         placeholder={seat.model || "Default model"} spellcheck="false"
                         aria-label={`${seat.label} model`}>
                {/if}
                <label class="cv-temp"><span class="faint fine">temp</span>
                  <input type="number" min="0" max="1.5" step="0.05"
                         bind:value={settingsForm.seat_temperatures[seat.key]} oninput={touchSettings}
                         aria-label={`${seat.label} temperature`}></label>
              </div>
            {/each}
          </div>
          {#if settingsError}<div class="notice error">{settingsError}</div>{/if}
          <div class="cv-settings-actions">
            {#if settingsMessage}<span class="fine faint">{settingsMessage}</span>{/if}
            <button class="btn sm ghost" onclick={() => onSection("settings")}>Think Tank Settings…</button>
            <button class="btn sm primary" onclick={saveSettings} disabled={settingsSaving || !settingsDirty}>
              {settingsSaving ? "Saving…" : "Save council settings"}</button>
          </div>
        </div>
      {:else}
        <div class="loading">Reading the council settings…</div>
      {/if}
    </details>
  {/if}
</div>

<style>
  .cv-root { display:flex; flex-direction:column; gap:12px; }
  .fine { font-size:11px; line-height:1.5; margin:4px 0 0; }
  .notice { margin:4px 0; }
  .notice.error { border-left-color:var(--crit); color:var(--crit); }
  .cv-ind { color:var(--ink); }
  .tt-small { font-size:11px; margin-top:2px; line-height:1.45; }
  .cv-chamber { border:1px solid var(--line); background:var(--raised); border-radius:12px; padding:13px 14px;
    display:flex; flex-direction:column; gap:10px; }
  .cv-chamber.paused { border-color:color-mix(in srgb, var(--amber) 48%, var(--line)); }
  .cv-chamber.ended { background:var(--base); }
  .cv-chamber-head { display:flex; align-items:flex-start; gap:10px; flex-wrap:wrap; }
  .cv-title { display:flex; align-items:center; gap:7px; flex-wrap:wrap; min-width:0; flex:1; }
  .cv-title strong { font-size:14px; font-weight:640; overflow-wrap:anywhere; }
  .cv-usage { display:flex; gap:5px; flex-wrap:wrap; }
  .cv-budget { display:grid; grid-template-columns:1fr 1fr; gap:8px; }
  .cv-budget .meter { margin-top:0; height:4px; }
  .cv-seats { display:grid; grid-template-columns:repeat(auto-fit, minmax(190px, 1fr)); gap:8px; }
  .cv-seat { display:flex; align-items:center; gap:10px; border:1px solid var(--line); background:var(--base);
    border-radius:10px; padding:8px 10px; min-width:0; }
  .cv-seat.chair { border-color:color-mix(in srgb, var(--ice) 30%, var(--line)); }
  .cv-seat.speaking { border-color:color-mix(in srgb, var(--silk) 58%, var(--line));
    background:color-mix(in srgb, var(--silk) 7%, var(--base));
    box-shadow:0 0 0 3px color-mix(in srgb, var(--silk) 10%, transparent); }
  .cv-seat-info { display:flex; flex-direction:column; gap:2px; min-width:0; }
  .cv-seat-info strong { font-size:12.5px; }
  .cv-seat-info .faint { font-size:10.5px; line-height:1.4; }
  .cv-route { font-size:10px; color:var(--ink-ghost); overflow-wrap:anywhere; }
  .cv-transcript { border:1px solid var(--line); background:var(--void); border-radius:10px; padding:10px 12px;
    max-height:460px; overflow:auto; display:flex; flex-direction:column; gap:9px; }
  .cv-detail-transcript { max-height:520px; }
  .cv-empty { color:var(--ink-ghost); font-size:11.5px; padding:6px 2px; }
  .cv-phase { display:flex; align-items:center; gap:8px; color:var(--ink-faint); font-size:10px;
    letter-spacing:.1em; text-transform:uppercase; font-weight:650; margin-top:2px; }
  .cv-phase::after { content:""; flex:1; height:1px; background:var(--line); }
  .cv-line { border-left:2px solid transparent; padding:1px 0 1px 10px; }
  .cv-line.owner { border-left-color:var(--silk); }
  .cv-line.chair { border-left-color:color-mix(in srgb, var(--ice) 55%, var(--line)); }
  .cv-line.verdict { border-left-color:var(--amber); }
  .cv-line.streaming { border-left-color:var(--silk); }
  .cv-line-head { display:flex; align-items:center; gap:6px; flex-wrap:wrap; margin-bottom:3px; }
  .cv-speaker { font-size:10.5px; letter-spacing:.08em; text-transform:uppercase; color:var(--ink-faint);
    font-weight:650; }
  .cv-line.owner .cv-speaker { color:var(--silk); }
  .cv-line.chair .cv-speaker { color:var(--ice); }
  .cv-line-text { margin:0; font-size:12.5px; line-height:1.6; color:var(--ink); white-space:pre-wrap;
    overflow-wrap:anywhere; }
  .cv-line.streaming .cv-line-text { color:var(--ink); }
  .cv-cursor { display:inline-block; width:5px; height:12px; background:var(--accent); vertical-align:-2px;
    margin-left:2px; animation:cv-blink 1s steps(1) infinite; }
  @keyframes cv-blink { 50% { opacity:0; } }
  .cv-line.interrupted .cv-line-text { color:var(--ink-muted); }
  .cv-log-wrap { padding:6px 10px; }
  .cv-verdict { border:1px solid var(--line); border-left:3px solid var(--silk); background:var(--base);
    border-radius:10px; padding:11px 13px; display:flex; flex-direction:column; gap:7px; }
  .cv-verdict.good { border-left-color:var(--mint); }
  .cv-verdict.warn { border-left-color:var(--amber); }
  .cv-verdict.crit { border-left-color:var(--crit); }
  .cv-verdict-head { display:flex; align-items:center; gap:8px; flex-wrap:wrap; }
  .cv-verdict-word { font-size:14px; font-weight:650; }
  .cv-verdict h3 { margin:0; font-size:13px; font-weight:600; color:var(--ink); }
  .cv-reasoning { margin:0; font-size:12px; line-height:1.55; color:var(--ink-muted); }
  .cv-verdict-sub { font-size:10px; letter-spacing:.1em; text-transform:uppercase; color:var(--ink-faint);
    font-weight:650; }
  .cv-changes { margin:0; padding-left:18px; color:var(--ink-muted); font-size:12px; line-height:1.55; }
  .cv-points { display:flex; flex-direction:column; gap:4px; font-size:12px; line-height:1.5; color:var(--ink-muted); }
  .cv-points .faint { color:var(--ink-faint); }
  .cv-controls { display:flex; align-items:center; gap:7px; flex-wrap:wrap; }
  .cv-controls .fine { margin:0; }
  .cv-floor { border:1px solid color-mix(in srgb, var(--amber) 45%, var(--line)); border-radius:10px;
    background:color-mix(in srgb, var(--amber) 5%, var(--base)); padding:10px 11px; display:flex;
    flex-direction:column; gap:7px; }
  .cv-floor-title { font-size:12.5px; font-weight:650; color:var(--amber); }
  .cv-floor-row { display:flex; align-items:flex-start; gap:7px; flex-wrap:wrap; }
  .cv-floor-row select { padding:7px 9px; border-radius:7px; border:1px solid var(--line-strong);
    background:var(--base); color:var(--ink); outline:none; font-size:12px; }
  .cv-floor-row textarea { flex:1; min-width:220px; padding:7px 9px; border-radius:7px;
    border:1px solid var(--line-strong); background:var(--base); color:var(--ink); outline:none;
    font:inherit; font-size:12px; resize:vertical; }
  .cv-floor-row textarea:focus, .cv-floor-row select:focus { border-color:var(--silk); }
  .cv-convene .cv-form { display:grid; grid-template-columns:minmax(0,1fr) minmax(0,1fr); gap:10px; }
  .cv-convene .scan-wide { grid-column:1 / -1; }
  .cv-convene-actions { margin-top:10px; }
  .cv-convene-actions .fine { margin-left:auto; max-width:460px; }
  .cv-settings { padding:9px 13px; }
  .cv-settings-body { display:flex; flex-direction:column; gap:10px; padding-top:4px; }
  .cv-settings-grid { display:grid; grid-template-columns:repeat(auto-fit, minmax(150px, 1fr)); gap:10px; }
  .cv-seat-settings { display:flex; flex-direction:column; gap:7px; }
  .cv-seat-setting { display:grid; grid-template-columns:minmax(140px, 1.1fr) minmax(130px, 0.9fr) minmax(120px, 1fr) 88px;
    gap:8px; align-items:center; }
  .cv-seat-setting-name { display:flex; flex-direction:column; gap:1px; min-width:0; }
  .cv-seat-setting-name strong { font-size:12px; }
  .cv-seat-setting select, .cv-seat-setting input { width:100%; padding:6px 9px; border-radius:7px;
    border:1px solid var(--line-strong); background:var(--base); color:var(--ink); outline:none; font:inherit;
    font-size:12px; }
  .cv-seat-setting select:focus, .cv-seat-setting input:focus { border-color:var(--silk); }
  .cv-temp { display:flex; align-items:center; gap:5px; }
  .cv-temp .fine { margin:0; }
  .cv-settings-actions { display:flex; align-items:center; gap:8px; justify-content:flex-end; flex-wrap:wrap; }
  .cv-settings-actions .fine { margin-right:auto; }
  .cv-brief-wrap { padding:8px 12px; }
  .cv-brief { white-space:pre-wrap; overflow-wrap:anywhere; margin:0; color:var(--ink-muted); font-size:11.5px;
    line-height:1.6; }
  .cv-detail { display:flex; flex-direction:column; gap:10px; }
  .cv-detail .section-head { flex-wrap:wrap; }
  .tt-sub-head .fine { text-transform:none; letter-spacing:0; font-weight:400; margin:0; }
  .tt-sub-head { font-size:10.5px; letter-spacing:.1em; text-transform:uppercase; color:var(--ink-faint);
    font-weight:650; margin:4px 0 2px; display:flex; gap:8px; align-items:baseline; flex-wrap:wrap; }
  @media (max-width: 760px) {
    .cv-convene .cv-form { grid-template-columns:1fr; }
    .cv-seat-setting { grid-template-columns:1fr 1fr; }
    .cv-budget { grid-template-columns:1fr; }
    .cv-transcript { max-height:340px; }
  }
  @media (prefers-reduced-motion: reduce) {
    .cv-cursor { animation:none; }
  }
</style>
