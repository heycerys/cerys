// The words of Agent View: node ui/tests/agents.mjs
import assert from "node:assert/strict";
import { does, grouped, meta, span, summary } from "../src/lib/agents.js";

const a = (state, more = {}) => ({ state, doing: "", detail: "", device: "desk", project: "", tools: 0, helpers: 0, seen: 1, how: "reports", ...more });
assert.deepEqual([span(5), span(125), span(3700), span(200000)], ["5 s", "2 min", "1 h 1 min", "2 days"]);
assert.equal(does(a("working", { doing: "editing files", detail: "x.py" })), "Editing files: x.py");
assert.equal(does(a("idle", { doing: "stopped with a problem" })), "Stopped with a problem");
assert.match(does(a("quiet", { how: "seen" })), /doesn't report/);
assert.equal(meta(a("working", { project: "garden", tools: 1, helpers: 2 })), "garden · 1 step · 2 helpers");
const rows = [a("working", { seen: 1 }), a("waiting", { device: "laptop" }), a("working", { seen: 9 })];
assert.deepEqual(grouped(rows).map(([s, , r]) => [s, r.map((x) => x.seen)]), [["waiting", [1]], ["working", [9, 1]]]);
assert.equal(grouped(rows, "laptop").length, 1);
const info = { available: true, error: "", agents: rows, settings: { on: true } };
assert.equal(summary(info), "1 needs you, 2 working");
assert.equal(summary({ ...info, settings: { on: false } }), "Agent View is off");
assert.equal(summary({ ...info, available: false, error: "away" }), "away");
console.log("agents: OK");
