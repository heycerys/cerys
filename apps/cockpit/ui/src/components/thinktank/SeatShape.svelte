<script>
  // One councillor's form (core, portal, lattice, rings), drawn as a small rotating point-cloud.
  // It uses Cerys's own shape builders (lib/brain/forms.js), so the seats match the Brain's shapes.
  import { onMount } from "svelte";
  import { buildForm } from "../../lib/brain/forms.js";

  let {
    form = "core",
    speaking = false,
    tone = "silk",
    size = 64,
  } = $props();

  const COUNT = 72;
  const GEO = (() => {
    const positions = new Float32Array(COUNT * 3);
    const region = new Float32Array(COUNT);
    return { count: COUNT, positions, region, lines: new Uint16Array(0),
      neighbours: Array.from({ length: COUNT }, () => []), home: { centers: [] } };
  })();
  const ORDER = Array.from({ length: COUNT }, (_, i) => i);

  let canvas = $state(null);
  let built = $state.raw(null);
  let out = new Float32Array(COUNT * 3);
  let raf = 0;
  let reduced = false;
  let colors = {};

  $effect(() => {
    try {
      built = buildForm(form || "core", GEO, ORDER, { seed: 23 });
    } catch {
      built = null;
    }
    out = new Float32Array(COUNT * 3);
  });

  function readColors() {
    const styles = getComputedStyle(document.documentElement);
    colors = {};
    for (const name of ["silk", "rose", "amber", "ice", "mint"]) {
      colors[name] = styles.getPropertyValue(`--${name}`).trim() || "#c9b6f0";
    }
  }

  function resize() {
    if (!canvas) return;
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    const px = Math.round(size * dpr);
    if (canvas.width !== px || canvas.height !== px) {
      canvas.width = px;
      canvas.height = px;
    }
  }

  function draw(t) {
    if (!canvas) return;
    resize();
    const g = canvas.getContext("2d");
    if (!g) return;
    const w = canvas.width;
    const h = canvas.height;
    g.clearRect(0, 0, w, h);
    const b = built;
    if (!b) return;
    if (b.animate) {
      b.animate(out, b.base, t, { count: COUNT, meta: b.meta, her: speaking ? 0.9 : 0.24,
        you: 0, busy: speaking });
    } else {
      out.set(b.base);
    }
    const color = colors[tone] || colors.silk || "#c9b6f0";
    const flicker = speaking ? 1 + 0.055 * Math.sin(t * 11.5) : 1;
    const scale = Math.min(w, h) * 0.39 * flicker;
    const cx = w / 2;
    const cy = h / 2;
    const px = (i) => cx + out[i * 3] * scale;
    const py = (i) => cy - out[i * 3 + 1] * scale;

    // threads
    g.strokeStyle = color;
    g.lineWidth = Math.max(1, w * 0.009);
    const lines = b.lines || [];
    for (let i = 0; i < lines.length; i += 2) {
      const a = lines[i];
      const c = lines[i + 1];
      const z = (out[a * 3 + 2] + out[c * 3 + 2]) / 2;
      const depth = Math.max(0, Math.min(1, (z + 1.1) / 2.2));
      g.globalAlpha = (speaking ? 0.34 : 0.20) * (0.45 + 0.55 * depth);
      g.beginPath();
      g.moveTo(px(a), py(a));
      g.lineTo(px(c), py(c));
      g.stroke();
    }

    // points
    g.fillStyle = color;
    for (let i = 0; i < COUNT; i += 1) {
      const z = out[i * 3 + 2];
      const depth = Math.max(0, Math.min(1, (z + 1.15) / 2.3));
      g.globalAlpha = (speaking ? 0.92 : 0.66) * (0.35 + 0.65 * depth);
      const r = Math.max(0.7, w * (0.007 + 0.010 * depth) * (speaking ? 1.3 : 1));
      g.beginPath();
      g.arc(px(i), py(i), r, 0, Math.PI * 2);
      g.fill();
    }
    g.globalAlpha = 1;
  }

  function frame(now) {
    if (!reduced) {
      draw(now / 1000);
      raf = requestAnimationFrame(frame);
    }
  }

  onMount(() => {
    readColors();
    const mq = window.matchMedia?.("(prefers-reduced-motion: reduce)");
    reduced = !!mq?.matches;
    const onTheme = () => { readColors(); draw(0); };
    const observer = new MutationObserver(onTheme);
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    if (reduced) draw(0);
    else raf = requestAnimationFrame(frame);
    return () => {
      cancelAnimationFrame(raf);
      observer.disconnect();
    };
  });

  $effect(() => {
    // redraw a still frame when the speaking state or shape changes (and on reduced motion)
    speaking;
    built;
    if (canvas) {
      if (reduced) draw(0);
      else if (!raf) draw(0);
    }
  });
</script>

<span class="seat-shape" class:speaking style={`width:${size}px;height:${size}px;--seat-tone:var(--${tone}, var(--silk))`} aria-hidden="true">
  <canvas bind:this={canvas} style={`width:${size}px;height:${size}px`}></canvas>
</span>

<style>
  .seat-shape { display:inline-grid; place-items:center; flex:0 0 auto; }
  .seat-shape canvas { display:block; }
  .seat-shape.speaking { filter:drop-shadow(0 0 7px color-mix(in srgb, var(--seat-tone) 55%, transparent)); }
</style>
