// The Brain visualizer: Cerys's brain as a living plexus (WebGL, additive glow; a Canvas2D fallback).
//
// Alive when idle: it breathes, sways, drifts and shimmers, and sparks wander along its threads. Her activity
// (brain_activity: kinds only) and voice mode (brain_voice: states, your level, her voice's envelope) light up the
// regions in geometry.js. She can also take other shapes (forms.js): a morph of the same nodes, and back home to the
// brain. Nothing here keeps anything: it draws and forgets.

import { buildBrain, R, REGIONS } from "./geometry.js";
import { brainOrder, buildForm, FORM_IDS } from "./forms.js";

const NREG = REGIONS.length;
const MAX_RIPPLES = 8;
const MAX_SPARKS = 260;
const TRAIL = 3;
const LATENCY_S = 0.12;          // her voice reaches the speakers a little after its clip event
const HOLD_MAX_S = 180;          // a hold whose end never came (a restart) lets go by itself

export const ROSE = [1.0, 0.42, 0.55];
export const AMBER = [1.0, 0.78, 0.40];

export function toolRegion(name) {
  const n = String(name || "");
  if (/^(web_search|fetch_url|web_fetch|deep_research|research)/.test(n) || /(image|photo|vision|screenshot|look_at)/.test(n)) {
    return R.occipital;
  }
  if (/^(remember|recall)/.test(n) || /(note|memory|rag_|skill)/.test(n)) return R.hippocampus;
  if (/^(run_|start_|stop_|job_|list_jobs|list_projects|open_terminal|tool_module|module\.)/.test(n)
      || /(command|shell|python)/.test(n)) {
    return R.motor;
  }
  if (/(plan|reminder|weather|subagent|peer)/.test(n)) return R.frontal;
  return R.parietal;
}

