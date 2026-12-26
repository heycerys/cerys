"""The phone's brain (web/brain.js): her forms (core at home, the lattice while she thinks, the activity constellation
while her tools run), the morph between them, and the director that picks one from her activity without flickering.
Runs web/brain.js in Node (no browser, no network, nothing written):
    .venv/bin/python scripts/test_phone_brain.py
"""
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

HARNESS = r"""
const fs = require('fs');
const vm = require('vm');
globalThis.window = {};
vm.runInThisContext(fs.readFileSync(process.argv[2], 'utf8'), { filename: 'brain.js' });
const B = window.CerysBrain;
let pass = 0, fail = 0;
function check(ok, what, detail = '') {
  if (ok) pass += 1; else fail += 1;
  console.log((ok ? 'ok   ' : 'FAIL ') + what + (ok ? '' : `  (${detail})`));
}
const near = (a, b, e = 1e-6) => Math.abs(a - b) <= e;
const sameNb = (a, b) => a.length === b.length && a.every((x, i) => x.length === b[i].length
  && x.every((y, j) => y === b[i][j]));

check(JSON.stringify(B.FORMS) === '["core","lattice","constellation"]' && B.HOME_FORM === 'core',
  'her forms are the core (home), the lattice and the activity constellation', JSON.stringify(B.FORMS));

const geo = B.buildBrain();
const n = geo.count;
const order = B.brainOrder(geo);
check(n > 2000 && order.length === n && new Set(order).size === n, 'every node of the brain takes part', n);

const forms = {};
for (const id of B.FORMS) {
  const f = B.buildForm(id, geo, order);
  forms[id] = f;
  const finite = f.base.every(Number.isFinite);
  let maxIdx = 0;
  for (const v of f.lines) maxIdx = Math.max(maxIdx, v);
  check(f.id === id && f.base.length === n * 3 && finite, `${id}: one position per node`, f.base.length);
  check(f.lines.length > n && f.lines.length % 2 === 0 && maxIdx < n, `${id}: threads link real nodes`,
    `${f.lines.length} / max ${maxIdx}`);
  check(f.neighbours.length === n && f.centers.length === B.REGIONS.length, `${id}: neighbours and region centres`);
  check(typeof f.animate === 'function', `${id}: she keeps moving in it`);
}
let coreMax = 0;
for (let i = 0; i < n; i += 1) coreMax = Math.max(coreMax, Math.hypot(forms.core.base[i * 3], forms.core.base[i * 3 + 1],
  forms.core.base[i * 3 + 2]));
check(coreMax <= 0.84, 'the core is a sphere about the size of the brain', coreMax.toFixed(3));
const latMax = Math.max(...Array.from(forms.lattice.base, Math.abs));
check(latMax <= 0.68, 'the lattice is a cube about the size of the brain', latMax.toFixed(3));
// the constellation keeps each node in its own region's cluster: nearer its own centre than any other on average
let own = 0;
for (let i = 0; i < n; i += 1) {
  const p = [forms.constellation.base[i * 3], forms.constellation.base[i * 3 + 1], forms.constellation.base[i * 3 + 2]];
  const d = forms.constellation.centers.map((c) => Math.hypot(p[0] - c[0], p[1] - c[1], p[2] - c[2]));
  if (d.indexOf(Math.min(...d)) === (geo.region[i] | 0)) own += 1;
}
check(own / n > 0.9, 'the constellation: one cluster per kind of activity', `${own}/${n}`);
check(B.buildForm('nonsense', geo, order).id === 'core', 'an unknown form is the core');

// the shaper: starts as the core with no morph, morphs to another form and settles
const s = B.createShaper(geo);
const ctx = { act: new Float32Array(B.REGIONS.length), region: geo.region };
check(s.id === 'core' && !s.morphing && s.oldLines === null, 'she starts as the core, no morph at first sight');
check(s.step(0.016, 0, ctx) === true, 'the core turns (positions change every frame)');
const v0 = s.version;
check(s.shape('lattice') === 'lattice' && s.morphing && s.oldLines !== null && s.fadeOld > 0.99,
  'a new form starts a morph; the old threads are still there');
check(s.shape('lattice') === 'lattice', 'asking again for the same form changes nothing');
for (let t = 0; t < 2; t += 0.02) s.step(0.02, t, ctx);
check(!s.morphing && s.oldLines === null && s.fadeNew === 1 && s.version > v0, 'the morph settles in under 2 s');
const goal = new Float32Array(n * 3);
forms.lattice.animate(goal, forms.lattice.base, 1.98);
let err = 0;
for (let i = 0; i < n * 3; i += 1) err = Math.max(err, Math.abs(s.cur[i] - goal[i]));
check(err < 0.02, 'after the morph every node is where the lattice puts it', err.toFixed(4));
check(geo.centers.every((c, r) => near(c[0], forms.lattice.centers[r][0]) && near(c[1], forms.lattice.centers[r][1])),
  'her ripples start where each region now sits');
s.shape('constellation');
const topo = s.topology();
check(sameNb(topo.neighbours, forms.lattice.neighbours) && topo.positions === s.cur,
  'sparks follow the old threads during the first half of a morph');
for (let t = 2; t < 4; t += 0.02) s.step(0.02, t, ctx);
check(sameNb(s.topology().neighbours, forms.constellation.neighbours) && near(s.view.sway, 0.5),
  'then the new form\'s threads, and its own view');
check(s.shape('bogus') === 'core', 'an unknown form request goes home to the core');
const rs = B.createShaper(geo, { reducedMotion: true });
rs.shape('lattice');
for (let t = 0; t < 0.4; t += 0.02) rs.step(0.02, t, ctx);
check(!rs.morphing, 'reduced motion: the morph is quick');

// the director: settle before a change, a minimum time in each form, a slower way home
const d = B.createDirector();
const seq = [['core', 0, null], ['lattice', 1, null], ['lattice', 1.5, null], ['lattice', 1.7, 'lattice'],
  ['constellation', 2, null], ['constellation', 4.6, null], ['constellation', 4.8, 'constellation'],
  ['core', 8, null], ['constellation', 9, null], ['core', 9.5, null], ['core', 11.9, null], ['core', 12.1, 'core']];
const got = seq.map(([w, t]) => d.step(w, t));
check(JSON.stringify(got) === JSON.stringify(seq.map((x) => x[2])),
  'the director waits for a wish to hold, shows each form a while, and goes home slowly', JSON.stringify(got));

// her real activity events pick the form
const pal = { tints: B.REGIONS.map((r) => r.tint), rose: [1, 0.4, 0.5], amber: [1, 0.8, 0.4], node: [0.8, 0.8, 1] };
const a = B.createActivity(geo, pal, () => 0);
check(B.wantedForm(a) === 'core', 'idle: the core');
a.onActivity({ kind: 'turn', phase: 'start', src: 'app' });
check(B.wantedForm(a) === 'lattice', 'a turn under way (thinking): the lattice');
a.onActivity({ kind: 'tool', phase: 'start', name: 'web_search', src: 'app' });
check(B.wantedForm(a) === 'constellation', 'a tool running: the activity constellation');
a.onActivity({ kind: 'tool', phase: 'end', name: 'web_search', ok: true, src: 'app' });
check(B.wantedForm(a) === 'lattice', 'tool done, still thinking: the lattice');
a.onVoice({ event: 'state', state: 'speaking' });
check(B.wantedForm(a) === 'core', 'speaking: the core (it pulses with her voice)');
a.onVoice({ event: 'state', state: 'off' });
a.onActivity({ kind: 'turn', phase: 'end', src: 'app' });
check(B.wantedForm(a) === 'core', 'the turn is over: home to the core');
a.onVoice({ event: 'state', state: 'thinking' });
check(B.wantedForm(a) === 'lattice', 'voice chat thinking: the lattice');

console.log(`\n${pass}/${pass + fail} passed`);
process.exit(fail ? 1 : 0);
"""


def main() -> int:
    node = shutil.which("node")
    if not node:
        print("node not found: skipped\n0/0 passed")
        return 0
    with tempfile.TemporaryDirectory(prefix="cerys-phone-brain-") as tmp:
        harness = Path(tmp) / "harness.cjs"
        harness.write_text(HARNESS)
        r = subprocess.run([node, str(harness), str(ROOT / "web" / "brain.js")], capture_output=True, text=True,
                           timeout=120)
    sys.stdout.write(r.stdout)
    if r.returncode and r.stderr:
        sys.stdout.write(r.stderr[-2000:])
    return r.returncode


if __name__ == "__main__":
    raise SystemExit(main())
