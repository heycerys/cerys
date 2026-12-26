<script>
  // What she looked at (ADR-0044): small pictures in a row, a click shows one whole. The window only knows their ids; her desk gives the picture.
  import { ctx } from "../lib/contextmenu.js";

  let { shots = [], onCommand = async () => ({}), onSave = () => {}, onOpen = () => {} } = $props();

  let data = $state({});             // id -> data URL, or "" when it isn't kept any more
  let whole = $state(null);
  let box = $state(null);

  $effect(() => {
    for (const shot of shots) {
      if (shot.id in data) continue;
      data[shot.id] = null;
      onCommand({ type: "picture", id: shot.id }).then((got) => { data[shot.id] = /^data:image\//.test(got?.data || "") ? got.data : ""; }, () => { data[shot.id] = ""; });
    }
  });
  $effect(() => { if (whole) box?.focus(); });

  const menu = (shot) => () => ({
    title: shot.name,
    items: [
      { label: "Show it large", run: () => { whole = shot; } },
      { label: "Open in your picture viewer", run: () => onOpen(shot.id) },
      { label: "Save to downloads", run: () => onSave(shot.id) },
    ],
  });
</script>

<div class="shots">
  {#each shots as shot (shot.id)}
    <button class="shot" disabled={data[shot.id] === ""} aria-label={`She looked at ${shot.name}`} use:ctx={menu(shot)} onclick={() => { whole = shot; }}>
      {#if data[shot.id]}<img src={data[shot.id]} alt="">{:else}<span class="shot-gone">{data[shot.id] === "" ? "Not kept any more" : "…"}</span>{/if}
      <span class="shot-name">{shot.name}</span>
    </button>
  {/each}
</div>

{#if whole}
  <div class="lightbox" role="dialog" aria-modal="true" aria-label={whole.name} tabindex="-1" bind:this={box}
       onclick={(event) => { if (event.target === event.currentTarget) whole = null; }}
       onkeydown={(event) => { if (event.key === "Escape") { event.stopPropagation(); whole = null; } }}>
    <div class="shot-whole">
      <img src={data[whole.id]} alt={whole.name}>
      <div class="shot-bar">
        <span class="shot-title">{whole.name}</span>
        <button class="btn sm" onclick={() => onOpen(whole.id)}>Open in viewer</button>
        <button class="btn sm primary" onclick={() => onSave(whole.id)}>Save</button>
        <button class="btn sm" onclick={() => { whole = null; }}>Close</button>
      </div>
    </div>
  </div>
{/if}

<style>
  .shots { display: flex; gap: 10px; margin: 8px 0 12px; overflow-x: auto; padding: 1px 1px 4px; }
  .shot { flex: none; display: flex; flex-direction: column; gap: 5px; max-width: 340px; padding: 0; border: 0; background: none; text-align: left; cursor: zoom-in; }
  .shot img { display: block; height: 180px; max-width: 100%; object-fit: cover; object-position: top; border-radius: 9px; box-shadow: 0 0 0 1px var(--line); }
  .shot:hover img { box-shadow: 0 0 0 1px var(--line-strong); }
  .shot-gone { display: grid; place-items: center; width: 160px; height: 90px; border: 1px dashed var(--line); border-radius: 9px; font-size: 11px; color: var(--ink-faint); }
  .shot-name { max-width: 320px; font-size: 11px; color: var(--ink-faint); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .shot-whole { display: flex; flex-direction: column; max-width: 94vw; max-height: 92vh; background: var(--raised); border: 1px solid var(--line-strong); border-radius: 12px; overflow: hidden; box-shadow: var(--shadow); }
  .shot-whole img { min-height: 0; max-width: 100%; max-height: calc(92vh - 50px); object-fit: contain; background: var(--void); }
  .shot-bar { display: flex; align-items: center; gap: 8px; padding: 9px 12px; }
  .shot-title { flex: 1; min-width: 0; font-size: 12px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
</style>
