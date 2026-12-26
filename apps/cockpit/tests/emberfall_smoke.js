// Headless smoke test for Emberfall: stub DOM/canvas, run the game loop,
// simulate play (move, attack, talk, potion), assert no crashes and progress.
'use strict';
const calls = { fill: 0, stroke: 0, fillText: 0 };
function makeCtx() {
  const grad = { addColorStop() {} };
  return new Proxy({}, {
    get(t, p) {
      if (p === 'createLinearGradient') return () => grad;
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

const { boot, _test } = require('../../../sites/emberfall/game.js');
const assert = require('assert');

boot();
assert.strictEqual(_test.state, 'title', 'starts on title');

// start the game
_test.start();
assert.strictEqual(_test.state, 'play', 'starts in play');

// run 120 frames while walking around and attacking
let t = 0;
const step = (n, keys = []) => {
  for (const k of keys) _test.keyDown(k);
  for (let i = 0; i < n; i++) { t += 16.7; _test.frame(t); }
  for (const k of keys) _test.keyUp(k);
};
step(30, ['KeyW']);
step(30, ['KeyD']);
step(10, ['Space']);
assert.ok(calls.fill > 1000, `renderer drew faces (fills=${calls.fill})`);
assert.ok(calls.stroke > 1000, `renderer outlined faces (strokes=${calls.stroke})`);

// teleport next to elder, talk through the dialog
const p = _test.player;
const elderPos = { x: 3.6, z: -1.8 };
p.x = elderPos.x + 1; p.z = elderPos.z + 1;
_test.keyDown('KeyE'); _test.keyUp('KeyE');
assert.strictEqual(_test.state, 'dialog', 'dialog opens');
_test.keyDown('KeyE'); _test.keyUp('KeyE'); // advance
_test.keyDown('KeyE'); _test.keyUp('KeyE');
_test.keyDown('KeyE'); _test.keyUp('KeyE');
_test.keyDown('KeyE'); _test.keyUp('KeyE'); // closes -> quest 1
assert.strictEqual(_test.state, 'play', 'dialog closes');
assert.strictEqual(_test.quest, 1, 'quest advanced to slimes');

// kill an enemy directly and check XP/level path
const e = _test.enemies.find((x) => !x.dead);
e.x = p.x + 1; e.z = p.z;
p.yaw = Math.atan2(e.x - p.x, e.z - p.z);
p.atkCd = 0;
_test.keyDown('Space'); _test.keyUp('Space');
assert.ok(e.hp < e.maxhp || e.dead, 'attack dealt damage');

// potion
p.hp = 10;
const before = p.potions;
_test.keyDown('KeyQ'); _test.keyUp('KeyQ');
assert.ok(p.hp > 10, 'potion healed');
assert.strictEqual(p.potions, before - 1, 'potion consumed');

// boss fight: warp to shrine, aggro, kill it
_test.setQuest(2); // quest gate: boss only aggros once slimes are thinned
p.x = 24; p.z = -22;
_test.keyDown('KeyE'); _test.keyUp('KeyE'); // (no-op safety)
step(60, ['KeyW']);
const b = _test.boss;
assert.ok(b.aggro, 'boss aggros when player near');
b.hp = 1;
p.x = b.x + 2; p.z = b.z;
p.yaw = Math.atan2(b.x - p.x, b.z - p.z);
p.atkCd = 0;
_test.keyDown('Space'); _test.keyUp('Space');
assert.ok(b.dead, 'boss dies');
assert.strictEqual(_test.quest, 3, 'quest complete');

// run more frames after end (end screen path)
step(120);

console.log('SMOKE-OK', JSON.stringify(calls));