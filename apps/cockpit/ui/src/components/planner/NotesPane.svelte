<script>
  // Notes: a searchable list and a Markdown editor that saves itself.
  import { onDestroy, onMount, untrack } from "svelte";
  import { ctx, deleteItem, deleteThing } from "../../lib/contextmenu.js";
  import { relativeTime } from "../../lib/format.js";
  import { renderMarkdown } from "../../lib/markdown.js";
  import { splitTags } from "../../lib/planner.js";

  let { focus = null, tick = 0, onFocused = () => {}, onCommand, onChanged = () => {}, onFlush = () => {} } = $props();

  const SAVE_AFTER = 700;     // ms of quiet before a save

  let notes = $state([]);
  let problems = $state([]);
  let query = $state("");
  let locked = $state("");
  let error = $state("");
  let loaded = $state(false);

  let draft = $state(null);   // { key, id, rev, title, body, tags, pinned, updated }
  let dirty = $state(false);
  let saving = $state(false);
  let saveError = $state("");
  let preview = $state(false);
  let titleEl = $state(null);
  let bodyEl = $state(null);

  let asked = 0;
  let nextKey = 0;
  let searchTimer = null;
  let saveTimer = null;
  let running = null;         // the save in flight
  const conflict = $derived(/changed somewhere else/.test(saveError));

  async function load() {
    const mine = ++asked;
    try {
      const found = await onCommand({ type: "planner_notes", query });
      if (mine !== asked) return;
      locked = found.locked ? found.error : "";
      notes = found.notes || [];
      problems = found.problems || [];
      error = "";
      // The open note changed on disk and nothing here is unsaved: show the new text.
      const row = draft?.id && notes.find((note) => note.id === draft.id);
      if (row && row.rev !== draft.rev && !dirty && !running) await useTheirs();
    } catch (err) {
      if (mine !== asked) return;
      error = err?.message || "Couldn't read the notes";
    }
    loaded = true;
  }

  function search(value) {
    query = value;
    clearTimeout(searchTimer);
    searchTimer = setTimeout(load, 180);
  }

  // ---- saving ----
  function edited() {
    dirty = true;
    if (conflict) return;     // the person chooses first
    clearTimeout(saveTimer);
    saveTimer = setTimeout(save, SAVE_AFTER);
  }

  async function save() {
    clearTimeout(saveTimer);
    while (running) await running;
    if (!draft || !dirty) return;
    const sent = draft;
    if (!sent.id && !sent.title.trim() && !sent.body.trim()) return;   // nothing written yet
    dirty = false;
    saving = true;
    running = (async () => {
      try {
        const { note } = await onCommand({
          type: "planner_note_save", id: sent.id, rev: sent.rev, title: sent.title, body: sent.body,
          tags: splitTags(sent.tags), pinned: sent.pinned });
        sent.id = note.id;
        sent.rev = note.rev;
        sent.updated = note.updated;
        saveError = "";
      } catch (err) {
        dirty = true;
        saveError = err?.message || "Couldn't save this note";
      }
    })();
    await running;
    running = null;
    saving = false;
    if (!saveError && !destroyed) { load(); onChanged(); }
  }

  /** Write anything unsaved now. False when it couldn't be written. */
  async function flush() {
    for (let tries = 0; tries < 3 && dirty; tries += 1) {
      await save();
      if (saveError) break;
      if (dirty && draft && !draft.id && !draft.title.trim() && !draft.body.trim()) return true;
    }
    return !dirty;
  }

  /** Before leaving the open note: save it, or ask. */
  async function leave() {
    if (await flush()) return true;
    return window.confirm(`This note isn't saved: ${saveError}\n\nLeave it and lose the changes?`);
  }

  function show(note) {
    clearTimeout(saveTimer);
    nextKey += 1;
    draft = note && { key: nextKey, id: note.id || "", rev: note.rev || "", title: note.title || "",
                      body: note.body || "", tags: (note.tags || []).join(", "), pinned: !!note.pinned,
                      updated: note.updated || "" };
    dirty = false;
    saveError = "";
  }

  async function open(id) {
    if (draft?.id === id || !(await leave())) return;
    try {
      show((await onCommand({ type: "planner_note", id })).note);
    } catch (err) {
      error = err?.message || "Couldn't open that note";
      load();
    }
  }

  async function create() {
    if (locked || !(await leave())) return;
    show({});
    preview = false;
    requestAnimationFrame(() => titleEl?.focus());
  }

  async function useTheirs() {
    try { show((await onCommand({ type: "planner_note", id: draft.id })).note); }
    catch (err) { saveError = err?.message || "Couldn't read the other version"; }
  }

  async function keepMine() {
    try {
      draft.rev = (await onCommand({ type: "planner_note", id: draft.id })).note.rev;
      saveError = "";
      dirty = true;
      await save();
    } catch (err) { saveError = err?.message || "Couldn't save this note"; }
  }

  function gone(id) {
    if (draft?.id === id) show(null);
    load();
    onChanged();
  }

  const nameOf = (note) => note.title || note.preview || "Untitled note";

  async function remove() {
    clearTimeout(saveTimer);
    while (running) await running;      // a new note gets its id from the save in flight
    if (!draft.id) { show(null); return; }
    const id = draft.id;
    const deleted = await deleteThing("planner_note", id, { name: `“${draft.title || "Untitled note"}”`, done: () => gone(id) });
    if (!deleted && dirty) edited();
  }

  function pin() { draft.pinned = !draft.pinned; edited(); }

  $effect(() => {
    const want = focus;
    if (!want) return;
    untrack(() => {
      if (want.tag) { query = `#${want.tag}`; load(); }
      if (want.create) create();
      onFocused();
    });
  });

  $effect(() => { if (tick) untrack(() => load()); });

  let destroyed = false;
  onMount(() => {
    load();
    onFlush(flush);
    window.addEventListener("focus", load);
    return () => window.removeEventListener("focus", load);
  });
  onDestroy(() => {
    destroyed = true;
    clearTimeout(searchTimer);
    onFlush(null);
    flush();
  });

  function keys(press) {
    if ((press.ctrlKey || press.metaKey) && press.key.toLowerCase() === "s") {
      press.preventDefault();
      save();
    }
  }
