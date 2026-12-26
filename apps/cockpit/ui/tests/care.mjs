// The words of the Model tab's "Her models" page: node ui/tests/care.mjs
import assert from "node:assert/strict";
import { byDay, contextChoices, inMinutes, memoryLine, scoreTone, standing } from "../src/lib/care.js";

assert.equal(inMinutes(30), "in under a minute");
assert.equal(memoryLine({ answering: false }), "Her engine isn't answering");
assert.match(memoryLine({ answering: true, loaded: false }), /Not in memory/);
assert.equal(memoryLine({ answering: true, loaded: true }, 600), "In memory, unloads by itself in 10 min");
assert.equal(memoryLine({ answering: true, loaded: true }, null), "In memory");
assert.deepEqual(contextChoices(131072), [65536, 32768, 16384]);
assert.deepEqual(contextChoices(16384), []);
assert.deepEqual([[4, 4], [3, 4], [0, 4], [11, 12]].map(([right, of]) => scoreTone({ right, of })), ["good", "warn", "crit", "warn"]);
assert.equal(standing({ current: true, slot: 2 }), "In use · Model 2");
assert.equal(standing({ slot: null, unused: true }), "In no slot");
const days = byDay([{ day: "2026-12-21", written: 100, write_ms: 1000, requests: 1 }, { day: "2026-12-20", written: 10, write_ms: 0, requests: 1 },
  { day: "2026-12-21", written: 100, write_ms: 1000, requests: 2 }]);
assert.deepEqual(days.map((d) => [d.day, d.written, d.requests, d.tps]), [["2026-12-20", 10, 1, null], ["2026-12-21", 200, 3, 100]]);
console.log("care: OK");
