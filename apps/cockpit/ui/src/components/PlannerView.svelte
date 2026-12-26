<script>
  // The Planner: calendar and notes over local files (shared/planner.py, ADR-0033), and the tasks Cerys's brain runs (ADR-0039).
  // A new section is one entry in PLANNER_SECTIONS and one branch below.
  import { PLANNER_SECTIONS } from "../lib/planner.js";
  import CalendarPane from "./planner/CalendarPane.svelte";
  import NotesPane from "./planner/NotesPane.svelte";
  import TasksPane from "./planner/TasksPane.svelte";

  let {
    section = "calendar",
    focus = null,
    onFocused = () => {},
    tick = 0,
    reminders = null,
    onSection = () => {},
    onCommand,
    onChanged = () => {},
    onFlush = () => {},
  } = $props();

  const mine = $derived(focus?.section === section ? focus : null);
</script>

<div class="view planner-view">
  <div class="sect-nav" role="tablist" aria-label="Planner sections">
    {#each PLANNER_SECTIONS as [id, , label]}
      <button class="sect-tab" role="tab" aria-selected={section === id} onclick={() => onSection(id)}>{label}</button>
    {/each}
  </div>
  {#if section === "notes"}
    <NotesPane focus={mine} {tick} {onFocused} {onCommand} {onChanged} {onFlush} />
  {:else if section === "tasks"}
    <TasksPane focus={mine} {tick} {onFocused} {onCommand} />
  {:else}
    <CalendarPane focus={mine} {tick} {reminders} {onFocused} {onCommand} {onChanged} />
  {/if}
</div>
