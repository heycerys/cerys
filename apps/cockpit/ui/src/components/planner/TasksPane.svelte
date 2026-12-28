<script>
  // The Planner's Tasks: what Cerys's brain runs by itself (tasks_control.py). Asked for only while it is on screen.
  import { onMount } from "svelte";
  import { ctx, deleteItem, deleteThing, toast } from "../../lib/contextmenu.js";
  import { last, moment, newForm, riskText, state as stateOf, summary, toForm } from "../../lib/tasks.js";
  import TaskDialog from "./TaskDialog.svelte";

  let { focus = null, tick = 0, onFocused = () => {}, onCommand } = $props();

  let info = $state(null);
  let error = $state("");
  let editing = $state(null);          // the form of the open dialog
  let open = $state(null);             // the task whose runs are shown
  let busy = $state("");               // "<what> <id>" while a click is on its way
  let now = $state(Date.now());
  let asking = false, asked = 0;

  const tasks = $derived(info?.tasks || []);
  const quick = $derived(tasks.some((t) => t.running || t.waiting));

  async function load() {
    if (asking || document.hidden) return;
    asking = true;
    const mine = ++asked;
    try {
      const got = await onCommand({ type: "tasks_get" });
      if (mine === asked) info = got;
    } catch (problem) {
      if (mine === asked) info = { available: false, error: problem?.message || "The tasks can't be read", on: false, tasks: [] };
    } finally { asking = false; now = Date.now(); }
  }

  async function act(what, command) {
    if (busy) return null;
    busy = what;
    error = "";
    asked += 1;                        // an answer still on its way is from before this
    try { return await onCommand(command); }
    catch (problem) { error = problem?.message || "That didn't work"; return null; }
    finally { busy = ""; asking = false; await load(); }
  }

  const change = (task, fields) => act(`change ${task.id}`, { type: "tasks_change", id: task.id, ...fields });
  async function setOn(event) {
    const box = event.currentTarget;
    await act("switch", { type: "tasks_on", on: box.checked });
    box.checked = !!info?.on;          // what is really set, also after a refusal
  }
  async function run(task) {
    const answer = await act(`run ${task.id}`, { type: "tasks_run", id: task.id });
    if (!answer) return;
    if (answer.status === "defer" || answer.status === "skipped") toast(`${task.name}: ${answer.summary}`);
    else if (answer.status !== "running") open = task.id;
  }

  const removal = (task) => ({ name: `the task “${task.name}”`, detail: "What its runs printed goes with it.", done: load });
  const menu = (task) => () => ({ title: task.name, items: [
    { label: "Edit…", run: () => { editing = toForm(task); } },
    task.needs_approval ? null : { label: "Run now", disabled: task.running, run: () => run(task) },
    task.needs_approval ? null : { label: task.enabled ? "Pause" : "Resume", run: () => change(task, { enabled: !task.enabled }) },
    { separator: true },
    deleteItem("planner_task", task.id, removal(task)),
  ] });

  onMount(() => {
    load();
    let beats = 0;
    const timer = setInterval(() => { beats += 1; if (quick || beats % 4 === 0) load(); }, 1500);
    return () => clearInterval(timer);
  });
  $effect(() => { if (tick) load(); });
  $effect(() => { if (focus) { if (focus.create) editing = newForm(); onFocused(); } });
</script>

