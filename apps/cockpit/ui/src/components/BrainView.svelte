<script>
  // The Brain: Cerys's brain, live. It lights up with what she's doing anywhere (the phone, desktop voice, the REPL,
  // this Cockpit): kinds only, never words. One button talks with her, voice to voice, through the same pipeline as
  // the phone: her voices, her listening, her cues. A dropdown picks her voice; the phone's Settings shares it.
  // Session 8: she can take other shapes (forms.js) when you pick one, when you ask her, or (opt-in) with what she is
  // doing, and always comes home to the brain; and a sketchboard window lets you write and draw together.
  // Session 9: in voice mode her brain forms the keywords of what she says (or the shape a word names) for the whole
  // conversation, by default. It ends when you leave the tab or the window, say "we're done", or voice mode ends;
  // "stop showing the words" stops it for that conversation; the menu turns it off for good. Talking over her
  // interrupts her again (on PipeWire's echo canceller), also a menu switch.
  import { onMount, tick } from "svelte";
  import { createBrain, toolRegion } from "../lib/brain/plexus.js";
  import { R, REGIONS } from "../lib/brain/geometry.js";
  import { FAMILIES, FORMS, cleanWord, formLabel } from "../lib/brain/forms.js";
  import { ctx } from "../lib/contextmenu.js";
  import BrainBoard from "./brain/BrainBoard.svelte";

  let {
    voice = { on: false, state: "off", muted: false, error: "" },
    onCommand = async () => ({}),
    onSink = () => {},
  } = $props();

  let canvas = $state(null);
  let orb = $state(null);
  let brain = null;
  let webgl = $state(true);
  let available = $state(true);
  let unavailable = $state("");
  let engine = $state("unknown");
  let away = $state(false);
  let voices = $state([]);
  let currentVoice = $state("");
  let voiceNote = $state("");
  let picking = $state(false);
  let cards = $state([]);
  let armed = $state(null);
  let armTimer = null;
  let legendOpen = $state(false);
  let notice = $state("");
  let noticeTimer = null;
  let barge = $state(false);       // voice barge-in wanted (a Brain preference; on by default)
  let bargeLive = $state(false);   // ...and running this voice session (the echo canceller is up)
  let form = $state("brain");
  let formSource = $state("");      // "you" | "her" | "nudge"
  let formsOpen = $state(false);
  let word = $state("");
  let wordInput = $state(null);
  let boardOpen = $state(false);
  let boardStrokes = $state.raw([]);
  let boardSink = null;
  let prefs = $state({ nudges: false, return_min: 10, keywords: true, barge: true });
  let homeTimer = null;
  let nudgeTimer = null;
  const HER_HOLD_S = 90;            // a shape she takes on her own comes home after this
  const NUDGE_TAIL_S = 8;           // a nudged shape comes home this long after the activity
  // her keywords while you talk
  const KW_TAIL_S = 4;              // after her last keyword, back to her brain while you talk
  const KW_YIELD_S = 20;            // a shape you or she asked for keeps the stage this long
  const KNOWN_FORMS = new Set(FORMS.map((f) => f.id));
  let kwOff = $state(false);        // you said "no more words": off for this conversation
  let kwQueue = [];
  let kwTimer = null;
  let kwBusy = false;
  let kwYieldUntil = 0;
  const RETURN_CHOICES = [[0, "stays until changed"], [1, "1 minute"], [5, "5 minutes"], [10, "10 minutes"],
    [30, "30 minutes"], [60, "an hour"]];

  const LABEL = {
    off: "Tap to talk with Cerys",
    connecting: "Connecting…",
    listening: "Listening",
    hearing: "Hearing you…",
    transcribing: "Got it…",
    thinking: "Thinking… tap to interrupt",
    speaking: "Speaking… tap to interrupt",
    muted: "Mic muted",
    lost: "Can't hear you. Tap to resume",
    reconnecting: "Reconnecting…",
  };

  const caption = $derived.by(() => {
    if (!available) return unavailable || "Her brain link isn't available here.";
    if (notice) return notice;
    if (!voice.on && voice.error) return voice.error;
    const label = LABEL[voice.on ? voice.state : "off"] || "";
    return bargeLive ? label.replace("tap to interrupt", "speak or tap to interrupt") : label;
  });

  const engineLabel = $derived(
    away ? "brain unreachable"
      : { awake: "awake", asleep: "resting · wakes on her first word", waking: "waking up…", off: "engine off" }[engine]
        || "connecting…",
  );

  const shown = new Set();
  const legend = REGIONS.filter((region) => !shown.has(region.label) && shown.add(region.label))
    .map((region) => ({
      label: region.label,
      color: `rgb(${region.tint.map((v) => Math.round(v * 255)).join(",")})`,
    }));

  function say(text) {
    notice = text;
    clearTimeout(noticeTimer);
    noticeTimer = setTimeout(() => { notice = ""; }, 3200);
  }

  // -- her shapes ----------------------------------------------------
  const article = (label) => (/^[aeiou]/i.test(label) ? `an ${label.toLowerCase()}` : `a ${label.toLowerCase()}`);

  function become(id, { source = "you", word: w = "", quiet = false, announce = source === "her" } = {}) {
    if (!brain) return false;
    const opts = {};
    if (id === "word") {
      const clean = cleanWord(w || word);
      if (!clean) {
        say("Type a short word first (16 characters at most)");
        return false;
      }
      opts.word = clean;
    }
    if (id === "sketch") {
      const lines = boardStrokes.filter((s) => !s.e && s.p?.length > 1).map((s) => s.p);
      if (!lines.length) {
        say("The sketchboard has no drawing yet");
        return false;
      }
      opts.strokes = lines;
    }
    const r = brain.shape(id, opts);
    if (!r.ok) {
      say(r.error || "That shape didn't work");
      return false;
    }
    form = r.form;
    formSource = form === "brain" ? "" : source;
    if (source === "you" || source === "her") kwYield();
    if (!quiet && announce) {
      say(form === "brain" ? "She came home to her brain" : `She became ${article(id === "word" ? `“${opts.word}”` : formLabel(form))}`);
    }
    scheduleHome(source);
    return true;
  }

  function scheduleHome(source) {
    clearTimeout(homeTimer);
    if (form === "brain") return;
    const seconds = source === "her" ? HER_HOLD_S : source === "nudge" || source === "keyword" ? 0 : prefs.return_min * 60;
    if (seconds > 0) homeTimer = setTimeout(() => become("brain", { source: "home" }), seconds * 1000);
  }

  // -- her keywords while you talk ------------------------------------
  function kwStop() {
    kwQueue = [];
    clearTimeout(kwTimer);
    kwTimer = null;
    kwBusy = false;
  }

  function kwYield() {
    kwStop();
    kwYieldUntil = Date.now() + KW_YIELD_S * 1000;
  }

  function kwEnd() {
    // the conversation is over: you said so, left the screen, or voice mode ended
    kwStop();
    kwOff = false;
    if (formSource === "keyword") become("brain", { source: "home", quiet: true });
  }

  function kwNext() {
    clearTimeout(kwTimer);
    const next = kwQueue.shift();
    if (!next) {
      kwBusy = false;
      kwTimer = setTimeout(() => {
        if (formSource === "keyword" && !kwBusy) become("brain", { source: "home", quiet: true });
      }, KW_TAIL_S * 1000);
      return;
    }
    kwBusy = true;
    const ok = next.form === "word"
      ? become("word", { source: "keyword", word: next.word.toUpperCase(), quiet: true })
      : become(next.form, { source: "keyword", quiet: true });
    kwTimer = setTimeout(kwNext, ok ? next.ms : 50);
  }

  function kwSay(ev) {
    if (prefs.keywords === false || kwOff || Date.now() < kwYieldUntil || document.hidden || !brain) return;
    const words = (Array.isArray(ev.words) ? ev.words : [])
      .filter((w) => w && typeof w.word === "string" && w.word.trim())
      .map((w) => ({ word: w.word.trim().slice(0, 16), form: KNOWN_FORMS.has(w.form) && w.form !== "sketch" ? w.form : "word" }))
      .filter((w) => w.form !== "word" || cleanWord(w.word.toUpperCase()));
    if (!words.length) return;
    const ms = Math.round(Math.min(4500, Math.max(1800, ((Number(ev.seconds) || 3) * 1000) / words.length)));
    kwQueue.push(...words.map((w) => ({ ...w, ms })));
    while (kwQueue.length > 4) kwQueue.shift();       // never fall far behind her voice
    if (!kwBusy) kwNext();
  }

  function nudge(target) {
    if (!prefs.nudges || !target || (form !== "brain" && formSource !== "nudge")) return;
    if (form !== target) become(target, { source: "nudge" });
    clearTimeout(nudgeTimer);
    nudgeTimer = setTimeout(() => { if (formSource === "nudge") become("brain", { source: "home" }); }, NUDGE_TAIL_S * 1000);
  }

  function nudgeFor(ev) {
    if (ev.type === "brain_voice") return ev.event === "state" && ev.state === "speaking" ? "waveform" : null;
    if (ev.kind === "tool" && ev.phase === "start") {
      const region = toolRegion(ev.name);
      return region === R.occipital ? "globe" : region === R.hippocampus ? "helix" : null;
    }
    return ev.kind === "engine" && ev.state === "waking" ? "core" : null;
  }

  async function setPrefs(next) {
    const before = prefs;
    prefs = { ...prefs, ...next };
    try {
      prefs = await onCommand({ type: "brain_prefs_set", ...next });
    } catch (error) {
      prefs = before;
      say(error?.message || "Couldn't save that");
    }
    if (formSource === "you") scheduleHome("you");
    if (!prefs.nudges && formSource === "nudge") become("brain", { source: "home" });
    if (prefs.keywords === false) kwEnd();
    if ("barge" in next) {
      barge = prefs.barge !== false;
      if (voice.on) say("Voice interrupt changes the next time voice mode starts");
    }
  }

  function spell() {
    if (become("word")) formsOpen = false;
  }

  function toggleBoard(next = !boardOpen) {
    boardOpen = next;
  }

  const formItems = (family) => FORMS.filter((f) => f.family === family).map((f) => ({
    label: f.label, checked: form === f.id,
    disabled: f.id === "sketch" && !boardStrokes.some((s) => !s.e) ? "Draw on the sketchboard first" : false,
    run: () => (f.id === "word" ? openForms(true) : become(f.id)),
  }));

  async function openForms(focusWord = false) {
    formsOpen = true;
    if (focusWord) {
      await tick();
      wordInput?.focus();
    }
  }

  const brainMenu = () => ({
    title: "Cerys's brain",
    items: [
      { label: voice.on ? "End voice mode" : "Talk to Cerys (voice mode)", hint: voice.on ? "Esc" : "Space",
        disabled: !available, run: () => (voice.on ? end() : tap()) },
      voice.on ? { label: voice.muted ? "Unmute" : "Mute", hint: "M", run: toggleMute } : null,
      { separator: true },
      ...FAMILIES.map((family) => ({ label: `Become · ${family.label}`, items: formItems(family.id) })),
      { label: "Spell a word…", run: () => openForms(true) },
      { label: "Back to her brain", disabled: form === "brain", run: () => become("brain") },
      { label: "Activity nudges her shape", checked: prefs.nudges, run: () => setPrefs({ nudges: !prefs.nudges }) },
      { label: "Form her keywords while you talk", checked: prefs.keywords !== false,
        run: () => setPrefs({ keywords: prefs.keywords === false }) },
      kwOff ? { label: "Show her words again", run: () => { kwOff = false; } } : null,
      { label: "Talking over her interrupts her", checked: barge, run: () => setPrefs({ barge: !barge }) },
      { separator: true },
      { label: boardOpen ? "Close the sketchboard" : "Open the sketchboard", hint: "B", run: () => toggleBoard() },
      voices.length ? { label: "Her voice", items: voices.map((item) => ({
        label: item.label, checked: currentVoice === item.id, run: () => pickVoice(item.id),
      })) } : null,
      { label: legendOpen ? "Hide what lights up" : "What lights up", run: () => { legendOpen = !legendOpen; } },
    ],
  });

  function sink(ev) {
    if (!ev) return;
    if (ev.type === "brain_board") {
      boardSink?.(ev);
      return;
    }
    if (ev.type === "brain_words") {
      if (ev.event === "say") kwSay(ev);
      else if (ev.event === "off") {
        kwOff = true;
        kwStop();
        if (formSource === "keyword") become("brain", { source: "home", quiet: true });
      } else if (ev.event === "on") {
        kwOff = false;
        prefs = { ...prefs, keywords: true };
      } else if (ev.event === "end") kwEnd();
      return;
    }
    if (ev.type === "brain_activity" && ev.kind === "form") {
      // asked: you asked her (by voice, the phone or the Repl), so it stays like your own pick; else it's her idea
      become(ev.form, { source: ev.asked ? "you" : "her", word: ev.word || "", announce: true });
      return;
    }
    const nudged = nudgeFor(ev);
    if (nudged) nudge(nudged);
    if (ev.type === "brain_activity") {
      brain?.activity(ev);
      if (ev.kind === "status") {
        away = ev.brain === "away";
        if (ev.engine && ev.engine !== "unknown") engine = ev.engine;
        if (ev.voice && !picking) currentVoice = ev.voice;
      } else if (ev.kind === "engine" && ev.state) {
        engine = ev.state;
      } else if (ev.kind === "voice" && ev.voice && !picking) {
        currentVoice = ev.voice;
      }
    } else if (ev.type === "brain_voice") {
      brain?.voice(ev);
      if (ev.event === "level" && orb) {
        orb.style.setProperty("--lvl", String(Math.min(1, Number(ev.v) || 0)));
      } else if (ev.event === "pending" && ev.card) {
        cards = [...cards.filter((card) => card.id !== ev.card.id), ev.card];
      } else if (ev.event === "pending_done") {
        cards = cards.filter((card) => card.id !== ev.id);
        if (ev.text) say(ev.text);
      } else if (ev.event === "error" && ev.text) {
        say(ev.text);
      } else if (ev.event === "state" && ev.state === "off") {
        bargeLive = false;
        kwEnd();
      } else if (ev.event === "barge") {
        bargeLive = ev.on === true;
        if (ev.text) say(ev.text);
      }
    }
  }

  let gone = false;

  async function load() {
    try {
      const st = await onCommand({ type: "brain_state" });
      if (gone) return;
      available = st?.available !== false;
      unavailable = st?.error || "";
      cards = st?.voice?.pending || [];
      barge = st?.barge === true;
      bargeLive = st?.barge_live === true;
      if (available && !gone) await onCommand({ type: "brain_watch", on: true });
    } catch (error) {
      if (gone) return;
      available = false;
      unavailable = error?.message || "Her brain link isn't available here.";
    }
    if (gone) return;
    try {
      const b = await onCommand({ type: "brain_board" });
      if (gone) return;
      prefs = b?.prefs || prefs;
      boardStrokes = b?.board?.strokes || [];
    } catch {
      /* the board is optional */
    }
    if (gone) return;
    try {
      const v = await onCommand({ type: "brain_voices" });
      if (gone) return;
      voices = v?.voices || [];
      if (!picking) currentVoice = v?.current || "";
      voiceNote = v?.available === false ? (v?.error || "Her voices aren't available") : "";
    } catch (error) {
      if (gone) return;
      voiceNote = error?.message || "Her voices aren't available";
    }
  }

  async function act(action) {
    try {
      await onCommand({ type: "brain_voice", action });
    } catch (error) {
      say(error?.message || "Voice mode is unavailable");
    }
  }

  const tap = () => act(voice.on ? "tap" : "start");
  const end = () => act("stop");
  const toggleMute = () => act(voice.muted ? "unmute" : "mute");

  async function pickVoice(id) {
    if (!id || id === currentVoice) return;
    const before = currentVoice;
    currentVoice = id;
    picking = true;
    try {
      const r = await onCommand({ type: "brain_voice_set", voice: id });
      currentVoice = r?.current || id;
    } catch (error) {
      currentVoice = before;
      say(error?.message || "Couldn't change her voice");
    } finally {
      picking = false;
    }
  }

  async function decide(card, allow) {
    if (allow && armed !== card.id) {
      armed = card.id;                       // the phone's two-tap confirm
      clearTimeout(armTimer);
      armTimer = setTimeout(() => { armed = null; }, 3000);
      return;
    }
    armed = null;
    try {
      await onCommand({ type: "brain_confirm", id: card.id, allow });
    } catch (error) {
      cards = cards.filter((item) => item.id !== card.id);
      say(error?.message || "That card has expired");
    }
  }

  onMount(() => {
    const reduced = typeof matchMedia === "function" && matchMedia("(prefers-reduced-motion: reduce)").matches;
    try {
      brain = createBrain(canvas, { reducedMotion: reduced });
      webgl = brain.webgl;
    } catch (error) {
      console.warn("brain: renderer unavailable", error?.message || error);
      brain = null;
      webgl = false;
    }
    onSink(sink);
    load();
    const keys = (event) => {
      if (event.key === "Escape" && formsOpen && !document.querySelector(".ctx-menu")) {
        event.preventDefault();
        event.stopImmediatePropagation();
        formsOpen = false;
        return;
      }
      const t = event.target;
      const typing = t instanceof HTMLElement && (["INPUT", "TEXTAREA", "SELECT"].includes(t.tagName) || t.isContentEditable);
      if (typing || event.ctrlKey || event.metaKey || event.altKey || t?.closest?.(".board, .forms-panel, .ctx-menu")) return;
      if (event.key === "b" || event.key === "B") {
        event.preventDefault();
        toggleBoard();
      }
    };
    window.addEventListener("keydown", keys, true);
    const leftScreen = () => { if (document.hidden) kwEnd(); };   // you left the screen: the conversation is over
    document.addEventListener("visibilitychange", leftScreen);
    return () => {
      gone = true;
      onSink(null);
      window.removeEventListener("keydown", keys, true);
      document.removeEventListener("visibilitychange", leftScreen);
      kwStop();
      onCommand({ type: "brain_watch", on: false }).catch(() => {});
      clearTimeout(noticeTimer);
      clearTimeout(armTimer);
      clearTimeout(homeTimer);
      clearTimeout(nudgeTimer);
      brain?.destroy();
      brain = null;
    };
  });