// ---------------------------------------------------------------------------------------------------------------
// What she is doing → how bright each region is (no drawing here; testable on its own)
// ---------------------------------------------------------------------------------------------------------------
export function createActivity(geo, now = () => performance.now() / 1000) {
  const act = new Float32Array(NREG);
  const target = new Float32Array(NREG);
  const holds = new Map();               // key -> { region, level, at }
  const ripples = [];                    // { center, t0, color, strength }
  const clips = [];                      // { start, env, step }
  const turns = new Map();               // src -> count
  const state = {
    engine: "unknown", brain: "ok", you: 0, youTarget: 0, her: 0, voice: "off", lastSyllable: 0,
    sparkBoost: new Float32Array(NREG), wake: 0,
  };

  const tint = (r) => REGIONS[r].tint;
  function ripple(region, color = tint(region), strength = 0.7, center = null) {
    ripples.push({ center: center || geo.centers[region], t0: now(), color, strength });
    while (ripples.length > MAX_RIPPLES) ripples.shift();
  }
  function pulse(region, amount, color = null, wave = false) {
    target[region] = Math.min(1.4, target[region] + amount);
    state.sparkBoost[region] += amount * 14;
    if (wave) ripple(region, color || tint(region), Math.min(1, 0.35 + amount));
  }
  function hold(key, region, level) {
    holds.set(key, { region, level, at: now() });
  }
  function release(prefix) {
    for (const key of [...holds.keys()]) if (key === prefix || key.startsWith(`${prefix}:`)) holds.delete(key);
  }
  function flash(color, strength = 0.8) {
    ripples.push({ center: [0, 0.05, 0], t0: now(), color, strength });
    while (ripples.length > MAX_RIPPLES) ripples.shift();
  }

  function onActivity(ev) {
    const src = ev.src || "app";
    switch (ev.kind) {
      case "status": {
        const was = state.engine;
        if (ev.busy === false) {                     // the brain's own replies are done (a lost end event)
          for (const src of ["app", "cerys-desktop-voice", "door"]) {   // door: a local tool on her model (the think-tank)
            turns.set(src, 0);
            release(`turn:${src}`);
            release(`tool:${src}`);
          }
        }
        state.brain = ev.brain === "away" ? "away" : "ok";
        if (ev.engine && ev.engine !== "unknown") state.engine = ev.engine;
        if (state.brain === "away") state.engine = "off";
        if (state.engine === "awake") {
          release("engine");
          if (was === "waking" || was === "asleep") {
            state.wake = 1;
            ripple(R.brainstem, tint(R.brainstem), 1);
          }
        }
        break;
      }
      case "engine":
        if (ev.state === "waking") {
          state.engine = "waking";
          hold("engine:stem", R.brainstem, 0.85);
          hold("engine:cbl", R.cerebellum, 0.7);
          ripple(R.brainstem, AMBER, 0.9);
        } else if (ev.state) {
          onActivity({ kind: "status", engine: ev.state });
        }
        break;
      case "turn":
        if (ev.phase === "start") {
          turns.set(src, (turns.get(src) || 0) + 1);
          hold(`turn:${src}`, R.frontal, 0.26);
          pulse(R.frontal, 0.35, null, true);
        } else if (ev.phase === "end") {
          const left = Math.max(0, (turns.get(src) || 0) - 1);
          turns.set(src, left);
          if (!left) {
            release(`turn:${src}`);
            release(`tool:${src}`);
          }
        }
        break;
      case "think":
        pulse(R.frontal, 0.45, null, true);
        break;
      case "tokens": {
        const n = Number(ev.n) || 1;
        pulse(R.frontal, Math.min(0.32, 0.05 + n * 0.006));
        pulse(R.broca, Math.min(0.12, n * 0.003));
        break;
      }
      case "tool": {
        const region = toolRegion(ev.name);
        if (ev.phase === "start") {
          hold(`tool:${src}:${ev.name || "tool"}`, region, 0.62);
          pulse(region, 0.5, null, true);
        } else {
          release(`tool:${src}:${ev.name || "tool"}`);
          if (ev.ok === false) flash(ROSE, 0.6);
          else pulse(region, 0.25);
        }
        break;
      }
      case "pending":
        pulse(R.motor, 0.9, AMBER, true);
        break;
      case "error":
        flash(ROSE, 0.9);
        break;
      case "hear":
        pulse(R.temporal, 0.55, null, true);
        break;
      case "stt":
        if (ev.phase === "start") hold(`stt:${src}`, R.temporal, 0.5);
        else {
          release(`stt:${src}`);
          pulse(R.frontal, 0.25);
        }
        break;
      case "speak":
        pulse(R.broca, 0.55, null, true);
        break;
      default:
        break;
    }
  }

  function onVoice(ev) {
    switch (ev.event) {
      case "level":
        state.youTarget = Math.max(0, Math.min(1, Number(ev.v) || 0));
        if (state.youTarget > 0.25) state.sparkBoost[R.temporal] += state.youTarget * 4;
        break;
      case "clip":
        if (Array.isArray(ev.env) && ev.env.length) {
          const last = clips.length ? clips[clips.length - 1] : null;
          const start = Math.max(now() + LATENCY_S, last ? last.start + last.env.length * last.step : 0);
          clips.push({ start, env: ev.env, step: (Number(ev.step_ms) || 40) / 1000 });
          if (clips.length > 24) clips.shift();
        }
        break;
      case "state":
        state.voice = ev.state || "off";
        if (state.voice === "thinking") hold("voice:think", R.frontal, 0.4);
        else release("voice");
        if (state.voice === "transcribing") pulse(R.temporal, 0.4, null, true);
        if (state.voice === "off" || state.voice === "muted") {
          state.youTarget = 0;
          clips.length = 0;
        }
        break;
      case "earcon":
        flash(ev.kind === "off" ? [0.6, 0.6, 0.8] : [0.75, 1.0, 0.9], ev.kind === "heard" ? 0.35 : 0.5);
        break;
      case "pending":
        pulse(R.motor, 0.9, AMBER, true);
        break;
      case "error":
        flash(ROSE, 0.7);
        break;
      default:
        break;
    }
  }

  function step(dt) {
    const t = now();
    for (const [key, h] of holds) if (t - h.at > HOLD_MAX_S) holds.delete(key);
    const floor = new Float32Array(NREG);
    for (const h of holds.values()) floor[h.region] = Math.max(floor[h.region], h.level);
    // your voice: the hearing region follows it closely
    state.you += (state.youTarget - state.you) * (1 - Math.exp(-dt * 18));
    if (state.voice === "listening" || state.voice === "hearing") {
      floor[R.temporal] = Math.max(floor[R.temporal], 0.1 + state.you * 0.95);
    }
    // her voice: the speaking region follows her clip's envelope
    while (clips.length && t > clips[0].start + clips[0].env.length * clips[0].step) clips.shift();
    let her = 0;
    if (clips.length && t >= clips[0].start) {
      const c = clips[0];
      const i = Math.min(c.env.length - 1, Math.floor((t - c.start) / c.step));
      her = c.env[i];
    }
    if (her > 0.55 && state.her <= 0.55 && t - state.lastSyllable > 0.22) {
      state.lastSyllable = t;
      ripple(R.broca, tint(R.broca), 0.35 + her * 0.3);
    }
    state.her += (her - state.her) * (1 - Math.exp(-dt * 22));
    floor[R.broca] = Math.max(floor[R.broca], state.her * 1.05);
    if (state.her > 0.2) state.sparkBoost[R.broca] += state.her * dt * 40;

    const decay = Math.exp(-dt * 1.7);
    const follow = 1 - Math.exp(-dt * 8);
    for (let r = 0; r < NREG; r += 1) {
      target[r] = floor[r] + Math.max(0, target[r] - floor[r]) * decay;
      if (target[r] < floor[r]) target[r] = floor[r];
      act[r] += (target[r] - act[r]) * follow;
      state.sparkBoost[r] *= Math.exp(-dt * 2.5);
    }
    state.wake *= Math.exp(-dt * 0.8);
    while (ripples.length && t - ripples[0].t0 > 2.6) ripples.shift();
  }

  return {
    act, ripples, state, onActivity, onVoice, step, holds, turns,
    busy: () => [...holds.keys()].some((k) => k.startsWith("turn:")) || ["thinking", "speaking"].includes(state.voice),
  };
}

