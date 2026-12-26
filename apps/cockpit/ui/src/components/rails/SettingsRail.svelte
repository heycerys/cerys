<script>
  import { SETTINGS_SECTIONS } from "../../lib/settings.js";

  let { section = "general", onSection = () => {} } = $props();
</script>

<div class="rail-scroll">
  <h2>Settings</h2>
  {#each SETTINGS_SECTIONS as [id, glyph, label]}
    <button class="rail-item" class:active={section === id} onclick={() => onSection(id)}>
      <span class="glyph">{glyph}</span>{label}
    </button>
  {/each}
  <div class="rail-sep"></div>
  <div class="rail-note">
    <div class="rail-note-top">Kept on this computer</div>
    <div class="rail-note-preview">Changes are saved as you make them. The places these settings came from still work.</div>
  </div>
</div>
