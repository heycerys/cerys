<script>
  import { PLANNER_SECTIONS, railWhen } from "../../lib/planner.js";

  let {
    info = null,
    section = "calendar",
    onSection = () => {},
    onDay = () => {},
    onTag = () => {},
    onReminders = () => {},
  } = $props();

  const upcoming = $derived(info?.upcoming || []);
  async function setReminders(event, name) {
    const box = event.currentTarget;
    await onReminders({ [name]: box.checked });
    box.checked = !!info?.reminders?.[name];       // what is really set, also after a refusal
  }

  const reminders = $derived(info?.reminders);
  const tags = $derived((info?.tags || []).slice(0, 12));
</script>

<div class="rail-scroll">
  <h2>Planner</h2>
  {#each PLANNER_SECTIONS as [id, glyph, label]}
    <button class="rail-item" class:active={section === id} onclick={() => onSection(id)}>
      <span class="glyph">{glyph}</span>{label}
      {#if id === "notes" && info?.notes}<span class="meta">{info.notes}</span>{/if}
    </button>
  {/each}

  {#if info && !info.locked && !info.error}
    <div class="rail-sep"></div>
    <div class="rail-section-head"><h2>Next two weeks</h2></div>
    {#each upcoming as event}
      <button class="rail-turn" title={event.title} onclick={() => onDay(event.start.slice(0, 10))}>
        <span class="swatch" style={`background:var(--${event.color})`}></span>
        <span class="label">{event.title}</span>
        <span class="id">{railWhen(event)}</span>
      </button>
    {:else}
      <div class="rail-empty">Nothing coming up.</div>
    {/each}

    {#if tags.length}
      <div class="rail-section-head"><h2>Tags</h2></div>
      {#each tags as { tag, count }}
        <button class="rail-turn" onclick={() => onTag(tag)}>
          <span class="label">#{tag}</span><span class="id">{count}</span>
        </button>
      {/each}
    {/if}
  {/if}

  {#if info}
    {#if reminders && (reminders.available || reminders.on)}
      <div class="rail-sep"></div>
      <div class="rail-note reminders">
        <label><input type="checkbox" checked={reminders.on}
                      onchange={(e) => setReminders(e, "on")}> Event reminders</label>
        {#if reminders.on}
          <label><input type="checkbox" checked={reminders.titles}
                        onchange={(e) => setReminders(e, "titles")}> Show event titles</label>
          <div class="rail-note-preview">Desktop notifications, also while the cockpit is closed. Your notification history may keep them.</div>
        {/if}
      </div>
    {/if}
    <div class="rail-sep"></div>
    <div class="rail-note">
      {#if info.locked}
        <div class="rail-note-top"><span class="rail-flag">encrypted · locked</span></div>
      {:else if info.error}
        <div class="rail-note-top"><span class="rail-flag">unavailable</span></div>
        <div class="rail-note-preview">{info.error}</div>
      {:else if info.encrypted}
        <div class="rail-note-top">Local files · encrypted</div>
      {:else}
        <div class="rail-note-top">Local files · not encrypted</div>
        <div class="rail-note-preview">Only your account can open them, but they are plain text on the disk. <code>cerys-desktop state init</code> sets up encryption for all of Cerys Desktop.</div>
      {/if}
    </div>
  {/if}
</div>

<style>
  .reminders label { display:flex; align-items:center; gap:8px; padding:3px 0; cursor:pointer; }
  .swatch { width:6px; height:6px; border-radius:50%; flex:0 0 auto; }
</style>