// ---------------------------------------------------------------------------------------------------------------
// Sparks: signals wandering along the threads
// ---------------------------------------------------------------------------------------------------------------
function createSparks(geo, topo = () => ({ neighbours: geo.neighbours, positions: geo.positions }), rand = Math.random) {
  const sparks = [];
  function spawn(region) {
    const members = region == null ? null : geo.members[region];
    const a = members && members.length ? members[Math.floor(rand() * members.length)]
      : Math.floor(rand() * geo.count);
    const nb = topo().neighbours[a];
    if (!nb.length) return;
    const b = nb[Math.floor(rand() * nb.length)];
    sparks.push({ a, b, t: 0, speed: 0.55 + rand() * 0.9, hops: 2 + Math.floor(rand() * 6),
      region: region == null ? geo.region[a] : region, life: 1 });
    if (sparks.length > MAX_SPARKS) sparks.shift();
  }
  function step(dt, activity, calm) {
    const idle = calm ? 0.7 : 1.6;
    let budget = idle * dt;
    while (budget > 0) {
      if (rand() < budget) spawn(null);
      budget -= 1;
    }
    for (let r = 0; r < NREG; r += 1) {
      let rate = (activity.act[r] * 26 + activity.state.sparkBoost[r]) * dt;
      while (rate > 0) {
        if (rand() < rate) spawn(r);
        rate -= 1;
      }
    }
    const { neighbours, positions } = topo();
    for (let i = sparks.length - 1; i >= 0; i -= 1) {
      const s = sparks[i];
      const pa = s.a * 3;
      const pb = s.b * 3;
      const len = Math.hypot(positions[pb] - positions[pa], positions[pb + 1] - positions[pa + 1],
        positions[pb + 2] - positions[pa + 2]) || 0.05;
      s.t += (dt * s.speed) / len * 0.32;
      if (s.t >= 1) {
        if (s.hops <= 0) {
          sparks.splice(i, 1);
          continue;
        }
        const nb = (neighbours[s.b] || []).filter((n) => n !== s.a);
        if (!nb.length) {
          sparks.splice(i, 1);
          continue;
        }
        s.a = s.b;
        s.b = nb[Math.floor(rand() * nb.length)];
        s.t -= 1;
        s.hops -= 1;
      }
    }
  }
  return { sparks, step, spawn };
}

// ---------------------------------------------------------------------------------------------------------------
// Shapes: the same nodes morph into another form (forms.js) and back. Positions live here, per frame.
// ---------------------------------------------------------------------------------------------------------------
const ease = (x) => (x < 0.5 ? 4 * x * x * x : 1 - ((-2 * x + 2) ** 3) / 2);
const smooth = (a, b, x) => {
  const t = Math.max(0, Math.min(1, (x - a) / (b - a)));
  return t * t * (3 - 2 * t);
};

export function createShaper(geo, { reducedMotion = false } = {}) {
  const n = geo.count;
  const order = brainOrder(geo);
  const cur = new Float32Array(geo.positions);
  const goal = new Float32Array(n * 3);
  const view = { sway: 1 };
  let viewFrom = { sway: 1 };
  let from = null;
  let form = buildForm("brain", geo, order);
  let prev = null;
  let m = 1;
  let version = 0;
  const duration = reducedMotion ? 0.35 : 1.5;

  function shape(id, opts = {}) {
    const wanted = FORM_IDS.has(id) ? id : "brain";
    const next = buildForm(wanted, geo, order, opts);          // throws when it can't be made: she stays as she is
    from = new Float32Array(cur);
    prev = form;
    form = next;
    m = 0;
    viewFrom = { ...view };
    version += 1;
    next.centers.forEach((c, r) => { geo.centers[r] = c; });   // her ripples start where each region now is
    return next.id;
  }

  function step(dt, t, ctx) {
    const animated = !!form.animate;
    if (animated) form.animate(goal, form.base, reducedMotion ? t * 0.35 : t, { ...ctx, count: n, meta: form.meta });
    if (m < 1) {
      if (!animated) goal.set(form.base);
      m = Math.min(1, m + dt / duration);
      const e = ease(m);
      for (let i = 0; i < n * 3; i += 1) cur[i] = from[i] + (goal[i] - from[i]) * e;
      view.sway = viewFrom.sway + (form.view.sway - viewFrom.sway) * e;
      if (m >= 1) {
        prev = null;
        from = null;
        version += 1;
      }
      return true;
    }
    if (animated) {
      cur.set(goal);
      return true;
    }
    return false;
  }

  return {
    cur, view, step, shape,
    get id() { return form.id; },
    get morphing() { return m < 1; },
    get version() { return version; },
    get lines() { return form.lines; },
    get oldLines() { return prev ? prev.lines : null; },
    get fadeNew() { return prev ? smooth(0.35, 1, m) : 1; },
    get fadeOld() { return prev ? 1 - smooth(0, 0.55, m) : 0; },
    topology() { return { neighbours: (prev && m < 0.5 ? prev : form).neighbours, positions: cur }; },
  };
}

