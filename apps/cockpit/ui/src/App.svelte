<script>
  import { onMount, untrack } from "svelte";
  import TopBar from "./components/TopBar.svelte";
  import Rail from "./components/Rail.svelte";
  import HomeView from "./components/HomeView.svelte";
  import BrainView from "./components/BrainView.svelte";
  import ThinkTankView from "./components/ThinkTankView.svelte";
  import ModelView from "./components/ModelView.svelte";
  import AgentsView from "./components/AgentsView.svelte";
  import PlannerView from "./components/PlannerView.svelte";
  import SettingsView from "./components/SettingsView.svelte";
  import CerysView from "./components/CerysView.svelte";
  import EditorPane from "./components/EditorPane.svelte";
  import ContextRail from "./components/ContextRail.svelte";
  import Login from "./components/Login.svelte";
  import UnlockData from "./components/UnlockData.svelte";
  import CommandPalette from "./components/CommandPalette.svelte";
  import Toast from "./components/Toast.svelte";
  import ContextMenu from "./components/ContextMenu.svelte";
  import BtwPanel from "./components/BtwPanel.svelte";
  import { codeButtons } from "./lib/markdown.js";
  import { setGlobalMenu, setAskCerys, setNotifier, setDeleter, copyText } from "./lib/contextmenu.js";
  import { createTransport, isTauri } from "./lib/transport.js";
  import { stripMarkup } from "./lib/format.js";
  import { withConsent } from "./lib/models.js";
  import { todayKey } from "./lib/planner.js";
  import { ADDONS } from "./lib/addons.js";

  let transport = null;

  let authed = $state(false);
  let username = $state("");
  let loginError = $state("");
  let loggingIn = $state(false);
  let dataLocked = $state(false);       // the state key exists and this login did not open it

  let view = $state("home");
  const storedTheme = typeof localStorage !== "undefined"
    ? localStorage.getItem("app.theme")
    : null;
  let theme = $state(storedTheme || "moonsilk");
  let paletteOpen = $state(false);
  let toast = $state("");
  let fullscreen = $state(false);
  let toastTimer = null;
  let cerysJump = $state(null);
  let composerFocus = $state(0);
  let composerDraft = $state(null);     // { text, nonce }: text handed to the Repl composer (never sent by itself)
  let sessionStarted = $state(Date.now());
  let homeTimer = null;
  let pendingView = null;               // where to return after a lock / timeout re-login
  let lastActivityAt = Date.now();
  let lastHeartbeatAt = 0;
  let heartbeatTimer = null;
  let heartbeatBusy = false;

  // Cerys
  let timeline = $state([]);
  let snapshot = $state({});
  let mode = $state("chat");
  let busy = $state(false);
  let approvals = $state([]);
  let prompts = $state([]);
  let queued = $state([]);
  let btw = $state({ active: false, question: "", text: "", notices: [] });
  const btwVisible = $derived(Boolean(btw.active || btw.question || btw.text || (btw.notices?.length)));
  let assistantId = null;
  let activeActivityId = null;
  let counter = 0;
  let turnStartedAt = $state(0);
  let turnBaseCompletion = $state(0);
  // Strata's own count for the running turn (gateway "usage" events), when the
  // local engine is serving it; null falls back to the session's totals.
  let liveTurn = $state(null);
  let turnMode = "chat";
  let turnModel = "";

  // The Brain: her live activity and voice mode (brain_control.py). The view draws; this keeps the voice state so the
  // top bar can say "mic live" on every tab.
  let brainVoice = $state({ on: false, state: "off", muted: false, error: "" });
  let brainSink = null;

  // The Think Tank: the owner's ~/cerys/think-tank, wrapped in place (thinktank_control.py). Its runs use Cerys's brain.
  let ttOverview = $state(null);
  let ttSection = $state("ask");
  let ttLive = $state(null);
  let ttRun = $state(null);
  let ttRunId = $state("");
  let ttRuns = $state(null);
  let ttIdeas = $state(null);
  let ttSignals = $state(null);
  let ttPredictions = $state(null);
  let ttSettings = $state(null);
  let ttLoading = $state(false);
  let ttError = $state("");
  let ttCouncilSink = null;          // the Think Tank's Council page, while it's open (thinktank_council events)
  let ttCouncilFocus = $state("");   // a council to open when the Council page mounts (from an idea card)

  // Model: read-only Strata telemetry dashboard (model_control.py).
  let modelSnapshot = $state(null);
  let modelSection = $state("overview");
  let modelLoading = $state(false);
  let modelError = $state("");
  let modelFrozen = $state(false);
  let modelGeneration = 0;
  let modelInFlight = false;
  let modelRefreshQueued = false;

  // Modules (shared/surfaces.py)
  let surfaces = $state([]);

  // The Planner: calendar and notes in local files (shared/planner.py). Its view loads its own content.
  let plannerInfo = $state(null);
  let plannerSection = $state("calendar");
  let plannerFocus = $state(null);   // { section, day | tag | create }: where the rail or the palette points it
  let plannerTick = $state(0);       // goes up when Cerys used a Planner tool, so the open pane reads its files again
  let lastTool = "";
  let plannerFlush = null;           // writes the open note's last keystrokes

  // Settings (settings_control.py). `settingsInfo` is the gateway's last answer; nothing is guessed here.
  let settingsInfo = $state(null);
  let settingsError = $state("");
  let settingsSection = $state("general");
  let settingsBack = "home";         // where the gear returns to
  let openedOnce = false;            // the start tab and fullscreen apply when Cerys Desktop opens, not after each unlock
  // Cerys's three model slots (slots_control.py): Settings and the Model tab show the same answer.
  let slotsInfo = $state(null);
  // Her models' tests, library and speed (care_control.py), for the Model tab.
  let careInfo = $state(null);
  let slotsBusy = false;
  const appVersion = $derived(settingsInfo?.about?.version || "");
  const moduleMap = $derived(Object.fromEntries(
    surfaces.map((surface) => [surface.id, surface]),
  ));
  const statusWorkdir = $derived.by(() => {
    const value = String(snapshot?.workdir || "");
    return value.length > 34 ? `…${value.slice(-33)}` : value;
  });
  const statusCtx = $derived(Number(snapshot?.context?.percent || 0));

  // Editor: native GUI with an integrated shell terminal.
  let editorSeen = $state(false);
  let ptySink = null;

  let privacy = $state(null);

  // What this copy of Cerys Desktop has besides its own tabs (lib/addons.js). Each keeps its own state; this is the window's side.
  const addons = ADDONS.map((kind) => Object.assign(kind.create({
    request: (command) => transport.request(command),
    toast: (message) => showToast(message),
    show: (tab) => { view = tab; },               // only the tab; setView also loads what is in it
    setView: (tab) => setView(tab),
    view: () => view,
    authed: () => authed,
    surface: (id) => moduleMap[id],
    nextId: () => nextId(),
  }), { tab: kind.tab, label: kind.label }));
  const addon = $derived(addons.find((one) => one.tab === view) || null);
  const stir = (how = {}) => { for (const one of addons) one.stirred?.(how); };

  $effect(() => {
    document.documentElement.dataset.theme = theme;
    try { localStorage.setItem("app.theme", theme); } catch (error) { /* private mode */ }
  });

  $effect(() => {
    if (!authed || view !== "home") return;
    const load = () => { for (const one of addons) one.home?.(); loadPrivacy(); };
    untrack(load);
    homeTimer = setInterval(() => {
      if (!document.hidden) {
        load();
      }
    }, 30_000);
    return () => {
      clearInterval(homeTimer);
      homeTimer = null;
    };
  });

  $effect(() => {
    const poll = authed && addon?.poll;
    if (!poll) return;
    untrack(poll.run);
    const timer = setInterval(() => {
      if (!document.hidden) poll.run();
    }, poll.every);
    return () => clearInterval(timer);
  });

  $effect(() => {
    if (!authed || view !== "model") return;
    modelGeneration += 1;
    const generation = modelGeneration;
    refreshModel(generation);
    const timer = setInterval(() => {
      if (document.hidden || modelFrozen) return;
      refreshModel(generation);
    }, 1000);
    return () => {
      clearInterval(timer);
      if (modelGeneration === generation) modelGeneration += 1;
      modelLoading = false;
    };
  });

  // Home asks once, for the first start: without a model it offers one.
  $effect(() => { if (authed && view === "home" && untrack(() => !slotsInfo)) loadSlots(); });

  // A switch made on the phone or in a terminal shows here too, while one of the two places is open.
  $effect(() => {
    if (!authed || !(view === "model" || (view === "settings" && settingsSection === "models"))) return;
    loadSlots();
    const timer = setInterval(() => { if (!document.hidden) loadSlots(); }, 5_000);
    return () => clearInterval(timer);
  });

  // Keys answer Cerys only when the request they answer can be read. Its card is drawn on the Repl tab; anywhere else
  // Enter or Y would approve something unseen.
  function approvalOnScreen() {
    if (!approvals.length || paletteOpen) return false;
    const card = document.querySelector("[data-approval]");
    if (card?.dataset.approval !== String(approvals[0].id)) return false;
    const box = card.getBoundingClientRect();
    return box.width > 0 && box.bottom > 0 && box.top < window.innerHeight;
  }

  // Auto-lock (Settings). The gateway's own idle clock starts again with every request, and an open Home, Model or other
  // tab asks for something every few seconds, so only this window knows whether the owner is still here.
  function idleTooLong() {
    if (!authed || !settingsInfo) return false;
    if (busy && !approvals.length && !prompts.length) lastActivityAt = Date.now();   // waiting on a human is idle
    return Date.now() - lastActivityAt >= settingsInfo.prefs.autolock_min * 60_000;
  }

  function markActivity() {
    if (idleTooLong()) { lock({ auto: true }); return; }         // the first touch after a sleep must not count as being here
    lastActivityAt = Date.now();
    // Refresh on the first interaction after a quiet minute, so typing/clicking near the idle edge still counts.
    if (authed && Date.now() - lastHeartbeatAt > 60_000) heartbeatTick();
  }

  // The entry gate has an idle lifetime. Typing/reading in the cockpit is activity, so while the window is
  // visible and the owner recently interacted (or a turn is running) we refresh the gate with a tiny heartbeat. A
  // truly idle window still lets the session expire.
  async function heartbeatTick(force = false) {
    if (!authed || !transport || heartbeatBusy) return;
    if (idleTooLong()) { lock({ auto: true }); return; }
    if (typeof document !== "undefined" && document.visibilityState === "hidden") return;
    const recent = Date.now() - lastActivityAt < 5 * 60 * 1000;
    if (!force && !busy && !recent) return;
    heartbeatBusy = true;
    lastHeartbeatAt = Date.now();
    try {
      const result = await transport.request({ type: "heartbeat" });
      if (result && result.unlocked === false) handleLocked();
      else if (result) {
        if ("local" in result && (snapshot.local !== result.local || (result.model && snapshot.model !== result.model))) {
          snapshot = { ...snapshot, local: result.local, model: result.model || snapshot.model };   // switched somewhere else
        }
        if (result.busy === false && busy && !approvals.length && !prompts.length && !queued.length) {
          settleTurn();
        }
      }
    } catch (error) {
      /* 401 already fires the locked event in the transport */
    } finally {
      heartbeatBusy = false;
    }
  }

  onMount(() => codeButtons(copyText));

  onMount(() => {
    const onActivity = () => markActivity();
    const onVisible = () => {
      if (document.visibilityState === "visible") {
        markActivity();
        heartbeatTick(true);
      }
    };
    const onKey = (event) => {
      markActivity();
      const target = event.target;
      const typing = target instanceof HTMLElement &&
        (["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName) ||
         target.isContentEditable);
      const onButton = target instanceof HTMLElement && target.tagName === "BUTTON";
      const plain = !event.ctrlKey && !event.metaKey && !event.altKey && !event.repeat;
      const canAnswer = !typing && authed && plain && approvalOnScreen();
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        paletteOpen = !paletteOpen;
      } else if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "l") {
        event.preventDefault();
        lock();
      } else if ((event.metaKey || event.ctrlKey) && event.key === "," && authed) {
        event.preventDefault();
        toggleSettings();
      } else if (event.key === "F11" && isTauri()) {
        event.preventDefault();
        toggleFullscreen();
      } else if (event.key === "F1" && authed) {
        event.preventDefault();
        send("/help").catch(() => {});
      } else if (event.key === "Tab" && event.shiftKey && authed && view === "cerys") {
        event.preventDefault();
        nextMode();
      } else if (view === "brain" && authed && !typing && !onButton && !paletteOpen && event.key === " ") {
        event.preventDefault();
        brainVoiceAction(brainVoice.on ? "tap" : "start");
      } else if (view === "brain" && authed && !typing && brainVoice.on && !approvals.length
                 && ["m", "M"].includes(event.key)) {
        event.preventDefault();
        brainVoiceAction(brainVoice.muted ? "unmute" : "mute");
      } else if (canAnswer && (["y", "Y"].includes(event.key)
                 || (event.key === "Enter" && !target.closest?.("button, a, summary, [role^='menuitem'], [tabindex]")))) {
        event.preventDefault();
        resolveApproval(approvals[0].id, true);
      } else if (canAnswer && ["n", "N"].includes(event.key)) {
        event.preventDefault();
        resolveApproval(approvals[0].id, false);
      } else if (btwVisible && !paletteOpen && !approvals.length && !prompts.length
                 && event.key === "Escape") {
        event.preventDefault();
        closeBtw();
      } else if (btwVisible && !typing && !onButton && !paletteOpen
                 && !event.metaKey && !event.ctrlKey && !event.altKey
                 && event.key.toLowerCase() === "c") {
        event.preventDefault();
        copyBtw();
      } else if (event.key === "Escape") {
        if (paletteOpen) paletteOpen = false;
        else if (canAnswer) {
          resolveApproval(approvals[0].id, false);
        } else if (!typing && authed && view === "brain" && brainVoice.on) {
          brainVoiceAction("stop");
        }
      }
    };
    const onFullscreen = () => {
      fullscreen = !!document.fullscreenElement;
    };
    const onFocus = () => {
      markActivity();
      heartbeatTick(true);
      if (authed && view === "home") stir();
    };
    window.addEventListener("keydown", onKey);
    window.addEventListener("pointerdown", onActivity, { passive: true });
    window.addEventListener("wheel", onActivity, { passive: true });
    window.addEventListener("touchstart", onActivity, { passive: true });
    window.addEventListener("focus", onFocus);
    document.addEventListener("visibilitychange", onVisible);
    document.addEventListener("fullscreenchange", onFullscreen);
    heartbeatTimer = setInterval(() => heartbeatTick(), 30_000);
    boot();
    syncFullscreen();
    return () => {
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("pointerdown", onActivity);
      window.removeEventListener("wheel", onActivity);
      window.removeEventListener("touchstart", onActivity);
      window.removeEventListener("focus", onFocus);
      document.removeEventListener("visibilitychange", onVisible);
      document.removeEventListener("fullscreenchange", onFullscreen);
      clearInterval(heartbeatTimer);
      clearInterval(homeTimer);
      for (const one of addons) one.locked?.();
      transport?.close();
    };
  });

  async function boot() {
    transport = createTransport();
    try {
      const status = await transport.status();
      if (status.unlocked) {
        authed = true;
        username = status.username || "owner";
        view = "home";
        lastActivityAt = Date.now();
        sessionStarted = Date.now();
        await connect();
      }
    } catch (error) {
      loginError = error?.message || "gateway unavailable";
    }
  }

  async function login(password) {
    loggingIn = true;
    loginError = "";
    try {
      const result = await transport.login(password);
      authed = true;
      username = result.username || "owner";
      const back = pendingView;
      view = back || "home";
      pendingView = null;
      sessionStarted = Date.now();
      lastActivityAt = Date.now();
      loggingIn = false;                 // the form is done; a lock while the rest loads must find it usable
      await connect();
      if (back && authed && view === back) setView(back);      // its data was cleared; a run may have gone on meanwhile
    } catch (error) {
      loginError = error?.message || "login failed";
      throw error;
    } finally {
      loggingIn = false;
    }
  }

  async function connect() {
    transport.connect(handleEvent);
    await loadSettings();
    if (!authed) return;
    if (!openedOnce && settingsInfo) {
      openedOnce = true;
      if (view === "home" && settingsInfo.prefs.start_tab !== "home") setView(settingsInfo.prefs.start_tab);
      if (settingsInfo.prefs.fullscreen && isTauri() && !fullscreen) toggleFullscreen();
    }
    await loadStateStatus();
    if (!authed) return;
    try {
      const snap = await transport.request({ type: "snapshot" });
      if (authed && snap) applySnapshot(snap);
    } catch (error) { /* the stream will send one */ }
    if (!authed) return;
    await loadSurfaces();
    if (!authed) return;
    for (const one of addons) {
      await one.started?.();
      if (!authed) return;
    }
    await loadBrainVoice();
  }

  // ---- Settings ----
  async function loadSettings() {
    try {
      const info = await transport.request({ type: "settings_get" });
      if (!authed) return;
      if (info.prefs.theme) theme = info.prefs.theme;
      else info.prefs.theme = theme;               // never saved here: the theme this window remembers stays
      settingsInfo = info;
      settingsError = "";
      if (plannerInfo && !plannerInfo.error) plannerInfo = { ...plannerInfo, reminders: info.reminders };
    } catch (error) {
      settingsError = error?.message || "The settings can't be read";
    }
  }

  async function loadSlots() {
    if (slotsBusy) return;
    slotsBusy = true;
    try {
      const info = await transport.request({ type: "slots_get" });
      if (authed) slotsInfo = info;
    } catch (error) {
      if (authed) slotsInfo = { available: false, error: error?.message || "Her models can't be read", slots: [], models: [], job: {} };
    } finally {
      slotsBusy = false;
    }
  }

  async function useModel(name) {
    try { await transport.request({ type: "slots_use", name }); }
    catch (error) { showToast(error?.message || "That didn't work"); }
    await loadSlots();
  }

  async function answerLight(request) {
    try { await transport.request(request); }
    catch (error) { showToast(error?.message || "That didn't work"); }
    await loadSlots();
  }

  let careAsked = 0;
  async function loadCare() {
    const asked = ++careAsked;
    try {
      const info = await transport.request({ type: "care_get" });
      if (authed && asked === careAsked) careInfo = info;
    } catch (error) {
      if (authed && asked === careAsked) careInfo = { available: false, error: error?.message || "Her models can't be read", job: {} };
    }
  }

  async function activateSlot(slot) {
    try {
      await withConsent((command) => transport.request(command), { type: "slots_activate", slot });
      await loadSlots();
    } catch (error) {
      showToast(error?.message || "She didn't switch");
      await loadSlots();
    }
  }

  let prefsSaved = Promise.resolve();    // one after the other: the first of two quick changes must not be the one that stays
  let themeChoice = 0;
  async function savePrefs(change) {
    const choice = change.theme ? ++themeChoice : themeChoice;
    const saved = prefsSaved.then(() => transport.request({ type: "settings_set", ...change }));
    prefsSaved = saved.catch(() => {});
    const answer = await saved;
    const latest = choice === themeChoice;
    if (settingsInfo) settingsInfo = { ...settingsInfo, prefs: { ...answer.prefs, theme: (latest && answer.prefs.theme) || theme } };
    if (change.theme && latest) theme = answer.prefs.theme;
  }

  function setSettingsSection(section) {
    settingsSection = section;
    if (view !== "settings") setView("settings");
  }

  function toggleSettings() {
    setView(view === "settings" ? settingsBack : "settings");
  }

  // Settings links into the tab that owns a setting.
  function openFromSettings(tab, section) {
    if (tab === "thinktank") setThinkTankSection(section);
    else if (tab === "model") setModelSection(section);
    else addons.find((one) => one.tab === tab)?.openSection?.(section);
  }

  async function loadStateStatus() {
    try {
      dataLocked = (await transport.request({ type: "state_status" }))?.state === "locked";
    } catch (error) { /* each view says so when it can't read its data */ }
  }

  async function unlockData(password) {
    const result = await transport.request({ type: "state_unlock", password });
    dataLocked = result?.state === "locked";
    if (dataLocked) return;
    plannerTick += 1;
    loadPlanner();
    for (const one of addons) one.home?.();
    loadPrivacy();
  }

  async function loadBrainVoice() {
    try {
      const st = await transport.request({ type: "brain_state" });
      if (st?.voice) brainVoice = { on: !!st.voice.on, state: st.voice.state || "off",
                                    muted: !!st.voice.muted, error: st.voice.error || "" };
    } catch (error) { /* the Brain says so when it opens */ }
  }

  function setBrainSink(sink) {
    brainSink = typeof sink === "function" ? sink : null;
  }

  function brainCommand(payload) {
    return transport.request(payload);
  }

  async function brainVoiceAction(action) {
    try {
      await transport.request({ type: "brain_voice", action });
    } catch (error) {
      showToast(error?.message || "Voice mode is unavailable");
    }
  }

  // ---- Planner ----
  async function loadPlanner() {
    try {
      const info = await transport.request({ type: "planner_overview", today: todayKey() });
      if (authed) plannerInfo = info;
      if (authed && info?.locked) dataLocked = true;    // `cerys-desktop state lock` was used while the cockpit was open
    } catch (error) {
      if (authed) plannerInfo = { error: error?.message || "The Planner is unavailable" };
    }
  }

  async function setPlannerReminders(change) {
    try {
      const result = await transport.request({ type: "planner_reminders", ...change });
      plannerInfo = { ...plannerInfo, reminders: result.reminders };
    } catch (error) {
      showToast(error?.message || "Couldn't change the reminders");
    }
  }

  function setPlannerSection(section, target = null) {
    plannerSection = section;
    plannerFocus = target && { section, ...target };
    if (view !== "planner") setView("planner");
  }

  // ---- Model (read-only Strata telemetry) ----
  async function refreshModel(generation = modelGeneration, force = false) {
    if (!transport || !authed || modelInFlight) return;
    const myGeneration = generation;
    modelInFlight = true;
    if (force) modelLoading = true;
    try {
      const snap = await transport.request({ type: "model_snapshot" });
      if (myGeneration !== modelGeneration || !authed) return;
      if (!modelFrozen || force) {
        modelSnapshot = snap || null;
        modelError = snap?.connection?.error || "";
      }
    } catch (err) {
      if (myGeneration !== modelGeneration || !authed) return;
      if (!modelFrozen || force) {
        modelError = err?.message || "Could not read Strata telemetry";
      }
    } finally {
      modelInFlight = false;
      if (myGeneration === modelGeneration) modelLoading = false;
      else if (authed && view === "model") modelRefreshQueued = true;
      if (modelRefreshQueued) {
        modelRefreshQueued = false;
        if (authed && view === "model") refreshModel(modelGeneration, true);
      }
    }
  }

  async function refreshModelNow() {
    if (!transport || !authed) return;
    if (modelInFlight) {
      modelRefreshQueued = true;
      return;
    }
    await refreshModel(modelGeneration, true);
  }

  async function reconnectModel() {
    modelFrozen = false;
    modelError = "";
    if (!transport || !authed) return;
    if (modelInFlight) {
      modelRefreshQueued = true;
      return;
    }
    await refreshModel(modelGeneration, true);
  }

  function toggleModelFreeze() {
    modelFrozen = !modelFrozen;
    if (!modelFrozen && authed && view === "model") {
      if (modelInFlight) modelRefreshQueued = true;
      else refreshModel(modelGeneration, true);
    }
  }

  function refreshModelAfterChange() {
    if (!authed || view !== "model") return;
    if (modelInFlight) modelRefreshQueued = true;
    else refreshModel(modelGeneration, true);
  }

  async function setModelKey(which, value) {
    const result = await transport.request({ type: "model_key_set", which, value });
    refreshModelAfterChange();
    return result;
  }

  async function clearModelKey(which) {
    const result = await transport.request({ type: "model_key_clear", which });
    refreshModelAfterChange();
    return result;
  }

  function setModelSection(section) {
    view = "model";
    modelSection = section || "overview";
    if (authed && !modelSnapshot && !modelInFlight) refreshModel(modelGeneration);
  }

  // ---- Think Tank ----
  async function loadThinkTank() {
    ttLoading = true;
    ttError = "";
    try {
      const data = await transport.request({ type: "thinktank_overview" });
      ttOverview = data;
      if (data?.live) ttLive = data.live;
    } catch (error) {
      ttError = error?.message || "Couldn't read the think-tank";
    } finally {
      ttLoading = false;
    }
  }

  async function loadThinkTankSection(section = ttSection) {
    if (ttOverview?.available === false) return;
    try {
      if (section === "runs") {
        ttRuns = (await transport.request({ type: "thinktank_runs" }))?.runs || [];
      } else if (section === "ideas") {
        if (!ttRuns) ttRuns = (await transport.request({ type: "thinktank_runs" }))?.runs || [];
        ttIdeas = (await transport.request({ type: "thinktank_ideas" }))?.ideas || [];
      } else if (section === "signals") {
        ttSignals = (await transport.request({ type: "thinktank_signals" }))?.signals || [];
      } else if (section === "predictions") {
        ttPredictions = (await transport.request({ type: "thinktank_predictions" }))?.predictions || [];
      } else if (section === "council") {
        ttIdeas = (await transport.request({ type: "thinktank_ideas" }))?.ideas || [];
      } else if (section === "settings") {
        ttSettings = await transport.request({ type: "thinktank_settings" });
      }
    } catch (error) {
      ttError = error?.message || "Couldn't read the think-tank";
    }
  }

  function setThinkTankSection(section) {
    view = "thinktank";
    ttSection = section;
    ttError = "";
    if (section !== "runs") { ttRunId = ""; ttRun = null; }
    if (section !== "council") ttCouncilFocus = "";
    if (!ttOverview) loadThinkTank();
    loadThinkTankSection(section);
  }

  function openThinkTankCouncil(id = "") {
    ttCouncilFocus = id || "";
    setThinkTankSection("council");
  }

  function consumeThinkTankCouncilFocus() {
    ttCouncilFocus = "";
  }

  async function openThinkTankRun(id) {
    if (!id) return;
    view = "thinktank";
    ttSection = "runs";
    ttRunId = id;
    ttError = "";
    try {
      ttRun = (await transport.request({ type: "thinktank_run", id }))?.run || null;
    } catch (error) {
      ttRun = null;
      ttError = error?.message || "Couldn't open that run";
    }
  }

  function closeThinkTankRun() {
    ttRunId = "";
    ttRun = null;
    loadThinkTankSection("runs");
  }

  function refreshThinkTank() {
    loadThinkTank();
    if (ttSection === "runs" && ttRunId) openThinkTankRun(ttRunId);
    else loadThinkTankSection(ttSection);
  }

  async function startThinkTank(industry, ideas) {
    const res = await transport.request({ type: "thinktank_start", industry, ideas });
    if (res?.live) ttLive = res.live;
    showToast(`Think Tank: researching ${industry}`);
  }

  async function askThinkTank(question) {
    const res = await transport.request({ type: "thinktank_ask", ...question });
    if (res?.live) ttLive = res.live;
  }

  async function answerThinkTankSearch(id, queries) {
    const res = await transport.request({ type: "thinktank_search", id, queries });
    if (res?.live) ttLive = res.live;
  }

  async function stopThinkTank() {
    try {
      const res = await transport.request({ type: "thinktank_stop" });
      if (res?.live) ttLive = res.live;
    } catch (error) {
      showToast(error?.message || "Couldn't stop the run");
    }
  }

  function thinkTankFeedback(id, rating, notes) {
    return transport.request({ type: "thinktank_feedback", id, rating, notes });
  }

  async function saveThinkTankSettings(config) {
    const res = await transport.request({ type: "thinktank_settings_set", config });
    ttSettings = { ...(ttSettings || {}), config: res.config };
    loadThinkTank();
    return res;
  }

  function setThinkTankKey(name, value) {
    return transport.request({ type: "thinktank_key_set", name, value });
  }

  function testThinkTank(provider) {
    return transport.request({ type: "thinktank_test", provider });
  }

  // The Council page sends its own thinktank_council_* commands and gets its events through a sink.
  function thinkTankCouncil(type, data = {}) {
    if (!/^thinktank_council(_[a-z_]+)?$/.test(String(type))) return Promise.reject(new Error("not a council command"));
    return transport.request({ ...data, type });
  }

  function setCouncilSink(fn) {
    ttCouncilSink = typeof fn === "function" ? fn : null;
  }

  function onCouncilEvent(event) {
    ttCouncilSink?.(event);
    if (event.event === "done" && !(view === "thinktank" && ttSection === "council")) {
      showToast(event.verdict?.label ? `Council: ${event.verdict.label}` : `The council ended (${event.status})`);
    }
    if (["launch", "gavel", "resumed", "done", "exit"].includes(event.event)) loadThinkTank();
    if (event.event === "exit" && view === "thinktank") {
      if (ttSection === "ideas" || ttSection === "council") loadThinkTankSection(ttSection);
      else if (ttSection === "runs" && ttRunId) openThinkTankRun(ttRunId);
    }
  }

  function onThinkTankEvent(event) {
    const live = { ...(ttLive || { log: [], stages: ttOverview?.stages || [] }) };
    switch (event.kind) {
      case "launch":
        Object.assign(live, { running: true, stopping: false, industry: event.industry, stage: "", progress: 0,
                              status: "running", error: "", log: [], summary: null, run_id: null, search_request: null,
                              kind: event.ask ? "ask" : "industry", stages: event.stages || ttOverview?.stages || [] });
        break;
      case "created":
      case "start":
        if (event.run_id) live.run_id = event.run_id;
        if (event.industry) live.industry = event.industry;
        break;
      case "stage":
        live.stage = event.stage;
        break;
      case "search_request":
        live.search_request = event.request;
        if (view !== "thinktank") showToast("The think tank wants to search the web: it needs your yes");
        break;
      case "search_closed":
        live.search_request = null;
        break;
      case "progress":
        live.progress = Math.max(live.progress || 0, event.progress || 0);
        break;
      case "log":
        live.log = [...(live.log || []), event.entry].slice(-200);
        break;
      case "done":
        Object.assign(live, { status: event.status, progress: 100, summary: event.summary || null });
        break;
      case "error":
      case "busy":
        live.error = event.message || "";
        break;
      case "stopping":
        live.stopping = true;
        break;
      case "exit":
        Object.assign(live, { running: false, stopping: false, status: event.status || live.status,
                              error: event.error || live.error || "", search_request: null });
        loadThinkTank();
        if (live.kind === "ask" && view === "thinktank" && ttSection === "ask" && event.run_id && event.status === "completed") openThinkTankRun(event.run_id);
        if (ttSection === "runs" && event.run_id && ttRunId === event.run_id) openThinkTankRun(event.run_id);
        else if (ttSection !== "overview" && ttSection !== "settings") loadThinkTankSection(ttSection);
        showToast(event.status === "completed" ? `Think Tank: ${live.industry} is ready`
          : `Think Tank: ${live.industry} ended (${event.status})`);
        break;
      default:
        return;
    }
    ttLive = live;
    if (ttRun && ttRunId && live.run_id === ttRunId && live.running) ttRun = { ...ttRun, live };
  }

  async function loadSurfaces() {
    try {
      const data = await transport.request({ type: "surfaces" });
      surfaces = data?.surfaces || [];
    } catch (error) {
      surfaces = [];
    }
  }

  function editorInfo() {
    return transport.request({ type: "editor_info" });
  }

  function editorTree(path) {
    return transport.request({ type: "editor_tree", path });
  }

  function editorRead(path) {
    return transport.request({ type: "editor_read", path });
  }

  function editorWrite(path, text, base = null) {
    return transport.request({ type: "editor_write", path, text, base });
  }

  function editorMkdir(path) {
    return transport.request({ type: "editor_mkdir", path });
  }

  function editorRename(path, to) {
    return transport.request({ type: "editor_rename", path, to });
  }

  function editorDelete(path, recursive = false) {
    return transport.request({ type: "editor_delete", path, recursive });
  }

  function editorFiles() {
    return transport.request({ type: "editor_files" });
  }

  function editorSearch(query, limit = 200) {
    return transport.request({ type: "editor_search", query, limit });
  }

  function editorRoots() {
    return transport.request({ type: "editor_roots" });
  }

  function editorRootSet(path) {
    return transport.request({ type: "editor_root_set", path });
  }

  function setPtySink(sink) {
    ptySink = typeof sink === "function" ? sink : null;
  }

  async function ptyOpen(surface, cols, rows) {
    return transport.request({ type: "pty_open", surface, cols, rows });
  }

  async function ptyInput(id, data) {
    return transport.request({ type: "pty_input", id, data });
  }

  async function ptyResize(id, cols, rows) {
    return transport.request({ type: "pty_resize", id, cols, rows });
  }

  async function ptyClose(id) {
    return transport.request({ type: "pty_close", id });
  }

  function nextId() {
    counter += 1;
    return `item-${counter}`;
  }

  function nowTime() {
    return new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  }

  function pushNotice(text, tone = "") {
    if (!text) return;
    timeline.push({ id: nextId(), type: tone === "error" ? "error" : "notice", text });
    trimTimeline();
  }

  function trimTimeline() {
    if (timeline.length > 500) timeline = timeline.slice(-500);
  }

  function applySnapshot(snap) {
    snapshot = snap?.model_title ? { ...snap, model: snap.model_title } : snap || {};
    if (snapshot.mode) mode = snapshot.mode;
    const nextBusy = !!snapshot.busy;
    if (!nextBusy && busy) settleTurn({ clearBusy: false });
    busy = nextBusy;
    if (Array.isArray(snapshot.approvals)) approvals = snapshot.approvals;
    if (Array.isArray(snapshot.prompts)) prompts = snapshot.prompts;
    if (Array.isArray(snapshot.queued)) queued = snapshot.queued;
    if (snapshot.btw) applyBtw(snapshot.btw);
  }

  function settleTurn({ clearBusy = true, markToolsFailed = false } = {}) {
    if (assistantId) {
      const index = timeline.findIndex((item) => item.id === assistantId);
      if (index >= 0) timeline[index] = { ...timeline[index], streaming: false };
    }
    const activityIndex = currentActivity();
    assistantId = null;
    activeActivityId = null;
    if (activityIndex >= 0) {
      const activity = timeline[activityIndex];
      const tools = activity.tools.map((tool) => (tool.status === "running"
        ? { ...tool, status: markToolsFailed ? "failed" : "done", output: tool.output || (markToolsFailed ? "stopped" : "") }
        : tool));
      timeline[activityIndex] = { ...activity, tools, running: false };
    }
    if (turnStartedAt) {
      const seconds = Math.max(0.1, (Date.now() - turnStartedAt) / 1000);
      const tokens = liveTurn?.source === "strata"
        ? Number(liveTurn.tokens || 0)
        : Math.max(0, completionTokens(snapshot) - turnBaseCompletion);
      timeline.push({
        id: nextId(), type: "turn_meta", mode: turnMode || mode,
        model: turnModel || snapshot?.model || "", seconds, tokens,
      });
      turnStartedAt = 0;
    }
    if (clearBusy) busy = queued.length > 0;
  }

  function completionTokens(snap) {
    return Number(snap?.stats?.completion_tokens ?? snap?.stats?.tokens ?? 0);
  }

  function cleanBtwNotice(value) {
    if (value && typeof value === "object") {
      return {
        text: stripMarkup(value.text || value.markup || ""),
        error: !!value.error || value.tone === "error",
      };
    }
    return { text: stripMarkup(value || ""), error: false };
  }

  function applyBtw(raw) {
    btw = {
      active: !!raw?.active,
      question: String(raw?.question || ""),
      text: String(raw?.text || ""),
      notices: Array.isArray(raw?.notices) ? raw.notices.map(cleanBtwNotice) : [],
    };
  }

  function clearBtwLocal() {
    btw = { active: false, question: "", text: "", notices: [] };
  }

  async function closeBtw() {
    clearBtwLocal();
    try { await transport.request({ type: "btw_clear" }); } catch (error) { /* already closed locally */ }
  }

  async function copyBtw() {
    const answer = String(btw?.text || "").trim();
    if (!answer) return false;
    return copyText(answer, "Side answer copied");
  }

  async function queuePromote(id) {
    try {
      await transport.request({ type: "queue_promote", id });
    } catch (error) {
      pushNotice(error?.message || "Could not promote the queued message", "error");
    }
  }

  async function queueSendNow(id) {
    try {
      await transport.request({ type: "queue_send_now", id });
    } catch (error) {
      pushNotice(error?.message || "Could not send the queued message now", "error");
    }
  }

  // Compact per-turn activity groups in the Repl tab (like opencode): while she works the transcript shows a
  // small line of counts (edits · reads · commands · tools); clicking it expands every call, its output and
  // any diff with Revert. Assistant text between tool batches stays as short streaming summaries.
  const EDIT_TOOLS = new Set(["write_file", "edit_file", "apply_patch", "save_file"]);
  const READ_TOOLS = new Set(["read_file"]);
  const COMMAND_TOOLS = new Set(["run_shell", "run_python", "run_file"]);

  function toolKind(name) {
    if (EDIT_TOOLS.has(name)) return "edits";
    if (READ_TOOLS.has(name)) return "reads";
    if (COMMAND_TOOLS.has(name)) return "commands";
    return "tools";
  }

  function normalizePath(value) {
    return String(value || "").replace(/^\.\//, "");
  }

  function toolArg(args) {
    for (const key of ["command", "path", "query", "url", "pattern", "task", "code"]) {
      if (typeof args?.[key] === "string" && args[key]) return args[key];
    }
    return "";
  }

  function closeAssistantSegment() {
    if (!assistantId) return;
    const index = timeline.findIndex((item) => item.id === assistantId);
    if (index >= 0) {
      const item = timeline[index];
      if (!item.text) timeline = timeline.filter((entry) => entry.id !== assistantId);
      else timeline[index] = { ...item, streaming: false };
    }
    assistantId = null;
  }

  function currentActivity(runningOnly = false) {
    if (activeActivityId) {
      const index = timeline.findIndex((item) => item.id === activeActivityId);
      if (index >= 0) return index;
    }
    for (let index = timeline.length - 1; index >= 0; index -= 1) {
      const item = timeline[index];
      if (item.type !== "activity") continue;
      if (!runningOnly || item.running) return index;
    }
    return -1;
  }

  function addActivityTool(kind, tool, latest) {
    closeAssistantSegment();
    let index = activeActivityId
      ? timeline.findIndex((item) => item.id === activeActivityId)
      : -1;
    if (index < 0) {
      const id = nextId();
      timeline.push({
        id, type: "activity", tools: [], counts: { edits: 0, reads: 0, commands: 0, tools: 0 },
        running: true, latest,
      });
      index = timeline.length - 1;
      activeActivityId = id;
    }
    const activity = timeline[index];
    const counts = { ...activity.counts, [kind]: (activity.counts[kind] || 0) + 1 };
    timeline[index] = {
      ...activity,
      counts,
      running: true,
      latest,
      tools: [...activity.tools, tool],
    };
  }

  function attachDiff(event) {
    const path = event.path || "";
    const index = currentActivity();
    if (index < 0) {
      // A diff without a preceding tool event still needs to stay visible/revertible.
      const id = nextId();
      timeline.push({
        id, type: "activity", running: false, counts: { edits: 1, reads: 0, commands: 0, tools: 0 },
        latest: { name: "edit_file", arg: path },
        tools: [{
          id: nextId(), name: "edit_file", kind: "edits", arg: path, path,
          status: "done", output: "", diff: event.text || "", turn: event.turn || 0,
        }],
      });
      activeActivityId = id;
      return;
    }
    const activity = timeline[index];
    let toolIndex = -1;
    for (let i = activity.tools.length - 1; i >= 0; i -= 1) {
      const tool = activity.tools[i];
      if (!tool.diff && (EDIT_TOOLS.has(tool.name) || tool.path)) {
        if (!path || !tool.path || normalizePath(tool.path) === normalizePath(path)) {
          toolIndex = i;
          break;
        }
      }
    }
    if (toolIndex < 0) {
      for (let i = activity.tools.length - 1; i >= 0; i -= 1) {
        if (!activity.tools[i].diff && EDIT_TOOLS.has(activity.tools[i].name)) {
          toolIndex = i;
          break;
        }
      }
    }
    if (toolIndex >= 0) {
      const tools = activity.tools.map((tool, i) => i === toolIndex
        ? { ...tool, diff: event.text || "", path: path || tool.path, turn: event.turn || 0 }
        : tool);
      timeline[index] = { ...activity, tools };
    } else {
      const tools = [...activity.tools, {
        id: nextId(), name: "edit_file", kind: "edits", arg: path, path,
        status: "done", output: "", diff: event.text || "", turn: event.turn || 0,
      }];
      timeline[index] = { ...activity, tools };
    }
  }

  function finishTool(result) {
    const index = currentActivity();
    if (index < 0) return;
    const activity = timeline[index];
    let toolIndex = -1;
    for (let i = activity.tools.length - 1; i >= 0; i -= 1) {
      if (activity.tools[i].status === "running") {
        toolIndex = i;
        break;
      }
    }
    if (toolIndex < 0) return;
    const tools = activity.tools.map((tool, i) => i === toolIndex
      ? {
          ...tool,
          status: result.failed ? "failed" : "done",
          output: String(result.text || "(no output)"),
        }
      : tool);
    timeline[index] = {
      ...activity,
      tools,
      running: tools.some((tool) => tool.status === "running"),
    };
  }

  function clearLastDiff(path) {
    const matches = (entry) => !path || normalizePath(entry) === normalizePath(path);
    for (let index = timeline.length - 1; index >= 0; index -= 1) {
      const item = timeline[index];
      if (item.type !== "activity") continue;
      const tools = [...item.tools];
      for (let i = tools.length - 1; i >= 0; i -= 1) {
        if (tools[i].diff && matches(tools[i].path)) {
          tools[i] = { ...tools[i], diff: "", reverted: true };
          timeline[index] = { ...item, tools };
          return;
        }
      }
    }
    timeline = timeline.filter((item) =>
      !(item.type === "diff" && matches(item.path)));
  }

  function clearAllDiffs() {
    timeline = timeline
      .map((item) => {
        if (item.type === "activity") {
          const tools = item.tools.map((tool) =>
            tool.diff ? { ...tool, diff: "", reverted: true } : tool);
          return { ...item, tools };
        }
        return item;
      })
      .filter((item) => item.type !== "diff");
  }

  function handleEvent(event) {
    switch (event.type) {
      case "hello":
        if (event.username) username = event.username;
        break;
      case "snapshot":
        applySnapshot(event);
        if (Array.isArray(event.approvals)) approvals = event.approvals;
        if (Array.isArray(event.prompts)) prompts = event.prompts;
        if (Array.isArray(event.queued)) queued = event.queued;
        if (event.btw) applyBtw(event.btw);
        break;
      case "usage":
        snapshot = {
          ...snapshot,
          stats: { ...(snapshot?.stats || {}), ...(event.stats || {}) },
          context: { ...(snapshot?.context || {}), ...(event.context || {}) },
        };
        if (event.turn) liveTurn = event.turn;
        break;
      case "queued":
        if (event.id) {
          queued = [...queued.filter((item) => item.id !== event.id), {
            id: event.id, text: event.text || "", position: event.position || queued.length + 1,
            priority: !!event.priority,
          }];
        }
        break;
      case "dequeued":
        queued = queued.filter((item) => item.id !== event.id);
        break;
      case "queue_reordered":
        if (Array.isArray(event.queued)) queued = event.queued;
        break;
      case "btw_start":
        btw = { active: true, question: event.question || "", text: "", notices: [] };
        break;
      case "btw_delta":
        btw = { ...btw, active: true, text: `${btw.text || ""}${event.text || ""}` };
        break;
      case "btw_notice":
        btw = { ...btw, notices: [...(btw.notices || []), cleanBtwNotice(event)] };
        break;
      case "btw_end":
        btw = {
          ...btw,
          active: false,
          text: event.text || btw.text || "",
        };
        break;
      case "btw_clear":
        clearBtwLocal();
        break;
      case "user": {
        const text = event.text || "";
        if (queued.length) {
          const index = queued.findIndex((item) => item.text === text);
          if (index >= 0) queued = [...queued.slice(0, index), ...queued.slice(index + 1)];
        }
        timeline.push({ id: nextId(), type: "message", role: "user", text, time: nowTime() });
        assistantId = null;
        activeActivityId = null;
        busy = true;
        break;
      }
      case "turn_start":
        assistantId = nextId();
        activeActivityId = null;
        turnStartedAt = Date.now();
        turnBaseCompletion = completionTokens(snapshot);
        liveTurn = null;
        turnMode = mode;
        turnModel = snapshot?.model || "";
        timeline.push({ id: assistantId, type: "message", role: "assistant", text: "", streaming: true, time: nowTime() });
        busy = true;
        break;
      case "assistant_delta": {
        if (!assistantId) {
          assistantId = nextId();
          timeline.push({ id: assistantId, type: "message", role: "assistant", text: "", streaming: true, time: nowTime() });
        }
        activeActivityId = null;
        const index = timeline.findIndex((item) => item.id === assistantId);
        if (index >= 0) {
          timeline[index] = { ...timeline[index], text: `${timeline[index].text}${event.text || ""}` };
        }
        break;
      }
      case "thinking":
        pushNotice(stripMarkup(event.markup || event.text || ""));
        break;
      case "notice":
        pushNotice(stripMarkup(event.markup || event.text || ""));
        break;
      case "tool_call": {
        const args = event.args || {};
        const name = event.name || "tool";
        lastTool = name;
        const arg = toolArg(args);
        const kind = toolKind(name);
        const path = typeof args.path === "string" ? args.path
          : (Array.isArray(args.paths) && typeof args.paths[0] === "string" ? args.paths[0] : "");
        const tool = {
          id: nextId(), name, kind, arg: String(arg).slice(0, 160), path,
          status: "running", output: "", diff: "",
        };
        addActivityTool(kind, tool, { name, arg: String(arg).slice(0, 160) });
        break;
      }
      case "tool_result":
        finishTool(event);
        stir();
        if (view === "planner" && /^planner_|^schedule_task$/.test(lastTool)) {
          loadPlanner();
          plannerTick += 1;
        }
        break;
      case "reverted":
        if (event.path) clearLastDiff(event.path);
        else clearAllDiffs();
        break;
      case "attachment":
        if (event.id && event.name) {
          activeActivityId = null;
          timeline.push({ id: nextId(), type: "attachment", file: { id: event.id, name: event.name, kind: event.kind, size: event.size, path: event.path } });
          trimTimeline();
        }
        break;
      case "picture":                         // something she looked at; the picture itself is asked for by its id
        if (event.id) {
          activeActivityId = null;
          const shot = { id: event.id, name: event.name || "What she saw", width: event.width, height: event.height };
          const last = timeline[timeline.length - 1], before = timeline[timeline.length - 2];
          if (last?.type === "pictures") timeline[timeline.length - 1] = { ...last, shots: [...last.shots, shot] };
          else if (last?.type === "activity" && before?.type === "pictures") timeline[timeline.length - 2] = { ...before, shots: [...before.shots, shot] };
          else timeline.push({ id: nextId(), type: "pictures", shots: [shot] });
          trimTimeline();
        }
        break;
      case "clipboard":                       // she was asked to: /copy
        copyText(event.text || "", "Copied");
        break;
      case "diff":
        attachDiff(event);
        break;
      case "error":
        pushNotice(event.message || "Error", "error");
        break;
      case "done": {
        settleTurn();
        stir();
        break;
      }
      case "mode":
        mode = event.mode || mode;
        break;
      case "plan":
        snapshot = { ...snapshot, plan: event.text || "" };
        break;
      case "model":
      case "voice":
        snapshot = { ...snapshot, ...event };
        break;
      case "subagent":
        pushNotice(`subagent ${event.state || ""} · ${event.name || ""}${event.detail ? ` · ${event.detail}` : ""}`);
        break;
      case "approval":
        if (event.state === "expired") {
          approvals = approvals.filter((item) => item.id !== event.id);
          pushNotice("Approval expired · denied");
        } else if (event.id) {
          approvals = [...approvals.filter((item) => item.id !== event.id), event];
          if (view !== "cerys") showToast("Cerys is asking for permission. Answer her in the Repl.");
        }
        stir({ force: true });
        break;
      case "prompt":
        if (event.state === "expired") {
          prompts = prompts.filter((item) => item.id !== event.id);
          pushNotice("Prompt expired");
        } else if (event.id) {
          prompts = [...prompts.filter((item) => item.id !== event.id), event];
        }
        break;
      case "pty_output":
      case "pty_exit":
        ptySink?.(event);
        break;
      case "thinktank_event":
        onThinkTankEvent(event);
        break;
      case "thinktank_council":
        onCouncilEvent(event);
        break;
      case "brain_board":
      case "brain_activity":
      case "brain_words":
        brainSink?.(event);
        break;
      case "brain_voice":
        if (event.event === "state") {
          if (event.on) lastActivityAt = Date.now();     // a conversation is activity, a quiet microphone isn't
          brainVoice = { on: !!event.on, state: event.state || "off", muted: !!event.muted,
                         error: event.error || "" };
        }
        brainSink?.(event);
        break;
      case "model_setup": {
        const { type, state, ...setup } = event;
        if (slotsInfo) slotsInfo = { ...slotsInfo, setup };
        if (state === "working") break;
        slotsBusy = false;
        loadSlots();
        if (setup.result?.done) showToast(`${setup.result.title} is ready to use`);
        else if (setup.result?.needs_download) showToast("Setup needs a download first");
        else showToast(setup.error?.includes("cancelled") ? "Setup cancelled" : "Setup didn't work");
        break;
      }
      case "model_care": {
        const { state, job } = event;
        careAsked += 1;                    // an answer still on its way is from before this
        if (careInfo) careInfo = { ...careInfo, job };
        if (state === "working") break;
        loadCare();
        loadSlots();
        if (job.what.startsWith("test")) showToast(state === "done" ? "The test is done" : state === "stopped" ? "The test was stopped" : "The test didn't work");
        else if (state === "failed") showToast("That didn't work");
        break;
      }
      case "model_switch": {
        const { type, state, ...job } = event;
        if (slotsInfo) slotsInfo = { ...slotsInfo, job };
        if (state === "working") break;
        slotsBusy = false;                 // an answer still on its way is from before this
        loadSlots();
        if (careInfo) loadCare();
        if (state === "done") showToast("Cerys switched. Her next answer comes from the new model.");
        if (state === "failed") showToast("The switch didn't work");
        break;
      }
      case "locked":
        handleLocked();
        break;
      case "gateway_exit":
        settleTurn({ markToolsFailed: true });
        busy = false;
        approvals = [];
        prompts = [];
        pushNotice("The cockpit gateway stopped; restart the cockpit.", "error");
        break;
      case "quit":
        handleLocked();
        break;
      default:
        addons.some((one) => one.event?.(event));
        break;
    }
    trimTimeline();
  }

  function handleLocked() {
    if (authed) pendingView = view;
    authed = false;
    dataLocked = false;
    username = "";
    transport?.disconnect();
    // Keep the Repl transcript and snapshot in this window so a timeout and re-login does not throw the chat away.
    // Transient turn state is settled; the gateway keeps the same Cerys session for the new unlock.
    timeline = timeline.map((item) => {
      if (item.type === "message" && item.streaming) return { ...item, streaming: false };
      if (item.type === "activity" && item.running) return { ...item, running: false };
      return item;
    });
    assistantId = null;
    activeActivityId = null;
    turnStartedAt = 0;
    approvals = [];
    prompts = [];
    queued = [];
    clearBtwLocal();
    busy = false;
    view = "home";
    brainVoice = { on: false, state: "off", muted: false, error: "" };
    ttOverview = null;
    ttLive = null;
    ttRun = null;
    ttRunId = "";
    ttRuns = null;
    ttIdeas = null;
    ttSignals = null;
    ttPredictions = null;
    ttSettings = null;
    ttSection = "overview";
    plannerInfo = null;
    plannerFocus = null;
    settingsInfo = null;
    settingsError = "";
    slotsInfo = null;
    careInfo = null;
    modelSnapshot = null;
    modelSection = "overview";
    modelLoading = false;
    modelError = "";
    modelFrozen = false;
    modelGeneration += 1;
    modelInFlight = false;
    modelRefreshQueued = false;
    editorSeen = false;
    for (const one of addons) one.locked?.();
    clearInterval(homeTimer);
    showToast("Session locked.");
  }

  async function lock({ auto = false } = {}) {
    try { await plannerFlush?.(); } catch (error) { /* locking never waits on a note that can't be saved */ }
    try { await transport?.lock({ auto: auto === true }); } catch (error) { /* still lock the UI */ }
    handleLocked();
  }

  async function send(text) {
    const command = String(text || "").trim().toLowerCase();
    const isSide = command === "/btw" || command.startsWith("/btw ") || command === "/clearbtw"
      || command === "/queue" || command.startsWith("/queue ");
    if (!isSide) busy = true;
    try {
      await transport.request({ type: "input", text });
    } catch (error) {
      // A Busy rejection means a turn is still running; keep the UI honest.
      if (!isSide) busy = /already running/i.test(error?.message || "");
      pushNotice(error?.message || "Could not send", "error");
      throw error;
    }
  }

  async function uploadFile(file) {
    return transport.request({
      type: "upload",
      name: file.name,
      mime: file.mime,
      data: file.data,
      batch: file.batch || null,
    });
  }

  async function discardUpload(path) {
    return transport.request({ type: "discard_upload", path });
  }

  async function cancel() {
    approvals = [];
    prompts = [];
    try {
      await transport.request({ type: "cancel" });
    } catch (error) {
      pushNotice(error?.message || "Could not stop the turn", "error");
    }
    await refreshSnapshot();
  }

  async function nextMode() {
    try {
      const result = await transport.request({ type: "next_mode" });
      if (result?.mode) mode = result.mode;
    } catch (error) { /* ignore */ }
  }

  async function resolveApproval(id, allow, always = false) {
    const removed = approvals.find((item) => item.id === id);
    approvals = approvals.filter((item) => item.id !== id);
    try {
      const result = await transport.request({ type: "approval", id, allow, ...(always ? { always } : {}) });
      if (result?.resolved === false) {
        showToast("Approval already expired");
      } else {
        showToast(always ? "Allowed for this session" : allow ? "Approval signed · one use" : "Denied · audited");
      }
    } catch (error) {
      if (removed && authed && !/locked/i.test(error?.message || "")) {
        approvals = [removed, ...approvals.filter((item) => item.id !== id)];
      }
      pushNotice(error?.message || "Approval failed", "error");
    }
    stir({ force: true });
  }

  async function resolvePrompt(id, value) {
    const removed = prompts.find((item) => item.id === id);
    prompts = prompts.filter((item) => item.id !== id);
    try {
      const result = await transport.request({ type: "prompt", id, value });
      if (result?.resolved === false) showToast("Prompt already expired");
    } catch (error) {
      if (removed && authed && !/locked/i.test(error?.message || "")) {
        prompts = [removed, ...prompts.filter((item) => item.id !== id)];
      }
      pushNotice(error?.message || "Prompt failed", "error");
    }
  }

  async function revert(path) {
    try {
      const result = await transport.request({ type: "revert", path });
      if (result?.reverted) clearLastDiff(path);
      showToast(result?.reverted ? `Reverted ${path}` : "Nothing to revert");
      await refreshSnapshot();
    } catch (error) {
      pushNotice(error?.message || "Revert failed", "error");
    }
  }

  /** Save, or the folder of, a file she made. The window only knows its id. */
  async function madeFile(type, id) {
    try {
      const result = await transport.request({ type, id });
      if (type === "attachment_save" || type === "picture_save") showToast(`Saved as ${result?.path || "a file"}`);
    } catch (error) {
      pushNotice(error?.message || "That didn't work", "error");
    }
  }

  async function revertAll() {
    const okay = window.confirm(
      "Revert every file edit in this session's journal?\n\n" +
      "Shell, editor, plugin and attached-file changes are not captured.",
    );
    if (!okay) return;
    try {
      const result = await transport.request({ type: "revert_all" });
      clearAllDiffs();
      showToast(`Reverted ${result?.reverted ?? 0} edit(s)`);
      await refreshSnapshot();
    } catch (error) {
      pushNotice(error?.message || "Revert all failed", "error");
    }
  }

  async function refreshSnapshot() {
    try {
      const snap = await transport.request({ type: "snapshot" });
      if (snap) applySnapshot(snap);
    } catch (error) { /* the stream will send one */ }
  }

  async function setMode(next) {
    try {
      const result = await transport.request({ type: "set_mode", mode: next });
      if (result?.changed) mode = next;
    } catch (error) {
      pushNotice(error?.message || "Could not change mode", "error");
    }
  }

  function showToast(message) {
    toast = message;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { toast = ""; }, 2400);
  }

  function cycleTheme() {
    const themes = ["moonsilk", "graphite", "parchment", "widow"];
    const index = themes.indexOf(theme);
    theme = themes[(index + 1) % themes.length];
    showToast(`Theme: ${theme}`);
    if (authed) savePrefs({ theme }).catch((error) => showToast(error?.message || "The theme was not saved"));
  }

  async function syncFullscreen() {
    if (!isTauri()) return;
    try {
      const { getCurrentWindow } = await import("@tauri-apps/api/window");
      fullscreen = await getCurrentWindow().isFullscreen();
    } catch (error) { /* the shell may not expose the window API */ }
  }

  async function toggleFullscreen() {
    try {
      if (isTauri()) {
        const { getCurrentWindow } = await import("@tauri-apps/api/window");
        const win = getCurrentWindow();
        const next = !(await win.isFullscreen());
        await win.setFullscreen(next);
        fullscreen = next;
        return;
      }
      if (document.fullscreenElement) {
        await document.exitFullscreen();
        fullscreen = false;
      } else {
        await document.documentElement.requestFullscreen();
        fullscreen = true;
      }
    } catch (error) {
      showToast("Fullscreen is unavailable");
    }
  }

  async function loadPrivacy() {
    try {
      privacy = await transport.request({ type: "egress", days: 7 });
    } catch (error) {
      privacy = { available: false, error: error?.message || "ledger unavailable" };
    }
  }

  function setView(next) {
    if (next === "home" && view === "home") for (const one of addons) one.home?.();
    if (next === "settings" && view !== "settings") settingsBack = view;
    view = next;
    if (next === "editor") {
      editorSeen = true;
    } else if (next === "thinktank") {
      loadThinkTank();
      loadThinkTankSection(ttSection);
    } else if (next === "planner") {
      loadPlanner();
    } else if (next === "settings") {
      loadSettings();
    } else {
      addons.find((one) => one.tab === next)?.opened?.();
    }
  }

  function askCerys() {
    view = "cerys";
    composerFocus += 1;
  }

  // Right-click "Ask Cerys about…": the text goes into the Repl composer, quoted, for the owner to finish and send.
  function askCerysAbout(text, intro = "") {
    const body = String(text || "").trim().slice(0, 8000);
    if (!body) { askCerys(); return; }
    const quoted = body.split("\n").map((line) => `> ${line}`).join("\n");
    view = "cerys";
    composerDraft = { text: `${intro ? `${intro}\n` : ""}${quoted}\n\n`, nonce: (composerDraft?.nonce || 0) + 1 };
    composerFocus += 1;
  }

  const MODULES = [
    ["home", "Home"], ["brain", "Brain"], ["thinktank", "Think Tank"], ["model", "Model"],
    ["planner", "Planner"], ["agents", "Agents"], ["editor", "Editor"], ["cerys", "Repl"], ...addons.map((one) => [one.tab, one.label]),
  ];

  function globalMenu() {
    return {
      title: "Cerys Desktop",
      items: [
        { label: "Command palette…", hint: "Ctrl+K", run: () => { paletteOpen = true; } },
        { label: "Ask Cerys", run: askCerys },
        view === "brain"
          ? { label: brainVoice.on ? "End voice mode" : "Talk to Cerys (voice mode)", hint: brainVoice.on ? "Esc" : "Space",
              run: () => brainVoiceAction(brainVoice.on ? "stop" : "start") }
          : { label: "Talk to Cerys (voice mode)", run: () => { setView("brain"); brainVoiceAction(brainVoice.on ? "tap" : "start"); } },
        { label: "Go to", items: MODULES.map(([id, label]) => ({
          label, checked: view === id, run: () => setView(id),
        })) },
        { separator: true },
        { label: "Settings…", hint: "Ctrl+,", run: () => setView("settings") },
        { label: "Switch theme", run: cycleTheme },
        { label: fullscreen ? "Leave fullscreen" : "Fullscreen", hint: "F11", run: toggleFullscreen },
        { label: "Lock Cerys Desktop", hint: "Ctrl+L", run: lock },
      ],
    };
  }
  setGlobalMenu(() => (authed ? globalMenu() : null));
  setAskCerys((text) => askCerysAbout(text));
  setNotifier((message) => showToast(message));

  // ---- Delete (owner): one right-click "Delete…" for everything that can be deleted ----
  // New kinds go through the gateway's data_delete; runs, images and engagements keep their own commands.
  const DELETE_REQUESTS = Object.assign({}, ...addons.map((one) => one.deletes || {}));

  async function deleteData(what, id, extra = {}) {
    if (what === "repl_conversation") {
      // Her own /clear: the conversation, scratchpad, plan and work log of this session (files she edited stay).
      if (busy) throw new Error("She's working: stop her first");
      await send("/clear");
      clearTranscriptView();
      return { deleted: true };
    }
    const build = DELETE_REQUESTS[what];
    const result = await transport.request(
      build ? build(id) : { type: "data_delete", what, id, ...extra, confirm: true });
    const module = String(what).split("_")[0];
    if (module === "thinktank") {
      if (what === "thinktank_run" && ttRunId === id) { ttRunId = ""; ttRun = null; }
      await loadThinkTank();
      await loadThinkTankSection(ttSection);
      if (ttRunId) await openThinkTankRun(ttRunId);
    } else {
      await addons.find((one) => one.tab === module)?.deleted?.(what, id);
    }
    return result;
  }
  setDeleter(deleteData);

  function jumpToTurn(id) {
    if (!id) return;
    view = "cerys";
    cerysJump = { id, nonce: (cerysJump?.nonce || 0) + 1 };
  }

  function clearTranscriptView() {
    timeline = [];
    assistantId = null;
    activeActivityId = null;
    showToast("Transcript view cleared · session stays open");
  }

