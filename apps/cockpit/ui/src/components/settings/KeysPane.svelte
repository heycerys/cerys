<script>
  // Which programs on this computer may use Cerys's model. The page never receives a key, only the file it is in.
  import { ADDONS } from "../../lib/addons.js";

  let { onCommand, onView = () => {} } = $props();
  const keyed = ADDONS.filter((one) => one.keys).map((one) => [one.tab, ...one.keys]);

  let data = $state(null);
  let name = $state("");
  let made = $state("");
  let error = $state("");

  $effect(() => { run({ type: "settings_keys" }); });

  async function run(command) {
    error = "";
    try {
      data = await onCommand(command);
      return data;
    } catch (e) {
      error = e?.message || "That didn't work";
      return null;
    }
  }

  async function add(event) {
    event.preventDefault();
    const answer = await run({ type: "settings_key_add", name: name.trim() });
    if (answer) { made = `${name.trim()}: its key is in ${answer.file}`; name = ""; }
  }

  async function revoke(program) {
    if (!window.confirm(`Remove ${program}'s key?\n\nIt stops working at once.`)) return;
    made = "";
    await run({ type: "settings_key_revoke", name: program, confirm: true });
  }
</script>

<div class="scan-card">
  <div class="scan-card-head"><div class="grow"><h2>Programs that may use Cerys's model</h2>
    <p class="fine faint">A program with a key can ask her model a question, only from this computer. It gets no tools, no memory
      and none of your chats.</p></div></div>
  {#if !data && !error}
    <div class="empty">Reading the keys…</div>
  {:else if data?.available === false}
    <div class="empty">Cerys's program keys aren't available here.</div>
  {:else if data}
    {#if data.keys.length}
      <div class="table-wrap"><table>
        <thead><tr><th>Program</th><th>Made</th><th></th></tr></thead>
        <tbody>{#each data.keys as key (key.name)}
          <tr class="still"><td class="mono">{key.name}</td><td>{key.made}</td>
            <td class="end"><button class="btn sm danger" onclick={() => revoke(key.name)}>Remove</button></td></tr>
        {/each}</tbody>
      </table></div>
    {:else}<div class="empty">No program has a key.</div>{/if}
    <form class="toolbar-row after" onsubmit={add}>
      <input class="input" bind:value={name} placeholder="Program name, like notes-app" aria-label="Program name"
             spellcheck="false" maxlength="24">
      <button class="btn" type="submit" disabled={!name.trim()}>Make a key</button>
    </form>
    {#if made}<p class="fine muted">{made}. Point the program at that file.</p>{/if}
  {/if}
  {#if error}<div class="notice error" role="alert">{error}</div>{/if}
</div>

<div class="scan-card">
  <div class="scan-card-head"><div class="grow"><h2>Keys in other tabs</h2>
    <p class="fine faint">These belong to one app each, so they are set there.</p></div></div>
  <div class="scan-actions">
    {#each keyed as [tab, label, section] (tab)}<button class="btn" onclick={() => onView(tab, section)}>{label}</button>{/each}
    <button class="btn" onclick={() => onView("thinktank", "settings")}>Think Tank settings</button>
    <button class="btn" onclick={() => onView("model", "connection")}>Model connection</button>
  </div>
</div>

<style>
  .fine { font-size:11px; line-height:1.5; margin:4px 0 0; }
  .after { margin:12px 0 0; }
  .end { text-align:right; }
  .still td { cursor:default; }
  .notice.error { margin-top:10px; border-left-color:var(--crit); color:var(--crit); }
</style>