// ---------------------------------------------------------------------------------------------------------------
// Drawing
// ---------------------------------------------------------------------------------------------------------------
function perspective(fovy, aspect, near, far) {
  const f = 1 / Math.tan(fovy / 2);
  const nf = 1 / (near - far);
  return new Float32Array([f / aspect, 0, 0, 0, 0, f, 0, 0, 0, 0, (far + near) * nf, -1, 0, 0, 2 * far * near * nf, 0]);
}

function rotation(yaw, pitch) {
  const cy = Math.cos(yaw);
  const sy = Math.sin(yaw);
  const cp = Math.cos(pitch);
  const sp = Math.sin(pitch);
  // R = Rx(pitch) * Ry(yaw), column-major
  return new Float32Array([cy, sp * sy, -cp * sy, 0, cp, sp, sy, -sp * cy, cp * cy]);
}

function drift(out, pos, geo, i, t, amount) {
  const ph = geo.phase[i];
  out[0] = pos[i * 3] + amount * Math.sin(t * 0.50 + ph * 6.2832);
  out[1] = pos[i * 3 + 1] + amount * Math.sin(t * 0.41 + ph * 9.11);
  out[2] = pos[i * 3 + 2] + amount * Math.sin(t * 0.33 + ph * 4.73);
  return out;
}

const PLEXUS_VS = `
attribute vec3 aPos; attribute float aPhase; attribute float aRegion; attribute float aSize;
uniform mat4 uProj; uniform mat3 uRot; uniform float uTime; uniform float uScale; uniform float uDrift;
uniform float uDist; uniform float uLift; uniform float uBase; uniform float uPx; uniform mediump float uMode;
uniform float uAct[${NREG}]; uniform vec3 uTint[${NREG}];
uniform vec4 uRip[${MAX_RIPPLES}]; uniform vec4 uRipC[${MAX_RIPPLES}];
varying vec3 vCol; varying float vA;
void main() {
  vec3 p = aPos + uDrift * vec3(sin(uTime * 0.50 + aPhase * 6.2832), sin(uTime * 0.41 + aPhase * 9.11),
                                sin(uTime * 0.33 + aPhase * 4.73));
  p *= uScale;
  vec3 r = uRot * p;
  gl_Position = uProj * vec4(r.x, r.y + uLift, r.z - uDist, 1.0);
  float near = clamp(0.62 + r.z * 0.55, 0.2, 1.05);
  float tw = 0.62 + 0.38 * sin(uTime * (0.7 + aPhase * 1.9) + aPhase * 37.0);
  int ri = int(aRegion + 0.5);
  float act = uAct[ri];
  vec3 tint = uTint[ri];
  float rip = 0.0;
  vec3 ripc = vec3(0.0);
  for (int i = 0; i < ${MAX_RIPPLES}; i++) {
    float age = uTime - uRip[i].w;
    float live = step(0.0, age) * step(age, 2.4) * uRipC[i].a;
    float q = (distance(p, uRip[i].xyz) - age * 0.95) * 8.0;
    float w = live * exp(-q * q) * (1.0 - age / 2.4);
    rip += w;
    ripc += uRipC[i].rgb * w;
  }
  vec3 col = mix(vec3(0.80, 0.78, 1.0), tint, clamp(act * 1.3, 0.0, 0.9));
  col = mix(col, ripc / max(rip, 0.001), clamp(rip * 1.4, 0.0, 0.8));
  vCol = col;
  vA = uBase * near * tw + act * 1.05 + rip * 1.2;
  gl_PointSize = aSize * uPx * (uMode > 1.5 ? 2.5 : 9.0) * (0.55 + near * 0.7) * (1.0 + act * 0.55 + rip * 0.7);
}`;

const PLEXUS_FS = `
precision mediump float;
varying vec3 vCol; varying float vA; uniform float uMode; uniform float uFade;
void main() {
  float a = vA;
  if (uMode > 0.5) {
    vec2 c = gl_PointCoord * 2.0 - 1.0;
    float d = dot(c, c);
    if (d > 1.0) discard;
    if (uMode > 1.5) a *= smoothstep(1.0, 0.1, d);
    else a *= 0.11 * (1.0 - d) * (1.0 - d);
  } else {
    a *= 0.2 * uFade;
  }
  gl_FragColor = vec4(vCol * a, 1.0);
}`;

const SPARK_VS = `
attribute vec3 aPos; attribute vec3 aCol; attribute float aBright;
uniform mat4 uProj; uniform mat3 uRot; uniform float uScale; uniform float uDist; uniform float uLift; uniform float uPx;
varying vec3 vCol; varying float vA;
void main() {
  vec3 r = uRot * (aPos * uScale);
  gl_Position = uProj * vec4(r.x, r.y + uLift, r.z - uDist, 1.0);
  vCol = aCol;
  vA = aBright;
  gl_PointSize = uPx * (2.5 + aBright * 6.5);
}`;

