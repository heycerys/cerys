<script>
  // Shown after a login whose password does not open the encrypted data (ADR-0030). The password goes to the typed
  // `state_unlock` command and is dropped here either way.
  let { onUnlock } = $props();
  let password = $state("");
  let error = $state("");
  let busy = $state(false);

  async function submit(event) {
    event.preventDefault();
    if (!password || busy) return;
    const value = password;
    password = "";
    busy = true;
    error = "";
    try {
      await onUnlock(value);
    } catch (err) {
      error = err?.message || "could not unlock";
    } finally {
      busy = false;
    }
  }
</script>

<form class="unlock-data" onsubmit={submit}>
  <label for="state-password">Unlock your data</label>
  <span class="why">It is encrypted with a different password than your login.</span>
  <input id="state-password" type="password" autocomplete="off" placeholder="Data password"
         bind:value={password} disabled={busy}>
  <button class="btn sm primary" type="submit" disabled={busy || !password}>{busy ? "Unlocking…" : "Unlock"}</button>
  {#if error}<span class="error" role="alert">{error}</span>{/if}
</form>

<style>
  .unlock-data { display:flex; flex-wrap:wrap; align-items:center; gap:8px 12px; padding:8px 18px; border-bottom:1px solid var(--line); font-size:12.5px; }
  .unlock-data label { font-weight:600; }
  .why { color:var(--ink-faint); }
  .unlock-data input { width:220px; padding:5px 9px; border:1px solid var(--line); border-radius:6px; background:var(--base); color:var(--ink); font:inherit; }
  .unlock-data input:focus-visible { outline:2px solid var(--accent); outline-offset:1px; }
  .error { color:var(--crit); }
</style>
