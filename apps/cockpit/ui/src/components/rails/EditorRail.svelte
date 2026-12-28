<script>
  let { surface = null } = $props();
</script>

<h2>Editor</h2>
<div class="rail-status">
  <span class="live-dot" style="background:var(--mint)"></span>
  <span>native workspace</span>
</div>
<div class="rail-empty">
  Native editor over one confined root. Files are real files; saves are atomic.
</div>

<h2>Shortcuts</h2>
<div class="rail-card">
  <dl class="rail-kv">
    <dt>save</dt><dd>Ctrl+S</dd>
    <dt>quick open</dt><dd>Ctrl+P</dd>
    <dt>terminal</dt><dd>Ctrl+`</dd>
    <dt>sidebar</dt><dd>Ctrl+B</dd>
    <dt>formatted</dt><dd>Ctrl+Shift+M</dd>
  </dl>
</div>

<h2>Tree</h2>
<div class="rail-empty">
  Right-click a file or folder for New file, New folder, Rename and Delete.
  The filter narrows the loaded tree; quick open searches the whole root.
</div>

<h2>Terminal</h2>
<div class="rail-card">
  <div class="rail-card-top">
    <span class="live-dot" style="background:var(--silk)"></span>
    <span class="rail-card-title">integrated shell</span>
    <span class="rail-chip">local</span>
  </div>
  <dl class="rail-kv">
    <dt>cwd</dt><dd>workspace root</dd>
    <dt>shell</dt><dd>$SHELL</dd>
    <dt>scope</dt><dd>your user, local only</dd>
  </dl>
</div>

<div class="rail-sep"></div>
<div class="rail-note">
  <div class="rail-note-top"><span class="rail-chip accent">editor</span><span>owner-only</span></div>
  <div class="rail-note-preview">
    The GUI editor is standalone; it does not embed the editor TUI. Run the
    original TUI separately with <code>cerys-desktop editor</code> or from the
    <code>cerys-desktop</code> workspace tabs.
  </div>
</div>

{#if surface && surface.hint}
  <div class="rail-note">
    <div class="rail-note-top"><span class="rail-chip">TUI</span><span>optional</span></div>
    <div class="rail-note-preview">{surface.hint}</div>
  </div>
{/if}
