<script>
  // A month at a time, with the chosen day beside it.
  import { onMount, untrack } from "svelte";
  import { ctx, deleteItem } from "../../lib/contextmenu.js";
  import {
    addDays, addMonths, byDay, dayLabel, firstWeekday, monthGrid, monthLabel, newEvent, timeLabel, todayKey,
    weekdayLabels, whenLabel,
  } from "../../lib/planner.js";
  import EventDialog from "./EventDialog.svelte";

  let { focus = null, tick = 0, reminders = null, onFocused = () => {}, onCommand, onChanged = () => {} } = $props();

  const first = firstWeekday();
  const names = weekdayLabels(first);

  let today = $state(todayKey());
  let day = $state(todayKey());
  let month = $state(todayKey().slice(0, 7));
  let events = $state([]);
  let problems = $state([]);
  let truncated = $state(false);
  let locked = $state("");
  let error = $state("");
  let loaded = $state(false);
  let editing = $state(null);
  let gridEl = $state(null);
  let gridHeight = $state(0);
  // How many 20px lines fit under the day number (see the cell sizes below). What doesn't fit is counted, never cut.
  const fits = $derived(Math.max(1, Math.floor(((gridHeight - 35) / 6 - 26) / 20)));
  let asked = 0;

  const grid = $derived(monthGrid(month, first));
  const days = $derived(byDay(events, grid[0], grid[41]));
  const chosen = $derived(days.get(day) || []);

  async function load(shown = month) {
    const mine = ++asked;
    const span = monthGrid(shown, first);
    try {
      const found = await onCommand({ type: "planner_events", start: span[0], end: span[41] });
      if (mine !== asked) return;
      locked = found.locked ? found.error : "";
      events = found.events || [];
      problems = found.problems || [];
      truncated = !!found.truncated;
      error = "";
    } catch (err) {
      if (mine !== asked) return;
      error = err?.message || "Couldn't read the calendar";
    }
    loaded = true;
  }

  $effect(() => { const shown = month; untrack(() => load(shown)); });

  // The rail and the command palette can point at a day or ask for a new event.
  $effect(() => {
    const want = focus;
    if (!want) return;
    untrack(() => {
      if (want.day) pick(want.day);
      if (want.create) create(day);
      onFocused();
    });
  });

  $effect(() => { if (tick) untrack(() => load()); });

  onMount(() => {
    const refresh = () => { today = todayKey(); if (!document.hidden) load(); };
    const clock = setInterval(() => { today = todayKey(); }, 60_000);
    window.addEventListener("focus", refresh);
    return () => { clearInterval(clock); window.removeEventListener("focus", refresh); };
  });

  function pick(next) {
    day = next;
    month = next.slice(0, 7);
  }

  function turn(count) {
    month = addMonths(month, count);
    day = month === today.slice(0, 7) ? today : `${month}-01`;
  }

  function create(on) { if (!locked) editing = newEvent(on); }

  function done(saved) {
    editing = null;
    if (saved) pick(saved.start.slice(0, 10));
    load();
    onChanged();
  }

  const MOVES = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 };
  async function gridKeys(press) {
    if (!(press.key in MOVES) || !press.target.classList.contains("num")) return;
    press.preventDefault();
    pick(addDays(day, MOVES[press.key]));
    await Promise.resolve();
    requestAnimationFrame(() => gridEl?.querySelector('.num[tabindex="0"]')?.focus());
  }

  const eventMenu = (event) => () => ({ title: event.title, items: [
    { label: "Edit…", run: () => { editing = event; } },
    event.repeat !== "none" && { label: "Remove this day only", run: () => skip(event) },
    deleteItem("planner_event", event.id, {
      name: `“${event.title}”`, done: () => done(null),
      detail: event.repeat !== "none" ? "It repeats: every day it's on goes, past and future." : "",
    }),
  ] });

  async function skip(event) {
    try {
      await onCommand({ type: "planner_event_skip", id: event.id, day: event.day });
      done(null);
    } catch (err) {
      error = err?.message || "Couldn't remove that day";
    }
  }
</script>