const SPARK_FS = `
precision mediump float;
varying vec3 vCol; varying float vA;
void main() {
  vec2 c = gl_PointCoord * 2.0 - 1.0;
  float d = dot(c, c);
  if (d > 1.0) discard;
  gl_FragColor = vec4(vCol * vA * exp(-d * 3.5), 1.0);
}`;

function compile(gl, vs, fs) {
  const make = (type, src) => {
    const sh = gl.createShader(type);
    gl.shaderSource(sh, src);
    gl.compileShader(sh);
    if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(sh) || "shader");
    return sh;
  };
  const prog = gl.createProgram();
  gl.attachShader(prog, make(gl.VERTEX_SHADER, vs));
  gl.attachShader(prog, make(gl.FRAGMENT_SHADER, fs));
  gl.linkProgram(prog);
  if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(prog) || "link");
  return prog;
}

export function createBrain(canvas, { reducedMotion = false } = {}) {
  const geo = buildBrain();
  geo.home = { centers: geo.centers.map((c) => [...c]) };
  const activity = createActivity(geo);
  const shaper = createShaper(geo, { reducedMotion });
  const sparkSys = createSparks(geo, () => shaper.topology());
  let gl = null;
  let draw = null;
  let contextLost = false;
  // Probe WebGL shader compile on a detached canvas first, because calling
  // getContext("webgl") on the live canvas locks it out of getContext("2d")
  // forever if shader compile/link fails.
  let canWebgl = false;
  try {
    const probe = document.createElement("canvas");
    const pgl = probe.getContext("webgl", { alpha: false, antialias: true, depth: false, stencil: false,
      premultipliedAlpha: false, powerPreference: "high-performance" });
    if (pgl) {
      const p1 = compile(pgl, PLEXUS_VS, PLEXUS_FS);
      const p2 = compile(pgl, SPARK_VS, SPARK_FS);
      pgl.deleteProgram(p1);
      pgl.deleteProgram(p2);
      pgl.getExtension("WEBGL_lose_context")?.loseContext();
      canWebgl = true;
    }
  } catch (error) {
    canWebgl = false;
  }
  if (canWebgl) {
    try {
      gl = canvas.getContext("webgl", { alpha: false, antialias: true, depth: false, stencil: false,
        premultipliedAlpha: false, powerPreference: "high-performance" });
      if (gl) draw = webglRenderer(gl, geo, shaper);
    } catch (error) {
      gl = null;
      draw = null;
    }
  }
  if (!draw) {
    gl = null;
    draw = canvasRenderer(canvas, geo);
  }
  const onContextLost = (event) => {
    event.preventDefault();
    contextLost = true;
  };
  const onContextRestored = () => {
    if (dead || !gl) return;
    try {
      draw = webglRenderer(gl, geo, shaper);
      contextLost = false;
    } catch (error) {
      contextLost = true;
    }
  };
  if (gl) {
    canvas.addEventListener("webglcontextlost", onContextLost);
    canvas.addEventListener("webglcontextrestored", onContextRestored);
  }
  let raf = 0;
  let last = performance.now() / 1000;
  let width = 0;
  let height = 0;
  let dpr = 1;
  let dead = false;
  const t0 = last;

  function resize() {
    dpr = Math.min(window.devicePixelRatio || 1, 2);
    const rect = canvas.getBoundingClientRect();
    width = Math.max(1, Math.round(rect.width * dpr));
    height = Math.max(1, Math.round(rect.height * dpr));
    if (canvas.width !== width || canvas.height !== height) {
      canvas.width = width;
      canvas.height = height;
    }
  }

  function frame() {
    if (dead) return;
    raf = requestAnimationFrame(frame);
    if (contextLost || (gl && gl.isContextLost?.())) return;
    const now = performance.now() / 1000;
    const dt = Math.min(0.05, Math.max(0, now - last));
    last = now;
    if (!width) resize();
    activity.step(dt);
    sparkSys.step(dt, activity, reducedMotion);
    const t = now - t0;
    const st = activity.state;
    const moved = shaper.step(dt, t, { her: st.her, you: st.you, act: activity.act, region: geo.region,
      busy: activity.busy() });
    const asleep = st.engine === "asleep";
    const period = asleep ? 7.5 : 6.0;
    const breath = Math.sin((2 * Math.PI * t) / period);
    const sway = (reducedMotion ? 0.1 : 0.34) * shaper.view.sway;
    const yaw = sway * Math.sin(t * 0.085) + (reducedMotion ? 0 : 0.07 * shaper.view.sway * Math.sin(t * 0.23));
    const pitch = (reducedMotion ? 0.02 : 0.06) * shaper.view.sway * Math.sin(t * 0.061);
    const voicePulse = Math.max(st.her * 0.9, st.you * 0.6);
    const base = { awake: 0.78, waking: 0.78, asleep: 0.6, off: 0.42, unknown: 0.7 }[st.engine] ?? 0.7;
    const busyLift = activity.busy() ? 1.08 : 1;
    const uniforms = {
      time: t,
      scale: 1 + 0.013 * breath + 0.022 * voicePulse + 0.03 * st.wake,
      base: base * busyLift * (0.84 + 0.16 * (0.5 + 0.5 * breath)) * (1 + 0.25 * voicePulse),
      drift: reducedMotion ? 0.004 : 0.011,
      rot: rotation(yaw, pitch),
      aspect: width / height,
      px: dpr * Math.max(0.85, Math.min(1.5, height / dpr / 820)),
      origin: t0,
    };
    draw.frame(uniforms, activity, sparkSys.sparks, width, height, shaper, moved);
  }

  const onResize = () => resize();
  window.addEventListener("resize", onResize);
  let observer = null;
  if (typeof ResizeObserver !== "undefined") {
    observer = new ResizeObserver(onResize);
    observer.observe(canvas);
  }
  resize();
  raf = requestAnimationFrame(frame);

  return {
    webgl: !!gl,
    regions: REGIONS,
    activity: (ev) => activity.onActivity(ev),
    voice: (ev) => activity.onVoice(ev),
    state: () => activity.state,
    /** Become another form ("brain" is home). Returns { ok, form } or { ok: false, error } and stays as she is. */
    shape(id, opts = {}) {
      try {
        return { ok: true, form: shaper.shape(id, opts) };
      } catch (error) {
        return { ok: false, form: shaper.id, error: error?.message || "that shape didn't work" };
      }
    },
    form: () => shaper.id,
    destroy() {
      dead = true;
      cancelAnimationFrame(raf);
      window.removeEventListener("resize", onResize);
      if (gl) {
        canvas.removeEventListener("webglcontextlost", onContextLost);
        canvas.removeEventListener("webglcontextrestored", onContextRestored);
      }
      observer?.disconnect();
      draw.destroy();
    },
  };
}

