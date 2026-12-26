// The words and form logic of the Planner's Tasks: node ui/tests/tasks.mjs
import assert from "node:assert/strict";
import { fromForm, last, moment, newForm, notifyOf, riskText, state, summary, toForm } from "../src/lib/tasks.js";

const at = (text) => new Date(text).getTime();
const now = at("2026-12-22T14:00");
const secs = (text) => at(text) / 1000;
const plain = (text) => text.replace(/\u202f/g, " ");
assert.equal(plain(moment(secs("2026-12-22T20:00"), now, "en-US")), "today 8:00 PM");
assert.equal(plain(moment(secs("2026-12-23T08:00"), now, "en-US")), "tomorrow 8:00 AM");
assert.equal(plain(moment(secs("2026-12-21T08:00"), now, "en-US")), "yesterday 8:00 AM");
assert.equal(plain(moment(secs("2026-12-31T08:00"), now, "en-US")), "Thu, Dec 31, 8:00 AM");

const t = (more = {}) => ({ id: 1, name: "a", kind: "command", schedule: { repeat: "daily", time: "08:00" }, enabled: true, running: false, waiting: false, needs_approval: false,
  risks: [], next_run: secs("2026-12-23T08:00"), last_run: null, last_status: null, log: [], catch_up: true, notify: "on_fail", timeout_s: 300, command: "echo", cwd: "", prompt: "", ...more });
assert.deepEqual(state(t(), true, now, "en-US").map(plain), ["next", "Next: tomorrow 8:00 AM"]);
assert.equal(state(t(), false, now)[0], "idle");                                   // the switch is off: never look as if it will run
assert.equal(state(t({ enabled: false }), true, now)[1], "Paused");
assert.equal(state(t({ enabled: false, last_run: 5, schedule: { repeat: "once", at: 5 } }), true, now)[1], "Done");
assert.equal(state(t({ needs_approval: true, enabled: false }), true, now)[0], "ask");
assert.equal(state(t({ waiting: true, kind: "ai" }), true, now)[1], "Due, waiting for the GPU");
assert.equal(state(t({ running: true, enabled: false }), false, now)[0], "run");
assert.deepEqual(last(t(), now), ["none", "Hasn't run yet"]);
assert.deepEqual(last(t({ last_status: "error", last_run: secs("2026-12-22T08:00") }), now, "en-US").map(plain), ["bad", "Failed today 8:00 AM"]);

const info = { available: true, on: true, tasks: [t(), t({ needs_approval: true, enabled: false })] };
assert.equal(summary(info), "1 on, 1 needs your approval");
assert.match(summary({ ...info, on: false }), /nothing runs by itself/);
assert.equal(summary({ available: false, error: "away" }), "away");
assert.equal(riskText({ risks: ["can delete files (rm)", "can send data out (curl)"] }), "It can delete files (rm) and can send data out (curl), with nobody there to see it.");

// the form
const f = { ...newForm(new Date(now)), name: " Backup ", command: " echo hi " };
assert.deepEqual(fromForm(f), { name: "Backup", kind: "command", schedule: { repeat: "daily", time: "08:00" }, catch_up: true, notify: "on_fail", timeout_s: 300, command: "echo hi", cwd: "" });
assert.equal(notifyOf({ kind: "ai", notify: "" }), "always");
assert.equal(notifyOf({ kind: "ai", notify: "never" }), "never");
assert.deepEqual(fromForm({ ...f, repeat: "weekly", weekday: "6" }).schedule, { repeat: "weekly", time: "08:00", weekday: 6 });
assert.deepEqual(fromForm({ ...f, repeat: "hourly", minute: "5" }).schedule, { repeat: "hourly", minute: 5 });
const once = fromForm({ ...f, repeat: "once", day: "2099-01-02", at: "08:30" }).schedule;
assert.equal(new Date(once.at).getTime(), at("2099-01-02T08:30"));
assert.ok(once.at.endsWith("Z"));                                                   // exact in any time zone
for (const [bad, why] of [[{ name: " " }, /name/], [{ command: "" }, /command/], [{ kind: "ai" }, /what she should do/], [{ time: "8" }, /08:00/],
  [{ repeat: "hourly", minute: "60" }, /0 to 59/], [{ repeat: "hourly", minute: "" }, /0 to 59/], [{ repeat: "once", day: "2020-01-01", at: "08:00" }, /already passed/],
  [{ repeat: "once", day: "", at: "08:00" }, /date and a time/]]) assert.throws(() => fromForm({ ...f, ...bad }), why);
const back = toForm(t({ schedule: { repeat: "once", at: at("2099-01-02T08:30") / 1000 }, timeout_s: 90 }));
assert.deepEqual([back.repeat, back.day, back.at, back.timeout_s], ["once", "2099-01-02", "08:30", "90"]);
console.log("tasks: OK");
