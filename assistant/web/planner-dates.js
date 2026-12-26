// The Planner's date logic, free of Svelte and the DOM so tests/planner.mjs can check it in Node.
//
// Days are "YYYY-MM-DD" and times are "YYYY-MM-DDTHH:MM", both wall-clock local (shared/planner.py). The arithmetic
// runs in UTC on purpose: those strings have no zone, so a daylight-saving change must not move them.

/** The Planner's sections, for its tabs and its rail. A new one goes here and in PlannerView. */
export const PLANNER_SECTIONS = [
  ["calendar", "▦", "Calendar"],
  ["notes", "✎", "Notes"],
  ["tasks", "↻", "Tasks"],
];

export const EVENT_COLORS = [
  ["silk", "Lavender"], ["mint", "Mint"], ["ice", "Ice"], ["amber", "Amber"], ["rose", "Rose"],
];

export const REPEATS = [
  ["none", "Doesn't repeat"], ["daily", "Every day"], ["weekly", "Every week"],
  ["monthly", "Every month"], ["yearly", "Every year"],
];

// The stored words (shared/planner.py REMINDERS). An all-day event has a time on its day or the day before instead.
export const REMINDERS = [
  ["none", "None"], ["at start", "When it starts"], ["5 minutes", "5 minutes before"],
  ["10 minutes", "10 minutes before"], ["30 minutes", "30 minutes before"], ["1 hour", "1 hour before"],
  ["1 day", "1 day before"],
];
export const DAY_REMINDERS = [["none", "None"], ["same day", "That day at"], ["day before", "The day before at"]];

const MINUTE = 60_000;
const DAY = 86_400_000;
const pad = (n, width = 2) => String(n).padStart(width, "0");
const utc = (stamp) => Date.parse(`${stamp.length > 10 ? stamp : `${stamp}T00:00`}:00Z`);
const iso = (ms) => new Date(ms).toISOString().slice(0, 16);

