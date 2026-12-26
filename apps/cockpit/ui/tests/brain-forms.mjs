// Brain shapes, checked without a browser: every form builds for her real node count, every thread joins two real
// nodes, every animation stays finite, a morph lands exactly on the form, and "brain" always brings her home.
// Run: node apps/cockpit/ui/tests/brain-forms.mjs   (scripts/check-cockpit-ui.sh runs it)
import { buildBrain } from "../src/lib/brain/geometry.js";
import { FORMS, FORM_IDS, brainOrder, buildForm, cleanWord, linkNearest } from "../src/lib/brain/forms.js";
import { createShaper } from "../src/lib/brain/plexus.js";

let failures = 0;
let checks = 0;
function ok(cond, msg) {
  checks += 1;
  if (!cond) {
    failures += 1;
    console.error(`FAIL: ${msg}`);
  }
}
const finite = (arr) => arr.every((v) => Number.isFinite(v));

const geo = buildBrain();
geo.home = { centers: geo.centers.map((c) => [...c]) };
const order = brainOrder(geo);
const n = geo.count;
ok(order.length === n && new Set(order).size === n, "brain order is a permutation of the nodes");

const strokes = [[[10, 10], [200, 40], [260, 180]], [[40, 200], [120, 120]]];
const ctx = { her: 0.6, you: 0.3, act: new Float32Array(9).fill(0.4), region: geo.region, busy: true };
for (const { id } of FORMS) {
  if (id === "word") continue;                       // needs a 2D canvas (checked in the browser smoke)
  let form;
  try {
    form = buildForm(id, geo, order, { strokes, word: "HI" });
  } catch (error) {
    ok(false, `${id} builds (${error.message})`);
    continue;
  }
  ok(form.id === id, `${id} keeps its id`);
  ok(form.base.length === n * 3 && finite(Array.from(form.base)), `${id}: one finite position per node`);
  ok(form.lines.length % 2 === 0 && form.lines.every((i) => i < n), `${id}: threads join real nodes`);
  ok(id === "starfield" || form.lines.length > 0, `${id}: has threads`);
  ok(form.centers.length === 9 && form.centers.every((c) => c.every(Number.isFinite)), `${id}: region centres`);
  if (form.animate) {
    const out = new Float32Array(n * 3);
    for (const t of [0, 1.7, 33.3]) {
      form.animate(out, form.base, t, { ...ctx, count: n, meta: form.meta });
      ok(finite(Array.from(out)), `${id}: animation finite at t=${t}`);
    }
  }
  // the extent stays on screen (environments reach past the camera on purpose)
  let max = 0;
  for (let i = 0; i < n * 3; i += 1) max = Math.max(max, Math.abs(form.base[i]));
  ok(max < (["starfield", "wormhole", "ocean", "terrain"].includes(id) ? 10 : 2.2), `${id}: sensible size (${max.toFixed(2)})`);
}

ok(FORM_IDS.has("brain") && FORMS.length === 18, "eighteen forms, brain among them");
ok(buildForm("nope", geo, order).id === "brain", "an unknown form is her brain");
let threw = false;
try { buildForm("sketch", geo, order, { strokes: [] }); } catch { threw = true; }
ok(threw, "an empty sketch refuses (she stays as she is)");
ok(cleanWord("  hello   world ") === "hello world", "a word is trimmed");
ok(cleanWord("<script>") === "" && cleanWord("x".repeat(40)).length === 0, "anything odd or long is refused");
ok(cleanWord("Cerys!") === "Cerys!", "letters and light punctuation are fine");

const pts = new Float32Array([0, 0, 0, 0.05, 0, 0, 1, 1, 1]);
const linked = linkNearest(pts, 3, { k: 2, cell: 0.1 });
ok(linked.lines.length === 2 && linked.neighbours[2].length === 0, "nearest-neighbour threads respect the distance cap");

// a morph: lands on the form, then brain brings her home exactly
const shaper = createShaper(geo, {});
ok(shaper.id === "brain" && !shaper.morphing, "she starts as her brain");
shaper.shape("lattice");
ok(shaper.morphing && shaper.oldLines === geo.lines, "a morph keeps the old threads to fade out");
for (let k = 0; k < 120; k += 1) shaper.step(1 / 60, k / 60, ctx);
ok(!shaper.morphing && shaper.fadeOld === 0 && shaper.fadeNew === 1, "the morph finishes in about 1.5 s");
shaper.shape("brain");
for (let k = 0; k < 120; k += 1) shaper.step(1 / 60, 2 + k / 60, ctx);
let off = 0;
for (let i = 0; i < n * 3; i += 1) off = Math.max(off, Math.abs(shaper.cur[i] - geo.positions[i]));
ok(off < 1e-6, "back home, every node is exactly where the brain had it");
ok(geo.centers.every((c, r) => c.every((v, j) => Math.abs(v - geo.home.centers[r][j]) < 1e-9)), "ripples centre on the brain again");
ok(shaper.topology().neighbours === geo.neighbours, "sparks travel the brain's own threads again");

console.log(`brain forms: ${checks - failures}/${checks} passed`);
process.exit(failures ? 1 : 0);
