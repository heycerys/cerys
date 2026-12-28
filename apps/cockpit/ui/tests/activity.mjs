// What she did, for Home and the rail, and the lines of a change (lib/activity.js).
import assert from "node:assert/strict";
import { countDiffs, diffLines, pulseRows } from "../src/lib/activity.js";

const kinds = (text) => diffLines(text).map((line) => line.kind);
assert.deepEqual(kinds("--- a/x\n+++ b/x\n@@ -1,3 +1,3 @@\n one\n-two\n+2\n three\n"), ["head", "head", "hunk", "", "del", "add", ""]);
// lines of the file that look like a diff's own: "-- note" goes, "++ note" comes, then another file
assert.deepEqual(kinds("--- a/x.sql\n+++ b/x.sql\n@@ -1,2 +1,2 @@\n--- note\n+++ note\n same\n--- a/y\n+++ b/y\n@@ -1 +1 @@\n-a\n+b\n"),
  ["head", "head", "hunk", "del", "add", "", "head", "head", "hunk", "del", "add"]);
assert.deepEqual(kinds("--- a/x\n+++ b/x\n-old\n+new\n"), ["head", "head", "del", "add"], "without numbers too");
assert.deepEqual(kinds("@@ -1 +1 @@\n-a\n\\ No newline at end of file\n+b"), ["hunk", "del", "", "add"]);
assert.deepEqual(kinds("@@ -1,9 +1,9 @@\n a\n-b"), ["hunk", "", "del"], "one that was cut off");
assert.deepEqual([kinds(""), kinds(null)], [[], []]);
assert.equal(diffLines("@@ -1 +1 @@\n-<b>\n+</b>\n").map((line) => line.text).join("\n"), "@@ -1 +1 @@\n-<b>\n+</b>", "not a letter is lost");

const tool = (id, name, kind, more = {}) => ({ id, name, kind, path: "", arg: "", status: "done", diff: "", ...more });
const timeline = [
  { id: "m", type: "message", role: "user", text: "secret words" },
  { id: "a1", type: "activity", tools: [tool("t1", "read_file", "reads", { path: "src/a.py" }), tool("t2", "edit_file", "edits", { path: "src/a.py", diff: "-a\n+b" })] },
  { id: "n", type: "notice", text: "saved" },
  { id: "a2", type: "activity", tools: [tool("t3", "run_command", "commands", { arg: "curl https://example.com/private" }), tool("t4", "web_search", "tools", { arg: "my illness", status: "failed" })] },
];
assert.deepEqual(pulseRows({ timeline }).map((row) => [row.kind, row.text, row.meta]), [
  ["tool", "web_search", "failed"], ["tool", "run_command", "done"], ["notice", "saved", ""], ["edit", "edited src/a.py", "done"], ["tool", "read_file · src/a.py", "done"]], "the newest first");
assert.ok(!/curl|example\.com|illness|secret/.test(JSON.stringify(pulseRows({ timeline }))), "no command, search or message on Home");
const full = pulseRows({ timeline: [...timeline, ...timeline], busy: true, approvals: [{ id: 1 }], prompts: [{ id: 2 }] });
assert.deepEqual([full.length, ...full.slice(0, 3).map((row) => row.kind)], [6, "cerys", "approval", "prompt"], "what waits for you is never pushed off");
assert.deepEqual(pulseRows(), []);
assert.equal(countDiffs(timeline), 1);
timeline[1].tools[1] = { ...timeline[1].tools[1], diff: "", reverted: true };
assert.deepEqual([countDiffs(timeline), pulseRows({ timeline })[3].meta], [0, "reverted"]);
assert.equal(new Set(full.map((row) => row.id)).size >= 5, true);
console.log("activity: OK");
