<script>
  import { clock, relativeTime } from "../lib/format.js";
  import { ctx, copyText } from "../lib/contextmenu.js";

  let { events = [] } = $props();

  let active = $state(null);

  function activate(event) {
    if (!event) return;
    event.action?.();
  }

  function keydown(keyEvent, event) {
    if (keyEvent.key === "Enter" || keyEvent.key === " ") {
      keyEvent.preventDefault();
      activate(event);
    }
  }
</script>

<section class="trail" aria-label="Recent activity">
  <div class="trail-head">
    <h2>Recent activity</h2>
    <span class="sub">last {events.length} local {events.length === 1 ? "event" : "events"}</span>
    <span class="spacer"></span>
    <span class="detail">{active ? active.detail : "hover to read · click to jump"}</span>
  </div>

  {#if events.length}
    <div class="trail-track">
      {#each events as event (event.id)}
        <button class="trail-event kind-{event.kind}"
                use:ctx={() => ({ title: "Recent activity", items: [
                  event.action ? { label: "Jump to it", run: () => activate(event) } : null,
                  { label: "Copy", run: () => copyText(event.detail || event.kind) },
                ] })}
                title={event.detail}
                onclick={() => activate(event)}
                onmouseenter={() => { active = event; }}
                onmouseleave={() => { active = null; }}
                onfocus={() => { active = event; }}
                onblur={() => { active = null; }}
                onkeydown={(keyEvent) => keydown(keyEvent, event)}>
          <span class="sigil" aria-hidden="true">{event.glyph}</span>
          <span class="label">{event.title}</span>
          {#if event.at}<span class="at">{clock(event.at) || relativeTime(event.at)}</span>{/if}
        </button>
      {/each}
    </div>
  {:else}
    <div class="trail-empty">No local events yet. Start a run from the TUI or CLI.</div>
  {/if}
</section>
