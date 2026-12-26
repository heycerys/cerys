// Cerys's shapes: her brain's own nodes and threads can become other objects, places and
// visualizations, and always come home to the brain. Every form uses the same nodes, so a change is a
// morph, never a swap, and her activity still lights the same nodes: each region of the brain becomes one contiguous
// part of the new form (a band of the globe, a stretch of the helix), so "thinking" still lights one place.
//
// A builder returns points (and optionally its own threads and a per-frame animation); `buildForm` assigns them to
// nodes, links the threads and works out where each region now sits. Nothing here keeps anything: it draws and forgets.

import { REGIONS, rng } from "./geometry.js";

export const FAMILIES = [
  { id: "objects", label: "Objects" },
  { id: "cosmic", label: "Cosmic & environments" },
  { id: "voice", label: "Voice & data" },
  { id: "words", label: "Words & sketches" },
];

// The one list (the brain's tool and activity whitelist carry the same names: server/activity.py FORMS).
export const FORMS = [
  { id: "brain", label: "Her brain", family: "home" },
  { id: "core", label: "Core", family: "objects" },
  { id: "globe", label: "Globe", family: "objects" },
  { id: "helix", label: "DNA helix", family: "objects" },
  { id: "atom", label: "Atom", family: "objects" },
  { id: "portal", label: "Portal", family: "objects" },
  { id: "lattice", label: "Lattice", family: "objects" },
  { id: "heart", label: "Heart", family: "objects" },
  { id: "galaxy", label: "Galaxy", family: "cosmic" },
  { id: "starfield", label: "Star field", family: "cosmic" },
  { id: "wormhole", label: "Wormhole", family: "cosmic" },
  { id: "ocean", label: "Ocean", family: "cosmic" },
  { id: "terrain", label: "Terrain", family: "cosmic" },
  { id: "waveform", label: "Waveform", family: "voice" },
  { id: "rings", label: "Spectrum rings", family: "voice" },
  { id: "constellation", label: "Activity constellation", family: "voice" },
  { id: "word", label: "A word", family: "words" },
  { id: "sketch", label: "Your sketch", family: "words" },
];
export const FORM_IDS = new Set(FORMS.map((form) => form.id));
export const formLabel = (id) => FORMS.find((form) => form.id === id)?.label || id;

