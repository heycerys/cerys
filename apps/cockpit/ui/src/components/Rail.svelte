<script>
  import CerysRail from "./rails/CerysRail.svelte";
  import EditorRail from "./rails/EditorRail.svelte";
  import ThinkTankRail from "./rails/ThinkTankRail.svelte";
  import ModelRail from "./rails/ModelRail.svelte";
  import PlannerRail from "./rails/PlannerRail.svelte";
  import SettingsRail from "./rails/SettingsRail.svelte";

  let {
    view = "home",
    addon = null,                      // the open tab, when it is an add-on's
    modules = {},
    timeline = [],
    snapshot = {},
    busy = false,
    mode = "chat",
    onJump = () => {},
    onClear = () => {},
    onRevertAll = () => {},
    thinktank = null,
    thinktankLive = null,
    thinktankSection = "overview",
    thinktankRun = "",
    onThinkTankSection = () => {},
    onThinkTankRun = () => {},
    onThinkTankRefresh = () => {},
    model = null,
    modelSection = "overview",
    modelFrozen = false,
    onModelSection = () => {},
    onModelRefresh = () => {},
    planner = null,
    plannerSection = "calendar",
    onPlannerSection = () => {},
    onPlannerDay = () => {},
    onPlannerTag = () => {},
    onPlannerReminders = () => {},
    settingsSection = "general",
    onSettingsSection = () => {},
  } = $props();
</script>

{#if view === "cerys"}
  <aside class="rail" aria-label="Cerys session">
    <CerysRail {timeline} {snapshot} {busy} {mode} {onJump} {onClear}
               {onRevertAll} />
  </aside>
{:else if addon}
  {#if addon.Rail}<addon.Rail {addon} />{/if}
{:else if view === "thinktank"}
  <aside class="rail rail-flush" aria-label="Think Tank">
    <ThinkTankRail overview={thinktank} live={thinktankLive} section={thinktankSection}
                   selectedRun={thinktankRun} onSection={onThinkTankSection} onRun={onThinkTankRun}
                   onRefresh={onThinkTankRefresh} />
  </aside>
{:else if view === "model"}
  <aside class="rail rail-flush" aria-label="Model">
    <ModelRail snapshot={model} section={modelSection} frozen={modelFrozen}
               onSection={onModelSection} onRefresh={onModelRefresh} />
  </aside>
{:else if view === "planner"}
  <aside class="rail rail-flush" aria-label="Planner">
    <PlannerRail info={planner} section={plannerSection} onSection={onPlannerSection}
                 onDay={onPlannerDay} onTag={onPlannerTag} onReminders={onPlannerReminders} />
  </aside>
{:else if view === "settings"}
  <aside class="rail rail-flush" aria-label="Settings">
    <SettingsRail section={settingsSection} onSection={onSettingsSection} />
  </aside>
{:else if view === "editor"}
  <aside class="rail" aria-label="Editor">
    <EditorRail surface={modules.editor} />
  </aside>
{/if}
