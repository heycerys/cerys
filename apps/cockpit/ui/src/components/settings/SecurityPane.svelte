<script>
  // Privacy and security: the password, auto-lock, encryption and the network log. A password leaves this form once,
  // on Save, and its fields are emptied whatever the answer was.
  let {
    info,
    onSet,
    onCommand,
    onLock = () => {},
    onUnlocked = () => {},
  } = $props();

  let old = $state("");
  let fresh = $state("");
  let again = $state("");
  let dataPassword = $state("");
  let askData = $state(false);
  let busy = $state(false);
  let message = $state("");
  let error = $state("");

  let log = $state(null);
  let logError = $state("");

  const security = $derived(info.security);
  const tooShort = $derived(fresh.length > 0 && new TextEncoder().encode(fresh).length < security.min_password);
  const differs = $derived(again.length > 0 && again !== fresh);
  const ready = $derived(old && fresh && again === fresh && !tooShort && (!askData || dataPassword) && !busy);

  $effect(() => { loadLog(); });

  async function loadLog() {
    try {
      log = await onCommand({ type: "egress", days: 30 });
      logError = log?.available === false ? log.error : "";
    } catch (e) {
      logError = e?.message || "Couldn't read the network log";
    }
  }

  async function change(event) {
    event.preventDefault();
    if (!ready) return;
    busy = true;
    let keep = false;
    message = "";
    error = "";
    const request = { type: "settings_password", old, new: fresh };
    if (askData) request.data_password = dataPassword;
    try {
      const answer = await onCommand(request);
      if (answer.need_data_password) {
        askData = true;
        error = "Your encrypted data has a different password. Enter it too, and both become the new one.";
        keep = true;                             // the only answer that keeps what was typed: one field is missing
        return;
      }
      askData = false;
      message = security.state === "none" ? "Password changed." : "Password changed, for your login and your encrypted data.";
      onUnlocked();
    } catch (e) {
      error = e?.message || "The password was not changed";
    } finally {
      busy = false;
      if (!keep) old = fresh = again = dataPassword = "";
    }
  }

  async function clearLog() {
    if (!window.confirm("Delete the network log?\n\nThis removes the list of what left this computer. It can't be undone.")) return;
    try {
      await onCommand({ type: "settings_egress_clear", confirm: true });
      await loadLog();
    } catch (e) {
      logError = e?.message || "The network log was not deleted";
    }
  }
</script>

<div class="scan-card">
  <div class="scan-card-head">
    <div class="grow"><h2>Locking</h2>
      <p class="fine faint">Cerys Desktop locks itself when you haven't touched it for this long. Tabs that refresh by themselves don't
        count. An answer that is still being written does. A Think Tank run and other long runs go on while Cerys Desktop is
        locked; "Lock now" stops them.</p></div>
    <button class="btn sm" onclick={onLock}>Lock now</button>
  </div>
  <div class="scan-form">
    <label class="scan-field"><span>Lock after</span>
      <select id="set-autolock" value={info.prefs.autolock_min}
              onchange={(e) => onSet({ autolock_min: Number(e.currentTarget.value) })}>
        {#each info.choices.autolock as minutes}<option value={minutes}>{minutes === 60 ? "1 hour" : `${minutes} minutes`}</option>{/each}
      </select></label>
  </div>
</div>

<form class="scan-card" onsubmit={change}>
  <div class="scan-card-head"><div class="grow"><h2>Login password</h2>
    <p class="fine faint">{security.state === "none"
      ? "Opens Cerys Desktop on this computer. There is no recovery, so keep it somewhere safe."
      : "Opens Cerys Desktop and your encrypted data. Both change together. There is no recovery, so keep it somewhere safe."}</p></div></div>
  <div class="scan-form">
    <label class="scan-field"><span>Current password</span>
      <input id="set-old" type="password" bind:value={old} autocomplete="current-password"></label>
    {#if askData}
      <label class="scan-field"><span>Password of your encrypted data</span>
        <input id="set-data" type="password" bind:value={dataPassword} autocomplete="off"></label>
    {:else}<span></span>{/if}
    <label class="scan-field"><span>New password <span class="fine">· at least {security.min_password} characters</span></span>
      <input id="set-new" type="password" bind:value={fresh} autocomplete="new-password"></label>
    <label class="scan-field"><span>New password again</span>
      <input id="set-again" type="password" bind:value={again} autocomplete="new-password"></label>
  </div>
  <div class="scan-actions after">
    <button class="btn primary" type="submit" disabled={!ready}>{busy ? "Changing…" : "Change password"}</button>
    {#if tooShort}<span class="faint small">Too short.</span>{:else if differs}<span class="faint small">The two don't match.</span>{/if}
    {#if message}<span class="chip good">{message}</span>{/if}
  </div>
  {#if error}<div class="notice error" role="alert">{error}</div>{/if}
</form>

<div class="scan-card">
  <div class="scan-card-head">
    <div class="grow"><h2>Encryption</h2>
      {#if security.state === "none"}
        <p class="fine faint">Your calendar, notes and logs can only be opened by your account, but they are plain text on the disk.
          To encrypt them, run <code>cerys-desktop state init</code> in a terminal and use your login password.</p>
      {:else if security.state === "locked"}
        <p class="fine faint">Your data is encrypted and locked. Use the bar at the top of the window to unlock it.</p>
      {:else}
        <p class="fine faint">Your data is encrypted on the disk. It is open now, and locks together with Cerys Desktop.</p>
      {/if}</div>
    <span class="chip" class:good={security.state === "unlocked"} class:warn={security.state !== "unlocked"}>
      {security.state === "none" ? "off" : security.state === "locked" ? "on · locked" : "on"}</span>
  </div>
</div>

<div class="scan-card">
  <div class="scan-card-head">
    <div class="grow"><h2>Network log</h2>
      <p class="fine faint">Where Cerys Desktop sent something, when and how much; never what. Kept for 30 days, on this computer.</p></div>
    <button class="btn sm danger" onclick={clearLog} disabled={!log || (!log.count && !log.missed)}>Delete the log</button>
  </div>
  {#if logError}
    <div class="notice">{logError}</div>
  {:else if log}
    <p class="small muted">{log.count} {log.count === 1 ? "request" : "requests"} in the last 30 days{log.missed ? `, and ${log.missed} not recorded because the data was locked` : ""}.</p>
    {#if log.destinations?.length}
      <div class="table-wrap"><table><thead><tr><th>Where</th><th>Requests</th></tr></thead><tbody>
        {#each log.destinations as row}<tr class="still"><td class="mono">{row.destination}</td><td>{row.count}</td></tr>{/each}
      </tbody></table></div>
    {/if}
  {/if}
</div>

<style>
  .fine { font-size:11px; line-height:1.5; margin:4px 0 0; }
  .small { font-size:11.5px; margin:0 0 8px; }
  .scan-actions .small { margin:0; }
  .after { margin-top:12px; }
  .notice { margin:10px 0 0; }
  .notice.error { border-left-color:var(--crit); color:var(--crit); }
  .still td { cursor:default; }
  code { font-size:11px; color:var(--mint); }
</style>
