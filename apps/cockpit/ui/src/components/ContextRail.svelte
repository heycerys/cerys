<script>
  import { ctx, copyText, askCerys, deleteItem } from "../lib/contextmenu.js";
  import { relativeTime, statusTone, titleCase } from "../lib/format.js";

  let {
    view = "cerys",
    snapshot = {},
    approvals = [],
    prompts = [],
    addon = null,                      // the open tab, when it is an add-on's
    thinktank = null,
    thinktankLive = null,
    thinktankRun = null,
    onApproval = () => {},
    onPrompt = () => {},
  } = $props();

  let promptValues = $state({});

  // Drop submitted/expired prompt values (including secret prompts) promptly.
  $effect(() => {
    const active = new Set(prompts.map((p) => p.id));
    for (const key of Object.keys(promptValues)) {
      if (!active.has(key)) delete promptValues[key];
    }
  });

  function submitPrompt(id) {
    const value = promptValues[id] || "";
    delete promptValues[id];
    onPrompt(id, value);
  }
</script>

<aside class="context" class:waiting={view === "cerys" && (approvals.length > 0 || prompts.length > 0)}
       aria-label="Context">
  {#if addon}
    {#if addon.Context}<addon.Context {addon} />{/if}
  {:else if view === "cerys"}
    {#each prompts as prompt (prompt.id)}
      <div class="card approval">
        <h3>Input required</h3>
        <div class="question">{prompt.question}</div>
        <input class="prompt-input" type={prompt.secret ? "password" : "text"}
               value={promptValues[prompt.id] || ""}
               oninput={(event) => { promptValues[prompt.id] = event.target.value; }}
               onkeydown={(event) => { if (event.key === "Enter") { event.preventDefault(); submitPrompt(prompt.id); } }}
               placeholder="Type here…">
        <div class="actions" style="display:flex;gap:6px;margin-top:9px">
          <button class="btn primary" onclick={() => submitPrompt(prompt.id)}>
            Submit
          </button>
        </div>
      </div>
    {/each}

    {#each approvals as approval (approval.id)}
      <div class="card approval" data-approval={approval.id} use:ctx={() => ({ title: "Approval", items: [
        { label: "Approve", hint: "Y", run: () => onApproval(approval.id, true) },
        { label: "Deny", hint: "N", danger: true, run: () => onApproval(approval.id, false) },
        { label: "Copy the question", run: () => copyText(approval.question) },
      ] })}>
        <h3>Approval required</h3>
        <div class="question">{approval.question}</div>
        <div class="chips" style="display:flex;flex-wrap:wrap;gap:5px;margin-top:8px">
          <span class="chip warn">human receipt</span>
          <span class="chip">one use</span>
        </div>
        <div class="actions" style="display:flex;gap:6px;margin-top:9px">
          <button class="btn danger" onclick={() => onApproval(approval.id, false)}>Deny</button>
          <button class="btn primary" onclick={() => onApproval(approval.id, true)}>Approve</button>
          {#if approval.always}<button class="btn" title="Also the next ones of this kind, until you close this session" onclick={() => onApproval(approval.id, true, true)}>Always, for now</button>{/if}
        </div>
        <div class="fine" style="margin-top:7px">Signed locally · audited · expires in 5m</div>
      </div>
    {/each}

    {#if !approvals.length && !prompts.length}
      <div class="card">
        <h3>Approvals</h3>
        <p class="muted tiny" style="margin:0">
          Nothing waiting. Sensitive actions pause here for a one-use human receipt.
          Session, plan and conversation live in the Cerys rail.
        </p>
      </div>
    {/if}
  {:else if view === "thinktank"}
    {#if thinktankLive?.running}
      <div class="card">
        <h3>Running now</h3>
        <div class="big">{thinktankLive.industry}</div>
        <div class="meter"><i style={`width:${thinktankLive.progress || 0}%`}></i></div>
        <div class="divider"></div>
        <dl class="kv">
          <dt>step</dt><dd>{thinktankLive.stage || "starting"}</dd>
          <dt>progress</dt><dd>{thinktankLive.progress || 0}%</dd>
          <dt>started</dt><dd>{relativeTime(thinktankLive.started_at)}</dd>
        </dl>
      </div>
    {/if}
    {#if thinktankRun}
      <div class="card">
        <h3>Run</h3>
        <div class="big">{thinktankRun.industry}</div>
        <div class="chips" style="display:flex;flex-wrap:wrap;gap:5px;margin-top:8px">
          <span class="chip" class:good={thinktankRun.status === "completed"}
                class:warn={thinktankRun.status !== "completed"}>{thinktankRun.status}</span>
          <span class="chip">{(thinktankRun.ideas || []).filter((i) => i.status !== "cut").length} ideas kept</span>
        </div>
        <div class="divider"></div>
        <dl class="kv">
          <dt>started</dt><dd>{relativeTime(thinktankRun.started_at)}</dd>
          <dt>model calls</dt><dd>{thinktankRun.calls ?? 0}</dd>
          <dt>tokens</dt><dd>{thinktankRun.tokens ?? 0}</dd>
          <dt>sources read</dt><dd>{thinktankRun.sources?.length ?? 0}</dd>
          <dt>cost</dt><dd>{thinktankRun.cost_estimate ? `$${thinktankRun.cost_estimate}` : "none (local)"}</dd>
        </dl>
      </div>
    {:else if thinktank?.stats}
      <div class="card">
        <h3>Think Tank</h3>
        <dl class="kv">
          <dt>runs</dt><dd>{thinktank.stats.runs ?? 0}</dd>
          <dt>ideas</dt><dd>{thinktank.stats.ideas ?? 0}</dd>
          <dt>feedback</dt><dd>{thinktank.stats.feedback ?? 0}</dd>
          <dt>folder</dt><dd title={thinktank.root}>{thinktank.root || "—"}</dd>
        </dl>
      </div>
    {/if}
    <div class="card">
      <h3>Privacy</h3>
      <p class="muted tiny" style="margin:0">
        You see every web search word for word before it goes out; those and the pages they find are the only things that
        leave this computer. Ask never uses a model somewhere else; on Cerys's brain the
        thinking stays here. Runs, ideas and keys stay in the think-tank's own folder (owner-only). Keys are
        write-only, and web addresses are text to copy, never links. Locking stops a run; it keeps its partial report.
      </p>
    </div>
  {:else if view === "editor"}
    <div class="card">
      <h3>Editor</h3>
      <dl class="kv">
        <dt>editor</dt><dd>native · CodeMirror</dd>
        <dt>tree</dt><dd>expandable · one root</dd>
        <dt>terminal</dt><dd>integrated local shell</dd>
        <dt>transport</dt><dd>owner-only</dd>
      </dl>
      <div class="divider"></div>
      <p class="fine" style="margin:0">
        The editor lists, reads and saves text files under one confined root;
        writes are atomic and sensitive paths are refused. The integrated
        terminal is a local shell at the workspace root. The original editor
        TUI is separate: run <code>cerys-desktop editor</code> or use the workspace.
      </p>
    </div>
    <div class="card">
      <h3>Keyboard</h3>
      <p class="muted tiny" style="margin:0">
        Ctrl+S save · Ctrl+P quick open · Ctrl+` terminal · Ctrl+B sidebar · Ctrl+Shift+M shows Markdown and CSV as they are meant to look.
        Right-click the tree for New file, New folder, Rename and Delete.
      </p>
    </div>
  {:else}
    <div class="card">
      <h3>Workspace</h3>
      <p class="muted tiny" style="margin:0">
        One window over the same kernel and module registry. Policy, receipts and
        the entry gate stay in the kernel.
      </p>
    </div>
    <div class="card">
      <h3>Keyboard</h3>
      <dl class="kv">
        <dt>command palette</dt><dd><span class="kbd">Ctrl K</span></dd>
        <dt>lock</dt><dd><span class="kbd">Ctrl L</span></dd>
        <dt>approve</dt><dd><span class="kbd">⏎</span></dd>
        <dt>deny</dt><dd><span class="kbd">Esc</span></dd>
      </dl>
    </div>
  {/if}
</aside>
