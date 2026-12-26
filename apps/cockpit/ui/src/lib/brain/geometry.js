// Cerys's brain as a plexus: nodes joined by short straight threads, shaped like a human brain seen from the side
// (front to the left, as in the owner's reference), densest through the middle and finer at the edges.
// Deterministic (seeded), so she looks the same every time the Brain opens.
//
// Space: x runs front (-) to back (+), y up, z across the hemispheres. Roughly x -1..1, y -1..0.75, z -0.7..0.7.

// Regions light up with what she is doing (lib/brain/plexus.js maps her activity to these).
export const REGIONS = [
  { id: "frontal", label: "Thinking", tint: [0.86, 0.80, 1.0] },
  { id: "motor", label: "Hands (commands, jobs)", tint: [0.50, 0.86, 1.0] },
  { id: "parietal", label: "Files and folders", tint: [0.62, 0.74, 1.0] },
  { id: "occipital", label: "Web and images", tint: [0.42, 0.98, 0.90] },
  { id: "temporal", label: "Hearing you", tint: [0.52, 1.0, 0.74] },
  { id: "broca", label: "Speaking", tint: [1.0, 0.58, 0.92] },
  { id: "hippocampus", label: "Memory and notes", tint: [1.0, 0.72, 0.84] },
  { id: "cerebellum", label: "Her engine", tint: [1.0, 0.80, 0.52] },
  { id: "brainstem", label: "Her engine", tint: [1.0, 0.76, 0.46] },
];
export const R = Object.fromEntries(REGIONS.map((region, index) => [region.id, index]));

export function rng(seed) {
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

export function cerebrum(x, y, z) {
  return (inEll(x, y, z, BODY) && y > -0.27)
    || (inEll(x, y, z, FRONT) && y > -0.22)          // the frontal lobe's underside, above the temporal pole
    || (inEll(x, y, z, BACK) && y > -0.20)
    || (inEll(x, y, z, TEMPORAL) && x < 0.38);
}

export function cerebellum(x, y, z) {
  return inEll(x, y, z, CEREBELLUM) && !cerebrum(x, y, z);
}

export function brainstem(x, y, z) {
  const t = Math.max(0, Math.min(1, (STEM_A[1] - y) / (STEM_A[1] - STEM_B[1])));
  const r = STEM_R * (1 - 0.38 * t);                  // it narrows as it goes down
  return Math.abs(z) < r * 1.1 && segDist2(x, y, STEM_A[0], STEM_A[1], STEM_B[0], STEM_B[1]) < r * r
    && !cerebrum(x, y, z) && !cerebellum(x, y, z);
}

// The lateral fissure between the temporal lobe and the rest: a thin gap on the outer surface.
function inFissure(x, y, z) {
  return Math.abs(z) > 0.28 && segDist2(x, y, -0.60, -0.17, 0.30, 0.00) < 0.032 * 0.032;
}

export function regionOf(x, y, z, part) {
  if (part === "stem") return R.brainstem;
  if (part === "cbl") return R.cerebellum;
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

export function buildBrain({ seed = 1729, cortex = 1900, cbl = 280, stem = 72 } = {}) {
  const rand = rng(seed);
  const pos = [];
  const part = [];
  const box = { x: [-1.04, 1.04], y: [-1.0, 0.74], z: [-0.70, 0.70] };
  const sample = () => [
    box.x[0] + rand() * (box.x[1] - box.x[0]),
    box.y[0] + rand() * (box.y[1] - box.y[0]),
    box.z[0] + rand() * (box.z[1] - box.z[0]),
  ];

  // Cortex: two thirds through the volume (the middle comes out densest once it's seen from the side), one third on
  // the surface, which draws the outline.
  let made = 0;
  for (let tries = 0; made < cortex && tries < 400000; tries += 1) {
    const [x, y, z] = sample();
    if (!cerebrum(x, y, z)) continue;
    if (inFissure(x, y, z) && rand() < 0.88) continue;
    const surface = made % 3 === 0;
    if (surface && !nearSurface(cerebrum, x, y, z, 0.02, 0.02, 0.07)) continue;
    pos.push(x, y, z);
    part.push("cortex");
    made += 1;
  }
  for (let tries = 0, n = 0; n < cbl && tries < 200000; tries += 1) {
    const [x, y, z] = sample();
    if (!cerebellum(x, y, z)) continue;
    pos.push(x, y, z);
    part.push("cbl");
    n += 1;
  }
  for (let tries = 0, n = 0; n < stem && tries < 400000; tries += 1) {
    const [x, y, z] = sample();
    if (!brainstem(x, y, z)) continue;
    pos.push(x, y, z);
    part.push("stem");
    n += 1;
  }

  const count = part.length;
  const positions = new Float32Array(pos);

  // Threads: each node to its nearest neighbours (a spatial grid keeps this fast), plus a few longer ones.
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
    const fine = part[i] !== "cortex";
    const k = fine ? 5 : 4;
    for (let n = 0; n < Math.min(k, near.length); n += 1) link(i, near[n][1]);
    if (!fine && rand() < 0.10 && near.length > 6) link(i, near[near.length - 1][1]);
  }
  return finish(positions, part, lines, neighbours, rand);
}

// Keep the one connected brain (drop any stray fragment), then the per-node data and the regions.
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
        if (comp[w] < 0) {
          comp[w] = c;
          stack.push(w);
        }
      }
    }
    if (size > bestSize) {
      bestSize = size;
      best = c;
    }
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
    const fine = part[i] !== "cortex";
    size[i] = fine ? 0.72 + rand() * 0.3 : 0.85 + rand() * 0.75;
    region[i] = regionOf(positions[i * 3], positions[i * 3 + 1], positions[i * 3 + 2], part[i]);
  }

  const centers = REGIONS.map(() => [0, 0, 0, 0]);
  const members = REGIONS.map(() => []);
  for (let i = 0; i < count; i += 1) {
    const c = centers[region[i]];
    c[0] += positions[i * 3];
    c[1] += positions[i * 3 + 1];
    c[2] += positions[i * 3 + 2];
    c[3] += 1;
    members[region[i]].push(i);
  }
  for (const c of centers) {
    if (c[3]) {
      c[0] /= c[3];
      c[1] /= c[3];
      c[2] /= c[3];
    }
  }
  return {
    count, positions, phase, size, region, lines: new Uint16Array(lines), neighbours, members,
    centers: centers.map(([x, y, z]) => [x, y, z]),
  };
}
