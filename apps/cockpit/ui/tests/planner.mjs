// The Planner's date logic, checked without a browser, in several time zones (daylight saving must not move a day).
// Run: node apps/cockpit/ui/tests/planner.mjs   (scripts/check-cockpit-ui.sh runs it)
import assert from "node:assert/strict";
import {
  addDays, addMinutes, addMonths, byDay, firstWeekday, fromForm, isDay, lastDay, minutesBetween, monthGrid,
  newEvent, splitTags, todayKey, toForm, weekdayLabels, whenLabel,
} from "../src/lib/planner.js";

const event = (over) => ({ id: "a", title: "t", all_day: false, start: "2026-12-21T09:00", end: "2026-12-21T10:00", ...over });

for (const zone of ["America/New_York", "UTC", "Pacific/Auckland", "America/Sao_Paulo"]) {
  process.env.TZ = zone;
  // Every day of three years follows the one before it, across every clock change.
  let day = "2026-01-01";
  for (let i = 0; i < 1100; i += 1) {
    const next = addDays(day, 1);
    assert.ok(next > day && minutesBetween(day, next) === 1440, `${zone}: ${day} -> ${next}`);
    day = next;
  }
  for (let month = "2026-01"; month < "2029-01"; month = addMonths(month, 1)) {
    for (const first of [0, 1, 6]) {
      const grid = monthGrid(month, first);
      assert.equal(new Set(grid).size, 42);
      assert.equal(new Date(`${grid[0]}T00:00Z`).getUTCDay(), first);
      const inside = grid.filter((d) => d.startsWith(month));
      assert.equal(inside.length, new Date(Date.UTC(+month.slice(0, 4), +month.slice(5), 0)).getUTCDate());
    }
  }
  assert.equal(todayKey(new Date(2026, 2, 8, 23, 30)), "2026-03-08");
  assert.equal(addMinutes("2026-03-08T01:30", 60), "2026-03-08T02:30");
  assert.equal(whenLabel(event(), "en-US").replace(/\s/g, " "), "9:00 AM – 10:00 AM");
}

assert.equal(addMonths("2026-01", -1), "2025-12");
assert.equal(addMonths("2026-12", 1), "2027-01");
assert.deepEqual([isDay("2026-02-30"), isDay("2026-02-28"), isDay("nope"), isDay("")], [false, true, false, false]);
assert.equal(weekdayLabels(1, "en-US").join(), "Mon,Tue,Wed,Thu,Fri,Sat,Sun");
assert.equal(firstWeekday("not a locale!"), 0);

// Spanning and midnight.
assert.equal(lastDay(event({ end: "2026-12-22T00:00" })), "2026-12-21");
const trip = event({ all_day: true, start: "2026-12-30", end: "2027-01-02" });
assert.deepEqual([...byDay([trip], "2026-12-31", "2027-01-31").keys()], ["2026-12-31", "2027-01-01", "2027-01-02"]);
assert.equal(byDay([trip], "2026-12-30", "2026-12-31").get("2026-12-30")[0].continues, false);
assert.equal(whenLabel(event({ all_day: true, start: "2026-12-21", end: "2026-12-21" })), "All day");

// New events and the form.
assert.equal(newEvent("2026-12-21", new Date(2026, 11, 21, 14, 20)).start, "2026-12-21T15:00");
assert.equal(newEvent("2026-12-21", new Date(2026, 11, 21, 23, 20)).end, "2026-12-22T00:00");
assert.equal(newEvent("2026-12-25", new Date(2026, 11, 21, 14, 20)).start, "2026-12-25T09:00");
const repeat = event({ repeat: "daily", start: "2026-12-25T09:00", end: "2026-12-25T10:00",
                       series_start: "2026-12-21T09:00", series_end: "2026-12-21T10:00" });
assert.equal(fromForm(toForm(repeat)).start, "2026-12-21T09:00", "editing a repeat keeps its first day");
assert.equal(fromForm({ ...toForm(event()), all_day: true }).end, "2026-12-21");
assert.throws(() => fromForm({ ...toForm(event()), title: " " }), /title/);
assert.throws(() => fromForm({ ...toForm(event()), end_time: "08:00" }), /before it starts/);
assert.throws(() => fromForm({ ...toForm(event()), start_day: "12/31/2026" }), /start date/);
assert.equal(fromForm({ ...toForm(event()), until: "2027-01-01" }).until, "", "no leftover end without a repeat");

// Reminders: words for a timed event, a time of day for an all-day one, and none left over from the other kind.
assert.equal(fromForm(toForm(event())).remind, "none");
assert.equal(fromForm(toForm(event({ remind: "10 minutes" }))).remind, "10 minutes");
assert.equal(fromForm({ ...toForm(event({ remind: "10 minutes" })), all_day: true }).remind, "none");
const dayOff = event({ all_day: true, start: "2026-12-21", end: "2026-12-21", remind: "day before 18:00" });
assert.equal(fromForm(toForm(dayOff)).remind, "day before 18:00");
assert.equal(fromForm({ ...toForm(dayOff), all_day: false }).remind, "none");
assert.throws(() => fromForm({ ...toForm(dayOff), remind_time: "6pm" }), /reminder's time/);
assert.deepEqual(splitTags("#home, to do,,"), ["home", "to do"]);

console.log("planner logic: OK");
