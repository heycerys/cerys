<script>
  // Settings: one page over settings that live in many places (settings_control.py). Each change is saved at
  // once by the command that owns it, and what the page shows afterwards is what that command answered.
  import { SETTINGS_SECTIONS, SHORTCUTS, START_TABS, THEMES, THINK_LABELS } from "../lib/settings.js";
  import { ADDONS } from "../lib/addons.js";
  import KeysPane from "./settings/KeysPane.svelte";
  import ModelsPane from "./settings/ModelsPane.svelte";
  import SecurityPane from "./settings/SecurityPane.svelte";
  import TelegramPane from "./settings/TelegramPane.svelte";
  import McpPane from "./settings/McpPane.svelte";
  import FreedomPane from "./settings/FreedomPane.svelte";
  import SkillsPane from "./settings/SkillsPane.svelte";

  let {
    section = "general",
    info = null,
    error = "",
    desktop = false,
    onSection = () => {},
    onSet = async () => {},
    onReload = async () => {},
    onCommand,
    onLock = () => {},
    onView = () => {},
    onUnlocked = () => {},
    models = null,
    onModels = async () => {},
  } = $props();

  let failed = $state("");
  let voices = $state(null);
  let health = $state(null);
  let checking = $state(false);

  const title = $derived(SETTINGS_SECTIONS.find(([id]) => id === section)?.[2] || "Settings");

  $effect(() => {
    failed = "";
    if (section === "cerys" && !voices) loadVoices();
  });

  async function loadVoices() {
    try { voices = await onCommand({ type: "brain_voices" }); }
    catch (e) { voices = { available: false, error: e?.message }; }
  }

  // Runs one change. Whatever happens, the page then shows what is really set.
  async function apply(change) {
    failed = "";
    try { await change(); }
    catch (e) { failed = e?.message || "That didn't work"; }
    await onReload();
  }

  const set = (change) => apply(() => onSet(change));
  const command = (request) => apply(() => onCommand(request));
  const brain = (change) => command({ type: "brain_prefs_set", ...change });
  const remind = (change) => command({ type: "planner_reminders", ...change });

  async function setVoice(voice) {
    await command({ type: "brain_voice_set", voice });
    await loadVoices();
  }

  // A checkbox shows what is set, also after a refusal.
  async function toggle(event, change, current) {
    const box = event.currentTarget;
    await change(box.checked);
    box.checked = !!current();
  }

  async function checkHealth() {
    checking = true;
    failed = "";
    try { health = (await onCommand({ type: "settings_health" })).rows; }
    catch (e) { failed = e?.message || "Couldn't check"; }
    finally { checking = false; }
  }
</script>

