<script>
  import { countDiffs } from "../../lib/activity.js";
  import { ctx, copyText, askCerys, deleteItem } from "../../lib/contextmenu.js";
  import { truncate } from "../../lib/format.js";

  let {
    timeline = [],
    snapshot = {},
    busy = false,
    mode = "chat",
    onJump = () => {},
    onClear = () => {},
    onRevertAll = () => {},
  } = $props();

  const turns = $derived(timeline.filter((item) => item.type === "message" && item.role === "user"));
  const planLines = $derived(snapshot?.plan ? snapshot.plan.split("\n").filter(Boolean).length : 0);
  const scratchLines = $derived(snapshot?.scratchpad ? snapshot.scratchpad.split("\n").filter(Boolean).length : 0);
  const diffs = $derived(countDiffs(timeline));
  const tokens = $derived(snapshot?.stats?.total_tokens ?? snapshot?.stats?.tokens ?? 0);
  const ctxUsed = $derived(Number(snapshot?.context?.used ?? 0));
  const ctxLimit = $derived(Number(snapshot?.context?.limit ?? 0));
  const ctxPct = $derived(Number(snapshot?.context?.percent ?? 0));
  const local = $derived(snapshot?.local !== false);
</script>

<h2>Session</h2>
<div class="rail-card">
  <div class="rail-card-top">
    <span class="live-dot" class:busy></span>
    <span class="rail-card-title">{busy ? "working" : "idle"}</span>
    <span class="rail-chip">{mode}</span>
  </div>
  <dl class="rail-kv">
    <dt>model</dt><dd>{snapshot?.model || "no model"}</dd>
    <dt>provider</dt><dd>{snapshot?.provider || "—"}</dd>
    <dt>runtime</dt><dd>{local ? "local" : "cloud"}</dd>
    <dt>think</dt><dd>{snapshot?.think || "default"}</dd>
    <dt>voice</dt><dd>{snapshot?.voice ? (snapshot?.voice_speaking ? "speaking" : "on") : "off"}</dd>
    <dt>workdir</dt><dd title={snapshot?.workdir || ""}>{truncate(snapshot?.workdir || "—", 34)}</dd>
    <dt>context</dt><dd title={`${ctxUsed.toLocaleString()} of ${ctxLimit.toLocaleString()} capable tokens · ${ctxPct.toFixed(0)}%`}>
      {ctxUsed.toLocaleString()}{#if ctxLimit} / {ctxLimit.toLocaleString()}{/if}
      {#if ctxPct}<span class="faint"> · {ctxPct.toFixed(0)}%</span>{/if}
    </dd>
    <dt>tokens</dt><dd>{tokens.toLocaleString()}</dd>
    <dt>edits</dt><dd>{snapshot?.edits || 0}</dd>
    <dt>diffs</dt><dd>{diffs}</dd>
  </dl>
</div>

<h2>Conversation <span class="rail-count">{turns.length}</span></h2>
{#if turns.length}
  {#each turns.slice(-40) as turn, index}
    <button class="rail-turn" onclick={() => onJump(turn.id)}
            use:ctx={() => ({ title: "Turn", items: [
              { label: "Jump to it", run: () => onJump(turn.id) },
              { label: "Copy the message", run: () => copyText(turn.text || "") },
              { label: "Ask Cerys about it", run: () => askCerys(turn.text || "") },
              { separator: true },
              deleteItem("repl_conversation", "current", { label: "Delete this conversation…", name: "this conversation",
                disabled: busy ? "She's working: stop her first" : false,
                detail: "Her conversation, scratchpad, plan and work log for this session go (her /clear). Edits she made to files stay." }),
            ] })}
            title={truncate(turn.text || "(empty turn)", 160)}>
      <span class="idx">{String(index + 1).padStart(2, "0")}</span>
      <span class="label">{truncate(turn.text || "(empty turn)", 46)}</span>
      {#if turn.time}<span class="id">{turn.time}</span>{/if}
    </button>
  {/each}
{:else}
  <div class="rail-empty">No turns yet. Ask Cerys from the composer.</div>
{/if}

<div class="rail-sep"></div>
<h2>Plan</h2>
{#if planLines}
  <details class="rail-note">
    <summary class="rail-note-top">
      <span class="rail-chip accent">plan</span><span>{planLines} lines</span>
    </summary>
    <pre class="rail-pre">{snapshot.plan}</pre>
  </details>
{:else}
  <div class="rail-empty">No plan in this turn.</div>
{/if}

<h2>Scratchpad</h2>
{#if scratchLines}
  <details class="rail-note">
    <summary class="rail-note-top"><span>{scratchLines} lines</span></summary>
    <pre class="rail-pre">{snapshot.scratchpad}</pre>
  </details>
{:else}
  <div class="rail-empty">Scratchpad is empty.</div>
{/if}

<div class="rail-sep"></div>
<div class="rail-foot">
  <span class="rail-count">{snapshot?.edits || 0} edits this session</span>
  {#if snapshot?.edits}
    <button class="btn sm danger" onclick={onRevertAll}
            title="Revert every file edit captured in this session's journal">
      Revert all
    </button>
  {/if}
  <button class="btn sm ghost" onclick={onClear} title="Clear the transcript view only; the session stays open">
    Clear view
  </button>
</div>