// Camera distance that fits the brain (and leaves the bottom of the view for the voice button).
const LIFT = 0.26;
function fit(aspect) {
  const tanHalf = Math.tan((36 * Math.PI) / 180 / 2);
  return Math.max(1.14 / tanHalf, 1.2 / (tanHalf * aspect));
}

function webglRenderer(gl, geo, shaper) {
  const plexus = compile(gl, PLEXUS_VS, PLEXUS_FS);
  const sparkProg = compile(gl, SPARK_VS, SPARK_FS);
  const n = geo.count;
  const data = new Float32Array(n * 3);
  for (let i = 0; i < n; i += 1) data.set([geo.phase[i], geo.region[i], geo.size[i]], i * 3);
  const nodeBuf = gl.createBuffer();               // phase, region, size: fixed
  gl.bindBuffer(gl.ARRAY_BUFFER, nodeBuf);
  gl.bufferData(gl.ARRAY_BUFFER, data, gl.STATIC_DRAW);
  const posBuf = gl.createBuffer();                // where each node is now: changes while she morphs or moves
  gl.bindBuffer(gl.ARRAY_BUFFER, posBuf);
  gl.bufferData(gl.ARRAY_BUFFER, shaper.cur, gl.DYNAMIC_DRAW);
  const lineBuf = gl.createBuffer();               // her current form's threads
  const oldBuf = gl.createBuffer();                // the last form's threads, fading out during a morph
  let lineCount = 0;
  let oldCount = 0;
  let linesVersion = -1;
  function uploadLines() {
    gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, lineBuf);
    gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, shaper.lines, gl.STATIC_DRAW);
    lineCount = shaper.lines.length;
    const old = shaper.oldLines;
    gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, oldBuf);
    gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, old || new Uint16Array(0), gl.STATIC_DRAW);
    oldCount = old ? old.length : 0;
    linesVersion = shaper.version;
  }
  const sparkData = new Float32Array(MAX_SPARKS * TRAIL * 7);
  const sparkBuf = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, sparkBuf);
  gl.bufferData(gl.ARRAY_BUFFER, sparkData.byteLength, gl.DYNAMIC_DRAW);

  const loc = (prog, names) => Object.fromEntries(names.map((name) => [name, gl.getUniformLocation(prog, name)]));
  const U = loc(plexus, ["uProj", "uRot", "uTime", "uScale", "uDrift", "uDist", "uLift", "uBase", "uPx", "uMode",
    "uAct", "uTint", "uRip", "uRipC", "uFade"]);
  const A = {
    pos: gl.getAttribLocation(plexus, "aPos"), phase: gl.getAttribLocation(plexus, "aPhase"),
    region: gl.getAttribLocation(plexus, "aRegion"), size: gl.getAttribLocation(plexus, "aSize"),
  };
  const SU = loc(sparkProg, ["uProj", "uRot", "uScale", "uDist", "uLift", "uPx"]);
  const SA = {
    pos: gl.getAttribLocation(sparkProg, "aPos"), col: gl.getAttribLocation(sparkProg, "aCol"),
    bright: gl.getAttribLocation(sparkProg, "aBright"),
  };
  const tints = new Float32Array(NREG * 3);
  REGIONS.forEach((r, i) => tints.set(r.tint, i * 3));
  const rip = new Float32Array(MAX_RIPPLES * 4);
  const ripC = new Float32Array(MAX_RIPPLES * 4);
  const tmpA = [0, 0, 0];
  const tmpB = [0, 0, 0];

  function frame(u, activity, sparks, width, height, shape, moved) {
    if (linesVersion !== shape.version) uploadLines();
    if (moved) {
      gl.bindBuffer(gl.ARRAY_BUFFER, posBuf);
      gl.bufferSubData(gl.ARRAY_BUFFER, 0, shape.cur);
    }
    gl.viewport(0, 0, width, height);
    gl.clearColor(0, 0, 0, 1);
    gl.clear(gl.COLOR_BUFFER_BIT);
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.ONE, gl.ONE);
    const proj = perspective((36 * Math.PI) / 180, u.aspect, 0.1, 20);
    const dist = fit(u.aspect);
    const lift = LIFT;

    rip.fill(0);
    ripC.fill(0);
    activity.ripples.slice(-MAX_RIPPLES).forEach((r, i) => {
      rip.set([r.center[0], r.center[1], r.center[2], r.t0 - u.origin], i * 4);
      ripC.set([r.color[0], r.color[1], r.color[2], r.strength], i * 4);
    });

    gl.useProgram(plexus);
    gl.uniformMatrix4fv(U.uProj, false, proj);
    gl.uniformMatrix3fv(U.uRot, false, u.rot);
    gl.uniform1f(U.uTime, u.time);
    gl.uniform1f(U.uScale, u.scale);
    gl.uniform1f(U.uDrift, u.drift);
    gl.uniform1f(U.uDist, dist);
    gl.uniform1f(U.uLift, lift);
    gl.uniform1f(U.uBase, u.base);
    gl.uniform1f(U.uPx, u.px);
    gl.uniform1fv(U.uAct, activity.act);
    gl.uniform3fv(U.uTint, tints);
    gl.uniform4fv(U.uRip, rip);
    gl.uniform4fv(U.uRipC, ripC);
    gl.bindBuffer(gl.ARRAY_BUFFER, posBuf);
    gl.enableVertexAttribArray(A.pos);
    gl.vertexAttribPointer(A.pos, 3, gl.FLOAT, false, 12, 0);
    gl.bindBuffer(gl.ARRAY_BUFFER, nodeBuf);
    const stride = 12;
    gl.enableVertexAttribArray(A.phase);
    gl.vertexAttribPointer(A.phase, 1, gl.FLOAT, false, stride, 0);
    gl.enableVertexAttribArray(A.region);
    gl.vertexAttribPointer(A.region, 1, gl.FLOAT, false, stride, 4);
    gl.enableVertexAttribArray(A.size);
    gl.vertexAttribPointer(A.size, 1, gl.FLOAT, false, stride, 8);
    gl.uniform1f(U.uMode, 0);
    if (oldCount && shape.fadeOld > 0.01) {
      gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, oldBuf);
      gl.uniform1f(U.uFade, shape.fadeOld);
      gl.drawElements(gl.LINES, oldCount, gl.UNSIGNED_SHORT, 0);
    }
    if (lineCount && shape.fadeNew > 0.01) {
      gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, lineBuf);
      gl.uniform1f(U.uFade, shape.fadeNew);
      gl.drawElements(gl.LINES, lineCount, gl.UNSIGNED_SHORT, 0);
    }
    gl.uniform1f(U.uFade, 1);
    gl.uniform1f(U.uMode, 1);
    gl.drawArrays(gl.POINTS, 0, n);
    gl.uniform1f(U.uMode, 2);
    gl.drawArrays(gl.POINTS, 0, n);
    gl.disableVertexAttribArray(A.phase);
    gl.disableVertexAttribArray(A.region);
    gl.disableVertexAttribArray(A.size);

    // sparks: the head and a short tail, each along its thread
    let k = 0;
    for (const s of sparks) {
      drift(tmpA, shape.cur, geo, s.a, u.time, u.drift);
      drift(tmpB, shape.cur, geo, s.b, u.time, u.drift);
      const tint = REGIONS[s.region].tint;
      for (let j = 0; j < TRAIL; j += 1) {
        const tt = Math.max(0, s.t - j * 0.12);
        const o = k * 7;
        sparkData[o] = tmpA[0] + (tmpB[0] - tmpA[0]) * tt;
        sparkData[o + 1] = tmpA[1] + (tmpB[1] - tmpA[1]) * tt;
        sparkData[o + 2] = tmpA[2] + (tmpB[2] - tmpA[2]) * tt;
        sparkData[o + 3] = 0.55 + tint[0] * 0.45;
        sparkData[o + 4] = 0.55 + tint[1] * 0.45;
        sparkData[o + 5] = 0.55 + tint[2] * 0.45;
        sparkData[o + 6] = (j === 0 ? 0.9 : 0.45 / j) * (0.6 + activity.act[s.region] * 0.6);
        k += 1;
      }
    }
    if (k) {
      gl.useProgram(sparkProg);
      gl.uniformMatrix4fv(SU.uProj, false, proj);
      gl.uniformMatrix3fv(SU.uRot, false, u.rot);
      gl.uniform1f(SU.uScale, u.scale);
      gl.uniform1f(SU.uDist, dist);
      gl.uniform1f(SU.uLift, lift);
      gl.uniform1f(SU.uPx, u.px);
      gl.bindBuffer(gl.ARRAY_BUFFER, sparkBuf);
      gl.bufferSubData(gl.ARRAY_BUFFER, 0, sparkData.subarray(0, k * 7));
      gl.enableVertexAttribArray(SA.pos);
      gl.vertexAttribPointer(SA.pos, 3, gl.FLOAT, false, 28, 0);
      gl.enableVertexAttribArray(SA.col);
      gl.vertexAttribPointer(SA.col, 3, gl.FLOAT, false, 28, 12);
      gl.enableVertexAttribArray(SA.bright);
      gl.vertexAttribPointer(SA.bright, 1, gl.FLOAT, false, 28, 24);
      gl.drawArrays(gl.POINTS, 0, k);
      gl.disableVertexAttribArray(SA.col);
      gl.disableVertexAttribArray(SA.bright);
    }
  }

  return {
    frame,
    destroy() {
      gl.deleteBuffer(nodeBuf);
      gl.deleteBuffer(posBuf);
      gl.deleteBuffer(lineBuf);
      gl.deleteBuffer(oldBuf);
      gl.deleteBuffer(sparkBuf);
      gl.deleteProgram(plexus);
      gl.deleteProgram(sparkProg);
      gl.getExtension("WEBGL_lose_context")?.loseContext();
    },
  };
}