<div class="tasks">
  <div class="tasks-bar">
    <label class="master"><input id="tasks-on" type="checkbox" checked={!!info?.on} disabled={!info?.available || busy === "switch"} onchange={setOn}>
      <strong>Scheduled tasks</strong></label>
    <span class="faint" role="status">{summary(info)}</span>
    <span class="spacer"></span>
    {#if info?.available}<button class="btn sm primary" onclick={() => { editing = newForm(); }}>New task</button>{/if}
  </div>
  {#if error}<div class="review-note crit" role="alert">{error}</div>{/if}

  {#if info?.available && !tasks.length}
    <div class="empty"><strong>Nothing runs by itself yet.</strong><br>A task is a command on your computer, or something to ask Cerys, at the times you choose.
      You can also ask her to set one up.</div>
  {/if}
  <div class="list">
    {#each tasks as task (task.id)}
      {@const [mode, says] = stateOf(task, info.on, now)}
      {@const [went, how] = last(task, now)}
      <article class="task {mode}" data-task={task.id} use:ctx={menu(task)}>
        <header>
          <i class="dot"></i>
          <div class="grow"><strong>{task.name}</strong><span class="when">{task.when}</span></div>
          <span class="chip" class:accent={task.kind === "ai"}>{task.kind === "ai" ? "Cerys" : "Command"}</span>
        </header>
        <p class="what" class:mono={task.kind === "command"}>{task.kind === "command" ? task.command : task.prompt}</p>
        {#if task.needs_approval}
          <div class="approve">
            <p>{riskText(task)} Read the command above; it only runs once you approve it.</p>
            <button class="btn sm danger" disabled={!!busy} onclick={() => change(task, { approved: true, enabled: true })}>Approve and switch on</button>
          </div>
        {/if}
        <footer>
          <span class="says">{says}</span>
          <button class="went {went}" disabled={went === "none" && !task.log.length} aria-expanded={open === task.id}
                  onclick={() => { open = open === task.id ? null : task.id; }}>{how}{task.log.length ? (open === task.id ? " ▴" : " ▾") : ""}</button>
          <span class="spacer"></span>
          {#if !task.needs_approval}
            <button class="btn sm" disabled={!!busy || task.running} onclick={() => run(task)}>{busy === `run ${task.id}` || task.running ? "Running…" : "Run now"}</button>
            <button class="btn sm" disabled={!!busy} onclick={() => change(task, { enabled: !task.enabled })}>{task.enabled ? "Pause" : "Resume"}</button>
          {/if}
          <button class="btn sm" onclick={() => { editing = toForm(task); }}>Edit</button>
        </footer>
        {#if open === task.id && task.log.length}
          <div class="runs">
            {#if task.last_result}<pre>{task.last_result}</pre>{/if}
            {#if task.log.length > 1}
              <ol>{#each task.log.slice(0, -1).reverse() as run}<li class={run.status}><time>{moment(run.ts, now)}</time><span>{run.summary}</span></li>{/each}</ol>
            {/if}
          </div>
        {/if}
      </article>
    {/each}
  </div>

  {#if info?.available}
    <p class="faint note">They run on your computer while it is on, also when Cerys Desktop is closed or locked. A run more than an hour late is skipped. Cerys's brain keeps the
      tasks and the last ten results of each in a file only your account can open; Cerys Desktop's encryption doesn't cover it. Results go after 30 days, and with “Forget everything”.</p>
  {/if}
</div>

{#if editing}
  {#key editing}
    <TaskDialog start={editing} {onCommand} onDone={() => { editing = null; load(); }} onClose={() => { editing = null; }}
                onDelete={(form) => deleteThing("planner_task", form.id, { ...removal(form), done: () => { editing = null; load(); } })} />
  {/key}
{/if}

<style>
  .tasks { flex:1; min-height:0; display:flex; flex-direction:column; gap:12px; padding:14px 20px 18px; overflow:auto; }
  .tasks-bar { flex:none; display:flex; align-items:center; gap:12px; font-size:12.5px; }
  .master { display:flex; align-items:center; gap:8px; font-size:14px; cursor:pointer; }
  .master input { accent-color:var(--silk); }
  .spacer { flex:1; }
  .review-note { margin:0; }
  .review-note::first-letter { text-transform:uppercase; }
  .list { display:flex; flex-direction:column; gap:10px; max-width:920px; }
  .task { border:1px solid var(--line); border-radius:12px; background:var(--raised); padding:12px 14px; min-width:0; }
  .task.off, .task.idle { background:transparent; }
  .task.ask { border-color:color-mix(in srgb, var(--amber) 55%, var(--line)); }
  header { display:flex; align-items:center; gap:10px; }
  .grow { flex:1; min-width:0; display:flex; flex-wrap:wrap; align-items:baseline; gap:2px 10px; }
  header strong { font-size:14px; font-weight:620; overflow-wrap:anywhere; }
  .when { color:var(--ink-muted); font-size:12px; }
  .dot { flex:none; width:8px; height:8px; border-radius:50%; background:var(--ink-ghost); }
  .next .dot { background:var(--mint); }
  .ask .dot, .wait .dot { background:var(--amber); }
  .run .dot { background:var(--mint); animation:pulse 1.4s ease-in-out infinite; }
  .what { margin:8px 0 0 18px; color:var(--ink-muted); font-size:12.5px; white-space:pre-wrap; overflow-wrap:anywhere; max-height:7.5em; overflow:auto; }
  .ask .what { max-height:none; }
  .what.mono { font-family:var(--mono); font-size:11.5px; }
  .approve { display:flex; align-items:center; gap:12px; margin:10px 0 0 18px; }
  .approve p { margin:0; flex:1; color:var(--amber); font-size:12px; }
  footer { display:flex; align-items:center; flex-wrap:wrap; gap:6px; margin:10px 0 0 18px; font-size:12px; }
  .says { color:var(--ink-muted); margin-right:8px; }
  .went { border:0; background:transparent; padding:2px 0; color:var(--ink-faint); font-size:12px; }
  .went.good { color:var(--mint); }
  .went.bad { color:var(--crit); }
  .runs { margin:10px 0 0 18px; padding-top:9px; border-top:1px solid var(--line); }
  pre { margin:0; max-height:220px; overflow:auto; white-space:pre-wrap; overflow-wrap:anywhere; font-family:var(--mono); font-size:11.5px; color:var(--ink-muted); }
  ol { list-style:none; margin:8px 0 0; padding:0; font-size:11.5px; color:var(--ink-faint); }
  li { display:flex; gap:12px; padding:2px 0; }
  li.error span { color:var(--crit); }
  li span { min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  time { flex:0 0 150px; font-variant-numeric:tabular-nums; }
  .note { margin:auto 0 0; max-width:920px; font-size:11.5px; line-height:1.5; }
  @keyframes pulse { 50% { opacity:.35; } }
  @media (prefers-reduced-motion: reduce) { .run .dot { animation:none; } }
</style>
