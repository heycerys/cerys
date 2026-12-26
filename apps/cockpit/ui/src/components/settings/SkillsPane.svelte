<script>
  // Her skills (ADR-0044, skills_control.py): the same list as on the phone and behind / in the Repl.
  let { onCommand } = $props();

  let info = $state(null);
  let open = $state(null);           // the one being read or written: {name, description, text, source, fresh}
  let said = $state("");
  let error = $state("");
  let busy = $state(false);

  const order = { user: 0, builtin: 1 };
  const rows = $derived([...(info?.items || [])].sort((a, b) => (order[a.source] ?? 2) - (order[b.source] ?? 2) || a.name.localeCompare(b.name)));

  $effect(() => { load(); });

  async function load() {
    try { info = await onCommand({ type: "skills_list" }); } catch (e) { info = { available: false, error: e?.message || "Couldn't look", items: [] }; }
  }

  async function run(work) {
    busy = true;
    error = said = "";
    try { await work(); } catch (e) { error = e?.message || "That didn't work"; } finally { busy = false; }
  }

  const read = (skill) => run(async () => { open = { ...(await onCommand({ type: "skill_get", name: skill.name })), fresh: false }; });
  const write = () => { error = said = ""; open = { name: "", description: "", text: "", source: "user", fresh: true }; };

  const save = (event) => {
    event.preventDefault();
    run(async () => {
      const kept = await onCommand({ type: "skill_save", name: open.name, description: open.description, text: open.text, new: open.fresh });
      open = null;
      said = `Saved. Use it with /${kept.name}, or she takes it when a task fits.`;
      await load();
    });
  };

  async function toggle(event, skill) {
    const box = event.currentTarget;
    await run(async () => { await onCommand({ type: "skill_switch", name: skill.name, on: box.checked }); await load(); });
    box.checked = !!info?.items?.find((s) => s.name === skill.name)?.on;
  }

  function remove() {
    if (!window.confirm(`Delete the skill "${open.name}"?\n\nIt goes on the phone and in both Repls too.`)) return;
    run(async () => { await onCommand({ type: "skill_delete", name: open.name, confirm: true }); open = null; said = "Deleted."; await load(); });
  }
</script>

<div class="scan-card">
  <div class="scan-card-head">
    <div class="grow"><h2>Skills</h2>
      <p class="fine faint">How she does certain tasks. She takes one by herself when it fits; you choose one with / in the Repl or on the phone. Or tell her: "keep how we just did this as a skill".</p></div>
    {#if !open}<button class="btn sm primary" onclick={write} disabled={!info?.available}>New skill</button>{/if}
  </div>
  {#if error}<div class="notice error" role="alert">{error}</div>{/if}
  {#if said}<p class="fine" role="status">{said}</p>{/if}
  {#if open}
    <form class="skill-form" onsubmit={save}>
      {#if open.fresh}
        <label class="scan-field"><span>Name</span><input id="skill-name" type="text" maxlength="48" placeholder="release-notes" bind:value={open.name}></label>
      {:else}<h3 class="skill-title">/{open.name}</h3>{/if}
      <label class="scan-field"><span>When she should use it</span><textarea id="skill-when" rows="2" maxlength="400" placeholder="Write release notes. For &quot;what's new&quot; and before a release." bind:value={open.description}></textarea></label>
      <label class="scan-field"><span>What to do</span><textarea id="skill-text" class="skill-text" rows="16" maxlength="30000" spellcheck="false" bind:value={open.text}></textarea></label>
      <p class="fine faint">{open.source === "user" ? "She follows this whenever a task fits. Nothing secret belongs in it." : "A built-in skill. Saving makes your own version, which she uses instead."}</p>
      <div class="skill-actions">
        <button class="btn primary" type="submit" disabled={busy || !open.name.trim() || !open.description.trim() || !open.text.trim()}>Save</button>
        <button class="btn" type="button" onclick={() => { open = null; error = ""; }}>Close</button>
        {#if open.source === "user" && !open.fresh}<button class="btn danger" type="button" disabled={busy} onclick={remove}>Delete</button>{/if}
      </div>
    </form>
  {:else if !info}<div class="empty">Reading her skills…</div>
  {:else if !info.available}<div class="empty">{info.error}</div>
  {:else}
    <div class="skill-list">
      {#each rows as skill (skill.name)}
        <div class="skill-row" class:off={!skill.on}>
          <button class="skill-open" onclick={() => read(skill)}>
            <span class="skill-name">/{skill.name}</span>
            {#if skill.source === "user"}<span class="chip">yours</span>{/if}
            {#if !skill.phone}<span class="chip">Repls only</span>{:else if !skill.desk}<span class="chip">phone only</span>{/if}
            <span class="skill-what">{skill.description}</span>
          </button>
          <input type="checkbox" checked={skill.on} disabled={busy} aria-label={`Use ${skill.name}`} onchange={(e) => toggle(e, skill)}>
        </div>
      {/each}
    </div>
  {/if}
</div>

<style>
  .skill-list { display: flex; flex-direction: column; margin-top: 8px; }
  .skill-row { display: flex; align-items: center; gap: 10px; border-top: 1px solid var(--line); }
  .skill-row.off .skill-open { opacity: .55; }
  .skill-open { flex: 1; min-width: 0; display: flex; flex-wrap: wrap; align-items: center; gap: 4px 8px; padding: 9px 4px; border: 0; background: none; color: var(--ink); text-align: left; cursor: pointer; }
  .skill-open:hover .skill-name { text-decoration: underline; }
  .skill-name { font-family: var(--mono, monospace); font-size: 12.5px; color: var(--mint); }
  .skill-what { flex-basis: 100%; font-size: 12px; color: var(--ink-muted); }
  .skill-form { display: flex; flex-direction: column; gap: 12px; margin-top: 10px; }
  .skill-form textarea { width: 100%; resize: vertical; }
  .skill-title { margin: 0; font-family: var(--mono, monospace); }
  .skill-text { font-family: var(--mono, monospace); font-size: 12px; line-height: 1.5; }
  .skill-actions { display: flex; gap: 8px; }
</style>