</script>

{#if locked}
  <div class="pad"><div class="empty"><strong>The Planner is encrypted and locked.</strong><br>Enter its password under “Unlock your data” at the top.</div></div>
{:else}
  <!-- svelte-ignore a11y_no_static_element_interactions -->
  <div class="notes" onkeydown={keys}>
    <section class="list" aria-label="Notes">
      <div class="list-bar">
        <input type="search" value={query} oninput={(e) => search(e.currentTarget.value)}
               placeholder="Search notes or #tag" aria-label="Search notes" maxlength="200">
        <button class="btn sm primary" onclick={create}>New note</button>
      </div>
      {#if error}<div class="review-note crit" role="alert">{error}</div>{/if}
      {#each problems as problem}<div class="review-note warn">{problem}</div>{/each}
      <div class="rows">
        {#each notes as note (note.id)}
          <button class="row" class:open={draft?.id === note.id} aria-current={draft?.id === note.id}
                  onclick={() => open(note.id)}
                  use:ctx={() => ({ title: nameOf(note), items: [
                    { label: "Open", run: () => open(note.id) },
                    deleteItem("planner_note", note.id, { name: `“${nameOf(note)}”`, done: () => gone(note.id) }),
                  ] })}>
            <span class="name">{#if note.pinned}<span class="pin" title="Pinned">◆</span>{/if}{nameOf(note)}</span>
            {#if note.title && note.preview}<span class="peek">{note.preview}</span>{/if}
            <span class="meta">{[relativeTime(note.updated), ...note.tags.map((tag) => `#${tag}`)].join(" · ")}</span>
          </button>
        {/each}
        {#if loaded && !notes.length && !error}
          <p class="faint">{query ? "No note matches." : "No notes yet."}</p>
        {/if}
      </div>
    </section>

    {#if draft}
      <section class="note" aria-label="Note">
        <div class="note-bar">
          <span class="status" class:bad={!!saveError} role="status">
            {saveError ? "Not saved" : saving ? "Saving…" : dirty ? "Unsaved changes" : draft.id ? `Saved ${relativeTime(draft.updated)}` : "New note"}
          </span>
          <button class="btn sm" aria-pressed={draft.pinned} onclick={pin}>{draft.pinned ? "Unpin" : "Pin"}</button>
          <button class="btn sm" aria-pressed={preview} onclick={() => { preview = !preview; }}>{preview ? "Edit" : "Preview"}</button>
          <button class="btn sm danger" onclick={remove}>Delete…</button>
        </div>
        {#if saveError}
          <div class="review-note crit" role="alert">
            {saveError}
            {#if conflict}
              <button class="btn sm" onclick={keepMine}>Keep my version</button>
              <button class="btn sm" onclick={useTheirs}>Load the other one</button>
            {:else}
              <button class="btn sm" onclick={save}>Try again</button>
            {/if}
          </div>
        {/if}
        <input class="title" bind:this={titleEl} bind:value={draft.title} oninput={edited} maxlength="200"
               placeholder="Title" aria-label="Title"
               onkeydown={(e) => { if (e.key === "Enter") { e.preventDefault(); bodyEl?.focus(); } }}>
        <input class="tags" bind:value={draft.tags} oninput={edited}
               placeholder="Tags, separated by commas" aria-label="Tags">
        {#if preview}
          <div class="page msg assistant"><div class="body">{@html renderMarkdown(draft.body)}</div></div>
        {:else}
          <textarea class="page" bind:this={bodyEl} bind:value={draft.body} oninput={edited}
                    placeholder="Write in Markdown…" aria-label="Note text"></textarea>
        {/if}
      </section>
    {:else}
      <div class="pad"><div class="empty">Pick a note, or start a new one.</div></div>
    {/if}
  </div>
{/if}

<style>
  .notes { flex:1; min-height:0; display:grid; grid-template-columns:280px minmax(0,1fr); }
  .pad { flex:1; padding:20px 24px; }
  .list { min-height:0; display:flex; flex-direction:column; border-right:1px solid var(--line); }
  .list-bar { display:flex; gap:7px; padding:12px; }
  .list-bar input { flex:1; min-width:0; padding:6px 9px; border-radius:7px; border:1px solid var(--line); background:var(--raised); outline:none; font-size:12px; }
  .list-bar input:focus { border-color:var(--silk); }
  .rows { flex:1; min-height:0; overflow:auto; padding:0 8px 14px; }
  .rows p { padding:4px 8px; font-size:12.5px; }
  .row { width:100%; display:flex; flex-direction:column; gap:2px; text-align:left; border:0; border-radius:8px; background:transparent; padding:8px 10px; }
  .row:hover { background:var(--raised); }
  .row.open { background:var(--overlay); }
  .row > span { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  .name { font-size:13px; font-weight:560; }
  .pin { color:var(--accent); font-size:9px; margin-right:6px; vertical-align:1px; }
  .peek { color:var(--ink-muted); font-size:12px; }
  .meta { color:var(--ink-faint); font-size:11px; }
  .note { min-width:0; min-height:0; display:flex; flex-direction:column; padding:12px 24px 18px; }
  .note-bar { display:flex; align-items:center; gap:7px; }
  .status { flex:1; color:var(--ink-faint); font-size:11.5px; }
  .status.bad { color:var(--crit); }
  .review-note { margin:8px 0 0; }
  .review-note::first-letter { text-transform:uppercase; }
  .list .review-note { margin:0 12px 8px; }
  .title, .tags { border:0; background:transparent; outline:none; padding:0; max-width:780px; }
  .title { margin-top:14px; font-size:21px; font-weight:640; letter-spacing:-.02em; }
  .tags { margin:5px 0 12px; color:var(--ink-muted); font-size:12px; }
  .page { flex:1; min-height:0; width:100%; max-width:780px; overflow:auto; }
  textarea.page { border:0; resize:none; outline:none; background:transparent; padding:0 12px 0 0; font-size:14px; line-height:1.65; }
  @media (max-width:900px) { .notes { grid-template-columns:210px minmax(0,1fr); } }
</style>
