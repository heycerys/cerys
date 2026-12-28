'use strict';
// Cerys on the phone: the nodes of Cerys Desktop's brain (apps/cockpit/ui/src/lib/brain/geometry.js and plexus.js),
// node for node: the same seed, sizes, regions, threads, motion and activity rules. The owner's choice:
// at home she is the **core** (forms.js "core"), and she becomes the **lattice** while she thinks and the **activity
// constellation** while her tools run, morphing the same nodes (forms.js / plexus.js createShaper, ported below), so
// her activity still lights the same regions. app.js feeds it her live activity (GET /api/activity, the feed Cerys Desktop's
// Brain watches) plus this phone's own voice (your level, her voice's envelope).
// The page's theme colours it (CSS custom properties --brain-*): glowing threads on dark themes, ink on light ones.
// Nothing here keeps or sends anything: it draws and forgets.
(function () {
  // ------------------------------------------------------------------------------------------------ geometry
  // Space: x runs front (-) to back (+), y up, z across the hemispheres. Roughly x -1..1, y -1..0.75, z -0.7..0.7.
  const REGIONS = [
    { id: 'frontal', key: 'think', tint: [0.86, 0.80, 1.0] },
    { id: 'motor', key: 'hands', tint: [0.50, 0.86, 1.0] },
    { id: 'parietal', key: 'files', tint: [0.62, 0.74, 1.0] },
    { id: 'occipital', key: 'web', tint: [0.42, 0.98, 0.90] },
    { id: 'temporal', key: 'hear', tint: [0.52, 1.0, 0.74] },
    { id: 'broca', key: 'speak', tint: [1.0, 0.58, 0.92] },
    { id: 'hippocampus', key: 'memory', tint: [1.0, 0.72, 0.84] },
    { id: 'cerebellum', key: 'engine', tint: [1.0, 0.80, 0.52] },
    { id: 'brainstem', key: 'engine', tint: [1.0, 0.76, 0.46] },
  ];
  const R = Object.fromEntries(REGIONS.map((region, index) => [region.id, index]));
  const NREG = REGIONS.length;

  function rng(seed) {
    let a = seed >>> 0;
    return () => {
      a = (a + 0x6D2B79F5) >>> 0;
      let t = a;
      t = Math.imul(t ^ (t >>> 15), t | 1);
      t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }

  // [cx, cy, cz, rx, ry, rz]
  const BODY = [0.04, 0.13, 0, 0.94, 0.65, 0.68];
  const FRONT = [-0.46, 0.05, 0, 0.50, 0.58, 0.63];
  const BACK = [0.54, 0.05, 0, 0.44, 0.53, 0.58];
  const TEMPORAL = [-0.10, -0.33, 0, 0.56, 0.27, 0.60];
  const CEREBELLUM = [0.52, -0.45, 0, 0.38, 0.22, 0.48];
  const STEM_A = [0.19, -0.36];
  const STEM_B = [0.24, -0.99];
  const STEM_R = 0.105;

  function inEll(x, y, z, e) {
    const dx = (x - e[0]) / e[3];
    const dy = (y - e[1]) / e[4];
    const dz = (z - e[2]) / e[5];
    return dx * dx + dy * dy + dz * dz <= 1;
  }
  function segDist2(px, py, ax, ay, bx, by) {
    const vx = bx - ax;
    const vy = by - ay;
    const t = Math.max(0, Math.min(1, ((px - ax) * vx + (py - ay) * vy) / (vx * vx + vy * vy)));
    const dx = px - (ax + vx * t);
    const dy = py - (ay + vy * t);
    return dx * dx + dy * dy;
  }
  function cerebrum(x, y, z) {
    return (inEll(x, y, z, BODY) && y > -0.27)
      || (inEll(x, y, z, FRONT) && y > -0.22)
      || (inEll(x, y, z, BACK) && y > -0.20)
      || (inEll(x, y, z, TEMPORAL) && x < 0.38);
  }
  function cerebellum(x, y, z) { return inEll(x, y, z, CEREBELLUM) && !cerebrum(x, y, z); }
  function brainstem(x, y, z) {
    const t = Math.max(0, Math.min(1, (STEM_A[1] - y) / (STEM_A[1] - STEM_B[1])));
    const r = STEM_R * (1 - 0.38 * t);
    return Math.abs(z) < r * 1.1 && segDist2(x, y, STEM_A[0], STEM_A[1], STEM_B[0], STEM_B[1]) < r * r
      && !cerebrum(x, y, z) && !cerebellum(x, y, z);
  }
  function inFissure(x, y, z) {
    return Math.abs(z) > 0.28 && segDist2(x, y, -0.60, -0.17, 0.30, 0.00) < 0.032 * 0.032;
  }
  function regionOf(x, y, z, part) {
    if (part === 'stem') return R.brainstem;
    if (part === 'cbl') return R.cerebellum;
    if (y < -0.13 && x > -0.36 && x < 0.24 && Math.abs(z) < 0.30) return R.hippocampus;
    if (x < -0.20 && x > -0.64 && y > -0.21 && y < 0.11 && Math.abs(z) > 0.24) return R.broca;
    if (y < -0.08 && x > -0.64 && x < 0.40) return R.temporal;
    if (x > -0.24 && x < 0.06 && y > 0.10) return R.motor;
    if (x <= -0.24) return R.frontal;
    if (x >= 0.50) return R.occipital;
    return R.parietal;
  }
  function nearSurface(test, x, y, z, cx, cy, step) {
    const dx = x - cx;
    const dy = y - cy;
    const len = Math.hypot(dx, dy, z) || 1;
    return !test(x + (dx / len) * step, y + (dy / len) * step, z + (z / len) * step);
  }

  // Cerys Desktop's buildBrain() with its defaults: the same brain, node for node.
  function buildBrain({ seed = 1729, cortex = 1900, cbl = 280, stem = 72 } = {}) {
    const rand = rng(seed);
    const pos = [];
    const part = [];
    const box = { x: [-1.04, 1.04], y: [-1.0, 0.74], z: [-0.70, 0.70] };
    const sample = () => [
      box.x[0] + rand() * (box.x[1] - box.x[0]),
      box.y[0] + rand() * (box.y[1] - box.y[0]),
      box.z[0] + rand() * (box.z[1] - box.z[0]),
    ];
    let made = 0;
    for (let tries = 0; made < cortex && tries < 400000; tries += 1) {
      const [x, y, z] = sample();
      if (!cerebrum(x, y, z)) continue;
      if (inFissure(x, y, z) && rand() < 0.88) continue;
      const surface = made % 3 === 0;
      if (surface && !nearSurface(cerebrum, x, y, z, 0.02, 0.02, 0.07)) continue;
      pos.push(x, y, z);
      part.push('cortex');
      made += 1;
    }
    for (let tries = 0, n = 0; n < cbl && tries < 200000; tries += 1) {
      const [x, y, z] = sample();
      if (!cerebellum(x, y, z)) continue;
      pos.push(x, y, z);
      part.push('cbl');
      n += 1;
    }
    for (let tries = 0, n = 0; n < stem && tries < 400000; tries += 1) {
      const [x, y, z] = sample();
      if (!brainstem(x, y, z)) continue;
      pos.push(x, y, z);
      part.push('stem');
      n += 1;
    }
    const count = part.length;
    const positions = new Float32Array(pos);
    const cell = 0.17;
    const grid = new Map();
    const key = (gx, gy, gz) => `${gx},${gy},${gz}`;
    for (let i = 0; i < count; i += 1) {
      const k = key(Math.floor(positions[i * 3] / cell), Math.floor(positions[i * 3 + 1] / cell),
        Math.floor(positions[i * 3 + 2] / cell));
      if (!grid.has(k)) grid.set(k, []);
      grid.get(k).push(i);
    }
    const seen = new Set();
    const lines = [];
    const neighbours = Array.from({ length: count }, () => []);
    const link = (a, b) => {
      const k = a < b ? a * 65536 + b : b * 65536 + a;
      if (seen.has(k)) return;
      seen.add(k);
      lines.push(a, b);
      neighbours[a].push(b);
      neighbours[b].push(a);
    };
    for (let i = 0; i < count; i += 1) {
      const x = positions[i * 3];
      const y = positions[i * 3 + 1];
      const z = positions[i * 3 + 2];
      const gx = Math.floor(x / cell);
      const gy = Math.floor(y / cell);
      const gz = Math.floor(z / cell);
      const near = [];
      for (let dx = -1; dx <= 1; dx += 1) {
        for (let dy = -1; dy <= 1; dy += 1) {
          for (let dz = -1; dz <= 1; dz += 1) {
            for (const j of grid.get(key(gx + dx, gy + dy, gz + dz)) || []) {
              if (j === i) continue;
              const d = Math.hypot(positions[j * 3] - x, positions[j * 3 + 1] - y, positions[j * 3 + 2] - z);
              if (d < cell) near.push([d, j]);
            }
          }
        }
      }
      near.sort((a, b) => a[0] - b[0]);
      const fine = part[i] !== 'cortex';
      const k = fine ? 5 : 4;
      for (let n = 0; n < Math.min(k, near.length); n += 1) link(i, near[n][1]);
      if (!fine && rand() < 0.10 && near.length > 6) link(i, near[near.length - 1][1]);
    }
    return finish(positions, part, lines, neighbours, rand);
  }

  function finish(positionsIn, partIn, linesIn, neighboursIn, rand) {
    const n = partIn.length;
    const comp = new Int32Array(n).fill(-1);
    let best = -1;
    let bestSize = 0;
    for (let i = 0, c = 0; i < n; i += 1) {
      if (comp[i] >= 0) continue;
      const stack = [i];
      comp[i] = c;
      let size = 0;
      while (stack.length) {
        const v = stack.pop();
        size += 1;
        for (const w of neighboursIn[v]) {
          if (comp[w] < 0) { comp[w] = c; stack.push(w); }
        }
      }
      if (size > bestSize) { bestSize = size; best = c; }
      c += 1;
    }
    const remap = new Int32Array(n).fill(-1);
    const pos = [];
    const part = [];
    for (let i = 0; i < n; i += 1) {
      if (comp[i] !== best) continue;
      remap[i] = part.length;
      pos.push(positionsIn[i * 3], positionsIn[i * 3 + 1], positionsIn[i * 3 + 2]);
      part.push(partIn[i]);
    }
    const lines = [];
    const neighbours = Array.from({ length: part.length }, () => []);
    for (let i = 0; i < linesIn.length; i += 2) {
      const a = remap[linesIn[i]];
      const b = remap[linesIn[i + 1]];
      if (a < 0 || b < 0) continue;
      lines.push(a, b);
      neighbours[a].push(b);
      neighbours[b].push(a);
    }
    const count = part.length;
    const positions = new Float32Array(pos);
    const phase = new Float32Array(count);
    const size = new Float32Array(count);
    const region = new Float32Array(count);
    for (let i = 0; i < count; i += 1) {
      phase[i] = rand();
      const fine = part[i] !== 'cortex';
      size[i] = fine ? 0.72 + rand() * 0.3 : 0.85 + rand() * 0.75;
      region[i] = regionOf(positions[i * 3], positions[i * 3 + 1], positions[i * 3 + 2], part[i]);
    }
    const centers = REGIONS.map(() => [0, 0, 0, 0]);
    const members = REGIONS.map(() => []);
    for (let i = 0; i < count; i += 1) {
      const c = centers[region[i]];
      c[0] += positions[i * 3]; c[1] += positions[i * 3 + 1]; c[2] += positions[i * 3 + 2]; c[3] += 1;
      members[region[i]].push(i);
    }
    for (const c of centers) if (c[3]) { c[0] /= c[3]; c[1] /= c[3]; c[2] /= c[3]; }
    return {
      count, positions, phase, size, region, lines: new Uint16Array(lines), neighbours, members,
      centers: centers.map(([x, y, z]) => [x, y, z]),
    };
  }

  // ------------------------------------------------------------------------------------------------ her forms
  // Cerys Desktop's forms.js, the three the phone uses. A builder returns points (and a per-frame animation); buildForm assigns
  // them to the brain's nodes (region by region, so each region stays one contiguous part of the form), links threads
  // and works out where each region now sits. The constellation is node-indexed: each node keeps its own region.
  const TAU = Math.PI * 2;
  const FORMS = ['core', 'lattice', 'constellation'];
  const HOME_FORM = 'core';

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

  // Threads: nearest neighbours on a grid (fast for a few thousand nodes).
  function linkNearest(pos, count, { k = 3, cell = 0.15, maxLen = cell } = {}) {
    const lines = [];
    const neighbours = Array.from({ length: count }, () => []);
    const grid = new Map();
    const key = (x, y, z) => `${x},${y},${z}`;
    for (let i = 0; i < count; i += 1) {
      const g = key(Math.floor(pos[i * 3] / cell), Math.floor(pos[i * 3 + 1] / cell), Math.floor(pos[i * 3 + 2] / cell));
      if (!grid.has(g)) grid.set(g, []);
      grid.get(g).push(i);
    }
    const seen = new Set();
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
      for (let m = 0; m < Math.min(k, near.length); m += 1) link(i, near[m][1]);
    }
    return { lines: new Uint16Array(lines), neighbours };
  }

  const BUILDERS = {
    // A sphere of light with a denser heart, turning slowly.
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
          const Rs = 0.82 + (rand() - 0.5) * 0.02;
          x *= Rs; y *= Rs; z *= Rs;
        } else {
          const Rs = 0.62 * Math.cbrt(rand());
          const th = rand() * TAU;
          const ph = Math.acos(2 * rand() - 1);
          x = Rs * Math.sin(ph) * Math.cos(th);
          y = Rs * Math.cos(ph);
          z = Rs * Math.sin(ph) * Math.sin(th);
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

    // The cube: a lattice of nodes, turning and tilting.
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

    // One cluster per kind of activity, each swelling with what she is doing right now. Nodes keep their own region.
    constellation(n, rand, ctx) {
      const centers = [];
      for (let r = 0; r < NREG; r += 1) {
        const a = (r / NREG) * TAU + 0.3;
        centers.push([0.78 * Math.cos(a), 0.55 * Math.sin(a) + 0.02, 0.15 * Math.sin(a * 2)]);
      }
      const points = new Float32Array(n * 3);
      const meta = new Float32Array(n * 3);
      for (let i = 0; i < n; i += 1) {
        const off = [gauss(rand), gauss(rand), gauss(rand)];
        meta.set(off, i * 3);
        const c = centers[ctx.region[i] | 0];
        points.set([c[0] + off[0] * 0.09, c[1] + off[1] * 0.09, c[2] + off[2] * 0.09], i * 3);
      }
      return {
        points, nodeIndexed: true, k: 3, cell: 0.09, maxLen: 0.09, meta, view: { sway: 0.5 },
        animate(out, base, t, c2) {
          for (let i = 0; i < c2.count; i += 1) {
            const r = c2.region[i] | 0;
            const spread = 0.08 + Math.min(1.2, c2.act[r] || 0) * 0.16;
            const cc = centers[r];
            const [cx, cz] = rotY(cc[0], cc[2], t * 0.08);
            out[i * 3] = cx + c2.meta[i * 3] * spread;
            out[i * 3 + 1] = cc[1] + c2.meta[i * 3 + 1] * spread;
            out[i * 3 + 2] = cz + c2.meta[i * 3 + 2] * spread;
          }
        },
      };
    },
  };

  /** Node order for the region-coherent assignment: by region, then front to back. */
  function brainOrder(geo) {
    return Array.from({ length: geo.count }, (_, i) => i)
      .sort((a, b) => (geo.region[a] - geo.region[b]) || (geo.positions[a * 3] - geo.positions[b * 3]));
  }

  /** One form for the brain's nodes: node-indexed base positions, threads, neighbours, region centres, view, motion. */
  function buildForm(id, geo, order, seed = 1729) {
    const n = geo.count;
    const fid = BUILDERS[id] ? id : HOME_FORM;
    const rand = rng(seed + fid.length * 7919);
    const built = BUILDERS[fid](n, rand, { region: geo.region });
    const base = new Float32Array(n * 3);
    let meta = built.meta || null;
    if (built.nodeIndexed) {
      base.set(built.points);
    } else {
      const sorted = Array.from({ length: n }, (_, i) => i).sort((a, b) => built.keys[a] - built.keys[b]);
      const pointToNode = new Int32Array(n);
      for (let j = 0; j < n; j += 1) pointToNode[sorted[j]] = order[j];
      for (let p = 0; p < n; p += 1) {
        const node = pointToNode[p];
        base[node * 3] = built.points[p * 3];
        base[node * 3 + 1] = built.points[p * 3 + 1];
        base[node * 3 + 2] = built.points[p * 3 + 2];
      }
      if (meta) {
        const width = meta.length / n;
        const moved = new Float32Array(meta.length);
        for (let p = 0; p < n; p += 1) {
          for (let w = 0; w < width; w += 1) moved[pointToNode[p] * width + w] = meta[p * width + w];
        }
        meta = moved;
      }
    }
    const { lines, neighbours } = linkNearest(base, n, { k: built.k ?? 3, cell: built.cell ?? 0.15,
      maxLen: built.maxLen ?? built.cell ?? 0.15 });
    const centers = REGIONS.map(() => [0, 0, 0, 0]);
    for (let i = 0; i < n; i += 1) {
      const c = centers[geo.region[i]];
      c[0] += base[i * 3]; c[1] += base[i * 3 + 1]; c[2] += base[i * 3 + 2]; c[3] += 1;
    }
    return {
      id: fid, base, lines, neighbours, meta,
      centers: centers.map(([x, y, z, k]) => (k ? [x / k, y / k, z / k] : [0, 0, 0])),
      view: { sway: 1, ...(built.view || {}) },
      animate: built.animate || null,
    };
  }

  // Cerys Desktop's createShaper: the same nodes morph from one form to the next. Positions live here, per frame.
  const ease = (x) => (x < 0.5 ? 4 * x * x * x : 1 - ((-2 * x + 2) ** 3) / 2);
  const smooth = (a, b, x) => {
    const t = Math.max(0, Math.min(1, (x - a) / (b - a)));
    return t * t * (3 - 2 * t);
  };

  function createShaper(geo, { reducedMotion = false, start = HOME_FORM } = {}) {
    const n = geo.count;
    const order = brainOrder(geo);
    const cache = new Map();                       // forms are built once each (a few ms), then reused
    const formOf = (id) => {
      if (!cache.has(id)) cache.set(id, buildForm(id, geo, order));
      return cache.get(id);
    };
    let form = formOf(start);
    const cur = new Float32Array(form.base);
    const goal = new Float32Array(n * 3);
    const view = { sway: form.view.sway };
    let viewFrom = { ...view };
    let from = null;
    let prev = null;
    let m = 1;
    let version = 0;
    const duration = reducedMotion ? 0.35 : 1.5;
    form.centers.forEach((c, r) => { geo.centers[r] = c; });

    function shape(id) {
      const next = formOf(FORMS.includes(id) ? id : HOME_FORM);
      if (next === form) return form.id;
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
        if (m >= 1) { prev = null; from = null; version += 1; }
        return true;
      }
      if (animated) { cur.set(goal); return true; }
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

  // Which form she takes, from what she is doing: her voice → the core (it pulses with it); tools running → the
  // activity constellation; thinking (a turn under way, no tool yet) → the lattice; otherwise home, the core. A new
  // wish must hold for `settle` seconds (home: `homeAfter`, so a pause between two tools keeps her shape) and each
  // form shows for at least `minShow` seconds, so she never flickers between shapes.
  function wantedForm(activity) {
    const st = activity.state;
    if (st.voice === 'speaking' || st.her > 0.05) return 'core';
    const keys = [...activity.holds.keys()];
    if (keys.some((k) => k.startsWith('tool:'))) return 'constellation';
    if (keys.some((k) => k.startsWith('turn:')) || st.voice === 'thinking') return 'lattice';
    return 'core';
  }

  function createDirector({ settle = 0.6, homeAfter = 2.5, minShow = 3 } = {}) {
    let current = HOME_FORM;
    let shownAt = -Infinity;
    let wish = HOME_FORM;
    let wishAt = 0;
    return {
      get current() { return current; },
      /** The form to become now, or null to stay. `want` is wantedForm(activity); `t` is seconds. */
      step(want, t) {
        if (want !== wish) { wish = want; wishAt = t; }
        if (wish === current) return null;
        const hold = wish === HOME_FORM ? homeAfter : settle;
        if (t - wishAt < hold || t - shownAt < minShow) return null;
        current = wish;
        shownAt = t;
        return current;
      },
    };
  }

  // ------------------------------------------------------------------------------------------------ her activity
  // Cerys Desktop's createActivity(): what she is doing → how bright each region is. Same events, same rules.
  const MAX_RIPPLES = 8;
  const MAX_SPARKS = 260;
  const TRAIL = 3;
  const LATENCY_S = 0.05;          // her voice starts as the phone starts playing it
  const HOLD_MAX_S = 180;

  function toolRegion(name) {
    const n = String(name || '');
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

  function createActivity(geo, pal, now = () => performance.now() / 1000) {
    const act = new Float32Array(NREG);
    const target = new Float32Array(NREG);
    const holds = new Map();
    const ripples = [];
    const clips = [];
    const turns = new Map();
    const state = {
      engine: 'unknown', brain: 'ok', you: 0, youTarget: 0, her: 0, voice: 'off', lastSyllable: 0,
      sparkBoost: new Float32Array(NREG), wake: 0, poke: 0,
    };
    const tint = (r) => pal.tints[r];
    function ripple(region, color = tint(region), strength = 0.7, center = null) {
      ripples.push({ center: center || geo.centers[region], t0: now(), color, strength });
      while (ripples.length > MAX_RIPPLES) ripples.shift();
    }
    function pulse(region, amount, color = null, wave = false) {
      target[region] = Math.min(1.4, target[region] + amount);
      state.sparkBoost[region] += amount * 14;
      if (wave) ripple(region, color || tint(region), Math.min(1, 0.35 + amount));
    }
    function hold(key, region, level) { holds.set(key, { region, level, at: now() }); }
    function release(prefix) {
      for (const key of [...holds.keys()]) if (key === prefix || key.startsWith(`${prefix}:`)) holds.delete(key);
    }
    function flash(color, strength = 0.8) {
      ripples.push({ center: [0, 0.05, 0], t0: now(), color, strength });
      while (ripples.length > MAX_RIPPLES) ripples.shift();
    }

    function onActivity(ev) {
      const src = ev.src || 'app';
      switch (ev.kind) {
        case 'status': {
          const was = state.engine;
          if (ev.busy === false) {
            for (const s of ['app', 'cerys-desktop-voice', 'door', 'desk']) {
              turns.set(s, 0);
              release(`turn:${s}`);
              release(`tool:${s}`);
            }
          }
          state.brain = ev.brain === 'away' ? 'away' : 'ok';
          if (ev.engine && ev.engine !== 'unknown') state.engine = ev.engine;
          if (state.brain === 'away') state.engine = 'off';
          if (state.engine === 'awake') {
            release('engine');
            if (was === 'waking' || was === 'asleep') {
              state.wake = 1;
              ripple(R.brainstem, tint(R.brainstem), 1);
            }
          }
          break;
        }
        case 'engine':
          if (ev.state === 'waking') {
            state.engine = 'waking';
            hold('engine:stem', R.brainstem, 0.85);
            hold('engine:cbl', R.cerebellum, 0.7);
            ripple(R.brainstem, pal.amber, 0.9);
          } else if (ev.state) {
            onActivity({ kind: 'status', engine: ev.state });
          }
          break;
        case 'turn':
          if (ev.phase === 'start') {
            turns.set(src, (turns.get(src) || 0) + 1);
            hold(`turn:${src}`, R.frontal, 0.26);
            pulse(R.frontal, 0.35, null, true);
          } else if (ev.phase === 'end') {
            const left = Math.max(0, (turns.get(src) || 0) - 1);
            turns.set(src, left);
            if (!left) { release(`turn:${src}`); release(`tool:${src}`); }
          }
          break;
        case 'think':
          pulse(R.frontal, 0.45, null, true);
          break;
        case 'tokens': {
          const n = Number(ev.n) || 1;
          pulse(R.frontal, Math.min(0.32, 0.05 + n * 0.006));
          pulse(R.broca, Math.min(0.12, n * 0.003));
          break;
        }
        case 'tool': {
          const region = toolRegion(ev.name);
          if (ev.phase === 'start') {
            hold(`tool:${src}:${ev.name || 'tool'}`, region, 0.62);
            pulse(region, 0.5, null, true);
          } else {
            release(`tool:${src}:${ev.name || 'tool'}`);
            if (ev.ok === false) flash(pal.rose, 0.6);
            else pulse(region, 0.25);
          }
          break;
        }
        case 'pending':
          pulse(R.motor, 0.9, pal.amber, true);
          break;
        case 'error':
          flash(pal.rose, 0.9);
          break;
        case 'hear':
          pulse(R.temporal, 0.55, null, true);
          break;
        case 'stt':
          if (ev.phase === 'start') hold(`stt:${src}`, R.temporal, 0.5);
          else { release(`stt:${src}`); pulse(R.frontal, 0.25); }
          break;
        case 'speak':
          pulse(R.broca, 0.55, null, true);
          break;
        default:
          break;
      }
    }

    function onVoice(ev) {
      switch (ev.event) {
        case 'level':
          state.youTarget = Math.max(0, Math.min(1, Number(ev.v) || 0));
          if (state.youTarget > 0.25) state.sparkBoost[R.temporal] += state.youTarget * 4;
          break;
        case 'clip':
          if (Array.isArray(ev.env) && ev.env.length) {
            const step = (Number(ev.step_ms) || 40) / 1000;
            let start;
            if (Number.isFinite(ev.elapsed_s)) {
              // The phone: this clip is playing right now, this far in (the one before it has ended).
              clips.length = 0;
              start = now() - Math.max(0, ev.elapsed_s) + LATENCY_S;
            } else {
              const last = clips.length ? clips[clips.length - 1] : null;
              start = Math.max(now() + LATENCY_S, last ? last.start + last.env.length * last.step : 0);
            }
            clips.push({ start, env: ev.env, step });
            if (clips.length > 24) clips.shift();
          }
          break;
        case 'hush':                       // she was interrupted: her voice stops now
          clips.length = 0;
          break;
        case 'state':
          state.voice = ev.state || 'off';
          if (state.voice === 'thinking') hold('voice:think', R.frontal, 0.4);
          else release('voice');
          if (state.voice === 'transcribing') pulse(R.temporal, 0.4, null, true);
          if (state.voice === 'off' || state.voice === 'muted') { state.youTarget = 0; clips.length = 0; }
          break;
        case 'earcon':
          flash(ev.kind === 'off' ? pal.node : pal.tints[R.temporal], ev.kind === 'heard' ? 0.35 : 0.5);
          break;
        case 'touch':                      // a tap on her: a soft wave from the middle
          flash(pal.tints[R.frontal], 0.45);
          state.poke = 1;
          break;
        case 'pending':
          pulse(R.motor, 0.9, pal.amber, true);
          break;
        case 'error':
          flash(pal.rose, 0.7);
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
      state.you += (state.youTarget - state.you) * (1 - Math.exp(-dt * 18));
      if (state.voice === 'listening' || state.voice === 'hearing') {
        floor[R.temporal] = Math.max(floor[R.temporal], 0.1 + state.you * 0.95);
      }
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
      state.poke *= Math.exp(-dt * 3.5);
      while (ripples.length && t - ripples[0].t0 > 2.6) ripples.shift();
    }

    // Lively: something is happening, so draw every frame (otherwise every other one, to spare the battery).
    const lively = () => ripples.length > 0 || clips.length > 0 || state.you > 0.02 || state.her > 0.02
      || [...holds.keys()].some((k) => k.startsWith('turn:') || k.startsWith('tool:') || k.startsWith('engine'))
      || act.some((v) => v > 0.05) || ['listening', 'hearing', 'thinking', 'speaking'].includes(state.voice);

    return {
      act, ripples, state, onActivity, onVoice, step, holds, turns, lively,
      busy: () => [...holds.keys()].some((k) => k.startsWith('turn:')) || ['thinking', 'speaking'].includes(state.voice),
    };
  }

  // ------------------------------------------------------------------------------------------------ sparks
  // Sparks run along the threads of her current form (topo(): its neighbours and where the nodes are now).
  function createSparks(geo, topo, rand = Math.random) {
    const sparks = [];
    function spawn(region) {
      const members = region == null ? null : geo.members[region];
      const a = members && members.length ? members[Math.floor(rand() * members.length)] : Math.floor(rand() * geo.count);
      const nb = topo().neighbours[a];
      if (!nb.length) return;
      const b = nb[Math.floor(rand() * nb.length)];
      sparks.push({ a, b, t: 0, speed: 0.55 + rand() * 0.9, hops: 2 + Math.floor(rand() * 6),
        region: region == null ? geo.region[a] : region, life: 1 });
      if (sparks.length > MAX_SPARKS) sparks.shift();
    }
    function step(dt, activity, calm) {
      let budget = (calm ? 0.7 : 1.6) * dt;
      while (budget > 0) { if (rand() < budget) spawn(null); budget -= 1; }
      for (let r = 0; r < NREG; r += 1) {
        let rate = (activity.act[r] * 26 + activity.state.sparkBoost[r]) * dt;
        while (rate > 0) { if (rand() < rate) spawn(r); rate -= 1; }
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
          if (s.hops <= 0) { sparks.splice(i, 1); continue; }
          const nb = (neighbours[s.b] || []).filter((n) => n !== s.a);
          if (!nb.length) { sparks.splice(i, 1); continue; }
          s.a = s.b;
          s.b = nb[Math.floor(rand() * nb.length)];
          s.t -= 1;
          s.hops -= 1;
        }
      }
    }
    return { sparks, step };
  }

  // ------------------------------------------------------------------------------------------------ theme
  // The theme's colours come from CSS (styles.css, --brain-*). Hex or rgb(); anything unreadable keeps Cerys Desktop's.
  function parseColor(text) {
    const s = String(text || '').trim();
    let m = s.match(/^#([0-9a-f]{3}|[0-9a-f]{6})$/i);
    if (m) {
      let h = m[1];
      if (h.length === 3) h = h.split('').map((c) => c + c).join('');
      return [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16) / 255);
    }
    m = s.match(/^rgba?\(\s*([\d.]+)[,\s]+([\d.]+)[,\s]+([\d.]+)/i);
    if (m) return [+m[1] / 255, +m[2] / 255, +m[3] / 255];
    return null;
  }
  function readPalette(el) {
    const css = getComputedStyle(el || document.documentElement);
    const get = (name) => parseColor(css.getPropertyValue(name));
    const ink = css.getPropertyValue('--brain-mode').trim() === 'ink';
    const tints = REGIONS.map((r) => get(`--brain-${r.key}`) || r.tint.slice());
    return {
      ink,
      node: get('--brain-node') || [0.80, 0.78, 1.0],
      tints,
      rose: get('--brain-alert') || [1.0, 0.42, 0.55],
      amber: get('--brain-engine') || [1.0, 0.78, 0.40],
      gain: parseFloat(css.getPropertyValue('--brain-gain')) || 1,
    };
  }

  // ------------------------------------------------------------------------------------------------ drawing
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
    return new Float32Array([cy, sp * sy, -cp * sy, 0, cp, sp, sy, -sp * cy, cp * cy]);
  }
  function drift(out, pos, geo, i, t, amount) {
    const ph = geo.phase[i];
    out[0] = pos[i * 3] + amount * Math.sin(t * 0.50 + ph * 6.2832);
    out[1] = pos[i * 3 + 1] + amount * Math.sin(t * 0.41 + ph * 9.11);
    out[2] = pos[i * 3 + 2] + amount * Math.sin(t * 0.33 + ph * 4.73);
    return out;
  }

  const FOV = (36 * Math.PI) / 180;
  const LIFT = 0.1;
  // Camera distance that fits the brain with a margin; on a phone held upright the width decides.
  function fit(aspect) {
    const tanHalf = Math.tan(FOV / 2);
    return Math.max(1.3 / tanHalf, 1.28 / (tanHalf * aspect));
  }

  const PLEXUS_VS = `
attribute vec3 aPos; attribute float aPhase; attribute float aRegion; attribute float aSize;
uniform mat4 uProj; uniform mat3 uRot; uniform float uTime; uniform float uScale; uniform float uDrift;
uniform float uDist; uniform float uLift; uniform float uBase; uniform float uPx; uniform mediump float uMode;
uniform float uAct[${NREG}]; uniform vec3 uTint[${NREG}]; uniform vec3 uNode;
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
  vec3 col = mix(uNode, tint, clamp(act * 1.3, 0.0, 0.9));
  col = mix(col, ripc / max(rip, 0.001), clamp(rip * 1.4, 0.0, 0.8));
  vCol = col;
  vA = uBase * near * tw + act * 1.05 + rip * 1.2;
  gl_PointSize = aSize * uPx * (uMode > 1.5 ? 2.5 : 9.0) * (0.55 + near * 0.7) * (1.0 + act * 0.55 + rip * 0.7);
}`;

  // Premultiplied output on a transparent canvas, so the theme's background shows through. Glow (dark themes): added
  // light, like Cerys Desktop's. Ink (light themes): laid over the page like ink, never brighter than the colour itself.
  const PLEXUS_FS = `
precision mediump float;
varying vec3 vCol; varying float vA; uniform float uMode; uniform float uFade; uniform float uInk; uniform float uGain;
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
  a *= uGain;
  float k = uInk > 0.5 ? min(a, 1.0) : a;
  gl_FragColor = vec4(vCol * k, min(a, 1.0));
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
varying vec3 vCol; varying float vA; uniform float uInk; uniform float uGain;
void main() {
  vec2 c = gl_PointCoord * 2.0 - 1.0;
  float d = dot(c, c);
  if (d > 1.0) discard;
  float a = vA * exp(-d * 3.5) * uGain;
  float k = uInk > 0.5 ? min(a, 1.0) : a;
  gl_FragColor = vec4(vCol * k, min(a, 1.0));
}`;

  function compile(gl, vs, fs) {
    const make = (type, src) => {
      const sh = gl.createShader(type);
      gl.shaderSource(sh, src);
      gl.compileShader(sh);
      if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(sh) || 'shader');
      return sh;
    };
    const prog = gl.createProgram();
    gl.attachShader(prog, make(gl.VERTEX_SHADER, vs));
    gl.attachShader(prog, make(gl.FRAGMENT_SHADER, fs));
    gl.linkProgram(prog);
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(prog) || 'link');
    return prog;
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
    const posBuf = gl.createBuffer();                // where each node is now: changes as she turns and morphs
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
    const U = loc(plexus, ['uProj', 'uRot', 'uTime', 'uScale', 'uDrift', 'uDist', 'uLift', 'uBase', 'uPx', 'uMode',
      'uAct', 'uTint', 'uNode', 'uRip', 'uRipC', 'uFade', 'uInk', 'uGain']);
    const A = {
      pos: gl.getAttribLocation(plexus, 'aPos'), phase: gl.getAttribLocation(plexus, 'aPhase'),
      region: gl.getAttribLocation(plexus, 'aRegion'), size: gl.getAttribLocation(plexus, 'aSize'),
    };
    const SU = loc(sparkProg, ['uProj', 'uRot', 'uScale', 'uDist', 'uLift', 'uPx', 'uInk', 'uGain']);
    const SA = {
      pos: gl.getAttribLocation(sparkProg, 'aPos'), col: gl.getAttribLocation(sparkProg, 'aCol'),
      bright: gl.getAttribLocation(sparkProg, 'aBright'),
    };
    const tints = new Float32Array(NREG * 3);
    const rip = new Float32Array(MAX_RIPPLES * 4);
    const ripC = new Float32Array(MAX_RIPPLES * 4);
    const tmpA = [0, 0, 0];
    const tmpB = [0, 0, 0];

    function frame(u, activity, sparks, width, height, pal, moved) {
      if (linesVersion !== shaper.version) uploadLines();
      if (moved) {
        gl.bindBuffer(gl.ARRAY_BUFFER, posBuf);
        gl.bufferSubData(gl.ARRAY_BUFFER, 0, shaper.cur);
      }
      gl.viewport(0, 0, width, height);
      gl.clearColor(0, 0, 0, 0);
      gl.clear(gl.COLOR_BUFFER_BIT);
      gl.enable(gl.BLEND);
      if (pal.ink) gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
      else gl.blendFunc(gl.ONE, gl.ONE);
      const proj = perspective(FOV, u.aspect, 0.1, 20);
      const dist = fit(u.aspect);
      pal.tints.forEach((t, i) => tints.set(t, i * 3));
      rip.fill(0);
      ripC.fill(0);
      activity.ripples.slice(-MAX_RIPPLES).forEach((r, i) => {
        rip.set([r.center[0], r.center[1], r.center[2], r.t0 - u.origin], i * 4);
        ripC.set([r.color[0], r.color[1], r.color[2], r.strength], i * 4);
      });
      const ink = pal.ink ? 1 : 0;

      gl.useProgram(plexus);
      gl.uniformMatrix4fv(U.uProj, false, proj);
      gl.uniformMatrix3fv(U.uRot, false, u.rot);
      gl.uniform1f(U.uTime, u.time);
      gl.uniform1f(U.uScale, u.scale);
      gl.uniform1f(U.uDrift, u.drift);
      gl.uniform1f(U.uDist, dist);
      gl.uniform1f(U.uLift, LIFT);
      gl.uniform1f(U.uBase, u.base);
      gl.uniform1f(U.uPx, u.px);
      gl.uniform1fv(U.uAct, activity.act);
      gl.uniform3fv(U.uTint, tints);
      gl.uniform3fv(U.uNode, pal.node);
      gl.uniform4fv(U.uRip, rip);
      gl.uniform4fv(U.uRipC, ripC);
      gl.uniform1f(U.uInk, ink);
      gl.uniform1f(U.uGain, pal.gain);
      gl.bindBuffer(gl.ARRAY_BUFFER, posBuf);
      gl.enableVertexAttribArray(A.pos);
      gl.vertexAttribPointer(A.pos, 3, gl.FLOAT, false, 12, 0);
      gl.bindBuffer(gl.ARRAY_BUFFER, nodeBuf);
      gl.enableVertexAttribArray(A.phase);
      gl.vertexAttribPointer(A.phase, 1, gl.FLOAT, false, 12, 0);
      gl.enableVertexAttribArray(A.region);
      gl.vertexAttribPointer(A.region, 1, gl.FLOAT, false, 12, 4);
      gl.enableVertexAttribArray(A.size);
      gl.vertexAttribPointer(A.size, 1, gl.FLOAT, false, 12, 8);
      gl.uniform1f(U.uMode, 0);
      if (oldCount && shaper.fadeOld > 0.01) {
        gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, oldBuf);
        gl.uniform1f(U.uFade, shaper.fadeOld);
        gl.drawElements(gl.LINES, oldCount, gl.UNSIGNED_SHORT, 0);
      }
      if (lineCount && shaper.fadeNew > 0.01) {
        gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, lineBuf);
        gl.uniform1f(U.uFade, shaper.fadeNew);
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

      let k = 0;
      for (const s of sparks) {
        drift(tmpA, shaper.cur, geo, s.a, u.time, u.drift);
        drift(tmpB, shaper.cur, geo, s.b, u.time, u.drift);
        const tint = pal.tints[s.region];
        for (let j = 0; j < TRAIL; j += 1) {
          const tt = Math.max(0, s.t - j * 0.12);
          const o = k * 7;
          sparkData[o] = tmpA[0] + (tmpB[0] - tmpA[0]) * tt;
          sparkData[o + 1] = tmpA[1] + (tmpB[1] - tmpA[1]) * tt;
          sparkData[o + 2] = tmpA[2] + (tmpB[2] - tmpA[2]) * tt;
          sparkData[o + 3] = pal.node[0] * 0.55 + tint[0] * 0.45;
          sparkData[o + 4] = pal.node[1] * 0.55 + tint[1] * 0.45;
          sparkData[o + 5] = pal.node[2] * 0.55 + tint[2] * 0.45;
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
        gl.uniform1f(SU.uLift, LIFT);
        gl.uniform1f(SU.uPx, u.px);
        gl.uniform1f(SU.uInk, ink);
        gl.uniform1f(SU.uGain, pal.gain);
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
        try {
          [nodeBuf, posBuf, lineBuf, oldBuf, sparkBuf].forEach((b) => gl.deleteBuffer(b));
          gl.deleteProgram(plexus);
          gl.deleteProgram(sparkProg);
        } catch {}
      },
    };
  }

  // Without WebGL: the same forms in 2D, drawn less often and with fewer threads.
  function canvasRenderer(canvas, geo, shaper) {
    const ctx = canvas.getContext('2d');
    const sx = new Float32Array(geo.count);
    const sy = new Float32Array(geo.count);
    const sb = new Float32Array(geo.count);
    const tmp = [0, 0, 0];
    const rgb = (c, a) => `rgba(${Math.round(c[0] * 255)},${Math.round(c[1] * 255)},${Math.round(c[2] * 255)},${a.toFixed(3)})`;
    function frame(u, activity, sparks, width, height, pal) {
      if (!ctx) return;
      ctx.clearRect(0, 0, width, height);
      ctx.globalCompositeOperation = pal.ink ? 'source-over' : 'lighter';
      const dist = fit(u.aspect);
      const f = (height / 2) / Math.tan(FOV / 2);
      const m = u.rot;
      for (let i = 0; i < geo.count; i += 1) {
        drift(tmp, shaper.cur, geo, i, u.time, u.drift);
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
      ctx.strokeStyle = rgb(pal.node, 0.09 * pal.gain * shaper.fadeNew);
      ctx.beginPath();
      const lines = shaper.lines;
      for (let i = 0; i < lines.length; i += 4) {
        ctx.moveTo(sx[lines[i]], sy[lines[i]]);
        ctx.lineTo(sx[lines[i + 1]], sy[lines[i + 1]]);
      }
      ctx.stroke();
      for (let i = 0; i < geo.count; i += 1) {
        const tint = pal.tints[geo.region[i]];
        const mix = Math.min(0.9, activity.act[geo.region[i]] * 1.3);
        const c = [0, 1, 2].map((k) => pal.node[k] + (tint[k] - pal.node[k]) * mix);
        ctx.fillStyle = rgb(c, Math.min(1, sb[i] * 0.8 * pal.gain));
        const s = geo.size[i] * u.px * 1.6;
        ctx.fillRect(sx[i] - s / 2, sy[i] - s / 2, s, s);
      }
      ctx.fillStyle = rgb(pal.node, 0.85);
      for (const sp of sparks) {
        const x = sx[sp.a] + (sx[sp.b] - sx[sp.a]) * sp.t;
        const y = sy[sp.a] + (sy[sp.b] - sy[sp.a]) * sp.t;
        ctx.fillRect(x - 1.5 * u.px, y - 1.5 * u.px, 3 * u.px, 3 * u.px);
      }
    }
    return { frame, destroy() {} };
  }

  // ------------------------------------------------------------------------------------------------ the brain
  function create(canvas, { reducedMotion = false } = {}) {
    const geo = buildBrain();
    let pal = readPalette();
    const shaper = createShaper(geo, { reducedMotion });       // she starts as the core: no morph at first sight
    const director = createDirector();
    const activity = createActivity(geo, { get tints() { return pal.tints; }, get rose() { return pal.rose; },
      get amber() { return pal.amber; }, get node() { return pal.node; } });
    const sparkSys = createSparks(geo, () => shaper.topology());
    const glOpts = { alpha: true, premultipliedAlpha: true, antialias: true, depth: false, stencil: false,
      powerPreference: 'default' };
    let gl = null;
    let draw = null;
    function makeRenderer() {
      try { gl = canvas.getContext('webgl', glOpts); } catch { gl = null; }
      if (gl) {
        try { draw = webglRenderer(gl, geo, shaper); return; } catch { gl = null; }
      }
      draw = canvasRenderer(canvas, geo, shaper);
    }
    makeRenderer();
    let lost = false;
    canvas.addEventListener('webglcontextlost', (e) => { e.preventDefault(); lost = true; });
    canvas.addEventListener('webglcontextrestored', () => { lost = false; makeRenderer(); });

    let raf = 0;
    let running = false;
    let last = performance.now() / 1000;
    let width = 0;
    let height = 0;
    let dpr = 1;
    let odd = false;
    let shapeDt = 0;                               // time since the forms last stepped (skipped frames add up)
    const t0 = last;

    function resize() {
      dpr = Math.min(window.devicePixelRatio || 1, 2);
      const rect = canvas.getBoundingClientRect();
      width = Math.max(1, Math.round(rect.width * dpr));
      height = Math.max(1, Math.round(rect.height * dpr));
      if (canvas.width !== width || canvas.height !== height) { canvas.width = width; canvas.height = height; }
    }

    function frame() {
      if (!running) return;
      raf = requestAnimationFrame(frame);
      const now = performance.now() / 1000;
      const dt = Math.min(0.05, Math.max(0, now - last));
      last = now;
      activity.step(dt);
      sparkSys.step(dt, activity, reducedMotion);
      const t = now - t0;
      const next = director.step(wantedForm(activity), t);
      if (next) shaper.shape(next);
      shapeDt += dt;
      // Quiet: every other frame is enough for a slow breath, and it spares the battery (never during a morph).
      odd = !odd;
      if (odd && !activity.lively() && !shaper.morphing) return;
      if (lost) return;
      if (!width) resize();
      const st = activity.state;
      const moved = shaper.step(shapeDt, t, { act: activity.act, region: geo.region });
      shapeDt = 0;
      const asleep = st.engine === 'asleep';
      const breath = Math.sin((2 * Math.PI * t) / (asleep ? 7.5 : 6.0));
      const sway = (reducedMotion ? 0.1 : 0.34) * shaper.view.sway;
      const yaw = sway * Math.sin(t * 0.085) + (reducedMotion ? 0 : 0.07 * shaper.view.sway * Math.sin(t * 0.23));
      const pitch = (reducedMotion ? 0.02 : 0.06) * shaper.view.sway * Math.sin(t * 0.061);
      const voicePulse = Math.max(st.her * 0.9, st.you * 0.6);
      const base = { awake: 0.78, waking: 0.78, asleep: 0.6, off: 0.42, unknown: 0.7 }[st.engine] ?? 0.7;
      const busyLift = activity.busy() ? 1.08 : 1;
      // Point size follows the brain's width on screen (Cerys Desktop's is ~745 CSS px wide at size 1; a phone's smaller brain
      // keeps its points a little larger than that ratio, or the glow would thin out).
      const aspect = width / height;
      const brainCss = ((height / dpr) * 1.04 * 2) / (2 * Math.tan(FOV / 2) * fit(aspect));
      draw.frame({
        time: t,
        scale: 1 + 0.013 * breath + 0.022 * voicePulse + 0.03 * st.wake + 0.02 * st.poke,
        base: base * busyLift * (0.84 + 0.16 * (0.5 + 0.5 * breath)) * (1 + 0.25 * voicePulse),
        drift: reducedMotion ? 0.004 : 0.011,
        rot: rotation(yaw, pitch),
        aspect,
        px: dpr * Math.max(0.7, Math.min(1.5, brainCss / 430)),
        origin: t0,
      }, activity, sparkSys.sparks, width, height, pal, moved);
    }

    const onResize = () => { width = 0; };
    window.addEventListener('resize', onResize);
    let observer = null;
    if (typeof ResizeObserver !== 'undefined') { observer = new ResizeObserver(onResize); observer.observe(canvas); }

    return {
      webgl: () => !!gl,
      activity: (ev) => activity.onActivity(ev),
      voice: (ev) => activity.onVoice(ev),
      state: () => activity.state,
      /** The form she has now: core, lattice or constellation. */
      form: () => shaper.id,
      /** Read the theme's colours again (after the page's theme changes). */
      theme() { pal = readPalette(); },
      /** Draw only while she's on screen. */
      run(on) {
        if (on && !running) {
          running = true;
          last = performance.now() / 1000;
          width = 0;
          raf = requestAnimationFrame(frame);
        } else if (!on && running) {
          running = false;
          cancelAnimationFrame(raf);
        }
      },
      destroy() {
        running = false;
        cancelAnimationFrame(raf);
        window.removeEventListener('resize', onResize);
        if (observer) observer.disconnect();
        if (draw) draw.destroy();
      },
    };
  }

  window.CerysBrain = { create, buildBrain, REGIONS, toolRegion, FORMS, HOME_FORM, buildForm, brainOrder, createShaper,
    createDirector, wantedForm, createActivity };
})();