export function todayKey(now = new Date()) {
  return `${pad(now.getFullYear(), 4)}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}

export const isDay = (value) => /^\d{4}-\d{2}-\d{2}$/.test(value) && iso(utc(value) || 0).startsWith(value);
export const isTime = (value) => /^([01]\d|2[0-3]):[0-5]\d$/.test(value);

export const addDays = (day, count) => iso(utc(day) + count * DAY).slice(0, 10);
export const addMinutes = (stamp, count) => iso(utc(stamp) + count * MINUTE);
export const minutesBetween = (from, to) => Math.round((utc(to) - utc(from)) / MINUTE);
export const weekday = (day) => new Date(utc(day)).getUTCDay();

/** "2026-12" moved by a number of months. */
export function addMonths(month, count) {
  const [year, number] = month.split("-").map(Number);
  const index = year * 12 + number - 1 + count;
  return `${pad(Math.floor(index / 12), 4)}-${pad((index % 12) + 1)}`;
}

/** The locale's first weekday, 0 = Sunday. */
export function firstWeekday(locale = globalThis.navigator?.language) {
  try {
    const info = new Intl.Locale(locale);
    const first = (info.getWeekInfo?.() || info.weekInfo)?.firstDay;
    return Number.isInteger(first) ? first % 7 : 0;
  } catch {
    return 0;
  }
}

/** Six whole weeks covering a month, so the grid never changes height. */
export function monthGrid(month, first = 0) {
  const start = `${month}-01`;
  const lead = (weekday(start) - first + 7) % 7;
  return Array.from({ length: 42 }, (_, index) => addDays(start, index - lead));
}

/** The last day an event is on. A timed event ending at midnight ended the day before. */
export function lastDay(event) {
  if (event.all_day || event.end === event.start) return event.end.slice(0, 10);
  return addMinutes(event.end, -1).slice(0, 10);
}

/** Map of day -> the events on it, for days first..last. Order is kept, so the store's sort holds. */
export function byDay(events, first, last) {
  const days = new Map();
  for (const event of events || []) {
    const begins = event.start.slice(0, 10);
    const stop = lastDay(event);
    for (let day = begins < first ? first : begins; day <= stop && day <= last; day = addDays(day, 1)) {
      if (!days.has(day)) days.set(day, []);
      days.get(day).push({ ...event, continues: day > begins });
    }
  }
  return days;
}

const label = (day, options, locale) =>
  new Intl.DateTimeFormat(locale, { timeZone: "UTC", ...options }).format(new Date(utc(day)));

export const monthLabel = (month, locale) => label(`${month}-01`, { month: "long", year: "numeric" }, locale);
export const dayLabel = (day, locale) => label(day, { weekday: "long", month: "long", day: "numeric" }, locale);
export const shortDay = (day, locale) => label(day, { weekday: "short", month: "short", day: "numeric" }, locale);
export const timeLabel = (stamp, locale) => label(stamp, { hour: "numeric", minute: "2-digit" }, locale);
export const weekdayLabels = (first = 0, locale) => Array.from({ length: 7 }, (_, index) =>
  label(addDays("2023-01-01", first + index), { weekday: "short" }, locale));

/** A few characters for a narrow list: "Today 9:00 AM", "Dec 24". */
export function railWhen(event, today = todayKey(), locale) {
  const day = event.start.slice(0, 10);
  const name = day === today ? "Today" : label(day, { month: "short", day: "numeric" }, locale);
  return event.all_day ? name : `${name} ${timeLabel(event.start, locale)}`;
}

/** When an event is, in words: "All day", "9:00 AM – 10:00 AM", or with days when it spans several. */
export function whenLabel(event, locale) {
  const from = event.start.slice(0, 10);
  const to = lastDay(event);
  if (event.all_day) return from === to ? "All day" : `${shortDay(from, locale)} – ${shortDay(to, locale)}`;
  if (from !== to) {
    return `${shortDay(from, locale)}, ${timeLabel(event.start, locale)} – ${shortDay(event.end.slice(0, 10), locale)}, ${timeLabel(event.end, locale)}`;
  }
  if (event.start === event.end) return timeLabel(event.start, locale);
  return `${timeLabel(event.start, locale)} – ${timeLabel(event.end, locale)}`;
}

/** A blank event on a day: an hour long, at the next full hour today or 9:00 on another day. */
export function newEvent(day, now = new Date()) {
  const hour = day === todayKey(now) ? Math.min(23, now.getHours() + 1) : 9;
  const start = `${day}T${pad(hour)}:00`;
  return { id: "", title: "", all_day: false, start, end: addMinutes(start, 60), location: "", details: "",
           color: "silk", repeat: "none", until: "", remind: "none" };
}

/** What the form edits. A repeating event is edited as a whole, from its first day. */
export function toForm(event) {
  const start = event.series_start || event.start;
  const end = event.series_end || event.end;
  const remind = event.remind || "none";
  const [, remindDay, remindTime] = /^(same day|day before) (.{5})$/.exec(remind) || [null, "none", "09:00"];
  return {
    id: event.id || "", title: event.title, all_day: !!event.all_day,
    start_day: start.slice(0, 10), start_time: start.slice(11) || "09:00",
    end_day: end.slice(0, 10), end_time: end.slice(11) || "10:00",
    location: event.location || "", details: event.details || "", color: event.color || "silk",
    repeat: event.repeat || "none", until: event.until || "",
    remind: event.all_day ? "none" : remind, remind_day: remindDay, remind_time: remindTime,
  };
}

/** The form as the gateway takes it, or a thrown message for the person filling it in. */
export function fromForm(form) {
  if (!form.title.trim()) throw new Error("Give the event a title");
  if (!isDay(form.start_day)) throw new Error("The start date should look like 2026-12-31");
  if (!isDay(form.end_day)) throw new Error("The end date should look like 2026-12-31");
  if (!form.all_day && !(isTime(form.start_time) && isTime(form.end_time))) {
    throw new Error("Times should look like 09:00");
  }
  if (form.repeat !== "none" && form.until && !isDay(form.until)) {
    throw new Error("The repeat's last day should look like 2026-12-31");
  }
  const start = form.all_day ? form.start_day : `${form.start_day}T${form.start_time}`;
  const end = form.all_day ? form.end_day : `${form.end_day}T${form.end_time}`;
  if (end < start) throw new Error("The event ends before it starts");
  let remind = form.remind;
  if (form.all_day) {
    remind = form.remind_day;
    if (remind !== "none") {
      if (!isTime(form.remind_time)) throw new Error("The reminder's time should look like 09:00");
      remind = `${remind} ${form.remind_time}`;
    }
  }
  return { title: form.title, all_day: form.all_day, start, end, location: form.location, details: form.details,
           color: form.color, repeat: form.repeat, until: form.repeat === "none" ? "" : form.until, remind };
}

export const splitTags = (text) => String(text || "").split(",").map((tag) => tag.trim().replace(/^#+/, "")).filter(Boolean);
