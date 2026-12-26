<script>
  // Create or edit one event. A repeating event is edited as a whole; one day of it can be taken out.
  import { onMount, untrack } from "svelte";
  import { deleteThing } from "../../lib/contextmenu.js";
  import { DAY_REMINDERS, EVENT_COLORS, REMINDERS, REPEATS, addMinutes, fromForm, isDay, isTime, minutesBetween, shortDay, toForm } from "../../lib/planner.js";

  let { event, reminders = null, onCommand, onDone = () => {}, onClose = () => {} } = $props();

  let form = $state(untrack(() => toForm(event)));
  let error = $state("");
  let saving = $state(false);
  let titleEl = $state(null);
  const untouched = untrack(() => JSON.stringify(toForm(event)));
  const repeats = $derived(event.id && event.repeat !== "none");

  onMount(() => titleEl?.focus());

  const reminds = $derived((form.all_day ? form.remind_day : form.remind) !== "none");

  const stamp = (day, time) => `${day}T${form.all_day ? "00:00" : time}`;

  // Moving the start moves the end with it, so the length stays the same.
  function moveStart(field, value) {
    const before = stamp(form.start_day, form.start_time);
    const end = stamp(form.end_day, form.end_time);
    const length = Math.max(0, minutesBetween(before, end));
    form[field] = value;
    if (!isDay(form.start_day) || !isTime(form.start_time) || Number.isNaN(length)) return;
    const moved = addMinutes(stamp(form.start_day, form.start_time), length);
    form.end_day = moved.slice(0, 10);
    if (!form.all_day) form.end_time = moved.slice(11);
  }

  async function save(submit) {
    submit?.preventDefault();
    if (saving) return;
    error = "";
    saving = true;
    try {
      const saved = await onCommand({ type: "planner_event_save", id: form.id, event: fromForm(form),
                                      ...(form.id ? { updated: event.updated } : {}) });
      onDone(saved.event);
    } catch (err) {
      error = err?.message || "Couldn't save the event";
    } finally {
      saving = false;
    }
  }

  async function skipDay() {
    saving = true;
    try {
      await onCommand({ type: "planner_event_skip", id: event.id, day: event.day });
      onDone(null);
    } catch (err) {
      error = err?.message || "Couldn't remove that day";
    } finally {
      saving = false;
    }
  }

  function remove() {
    deleteThing("planner_event", event.id, {
      name: `“${event.title}”`,
      detail: repeats ? "It repeats: every day it's on goes, past and future." : "",
      done: () => onDone(null),
    });
  }

  function close() {
    if (JSON.stringify($state.snapshot(form)) !== untouched
        && !window.confirm("Close without saving this event?")) return;
    onClose();
  }

  function keys(press) {
    if (press.key === "Escape") { press.preventDefault(); press.stopPropagation(); close(); }
  }
</script>