</script>

{#if !authed}
  <Login onLogin={login} error={loginError} busy={loggingIn} />
{:else}
  <div class="app" class:data-locked={dataLocked}>
    <TopBar view={view} username={username} mode={mode} {theme} {fullscreen}
            modules={surfaces} voiceOn={brainVoice.on}
            approvalsCount={approvals.length} promptsCount={prompts.length}
            {addons}
            onView={setView} onTheme={cycleTheme} onFullscreen={toggleFullscreen}
            onSettings={toggleSettings} local={snapshot?.local !== false} model={snapshot?.model || ""}
            onModels={() => setSettingsSection("models")}
            onApprovals={() => setView("cerys")}
            onLock={lock} onPalette={() => { paletteOpen = true; }} />
    {#if dataLocked}<UnlockData onUnlock={unlockData} />{/if}

    <div class="workspace" class:full={view === "home" || view === "brain" || view === "agents"}
         class:model-ws={view === "model" || view === "planner" || view === "settings"}>
      {#if view !== "home" && view !== "brain" && view !== "agents"}
        <Rail view={view} {addon} modules={moduleMap}
              timeline={timeline} snapshot={snapshot} {busy} {mode}
              onJump={jumpToTurn} onClear={clearTranscriptView}
              onRevertAll={revertAll}
              thinktank={ttOverview} thinktankLive={ttLive} thinktankSection={ttSection}
              thinktankRun={ttRunId} onThinkTankSection={setThinkTankSection}
              onThinkTankRun={openThinkTankRun} onThinkTankRefresh={refreshThinkTank}
              model={modelSnapshot} modelSection={modelSection} modelFrozen={modelFrozen}
              onModelSection={setModelSection} onModelRefresh={refreshModelNow}
              planner={plannerInfo} {plannerSection} onPlannerSection={setPlannerSection}
              onPlannerDay={(day) => setPlannerSection("calendar", { day })}
              onPlannerTag={(tag) => setPlannerSection("notes", { tag })}
              onPlannerReminders={setPlannerReminders}
              {settingsSection} onSettingsSection={setSettingsSection} />
      {/if}

      <main class="main" class:home-main={view === "home"} class:brain-main={view === "brain"}>
        {#if view === "brain"}
          <BrainView voice={brainVoice} onCommand={brainCommand} onSink={setBrainSink} />
        {:else if view === "home"}
          <HomeView username={username} {snapshot} {addons}
                    {timeline} {approvals} {prompts} {theme} {mode} {busy}
                    modules={surfaces} {sessionStarted}
                    {privacy}
                    models={slotsInfo} onUseModel={useModel} onLight={answerLight} onModels={() => { setSettingsSection("models"); setView("settings"); }}
                    onAsk={askCerys} onLock={lock} />
        {:else if view === "thinktank"}
          <ThinkTankView section={ttSection} overview={ttOverview} live={ttLive} run={ttRun}
                         runs={ttRuns} ideas={ttIdeas} signals={ttSignals} predictions={ttPredictions}
                         settings={ttSettings} loading={ttLoading} error={ttError}
                         councilFocus={ttCouncilFocus}
                         onCouncil={thinkTankCouncil} onCouncilSink={setCouncilSink}
                         onCouncilFocusConsumed={consumeThinkTankCouncilFocus}
                         onOpenCouncil={openThinkTankCouncil}
                         onSection={setThinkTankSection} onRefresh={refreshThinkTank}
                         onStart={startThinkTank} onAsk={askThinkTank} onSearch={answerThinkTankSearch} onStop={stopThinkTank} onRun={openThinkTankRun}
                         onBack={closeThinkTankRun} onFeedback={thinkTankFeedback}
                         onSave={saveThinkTankSettings} onKeySet={setThinkTankKey} onTest={testThinkTank} />
        {:else if view === "model"}
          <ModelView section={modelSection} snapshot={modelSnapshot} loading={modelLoading}
                     error={modelError} frozen={modelFrozen}
                     onSection={setModelSection} onRefresh={refreshModelNow}
                     onFreeze={toggleModelFreeze} onReconnect={reconnectModel}
                     cerysModels={slotsInfo} onActivate={activateSlot}
                     care={careInfo} onCare={loadCare} onCommand={(command) => transport.request(command)}
                     onSlotSettings={() => setSettingsSection("models")}
                     onKeySet={setModelKey} onKeyClear={clearModelKey} />
        {:else if view === "agents"}
          <AgentsView onCommand={(command) => transport.request(command)} />
        {:else if view === "planner"}
          <PlannerView section={plannerSection} focus={plannerFocus}
                       onFocused={() => { plannerFocus = null; }} tick={plannerTick}
                       reminders={plannerInfo?.reminders}
                       onSection={setPlannerSection} onCommand={(command) => transport.request(command)}
                       onChanged={loadPlanner} onFlush={(fn) => { plannerFlush = fn; }} />
        {:else if view === "settings"}
          <SettingsView section={settingsSection} info={settingsInfo} error={settingsError} desktop={isTauri()}
                        onSection={setSettingsSection} onSet={savePrefs} onReload={loadSettings}
                        onCommand={(command) => transport.request(command)} onLock={lock}
                        onView={openFromSettings} onUnlocked={loadStateStatus}
                        models={slotsInfo} onModels={loadSlots} />
        {:else if view === "cerys"}
          <CerysView timeline={timeline} busy={busy} {mode} plan={snapshot?.plan || ""}
                     {snapshot} {queued} jumpTo={cerysJump} focusNonce={composerFocus} draft={composerDraft}
                     {turnStartedAt} {turnBaseCompletion} {liveTurn}
                     onClearView={clearTranscriptView}
                     onSend={send} onCancel={cancel} onMode={nextMode}
                     onModeSet={setMode} onRevert={revert} onRevertAll={revertAll}
                     onFileSave={(id) => madeFile("attachment_save", id)} onFileFolder={(id) => madeFile("attachment_folder", id)}
                     onUpload={uploadFile} onCommand={(command) => transport.request(command)}
                     onPictureSave={(id) => madeFile("picture_save", id)} onPictureOpen={(id) => madeFile("picture_open", id)}
                     onDiscardUpload={discardUpload}
                     onQueuePromote={queuePromote} onQueueSendNow={queueSendNow} />
        {:else if addon}
          <addon.View {addon} />
        {:else if view === "editor"}
          {#if !editorSeen}
            <div class="empty">Opening the editor…</div>
          {/if}
        {/if}

        {#if editorSeen}
          <div class="editor-cache editor-cache"
               class:hidden={view !== "editor"}
               aria-hidden={view !== "editor"}>
            <EditorPane {theme} visible={view === "editor"}
                        onInfo={editorInfo} onTree={editorTree}
                        onRead={editorRead} onWrite={editorWrite}
                        onMkdir={editorMkdir} onRename={editorRename}
                        onDelete={editorDelete} onFiles={editorFiles}
                        onSearch={editorSearch} onRoots={editorRoots}
                        onRootSet={editorRootSet}
                        onPtyOpen={ptyOpen} onPtyInput={ptyInput}
                        onPtyResize={ptyResize} onPtyClose={ptyClose}
                        onPtySink={setPtySink} onLocked={handleLocked} />
          </div>
        {/if}
      </main>

      {#if view !== "home" && view !== "brain" && view !== "agents" && view !== "model" && view !== "planner" && view !== "settings"}
        <ContextRail view={view} {snapshot} {approvals} {prompts}
                     {addon}
                     thinktank={ttOverview} thinktankLive={ttLive} thinktankRun={ttRun}
                     onApproval={resolveApproval} onPrompt={resolvePrompt} />
      {/if}
    </div>

    <footer class="statusbar">
      <span>cerys desktop · local-first</span>
      {#each addons as one}{#if one.status}<span class="ok">● {one.status}</span>{/if}{/each}
      <span>{busy ? "cerys working" : "cerys idle"}</span>
      <span class="right">
        {#if statusWorkdir}<span class="workdir" title={snapshot?.workdir || ""}>{statusWorkdir}</span>{/if}
        {#if statusCtx}<span>ctx {statusCtx.toFixed(0)}%</span>{/if}
        <span>{mode}</span>
        <span>{snapshot?.model || "no model"}</span>
        <span>{appVersion ? `v${appVersion}` : ""}</span>
      </span>
    </footer>
  </div>

  {#if btwVisible}
    <BtwPanel btw={btw} onClose={closeBtw} onCopy={copyBtw} />
  {/if}
  <CommandPalette open={paletteOpen} onClose={() => { paletteOpen = false; }}
                  onView={setView} {addons}
                  onTheme={cycleTheme} onFullscreen={toggleFullscreen}
                  onLock={lock}
                  onVoice={() => brainVoiceAction(brainVoice.on ? "tap" : "start")}
                  onThinkTank={setThinkTankSection} onModel={setModelSection}
                  onPlanner={setPlannerSection} onSettings={setSettingsSection} />
  <Toast message={toast} />
{/if}
<ContextMenu />
