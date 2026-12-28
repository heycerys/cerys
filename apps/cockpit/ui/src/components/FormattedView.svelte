<script>
  // A file as it is meant to look (lib/formatted.js). It follows what is typed; nothing in it can be changed or opens anything.
  import { MAX_FORMATTED, MAX_ROWS, plainer, rowsOf, separatorOf, viewOf } from "../lib/formatted.js";
  import { loadColours, renderMarkdown } from "../lib/markdown.js";

  let { language = "", text = "" } = $props();

  let coloured = $state(false);
  const kind = $derived(viewOf(language));
  const part = $derived(text.length > MAX_FORMATTED ? text.slice(0, MAX_FORMATTED) : text);
  const html = $derived.by(() => { void coloured; return kind === "page" ? renderMarkdown(plainer(part)) : ""; });
  const table = $derived(kind === "table" ? rowsOf(part, separatorOf(language, part)) : null);

  $effect(() => { if (kind === "page") loadColours().then(() => { coloured = true; }); });
</script>

<div class="formatted" role="document" aria-label="The file as it is meant to look">
  {#if text.length > MAX_FORMATTED}<p class="fine faint">A long file: only its beginning is shown here.</p>{/if}
  {#if kind === "page"}
    <div class="page msg assistant"><div class="body">{@html html}</div></div>
  {:else if table}
    {#if table.total > MAX_ROWS + 1}<p class="fine faint">The first {MAX_ROWS} of {table.total - 1} rows.</p>{/if}
    <div class="table-wrap"><table>
      <thead><tr>{#each table.rows[0] || [] as cell}<th>{cell}</th>{/each}</tr></thead>
      <tbody>{#each table.rows.slice(1) as row}<tr class="still">{#each row as cell}<td>{cell}</td>{/each}</tr>{/each}</tbody>
    </table></div>
  {/if}
</div>

<style>
  .formatted { flex: 1; min-width: 0; overflow: auto; padding: 22px 30px 60px; background: var(--base); }
  .page { max-width: 860px; margin: 0 auto; }
  .page .body { user-select: text; }
  .formatted .page .body :global(h1) { font-size: 24px; margin: 26px 0 12px; }
  .formatted .page .body :global(h2) { font-size: 18.5px; margin: 26px 0 10px; padding-bottom: 6px; border-bottom: 1px solid var(--line); }
  .formatted .page .body :global(h3) { font-size: 15.5px; margin: 20px 0 8px; }
  .formatted .page .body :global(h4) { font-size: 13.5px; }
  .fine { margin: 0 0 12px; font-size: 11.5px; }
  td, th { white-space: pre-wrap; user-select: text; }
</style>