<div class="lightbox" role="presentation" onkeydown={keys}
     onpointerdown={(press) => { if (press.target === press.currentTarget) close(); }}>
  <div class="lightbox-box" role="dialog" aria-modal="true" aria-label={event.id ? "Edit event" : "New event"}>
  <form class="event-dialog" onsubmit={save}>
    <input class="event-title" bind:this={titleEl} bind:value={form.title} maxlength="200"
           placeholder="Event title" aria-label="Title">

    <div class="scan-form">
      <label class="scan-field"><span>Starts</span>
        <span class="when">
          <input type="date" value={form.start_day} placeholder="2026-12-31" aria-label="Start date"
                 onchange={(e) => moveStart("start_day", e.currentTarget.value)}>
          {#if !form.all_day}
            <input type="time" value={form.start_time} placeholder="09:00" aria-label="Start time"
                   onchange={(e) => moveStart("start_time", e.currentTarget.value)}>
          {/if}
        </span>
      </label>
      <label class="scan-field"><span>Ends</span>
        <span class="when">
          <input type="date" bind:value={form.end_day} placeholder="2026-12-31" aria-label="End date">
          {#if !form.all_day}
            <input type="time" bind:value={form.end_time} placeholder="10:00" aria-label="End time">
          {/if}
        </span>
      </label>
      <div class="scan-flags scan-wide">
        <label><input type="checkbox" bind:checked={form.all_day}> All day</label>
      </div>
      <label class="scan-field"><span>Repeats</span>
        <select bind:value={form.repeat}>
          {#each REPEATS as [id, label]}<option value={id}>{label}</option>{/each}
        </select>
      </label>
      {#if form.repeat !== "none"}
        <label class="scan-field"><span>Last day <span class="fine">(empty: no end)</span></span>
          <input type="date" bind:value={form.until} placeholder="2026-12-31" aria-label="Repeat until">
        </label>
      {/if}
      <label class="scan-field"><span>Reminder</span>
        {#if form.all_day}
          <span class="when">
            <select bind:value={form.remind_day} aria-label="Reminder day">
              {#each DAY_REMINDERS as [id, label]}<option value={id}>{label}</option>{/each}
            </select>
            {#if form.remind_day !== "none"}
              <input type="time" bind:value={form.remind_time} placeholder="09:00" aria-label="Reminder time">
            {/if}
          </span>
        {:else}
          <select bind:value={form.remind} aria-label="Reminder">
            {#each REMINDERS as [id, label]}<option value={id}>{label}</option>{/each}
          </select>
        {/if}
      </label>
      <label class="scan-field scan-wide"><span>Location</span>
        <input bind:value={form.location} maxlength="300">
      </label>
      <label class="scan-field scan-wide"><span>Details</span>
        <textarea class="details" bind:value={form.details} maxlength="8000"></textarea>
      </label>
      <div class="colors scan-wide" role="radiogroup" aria-label="Colour">
        {#each EVENT_COLORS as [id, label]}
          <button type="button" class="color" style={`--c:var(--${id})`} role="radio"
                  aria-checked={form.color === id} aria-label={label} title={label}
                  onclick={() => { form.color = id; }}></button>
        {/each}
      </div>
    </div>

    {#if reminds && reminders && !reminders.on}
      <p class="fine faint">Reminders are turned off. Turn them on at the bottom of the Planner's sidebar.</p>
    {/if}
    {#if repeats}<p class="fine faint">Changes apply to every day this event is on.</p>{/if}
    {#if error}<div class="review-note crit" role="alert">{error}</div>{/if}

    <div class="dialog-actions">
      {#if event.id}
        {#if repeats && event.day}
          <button type="button" class="btn danger" disabled={saving} onclick={skipDay}>Remove {shortDay(event.day)} only</button>
        {/if}
        <button type="button" class="btn danger" disabled={saving} onclick={remove}>{repeats ? "Delete all…" : "Delete…"}</button>
      {/if}
      <span class="spacer"></span>
      <button type="button" class="btn" onclick={close}>Cancel</button>
      <button type="submit" class="btn primary" disabled={saving}>{saving ? "Saving…" : "Save"}</button>
    </div>
  </form>
  </div>
</div>

<style>
  .event-dialog { width:min(620px, 94vw); padding:18px 20px; display:flex; flex-direction:column; gap:14px; }
  .event-title { border:0; border-bottom:1px solid var(--line-strong); background:transparent; padding:4px 0 8px; font-size:18px; font-weight:620; outline:none; }
  .event-title:focus { border-color:var(--silk); }
  .when { display:flex; gap:6px; }
  .when input { min-width:0; padding-inline:9px; }
  .when input[type="time"] { flex:0 0 44%; }
  .when select { min-width:0; flex:1; }
  .scan-field .when { color:inherit; letter-spacing:0; text-transform:none; font-size:inherit; }
  .scan-field .details { font-family:inherit; }
  .colors { display:flex; gap:9px; }
  .color { width:22px; height:22px; border-radius:50%; border:2px solid var(--raised); background:var(--c); padding:0; }
  .color[aria-checked="true"] { box-shadow:0 0 0 2px var(--c); }
  .dialog-actions { display:flex; align-items:center; gap:8px; flex-wrap:wrap; }
  .spacer { flex:1; }
  p { margin:0; }
</style>
