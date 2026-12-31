/* AI Think Tank dashboard — vanilla JS, no build step */
(() => {
  "use strict";

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  const VIEW_META = {
    overview: ["Overview", "Your calm-before-the-storm research desk."],
    runs: ["Runs", "Every research run and its report."],
    run: ["Run detail", "Live progress and the finished report."],
    ideas: ["Ideas", "Top picks, critic notes and your feedback."],
    signals: ["Signals", "Leading and lagging evidence gathered by scouts."],
    predictions: ["Predictions", "What will break, for whom, and when to check back."],
    settings: ["Settings", "Models, search, budgets and scoring."],
  };
  const ROLE_LABELS = { scout: "Scout", forecaster: "Forecaster", inventor: "Inventor", critic: "Critic", judge: "Judge" };
  const SCORE_LABELS = {
    buildability: "Buildability", timing: "Timing", newness: "Newness",
    competition: "Competition", market_size: "Market size", helps_people: "Helps people",
  };
  const STAGE_DESC = {
    research: "Scout the web, fetch pages, extract cited signals.",
    forecast: "Connect weak signals into predictions.",
    invent: "Three personas pitch software ideas.",
    wildcard: "Borrow a trend from another field.",
    critic: "Search real competitors and cut weak ideas.",
    judge: "Score survivors and rank the top picks.",
    report: "Write a phone-friendly cited report.",
  };
  const RUN_NUMBER_FIELDS = [
    ["ideasPerReport", "Ideas per report", "run.ideas_per_report"],
    ["predictionsCount", "Predictions", "run.predictions"],
    ["ideasPerInventor", "Ideas per inventor", "run.ideas_per_inventor"],
    ["maxIdeas", "Max ideas total", "run.max_ideas"],
    ["maxQueries", "Max search queries", "search.max_queries"],
    ["resultsPerQuery", "Results per query", "search.results_per_query"],
    ["maxPages", "Max pages to fetch", "search.max_pages"],
    ["maxSignals", "Max signals", "search.max_signals"],
    ["maxCalls", "Max model calls / run", "run.max_llm_calls"],
    ["maxTokens", "Max tokens / run", "run.max_tokens"],
    ["temperature", "Temperature", "run.temperature"],
  ];

  const state = {
    meta: null,
    config: null,
    runs: [],
    stats: null,
    view: "overview",
    activeRunId: null,
    activeRunDetail: null,
    pollTimer: null,
    currentRunId: null,
    runDetail: null,
    ideas: [],
    signals: [],
    predictions: [],
    ideasFilter: { run: "all", status: "all", q: "" },
    signalsFilter: "all",
    toastTimer: null,
  };

  // ---------- helpers ----------
  function esc(value) {
    return String(value ?? "").replace(/[&<>"']/g, (c) => (
      { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
    ));
  }

  async function api(path, opts = {}) {
    const init = { method: opts.method || "GET", headers: {} };
    if (opts.body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = typeof opts.body === "string" ? opts.body : JSON.stringify(opts.body);
    }
    let resp;
    try {
      resp = await fetch(path, init);
    } catch (err) {
      throw new Error("Network error: could not reach the local server.");
    }
    let data = null;
    const text = await resp.text();
    if (text) {
      try { data = JSON.parse(text); } catch (_) { data = null; }
    }
    if (!resp.ok) {
      let detail = (data && (data.detail || data.error)) || resp.statusText || "Request failed";
      if (typeof detail !== "string") detail = JSON.stringify(detail);
      throw new Error(detail);
    }
    return data;
  }

  function toast(message, type = "info") {
    const el = $("#toast");
    el.textContent = message;
    el.className = "toast show " + type;
    if (state.toastTimer) clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => { el.className = "toast"; }, 3600);
  }

  function fmtDateTime(iso) {
    if (!iso) return "—";
    const d = new Date(iso);
    if (isNaN(d.getTime())) return String(iso);
    return d.toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
  }

  function fmtDate(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (isNaN(d.getTime())) return String(iso);
    return d.toLocaleDateString([], { month: "short", day: "numeric", year: "numeric" });
  }

  function fmtClock(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (isNaN(d.getTime())) return "";
    return d.toLocaleTimeString([], { hour12: false, hour: "2-digit", minute: "2-digit", second: "2-digit" });
  }

  function fmtNum(value) {
    const n = Number(value || 0);
    return n.toLocaleString();
  }

  function statusMeta(status) {
    const s = String(status || "").toLowerCase();
    const map = {
      completed: ["Completed", "good"],
      running: ["Running", "accent"],
      partial: ["Partial", "warn"],
      failed: ["Failed", "bad"],
      budget_stopped: ["Stopped at cap", "bad"],
      top: ["Top pick", "good"],
      survivor: ["Survivor", "warn"],
      cut: ["Cut by critic", "bad"],
      keep: ["Keep", "good"],
      drop: ["Drop", "bad"],
      pending: ["Pending", "neutral"],
      leading: ["Leading", "good"],
      lagging: ["Lagging", "bad"],
      low: ["Low competition", "good"],
      medium: ["Medium competition", "warn"],
      high: ["High competition", "bad"],
    };
    if (map[s]) return map[s];
    return [s ? s.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase()) : "Unknown", "neutral"];
  }

  function badge(status, extraClass = "") {
    const [label, cls] = statusMeta(status);
    return `<span class="badge ${cls} ${extraClass}">${esc(label)}</span>`;
  }

  function emptyHTML(title, sub) {
    return `<div class="empty"><strong>${esc(title)}</strong>${sub ? esc(sub) : ""}</div>`;
  }

  // ---------- trace art (hero canvas + pipeline wires) ----------
  const reduceMotion = () => !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);

  function seededRandom(seed) {
    let a = seed >>> 0;
    return () => {
      a = (a + 0x6D2B79F5) | 0;
      let t = Math.imul(a ^ (a >>> 15), 1 | a);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }

  function polylineLength(pts) {
    let len = 0;
    for (let i = 1; i < pts.length; i++) len += Math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]);
    return len;
  }

  function pointAt(pts, d) {
    let acc = 0;
    for (let i = 1; i < pts.length; i++) {
      const seg = Math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]);
      if (d <= acc + seg || i === pts.length - 1) {
        const t = seg ? Math.max(0, Math.min(1, (d - acc) / seg)) : 0;
        return [pts[i - 1][0] + (pts[i][0] - pts[i - 1][0]) * t, pts[i - 1][1] + (pts[i][1] - pts[i - 1][1]) * t];
      }
      acc += seg;
    }
    return pts[pts.length - 1];
  }

  const heroTrace = { canvas: null, ctx: null, routes: [], pulses: [], W: 0, H: 0, dpr: 1, raf: 0, running: false, last: 0 };

  function buildHeroTrace() {
    const c = heroTrace.canvas;
    if (!c || !heroTrace.ctx) return;
    const rect = c.getBoundingClientRect();
    if (rect.width < 40 || rect.height < 40) return;
    heroTrace.W = Math.round(rect.width);
    heroTrace.H = Math.round(rect.height);
    heroTrace.dpr = Math.min(2, window.devicePixelRatio || 1);
    c.width = Math.round(heroTrace.W * heroTrace.dpr);
    c.height = Math.round(heroTrace.H * heroTrace.dpr);
    const ctx = heroTrace.ctx;
    ctx.setTransform(heroTrace.dpr, 0, 0, heroTrace.dpr, 0, 0);

    const W = heroTrace.W;
    const H = heroTrace.H;
    const G = 24;
    const rnd = seededRandom(20261215);
    const snap = (v) => Math.round(v / G) * G;
    const routes = [];
    const bands = Math.max(3, Math.min(6, Math.floor(H / 72)));
    for (let b = 0; b < bands; b++) {
      let x = -G;
      let y = Math.max(G, Math.min(H - G, snap((b + 0.5) * H / bands + (rnd() - 0.5) * 20)));
      const pts = [[x, y]];
      const color = (b === 1 || b === bands - 1) ? "teal" : "ink";
      const legs = 3 + Math.floor(rnd() * 2);
      for (let k = 0; k < legs; k++) {
        x += G * (2 + Math.floor(rnd() * 4));
        if (x > W - G * 2) break;
        pts.push([x, y]);
        const dir = rnd() < 0.5 ? -1 : 1;
        const ny = Math.max(G, Math.min(H - G, y + G * (1 + Math.floor(rnd() * 2)) * dir));
        const a = Math.abs(ny - y);
        if (a > 0) {
          x += a;
          pts.push([x, ny]);
          y = ny;
        }
      }
      pts.push([W + G, y]);
      const nodes = [];
      for (let i = 1; i < pts.length - 2; i++) {
        if (rnd() < 0.5) nodes.push(pts[i]);
      }
      routes.push({ pts, len: polylineLength(pts), color, nodes });
    }
    const pulses = [];
    routes.forEach((r, idx) => {
      const n = idx % 2 === 0 ? 2 : 1;
      for (let k = 0; k < n; k++) {
        pulses.push({
          route: idx,
          d: rnd() * r.len,
          speed: 24 + rnd() * 26,
          color: r.color === "teal" ? "#0e6f72" : "#e04e26",
          size: 2.1 + rnd() * 0.9,
        });
      }
    });
    heroTrace.routes = routes;
    heroTrace.pulses = pulses;
    drawHeroTrace(0);
  }

  function drawHeroTrace(dt) {
    const { ctx, routes, pulses, W, H } = heroTrace;
    if (!ctx || !W || !H) return;
    ctx.clearRect(0, 0, W, H);
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    routes.forEach((r) => {
      ctx.beginPath();
      ctx.moveTo(r.pts[0][0], r.pts[0][1]);
      for (let i = 1; i < r.pts.length; i++) ctx.lineTo(r.pts[i][0], r.pts[i][1]);
      ctx.lineWidth = 1;
      ctx.strokeStyle = r.color === "teal" ? "rgba(14,111,114,0.21)" : "rgba(23,27,23,0.09)";
      ctx.stroke();
      r.nodes.forEach((p) => {
        ctx.beginPath();
        ctx.arc(p[0], p[1], 2.6, 0, Math.PI * 2);
        ctx.fillStyle = "#fbf9f4";
        ctx.fill();
        ctx.lineWidth = 1;
        ctx.strokeStyle = "rgba(23,27,23,0.32)";
        ctx.stroke();
      });
    });
    const moving = !reduceMotion();
    pulses.forEach((p) => {
      const r = routes[p.route];
      if (!r) return;
      if (moving && dt) {
        p.d += p.speed * dt;
        if (p.d > r.len + 24) p.d = -16;
      }
      const d = Math.max(0, Math.min(r.len, p.d));
      const head = pointAt(r.pts, d);
      const tail = pointAt(r.pts, Math.max(0, d - 15));
      ctx.beginPath();
      ctx.moveTo(tail[0], tail[1]);
      ctx.lineTo(head[0], head[1]);
      ctx.lineWidth = 1.4;
      ctx.strokeStyle = p.color === "#0e6f72" ? "rgba(14,111,114,0.42)" : "rgba(224,78,38,0.5)";
      ctx.stroke();
      ctx.beginPath();
      ctx.arc(head[0], head[1], p.size, 0, Math.PI * 2);
      ctx.fillStyle = p.color;
      ctx.fill();
    });
  }

  function heroTraceTick(ts) {
    if (!heroTrace.running) return;
    const dt = Math.min(0.05, (ts - (heroTrace.last || ts)) / 1000);
    heroTrace.last = ts;
    drawHeroTrace(dt);
    heroTrace.raf = requestAnimationFrame(heroTraceTick);
  }

  function startHeroTrace() {
    const c = $("#heroTrace");
    if (!c || !c.getContext) return;
    heroTrace.canvas = c;
    heroTrace.ctx = c.getContext("2d");
    buildHeroTrace();
    if (reduceMotion() || heroTrace.running) return;
    heroTrace.running = true;
    heroTrace.last = 0;
    heroTrace.raf = requestAnimationFrame(heroTraceTick);
  }

  function stopHeroTrace() {
    heroTrace.running = false;
    if (heroTrace.raf) cancelAnimationFrame(heroTrace.raf);
    heroTrace.raf = 0;
  }

  function drawPipelineTrace() {
    const wrap = $("#pipelineSteps");
    const svg = $("#pipeWires");
    if (!wrap || !svg) return;
    svg.innerHTML = "";
    if (window.innerWidth <= 1040) return;
    const nodes = $$(".pipe-node", wrap);
    if (nodes.length < 2) return;
    const wr = wrap.getBoundingClientRect();
    if (wr.width < 60) return;
    const pts = nodes.map((n) => {
      const r = n.getBoundingClientRect();
      return [r.left - wr.left + r.width / 2, r.top - wr.top + r.height / 2];
    });
    const ns = "http://www.w3.org/2000/svg";
    svg.setAttribute("viewBox", `0 0 ${wr.width} ${wr.height}`);
    const linkPaths = [];
    for (let i = 0; i < pts.length - 1; i++) {
      const [x0, y0] = pts[i];
      const [x1, y1] = pts[i + 1];
      const dx = x1 - x0;
      const dy = y1 - y0;
      const a = Math.abs(dy);
      let d;
      if (a < 5 || dx < a * 1.35) {
        d = `M ${x0} ${y0} L ${x1} ${y1}`;
      } else {
        const b1 = x0 + (dx - a) * 0.5;
        d = `M ${x0} ${y0} H ${b1} L ${b1 + a} ${y1} H ${x1}`;
      }
      linkPaths.push(d);
      const path = document.createElementNS(ns, "path");
      path.setAttribute("d", d);
      path.setAttribute("class", "pipe-wire");
      svg.appendChild(path);
    }
    if (reduceMotion()) return;
    const fullPath = linkPaths.map((d, i) => (i === 0 ? d : d.replace(/^M/, "L"))).join(" ");
    const dot = document.createElementNS(ns, "circle");
    dot.setAttribute("r", "3");
    dot.setAttribute("class", "pipe-pulse");
    const mot = document.createElementNS(ns, "animateMotion");
    mot.setAttribute("dur", "7.5s");
    mot.setAttribute("repeatCount", "indefinite");
    mot.setAttribute("path", fullPath);
    mot.setAttribute("keyPoints", "0;1;1");
    mot.setAttribute("keyTimes", "0;0.86;1");
    mot.setAttribute("calcMode", "linear");
    dot.appendChild(mot);
    svg.appendChild(dot);
  }

  function safeUrl(url) {
    try {
      const u = new URL(url, window.location.origin);
      return (u.protocol === "http:" || u.protocol === "https:") ? u.href : "";
    } catch (_) { return ""; }
  }

  function link(url, text) {
    const href = safeUrl(url);
    const label = esc(text || url || "source");
    if (!href) return label;
    return `<a href="${esc(href)}" target="_blank" rel="noopener noreferrer">${label}</a>`;
  }

  // ---------- navigation ----------
  function showView(view, opts = {}) {
    if (!VIEW_META[view]) view = "overview";
    state.view = view;
    $$("#nav button").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
    $$(".view").forEach((sec) => sec.classList.toggle("active", sec.id === "view-" + view));
    const [title, sub] = VIEW_META[view];
    $("#pageTitle").textContent = title;
    $("#pageSub").textContent = sub;
    if (!opts.skipHash) {
      const hash = view === "run" && state.currentRunId ? `run/${state.currentRunId}` : view;
      history.replaceState(null, "", "#" + hash);
    }
    window.scrollTo({ top: 0, behavior: "instant" in window ? "instant" : "auto" });
    if (view === "ideas") loadIdeas();
    if (view === "signals") loadSignals();
    if (view === "predictions") loadPredictions();
    if (view === "runs") refreshRuns();
    if (view === "overview") {
      renderOverview();
      renderActiveBanner();
      requestAnimationFrame(() => { startHeroTrace(); drawPipelineTrace(); });
    } else {
      stopHeroTrace();
    }
  }

  // ---------- provider label ----------
  function renderProviderLabel() {
    const c = state.config;
    if (!c) return;
    let label = "Not configured";
    let model = "";
    if (c.provider === "cerys") {
      model = "cerys";
      label = "Cerys's brain · her model";
    } else if (c.provider === "api") {
      model = c.api.default_model || "";
      label = `API · ${model || "no model"}`;
    } else {
      model = c.ollama.default_model || "";
      label = `Ollama · ${model || "no model"}`;
    }
    $("#providerLabel").textContent = label;
    $("#providerDot").className = "dot " + (model ? "ok" : "warn");
    if (state.meta) $("#versionLabel").textContent = `v${state.meta.version} · local-first`;
  }

  // ---------- overview ----------
  function renderIndustries() {
    if (!state.meta) return;
    const list = state.meta.industries || [];
    $("#industryList").innerHTML = list.map((i) => `<option value="${esc(i)}"></option>`).join("");
    $("#industryChips").innerHTML = list.slice(0, 7)
      .map((i) => `<button type="button" class="chip" data-industry="${esc(i)}">${esc(i)}</button>`).join("");
    const input = $("#quickIndustry");
    if (!input.value) input.value = state.meta.default_industry || "";
    if (!$("#defaultIndustry").value) $("#defaultIndustry").value = state.meta.default_industry || "";
  }

  function renderPipelineSteps() {
    if (!state.meta) return;
    const steps = state.meta.stages || [];
    $("#pipelineSteps").innerHTML = `<svg class="pipe-wires" id="pipeWires" aria-hidden="true"></svg>` +
      steps.map((s, i) => `
      <div class="pipe-step">
        <span class="pipe-node" aria-hidden="true"></span>
        <div class="pipe-body">
          <b><i>${String(i + 1).padStart(2, "0")}</i>${esc(s.label)}</b>
          <span>${esc(STAGE_DESC[s.key] || "")}</span>
        </div>
      </div>`).join("");
    requestAnimationFrame(drawPipelineTrace);
  }

  function runRowHTML(run) {
    const sum = run.summary || {};
    const topCount = (sum.top_ideas || []).length;
    const topTitle = (sum.top_ideas && sum.top_ideas[0]) ? `<div class="run-meta">Top: ${esc(sum.top_ideas[0].title)}</div>` : "";
    const counts = run.status === "running"
      ? `Running · ${run.progress || 0}%`
      : `${sum.signals ?? 0} signals · ${sum.predictions ?? 0} predictions · ${topCount} top idea${topCount === 1 ? "" : "s"}`;
    const [label, cls] = statusMeta(run.status);
    return `<button class="run-row" type="button" data-open-run="${esc(run.id)}">
      <div>
        <div class="run-industry">${esc(run.industry)}</div>
        <div class="run-meta">${esc(fmtDateTime(run.started_at))} · ${esc(run.id)}</div>
        ${topTitle}
      </div>
      <span class="badge ${cls}">${esc(label)}</span>
      <span class="run-counts">${esc(counts)}</span>
      <span class="run-arrow" aria-hidden="true">→</span>
    </button>`;
  }

  function renderRecentRuns() {
    const container = $("#recentRuns");
    if (!container) return;
    if (!state.runs.length) {
      container.innerHTML = emptyHTML("No runs yet", "Pick an industry above and start the first run.");
      return;
    }
    container.innerHTML = `<div class="run-list">${state.runs.slice(0, 6).map(runRowHTML).join("")}</div>`;
  }

  const STAT_GLYPHS = [
    `<path d="M1 11h7l4-6h6l3 5h6"/><circle cx="27" cy="10" r="1.6"/>`,
    `<path d="M1 7h6l3 4h7l3-4h7"/><circle cx="27" cy="7" r="1.6"/>`,
    `<path d="M1 10h5l4-6h5l4 6h8"/><circle cx="27" cy="10" r="1.6"/>`,
    `<path d="M1 4h8l4 6h6l3-3h5"/><circle cx="27" cy="7" r="1.6"/>`,
  ];

  function renderStats() {
    const s = state.stats || {};
    const last = s.last_run;
    const cards = [
      ["Runs", s.runs ?? 0, last ? `Last: ${last.industry} (${statusMeta(last.status)[0]})` : "No runs yet"],
      ["Signals", s.signals ?? 0, "Leading & lagging evidence"],
      ["Predictions", s.predictions ?? 0, "Logged with check-back dates"],
      ["Ideas", s.ideas ?? 0, `${s.top_ideas ?? 0} top pick${(s.top_ideas ?? 0) === 1 ? "" : "s"} · ${s.feedback ?? 0} feedback`],
    ];
    $("#statGrid").innerHTML = cards.map(([label, value, sub], i) => `
      <div class="stat-card">
        <div class="stat-top">
          <span class="stat-label"><span class="stat-idx">0${i + 1}</span>${esc(label)}</span>
          <svg class="stat-glyph" viewBox="0 0 28 14" aria-hidden="true">${STAT_GLYPHS[i % STAT_GLYPHS.length]}</svg>
        </div>
        <div class="stat-value">${esc(fmtNum(value))}</div>
        <div class="stat-sub">${esc(sub)}</div>
      </div>`).join("");
  }

  function renderActiveBanner() {
    const box = $("#activeBanner");
    if (!box) return;
    const detail = state.activeRunDetail;
    if (!detail || detail.status !== "running") {
      box.innerHTML = "";
      return;
    }
    const live = detail.live || {};
    const progress = Number(live.progress ?? detail.progress ?? 0) || 0;
    const stage = live.stage || detail.stage || "starting";
    box.innerHTML = `<div class="live-banner">
      <div class="live-copy">
        <div class="live-title"><span class="dot ok pulse"></span><strong>Run in progress: ${esc(detail.industry)}</strong></div>
        <div class="live-meta mono">STAGE ${esc(stage)} · ${esc(progress)}%</div>
        <div class="progress"><i style="width:${progress}%"></i></div>
      </div>
      <div class="row gap-sm">
        <button class="btn ghost sm" type="button" data-stop-run="${esc(detail.id)}" title="End it now; the report keeps what it found">Stop</button>
        <button class="btn sm" type="button" data-open-run="${esc(detail.id)}">View live run →</button>
      </div>
    </div>`;
    if (live.search_request) box.querySelector(".live-meta").textContent = "WAITING FOR YOUR YES TO ITS SEARCHES";
  }

  // Before anything is searched: the exact words, to send, change or refuse. Kept out of the redraw while it is open, so typing isn't lost.
  function renderSearchAsk(detail) {
    const box = $("#searchAsk");
    if (!box) return;
    const ask = detail.status === "running" ? (detail.live || {}).search_request : null;
    if (box.dataset.id === String(ask ? ask.id : "")) return;
    box.dataset.id = ask ? String(ask.id) : "";
    box.innerHTML = !ask ? "" : `<div class="card"><div class="kicker mono">YOUR YES FIRST</div><h3>${esc(ask.why)}</h3>
      <p class="muted small">These words, and nothing else, would go to a search engine. Change them or untick them.</p>
      ${ask.searches.map((s) => `<div class="row gap-sm" style="margin:6px 0"><input type="checkbox" checked aria-label="Send this search">
        <input class="input" style="flex:1" maxlength="160" value="${esc(s.q)}">${(s.flags || []).length ? `<span class="badge warn">looks personal: ${esc(s.flags.join(", "))}</span>` : ""}</div>`).join("")}
      <div class="row gap-sm" style="margin-top:10px"><button class="btn sm primary" type="button" data-search="yes">Send these</button>
        <button class="btn ghost sm" type="button" data-search="no">None: go on without the web</button></div></div>`;
    box.onclick = async (e) => {
      const btn = e.target.closest("[data-search]");
      if (!btn) return;
      const queries = btn.dataset.search === "no" ? [] : [...box.querySelectorAll(".row")].filter((r) => r.querySelector("input:checked"))
        .map((r) => r.querySelector("input.input").value.trim()).filter(Boolean);
      try { await api("/api/runs/" + encodeURIComponent(detail.id) + "/search", { method: "POST", body: { id: ask.id, queries } }); box.innerHTML = ""; }
      catch (err) { toast(err.message, "error"); }
    };
  }

  function renderOverview() {
    renderStats();
    renderRecentRuns();
    renderPipelineSteps();
    renderIndustries();
  }

  async function refreshStats() {
    try {
      state.stats = await api("/api/stats");
      if (state.view === "overview") renderStats();
    } catch (_) {}
  }

  async function refreshRuns() {
    try {
      const data = await api("/api/runs");
      state.runs = data.runs || [];
      if (state.view === "runs") renderRunsList();
      if (state.view === "overview") renderRecentRuns();
    } catch (err) {
      if (state.view === "runs") $("#runsList").innerHTML = emptyHTML("Could not load runs", err.message);
    }
  }

  function renderRunsList() {
    const box = $("#runsList");
    if (!box) return;
    if (!state.runs.length) {
      box.innerHTML = emptyHTML("No runs yet", "Start a run from the Overview page.");
      return;
    }
    box.innerHTML = `<div class="run-list">${state.runs.map(runRowHTML).join("")}</div>`;
  }

  async function startRun(industry) {
    industry = String(industry || "").trim();
    if (!industry) { toast("Enter an industry name first.", "warn"); return; }
    const btn = $("#quickRunBtn");
    btn.disabled = true;
    btn.textContent = "Starting…";
    try {
      const res = await api("/api/runs", { method: "POST", body: { industry } });
      toast("Run started", "success");
      await openRun(res.run_id);
      setActiveRun(res.run_id);
    } catch (err) {
      toast("Could not start run: " + err.message, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "Start run";
    }
  }

  async function stopRun(runId, btn) {
    if (btn) { btn.disabled = true; btn.textContent = "Stopping…"; }
    try {
      await api("/api/runs/" + encodeURIComponent(runId) + "/stop", { method: "POST", body: {} });
      toast("Stopping: the report will keep what it found so far.", "warn");
    } catch (err) {
      toast("Could not stop: " + err.message, "error");
      if (btn) { btn.disabled = false; btn.textContent = "Stop"; }
    }
  }

  // ---------- live polling ----------
  function setActiveRun(runId) {
    state.activeRunId = runId;
    if (state.pollTimer) { clearInterval(state.pollTimer); state.pollTimer = null; }
    if (!runId) return;
    state.pollTimer = setInterval(pollActiveRun, 1300);
    pollActiveRun();
  }

  async function pollActiveRun() {
    const id = state.activeRunId;
    if (!id) return;
    let detail;
    try {
      detail = await api("/api/runs/" + encodeURIComponent(id));
    } catch (_) {
      return;
    }
    state.activeRunDetail = detail;
    if (state.view === "run" && state.currentRunId === detail.id) {
      state.runDetail = detail;
      renderRunDetail(detail);
    }
    renderSearchAsk(detail);
    if (state.view === "overview") renderActiveBanner();
    if (detail.status && detail.status !== "running") {
      if (state.pollTimer) { clearInterval(state.pollTimer); state.pollTimer = null; }
      state.activeRunId = null;
      await Promise.all([refreshRuns(), refreshStats()]);
      if (state.view === "run" && state.currentRunId === detail.id) {
        state.runDetail = detail;
        renderRunDetail(detail);
      }
      if (state.view === "overview") renderActiveBanner();
      const msg = detail.status === "completed" ? `Run completed: ${detail.industry}` :
        `Run finished with status: ${detail.status}`;
      toast(msg, detail.status === "completed" ? "success" : "warn");
    }
  }

  // ---------- run detail ----------
  async function openRun(runId) {
    state.currentRunId = runId;
    showView("run");
    history.replaceState(null, "", "#run/" + encodeURIComponent(runId));
    $("#runDetail").innerHTML = `<div class="card"><div class="empty">Loading run ${esc(runId)}…</div></div>`;
    try {
      const detail = await api("/api/runs/" + encodeURIComponent(runId));
      state.runDetail = detail;
      renderRunDetail(detail);
      if (detail.status === "running") setActiveRun(runId);
    } catch (err) {
      $("#runDetail").innerHTML = `<div class="card">${emptyHTML("Could not load run", err.message)}</div>`;
    }
  }

  function renderRunDetail(detail) {
    const live = detail.live || {};
    const running = detail.status === "running";
    const stageKey = running ? (live.stage || detail.stage || "starting")
      : (detail.stage === "done" || !detail.stage ? "done" : detail.stage);
    const stages = (state.meta && state.meta.stages) || [];
    let stageIdx = stages.findIndex((s) => s.key === stageKey);
    const allDone = detail.status === "completed" || stageKey === "done";
    if (allDone) stageIdx = stages.length;
    const progress = running ? (live.progress ?? detail.progress ?? 0)
      : (detail.progress ?? (detail.status === "completed" ? 100 : 0));
    const progressClamped = Math.max(0, Math.min(100, Number(progress) || 0));

    const stageHTML = stages.map((s, i) => {
      let cls = "";
      let mark = String(i + 1);
      if (allDone || i < stageIdx) { cls = "done"; mark = "✓"; }
      else if (i === stageIdx) {
        if (running) { cls = "active"; mark = "•"; }
        else { cls = "stopped"; mark = "!"; }
      }
      return `<div class="stage-pill ${cls}"><i>${mark}</i><span>${esc(s.label)}</span></div>`;
    }).join("");

    const log = (live.log && live.log.length ? live.log : detail.log) || [];
    const logHTML = log.length
      ? log.map((l) => `<div class="log-line ${esc(l.level || "info")}">
          <span class="lt">${esc(fmtClock(l.time))}</span>
          <span class="ls">${esc(l.stage || "")}</span>
          <span>${esc(l.message || "")}</span>
        </div>`).join("")
      : `<div class="log-line"><span class="lt">…</span><span>Waiting for the first model call…</span></div>`;

    const [statusLabel, statusCls] = statusMeta(detail.status);
    const sum = detail.summary || live.summary || {};
    const ideas = detail.ideas || [];
    const signalsCount = (detail.signals || []).length;
    const predCount = (detail.predictions || []).length;
    const ideasCount = ideas.length;
    const topCount = ideas.filter((i) => i.status === "top").length || (sum.top_ideas || []).length;
    const notes = detail.notes && detail.notes.length ? detail.notes : (live.notes || []);

    let tops = [];
    if (Array.isArray(sum.top_ideas) && sum.top_ideas.length) {
      tops = sum.top_ideas.slice().sort((a, b) => (a.rank || 999) - (b.rank || 999));
    } else if (ideas.length) {
      tops = ideas.filter((i) => i.status === "top").sort((a, b) => (a.rank || 999) - (b.rank || 999))
        .map((i) => ({ rank: i.rank, title: i.title, score: i.total_score, id: i.id }));
    }
    const topsHTML = tops.length ? `<div class="run-top-ideas">${tops.map((t) => `
      <div class="run-top-idea">
        <span class="rk">#${esc(t.rank ?? "?")}</span>
        <span class="ttl">${esc(t.title || "")}</span>
        <span class="sc">${typeof t.score === "number" ? Number(t.score).toFixed(1) + "/10" : ""}</span>
      </div>`).join("")}</div>` : "";

    const models = detail.models || {};
    const modelLine = Object.entries(models).map(([r, m]) =>
      `<span class="badge neutral">${esc(r)}: ${esc((m && m.provider) || "")}/${esc((m && m.model) || "")}</span>`).join(" ");

    const reportSection = (!running && detail.report_url) ? `
      <div class="card">
        <div class="card-head">
          <div>
            <div class="kicker mono">OUTPUT / REPORT</div>
            <h3>Report</h3>
          </div>
          <div class="row gap-sm wrap">
            <a class="btn sm primary" href="${esc(detail.report_url)}" target="_blank" rel="noopener">Open in new tab</a>
            ${detail.raw_url ? `<a class="btn ghost sm" href="${esc(detail.raw_url)}" target="_blank" rel="noopener">Raw JSON</a>` : ""}
          </div>
        </div>
        <iframe class="report-frame" src="${esc(detail.report_url)}?t=${Date.now()}" title="Run report"></iframe>
      </div>` : "";

    $("#runDetail").innerHTML = `
      <button class="btn ghost sm back-btn" type="button" data-goto="runs">← All runs</button>
      <div class="card">
        <div class="run-head">
          <div>
            <div class="kicker mono">RUN / ${esc(detail.id)}</div>
            <h2>${esc(detail.industry)}</h2>
            <div class="run-sub mono">started ${esc(fmtDateTime(detail.started_at))}${detail.finished_at ? " · finished " + esc(fmtDateTime(detail.finished_at)) : ""}</div>
            <div class="row wrap gap-sm" style="margin-top:8px">${modelLine}</div>
          </div>
          <div class="run-side">
            <span class="badge ${statusCls}">${esc(statusLabel)}</span>
            <span class="badge neutral">${esc(fmtNum(detail.calls || 0))} calls · ${esc(fmtNum(detail.tokens || 0))} tokens</span>
          </div>
        </div>
        <div class="stage-track">${stageHTML}</div>
        <div class="progress-label"><span>${running ? "Stage: " + esc(stageKey) : (allDone ? "Finished" : "Stopped at: " + esc(stageKey))}</span><span>${progressClamped}%</span></div>
        <div class="progress"><i style="width:${progressClamped}%"></i></div>
        <div class="log-wrap">
          <div class="log-head"><span class="dot ${running ? "ok pulse" : "ok"}"></span> LIVE FEED <span class="log-head-dim">/ model + pipeline stream</span></div>
          <div class="log-console" id="runLog">${logHTML}</div>
        </div>
      </div>
      ${detail.error ? `<div class="card error-card"><div class="kicker mono">ERROR</div><strong>Error:</strong> <span class="muted">${esc(detail.error)}</span></div>` : ""}
      <div class="card">
        <div class="card-head">
          <div>
            <div class="kicker mono">RUN OUTPUT</div>
            <h3>Snapshot</h3>
          </div>
        </div>
        <div class="mini-stats">
          <div class="mini-stat"><span class="mini-idx">01</span><b>${signalsCount}</b><span>Signals</span></div>
          <div class="mini-stat"><span class="mini-idx">02</span><b>${predCount}</b><span>Predictions</span></div>
          <div class="mini-stat"><span class="mini-idx">03</span><b>${ideasCount}</b><span>Ideas reviewed</span></div>
          <div class="mini-stat"><span class="mini-idx">04</span><b>${topCount}</b><span>Top picks</span></div>
        </div>
        ${notes.length ? `<div class="notes-box">${notes.map((n) => `<div class="note-line">• ${esc(n)}</div>`).join("")}</div>` : ""}
        ${topsHTML}
        ${!running && !detail.report_url && detail.status !== "failed" ? `<p class="muted small" style="margin-top:8px">No report was produced for this run.</p>` : ""}
      </div>
      ${reportSection}`;

    const logEl = $("#runLog");
    if (logEl) logEl.scrollTop = logEl.scrollHeight;
  }

  // ---------- ideas ----------
  async function loadIdeas() {
    try {
      const data = await api("/api/ideas");
      state.ideas = data.ideas || [];
      populateIdeasRunFilter();
      renderIdeas();
    } catch (err) {
      $("#ideasList").innerHTML = `<div class="card">${emptyHTML("Could not load ideas", err.message)}</div>`;
    }
  }

  function populateIdeasRunFilter() {
    const sel = $("#ideasRunFilter");
    const byRun = new Map();
    state.ideas.forEach((idea) => {
      if (!byRun.has(idea.run_id)) {
        byRun.set(idea.run_id, {
          label: `${idea.run_industry || "Unknown"} · ${fmtDate(idea.run_started_at)}`,
          count: 0,
        });
      }
      byRun.get(idea.run_id).count += 1;
    });
    const current = state.ideasFilter.run;
    sel.innerHTML = `<option value="all">All runs (${state.ideas.length})</option>` +
      Array.from(byRun.entries()).map(([id, info]) =>
        `<option value="${esc(id)}">${esc(info.label)} (${info.count})</option>`).join("");
    sel.value = byRun.has(current) ? current : "all";
    state.ideasFilter.run = sel.value;
  }

  function feedbackListHTML(feedback) {
    if (!feedback || !feedback.length) return `<div class="muted small">No feedback yet.</div>`;
    return feedback.map((f) => {
      const stars = f.rating ? `<span class="stars">${"★".repeat(f.rating)}${"☆".repeat(5 - f.rating)}</span>` : "";
      return `<div class="feedback-item">${stars}${esc(f.notes || "")} <span class="muted">· ${esc(fmtDate(f.created_at))}</span></div>`;
    }).join("");
  }

  function ideaCardHTML(idea) {
    const scores = idea.scores || {};
    const scoreKeys = Object.keys(SCORE_LABELS);
    const hasScores = scoreKeys.some((k) => scores[k] !== undefined && scores[k] !== null);
    const critic = idea.critic || {};
    const statusForBadge = idea.status === "top" ? "top" : (idea.verdict === "keep" ? "survivor" : (idea.verdict === "drop" ? "cut" : idea.status || "pending"));
    const evidence = idea.evidence || [];
    const persona = idea.persona ? `<span class="badge neutral">${esc(idea.persona)}</span>` : "";
    const scoreText = typeof idea.total_score === "number"
      ? `<span class="idea-score">${idea.total_score.toFixed(1)}<span class="den">/10</span></span>` : "";
    const rankPrefix = idea.rank ? `<span class="rk">#${esc(String(idea.rank))}</span>` : "";
    const fields = [
      ["Problem", idea.problem], ["Who has it", idea.who_has_it], ["Solution", idea.solution],
      ["Software angle", idea.software_angle], ["Why now", idea.why_now],
    ].filter(([, v]) => v).map(([label, v]) => `<div class="field-block"><b>${esc(label)}</b>${esc(v)}</div>`).join("");

    const scoreHTML = hasScores ? `<div class="scores">${scoreKeys.map((key) => {
      const val = Math.max(0, Math.min(10, Number(scores[key] || 0)));
      return `<div class="score-row"><span class="sl">${esc(SCORE_LABELS[key])}</span>
        <div class="bar"><i style="width:${val * 10}%"></i></div><b>${val.toFixed(1)}</b></div>`;
    }).join("")}</div>` : "";

    const evidenceHTML = evidence.length ? `<span class="evidence-label mono">EVIDENCE</span>
      <ul class="evidence-list">${evidence.map((ev) => `<li>${link(ev.url, ev.title || ev.url)}</li>`).join("")}</ul>` : "";

    const reasons = critic.failure_reasons || [];
    const competitors = critic.competitors || [];
    const criticHTML = `
      <div class="critic-box">
        <div class="critic-title"><span>Critic notes</span>
          ${badge(critic.verdict || "pending")}
          <span class="badge neutral">competition: ${esc(critic.competition_level || "unknown")}</span>
          ${critic.critic_failed ? `<span class="badge warn">check failed</span>` : ""}
        </div>
        ${reasons.length ? `<div class="clabel">Risks raised</div><ul>${reasons.map((r) => `<li>${esc(r)}</li>`).join("")}</ul>` : ""}
        <div class="clabel">Competitors found</div>
        ${competitors.length ? `<ul>${competitors.map((c) => `<li>${link(c.url, c.name || c.url)}${c.note ? ` — <span class="muted">${esc(c.note)}</span>` : ""}</li>`).join("")}</ul>`
          : `<div class="muted small" style="margin:4px 0 6px">None in the critic's search results.</div>`}
        ${critic.notes ? `<div class="small muted">${esc(critic.notes)}</div>` : ""}
      </div>`;

    const feedbackHTML = `
      <div class="feedback-box">
        <h4>Your feedback <span class="muted small normal">(stored locally, teaches memory later)</span></h4>
        <div class="feedback-list">${feedbackListHTML(idea.feedback)}</div>
        <form class="feedback-form" data-idea-id="${esc(idea.id)}">
          <input type="hidden" name="rating" value="">
          <span class="stars-pick">${[1, 2, 3, 4, 5].map((n) =>
            `<button type="button" class="star-btn" data-rating="${n}" aria-label="Rate ${n} of 5" title="${n}/5">★</button>`).join("")}</span>
          <input type="text" name="notes" placeholder="Why? (optional)" maxlength="1000">
          <button type="submit" class="btn sm primary">Save feedback</button>
        </form>
      </div>`;

    const cardClass = idea.status === "top" ? "is-top" : (idea.verdict === "keep" ? "is-survivor" : (idea.verdict === "drop" ? "is-cut" : ""));

    return `<details class="card idea-card ${cardClass}">
      <summary>
        <div class="idea-top">
          <span class="idea-title">${rankPrefix}${esc(idea.title || "Untitled")}</span>
          ${persona}${badge(statusForBadge)}
          ${scoreText}
        </div>
        <div class="idea-problem">${esc(idea.problem || "")}</div>
        <div class="idea-meta mono">
          <span>${esc(idea.run_industry || "")}</span>
          <span>· ${esc(fmtDate(idea.run_started_at))}</span>
          ${idea.who_has_it ? `<span>· ${esc(idea.who_has_it)}</span>` : ""}
          <span class="idea-toggle" aria-hidden="true"></span>
        </div>
      </summary>
      <div class="idea-body">
        <div class="field-grid">${fields}</div>
        ${scoreHTML}
        ${idea.rationale ? `<p class="rationale">Judge: ${esc(idea.rationale)}</p>` : ""}
        ${evidenceHTML}
        ${criticHTML}
        ${feedbackHTML}
      </div>
    </details>`;
  }

  function renderIdeas() {
    const box = $("#ideasList");
    const f = state.ideasFilter;
    const q = (f.q || "").trim().toLowerCase();
    const list = state.ideas.filter((idea) => {
      if (f.run !== "all" && idea.run_id !== f.run) return false;
      if (f.status === "top" && idea.status !== "top") return false;
      if (f.status === "keep" && idea.verdict !== "keep") return false;
      if (f.status === "drop" && idea.verdict !== "drop") return false;
      if (q) {
        const hay = [idea.title, idea.problem, idea.who_has_it, idea.solution, idea.software_angle, idea.run_industry]
          .join(" ").toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
    if (!list.length) {
      box.innerHTML = `<div class="card">${emptyHTML(
        state.ideas.length ? "No ideas match these filters" : "No ideas yet",
        state.ideas.length ? "Try clearing the search or filters." : "Start a run to generate ideas."
      )}</div>`;
      return;
    }
    box.innerHTML = list.map(ideaCardHTML).join("");
  }

  // ---------- signals ----------
  async function loadSignals() {
    try {
      const data = await api("/api/signals");
      state.signals = data.signals || [];
      renderSignals();
    } catch (err) {
      $("#signalsList").innerHTML = `<div class="card">${emptyHTML("Could not load signals", err.message)}</div>`;
    }
  }

  function renderSignals() {
    const box = $("#signalsList");
    const filter = state.signalsFilter;
    const list = state.signals.filter((s) => filter === "all" || s.kind === filter);
    if (!list.length) {
      box.innerHTML = `<div class="card">${emptyHTML("No signals yet", "Signals are extracted from fetched web sources during a run.")}</div>`;
      return;
    }
    box.innerHTML = list.map((s) => `
      <article class="card sig-card kind-${esc(s.kind || "leading")}">
        <div class="sig-head">
          ${badge(s.kind || "leading")}
          <span class="badge neutral">${esc(s.category || "other")}</span>
          <span class="sig-title">${esc(s.title || "")}</span>
        </div>
        <div class="sig-summary">${esc(s.summary || "")}</div>
        ${s.quote ? `<div class="quote">“${esc(s.quote)}”</div>` : ""}
        <div class="sig-foot mono">
          <span>${esc(s.id || s.signal_key || "")}</span>
          <span>· ${esc(s.date || "unknown")}</span>
          <span>· ${link(s.source_url, s.source_title || s.source_url || "source")}</span>
          <span>· ${esc(s.run_industry || "")} (${esc(fmtDate(s.run_started_at))})</span>
        </div>
      </article>`).join("");
  }

  // ---------- predictions ----------
  async function loadPredictions() {
    try {
      const data = await api("/api/predictions");
      state.predictions = data.predictions || [];
      renderPredictions();
    } catch (err) {
      $("#predictionsList").innerHTML = `<div class="card">${emptyHTML("Could not load predictions", err.message)}</div>`;
    }
  }

  function renderPredictions() {
    const box = $("#predictionsList");
    const list = state.predictions;
    if (!list.length) {
      box.innerHTML = `<div class="card">${emptyHTML("No predictions yet", "The forecaster logs predictions with check-back dates during a run.")}</div>`;
      return;
    }
    box.innerHTML = list.map((p) => {
      const pct = Math.round(Math.max(0, Math.min(1, Number(p.confidence || 0))) * 100);
      const evidence = p.evidence || [];
      return `<article class="card pred-card">
        <div class="row wrap gap-sm" style="margin-bottom:5px">
          <span class="badge accent">${esc(p.pred_key || p.id || "")}</span>
          ${badge(p.outcome || "pending")}
          <span class="muted small">${esc(p.run_industry || "")} · ${esc(fmtDate(p.run_started_at))}</span>
        </div>
        <h3 class="pred-title">${esc(p.what_breaks || "")}</h3>
        <div class="field-block"><b>Who it hits</b>${esc(p.who_it_hits || "")}</div>
        <div class="pred-meta mono">
          <span>HORIZON <b>${esc(p.horizon || "unknown")}</b></span>
          <span>CHECK BACK <b>${esc(p.check_back_date || "—")}</b></span>
          <span>CONFIDENCE <b>${pct}%</b></span>
        </div>
        <div class="bar"><i style="width:${pct}%"></i></div>
        ${p.reasoning ? `<p class="small muted" style="margin-top:10px">${esc(p.reasoning)}</p>` : ""}
        ${evidence.length ? `<div class="small muted">Evidence: ${evidence.map((ev) => link(ev.url, ev.title || ev.url)).join(", ")}</div>` : ""}
      </article>`;
    }).join("");
  }

  // ---------- settings ----------
  function updateSecretUI() {
    if (!state.config) return;
    const ss = state.config.secrets_status || {};
    $("#apiKeyStatus").textContent = ss.api_key_in_file ? "API key saved (hidden)."
      : ss.api_key_set ? "API key set via environment variable." : "No API key set.";
    $("#clearApiKeyBtn").disabled = !ss.api_key_in_file;
    $("#tavilyKeyStatus").textContent = ss.tavily_api_key_in_file ? "Tavily key saved (hidden)."
      : ss.tavily_api_key_set ? "Tavily key set via environment variable." : "No Tavily key set.";
    $("#clearTavilyKeyBtn").disabled = !ss.tavily_api_key_in_file;
  }

  function populateSettings() {
    const c = state.config;
    if (!c) return;
    $$('input[name="provider"]').forEach((r) => { r.checked = r.value === c.provider; });
    $("#cerysBaseUrl").value = (c.cerys && c.cerys.base_url) || "";
    $("#cerysKeyFile").value = (c.cerys && c.cerys.key_file) || "";
    $("#ollamaBaseUrl").value = c.ollama.base_url || "";
    $("#ollamaDefaultModel").value = c.ollama.default_model || "";
    $("#apiBaseUrl").value = c.api.base_url || "";
    $("#apiDefaultModel").value = c.api.default_model || "";
    $("#apiInCost").value = c.api.input_cost_per_mtok ?? 0;
    $("#apiOutCost").value = c.api.output_cost_per_mtok ?? 0;
    $("#apiKeyInput").value = "";
    $("#tavilyKeyInput").value = "";
    updateSecretUI();

    // search + run settings
    const searchSel = $("#searchProvider");
    const providers = (state.meta && state.meta.search_providers) || ["auto", "bing", "duckduckgo", "google_news", "tavily"];
    searchSel.innerHTML = providers.map((p) => `<option value="${esc(p)}">${esc(p)}</option>`).join("");
    searchSel.value = c.search.provider || "auto";
    $("#defaultIndustry").value = c.run.default_industry || "";
    $("#industriesInput").value = (c.run.industries || []).join("\n");
    $("#includeWildcard").checked = !!c.run.include_wildcard;

    const numbersGrid = $("#runNumbersGrid");
    numbersGrid.innerHTML = RUN_NUMBER_FIELDS.map(([id, label]) => `
      <label>${esc(label)}
        <input type="number" id="${id}" min="0" step="${id === "temperature" ? "0.05" : "1"}">
      </label>`).join("");
    const values = {
      ideasPerReport: c.run.ideas_per_report,
      predictionsCount: c.run.predictions,
      ideasPerInventor: c.run.ideas_per_inventor,
      maxIdeas: c.run.max_ideas,
      maxQueries: c.search.max_queries,
      resultsPerQuery: c.search.results_per_query,
      maxPages: c.search.max_pages,
      maxSignals: c.search.max_signals,
      maxCalls: c.run.max_llm_calls,
      maxTokens: c.run.max_tokens,
      temperature: c.run.temperature,
    };
    Object.entries(values).forEach(([id, val]) => { const el = $("#" + id); if (el) el.value = val; });

    const weightsGrid = $("#weightsGrid");
    const weights = c.run.scoring_weights || {};
    weightsGrid.innerHTML = Object.keys(SCORE_LABELS).map((key) => `
      <label>${esc(SCORE_LABELS[key])}
        <input type="number" class="weight-input" data-key="${esc(key)}" min="0" step="0.05" value="${esc(weights[key] ?? 0)}">
      </label>`).join("");
    updateWeightsSum();

    // role rows
    const roles = (state.meta && state.meta.roles) || ["scout", "forecaster", "inventor", "critic", "judge"];
    $("#roleGrid").innerHTML = roles.map((role) => {
      const rp = (c.role_providers && c.role_providers[role]) || "";
      const rm = (c.role_models && c.role_models[role]) || "";
      const opt = (val, label) => `<option value="${val}" ${rp === val ? "selected" : ""}>${label}</option>`;
      return `<div class="role-row" data-role="${esc(role)}">
        <div class="role-name">${esc(ROLE_LABELS[role] || role)}</div>
        <div class="role-inputs">
          <select title="Provider for ${esc(role)}">
            ${opt("", "Use default")}${opt("cerys", "Cerys")}${opt("ollama", "Ollama")}${opt("api", "API")}
          </select>
          <input type="text" value="${esc(rm)}" placeholder="Default" spellcheck="false">
        </div>
      </div>`;
    }).join("");
  }

  function updateWeightsSum() {
    const inputs = $$(".weight-input");
    const total = inputs.reduce((acc, inp) => acc + (Number(inp.value) || 0), 0);
    const el = $("#weightsSum");
    if (!el) return;
    el.textContent = total > 0
      ? `Sum: ${total.toFixed(2)} — scores are normalised by this total.`
      : "Sum is 0 — save will fall back to the default weights.";
    el.style.color = total > 0 ? "" : "var(--warn)";
  }

  function collectModelConfig() {
    const cfg = JSON.parse(JSON.stringify(state.config));
    delete cfg.secrets_status;
    const checked = $('input[name="provider"]:checked');
    cfg.provider = checked ? checked.value : "cerys";
    cfg.cerys = cfg.cerys || {};
    cfg.cerys.base_url = $("#cerysBaseUrl").value.trim() || "http://127.0.0.1:8190/v1";
    cfg.cerys.key_file = $("#cerysKeyFile").value.trim() || "~/.config/cerys/keys/thinktank.key";
    cfg.ollama = cfg.ollama || {};
    cfg.ollama.base_url = $("#ollamaBaseUrl").value.trim() || "http://localhost:11434";
    cfg.ollama.default_model = $("#ollamaDefaultModel").value.trim();
    cfg.api = cfg.api || {};
    cfg.api.base_url = $("#apiBaseUrl").value.trim() || "https://api.openai.com/v1";
    cfg.api.default_model = $("#apiDefaultModel").value.trim();
    cfg.api.input_cost_per_mtok = Number($("#apiInCost").value) || 0;
    cfg.api.output_cost_per_mtok = Number($("#apiOutCost").value) || 0;
    cfg.role_providers = {};
    cfg.role_models = {};
    $$(".role-row", $("#roleGrid")).forEach((row) => {
      const role = row.dataset.role;
      cfg.role_providers[role] = $("select", row).value;
      cfg.role_models[role] = $("input", row).value.trim();
    });
    return cfg;
  }

  async function saveModelSettings(silent = false) {
    try {
      const cfg = collectModelConfig();
      const res = await api("/api/config", { method: "PUT", body: { config: cfg } });
      state.config = res.config;
      const keyInput = $("#apiKeyInput");
      const key = keyInput.value.trim();
      if (key) {
        await api("/api/secrets", { method: "PUT", body: { api_key: key } });
        keyInput.value = "";
        const fresh = await api("/api/config");
        state.config = fresh.config;
      }
      updateSecretUI();
      renderProviderLabel();
      if (!silent) toast("Model settings saved", "success");
      return true;
    } catch (err) {
      toast("Save failed: " + err.message, "error");
      return false;
    }
  }

  async function refreshModelList(which, opts = {}) {
    const silent = !!opts.silent;
    const hint = which === "ollama" ? $("#ollamaModelsHint") : $("#apiModelsHint");
    hint.textContent = "Loading…";
    try {
      const res = await api("/api/models?provider=" + which);
      const models = res.models || [];
      if (res.error) {
        hint.textContent = res.error;
        if (!silent) toast("Could not list " + which + " models", "error");
        return;
      }
      hint.textContent = `${models.length} model${models.length === 1 ? "" : "s"} found`;
      const listEl = which === "ollama" ? $("#ollamaModelList") : $("#apiModelList");
      listEl.innerHTML = models.map((m) => `<option value="${esc(m)}"></option>`).join("");
      if (!silent) {
        if (models.length) toast(`Found ${models.length} ${which} model${models.length === 1 ? "" : "s"}`, "success");
        else toast("No models returned", "warn");
      }
    } catch (err) {
      hint.textContent = err.message;
      if (!silent) toast("Could not list models: " + err.message, "error");
    }
  }

  function readRunFormIntoConfig() {
    const cfg = JSON.parse(JSON.stringify(state.config));
    delete cfg.secrets_status;
    cfg.search = cfg.search || {};
    cfg.run = cfg.run || {};
    cfg.search.provider = $("#searchProvider").value;
    cfg.search.max_queries = parseInt($("#maxQueries").value, 10) || cfg.search.max_queries;
    cfg.search.results_per_query = parseInt($("#resultsPerQuery").value, 10) || cfg.search.results_per_query;
    cfg.search.max_pages = parseInt($("#maxPages").value, 10) || cfg.search.max_pages;
    cfg.search.max_signals = parseInt($("#maxSignals").value, 10) || cfg.search.max_signals;
    cfg.run.default_industry = $("#defaultIndustry").value.trim() || cfg.run.default_industry;
    cfg.run.industries = $("#industriesInput").value.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
    if (!cfg.run.industries.length) cfg.run.industries = [cfg.run.default_industry];
    cfg.run.ideas_per_report = parseInt($("#ideasPerReport").value, 10) || cfg.run.ideas_per_report;
    cfg.run.predictions = parseInt($("#predictionsCount").value, 10) || cfg.run.predictions;
    cfg.run.ideas_per_inventor = parseInt($("#ideasPerInventor").value, 10) || cfg.run.ideas_per_inventor;
    cfg.run.max_ideas = parseInt($("#maxIdeas").value, 10) || cfg.run.max_ideas;
    cfg.run.max_llm_calls = parseInt($("#maxCalls").value, 10) || cfg.run.max_llm_calls;
    cfg.run.max_tokens = parseInt($("#maxTokens").value, 10) || cfg.run.max_tokens;
    const temp = parseFloat($("#temperature").value);
    cfg.run.temperature = isNaN(temp) ? cfg.run.temperature : temp;
    cfg.run.include_wildcard = $("#includeWildcard").checked;
    cfg.run.scoring_weights = {};
    $$(".weight-input").forEach((inp) => {
      cfg.run.scoring_weights[inp.dataset.key] = Number(inp.value) || 0;
    });
    return cfg;
  }

  function bindSettings() {
    $("#modelForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      await saveModelSettings();
    });

    $("#refreshOllamaBtn").addEventListener("click", async () => {
      const ok = await saveModelSettings(true);
      if (ok) await refreshModelList("ollama");
    });
    $("#refreshApiModelsBtn").addEventListener("click", async () => {
      const ok = await saveModelSettings(true);
      if (ok) await refreshModelList("api");
    });

    $("#testModelBtn").addEventListener("click", async () => {
      const resultEl = $("#modelTestResult");
      resultEl.textContent = "Testing…";
      const saved = await saveModelSettings(true);
      if (!saved) { resultEl.textContent = "Fix the settings before testing."; return; }
      const provider = ($('input[name="provider"]:checked') || {}).value || "cerys";
      const model = provider === "ollama" ? $("#ollamaDefaultModel").value.trim() : $("#apiDefaultModel").value.trim();
      const baseUrl = provider === "ollama" ? $("#ollamaBaseUrl").value.trim() : $("#apiBaseUrl").value.trim();
      try {
        const res = await api("/api/models/test", { method: "POST", body: { provider, model, base_url: baseUrl } });
        if (res.ok) {
          resultEl.textContent = `✓ ${res.provider} / ${res.model} responded in ${res.latency_s}s`;
          toast("Model responded", "success");
        } else {
          resultEl.textContent = "✗ " + (res.error || "failed");
          toast("Model test failed", "error");
        }
      } catch (err) {
        resultEl.textContent = "✗ " + err.message;
        toast("Model test failed", "error");
      }
    });

    $("#clearApiKeyBtn").addEventListener("click", async () => {
      if (!confirm("Clear the saved API key?")) return;
      try {
        const res = await api("/api/secrets", { method: "PUT", body: { clear_api_key: true } });
        state.config.secrets_status = res.secrets_status;
        updateSecretUI();
        toast("API key cleared", "success");
      } catch (err) { toast("Could not clear key: " + err.message, "error"); }
    });

    $("#clearTavilyKeyBtn").addEventListener("click", async () => {
      if (!confirm("Clear the saved Tavily key?")) return;
      try {
        const res = await api("/api/secrets", { method: "PUT", body: { clear_tavily_api_key: true } });
        state.config.secrets_status = res.secrets_status;
        updateSecretUI();
        toast("Tavily key cleared", "success");
      } catch (err) { toast("Could not clear key: " + err.message, "error"); }
    });

    $("#runSettingsForm").addEventListener("input", (e) => {
      if (e.target.classList.contains("weight-input")) updateWeightsSum();
    });

    $("#runSettingsForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const cfg = readRunFormIntoConfig();
        const res = await api("/api/config", { method: "PUT", body: { config: cfg } });
        state.config = res.config;
        const tavily = $("#tavilyKeyInput").value.trim();
        if (tavily) {
          await api("/api/secrets", { method: "PUT", body: { tavily_api_key: tavily } });
          $("#tavilyKeyInput").value = "";
          const fresh = await api("/api/config");
          state.config = fresh.config;
        }
        state.meta = await api("/api/meta");
        populateSettings();
        renderIndustries();
        renderPipelineSteps();
        renderProviderLabel();
        toast("Run settings saved", "success");
      } catch (err) {
        toast("Save failed: " + err.message, "error");
      }
    });
  }

  // ---------- global events ----------
  function bindGlobal() {
    $("#nav").addEventListener("click", (e) => {
      const btn = e.target.closest("button[data-view]");
      if (btn) showView(btn.dataset.view);
    });
    document.addEventListener("click", (e) => {
      const stopBtn = e.target.closest("[data-stop-run]");
      if (stopBtn) { stopRun(stopBtn.dataset.stopRun, stopBtn); return; }
      const openBtn = e.target.closest("[data-open-run]");
      if (openBtn) { openRun(openBtn.dataset.openRun); return; }
      const gotoBtn = e.target.closest("[data-goto]");
      if (gotoBtn) { showView(gotoBtn.dataset.goto); return; }
      const chip = e.target.closest(".chip[data-industry]");
      if (chip) {
        const input = $("#quickIndustry");
        input.value = chip.dataset.industry;
        input.focus();
      }
    });

    $("#newRunBtn").addEventListener("click", () => {
      showView("overview");
      setTimeout(() => { const inp = $("#quickIndustry"); if (inp) { inp.focus(); inp.select(); } }, 50);
    });

    $("#quickRunForm").addEventListener("submit", (e) => {
      e.preventDefault();
      startRun($("#quickIndustry").value);
    });

    $("#refreshRunsBtn").addEventListener("click", async () => {
      await Promise.all([refreshRuns(), refreshStats()]);
      toast("Runs refreshed", "info");
    });
    $("#refreshSignalsBtn").addEventListener("click", () => loadSignals());
    $("#refreshPredictionsBtn").addEventListener("click", () => loadPredictions());

    let resizeTimer = null;
    window.addEventListener("resize", () => {
      if (resizeTimer) clearTimeout(resizeTimer);
      resizeTimer = setTimeout(() => {
        if (state.view !== "overview") return;
        drawPipelineTrace();
        if (heroTrace.canvas) buildHeroTrace();
      }, 120);
    });

    // ideas filters + feedback
    let searchTimer = null;
    $("#ideasSearch").addEventListener("input", (e) => {
      if (searchTimer) clearTimeout(searchTimer);
      searchTimer = setTimeout(() => { state.ideasFilter.q = e.target.value; renderIdeas(); }, 140);
    });
    $("#ideasRunFilter").addEventListener("change", (e) => {
      state.ideasFilter.run = e.target.value;
      renderIdeas();
    });
    $("#ideasStatusFilter").addEventListener("change", (e) => {
      state.ideasFilter.status = e.target.value;
      renderIdeas();
    });
    $("#signalsKindFilter").addEventListener("change", (e) => {
      state.signalsFilter = e.target.value;
      renderSignals();
    });

    $("#ideasList").addEventListener("click", (e) => {
      const star = e.target.closest(".star-btn");
      if (!star) return;
      e.preventDefault();
      const form = star.closest(".feedback-form");
      if (!form) return;
      form.querySelector('input[name="rating"]').value = star.dataset.rating;
      form.querySelectorAll(".star-btn").forEach((b) => b.classList.toggle("active", b === star));
    });

    $("#ideasList").addEventListener("submit", async (e) => {
      const form = e.target.closest(".feedback-form");
      if (!form) return;
      e.preventDefault();
      const ideaId = form.dataset.ideaId;
      const rating = form.querySelector('input[name="rating"]').value;
      const notes = form.querySelector('input[name="notes"]').value.trim();
      if (!rating && !notes) { toast("Pick a star rating or add a note first.", "warn"); return; }
      try {
        const res = await api(`/api/ideas/${encodeURIComponent(ideaId)}/feedback`, {
          method: "POST",
          body: { rating: rating ? Number(rating) : null, notes },
        });
        const idea = state.ideas.find((i) => String(i.id) === String(ideaId));
        if (idea) idea.feedback = res.all_feedback || [];
        const box = form.closest(".feedback-box");
        if (box) box.querySelector(".feedback-list").innerHTML = feedbackListHTML(res.all_feedback || []);
        form.querySelector('input[name="rating"]').value = "";
        form.querySelectorAll(".star-btn").forEach((b) => b.classList.remove("active"));
        form.querySelector('input[name="notes"]').value = "";
        toast("Feedback saved", "success");
        refreshStats();
      } catch (err) {
        toast("Feedback failed: " + err.message, "error");
      }
    });
  }

  // ---------- init ----------
  async function init() {
    bindGlobal();
    bindSettings();
    try {
      const [meta, cfgRes, runsRes, stats] = await Promise.all([
        api("/api/meta"),
        api("/api/config"),
        api("/api/runs"),
        api("/api/stats"),
      ]);
      state.meta = meta;
      state.config = cfgRes.config;
      state.runs = runsRes.runs || [];
      state.stats = stats;
      populateSettings();
      renderProviderLabel();
      renderOverview();
      renderRunsList();
    } catch (err) {
      toast("Failed to load dashboard: " + err.message, "error");
      return;
    }

    // Pre-fetch model lists in the background (non-blocking, no toast).
    refreshModelList("ollama", { silent: true }).catch(() => {});

    const hash = location.hash.replace(/^#/, "");
    if (hash.startsWith("run/")) {
      const id = decodeURIComponent(hash.slice(4));
      if (id) { openRun(id); return; }
    }
    if (hash && VIEW_META[hash] && hash !== "run") {
      showView(hash, true);
    } else {
      showView("overview", true);
    }

    const activeId = state.meta && state.meta.active_run_id;
    if (activeId) {
      state.activeRunId = activeId;
      // Poll in the background so the overview shows a live banner.
      setActiveRun(activeId);
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();
