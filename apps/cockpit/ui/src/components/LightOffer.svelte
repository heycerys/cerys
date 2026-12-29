<script>
  // After the first test of a model that reads slowly on this computer: light mode, yes or no (scripts/reading.py, slots_control.py).
  // It is asked once. The Model tab changes it later.
  let { info = null, onAnswer = async () => {} } = $props();

  const ask = $derived(info?.job?.running ? null : info?.job?.light || null);
  let sending = $state(false);

  async function answer(light) {
    sending = true;
    try { await onAnswer({ type: "care_pref", name: ask.name, light }); }
    finally { sending = false; }
  }
</script>

{#if ask}
  <div class="scan-card light-offer" role="region" aria-label="Light mode">
    <div class="scan-card-head">
      <div class="grow">
        <h2>Use light mode with {ask.title}?</h2>
        <p>{ask.text}</p>
        <p class="fine faint">You can change it at any time in the Model tab, or with /model light on and off.</p>
      </div>
      <button class="btn sm primary" disabled={sending} onclick={() => answer(true)}>Use light mode</button>
      <button class="btn sm" disabled={sending} onclick={() => answer(false)}>Keep all tools</button>
    </div>
  </div>
{/if}

<style>
  .light-offer { border-color:color-mix(in srgb, var(--silk) 45%, var(--line)); margin-bottom:16px; }
  p { font-size:12.5px; line-height:1.55; margin:5px 0 0; overflow-wrap:anywhere; }
  .fine { font-size:11px; }
</style>
