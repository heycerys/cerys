<script>
  // The one right-click menu (lib/contextmenu.js gathers what goes in it). Mouse: right-click; keyboard: the Menu key
  // or Shift+F10 on anything focused, then arrows, Home/End, a letter to jump, Enter/Space, → into a submenu, ← or Esc
  // back, Tab or a click outside to close. Focus goes back where it was.
  import { onMount, tick } from "svelte";
  import { registerHost, onContextMenu, onMenuKey } from "../lib/contextmenu.js";

  let open = $state(false);
  let x = $state(0);
  let y = $state(0);
  let sections = $state([]);
  let sub = $state(null);           // { item, x, y, flip }
  let menuEl = $state(null);
  let subEl = $state(null);
  let returnFocus = null;

  const flat = $derived(sections.flatMap((section) => section.items.filter((item) => !item.separator)));

  async function show(px, py, next, back) {
    returnFocus = back instanceof HTMLElement ? back : null;
    sections = next;
    sub = null;
    x = px;
    y = py;
    open = true;
    await tick();
    place();
    focusItem(menuEl, 0);
  }

  function place() {
    if (!menuEl) return;
    const box = menuEl.getBoundingClientRect();
    const pad = 6;
    if (x + box.width > window.innerWidth - pad) x = Math.max(pad, window.innerWidth - box.width - pad);
    if (y + box.height > window.innerHeight - pad) y = Math.max(pad, window.innerHeight - box.height - pad);
  }

  function close({ restore = true } = {}) {
    if (!open) return;
    open = false;
    sub = null;
    sections = [];
    const back = returnFocus;
    returnFocus = null;
    if (restore && back && document.contains(back)) back.focus({ preventScroll: true });
  }

  function itemsOf(container) {
    return container ? [...container.querySelectorAll("[role^='menuitem']:not([aria-disabled='true'])")] : [];
  }

  function focusItem(container, index) {
    const list = itemsOf(container);
    if (!list.length) {
      container?.focus();
      return;
    }
    list[(index + list.length) % list.length].focus();
  }

  async function activate(item, el) {
    if (!item || item.disabled) return;
    if (item.items) {
      await openSub(item, el);
      return;
    }
    close();                          // focus goes back first, so a paste lands in the right field
    try {
      await item.run();
    } catch (error) {
      console.warn("context action failed", error);
    }
  }

  async function openSub(item, el) {
    const box = el.getBoundingClientRect();
    const right = box.right + 200 < window.innerWidth;
    sub = { item, x: right ? box.right - 4 : box.left + 4, y: box.top - 5, flip: !right };
    await tick();
    if (subEl) {
      const sb = subEl.getBoundingClientRect();
      if (sub.flip) sub = { ...sub, x: Math.max(6, box.left - sb.width + 4) };
      if (sb.bottom > window.innerHeight - 6) sub = { ...sub, y: Math.max(6, window.innerHeight - sb.height - 6) };
      focusItem(subEl, 0);
    }
  }

  function keydown(event, inSub = false) {
    const container = inSub ? subEl : menuEl;
    const list = itemsOf(container);
    const at = list.indexOf(document.activeElement);
    event.stopPropagation();           // the Cockpit's own shortcuts wait while the menu is open
    if (event.key === "ArrowDown") {
      event.preventDefault();
      focusItem(container, at + 1);
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      focusItem(container, at < 0 ? -1 : at - 1);
    } else if (event.key === "Home") {
      event.preventDefault();
      focusItem(container, 0);
    } else if (event.key === "End") {
      event.preventDefault();
      focusItem(container, -1);
    } else if (event.key === "ArrowRight" && !inSub) {
      const el = document.activeElement;
      const item = el?.dataset?.sub !== undefined ? findItem(el) : null;
      if (item?.items) {
        event.preventDefault();
        openSub(item, el);
      }
    } else if ((event.key === "ArrowLeft" || event.key === "Escape") && inSub) {
      event.preventDefault();
      const owner = menuEl?.querySelector(`[data-key="${CSS.escape(sub?.item?.label || "")}"]`);
      sub = null;
      owner?.focus();
    } else if (event.key === "Escape") {
      event.preventDefault();
      close();
    } else if (event.key === "Tab") {
      event.preventDefault();
      close();
    } else if (event.key.length === 1 && /\S/.test(event.key) && !event.ctrlKey && !event.metaKey && !event.altKey) {
      const letter = event.key.toLowerCase();
      const start = at + 1;
      for (let n = 0; n < list.length; n += 1) {
        const el = list[(start + n) % list.length];
        if ((el.textContent || "").trim().toLowerCase().startsWith(letter)) {
          el.focus();
          break;
        }
      }
    }
  }

  function findItem(el) {
    const label = el?.dataset?.key;
    for (const section of sections) {
      for (const item of section.items) if (item.label === label) return item;
    }
    return null;
  }

  function pointerOutside(event) {
    if (!open) return;
    if (menuEl?.contains(event.target) || subEl?.contains(event.target)) return;
    close({ restore: false });
  }

  onMount(() => {
    registerHost({ open: show });
    const ctxHandler = (event) => onContextMenu(event);
    const keyHandler = (event) => onMenuKey(event);
    const blur = () => close({ restore: false });
    const resize = () => close({ restore: false });
    window.addEventListener("contextmenu", ctxHandler);
    window.addEventListener("keydown", keyHandler, true);
    window.addEventListener("pointerdown", pointerOutside, true);
    window.addEventListener("blur", blur);
    window.addEventListener("resize", resize);
    return () => {
      registerHost(null);
      window.removeEventListener("contextmenu", ctxHandler);
      window.removeEventListener("keydown", keyHandler, true);
      window.removeEventListener("pointerdown", pointerOutside, true);
      window.removeEventListener("blur", blur);
      window.removeEventListener("resize", resize);
    };
  });