// Without WebGL: the same brain in 2D, drawn less often and with fewer threads.
function canvasRenderer(canvas, geo) {
  const ctx = canvas.getContext("2d");
  const sx = new Float32Array(geo.count);
  const sy = new Float32Array(geo.count);
  const sb = new Float32Array(geo.count);
  const tmp = [0, 0, 0];
  let skip = false;
  function frame(u, activity, sparks, width, height, shape) {
    skip = !skip;
    if (skip || !ctx) return;
    ctx.globalCompositeOperation = "source-over";
    ctx.fillStyle = "#000";
    ctx.fillRect(0, 0, width, height);
    ctx.globalCompositeOperation = "lighter";
    const dist = fit(u.aspect);
    const f = (height / 2) / Math.tan((18 * Math.PI) / 180);
    const m = u.rot;
    for (let i = 0; i < geo.count; i += 1) {
      drift(tmp, shape.cur, geo, i, u.time, u.drift);
      const x = tmp[0] * u.scale;
      const y = tmp[1] * u.scale;
      const z = tmp[2] * u.scale;
      const rx = m[0] * x + m[3] * y + m[6] * z;
      const ry = m[1] * x + m[4] * y + m[7] * z + LIFT;
      const rz = m[2] * x + m[5] * y + m[8] * z;
      const w = dist - rz;
      sx[i] = width / 2 + (rx * f) / w;
      sy[i] = height / 2 - (ry * f) / w;
      const near = Math.max(0.2, Math.min(1.05, 0.62 + rz * 0.55));
      const tw = 0.62 + 0.38 * Math.sin(u.time * (0.7 + geo.phase[i] * 1.9) + geo.phase[i] * 37);
      sb[i] = u.base * near * tw + activity.act[geo.region[i]] * 1.05;
    }
    ctx.lineWidth = Math.max(1, u.px * 0.8);
    ctx.strokeStyle = `rgba(200,195,255,${(0.09 * shape.fadeNew).toFixed(3)})`;
    ctx.beginPath();
    const lines = shape.lines;
    for (let i = 0; i < lines.length; i += 4) {
      const a = lines[i];
      const b = lines[i + 1];
      ctx.moveTo(sx[a], sy[a]);
      ctx.lineTo(sx[b], sy[b]);
    }
    ctx.stroke();
    for (let i = 0; i < geo.count; i += 1) {
      const tint = REGIONS[geo.region[i]].tint;
      const a = Math.min(1, sb[i] * 0.8);
      const mix = Math.min(0.9, activity.act[geo.region[i]] * 1.3);
      const r = Math.round(255 * (0.8 + (tint[0] - 0.8) * mix));
      const g = Math.round(255 * (0.78 + (tint[1] - 0.78) * mix));
      const b = Math.round(255 * (1 + (tint[2] - 1) * mix));
      ctx.fillStyle = `rgba(${r},${g},${b},${a.toFixed(3)})`;
      const s = geo.size[i] * u.px * 1.6;
      ctx.fillRect(sx[i] - s / 2, sy[i] - s / 2, s, s);
    }
    ctx.fillStyle = "rgba(235,230,255,0.85)";
    for (const sp of sparks) {
      const x = sx[sp.a] + (sx[sp.b] - sx[sp.a]) * sp.t;
      const y = sy[sp.a] + (sy[sp.b] - sy[sp.a]) * sp.t;
      ctx.fillRect(x - 1.5 * u.px, y - 1.5 * u.px, 3 * u.px, 3 * u.px);
    }
  }
  return { frame, destroy() {} };
}
