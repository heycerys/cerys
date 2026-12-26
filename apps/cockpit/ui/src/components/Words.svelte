<script>
  // One answer of hers. While it arrives, finished blocks keep their elements (a selection, an opened code block); only the last one is drawn again.
  import { renderBlocks, WordsReader } from "../lib/markdown.js";

  let { text = "", streaming = false } = $props();
  const reader = new WordsReader();
  const TIP = '<span class="cursor"></span>';
  const blocks = $derived(renderBlocks(text, { reader, live: streaming, tip: TIP }));
</script>

{#each blocks as html, index (index)}{@html html}{/each}{#if streaming && !blocks.length}{@html TIP}{/if}
