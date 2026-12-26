<script>
  // Create or edit one scheduled task. The brain checks it again and says why something can't be scheduled.
  import { onMount, untrack } from "svelte";
  import { KINDS, LIMITS, NOTIFY, REPEATS, WEEKDAYS, fromForm, notifyOf } from "../../lib/tasks.js";

  let { start, onCommand, onDone = () => {}, onClose = () => {}, onDelete = () => {} } = $props();

  let form = $state(untrack(() => ({ ...start })));
  let error = $state("");
  let saving = $state(false);
  let nameEl = $state(null);
  const untouched = untrack(() => JSON.stringify(start));
  const limits = $derived(LIMITS.some(([s]) => s === form.timeout_s) ? LIMITS : [[form.timeout_s, `${form.timeout_s} seconds`], ...LIMITS]);

  onMount(() => nameEl?.focus());

  async function save(submit) {
    submit?.preventDefault();
    if (saving) return;
    error = "";
    saving = true;
    try {
      const task = fromForm($state.snapshot(form));
      await onCommand({ type: "tasks_save", ...(form.id ? { id: form.id } : {}), task });
      onDone();
    } catch (problem) {
      error = problem?.message || "Couldn't save the task";
    } finally { saving = false; }
  }

  function close() {
    if (JSON.stringify($state.snapshot(form)) !== untouched && !window.confirm("Close without saving this task?")) return;
    onClose();
  }
  function keys(press) {
    if (press.key === "Escape") { press.preventDefault(); press.stopPropagation(); close(); }
  }
</script>

<div class="lightbox" role="presentation" onkeydown={keys}
     onpointerdown={(press) => { if (press.target === press.currentTarget) close(); }}>
  <div class="lightbox-box" role="dialog" aria-modal="true" aria-label={form.id ? "Edit task" : "New task"}>
  <form class="task-dialog" onsubmit={save}>
    <input class="task-name" bind:this={nameEl} bind:value={form.name} maxlength="120" placeholder="Task name" aria-label="Name">

    {#if !form.id}
      <div class="kinds" role="radiogroup" aria-label="What it does">
        {#each KINDS as [id, label]}
          <button type="button" class="btn sm" class:primary={form.kind === id} role="radio" aria-checked={form.kind === id} data-kind={id} onclick={() => { form.kind = id; }}>{label}</button>
        {/each}
      </div>
    {/if}

    <div class="scan-form">
      {#if form.kind === "command"}
        <label class="scan-field scan-wide"><span>Command</span>
          <textarea class="command" bind:value={form.command} maxlength="4000" rows="2" spellcheck="false" placeholder="~/bin/backup.sh"></textarea></label>
        <label class="scan-field scan-wide"><span>Folder <span class="fine">(empty: your home folder)</span></span>
          <input bind:value={form.cwd} maxlength="1000" spellcheck="false" placeholder="~/projects"></label>
      {:else}
        <label class="scan-field scan-wide"><span>What should she do?</span>
          <textarea class="prompt" bind:value={form.prompt} maxlength="4000" rows="3" placeholder="Give me one good question to start the day with"></textarea></label>
      {/if}

      <label class="scan-field"><span>Repeats</span>
        <select bind:value={form.repeat}>{#each REPEATS as [id, label]}<option value={id}>{label}</option>{/each}</select></label>
      {#if form.repeat === "once"}
        <label class="scan-field"><span>When</span><span class="when">
          <input type="date" bind:value={form.day} placeholder="2026-12-31" aria-label="Date">
          <input type="time" bind:value={form.at} placeholder="08:00" aria-label="Time"></span></label>
      {:else if form.repeat === "hourly"}
        <label class="scan-field"><span>Minute of the hour</span><input inputmode="numeric" bind:value={form.minute} maxlength="2" placeholder="0"></label>
      {:else}
        <label class="scan-field"><span>At</span><span class="when">
          {#if form.repeat === "weekly"}<select bind:value={form.weekday} aria-label="Day">{#each WEEKDAYS as [id, label]}<option value={id}>{label}</option>{/each}</select>{/if}
          <input type="time" bind:value={form.time} placeholder="08:00" aria-label="Time"></span></label>
      {/if}

      <label class="scan-field"><span>Tell me on my phone</span>
        <select value={notifyOf(form)} onchange={(e) => { form.notify = e.currentTarget.value; }}>{#each NOTIFY as [id, label]}<option value={id}>{label}</option>{/each}</select></label>
      <label class="scan-field"><span>Stop it after</span>
        <select bind:value={form.timeout_s}>{#each limits as [id, label]}<option value={id}>{label}</option>{/each}</select></label>
      <div class="scan-flags scan-wide">
        <label><input type="checkbox" bind:checked={form.catch_up}> Run it late if the computer was off, up to an hour</label>
      </div>
    </div>

    <p class="fine faint">{form.kind === "command"
      ? "It runs with nobody there to answer or tap. One that can delete files or send data out waits for your approval first; what a script does inside isn't checked."
      : "She answers on her own engine when the GPU is free. She has no tools then: she can't look anything up, change anything or send anything."}</p>
    {#if error}<div class="review-note crit" role="alert">{error}</div>{/if}

    <div class="dialog-actions">
      {#if form.id}<button type="button" class="btn danger" disabled={saving} onclick={() => onDelete(form)}>Delete…</button>{/if}
      <span class="spacer"></span>
      <button type="button" class="btn" onclick={close}>Cancel</button>
      <button type="submit" class="btn primary" disabled={saving}>{saving ? "Saving…" : "Save"}</button>
    </div>
  </form>
  </div>
</div>

<style>
  .task-dialog { width:min(620px, 94vw); padding:18px 20px; display:flex; flex-direction:column; gap:14px; }
  .task-name { border:0; border-bottom:1px solid var(--line-strong); background:transparent; padding:4px 0 8px; font-size:18px; font-weight:620; outline:none; }
  .task-name:focus { border-color:var(--silk); }
  .kinds { display:flex; gap:4px; }
  .scan-field textarea { min-height:54px; }
  .scan-field .prompt { font-family:inherit; font-size:13px; }
  .when { display:flex; gap:6px; }
  .scan-field .when { color:inherit; letter-spacing:0; text-transform:none; font-size:inherit; }
  .when input, .when select { min-width:0; flex:1; }
  .review-note::first-letter { text-transform:uppercase; }
  .review-note { margin:0; }
  .dialog-actions { display:flex; align-items:center; gap:8px; }
  .spacer { flex:1; }
  p { margin:0; font-size:12px; line-height:1.45; }
</style>
