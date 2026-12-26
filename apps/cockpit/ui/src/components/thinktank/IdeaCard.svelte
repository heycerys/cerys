<script>
  // One think-tank idea: the pitch, its scores, what the critic found, its evidence and your feedback.
  // Web addresses are shown as text you can copy, never as links: opening one is your call, in your browser.
  import { relativeTime } from "../../lib/format.js";
  import { ctx, copyText, askCerys, deleteItem } from "../../lib/contextmenu.js";

  let {
    idea,
    criteria = null,
    open = false,
    showRun = false,
    onFeedback = async () => ({}),
    onConvene = null,
    onOpenCouncil = null,
  } = $props();

  const SCORE_LABELS = {
    buildability: "Buildability", timing: "Timing", newness: "Newness",
    competition: "Competition", market_size: "Market size", helps_people: "Helps people",
  };
  const PERSONAS = { engineer: "Engineer", investor: "Investor", contrarian: "Contrarian", insider: "Insider", wildcard: "Wildcard",
    strip: "Stripped down", invert: "Turned round", borrow: "Borrowed", rules: "Changed the game", solid: "Done right", inside: "Knows the trade",
    small: "Small and odd", sides: "Every side", joined: "Two joined" };
  const VERDICT_LABELS = { adopt: "Adopt", amend: "Adopt with changes", kill: "Kill" };
  const VERDICT_TONES = { adopt: "good", amend: "warn", kill: "crit" };

  let expanded = $state(false);
  let rating = $state(0);
  let notes = $state("");
  let saving = $state(false);
  let saveError = $state("");
  let feedback = $state([]);
  let copied = $state("");

  $effect(() => { expanded = open; });
  $effect(() => { feedback = idea?.feedback || []; });

  const critic = $derived(idea?.critic || {});
  const competitors = $derived((critic.competitors || []).filter((c) => c && (c.name || c.url)));
  const reasons = $derived((critic.failure_reasons || []).filter(Boolean));
  const more = $derived(idea?.details || {});          // an answer to a question (think-tank's ask.py) has steps, a risk and its own criteria
  const labels = $derived({ ...SCORE_LABELS, ...Object.fromEntries((criteria || []).map((c) => [c.key, c.name])) });
  const scores = $derived(Object.entries(idea?.scores || {}).filter(([key]) => labels[key] || more.ask));
  const total = $derived(typeof idea?.total_score === "number" ? idea.total_score : null);
  const council = $derived(idea?.council || null);

  function domain(url) {
    try { return new URL(url).hostname.replace(/^www\./, ""); } catch { return ""; }
  }

  async function copy(url) {
    try {
      await navigator.clipboard.writeText(url);
      copied = url;
      setTimeout(() => { if (copied === url) copied = ""; }, 1400);
    } catch { /* no clipboard here: the address is in the tooltip */ }
  }

  async function convene() {
    if (!onConvene) return;
    try {
      await onConvene(idea);
    } catch (error) {
      saveError = error?.message || "The council couldn't start";
    }
  }

  const ideaMenu = () => ({
    title: `Idea · ${idea?.title || ""}`,
    items: [
      { label: expanded ? "Collapse" : "Expand", run: () => { expanded = !expanded; } },
      { label: "Rate and save", items: [1, 2, 3, 4, 5].map((n) => ({ label: `${"★".repeat(n)}  ${n} of 5`,
        disabled: saving, run: () => { expanded = true; rating = n; save(); } })) },
      onConvene ? { label: "Convene the council", run: () => { convene(); } } : null,
      council && onOpenCouncil ? { label: "Open its council", run: () => onOpenCouncil(council.id) } : null,
      { separator: true },
      { label: "Copy title", run: () => copyText(idea?.title || "") },
      idea?.problem || idea?.solution ? { label: "Copy problem and solution",
        run: () => copyText([idea.problem, idea.solution].filter(Boolean).join("\n\n")) } : null,
      { label: "Ask Cerys about this idea", run: () => askCerys(`Think Tank idea: ${idea?.title || ""}\nProblem: ${idea?.problem || "—"}\nSolution: ${idea?.solution || "—"}${total !== null ? `\nScore ${total}` : ""}`) },
      { separator: true },
      deleteItem("thinktank_idea", idea?.id, { label: "Delete idea…", name: `the idea “${idea?.title || "untitled"}”`,
        detail: feedback.length ? "Your rating and notes on it go too." : "" }),
    ],
  });

  async function save() {
    if (!rating && !notes.trim()) { saveError = "Pick a rating or write a note."; return; }
    saving = true;
    saveError = "";
    try {
      const res = await onFeedback(idea.id, rating || null, notes.trim());
      if (res?.all_feedback) feedback = res.all_feedback;
      rating = 0;
      notes = "";
    } catch (error) {
      saveError = error?.message || "Couldn't save the feedback";
    } finally {
      saving = false;
    }
  }