const TAU = Math.PI * 2;
const WORD_RE = /^[\p{L}\p{N} !?.,'&+-]{1,16}$/u;

/** A word she can spell: up to 16 letters, digits, spaces and light punctuation. */
export function cleanWord(value) {
  const text = String(value ?? "").replace(/\s+/g, " ").trim();
  return WORD_RE.test(text) ? text : "";
}

// ---------------------------------------------------------------------------------------------------------------
// Threads: nearest neighbours on a grid (fast for a few thousand nodes)
// ---------------------------------------------------------------------------------------------------------------
export function linkNearest(pos, count, { k = 3, cell = 0.15, maxLen = cell, extra = 0, rand = Math.random } = {}) {
  const lines = [];
  if (!k) return { lines: new Uint16Array(0), neighbours: Array.from({ length: count }, () => []) };
  const grid = new Map();
  const key = (x, y, z) => `${x},${y},${z}`;
  for (let i = 0; i < count; i += 1) {
    const g = key(Math.floor(pos[i * 3] / cell), Math.floor(pos[i * 3 + 1] / cell), Math.floor(pos[i * 3 + 2] / cell));
    if (!grid.has(g)) grid.set(g, []);
    grid.get(g).push(i);
  }
  const seen = new Set();
  const neighbours = Array.from({ length: count }, () => []);
  const link = (a, b) => {
    const id = a < b ? a * 65536 + b : b * 65536 + a;
    if (seen.has(id)) return;
    seen.add(id);
    lines.push(a, b);
    neighbours[a].push(b);
    neighbours[b].push(a);
  };
  for (let i = 0; i < count; i += 1) {
    const x = pos[i * 3];
    const y = pos[i * 3 + 1];
    const z = pos[i * 3 + 2];
    const gx = Math.floor(x / cell);
    const gy = Math.floor(y / cell);
    const gz = Math.floor(z / cell);
    const near = [];
    for (let dx = -1; dx <= 1; dx += 1) {
      for (let dy = -1; dy <= 1; dy += 1) {
        for (let dz = -1; dz <= 1; dz += 1) {
          for (const j of grid.get(key(gx + dx, gy + dy, gz + dz)) || []) {
            if (j === i) continue;
            const d = Math.hypot(pos[j * 3] - x, pos[j * 3 + 1] - y, pos[j * 3 + 2] - z);
            if (d < maxLen) near.push([d, j]);
          }
        }
      }
    }
    near.sort((a, b) => a[0] - b[0]);
    for (let n = 0; n < Math.min(k, near.length); n += 1) link(i, near[n][1]);
    if (extra && rand() < extra && near.length > k + 2) link(i, near[near.length - 1][1]);
  }
  return { lines: new Uint16Array(lines), neighbours };
}

function neighboursOf(lines, count) {
  const out = Array.from({ length: count }, () => []);
  for (let i = 0; i < lines.length; i += 2) {
    out[lines[i]].push(lines[i + 1]);
    out[lines[i + 1]].push(lines[i]);
  }
  return out;
}

// ---------------------------------------------------------------------------------------------------------------
// Small helpers
// ---------------------------------------------------------------------------------------------------------------
function gauss(rand) {
  let u = 0;
  let v = 0;
  while (u === 0) u = rand();
  while (v === 0) v = rand();
  return Math.sqrt(-2 * Math.log(u)) * Math.cos(TAU * v);
}

function rotY(x, z, a) {
  const c = Math.cos(a);
  const s = Math.sin(a);
  return [c * x + s * z, -s * x + c * z];
}

function rotX(y, z, a) {
  const c = Math.cos(a);
  const s = Math.sin(a);
  return [c * y - s * z, s * y + c * z];
}

function hash2(x, y) {
  const s = Math.sin(x * 127.1 + y * 311.7) * 43758.5453;
  return s - Math.floor(s);
}

function noise2(x, y) {
  const xi = Math.floor(x);
  const yi = Math.floor(y);
  const xf = x - xi;
  const yf = y - yi;
  const u = xf * xf * (3 - 2 * xf);
  const v = yf * yf * (3 - 2 * yf);
  const a = hash2(xi, yi);
  const b = hash2(xi + 1, yi);
  const c = hash2(xi, yi + 1);
  const d = hash2(xi + 1, yi + 1);
  return a + (b - a) * u + (c - a) * v + (a - b - c + d) * u * v;
}

function fbm(x, y) {
  return noise2(x, y) * 0.55 + noise2(x * 2.1, y * 2.1) * 0.28 + noise2(x * 4.3, y * 4.3) * 0.17;
}

function gridLines(cols, rows) {
  const lines = [];
  for (let r = 0; r < rows; r += 1) {
    for (let c = 0; c < cols; c += 1) {
      const i = r * cols + c;
      if (c + 1 < cols) lines.push(i, i + 1);
      if (r + 1 < rows) lines.push(i, i + cols);
    }
  }
  return lines;
}

// ---------------------------------------------------------------------------------------------------------------
// The forms. Each returns { points, keys, lines? (point indices), animate?, view?, nodeIndexed? }.
// ---------------------------------------------------------------------------------------------------------------
const BUILDERS = {
  core(n, rand) {
    const points = new Float32Array(n * 3);
    const keys = new Float32Array(n);
    const surface = Math.floor(n * 0.68);
    const golden = Math.PI * (3 - Math.sqrt(5));
    for (let i = 0; i < n; i += 1) {
      let x;
      let y;
      let z;
      if (i < surface) {
        y = 1 - (i / (surface - 1)) * 2;
        const r = Math.sqrt(1 - y * y);
        const th = golden * i;
        x = Math.cos(th) * r;
        z = Math.sin(th) * r;
        const R = 0.82 + (rand() - 0.5) * 0.02;
        x *= R; y *= R; z *= R;
      } else {
        const R = 0.62 * Math.cbrt(rand());
        const th = rand() * TAU;
        const ph = Math.acos(2 * rand() - 1);
        x = R * Math.sin(ph) * Math.cos(th);
        y = R * Math.cos(ph);
        z = R * Math.sin(ph) * Math.sin(th);
      }
      points.set([x, y, z], i * 3);
      keys[i] = Math.atan2(z, x) + (y > 0 ? 0 : 0.001);
    }
    return {
      points, keys, k: 4, cell: 0.16,
      animate(out, base, t) {
        const a = t * 0.18;
        for (let i = 0; i < base.length; i += 3) {
          const [x, z] = rotY(base[i], base[i + 2], a);
          out[i] = x; out[i + 1] = base[i + 1]; out[i + 2] = z;
        }
      },
    };
  },

  globe(n, rand) {
    const points = new Float32Array(n * 3);
    const keys = new Float32Array(n);
    const R = 0.86;
    const meridians = 14;
    const parallels = 9;
    const mCount = Math.floor(n * 0.5);
    const pCount = Math.floor(n * 0.4);
    let i = 0;
    for (let j = 0; j < mCount; j += 1, i += 1) {
      const m = j % meridians;
      const lon = (m / meridians) * TAU;
      const lat = -Math.PI / 2 + ((Math.floor(j / meridians) + 0.5) / Math.ceil(mCount / meridians)) * Math.PI;
      points.set([R * Math.cos(lat) * Math.cos(lon), R * Math.sin(lat), R * Math.cos(lat) * Math.sin(lon)], i * 3);
      keys[i] = lon;
    }
    for (let j = 0; j < pCount; j += 1, i += 1) {
      const p = j % parallels;
      const lat = -Math.PI / 2 + ((p + 1) / (parallels + 1)) * Math.PI;
      const lon = ((Math.floor(j / parallels) + 0.5) / Math.ceil(pCount / parallels)) * TAU;
      points.set([R * Math.cos(lat) * Math.cos(lon), R * Math.sin(lat), R * Math.cos(lat) * Math.sin(lon)], i * 3);
      keys[i] = lon;
    }
    for (; i < n; i += 1) {                      // lights scattered over the surface
      const lon = rand() * TAU;
      const lat = Math.asin(2 * rand() - 1);
      const r = R * (1.01 + rand() * 0.03);
      points.set([r * Math.cos(lat) * Math.cos(lon), r * Math.sin(lat), r * Math.cos(lat) * Math.sin(lon)], i * 3);
      keys[i] = lon;
    }
    return {
      points, keys, k: 2, cell: 0.13, maxLen: 0.13,
      animate(out, base, t) {
        const a = t * 0.16;
        for (let q = 0; q < base.length; q += 3) {
          const [x, z] = rotY(base[q], base[q + 2], a);
          const [y, z2] = rotX(base[q + 1], z, 0.38);
          out[q] = x; out[q + 1] = y; out[q + 2] = z2;
        }
      },
    };
  },

  helix(n, rand) {
    const points = new Float32Array(n * 3);
    const keys = new Float32Array(n);
    const turns = 3.2;
    const strand = Math.floor(n * 0.62);
    const rungs = 28;
    const perRung = Math.max(1, Math.floor((n - strand) / rungs));
    const height = 1.9;
    const radius = 0.36;
    let i = 0;
    for (let j = 0; j < strand; j += 1, i += 1) {
      const side = j % 2;
      const t = Math.floor(j / 2) / Math.ceil(strand / 2);
      const a = t * turns * TAU + side * Math.PI;
      points.set([radius * Math.cos(a), -0.98 + t * height, radius * Math.sin(a)], i * 3);
      keys[i] = t;
    }
    for (let r = 0; r < rungs && i < n; r += 1) {
      const t = (r + 0.5) / rungs;
      const a = t * turns * TAU;
      for (let s = 1; s <= perRung && i < n; s += 1, i += 1) {
        const f = s / (perRung + 1);
        const x = radius * Math.cos(a) * (1 - 2 * f);
        const z = radius * Math.sin(a) * (1 - 2 * f);
        points.set([x, -0.98 + t * height, z], i * 3);
        keys[i] = t;
      }
    }
    for (; i < n; i += 1) {
      const t = rand();
      const a = t * turns * TAU + (rand() < 0.5 ? 0 : Math.PI);
      const r = radius + gauss(rand) * 0.03;
      points.set([r * Math.cos(a), -0.98 + t * height, r * Math.sin(a)], i * 3);
      keys[i] = t;
    }
    return {
      points, keys, k: 2, cell: 0.1, maxLen: 0.1,
      animate(out, base, t) {
        const a = t * 0.55;
        for (let q = 0; q < base.length; q += 3) {
          const [x, z] = rotY(base[q], base[q + 2], a);
          out[q] = x; out[q + 1] = base[q + 1]; out[q + 2] = z;
        }
      },
    };
  },

  atom(n, rand) {
    const points = new Float32Array(n * 3);
    const keys = new Float32Array(n);
    const nucleus = Math.floor(n * 0.24);
    const orbits = [[0, 0.0], [1, 1.05], [2, 2.1]];
    const meta = new Float32Array(n * 2);    // orbit id, angle
    for (let i = 0; i < n; i += 1) {
      if (i < nucleus) {
        const R = 0.2 * Math.cbrt(rand());
        const th = rand() * TAU;
        const ph = Math.acos(2 * rand() - 1);
        points.set([R * Math.sin(ph) * Math.cos(th), R * Math.cos(ph), R * Math.sin(ph) * Math.sin(th)], i * 3);
        keys[i] = -1 + rand() * 0.1;
        meta[i * 2] = -1;
      } else {
        const o = orbits[(i - nucleus) % 3];
        const a = rand() * TAU;
        meta[i * 2] = o[0];
        meta[i * 2 + 1] = a;
        points.set(orbitPoint(o[1], a, gauss(rand) * 0.012), i * 3);
        keys[i] = o[0] + a / TAU;
      }
    }
    function orbitPoint(tilt, a, jitter) {
      const x = 0.95 * Math.cos(a);
      const y = 0.32 * Math.sin(a) + jitter;
      const [x2, z2] = rotY(x, 0, tilt);
      const [y3, z3] = rotX(y, z2, 0.5);
      return [x2, y3, z3];
    }
    return {
      points, keys, k: 2, cell: 0.1, maxLen: 0.1,
      // the orbit nodes travel along their rings; the nucleus trembles
      animate(out, base, t, ctx) {
        const nodeMeta = ctx.meta;
        for (let i = 0; i < ctx.count; i += 1) {
          const q = i * 3;
          const o = nodeMeta[i * 2];
          if (o < 0) {
            const s = 1 + 0.04 * Math.sin(t * 3 + i);
            out[q] = base[q] * s; out[q + 1] = base[q + 1] * s; out[q + 2] = base[q + 2] * s;
          } else {
            const p = orbitPoint(orbits[o][1], nodeMeta[i * 2 + 1] + t * (0.5 + o * 0.17), 0);
            out[q] = p[0]; out[q + 1] = p[1]; out[q + 2] = p[2];
          }
        }
      },
      meta,
    };
  },

  portal(n, rand) {
    const points = new Float32Array(n * 3);
    const keys = new Float32Array(n);
    const meta = new Float32Array(n * 2);
    for (let i = 0; i < n; i += 1) {
      const u = rand() * TAU;
      const v = rand() * TAU;
      meta[i * 2] = u;
      meta[i * 2 + 1] = v;
      points.set(torus(u, v), i * 3);
      keys[i] = u;
    }
    function torus(u, v) {
      const R = 0.68;
      const r = 0.22;
      const x = (R + r * Math.cos(v)) * Math.cos(u);
      const y = (R + r * Math.cos(v)) * Math.sin(u);
      const z = r * Math.sin(v);
      return [x, y, z];
    }
    return {
      points, keys, k: 3, cell: 0.12, maxLen: 0.12, meta,
      animate(out, base, t, ctx) {
        for (let i = 0; i < ctx.count; i += 1) {
          const p = torus(ctx.meta[i * 2] + t * 0.12, ctx.meta[i * 2 + 1] + t * 0.9);
          const [y, z] = rotX(p[1], p[2], 0.25);
          out[i * 3] = p[0]; out[i * 3 + 1] = y; out[i * 3 + 2] = z;
        }
      },
    };
  },

  lattice(n) {
    const points = new Float32Array(n * 3);
    const keys = new Float32Array(n);
    const m = Math.max(2, Math.round(Math.cbrt(n)));
    const step = 1.3 / (m - 1);
    for (let i = 0; i < n; i += 1) {
      const c = i % (m * m * m);
      const x = (c % m) * step - 0.65;
      const y = (Math.floor(c / m) % m) * step - 0.65;
      const z = Math.floor(c / (m * m)) * step - 0.65;
      const lift = i >= m * m * m ? 0.02 : 0;
      points.set([x + lift, y, z], i * 3);
      keys[i] = x;
    }
    return {
      points, keys, k: 6, cell: step * 1.05, maxLen: step * 1.05,
      animate(out, base, t) {
        const ay = t * 0.21;
        const ax = 0.42 + 0.15 * Math.sin(t * 0.13);
        for (let q = 0; q < base.length; q += 3) {
          const [x, z] = rotY(base[q], base[q + 2], ay);
          const [y, z2] = rotX(base[q + 1], z, ax);
          out[q] = x; out[q + 1] = y; out[q + 2] = z2;
        }
      },
    };
  },

  heart(n, rand) {
    const points = new Float32Array(n * 3);
    const keys = new Float32Array(n);
    // the classic heart surface (z up in its formula; y up here)
    const f = (x, y, z) => {
      const a = x * x + 2.25 * z * z + y * y - 1;
      return a * a * a - x * x * y * y * y - 0.1125 * z * z * y * y * y;
    };
    let i = 0;
    for (let tries = 0; i < n && tries < 400000; tries += 1) {
      const x = (rand() * 2 - 1) * 1.25;
      const y = (rand() * 2 - 1) * 1.3;
      const z = (rand() * 2 - 1) * 0.8;
      const v = f(x, y, z);
      if (v > 0) continue;
      if (i % 3 !== 0 && v < -0.02) continue;     // two thirds on the skin
      points.set([x * 0.62, y * 0.62 + 0.05, z * 0.62], i * 3);
      keys[i] = x;
      i += 1;
    }
    for (; i < n; i += 1) points.set([gauss(rand) * 0.2, gauss(rand) * 0.2, gauss(rand) * 0.1], i * 3);
    return {
      points, keys, k: 3, cell: 0.1, maxLen: 0.1,
      animate(out, base, t) {
        const beat = (ph) => Math.max(0, Math.sin(ph)) ** 8;
        const p = (t * 1.25) % 1;
        const s = 1 + 0.07 * beat(p * TAU) + 0.04 * beat(p * TAU - 0.9);
        const a = 0.25 * Math.sin(t * 0.3);
        for (let q = 0; q < base.length; q += 3) {
          const [x, z] = rotY(base[q] * s, base[q + 2] * s, a);
          out[q] = x; out[q + 1] = base[q + 1] * s; out[q + 2] = z;
        }
      },
    };
  },

  galaxy(n, rand) {
    const points = new Float32Array(n * 3);
    const keys = new Float32Array(n);
    const meta = new Float32Array(n * 3);      // radius, angle, height
    const bulge = Math.floor(n * 0.16);
    for (let i = 0; i < n; i += 1) {
      let r;
      let a;
      let h;
      if (i < bulge) {
        r = Math.abs(gauss(rand)) * 0.12;
        a = rand() * TAU;
        h = gauss(rand) * 0.06;
      } else {
        const arm = i % 3;
        r = 0.1 + 1.05 * Math.pow(rand(), 0.85);
        a = arm * (TAU / 3) + r * 3.4 + gauss(rand) * 0.22;
        h = gauss(rand) * 0.035 * (1.3 - r);
      }
      meta.set([r, a, h], i * 3);
      points.set([r * Math.cos(a), h, r * Math.sin(a)], i * 3);
      keys[i] = (a % TAU + TAU) % TAU;
    }
    return {
      points, keys, k: 2, cell: 0.11, maxLen: 0.11, meta, view: { sway: 0.4 },
      animate(out, base, t, ctx) {
        for (let i = 0; i < ctx.count; i += 1) {
          const r = ctx.meta[i * 3];
          const a = ctx.meta[i * 3 + 1] + t * (0.16 / (0.25 + r));
          const x = r * Math.cos(a);
          const z = r * Math.sin(a);
          const [y, z2] = rotX(ctx.meta[i * 3 + 2], z, 1.05);
          out[i * 3] = x; out[i * 3 + 1] = y - 0.05; out[i * 3 + 2] = z2;
        }
      },
    };
  },

  starfield(n, rand) {
    const points = new Float32Array(n * 3);
    const keys = new Float32Array(n);
    for (let i = 0; i < n; i += 1) {
      points.set([(rand() * 2 - 1) * 4.2, (rand() * 2 - 1) * 2.6, -9 + rand() * 12], i * 3);
      keys[i] = points[i * 3];
    }
    return {
      points, keys, k: 0, view: { sway: 0.25 },
      animate(out, base, t) {
        for (let q = 0; q < base.length; q += 3) {
          out[q] = base[q];
          out[q + 1] = base[q + 1];
          out[q + 2] = ((base[q + 2] + 9 + t * 0.85) % 12) - 9;
        }
      },
    };
  },

  wormhole(n) {
    const points = new Float32Array(n * 3);
    const keys = new Float32Array(n);
    const ringCount = 42;
    const per = Math.max(8, Math.floor(n / ringCount));
    const lines = [];
    for (let i = 0; i < n; i += 1) {
      const ring = Math.min(ringCount - 1, Math.floor(i / per));
      const j = i - ring * per;
      const a = (j / per) * TAU;
      const z = -9 + (ring / ringCount) * 12;
      points.set([Math.cos(a), Math.sin(a), z], i * 3);
      keys[i] = a;
      if (j > 0) lines.push(i - 1, i);
      if (j === per - 1) lines.push(i, i - per + 1);
    }
    return {
      points, keys, lines, view: { sway: 0.2 },
      animate(out, base, t) {
        for (let q = 0; q < base.length; q += 3) {
          const z = ((base[q + 2] + 9 + t * 1.1) % 12) - 9;
          const a = Math.atan2(base[q + 1], base[q]) + z * 0.22 + t * 0.35;
          const r = 0.95 + 0.18 * Math.sin(z * 0.7 + t);
          out[q] = r * Math.cos(a); out[q + 1] = r * Math.sin(a) + 0.05; out[q + 2] = z;
        }
      },
    };
  },

  ocean(n) {
    const cols = Math.max(8, Math.round(Math.sqrt(n * 1.5)));
    const rows = Math.floor(n / cols);
    const points = new Float32Array(n * 3);
    const keys = new Float32Array(n);
    for (let i = 0; i < n; i += 1) {
      const c = i % cols;
      const r = Math.min(rows - 1, Math.floor(i / cols));
      points.set([-3.2 + (c / (cols - 1)) * 6.4, -0.62, -7 + (r / Math.max(1, rows - 1)) * 8.4], i * 3);
      keys[i] = c / cols;
    }
    return {
      points, keys, lines: gridLines(cols, rows), view: { sway: 0.2 },
      animate(out, base, t, ctx) {
        const amp = 1 + (ctx.her || 0) * 1.4 + (ctx.you || 0) * 0.8;
        for (let q = 0; q < base.length; q += 3) {
          const x = base[q];
          const z = base[q + 2];
          const w = 0.11 * Math.sin(0.9 * x + 1.1 * t) + 0.07 * Math.sin(1.6 * z - 1.3 * t + 0.4 * x)
            + 0.045 * Math.sin(2.4 * (x + z) + 2.1 * t);
          out[q] = x; out[q + 1] = base[q + 1] + w * amp; out[q + 2] = z;
        }
      },
    };
  },

  terrain(n) {
    const cols = Math.max(8, Math.round(Math.sqrt(n * 1.5)));
    const rows = Math.floor(n / cols);
    const points = new Float32Array(n * 3);
    const keys = new Float32Array(n);
    for (let i = 0; i < n; i += 1) {
      const c = i % cols;
      const r = Math.min(rows - 1, Math.floor(i / cols));
      points.set([-3.2 + (c / (cols - 1)) * 6.4, -0.7, -7 + (r / Math.max(1, rows - 1)) * 8.4], i * 3);
      keys[i] = c / cols;
    }
    return {
      points, keys, lines: gridLines(cols, rows), view: { sway: 0.2 },
      animate(out, base, t) {
        for (let q = 0; q < base.length; q += 3) {
          const x = base[q];
          const z = base[q + 2];
          const h = fbm(x * 0.55 + 10, (z - t * 0.35) * 0.55 + 10);
          const valley = Math.min(1, Math.abs(x) / 1.4);
          out[q] = x; out[q + 1] = base[q + 1] + (h - 0.35) * 1.25 * valley; out[q + 2] = z;
        }
      },
    };
  },

  waveform(n) {
    const strands = 5;
    const per = Math.floor(n / strands);
    const points = new Float32Array(n * 3);
    const keys = new Float32Array(n);
    const lines = [];
    for (let i = 0; i < n; i += 1) {
      const s = Math.min(strands - 1, Math.floor(i / per));
      const j = i - s * per;
      points.set([-1.7 + (j / Math.max(1, per - 1)) * 3.4, 0, -0.5 + (s / (strands - 1)) * 1.0], i * 3);
      keys[i] = j / per;
      if (j > 0 && s === Math.floor((i - 1) / per)) lines.push(i - 1, i);
    }
    return {
      points, keys, lines, view: { sway: 0.35 },
      animate(out, base, t, ctx) {
        const level = 0.05 + (ctx.her || 0) * 0.62 + (ctx.you || 0) * 0.45 + (ctx.busy ? 0.06 : 0);
        for (let q = 0; q < base.length; q += 3) {
          const x = base[q];
          const z = base[q + 2];
          const env = Math.exp(-x * x * 0.55);
          const y = env * level * (Math.sin(x * 5.2 - t * 4.1 + z * 2.0) * 0.7 + Math.sin(x * 11.3 + t * 6.3 - z) * 0.3);
          out[q] = x; out[q + 1] = y; out[q + 2] = z;
        }
      },
    };
  },

  rings(n) {
    const count = 7;
    const per = Math.floor(n / count);
    const points = new Float32Array(n * 3);
    const keys = new Float32Array(n);
    const lines = [];
    for (let i = 0; i < n; i += 1) {
      const ring = Math.min(count - 1, Math.floor(i / per));
      const j = i - ring * per;
      const a = (j / per) * TAU;
      const R = 0.2 + ring * 0.13;
      points.set([R * Math.cos(a), R * Math.sin(a), 0], i * 3);
      keys[i] = ring + j / per;
      if (j > 0) lines.push(i - 1, i);
      if (j === per - 1) lines.push(i, i - per + 1);
    }
    return {
      points, keys, lines, view: { sway: 0.5 },
      animate(out, base, t, ctx) {
        const level = (ctx.her || 0) * 0.9 + (ctx.you || 0) * 0.7 + (ctx.busy ? 0.15 : 0.04);
        for (let q = 0; q < base.length; q += 3) {
          const R = Math.hypot(base[q], base[q + 1]);
          const ring = Math.round((R - 0.2) / 0.13);
          const a = Math.atan2(base[q + 1], base[q]) + t * (ring % 2 ? -0.25 : 0.3) * (1 + ring * 0.1);
          const r = R * (1 + level * 0.22 * Math.sin(a * (3 + ring) + t * (2 + ring * 0.4)));
          out[q] = r * Math.cos(a); out[q + 1] = r * Math.sin(a) + 0.02; out[q + 2] = 0.04 * Math.sin(t + ring);
        }
      },
    };
  },

  // One cluster per kind of activity, each swelling with what she is doing right now. Nodes keep their own region.
  constellation(n, rand, ctx) {
    const nreg = REGIONS.length;
    const centers = [];
    for (let r = 0; r < nreg; r += 1) {
      const a = (r / nreg) * TAU + 0.3;
      centers.push([0.78 * Math.cos(a), 0.55 * Math.sin(a) + 0.02, 0.15 * Math.sin(a * 2)]);
    }
    const points = new Float32Array(n * 3);
    const meta = new Float32Array(n * 3);
    for (let i = 0; i < n; i += 1) {
      const r = ctx.region[i] | 0;
      const off = [gauss(rand), gauss(rand), gauss(rand)];
      meta.set(off, i * 3);
      const c = centers[r];
      points.set([c[0] + off[0] * 0.09, c[1] + off[1] * 0.09, c[2] + off[2] * 0.09], i * 3);
    }
    return {
      points, nodeIndexed: true, k: 3, cell: 0.09, maxLen: 0.09, meta, view: { sway: 0.5 },
      animate(out, base, t, c2) {
        for (let i = 0; i < c2.count; i += 1) {
          const r = c2.region[i] | 0;
          const spread = 0.08 + Math.min(1.2, c2.act[r] || 0) * 0.16;
          const spin = t * 0.08;
          const cc = centers[r];
          const [cx, cz] = rotY(cc[0], cc[2], spin);
          out[i * 3] = cx + c2.meta[i * 3] * spread;
          out[i * 3 + 1] = cc[1] + c2.meta[i * 3 + 1] * spread;
          out[i * 3 + 2] = cz + c2.meta[i * 3 + 2] * spread;
        }
      },
    };
  },

  word(n, rand, ctx) {
    const text = cleanWord(ctx.word) || "CERYS";
    if (typeof document === "undefined") throw new Error("no canvas here");
    const canvas = document.createElement("canvas");
    const W = 900;
    const H = 260;
    canvas.width = W;
    canvas.height = H;
    const g = canvas.getContext("2d", { willReadFrequently: true });
    if (!g) throw new Error("no 2D canvas");
    let size = 200;
    g.font = `700 ${size}px ui-sans-serif, Inter, Arial, sans-serif`;
    const width = g.measureText(text).width || 1;
    size = Math.min(210, Math.floor((size * (W - 40)) / width));
    g.font = `700 ${size}px ui-sans-serif, Inter, Arial, sans-serif`;
    g.fillStyle = "#fff";
    g.textAlign = "center";
    g.textBaseline = "middle";
    g.fillText(text, W / 2, H / 2 + size * 0.04);
    const data = g.getImageData(0, 0, W, H).data;
    const lit = [];
    for (let y = 0; y < H; y += 2) {
      for (let x = 0; x < W; x += 2) if (data[(y * W + x) * 4 + 3] > 128) lit.push(x, y);
    }
    if (lit.length < 8) throw new Error("nothing to spell");
    const points = new Float32Array(n * 3);
    const keys = new Float32Array(n);
    const pairs = lit.length / 2;
    const scale = 2.9 / W;
    for (let i = 0; i < n; i += 1) {
      const p = Math.floor((i / n) * pairs + rand() * (pairs / n)) % pairs;
      const x = (lit[p * 2] - W / 2) * scale + (rand() - 0.5) * 0.008;
      const y = -(lit[p * 2 + 1] - H / 2) * scale + (rand() - 0.5) * 0.008;
      points.set([x, y + 0.02, (rand() - 0.5) * 0.08], i * 3);
      keys[i] = x;
    }
    return {
      points, keys, k: 3, cell: 0.06, maxLen: 0.06, view: { sway: 0.45 },
      animate(out, base, t) {
        for (let q = 0; q < base.length; q += 3) {
          out[q] = base[q];
          out[q + 1] = base[q + 1] + 0.012 * Math.sin(t * 1.6 + base[q] * 3);
          out[q + 2] = base[q + 2];
        }
      },
    };
  },

  // The owner's drawing from the sketchboard: strokes as [[x, y], ...] in board pixels.
  sketch(n, rand, ctx) {
    const strokes = (Array.isArray(ctx.strokes) ? ctx.strokes : [])
      .map((s) => (Array.isArray(s?.points) ? s.points : s))
      .filter((s) => Array.isArray(s) && s.length > 1);
    if (!strokes.length) throw new Error("the sketchboard is empty");
    const segs = [];
    let total = 0;
    let minX = Infinity;
    let minY = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;
    strokes.forEach((s, si) => {
      for (let j = 0; j < s.length; j += 1) {
        const [x, y] = s[j];
        minX = Math.min(minX, x); maxX = Math.max(maxX, x);
        minY = Math.min(minY, y); maxY = Math.max(maxY, y);
        if (j) {
          const len = Math.hypot(x - s[j - 1][0], y - s[j - 1][1]);
          segs.push({ si, a: s[j - 1], b: s[j], start: total, len });
          total += len;
        }
      }
    });
    if (!total) throw new Error("the sketch has no lines");
    const span = Math.max(maxX - minX, (maxY - minY) * 1.5, 1);
    const scale = 2.6 / span;
    const cx = (minX + maxX) / 2;
    const cy = (minY + maxY) / 2;
    const points = new Float32Array(n * 3);
    const keys = new Float32Array(n);
    const strokeOf = new Int32Array(n);
    let s = 0;
    for (let i = 0; i < n; i += 1) {
      const d = (i / n) * total;
      while (s < segs.length - 1 && segs[s].start + segs[s].len < d) s += 1;
      const seg = segs[s];
      const f = seg.len ? Math.min(1, (d - seg.start) / seg.len) : 0;
      const x = seg.a[0] + (seg.b[0] - seg.a[0]) * f;
      const y = seg.a[1] + (seg.b[1] - seg.a[1]) * f;
      points.set([(x - cx) * scale, -(y - cy) * scale + 0.03, (rand() - 0.5) * 0.05], i * 3);
      keys[i] = i / n;
      strokeOf[i] = seg.si;
    }
    const lines = [];
    for (let i = 1; i < n; i += 1) if (strokeOf[i] === strokeOf[i - 1]) lines.push(i - 1, i);
    return {
      points, keys, lines, view: { sway: 0.45 },
      animate(out, base, t) {
        for (let q = 0; q < base.length; q += 3) {
          out[q] = base[q];
          out[q + 1] = base[q + 1] + 0.01 * Math.sin(t * 1.3 + base[q] * 2.5);
          out[q + 2] = base[q + 2];
        }
      },
    };
  },
};

/** Node order for the region-coherent assignment: by region, then front to back. */
export function brainOrder(geo) {
  return Array.from({ length: geo.count }, (_, i) => i)
    .sort((a, b) => (geo.region[a] - geo.region[b]) || (geo.positions[a * 3] - geo.positions[b * 3]));
}

/**
 * Build one form for the brain's nodes: node-indexed base positions, threads, neighbours, region centres, the view
 * and the per-frame animation. `opts`: { word, strokes, seed }. Throws when the form can't be made (no word, no sketch).
 */
export function buildForm(id, geo, order, opts = {}) {
  const n = geo.count;
  if (id === "brain" || !BUILDERS[id]) {
    return {
      id: "brain", base: geo.positions, lines: geo.lines, neighbours: geo.neighbours, centers: geo.home.centers,
      view: { sway: 1 }, animate: null,
    };
  }
  const rand = rng((opts.seed ?? 1729) + id.length * 7919);
  const built = BUILDERS[id](n, rand, { region: geo.region, word: opts.word, strokes: opts.strokes });
  const base = new Float32Array(n * 3);
  let pointToNode = null;
  let meta = built.meta || null;
  if (built.nodeIndexed) {
    base.set(built.points);
  } else {
    const sorted = Array.from({ length: n }, (_, i) => i).sort((a, b) => built.keys[a] - built.keys[b]);
    pointToNode = new Int32Array(n);
    for (let j = 0; j < n; j += 1) pointToNode[sorted[j]] = order[j];
    for (let p = 0; p < n; p += 1) {
      const node = pointToNode[p];
      base[node * 3] = built.points[p * 3];
      base[node * 3 + 1] = built.points[p * 3 + 1];
      base[node * 3 + 2] = built.points[p * 3 + 2];
    }
    if (meta) {                                  // per-point animation data follows its point to its node
      const width = meta.length / n;
      const moved = new Float32Array(meta.length);
      for (let p = 0; p < n; p += 1) {
        for (let w = 0; w < width; w += 1) moved[pointToNode[p] * width + w] = meta[p * width + w];
      }
      meta = moved;
    }
  }
  let lines;
  let neighbours;
  if (built.lines) {
    const out = new Uint16Array(built.lines.length);
    for (let i = 0; i < built.lines.length; i += 1) out[i] = pointToNode ? pointToNode[built.lines[i]] : built.lines[i];
    lines = out;
    neighbours = neighboursOf(lines, n);
  } else {
    ({ lines, neighbours } = linkNearest(base, n, { k: built.k ?? 3, cell: built.cell ?? 0.15,
      maxLen: built.maxLen ?? built.cell ?? 0.15, rand }));
  }
  const centers = REGIONS.map(() => [0, 0, 0, 0]);
  for (let i = 0; i < n; i += 1) {
    const c = centers[geo.region[i]];
    c[0] += base[i * 3]; c[1] += base[i * 3 + 1]; c[2] += base[i * 3 + 2]; c[3] += 1;
  }
  return {
    id, base, lines, neighbours, meta,
    centers: centers.map(([x, y, z, k]) => (k ? [x / k, y / k, z / k] : [0, 0, 0])),
    view: { sway: 1, ...(built.view || {}) },
    animate: built.animate || null,
  };
}