<div class="calendar">
  <div class="cal-bar">
    <h2 aria-live="polite">{monthLabel(month)}</h2>
    <button class="btn sm" onclick={() => turn(-1)} aria-label="Previous month">‹</button>
    <button class="btn sm" onclick={() => pick(today)}>Today</button>
    <button class="btn sm" onclick={() => turn(1)} aria-label="Next month">›</button>
    <span class="spacer"></span>
    {#if !locked}<button class="btn sm primary" onclick={() => create(day)}>New event</button>{/if}
  </div>

  {#if locked}
    <div class="empty"><strong>The Planner is encrypted and locked.</strong><br>Enter its password under “Unlock your data” at the top.</div>
  {:else}
    {#if error}<div class="review-note crit" role="alert">{error}</div>{/if}
    {#each problems as problem}<div class="review-note warn">{problem}</div>{/each}
    {#if truncated}<div class="review-note warn">Too many events to show them all here.</div>{/if}

    <div class="cal-layout">
      <!-- svelte-ignore a11y_no_static_element_interactions -->
      <div class="cal-grid" bind:this={gridEl} bind:clientHeight={gridHeight} onkeydown={gridKeys}>
        {#each names as name}<div class="cal-name">{name}</div>{/each}
        {#each grid as cell (cell)}
          {@const list = days.get(cell) || []}
          {@const room = list.length > fits ? fits - 1 : fits}
          <!-- svelte-ignore a11y_click_events_have_key_events -->
          <div class="cal-day" class:other={!cell.startsWith(month)} class:today={cell === today}
               class:chosen={cell === day} data-day={cell}
               onclick={() => { day = cell; }} ondblclick={() => create(cell)}
               use:ctx={() => ({ title: dayLabel(cell), items: [
                 { label: "New event…", run: () => { pick(cell); create(cell); } }] })}>
            <button class="num" tabindex={cell === day ? 0 : -1} aria-pressed={cell === day}
                    aria-current={cell === today ? "date" : undefined}
                    aria-label={`${dayLabel(cell)}, ${list.length} event${list.length === 1 ? "" : "s"}`}>{Number(cell.slice(8))}</button>
            {#each list.slice(0, room) as event}
              <button class="cal-event" class:solid={event.all_day || event.continues} style={`--c:var(--${event.color})`}
                      title={`${event.title} · ${whenLabel(event)}`} tabindex="-1"
                      onclick={(e) => { e.stopPropagation(); day = cell; editing = event; }}
                      ondblclick={(e) => e.stopPropagation()} use:ctx={eventMenu(event)}>
                {#if !event.all_day && !event.continues}<span class="at">{timeLabel(event.start)}</span>{/if}{event.title}
              </button>
            {/each}
            {#if list.length > room}<span class="more">{list.length - room}{room ? " more" : " events"}</span>{/if}
          </div>
        {/each}
      </div>

      <section class="cal-side" aria-label="Chosen day">
        <h3>{dayLabel(day)}</h3>
        {#each chosen as event}
          <button class="side-event" style={`--c:var(--${event.color})`} onclick={() => { editing = event; }}
                  use:ctx={eventMenu(event)}>
            <span class="name">{event.title}</span>
            <span class="when">{whenLabel(event)}{event.repeat !== "none" ? ` · ${event.repeat}` : ""}</span>
            {#if event.location}<span class="when">{event.location}</span>{/if}
            {#if event.details}<span class="details">{event.details}</span>{/if}
          </button>
        {/each}
        {#if loaded && !chosen.length}<p class="faint">Nothing on this day.</p>{/if}
        <button class="btn sm" onclick={() => create(day)}>Add event</button>
      </section>
    </div>
  {/if}
</div>

{#if editing}
  {#key editing}
    <EventDialog event={editing} {reminders} {onCommand} onDone={done} onClose={() => { editing = null; }} />
  {/key}
{/if}

<style>
  .calendar { flex:1; min-height:0; display:flex; flex-direction:column; gap:12px; padding:14px 20px 18px; overflow:auto; }
  .cal-bar { display:flex; align-items:center; gap:6px; }
  .cal-bar h2 { margin:0 10px 0 0; min-width:158px; font-size:16px; font-weight:640; letter-spacing:-.01em; }
  .spacer { flex:1; }
  .review-note { margin:0; }
  .cal-layout { flex:1; min-height:480px; display:grid; grid-template-columns:minmax(0,1fr) 250px; gap:16px; }
  .cal-grid { display:grid; grid-template-columns:repeat(7, minmax(0,1fr)); grid-template-rows:auto repeat(6, minmax(0,1fr)); border:1px solid var(--line); border-radius:12px; overflow:hidden; gap:1px; background:var(--line); }
  .cal-name { background:var(--base); color:var(--ink-faint); font-size:11px; padding:6px 8px; }
  .cal-day { background:var(--base); min-width:0; padding:3px 4px; display:flex; flex-direction:column; gap:2px; overflow:hidden; cursor:pointer; }
  .cal-day:hover { background:var(--raised); }
  .cal-day.other { background:var(--void); }
  .cal-day.other .num { color:var(--ink-ghost); }
  .cal-day.chosen { box-shadow:inset 0 0 0 1px var(--accent); }
  .num { align-self:flex-start; flex:0 0 20px; min-width:20px; padding:0 5px; border:0; border-radius:99px; background:transparent; color:var(--ink-muted); font-size:12px; font-variant-numeric:tabular-nums; }
  .today .num { background:var(--accent); color:var(--void); font-weight:650; }
  .cal-event { border:0; border-left:2px solid var(--c); border-radius:4px; background:transparent; color:var(--ink); padding:0 5px; font-size:11.5px; line-height:18px; text-align:left; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; flex:0 0 18px; }
  .cal-event.solid { background:color-mix(in srgb, var(--c) 18%, transparent); }
  .cal-event:hover { background:color-mix(in srgb, var(--c) 28%, transparent); }
  .cal-event .at { color:var(--ink-faint); margin-right:5px; }
  .more { color:var(--ink-faint); font-size:11px; line-height:18px; padding-left:7px; }
  .review-note::first-letter { text-transform:uppercase; }
  .cal-side { min-width:0; display:flex; flex-direction:column; align-items:stretch; gap:8px; overflow:auto; }
  .cal-side h3 { margin:4px 0 2px; font-size:14px; font-weight:620; }
  .cal-side p { margin:0; font-size:12.5px; }
  .cal-side > .btn { align-self:flex-start; }
  .side-event { display:flex; flex-direction:column; gap:1px; text-align:left; border:0; border-left:3px solid var(--c); border-radius:6px; background:var(--raised); padding:8px 10px; }
  .side-event:hover { background:var(--overlay); }
  .side-event .name { font-size:13px; font-weight:560; overflow-wrap:anywhere; }
  .side-event .when { color:var(--ink-muted); font-size:11.5px; }
  .side-event .details { color:var(--ink-faint); font-size:11.5px; white-space:pre-wrap; overflow-wrap:anywhere; margin-top:4px; }
  @media (max-width:1100px) { .cal-layout { grid-template-columns:1fr; grid-template-rows:minmax(540px,1fr) auto; } }
</style>
