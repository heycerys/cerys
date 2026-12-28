<script>
  // MCP servers (mcp_control.py): other programs whose tools she may use. The same list as /mcp in the Repl.
  let { onCommand } = $props();

  let info = $state(null);
  let fresh = $state(null);          // the one being added: {name, what}
  let tools = $state({});            // name -> what the last check said
  let said = $state("");
  let error = $state("");
  let busy = $state("");

  const far = $derived(/^https?:\/\//.test(fresh?.what.trim() || ""));

  $effect(() => { load(); });

  async function load() {
    try { info = await onCommand({ type: "mcp_list" }); } catch (e) { info = { available: false, error: e?.message || "Couldn't look", items: [] }; }
  }

  async function run(what, work, done = "") {
    busy = what;
    error = said = "";
    try { await work(); said = done; } catch (e) { error = e?.message || "That didn't work"; } finally { busy = ""; await load(); }
  }

  const add = (event) => {
    event.preventDefault();
    const { name, what } = fresh;
    if (!window.confirm(`${far ? info.warn.address : info.warn.program}\n\nAdd "${name.trim()}"?`)) return;
    run("add", async () => { await onCommand({ type: "mcp_add", name: name.trim(), what: what.trim(), confirm: true }); fresh = null; }, `Added. ${info.later}`);
  };

  const check = (server) => run(server.name, async () => { tools = { ...tools, [server.name]: await onCommand({ type: "mcp_check", name: server.name }) }; });

  const toggle = (event, server) => run(server.name, () => onCommand({ type: "mcp_switch", name: server.name, on: event.currentTarget.checked }), info.later);

  function permit(event, server) {
    const permission = event.currentTarget.value;
    if (permission === "trust" && !window.confirm(`She then uses the tools of "${server.name}" without asking, like her own. Do that?`)) {
      event.currentTarget.value = server.permission;
      return;
    }
    run(server.name, () => onCommand({ type: "mcp_permission", name: server.name, permission, confirm: true }), info.later);
  }

  function remove(server) {
    if (!window.confirm(`Take "${server.name}" off the list?\n\nThe program itself stays on this computer.`)) return;
    run(server.name, () => onCommand({ type: "mcp_remove", name: server.name, confirm: true }), `Removed. ${info.later}`);
  }
</script>

<div class="scan-card">
  <div class="scan-card-head">
    <div class="grow"><h2>MCP servers</h2>
      <p class="fine faint">Other programs whose tools she may use: a video editor, a database, a calendar somewhere else. One list for the app, the phone and the terminal.</p></div>
    {#if !fresh}<button class="btn sm primary" onclick={() => { error = said = ""; fresh = { name: "", what: "" }; }} disabled={!info?.available}>Add a server</button>{/if}
  </div>
  {#if error}<div class="notice error" role="alert">{error}</div>{/if}
  {#if said}<p class="fine" role="status">{said}</p>{/if}
  {#if fresh}
    <form class="mcp-form" onsubmit={add}>
      <label class="scan-field"><span>Name</span><input id="mcp-name" type="text" maxlength="32" placeholder="calendar" bind:value={fresh.name}></label>
      <label class="scan-field"><span>Program with its arguments, or an address</span>
        <input id="mcp-what" class="mono" type="text" maxlength="2000" spellcheck="false" autocomplete="off" placeholder="calendar-mcp --stdio" bind:value={fresh.what}></label>
      <p class="fine faint">{far ? info.warn.address : info.warn.program}</p>
      <div class="mcp-actions">
        <button class="btn primary" type="submit" disabled={!!busy || !fresh.name.trim() || !fresh.what.trim()}>Add</button>
        <button class="btn" type="button" onclick={() => { fresh = null; error = ""; }}>Close</button>
      </div>
    </form>
  {/if}
  {#if !info}<div class="empty">Reading the list…</div>
  {:else if !info.available}<div class="empty">{info.error}</div>
  {:else if !info.items.length}{#if !fresh}<div class="empty">No server yet.</div>{/if}
  {:else}
    <div class="mcp-list">
      {#each info.items as server (server.name)}
        <div class="mcp-row" class:off={!server.enabled} data-server={server.name}>
          <div class="mcp-text">
            <strong>{server.name}</strong> {#if server.kind === "address"}<span class="chip warn">leaves this computer</span>{/if}
            <div class="mono fine">{server.where}</div>
            {#if server.env.length}<div class="fine faint">Sets {server.env.join(", ")}</div>{/if}
            {#if tools[server.name]}
              {@const got = tools[server.name]}
              {#if got.ok}<div class="fine" role="status">Answers, with {got.tools.length} tools: {got.tools.map((t) => t.name).join(", ")}</div>
              {:else}<div class="fine warn-text" role="status">{got.error}</div>{/if}
            {/if}
          </div>
          <select aria-label={`Does she ask before she uses ${server.name}?`} value={server.permission} disabled={!!busy} onchange={(e) => permit(e, server)}>
            <option value="confirm">Asks each time</option><option value="trust">Like her own tools</option>
            {#if !["confirm", "trust"].includes(server.permission)}<option value={server.permission} disabled>{server.permission_text}</option>{/if}
          </select>
          <button class="btn sm" disabled={!!busy} onclick={() => check(server)}>{busy === server.name ? "Working…" : "Check"}</button>
          <button class="btn sm ghost" disabled={!!busy} aria-label={`Remove ${server.name}`} onclick={() => remove(server)}>Remove</button>
          <input type="checkbox" checked={server.enabled} disabled={!!busy} aria-label={`Use ${server.name}`} onchange={(e) => toggle(e, server)}>
        </div>
      {/each}
    </div>
  {/if}
</div>

<style>
  .mcp-list { display: flex; flex-direction: column; margin-top: 8px; }
  .mcp-row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 10px; padding: 9px 4px; border-top: 1px solid var(--line); }
  .mcp-row.off .mcp-text { opacity: .55; }
  .mcp-text { flex: 1 1 260px; min-width: 0; overflow-wrap: anywhere; }
  .mcp-form { display: flex; flex-direction: column; gap: 12px; margin: 10px 0; }
  .mcp-form input { width: 100%; }
  .mcp-actions { display: flex; gap: 8px; }
  .fine { font-size: 11.5px; }
  .warn-text { color: var(--warn, var(--ink)); }
  select { padding: 4px 7px; border-radius: 7px; border: 1px solid var(--line-strong); background: var(--base); color: var(--ink); font: inherit; font-size: 11.5px; }
</style>
