// Headless smoke test for Cryptkeep: stub DOM/canvas, boot, play every world,
// kill crew and bosses, check the XP/rank/perk path and gate progression.
'use strict';
const calls = { fill: 0, stroke: 0, fillText: 0 };
function makeCtx() {
  const grad = { addColorStop() {} };
  return new Proxy({}, {
    get(t, p) {
      if (p === 'createLinearGradient' || p === 'createRadialGradient') return () => grad;
      if (p === 'measureText') return () => ({ width: 10 });
      if (typeof p === 'string' && ['fill', 'stroke', 'fillText'].includes(p))
        return (...a) => { calls[p]++; };
      return () => {};
    },
    set() { return true; },
  });
}
function makeEl(id) {
  return {
    id, style: {}, classList: { add() {}, remove() {}, contains: () => false },
    textContent: '', innerHTML: '',
    getContext: () => makeCtx(),
    addEventListener() {}, appendChild() {}, remove() {},
    width: 0, height: 0,
  };
}
const els = {};
global.window = {
  innerWidth: 1280, innerHeight: 720, devicePixelRatio: 1,
  addEventListener() {}, AudioContext: undefined, webkitAudioContext: undefined,
};
global.document = {
  readyState: 'complete',
  getElementById: (id) => (els[id] ||= makeEl(id)),
  createElement: () => makeEl('dyn'),
  addEventListener() {},
};
global.requestAnimationFrame = () => {}; // we drive loop() manually

const { boot, _test } = require('../../../sites/cryptkeep/game.js');
const assert = require('assert');

boot();
assert.strictEqual(_test.state, 'title', 'boots to the title card');

_test.start();
assert.strictEqual(_test.state, 'play', 'the start button opens the keep');

let t = 0;
const step = (n, keys = []) => {
  for (const k of keys) _test.keyDown(k);
  for (let i = 0; i < n; i++) { t += 16.7; _test.frame(t); }
  for (const k of keys) _test.keyUp(k);
};

// --- movement + jump + render sanity on map 0
const p = _test.player;
const x0 = p.x;
step(30, ['KeyD']);
assert.ok(p.x > x0 + 40, `walking right walks (dx=${(p.x - x0).toFixed(1)})`);
step(10, ['Space']);
step(30);
assert.ok(calls.fill > 1000, `renderer draws faces (fills=${calls.fill})`);
assert.ok(calls.stroke > 100, `renderer outlines things (strokes=${calls.stroke})`);
assert.ok(p.y + p.h <= 9999, 'player stays in the map');

// --- a strike takes down a goblin in front of you
const goblin = _test.enemies.find((e) => !e.dead && e.kind === 'goblin') || _test.enemies.find((e) => !e.dead);
assert.ok(goblin, 'map 0 has crew to fight');
p.face = 1;
goblin.x = p.x + 60; goblin.y = p.y;
const killsBefore = _test.player.deaths; // not the counter we need; use xp instead
const xpBefore = _test.xp;
_test.keyDown('KeyZ'); _test.keyUp('KeyZ');
step(20);
assert.ok(goblin.dead || goblin.hp < goblin.def.hp, 'a strike lands on the crew in front of you');
assert.ok(_test.xp > xpBefore, 'kills feed the xp ledger');

// --- xp -> rank -> perk is real progression
_test.addXP(140);
assert.ok(_test.rank >= 2, 'xp crosses a rank');
assert.ok(_test.perks.includes('dash'), 'the rank-2 perk is installed');
_test.addXP(200);
assert.ok(_test.rank >= 3 && _test.perks.includes('walljump'), 'more xp, more kit');
const peakRank = _test.rank, peakPerks = _test.perks.slice();

// --- potion heals
p.hp = 10;
const pots = p.potions;
_test.keyDown('KeyX'); _test.keyUp('KeyX');
assert.ok(p.hp > 10, 'potion heals');
assert.strictEqual(p.potions, pots - 1, 'potion is consumed');

// --- a boss map: the gate is locked until the boss goes down
_test.loadMap(1);
assert.strictEqual(_test.mapIndex, 1, 'we are on the boss map');
const boss = _test.boss;
assert.ok(boss && !boss.dead, 'the boss is standing in the hall');
// walk into the gate: it must refuse
p.x = boss.x; p.y = (p.y);
const gate = _test.gate;
p.x = gate.x - 20; p.y = gate.y + 40;
step(20);
assert.strictEqual(gate.open, false, 'the gate stays shut while the boss holds the key');
// stand in front of the boss and strike it down
p.face = 1;
boss.hp = 1;
p.x = boss.x - 60; p.y = boss.y + 20;
step(3);
_test.keyDown('KeyZ'); _test.keyUp('KeyZ');
step(30);
assert.ok(boss.dead, 'the boss goes down');
step(60);
p.x = gate.x - 20; p.y = gate.y + 40;
step(10);
assert.strictEqual(gate.open, true, 'the boss paid the gate its key');

// --- every world loads and runs without a crash
for (let i = 0; i < _test.mapCount; i++) {
  _test.loadMap(i);
  step(24, ['KeyD']);
  step(8, ['Space']);
  step(8, ['ShiftLeft']);
}
assert.strictEqual(_test.mapIndex, _test.mapCount - 1, 'we walked the last map');

// --- finishing the last map wins the run
_test.clearMap();
assert.strictEqual(_test.state, 'win', 'the keep opens at the end');
step(60);
assert.ok(els['end-title'].textContent.length > 0, 'the end card is written');

// --- pause path
_test.start();
step(10);
_test.keyDown('KeyP'); _test.keyUp('KeyP');
step(10);
_test.keyDown('KeyP'); _test.keyUp('KeyP');
step(10);
assert.strictEqual(_test.state, 'play', 'pause and back, still playing');

console.log('SMOKE-OK peakRank=%d perks=%s maps=%d', peakRank, peakPerks.join(','), _test.mapCount, JSON.stringify(calls));
