<script>
  // Models behind an address and a key (slots_control.py, Cerys's scripts/api_models.py). None until the owner adds one, and
  // no company is suggested. A key goes out of this form once and its field is emptied; no answer ever holds one.
  let { apis = [], current = "", working = false, onCommand, onReload = async () => {} } = $props();

  let open = $state(false);
  let address = $state("");
  let key = $state("");
  let title = $state("");
  let model = $state("");
  let context = $state(65536);
  let here = $state(false);
  let names = $state([]);
  let busy = $state("");
  let error = $state("");
  let message = $state("");
  let newKeyFor = $state("");
  let newKey = $state("");

  const onLoopback = $derived(/^https?:\/\/(localhost|127\.\d+\.\d+\.\d+|\[::1\])([:/]|$)/i.test(address.trim()));

  function clear() {
    address = key = title = model = "";
    context = 65536;
    here = false;
    names = [];
  }

  async function run(what, work) {
    busy = what;
    error = "";
    message = "";
    try { await work(); }
    catch (e) { error = e?.message || "That didn't work"; }
    finally { busy = ""; }
  }

  const find = () => run("find", async () => {
    names = (await onCommand({ type: "slots_api_models", address, key })).models;
    if (names.length && !names.includes(model)) model = names[0];
    if (!names.length) message = "It answered, but lists no models. Type the model's name.";
  });

  const add = () => run("add", async () => {
    const can = await onCommand({ type: "slots_api_add", title: title.trim(), address, key, model: model.trim(),
                                  context: Number(context), on_this_computer: onLoopback && here });
    clear();
    open = false;
    message = `${can.added} works and is on the list. ${can.tools ? "It can use tools" : "It can't use tools, so she can only talk with it"}`
      + `${can.pictures ? " and see pictures." : ", and it can't see pictures."} Put it in a slot to use it.`;
    await onReload();
  });

  const saveKey = (api) => run("key", async () => {
    const value = newKey;
    newKey = "";
    await onCommand({ type: "slots_api_key", name: api.name, key: value });
    newKeyFor = "";
    message = `New key saved for ${api.title}.`;
    await onReload();
  });

  function remove(api) {
    const used = api.name === current ? " She goes back to the model on this computer." : "";
    if (!window.confirm(`Remove ${api.title}?\n\nIts key is deleted too.${used}`)) return;
    run("remove", async () => {
      await onCommand({ type: "slots_api_remove", name: api.name, confirm: true });
      await onReload();
    });
  }
</script>

<div class="scan-card api-models">
  <div class="scan-card-head">
    <div class="grow"><h2>API models</h2>
      <p class="fine faint">A model you reach by an address and a key, usually on another company's computers. While one is active, your
        conversations go there. The Planner stays closed to it, and other programs keep using the model on this computer.</p></div>
    {#if !open}<button class="btn sm" disabled={working} onclick={() => { open = true; message = ""; }}>Add a model</button>{/if}
  </div>

  {#if message}<p class="small muted" role="status">{message}</p>{/if}
  {#if apis.length}
    <div class="table-wrap"><table>
      <thead><tr><th>Name</th><th>Runs at</th><th>Can</th><th>Key</th><th></th></tr></thead>
      <tbody>{#each apis as api (api.name)}
        <tr class="still" data-api={api.name}>
          <td><div class="title">{api.title}</div><div class="fine faint mono">{api.model}</div></td>
          <td><span class="chip" class:warn={api.remote}>{api.remote ? "Leaves this computer" : "This computer"}</span><div class="fine faint mono">{api.where}</div></td>
          <td>{["talk", api.tools && "tools", api.pictures && "pictures"].filter(Boolean).join(", ")}</td>
          <td>{api.key_set ? "set" : "not set"}</td>
          <td class="end">
            <button class="btn sm ghost" disabled={working || !!busy} onclick={() => { newKeyFor = newKeyFor === api.name ? "" : api.name; newKey = ""; }}>New key</button>
            <button class="btn sm danger" disabled={working || !!busy} onclick={() => remove(api)}>Remove</button></td>
        </tr>
        {#if newKeyFor === api.name}
          <tr class="still"><td colspan="5"><form class="toolbar-row" onsubmit={(e) => { e.preventDefault(); saveKey(api); }}>
            <input class="input" type="password" bind:value={newKey} autocomplete="off" placeholder="Paste the new key" aria-label="New key">
            <button class="btn" type="submit" disabled={!newKey.trim() || !!busy}>Save</button></form></td></tr>
        {/if}
      {/each}</tbody>
    </table></div>
  {/if}

  {#if open}
    <form onsubmit={(e) => { e.preventDefault(); add(); }} class:gap={apis.length}>
      <div class="scan-form">
        <label class="scan-field"><span>Address</span>
          <input id="api-address" bind:value={address} oninput={() => { names = []; }} placeholder="https://…/v1" spellcheck="false" autocomplete="off"></label>
        <label class="scan-field"><span>Key</span>
          <input id="api-key" type="password" bind:value={key} autocomplete="off"></label>
        <label class="scan-field"><span>Model</span>
          {#if names.length}
            <select id="api-model" bind:value={model}>{#each names as n}<option value={n}>{n}</option>{/each}</select>
          {:else}
            <input id="api-model" bind:value={model} placeholder="Its exact name, or find it" spellcheck="false">
          {/if}</label>
        <label class="scan-field"><span>Name in Cerys Desktop</span>
          <input id="api-title" bind:value={title} maxlength="60" placeholder={model || "What you want to call it"}></label>
        <label class="scan-field"><span>Context size <span class="fine">· tokens, from its maker's page</span></span>
          <input type="number" min="4096" max="4000000" bind:value={context}></label>
      </div>
      {#if onLoopback}
        <div class="scan-flags after"><label><input type="checkbox" bind:checked={here}>
          This program runs the model here itself and passes nothing on. Only then can the Planner be used with it.</label></div>
      {/if}
      <div class="scan-actions after">
        <button class="btn" type="button" disabled={!address.trim() || !!busy || working} onclick={find}>{busy === "find" ? "Asking…" : "Find models"}</button>
        <button class="btn primary" type="submit" disabled={!address.trim() || !model.trim() || !!busy || working}>{busy === "add" ? "Testing…" : "Test and add"}</button>
        <button class="btn ghost" type="button" disabled={!!busy} onclick={() => { clear(); open = false; error = ""; }}>Cancel</button>
      </div>
      <p class="fine faint">The test sends up to four fixed questions to that address, with nothing of yours in them; it can cost a tiny amount.
        The key is kept in a file only your account can read. It is not encrypted, because your phone needs it while Cerys Desktop is locked.</p>
    </form>
  {/if}
  {#if error}<div class="notice error" role="alert">{error}</div>{/if}
</div>

<style>
  .fine { font-size:11px; line-height:1.5; margin:4px 0 0; }
  .small { font-size:11.5px; line-height:1.5; margin:0 0 10px; }
  .title { color:var(--ink); }
  .gap { margin-top:14px; }
  .after { margin-top:12px; }
  .end { text-align:right; white-space:nowrap; }
  .still td { cursor:default; vertical-align:top; }
  .toolbar-row { margin:0; }
  .notice.error { margin-top:10px; border-left-color:var(--crit); color:var(--crit); }
</style>