</script>

{#snippet entry(item, inSub)}
  {#if item.separator}
    <div class="ctx-sep" role="separator"></div>
  {:else}
    <button type="button" role={item.checked === undefined ? "menuitem" : "menuitemcheckbox"}
            class="ctx-item" class:danger={item.danger} class:has-sub={!!item.items}
            data-key={item.label} data-sub={item.items ? "" : undefined}
            aria-checked={item.checked === undefined ? undefined : !!item.checked}
            aria-haspopup={item.items ? "menu" : undefined}
            aria-expanded={item.items ? sub?.item === item : undefined}
            aria-disabled={item.disabled ? "true" : undefined}
            title={typeof item.disabled === "string" ? item.disabled : item.title || undefined}
            tabindex="-1"
            onclick={(event) => activate(item, event.currentTarget)}
            onpointerenter={(event) => {
              if (!inSub && item.items) openSub(item, event.currentTarget);
              else if (!inSub && sub && !item.items) sub = null;
            }}>
      <span class="ctx-check" aria-hidden="true">{item.checked ? "✓" : ""}</span>
      <span class="ctx-label">{item.label}</span>
      {#if item.items}<span class="ctx-hint" aria-hidden="true">›</span>
      {:else if item.hint}<span class="ctx-hint">{item.hint}</span>{/if}
    </button>
  {/if}
{/snippet}

{#if open}
  <div class="ctx-menu" role="menu" tabindex="-1" aria-label="Actions" bind:this={menuEl}
       style={`left:${x}px;top:${y}px`} onkeydown={(event) => keydown(event)}
       oncontextmenu={(event) => { event.preventDefault(); event.stopPropagation(); }}>
    {#each sections as section, index (index)}
      {#if index > 0}<div class="ctx-sep" role="separator"></div>{/if}
      {#if section.title}<div class="ctx-title" aria-hidden="true">{section.title}</div>{/if}
      {#each section.items as item, n (n)}
        {@render entry(item, false)}
      {/each}
    {/each}
    {#if !flat.length}<div class="ctx-title">Nothing to do here</div>{/if}
  </div>
  {#if sub}
    <div class="ctx-menu ctx-sub" role="menu" tabindex="-1" aria-label={sub.item.label} bind:this={subEl}
         style={`left:${sub.x}px;top:${sub.y}px`} onkeydown={(event) => keydown(event, true)}
         oncontextmenu={(event) => { event.preventDefault(); event.stopPropagation(); }}>
      {#each sub.item.items as item, n (n)}
        {@render entry(item, true)}
      {/each}
    </div>
  {/if}
{/if}

<style>
  .ctx-menu {
    position: fixed; z-index: 400; min-width: 196px; max-width: min(340px, 92vw);
    max-height: min(72vh, 560px); overflow-y: auto; padding: 5px;
    background: color-mix(in srgb, var(--raised) 94%, transparent);
    border: 1px solid var(--line-strong); border-radius: 9px; box-shadow: var(--shadow);
    backdrop-filter: blur(14px); display: flex; flex-direction: column; outline: none;
    animation: ctx-in .09s ease-out;
  }
  .ctx-sub { z-index: 401; }
  .ctx-title {
    padding: 5px 9px 3px; font-size: 9.5px; letter-spacing: .12em; text-transform: uppercase;
    color: var(--ink-ghost); user-select: none;
  }
  .ctx-sep { height: 1px; margin: 4px 6px; background: var(--line); }
  .ctx-item {
    display: grid; grid-template-columns: 14px 1fr auto; align-items: center; gap: 6px;
    border: 0; background: transparent; color: var(--ink-muted); text-align: left;
    padding: 5px 9px 5px 4px; border-radius: 6px; font-size: 12px; line-height: 1.35; width: 100%;
  }
  .ctx-item:hover:not([aria-disabled="true"]), .ctx-item:focus-visible,
  .ctx-item[aria-expanded="true"] {
    background: var(--overlay); color: var(--ink); outline: none;
  }
  .ctx-item[aria-disabled="true"] { opacity: .42; cursor: default; }
  .ctx-item.danger { color: var(--crit); }
  .ctx-item.danger:hover:not([aria-disabled="true"]), .ctx-item.danger:focus-visible { color: var(--crit); background: color-mix(in srgb, var(--crit) 12%, transparent); }
  .ctx-check { color: var(--accent); font-size: 11px; text-align: center; }
  .ctx-label { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .ctx-hint { color: var(--ink-ghost); font-size: 10.5px; padding-left: 14px; }
  @keyframes ctx-in { from { opacity: 0; transform: translateY(-2px); } to { opacity: 1; transform: none; } }
  @media (prefers-reduced-motion: reduce) { .ctx-menu { animation: none; } }
</style>