</script>

<article class="tt-idea" class:cut={idea.status === "cut"} use:ctx={ideaMenu}>
  <button class="tt-idea-head" onclick={() => { expanded = !expanded; }} aria-expanded={expanded}>
    <span class="tt-rank">{idea.status === "cut" ? "✕" : idea.rank ? `#${idea.rank}` : "·"}</span>
    <span class="tt-idea-title">{idea.title || "Untitled idea"}</span>
    <span class="tt-idea-meta">
      {#if idea.persona}<span class="chip">{PERSONAS[idea.persona] || idea.persona}</span>{/if}
      <span class="chip" class:good={idea.status === "top"} class:accent={idea.status === "survivor"}
            class:crit={idea.status === "cut"}>{idea.status || "idea"}</span>
      {#if total !== null}<span class="tt-score mono">{total.toFixed(1)}</span>{/if}
      <span class="tt-chev">{expanded ? "▾" : "▸"}</span>
    </span>
  </button>
  {#if showRun && idea.run_industry}
    <div class="tt-idea-run faint">{idea.run_industry} · {relativeTime(idea.run_started_at)}</div>
  {/if}
  {#if !expanded && (more.ask ? idea.solution : idea.problem)}
    <p class="tt-idea-line muted">{more.ask ? idea.solution : idea.problem}</p>
  {/if}

  {#if council || onConvene}
    <div class="tt-idea-council">
      {#if council}
        <span class="chip {VERDICT_TONES[council.verdict] || ''}" title={council.headline || ""}>
          council: {VERDICT_LABELS[council.verdict] || council.verdict}
        </span>
        {#if council.headline}<span class="tt-idea-council-note faint">{council.headline}</span>{/if}
        {#if council.verdict === "kill" && council.passed_because}
          <span class="tt-idea-council-note faint">Why we passed: {council.passed_because}</span>
        {/if}
        {#if onOpenCouncil}
          <button class="btn sm ghost tt-council-open" onclick={(event) => { event.stopPropagation(); onOpenCouncil(council.id); }}>
            View council</button>
        {/if}
      {/if}
      {#if onConvene}
        <button class="btn sm tt-council-convene" onclick={(event) => { event.stopPropagation(); convene(); }}>
          ⚖ Convene the council</button>
      {/if}
    </div>
  {/if}

  {#if expanded}
    <div class="tt-idea-body">
      <dl class="tt-pitch">
        {#if more.ask}
          <dt>What to do</dt><dd>{idea.solution}</dd>
          {#if idea.problem}<dt>Why it works</dt><dd>{idea.problem}</dd>{/if}
          {#if more.steps?.length}<dt>Steps</dt><dd><ol class="tt-steps">{#each more.steps as step}<li>{step}</li>{/each}</ol></dd>
          {:else if more.first_step}<dt>First step</dt><dd>{more.first_step}</dd>{/if}
          {#if more.risk}<dt>Biggest risk</dt><dd>{more.risk}</dd>{/if}
          {#if more.stop_if}<dt>Drop it if</dt><dd>{more.stop_if}</dd>{/if}
          {#if more.check?.length}<dt>Check first</dt><dd>{more.check.join(" · ")}</dd>{/if}
          {#if more.angle}<dt>Seen by</dt><dd>{more.angle}</dd>{/if}
        {:else if idea.problem}<dt>Problem</dt><dd>{idea.problem}</dd>{/if}
        {#if idea.who_has_it}<dt>Who has it</dt><dd>{idea.who_has_it}</dd>{/if}
        {#if idea.solution && !more.ask}<dt>Solution</dt><dd>{idea.solution}</dd>{/if}
        {#if more.changed}<dt>Changed after the critic</dt><dd>{more.changed}</dd>{/if}
        {#if more.first_step && !more.ask}<dt>First step</dt><dd>{more.first_step}</dd>{/if}
        {#if idea.software_angle}<dt>Software angle</dt><dd>{idea.software_angle}</dd>{/if}
        {#if idea.why_now}<dt>Why now</dt><dd>{idea.why_now}</dd>{/if}
        {#if idea.rationale}<dt>Judge</dt><dd>{idea.rationale}</dd>{/if}
      </dl>

      {#if scores.length}
        <div class="tt-scores">
          {#each scores as [key, value]}
            <div class="tt-score-row">
              <span>{labels[key] || key.replaceAll("_", " ")}</span>
              <div class="meter"><i style={`width:${Math.max(0, Math.min(10, Number(value) || 0)) * 10}%`}></i></div>
              <span class="mono">{(Number(value) || 0).toFixed(1)}</span>
            </div>
          {/each}
        </div>
      {/if}

      {#if critic.verdict || competitors.length || reasons.length || critic.notes}
        <div class="tt-critic">
          <div class="tt-sub">
            Critic
            {#if critic.verdict}<span class="chip" class:good={critic.verdict === "keep"}
                                       class:crit={critic.verdict === "drop"}>{critic.verdict}</span>{/if}
            {#if critic.competition_level}<span class="chip">competition {critic.competition_level}</span>{/if}
          </div>
          {#if critic.notes}<p class="muted">{critic.notes}</p>{/if}
          {#if critic.wrong}<p class="muted">Wrong: {critic.wrong}</p>{/if}
          {#if critic.exists}<p class="muted">Exists already (from memory, not checked): {critic.exists}</p>{/if}
          {#if reasons.length}
            <ul class="tt-list">{#each reasons as r}<li>{r}</li>{/each}</ul>
          {/if}
          {#if competitors.length}
            <div class="tt-sub faint">Competitors it found</div>
            {#each competitors as c}
              <div class="tt-link-row">
                <span>{c.name || domain(c.url)}</span>
                {#if c.note}<span class="faint">· {c.note}</span>{/if}
                {#if c.url}
                  <button class="tt-copy mono" title={c.url} onclick={() => copy(c.url)}>
                    {copied === c.url ? "copied" : domain(c.url) || "address"}
                  </button>
                {/if}
              </div>
            {/each}
          {/if}
        </div>
      {/if}

      {#if idea.evidence?.length}
        <div class="tt-sub faint">Evidence</div>
        {#each idea.evidence as ev}
          <div class="tt-link-row">
            <span class="mono faint">{ev.signal_id || ev.id}</span>
            <span>{ev.title || "signal"}</span>
            {#if ev.url}
              <button class="tt-copy mono" title={ev.url} onclick={() => copy(ev.url)}>
                {copied === ev.url ? "copied" : domain(ev.url) || "address"}
              </button>
            {/if}
          </div>
        {/each}
      {/if}

      <div class="tt-feedback">
        <div class="tt-sub faint">Your feedback</div>
        <div class="tt-feedback-row">
          <div class="tt-stars" role="radiogroup" aria-label="Rating">
            {#each [1, 2, 3, 4, 5] as n}
              <button class="tt-star" class:on={rating >= n} role="radio" aria-checked={rating === n}
                      aria-label={`${n} of 5`} onclick={() => { rating = rating === n ? 0 : n; }}>★</button>
            {/each}
          </div>
          <input class="tt-input" bind:value={notes} maxlength="1000" placeholder="A note for later (optional)"
                 onkeydown={(event) => { if (event.key === "Enter") save(); }}>
          <button class="btn sm" onclick={save} disabled={saving}>{saving ? "Saving…" : "Save"}</button>
        </div>
        {#if saveError}<div class="notice error">{saveError}</div>{/if}
        {#each feedback.slice(0, 3) as fb}
          <div class="tt-fb faint">
            {#if fb.rating}<span class="tt-fb-stars">{"★".repeat(fb.rating)}</span>{/if}
            {#if fb.notes}<span>{fb.notes}</span>{/if}
            <span class="tt-fb-when">{relativeTime(fb.created_at)}</span>
          </div>
        {/each}
      </div>
    </div>
  {/if}
</article>

<style>
  .notice.error { border-left-color:var(--crit); color:var(--crit); }
  .tt-sub .chip { text-transform:none; letter-spacing:.04em; font-weight:400; }
  .tt-idea { border:1px solid var(--line); background:var(--raised); border-radius:12px; padding:4px 6px 8px; }
  .tt-idea.cut { opacity:.78; background:var(--base); }
  .tt-idea-head { width:100%; display:flex; align-items:center; gap:10px; border:0; background:transparent;
    padding:8px 8px 4px; text-align:left; color:var(--ink); }
  .tt-rank { width:26px; color:var(--accent); font-weight:650; font-size:12px; flex:0 0 auto; }
  .tt-idea-title { font-weight:600; font-size:13.5px; min-width:0; }
  .tt-idea-meta { margin-left:auto; display:flex; align-items:center; gap:6px; flex:0 0 auto; }
  .tt-score { font-size:13px; color:var(--ink); min-width:30px; text-align:right; }
  .tt-chev { color:var(--ink-ghost); font-size:10px; width:10px; }
  .tt-idea-run { padding:0 8px 0 44px; font-size:10.5px; }
  .tt-idea-council { display:flex; align-items:center; gap:6px; flex-wrap:wrap; padding:2px 8px 2px 44px; }
  .tt-idea-council .chip { text-transform:none; letter-spacing:.02em; }
  .tt-idea-council-note { font-size:10.5px; line-height:1.4; }
  .tt-council-convene { margin-left:auto; }
  .tt-council-open { padding:2px 5px; font-size:10.5px; }
  .tt-idea-line { margin:2px 8px 0 44px; font-size:12px; line-height:1.5; display:-webkit-box; -webkit-line-clamp:2;
    line-clamp:2; -webkit-box-orient:vertical; overflow:hidden; }
  .tt-idea-body { padding:6px 8px 4px 44px; display:flex; flex-direction:column; gap:12px; }
  .tt-pitch { display:grid; grid-template-columns:118px minmax(0,1fr); gap:6px 12px; margin:0; font-size:12.5px; }
  .tt-pitch dt { color:var(--ink-faint); font-size:10.5px; letter-spacing:.08em; text-transform:uppercase; padding-top:2px; }
  .tt-pitch dd { margin:0; color:var(--ink-muted); line-height:1.55; }
  .tt-scores { display:grid; grid-template-columns:repeat(auto-fill, minmax(210px, 1fr)); gap:6px 18px; }
  .tt-score-row { display:grid; grid-template-columns:96px minmax(0,1fr) 30px; align-items:center; gap:8px;
    font-size:11.5px; color:var(--ink-muted); }
  .tt-score-row .meter { margin-top:0; }
  .tt-score-row .mono { text-align:right; color:var(--ink); }
  .tt-critic { border-left:2px solid var(--line-strong); padding-left:11px; display:flex; flex-direction:column; gap:6px; }
  .tt-critic p { margin:0; font-size:12px; line-height:1.55; }
  .tt-sub { display:flex; align-items:center; gap:7px; font-size:10.5px; letter-spacing:.1em; text-transform:uppercase;
    color:var(--ink-faint); font-weight:650; }
  .tt-steps { margin:0; padding-left:18px; }
  .tt-list { margin:0; padding-left:18px; color:var(--ink-muted); font-size:12px; }
  .tt-link-row { display:flex; align-items:center; gap:7px; font-size:12px; color:var(--ink-muted); flex-wrap:wrap; }
  .tt-copy { border:1px solid var(--line); background:var(--base); color:var(--ink-faint); border-radius:6px;
    padding:1px 7px; font-size:10.5px; }
  .tt-copy:hover { color:var(--silk); border-color:var(--line-strong); }
  .tt-feedback { border-top:1px solid var(--line); padding-top:10px; display:flex; flex-direction:column; gap:7px; }
  .tt-feedback-row { display:flex; align-items:center; gap:8px; flex-wrap:wrap; }
  .tt-stars { display:flex; gap:1px; }
  .tt-star { border:0; background:transparent; color:var(--ink-ghost); font-size:16px; padding:0 2px; line-height:1; }
  .tt-star.on { color:var(--amber); }
  .tt-input { flex:1; min-width:180px; padding:6px 9px; border-radius:7px; border:1px solid var(--line-strong);
    background:var(--base); color:var(--ink); outline:none; font-size:12px; }
  .tt-input:focus { border-color:var(--silk); }
  .tt-fb { display:flex; gap:8px; font-size:11.5px; }
  .tt-fb-stars { color:var(--amber); }
  .tt-fb-when { margin-left:auto; color:var(--ink-ghost); font-size:10.5px; }
</style>