<div class="view settings-view">
  <div class="view-head"><div><h1>{title}</h1></div></div>
  <div class="sect-scroll">
    <div class="settings-body">
      {#if failed}<div class="notice error" role="alert">{failed}</div>{/if}
      {#if !info}
        <div class="empty">{error || "Reading your settings…"}</div>
      {:else if section === "models"}
        <ModelsPane info={models} {onCommand} onReload={onModels} />
      {:else if section === "cerys"}
        <div class="scan-card">
          <div class="scan-card-head"><div class="grow"><h2>Thinking</h2>
            <p class="fine faint">How long she thinks before she answers in the Repl. Higher is slower and more careful.</p></div></div>
          <div class="seg" role="radiogroup" aria-label="Thinking level">
            {#each info.choices.think as level}
              <button class="sect-tab" class:active={info.cerys.think === level} role="radio"
                      aria-checked={info.cerys.think === level} disabled={!info.cerys.think_available}
                      onclick={() => command({ type: "settings_think", level })}>{THINK_LABELS[level] || level}</button>
            {/each}
          </div>
        </div>
        <div class="scan-card">
          <div class="scan-card-head"><div class="grow"><h2>Voice</h2>
            <p class="fine faint">The same voice in Cerys Desktop and on your phone. She says a short line when you change it.</p></div></div>
          <div class="scan-form">
            <label class="scan-field"><span>Her voice</span>
              <select id="set-voice" value={voices?.current || ""} disabled={!voices?.available}
                      onchange={(e) => setVoice(e.currentTarget.value)}>
                {#if !voices?.available}<option value="">{voices ? "Not available now" : "Reading…"}</option>{/if}
                {#each voices?.voices || [] as voice (voice.id)}<option value={voice.id}>{voice.label}</option>{/each}
              </select></label>
          </div>
          {#if voices?.error}<p class="fine faint">{voices.error}</p>{/if}
          <div class="scan-flags after">
            <label><input type="checkbox" checked={info.cerys.brain.barge}
                          onchange={(e) => toggle(e, (barge) => brain({ barge }), () => info.cerys.brain.barge)}>
              Let me interrupt her by talking</label>
          </div>
        </div>
        <div class="scan-card">
          <div class="scan-card-head"><div class="grow"><h2>The Brain</h2></div></div>
          <div class="scan-flags">
            <label><input type="checkbox" checked={info.cerys.brain.nudges}
                          onchange={(e) => toggle(e, (nudges) => brain({ nudges }), () => info.cerys.brain.nudges)}>
              Nudges: her shape reacts to what she is doing</label>
            <label><input type="checkbox" checked={info.cerys.brain.keywords}
                          onchange={(e) => toggle(e, (keywords) => brain({ keywords }), () => info.cerys.brain.keywords)}>
              Show her keywords while you talk</label>
          </div>
        </div>
      {:else if section === "notifications"}
        <div class="scan-card">
          <div class="scan-card-head"><div class="grow"><h2>Event reminders</h2>
            <p class="fine faint">Desktop notifications for events in your Planner, also while the cockpit is closed.</p></div></div>
          {#if info.reminders.available || info.reminders.on}
            <div class="scan-flags">
              <label><input type="checkbox" checked={info.reminders.on}
                            onchange={(e) => toggle(e, (on) => remind({ on }), () => info.reminders.on)}> Remind me of events</label>
              <label><input type="checkbox" checked={info.reminders.titles} disabled={!info.reminders.on}
                            onchange={(e) => toggle(e, (titles) => remind({ titles }), () => info.reminders.titles)}> Show event titles</label>
            </div>
            <p class="fine faint">Your desktop's notification history may keep what a reminder showed. Without titles it only says "You have an event".</p>
          {:else}
            <div class="empty">Reminders need systemd and notify-send on this computer.</div>
          {/if}
        </div>
      {:else if section === "skills"}
        <SkillsPane {onCommand} />
      {:else if section === "freedom"}
        <FreedomPane {onCommand} />
      {:else if section === "mcp"}
        <McpPane {onCommand} />
      {:else if section === "telegram"}
        <TelegramPane {onCommand} />
      {:else if section === "privacy"}
        <SecurityPane {info} onSet={set} {onCommand} {onLock} {onUnlocked} />
      {:else if section === "keys"}
        <KeysPane {onCommand} {onView} />
      {:else if section === "shortcuts"}
        {#each SHORTCUTS as [group, rows]}
          <div class="scan-card">
            <div class="scan-card-head"><div class="grow"><h2>{group}</h2></div></div>
            <dl class="keys">{#each rows as [key, what]}<dt><span class="kbd">{key}</span></dt><dd>{what}</dd>{/each}</dl>
          </div>
        {/each}
      {:else if section === "about"}
        <div class="scan-card">
          <div class="scan-card-head"><div class="grow"><h2>Cerys Desktop {info.about.version}</h2>
            <p class="fine faint">Runs on this computer. No accounts, no usage reports, no update checks.</p></div></div>
          <div class="table-wrap"><table>
            <thead><tr><th>What</th><th>Where it is kept</th></tr></thead>
            <tbody>{#each info.about.places as place}<tr class="still"><td>{place.what}</td><td class="mono">{place.path}</td></tr>{/each}</tbody>
          </table></div>
        </div>
        <div class="scan-card">
          <div class="scan-card-head"><div class="grow"><h2>Health</h2>
            <p class="fine faint">The same report as <code>cerys-desktop doctor</code>.</p></div>
            <button class="btn sm" onclick={checkHealth} disabled={checking}>{checking ? "Checking…" : "Check now"}</button></div>
          {#if health}
            <div class="table-wrap"><table><tbody>
              {#each health as row}<tr class="still"><td><span class="chip" class:good={row.ok} class:warn={!row.ok}>{row.ok ? "ok" : "missing"}</span></td>
                <td>{row.name}</td><td class="detail">{row.detail}</td></tr>{/each}
            </tbody></table></div>
          {/if}
        </div>
      {:else}
        <div class="scan-card">
          <div class="scan-card-head"><div class="grow"><h2>Appearance</h2></div></div>
          <div class="seg" role="radiogroup" aria-label="Theme">
            {#each THEMES as [id, label]}
              <button class="sect-tab" class:active={info.prefs.theme === id} role="radio" aria-checked={info.prefs.theme === id}
                      onclick={() => set({ theme: id })}>{label}</button>
            {/each}
          </div>
        </div>
        <div class="scan-card">
          <div class="scan-card-head"><div class="grow"><h2>Starting Cerys Desktop</h2></div></div>
          <div class="scan-form">
            <label class="scan-field"><span>Tab to open first</span>
              <select id="set-start" value={info.prefs.start_tab} onchange={(e) => set({ start_tab: e.currentTarget.value })}>
                {#each [...START_TABS, ...ADDONS.map((one) => [one.tab, one.label])] as [id, label]}<option value={id}>{label}</option>{/each}
              </select></label>
          </div>
          <div class="scan-flags after">
            <label><input type="checkbox" checked={info.prefs.fullscreen}
                          onchange={(e) => toggle(e, (fullscreen) => set({ fullscreen }), () => info.prefs.fullscreen)}>
              Open in fullscreen{desktop ? "" : " (desktop app only)"}</label>
          </div>
        </div>
      {/if}
    </div>
  </div>
</div>

<style>
  .settings-body { width:100%; max-width:760px; }
  .fine { font-size:11px; line-height:1.5; margin:4px 0 0; }
  .after { margin-top:12px; }
  .seg { display:flex; gap:4px; flex-wrap:wrap; }
  .settings-body :global(.btn:disabled) { opacity:.5; cursor:default; }
  .seg .sect-tab:disabled { opacity:.5; cursor:default; }
  .scan-flags { flex-direction:column; }
  .notice { margin:0 0 12px; }
  .notice.error { border-left-color:var(--crit); color:var(--crit); }
  .still td { cursor:default; }
  .detail { overflow-wrap:anywhere; }
  .keys { display:grid; grid-template-columns:130px minmax(0,1fr); gap:9px 12px; margin:0; font-size:12.5px; }
  .keys dd { margin:0; color:var(--ink-muted); }
  code { font-size:11px; color:var(--mint); }
</style>
