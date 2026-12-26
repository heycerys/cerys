<script>
  // What the think tank would do about one question, and how it got there. The answers themselves are idea cards below it.
  let { ask, canDebate = false, onDebate = async () => {} } = $props();
  const answer = $derived(ask?.answer || {});
  const frame = $derived(ask?.frame || {});
  let error = $state("");
  async function debate() {
    error = "";
    try { await onDebate(); } catch (e) { error = e?.message || "The council couldn't start"; }
  }
</script>

<div class="card ask-answer">
  <p class="asked">{ask.question}</p>
  {#if ask.limits}<p class="fine faint">Limits: {ask.limits}</p>{/if}
  {#if answer.answer}
    <h3>What it would do</h3>
    <p class="would">{answer.answer}</p>
    {#if answer.next?.length}<ol>{#each answer.next as step}<li>{step}</li>{/each}</ol>{/if}
    <dl>
      {#if answer.basics?.length}<dt>Obvious, still right</dt><dd>{#each answer.basics as b}<div>{b}</div>{/each}</dd>{/if}
      {#if answer.plan_b}<dt>If that fails</dt><dd>{answer.plan_b}</dd>{/if}
      {#if answer.avoid?.length}<dt>Avoid</dt><dd>{#each answer.avoid as a}<div>{a}</div>{/each}</dd>{/if}
      {#if answer.find_out?.length}<dt>Find out first</dt><dd>{#each answer.find_out as q}<div>{q}</div>{/each}</dd>{/if}
      {#if answer.sure}<dt>How sure</dt><dd><span class="chip" class:good={answer.sure === "high"} class:warn={answer.sure === "low"}>{answer.sure}</span> {answer.sure_why || ""}</dd>{/if}
    </dl>
  {/if}
  <div class="scan-actions">
    <button class="btn sm" disabled={!canDebate} onclick={debate}>⚖ Let the council debate these</button>
  </div>
  {#if error}<div class="notice error" role="alert">{error}</div>{/if}
  <details>
    <summary class="faint">How it got there</summary>
    <dl>
      {#if frame.goal}<dt>What you want</dt><dd>{frame.goal}</dd>{/if}
      {#if frame.winning}<dt>Winning is</dt><dd>{frame.winning}</dd>{/if}
      {#if frame.strengths?.length}<dt>Going for you</dt><dd>{frame.strengths.join(" · ")}</dd>{/if}
      {#if frame.obvious?.length}<dt>Set aside as obvious</dt><dd>{frame.obvious.join(" · ")}</dd>{/if}
      {#if frame.assumptions?.length}<dt>Taken for granted</dt><dd>{frame.assumptions.join(" · ")}</dd>{/if}
      {#if frame.unknowns?.length}<dt>Not known</dt><dd>{frame.unknowns.join(" · ")}</dd>{/if}
      {#if ask.read?.length}<dt>Read here</dt><dd>{ask.read.join(" · ")}</dd>{/if}
      <dt>Searches you sent</dt><dd>{ask.searches?.length ? ask.searches.join(" · ") : "None: nothing left this computer."}</dd>
      {#if ask.facts?.length}<dt>Facts it took</dt><dd>{#each ask.facts as f}<div>{f.fact}</div>{/each}</dd>{/if}
    </dl>
  </details>
</div>

<style>
  .ask-answer { display:flex; flex-direction:column; gap:8px; }
  .asked { white-space:pre-wrap; color:var(--ink-muted); margin:0; font-size:12.5px; border-left:2px solid var(--line-strong); padding-left:10px; }
  .would { font-size:13.5px; line-height:1.6; margin:0; }
  h3 { margin:4px 0 0; }
  ol { margin:0; padding-left:20px; font-size:12.5px; line-height:1.6; }
  dl { display:grid; grid-template-columns:130px minmax(0,1fr); gap:6px 12px; margin:4px 0; font-size:12.5px; line-height:1.5; }
  dt { color:var(--ink-faint); font-size:11px; padding-top:2px; }
  dd { margin:0; color:var(--ink-muted); }
  .fine { font-size:11px; margin:0; }
  .chip { text-transform:none; }
</style>
