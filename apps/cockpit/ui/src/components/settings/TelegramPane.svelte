<script>
  // Cerys on Telegram (ADR-0040, telegram_control.py). The token goes one way: it is typed in here and never comes back.
  import { copyText } from "../../lib/contextmenu.js";
  import { telegramState } from "../../lib/settings.js";

  let { onCommand } = $props();

  let now = $state(null);
  let link = $state("");
  let token = $state("");
  let said = $state("");
  let error = $state("");
  let busy = $state(false);

  $effect(() => {
    let gone = false;
    const look = async () => {
      try {
        const got = await onCommand({ type: "telegram_get" });
        if (!gone && !busy) show(got);
      } catch (e) { if (!gone && !now) error = e?.message || "Couldn't look"; }
    };
    look();
    const timer = setInterval(() => { if (link || now?.state === "connecting") look(); }, 2000);
    return () => { gone = true; clearInterval(timer); };
  });

  function show(got) {
    now = got;
    if (got.state !== "pairing") link = "";
  }

  async function run(command, after = "") {
    busy = true;
    error = said = "";
    try {
      const got = await onCommand(command);
      if (got.state) show(got);
      if (got.link) link = got.link;
      said = after;
    } catch (e) {
      error = e?.message || "That didn't work";
    } finally { busy = false; }
  }

  async function use(event) {
    event.preventDefault();
    const value = token.trim();
    token = "";
    await run({ type: "telegram_bot", token: value }, "That works. Now pair your account.");
  }

  async function toggle(event, key) {
    const box = event.currentTarget;
    await run({ type: "telegram_set", [key]: box.checked });
    box.checked = !!now?.[key];
  }

  function unpair() {
    if (window.confirm("Unpair your Telegram account?\n\nShe no longer answers there until you pair one again.")) run({ type: "telegram_unpair", confirm: true });
  }

  function remove() {
    if (window.confirm(`Remove @${now.bot}?\n\nHer brain forgets its token. To end the token for good, send /revoke to @BotFather. The chat in Telegram stays until you delete it there.`))
      run({ type: "telegram_remove", confirm: true });
  }
</script>

<div class="scan-card telegram">
  <div class="scan-card-head"><div class="grow"><h2>Cerys on Telegram</h2>
    <p class="fine faint">Write to her from Telegram, and get a short notice there when something is due or done. The same as on the phone and with /telegram.</p></div></div>
  {#if !now}
    <div class="empty">{error || "Looking…"}</div>
  {:else if now.available === false}
    <div class="empty">{now.error}</div>
  {:else}
    <p class="state" class:bad={now.state === "error"} role="status">{telegramState(now)}</p>
    {#if !now.bot}
      <p class="fine muted">In Telegram, open @BotFather, send <span class="mono">/newbot</span> and give it any name. It answers with a token: paste it here.</p>
      <form class="toolbar-row after" onsubmit={use}>
        <input class="input" type="password" bind:value={token} placeholder="123456789:AA…" aria-label="Bot token" autocomplete="off" spellcheck="false" maxlength="200">
        <button class="btn" type="submit" disabled={busy || !token.trim()}>Use this bot</button>
      </form>
    {:else}
      <div class="scan-flags">
        <label><input type="checkbox" checked={now.enabled} disabled={busy} onchange={(e) => toggle(e, "enabled")}> On</label>
        {#if now.paired}
          <label><input type="checkbox" checked={now.notices} disabled={busy} onchange={(e) => toggle(e, "notices")}> Short notices there, without details</label>
        {/if}
      </div>
      {#if link}
        <p class="fine muted">Open this where your Telegram is, and press Start. It works once, for ten minutes.</p>
        <div class="toolbar-row"><input class="input mono" readonly value={link} aria-label="Link to pair with" onfocus={(e) => e.currentTarget.select()}>
          <button class="btn" onclick={() => copyText(link, "Link copied")}>Copy</button></div>
      {/if}
      <div class="scan-actions after">
        {#if now.paired}
          <button class="btn" disabled={busy || !now.enabled} onclick={() => run({ type: "telegram_test" }, "Sent. Look at Telegram.")}>Send a test</button>
          <button class="btn" disabled={busy} onclick={unpair}>Unpair</button>
        {:else}
          <button class="btn" disabled={busy} onclick={() => run({ type: "telegram_pair" })}>{link ? "New link" : "Pair my account"}</button>
        {/if}
        <button class="btn danger" disabled={busy} onclick={remove}>Remove the bot</button>
      </div>
    {/if}
    {#if said}<p class="fine muted">{said}</p>{/if}
    {#if error}<div class="notice error" role="alert">{error}</div>{/if}
  {/if}
</div>

<div class="scan-card">
  <div class="scan-card-head"><div class="grow"><h2>What Telegram gets</h2></div></div>
  <ul class="fine muted">
    <li>Telegram can read what is written to a bot, and keeps it. These chats aren't end-to-end encrypted.</li>
    <li>What comes from your own files, notes, calendar or screen is answered in the phone app; Telegram only says that it is there. She doesn't have your memory note there either.</li>
    <li>Anything that changes something waits for your tap in the phone app, also in trust mode.</li>
    <li>Only the account you pair is heard. Others are ignored, and nothing about them is kept.</li>
    <li>"Forget everything" on the phone unpairs it. The chat in Telegram is yours to delete.</li>
  </ul>
</div>

<style>
  .fine { font-size:11px; line-height:1.5; margin:4px 0 0; }
  .state { margin:2px 0 8px; font-size:13px; }
  .state.bad { color:var(--danger, #d66); }
  .after { margin-top:10px; }
  ul { padding-left:18px; }
  li { margin:3px 0; }
  input.mono { flex:1; min-width:0; }
</style>