</script>

<section class="brain" aria-label="Cerys's brain" data-form={form} use:ctx={brainMenu}>
  <canvas bind:this={canvas} class="brain-canvas" aria-hidden="true"></canvas>

  <div class="brain-top">
    <div class="brain-status" title="Her engine: awake when her model is loaded, resting after 30 idle minutes">
      <span class="engine-dot" data-engine={away ? "away" : engine}></span>
      <span>{engineLabel}</span>
      {#if voice.on}
        <span class="mic-live" title="The mic is on while voice mode is on"><span></span>mic live</span>
      {/if}
    </div>
    <div class="brain-right">
    <button class="quiet-pick" onclick={() => toggleBoard()} aria-pressed={boardOpen} title="The sketchboard (B)">
      <span>Board</span>{boardOpen ? "open" : "closed"}
    </button>
    <button class="quiet-pick form-pick" onclick={() => (formsOpen ? (formsOpen = false) : openForms())}
            aria-expanded={formsOpen} aria-haspopup="dialog" title="Her shape">
      <span>Form</span>{form === "word" ? "word" : formLabel(form).toLowerCase()}
    </button>
    <label class="voice-pick" title={voiceNote || "Her voice, here and on the phone"}>
      <span>Voice</span>
      <select value={currentVoice} disabled={!voices.length}
              onchange={(event) => pickVoice(event.currentTarget.value)}>
        {#if !voices.length}<option value="">{voiceNote || "Loading…"}</option>{/if}
        {#each voices as item (item.id)}
          <option value={item.id}>{item.label}</option>
        {/each}
      </select>
    </label>
    </div>
  </div>

  {#if formsOpen}
    <div class="forms-panel" role="dialog" aria-label="Her shape">
      {#each FAMILIES as family (family.id)}
        <div class="forms-family">
          <div class="forms-title">{family.label}</div>
          <div class="forms-row">
            {#each FORMS.filter((f) => f.family === family.id && f.id !== "word") as f (f.id)}
              <button class="form-chip" data-form={f.id} aria-pressed={form === f.id}
                      disabled={f.id === "sketch" && !boardStrokes.some((s) => !s.e)}
                      title={f.id === "sketch" ? "The drawing on the sketchboard" : ""}
                      onclick={() => become(f.id)}>{f.label}</button>
            {/each}
          </div>
        </div>
      {/each}
      <form class="forms-word" onsubmit={(event) => { event.preventDefault(); spell(); }}>
        <input bind:this={wordInput} bind:value={word} maxlength="16" placeholder="a word to spell…"
               aria-label="A word for her to spell" spellcheck="false">
        <button class="form-chip" type="submit" disabled={!cleanWord(word)}>Spell</button>
      </form>
      <div class="forms-foot">
        <button class="form-chip home" disabled={form === "brain"} onclick={() => become("brain")}>Back to her brain</button>
        <label title="Off by default. When on, the web, memory, her engine waking and her voice shift her shape for a moment.">
          <input type="checkbox" checked={prefs.nudges} onchange={(event) => setPrefs({ nudges: event.currentTarget.checked })}>
          activity nudges her shape
        </label>
        <label>comes home after
          <select value={String(prefs.return_min)} onchange={(event) => setPrefs({ return_min: Number(event.currentTarget.value) })}>
            {#each RETURN_CHOICES as [n, label] (n)}<option value={String(n)}>{label}</option>{/each}
          </select>
        </label>
      </div>
    </div>
  {/if}

  <BrainBoard open={boardOpen} {onCommand} onClose={() => toggleBoard(false)}
              onStrokes={(s) => { boardStrokes = s; }} onBecome={(id) => become(id)}
              onSink={(fn) => { boardSink = fn; }} />

  {#if cards.length}
    <div class="brain-cards">
      {#each cards as card (card.id)}
        <div class="brain-card" role="alertdialog" aria-label={card.title}>
          <div class="brain-card-title">{card.title}</div>
          <div class="brain-card-detail">{card.detail}</div>
          <div class="brain-card-actions">
            <button class="btn primary" onclick={() => decide(card, true)}>
              {armed === card.id ? "Tap again to confirm" : "Confirm"}
            </button>
            <button class="btn" onclick={() => decide(card, false)}>Cancel</button>
          </div>
        </div>
      {/each}
    </div>
  {/if}

  <div class="brain-dock">
    <div class="brain-controls">
      {#if voice.on}
        <button class="brain-pill" onclick={toggleMute} aria-pressed={voice.muted}>
          {voice.muted ? "Unmute" : "Mute"}
        </button>
      {/if}
      <button bind:this={orb} class="brain-orb" data-state={voice.on ? voice.state : "off"}
              disabled={!available} onclick={tap}
              aria-label={voice.on ? `${LABEL[voice.state] || "Voice mode"}. Tap to answer now, or to interrupt Cerys`
                : "Talk to Cerys (voice mode)"}>
        <span class="orb-glow"></span>
        <span class="orb-ring"></span>
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"
             stroke-linejoin="round" aria-hidden="true">
          {#if voice.on && (voice.state === "speaking" || voice.state === "thinking")}
            <path d="M4 12h1.5M8 8v8M12 5v14M16 8v8M19.5 12H20"/>
          {:else}
            <rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5.5 11a6.5 6.5 0 0 0 13 0M12 17.5V21"/>
          {/if}
        </svg>
      </button>
      <button class="brain-pill barge-pill" onclick={() => setPrefs({ barge: !barge })}
              aria-pressed={barge} disabled={!available}
              title={barge
                ? "Barge-in on: talking over her interrupts her. Click to turn it off."
                : "Barge-in off: tap to interrupt her. Click to turn it on."}>
        barge-in {barge ? "on" : "off"}
      </button>
      {#if voice.on}
        <button class="brain-pill end" onclick={end}>End</button>
      {/if}
    </div>
    <div class="brain-caption" aria-live="polite">{caption}</div>
  </div>

  <button class="legend-toggle" aria-expanded={legendOpen} onclick={() => { legendOpen = !legendOpen; }}
          title="What lights up">?</button>
  {#if legendOpen}
    <div class="brain-legend">
      {#each legend as item (item.label)}
        <div><span style={`background:${item.color}; box-shadow:0 0 8px ${item.color}`}></span>{item.label}</div>
      {/each}
      <p>Only the kind of thing she's doing shows here, never what she says. Phone, voice, REPL and Cerys Desktop all count.</p>
      <p>She can take other shapes (Form, or right-click): when you pick one, when you ask her, or with what she does if
        you turn nudges on. She always comes home to her brain.</p>
      {#if !webgl}<p>Drawn without WebGL here, so it's a little simpler.</p>{/if}
    </div>
  {/if}
</section>

<style>
  .brain {
    position: relative; flex: 1; min-height: 0; overflow: hidden; background: #000;
    color: #e6e2f7; user-select: none;
  }
  .brain-canvas { position: absolute; inset: 0; width: 100%; height: 100%; display: block; }

  .brain-top {
    position: absolute; top: 14px; left: 16px; right: 16px; display: flex; align-items: center;
    justify-content: space-between; gap: 12px; pointer-events: none;
  }
  .brain-top > * { pointer-events: auto; }
  .brain-status {
    display: inline-flex; align-items: center; gap: 8px; font-size: 11px; letter-spacing: .06em;
    color: rgba(225, 220, 250, .62); text-transform: lowercase;
  }
  .engine-dot { width: 7px; height: 7px; border-radius: 50%; background: #8c86a8; }
  .engine-dot[data-engine="awake"] { background: #b9a9ff; box-shadow: 0 0 10px #b9a9ff; }
  .engine-dot[data-engine="waking"] { background: #ffc46b; box-shadow: 0 0 10px #ffc46b; animation: blink 1s ease-in-out infinite; }
  .engine-dot[data-engine="asleep"] { background: #6f6a8c; }
  .engine-dot[data-engine="away"], .engine-dot[data-engine="off"] { background: #ee8fa8; }
  .mic-live {
    display: inline-flex; align-items: center; gap: 6px; margin-left: 6px; padding: 2px 8px; border-radius: 999px;
    color: #ffb4c2; border: 1px solid rgba(255, 120, 150, .35); background: rgba(255, 60, 100, .08);
  }
  .mic-live span { width: 6px; height: 6px; border-radius: 50%; background: #ff6f8e; box-shadow: 0 0 8px #ff6f8e; animation: blink 1.6s ease-in-out infinite; }

  /* Quiet, part of the brain: a hairline dropdown, not a floating control pill. */
  .voice-pick {
    display: inline-flex; align-items: center; gap: 7px; padding: 1px 1px 3px; border-radius: 0;
    background: transparent; border: 0; border-bottom: 1px solid rgba(190, 175, 255, .14);
    font-size: 10.5px; color: rgba(225, 220, 250, .55); letter-spacing: .05em;
    opacity: .78; transition: opacity .18s, border-color .18s;
  }
  .voice-pick:hover, .voice-pick:focus-within { opacity: 1; border-bottom-color: rgba(190, 175, 255, .38); }
  .voice-pick > span {
    font-size: 9px; letter-spacing: .14em; text-transform: uppercase; color: rgba(225, 220, 250, .42);
  }
  .voice-pick select {
    appearance: none; -webkit-appearance: none; background: transparent; border: 0; color: rgba(236, 232, 255, .84);
    font: inherit; font-size: 11.5px; letter-spacing: .01em; padding: 2px 17px 2px 2px; border-radius: 0; cursor: pointer;
    background-image: linear-gradient(45deg, transparent 50%, rgba(185, 169, 255, .65) 50%),
                      linear-gradient(135deg, rgba(185, 169, 255, .65) 50%, transparent 50%);
    background-position: calc(100% - 8px) 54%, calc(100% - 4px) 54%; background-size: 4px 4px; background-repeat: no-repeat;
  }
  .voice-pick select:focus-visible { outline: 1px solid rgba(185, 169, 255, .55); outline-offset: 2px; }
  .voice-pick option { background: #14121f; color: #ece9f6; }
  .brain-right { display: inline-flex; align-items: center; gap: 16px; }
  .quiet-pick {
    display: inline-flex; align-items: center; gap: 7px; padding: 1px 1px 3px; border: 0; border-radius: 0;
    background: transparent; border-bottom: 1px solid rgba(190, 175, 255, .14);
    font-size: 11.5px; color: rgba(236, 232, 255, .78); opacity: .78; transition: opacity .18s, border-color .18s;
  }
  .quiet-pick > span { font-size: 9px; letter-spacing: .14em; text-transform: uppercase; color: rgba(225, 220, 250, .42); }
  .quiet-pick:hover, .quiet-pick:focus-visible, .quiet-pick[aria-expanded="true"], .quiet-pick[aria-pressed="true"] {
    opacity: 1; border-bottom-color: rgba(190, 175, 255, .38);
  }
  .forms-panel {
    position: absolute; top: 44px; right: 16px; z-index: 5; width: min(420px, calc(100% - 32px));
    display: grid; gap: 10px; padding: 12px 14px; border-radius: 14px;
    background: rgba(17, 15, 30, .62); border: 1px solid rgba(190, 175, 255, .16);
    backdrop-filter: blur(16px) saturate(1.15);
    box-shadow: 0 18px 60px rgba(0, 0, 0, .5);
  }
  .forms-title { font-size: 9px; letter-spacing: .16em; text-transform: uppercase; color: rgba(225, 220, 250, .45); margin-bottom: 5px; }
  .forms-row { display: flex; flex-wrap: wrap; gap: 5px; }
  .form-chip {
    border: 1px solid rgba(190, 175, 255, .16); background: rgba(190, 175, 255, .05); color: rgba(236, 232, 255, .8);
    border-radius: 999px; padding: 3px 10px; font-size: 11px;
  }
  .form-chip:hover:not(:disabled), .form-chip:focus-visible { background: rgba(190, 175, 255, .14); color: #fff; }
  .form-chip[aria-pressed="true"] { border-color: rgba(185, 169, 255, .6); color: #fff; box-shadow: 0 0 12px rgba(185, 169, 255, .25); }
  .form-chip:disabled { opacity: .35; cursor: default; }
  .forms-word { display: flex; gap: 6px; }
  .forms-word input {
    flex: 1; min-width: 0; background: rgba(8, 7, 16, .4); border: 1px solid rgba(190, 175, 255, .14); border-radius: 8px;
    color: #ece9f6; padding: 4px 9px; font-size: 12px;
  }
  .forms-foot { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; font-size: 10.5px; color: rgba(225, 220, 250, .55); }
  .forms-foot label { display: inline-flex; align-items: center; gap: 6px; }
  .forms-foot select {
    background: transparent; color: rgba(236, 232, 255, .85); border: 0; border-bottom: 1px solid rgba(190, 175, 255, .2);
    font: inherit;
  }
  .forms-foot select option { background: #14121f; }

  .brain-cards {
    position: absolute; left: 50%; bottom: 170px; transform: translateX(-50%); display: grid; gap: 10px;
    width: min(440px, calc(100% - 32px));
  }
  .brain-card {
    background: rgba(18, 16, 30, .86); border: 1px solid rgba(255, 196, 107, .35); border-radius: 14px;
    padding: 14px 16px; backdrop-filter: blur(10px); box-shadow: 0 18px 60px rgba(0, 0, 0, .55);
  }
  .brain-card-title { font-weight: 650; font-size: 13px; color: #ffd79a; margin-bottom: 6px; }
  .brain-card-detail { max-height: 40vh; overflow: auto; white-space: pre-line; word-break: break-word; font-size: 12px; line-height: 1.5; color: #d9d4ef; }
  .brain-card-actions { display: flex; gap: 8px; margin-top: 12px; }
  .brain-card-actions .btn { flex: 1; justify-content: center; }

  .brain-dock {
    position: absolute; left: 0; right: 0; bottom: 20px; display: flex; flex-direction: column; align-items: center;
    gap: 8px; pointer-events: none;
  }
  .brain-dock > * { pointer-events: auto; }
  .brain-controls { display: flex; align-items: center; gap: 10px; }
  .brain-caption {
    min-height: 17px; font-size: 11.5px; letter-spacing: .04em; color: rgba(225, 220, 250, .58);
    text-shadow: 0 0 10px rgba(0, 0, 0, .9); text-align: center; max-width: min(560px, calc(100vw - 40px));
  }
  /* Borderless, low-key text controls that sit in the dark with the plexus. */
  .brain-pill {
    border: 0; background: transparent; color: rgba(225, 220, 250, .46);
    border-radius: 6px; padding: 4px 6px; font-size: 10.5px; letter-spacing: .08em;
    text-transform: lowercase; min-width: 0; opacity: .8;
    transition: color .18s, opacity .18s;
  }
  .brain-pill:hover, .brain-pill:focus-visible { color: rgba(245, 243, 255, .95); opacity: 1; }
  .brain-pill[aria-pressed="true"] { color: rgba(255, 215, 154, .85); }
  .brain-pill.barge-pill { border: 1px solid rgba(190, 175, 255, .14); padding: 4px 9px; }
  .brain-pill.barge-pill[aria-pressed="false"] { color: rgba(225, 220, 250, .5); }
  .brain-pill.barge-pill:disabled { opacity: .35; cursor: default; }
  .brain-pill.end { color: rgba(255, 180, 194, .48); }
  .brain-pill.end:hover, .brain-pill.end:focus-visible { color: rgba(255, 180, 194, .95); }

  .brain-orb {
    --lvl: 0; --c: 185, 169, 255;
    position: relative; width: 54px; height: 54px; border-radius: 50%; border: 1px solid rgba(var(--c), .26);
    background: radial-gradient(circle at 50% 40%, rgba(var(--c), .16), rgba(12, 10, 24, .72) 72%);
    color: rgb(var(--c)); display: grid; place-items: center; padding: 0;
    opacity: .82;
    box-shadow: 0 0 calc(10px + var(--lvl) * 32px) rgba(var(--c), calc(.16 + var(--lvl) * .42));
    transition: box-shadow .12s linear, border-color .3s, color .3s, transform .15s, opacity .18s;
  }
  .brain-orb:hover:not(:disabled) { transform: scale(1.04); opacity: 1; border-color: rgba(var(--c), .45); }
  .brain-orb:active:not(:disabled) { transform: scale(.97); }
  .brain-orb:disabled { opacity: .35; cursor: default; }
  .brain-orb[data-state="off"]:hover { opacity: 1; }
  .brain-orb svg { width: 22px; height: 22px; position: relative; z-index: 1; opacity: .9; }
  .orb-ring, .orb-glow { position: absolute; inset: -1px; border-radius: 50%; pointer-events: none; }
  .orb-ring { border: 1px solid rgba(var(--c), .34); transform: scale(calc(1 + var(--lvl) * .35)); opacity: calc(.12 + var(--lvl) * .65); transition: transform .08s linear; }
  .orb-glow { animation: breathe 6s ease-in-out infinite; box-shadow: 0 0 16px rgba(var(--c), .16); }
  .brain-orb[data-state="off"] .orb-ring { animation: halo 3.2s ease-out infinite; }
  .brain-orb[data-state="listening"], .brain-orb[data-state="hearing"] { --c: 140, 255, 200; }
  .brain-orb[data-state="transcribing"] { --c: 160, 240, 255; }
  .brain-orb[data-state="thinking"] { --c: 220, 205, 255; }
  .brain-orb[data-state="thinking"] .orb-ring { border-style: dashed; animation: spin 3s linear infinite; opacity: .8; }
  .brain-orb[data-state="speaking"] { --c: 255, 150, 235; }
  .brain-orb[data-state="speaking"] .orb-ring { animation: halo 1.2s ease-out infinite; }
  .brain-orb[data-state="muted"] { --c: 150, 146, 170; }
  .brain-orb[data-state="lost"], .brain-orb[data-state="reconnecting"] { --c: 255, 196, 107; }
  .brain-orb[data-state="connecting"] .orb-ring { border-style: dotted; animation: spin 2s linear infinite; }

  .legend-toggle {
    position: absolute; left: 16px; bottom: 22px; width: 26px; height: 26px; border-radius: 50%;
    border: 1px solid rgba(190, 175, 255, .22); background: rgba(20, 18, 34, .6); color: rgba(225, 220, 250, .7);
    font-size: 12px; padding: 0;
  }
  .legend-toggle:hover, .legend-toggle[aria-expanded="true"] { color: #fff; border-color: rgba(190, 175, 255, .5); }
  .brain-legend {
    position: absolute; left: 16px; bottom: 58px; width: 250px; padding: 12px 14px; border-radius: 12px;
    background: rgba(18, 16, 30, .86); border: 1px solid rgba(190, 175, 255, .18); backdrop-filter: blur(10px);
    font-size: 11.5px; color: #d9d4ef; display: grid; gap: 6px;
  }
  .brain-legend div { display: flex; align-items: center; gap: 9px; }
  .brain-legend span { width: 8px; height: 8px; border-radius: 50%; flex: 0 0 auto; }
  .brain-legend p { margin: 6px 0 0; color: rgba(225, 220, 250, .55); line-height: 1.45; font-size: 11px; }

  @keyframes breathe { 0%, 100% { opacity: .55; } 50% { opacity: 1; } }
  @keyframes halo { 0% { transform: scale(1); opacity: .7; } 100% { transform: scale(1.55); opacity: 0; } }
  @keyframes spin { to { transform: rotate(360deg); } }
  @keyframes blink { 0%, 100% { opacity: 1; } 50% { opacity: .35; } }
  @media (prefers-reduced-motion: reduce) {
    .orb-glow, .orb-ring, .engine-dot, .mic-live span { animation: none !important; }
  }
</style>
