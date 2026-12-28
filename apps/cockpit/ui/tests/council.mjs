// The council on the page, when answers and events come late (lib/council.js).
import assert from "node:assert/strict";
import { beginLive, idleLive, isAboutAnother, mergeLive } from "../src/lib/council.js";

const line = (seq, text = "x") => ({ seq, speaker: "champion", text });
const old = { ...idleLive(), council_id: "A", motion: "Old", status: "stopped", ending: "stop", lines: [line(1), line(2)], error: "e", verdict: { verdict: "kill" } };
const born = { council_id: "B", motion: "New", seats: [{ key: "champion" }], rounds: 2 };

// "New council" was pressed, and the answer to an earlier question arrives: the old one doesn't come back.
assert.equal(mergeLive(idleLive(), old, "A").council_id, null);
assert.equal(mergeLive(idleLive(), old).council_id, "A", "but the last one is there when the page is opened");
// Should an old one be there all the same, a new one starts clean: with "stopping" from before, none of its buttons would work.
const fresh = beginLive(old, born);
assert.deepEqual([fresh.council_id, fresh.motion, fresh.ending, fresh.lines, fresh.error, fresh.verdict, fresh.running, fresh.status, fresh.rounds], ["B", "New", "", [], "", null, true, "running", 2]);
// The app's answer to "start" can come before the event: what it said stays.
const launched = { ...idleLive(), running: true, status: "running", motion: "New", started_at: "t" };
assert.deepEqual([beginLive(launched, born).started_at, beginLive(launched, { council_id: "B" }).motion], ["t", "New"]);
assert.equal(beginLive({ ...fresh, lines: [line(1)] }, born).lines.length, 1, "told twice, it loses nothing");
// The end of the one before, told late, while the next is in session, or is only about to begin.
assert.deepEqual([isAboutAnother(fresh, { council_id: "A" }), isAboutAnother(launched, { council_id: "A" }), isAboutAnother(fresh, { council_id: "B" }), isAboutAnother(launched, { council_id: "" }), isAboutAnother(old, { council_id: "Z" })],
  [true, true, false, false, false]);
assert.equal(mergeLive(fresh, old).council_id, "B");
assert.equal(mergeLive(launched, old).motion, "New");
// As before: one council, two views of it.
const merged = mergeLive({ ...fresh, lines: [line(1)], current: { seq: 2, text: "longer words" } }, { ...fresh, lines: [line(1)], current: { seq: 2, text: "long" } });
assert.deepEqual([merged.lines.length, merged.current.text], [1, "longer words"]);
assert.equal(mergeLive({ ...fresh, running: false, status: "completed" }, fresh).running, false, "what has ended doesn't start again");
assert.equal(mergeLive(fresh, { ...idleLive(), council_id: "C", running: true, status: "running" }).council_id, "C", "another one that runs is shown");
assert.equal(mergeLive(null, null).status, "");
console.log("council: OK");
