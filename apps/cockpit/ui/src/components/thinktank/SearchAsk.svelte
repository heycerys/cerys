<script>
  // Before the think tank searches anything: the exact words, to send, change or refuse (think-tank's privacy.py enforces it).
  let { request, onSearch = async () => {} } = $props();

  let rows = $state([]);
  let seen = 0;
  let busy = $state(false);
  let error = $state("");

  $effect(() => {
    if (request && request.id !== seen) {
      seen = request.id;
      rows = (request.searches || []).map((s) => ({ q: s.q, flags: s.flags || [], on: !(s.flags || []).length }));
      error = "";
    }
  });
  const chosen = $derived(rows.filter((r) => r.on && r.q.trim().length > 2).map((r) => r.q.trim()));

  async function answer(queries) {
    busy = true;
    error = "";
    try { await onSearch(request.id, queries); } catch (e) { error = e?.message || "That didn't work"; } finally { busy = false; }
  }
</script>

<div class="ask-search" role="group" aria-label="Searches that need your yes">
  <strong>May it search the web for this?</strong>
  <p class="fine faint">{request.why}. A search engine gets these words and this computer's internet address, nothing else. Change them, untick them, or go on without.</p>
  {#each rows as row, n}
    <div class="ask-row">
      <input type="checkbox" bind:checked={row.on} aria-label={`Send search ${n + 1}`}>
      <input class="input" bind:value={row.q} maxlength="160" aria-label={`Search ${n + 1}`} spellcheck="false">
      {#if row.flags.length}<span class="chip warn" title="Unticked because it may say something about you">personal? {row.flags.join(", ")}</span>{/if}
    </div>
  {/each}
  <div class="scan-actions">
    <button class="btn primary sm" disabled={busy || !chosen.length} onclick={() => answer(chosen)}>Send {chosen.length === 1 ? "this one" : `these ${chosen.length}`}</button>
    <button class="btn sm" disabled={busy} onclick={() => answer([])}>No searches: think without the web</button>
  </div>
  {#if error}<div class="notice error" role="alert">{error}</div>{/if}
</div>

<style>
  .ask-search { border:1px solid color-mix(in srgb, var(--amber) 45%, var(--line)); border-radius:10px; padding:11px 13px; margin:10px 0; }
  .ask-row { display:flex; align-items:center; gap:8px; margin:6px 0; }
  .ask-row .input { flex:1; min-width:0; padding:8px 10px; border-radius:8px; border:1px solid var(--line-strong); background:var(--base); color:var(--ink);
    outline:none; font:inherit; font-size:12.5px; }
  .ask-row .input:focus { border-color:var(--silk); }
  .fine { font-size:11px; line-height:1.5; margin:4px 0 6px; }
  .chip { text-transform:none; }
</style>
