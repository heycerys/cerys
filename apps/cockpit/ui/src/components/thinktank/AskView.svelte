<script>
  // Ask the think tank anything, or give it a situation to get out of. On this computer's models only.
  let { busy = false, elsewhere = null, demo = false, onAsk = async () => {} } = $props();

  let question = $state("");
  let kind = $state("auto");
  let limits = $state("");
  let aboutApp = $state("auto");
  let debate = $state(false);
  let starting = $state(false);
  let error = $state("");

  const KINDS = [["auto", "Let it decide"], ["ideas", "Give me ideas"], ["scenario", "Get me out of this"]];
  const STARTS = [
    ["About Cerys Desktop", "What should Cerys Desktop get next that no other assistant has? Something I'd use every day."],
    ["About the think tank", "Where do you, the think tank, give me weak ideas, and what would make you better at it?"],
    ["A niche", "How could a beekeeper on a windy island bring hives through the winter without buying anything?"],
    ["A situation", "I promised two people the same weekend and both think they are the only one. How do I come out of it without losing either?"],
  ];

  async function ask() {
    starting = true;
    error = "";
    try {
      await onAsk({ question: question.trim(), kind, limits: limits.trim(), debate, ...(aboutApp === "auto" ? {} : { about_app: aboutApp === "yes" }) });
      question = "";
      limits = "";
    } catch (e) { error = e?.message || "It couldn't start"; } finally { starting = false; }
  }
</script>

<div class="scan-card ask">
  <div class="scan-card-head"><div class="grow"><h2>Ask</h2>
    <p class="fine faint">Any subject, however niche, or a situation to get out of or win. It doesn't have to make money. It takes some minutes. Your words stay on this computer,
      and it shows you any web search before it goes out.{demo ? " This is the demo." : ""}</p></div></div>
  <textarea class="input" bind:value={question} rows="5" maxlength="6000" disabled={busy} aria-label="Your question"
            placeholder="What is going on, what do you want, and what have you tried?"
            onkeydown={(e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && question.trim().length > 7 && !busy) ask(); }}></textarea>
  <div class="chips starts">{#each STARTS as [label, text]}<button class="chip" disabled={busy} title={text} onclick={() => { question = text; }}>{label}</button>{/each}</div>
  <input class="input" bind:value={limits} maxlength="1000" disabled={busy} aria-label="Limits" placeholder="Limits it must respect (optional): no money, not before Friday, nobody may know…">
  <div class="ask-opts">
    <select class="input" bind:value={kind} disabled={busy} aria-label="Kind">{#each KINDS as [id, label]}<option value={id}>{label}</option>{/each}</select>
    <select class="input" bind:value={aboutApp} disabled={busy} aria-label="Knows about Cerys Desktop" title="It can read Cerys Desktop's own documents first">
      <option value="auto">Cerys Desktop: when I mention it</option><option value="yes">Cerys Desktop: read up on it first</option><option value="no">Cerys Desktop: leave it out</option></select>
    <label><input type="checkbox" bind:checked={debate} disabled={busy}> Then let the council debate the best ones</label>
    <span class="spacer"></span>
    <button class="btn primary" onclick={ask} disabled={busy || starting || question.trim().length < 8 || !!elsewhere}>{starting ? "Starting…" : busy ? "Busy…" : "Ask"}</button>
  </div>
  {#if error}<div class="notice error" role="alert">{error}</div>{/if}
  {#if elsewhere}<div class="notice">It is busy in {elsewhere.where || "another window"}. One at a time.</div>{/if}
</div>

<style>
  .ask { display:flex; flex-direction:column; gap:9px; }
  .input { width:100%; padding:8px 10px; border-radius:8px; border:1px solid var(--line-strong); background:var(--base); color:var(--ink);
    outline:none; font:inherit; font-size:12.5px; }
  .input:focus { border-color:var(--silk); }
  .input:disabled { opacity:.55; }
  textarea { resize:vertical; line-height:1.5; }
  select.input { width:auto; }
  .ask-opts { display:flex; align-items:center; gap:9px; flex-wrap:wrap; }
  .ask-opts label { font-size:12px; color:var(--ink-muted); display:flex; align-items:center; gap:6px; }
  .fine { font-size:11px; line-height:1.5; margin:4px 0 0; }
  .starts .chip { text-transform:none; }
</style>
