<script>
  import { onMount } from "svelte";
  import Mark from "./Mark.svelte";

  let { onLogin, error = "", busy = false } = $props();
  let password = $state("");
  let localError = $state("");
  let inputEl = $state(null);

  onMount(() => inputEl?.focus());

  async function submit(event) {
    event.preventDefault();
    localError = "";
    if (!password) {
      localError = "Password required.";
      return;
    }
    try {
      await onLogin(password);
      password = "";
    } catch (err) {
      localError = err?.message || "login failed";
    }
  }
</script>

<div class="login">
  <form class="login-card" onsubmit={submit}>
    <div class="mark" aria-hidden="true"><Mark /></div>
    <h1>Cerys Desktop</h1>
    <p>Unlock the local session, and your encrypted data if it has the same password.</p>
    <label for="password">Password</label>
    <input id="password" type="password" autocomplete="current-password"
           bind:this={inputEl} bind:value={password} disabled={busy}>
    <button class="btn primary" type="submit" disabled={busy}>
      {busy ? "Unlocking…" : "Unlock"}
    </button>
    {#if localError || error}
      <p class="error">{localError || error}</p>
    {/if}
    <p class="fine">Local only · no telemetry · owner-only state</p>
  </form>
</div>
