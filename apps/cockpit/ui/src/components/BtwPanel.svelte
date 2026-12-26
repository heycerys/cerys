<script>
  import { renderMarkdown } from "../lib/markdown.js";

  let {
    btw = { active: false, question: "", text: "", notices: [] },
    onClose = () => {},
    onCopy = () => {},
  } = $props();

  let collapsed = $state(false);

  const notices = $derived(Array.isArray(btw?.notices) ? btw.notices : []);
  const answer = $derived(String(btw?.text || ""));
</script>

<div class="btw-panel" class:collapsed aria-label="Side question answer" role="dialog" tabindex="-1">
  <header class="btw-head">
    <button class="btw-collapse" type="button"
            aria-label={collapsed ? "Expand side answer" : "Collapse side answer"}
            title={collapsed ? "Expand" : "Collapse"}
            onclick={() => { collapsed = !collapsed; }}>
      {collapsed ? "▸" : "▾"}
    </button>
    <span class="btw-title">btw</span>
    {#if btw?.question}
      <span class="btw-question" title={btw.question}>{btw.question}</span>
    {/if}
    {#if btw?.active}<span class="btw-live" role="status">answering…</span>{/if}
    <span class="btw-spacer"></span>
    <button class="btw-btn" type="button" title="Copy the answer (c)"
            disabled={!answer}
            onclick={onCopy}>Copy</button>
    <button class="btw-btn close" type="button" title="Close (Esc)"
            aria-label="Close side question" onclick={onClose}>×</button>
  </header>

  {#if !collapsed}
    <div class="btw-body">
      {#if answer}
        <div class="btw-answer">{@html renderMarkdown(answer)}</div>
      {:else if btw?.active}
        <div class="btw-waiting">Thinking…</div>
      {:else}
        <div class="btw-waiting">No answer yet.</div>
      {/if}
      {#if answer && btw?.active}<span class="btw-cursor" aria-hidden="true"></span>{/if}
      {#each notices as notice}
        <div class="btw-notice" class:error={notice?.error}>{notice?.text || notice}</div>
      {/each}
    </div>
  {/if}

  <footer class="btw-foot">
    <span>Esc to exit and c to copy</span>
    <span class="btw-sep">·</span>
    <span>read-only side channel</span>
  </footer>
</div>

<style>
  .btw-panel {
    position: fixed;
    right: 18px;
    bottom: 92px;
    width: min(460px, calc(100vw - 36px));
    max-height: min(62vh, 620px);
    display: flex;
    flex-direction: column;
    z-index: 40;
    border: 1px solid var(--line-strong);
    border-radius: 12px;
    background: var(--raised);
    color: var(--ink);
    box-shadow: 0 18px 48px rgba(0, 0, 0, .42), 0 0 0 1px color-mix(in srgb, var(--amber) 22%, transparent);
    overflow: hidden;
  }
  .btw-panel.collapsed { max-height: none; }
  .btw-head {
    display: flex; align-items: center; gap: 7px;
    padding: 7px 9px;
    border-bottom: 1px solid var(--line);
    background: color-mix(in srgb, var(--amber) 7%, var(--overlay));
    min-width: 0;
  }
  .btw-title {
    font-size: 10px; letter-spacing: .14em; text-transform: uppercase;
    color: var(--amber); flex: 0 0 auto;
  }
  .btw-question {
    color: var(--ink-muted); font-size: 11.5px;
    overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
    min-width: 0;
  }
  .btw-live {
    flex: 0 0 auto; font-size: 10px; color: var(--mint);
  }
  .btw-spacer { flex: 1 1 auto; }
  .btw-collapse, .btw-btn {
    border: 1px solid var(--line); border-radius: 6px;
    background: var(--raised); color: var(--ink-muted);
    font: inherit; font-size: 11px; line-height: 1;
    padding: 4px 7px; cursor: pointer;
  }
  .btw-collapse { padding: 3px 6px; }
  .btw-collapse:hover, .btw-btn:hover:not(:disabled) {
    color: var(--ink); border-color: var(--line-strong);
  }
  .btw-btn:disabled { opacity: .4; cursor: not-allowed; }
  .btw-btn.close { padding: 3px 7px; font-size: 13px; }
  .btw-body {
    padding: 10px 12px;
    overflow-y: auto;
    min-height: 48px;
    font-size: 12.5px;
    line-height: 1.55;
  }
  .btw-answer :global(p) { margin: 0 0 8px; }
  .btw-answer :global(p:last-child) { margin-bottom: 0; }
  .btw-answer :global(pre) {
    margin: 8px 0; padding: 8px 10px; overflow-x: auto;
    background: var(--base); border: 1px solid var(--line);
    border-radius: 8px; font-size: 11.5px;
  }
  .btw-answer :global(code) {
    background: var(--base); border-radius: 4px; padding: 1px 4px;
    font-size: .94em;
  }
  .btw-answer :global(pre code) { background: transparent; padding: 0; }
  .btw-answer :global(ul), .btw-answer :global(ol) { margin: 6px 0; padding-left: 20px; }
  .btw-answer :global(h1), .btw-answer :global(h2), .btw-answer :global(h3), .btw-answer :global(h4) {
    margin: 10px 0 5px; font-size: 13px; color: var(--silk-bright);
  }
  .btw-answer :global(blockquote) {
    margin: 6px 0; padding-left: 9px; border-left: 2px solid var(--line-strong);
    color: var(--ink-muted);
  }
  .btw-answer :global(table) { border-collapse: collapse; width: 100%; }
  .btw-answer :global(th), .btw-answer :global(td) {
    border: 1px solid var(--line); padding: 4px 6px; text-align: left;
  }
  .btw-waiting { color: var(--ink-faint); font-style: italic; }
  .btw-cursor {
    display: inline-block; width: 6px; height: 12px; margin-left: 2px;
    vertical-align: -2px; background: var(--amber);
    animation: btw-blink 1s steps(2, start) infinite;
  }
  @keyframes btw-blink { 50% { opacity: 0; } }
  .btw-notice {
    margin-top: 7px; padding: 5px 7px; border-radius: 6px;
    background: var(--overlay); color: var(--ink-muted); font-size: 11.5px;
  }
  .btw-notice.error { color: var(--crit); }
  .btw-foot {
    display: flex; align-items: center; gap: 6px;
    padding: 5px 10px;
    border-top: 1px solid var(--line);
    background: var(--base);
    color: var(--ink-faint);
    font-size: 10.5px;
  }
  .btw-sep { opacity: .6; }
</style>
