// Words and form logic of the Planner's Tasks. The phone app has this very file (Cerys's web/planner-tasks.js), so both say the same.
// Free of Svelte and the DOM, so Node can test it. The brain decides what is allowed (Cerys's server/scheduled.py).
export const KINDS = [["command", "Run a command"], ["ai", "Ask Cerys"]];
export const REPEATS = [["once", "Once"], ["hourly", "Every hour"], ["daily", "Every day"], ["weekday", "Every weekday (Mon–Fri)"], ["weekly", "Every week"]];
export const WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"].map((name, i) => [String(i), name]);
export const NOTIFY = [["on_fail", "Only when it fails"], ["always", "After every run"], ["never", "Never"]];
export const LIMITS = [["60", "1 minute"], ["300", "5 minutes"], ["900", "15 minutes"], ["1800", "30 minutes"], ["3600", "1 hour"]];

const pad = (n) => String(n).padStart(2, "0");
const dayOf = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
const isTime = (value) => /^([01]\d|2[0-3]):[0-5]\d$/.test(value);

/** "today 8:00 AM", "tomorrow 8:00 AM", "Thu, Dec 31, 8:00 AM"; seconds in, in this device's own time. */
export function moment(seconds, now = Date.now(), locale) {
  const at = new Date(seconds * 1000);
  const time = at.toLocaleTimeString(locale, { hour: "numeric", minute: "2-digit" });
  const near = [[0, "today"], [1, "tomorrow"], [-1, "yesterday"]].find(([days]) => {
    const day = new Date(now);
    day.setDate(day.getDate() + days);
    return dayOf(day) === dayOf(at);
  });
  return `${near ? near[1] : `${at.toLocaleDateString(locale, { weekday: "short", month: "short", day: "numeric" })},`} ${time}`;
}

/** What a task is up to: [state, words]. States: run, ask, wait, next, idle, off. */
export function state(task, on, now = Date.now(), locale) {
  if (task.running) return ["run", "Running now"];
  if (task.needs_approval) return ["ask", "Waits for your approval"];
  if (!task.enabled) return ["off", task.schedule.repeat === "once" && task.last_run ? "Done" : "Paused"];
  if (!on) return ["idle", "On, but all tasks are switched off"];
  if (task.waiting) return ["wait", task.kind === "ai" ? "Due, waiting for the GPU" : "Due, waiting for its turn"];
  return ["next", task.next_run ? `Next: ${moment(task.next_run, now, locale)}` : "Not planned"];
}

/** How the last run went: [good | bad | none, words]. */
export function last(task, now = Date.now(), locale) {
  const word = { ok: "Worked", error: "Failed", skipped: "Skipped" }[task.last_status];
  if (!word || !task.last_run) return ["none", "Hasn't run yet"];
  return [{ ok: "good", error: "bad" }[task.last_status] || "none", `${word} ${moment(task.last_run, now, locale)}`];
}

export function summary(info) {
  if (!info) return "Looking…";
  if (!info.available) return info.error;
  const asks = info.tasks.filter((t) => t.needs_approval).length;
  const active = info.tasks.filter((t) => t.enabled).length;
  if (!info.tasks.length) return "No tasks yet";
  return [info.on ? `${active} on` : "All switched off: nothing runs by itself", asks ? `${asks} need${asks === 1 ? "s" : ""} your approval` : ""].filter(Boolean).join(", ");
}

/** What a task may do that needs its own yes: "It can delete files (rm) and can send data out (curl)." */
export const riskText = (task) => `It ${task.risks.join(" and ")}, with nobody there to see it.`;

export function newForm(now = new Date()) {
  const next = new Date(now.getTime() + 3600_000);
  return { id: null, name: "", kind: "command", repeat: "daily", time: "08:00", minute: "0", weekday: "0", day: dayOf(next), at: `${pad(next.getHours())}:00`,
           command: "", cwd: "", prompt: "", catch_up: true, notify: "", timeout_s: "300" };
}

export function toForm(task) {
  const s = task.schedule;
  const at = s.repeat === "once" ? new Date(s.at * 1000) : null;
  return { ...newForm(), id: task.id, name: task.name, kind: task.kind, repeat: s.repeat, time: s.time || "08:00", minute: String(s.minute ?? 0),
           weekday: String(s.weekday ?? 0), ...(at ? { day: dayOf(at), at: `${pad(at.getHours())}:${pad(at.getMinutes())}` } : {}),
           command: task.command || "", cwd: task.cwd || "", prompt: task.prompt || "", catch_up: task.catch_up, notify: task.notify, timeout_s: String(task.timeout_s) };
}

/** Nothing chosen: a command only speaks up when it fails, an answer of hers is there to be read. */
export const notifyOf = (form) => form.notify || (form.kind === "ai" ? "always" : "on_fail");

/** The form as the brain takes it, or a thrown message for the person filling it in. */
export function fromForm(form) {
  if (!form.name.trim()) throw new Error("Give the task a name");
  if (form.kind === "command" && !form.command.trim()) throw new Error("Write the command to run");
  if (form.kind === "ai" && !form.prompt.trim()) throw new Error("Write what she should do");
  const schedule = { repeat: form.repeat };
  if (form.repeat === "once") {
    const at = new Date(`${form.day}T${form.at}`);
    if (!isTime(form.at) || Number.isNaN(at.getTime())) throw new Error("Choose a date and a time");
    if (at.getTime() <= Date.now()) throw new Error("That time has already passed");
    schedule.at = at.toISOString();              // exact, also when this device is in another time zone
  } else if (form.repeat === "hourly") {
    const minute = Number(form.minute);
    if (form.minute === "" || !Number.isInteger(minute) || minute < 0 || minute > 59) throw new Error("The minute is a number from 0 to 59");
    schedule.minute = minute;
  } else {
    if (!isTime(form.time)) throw new Error("The time should look like 08:00");
    schedule.time = form.time;
    if (form.repeat === "weekly") schedule.weekday = Number(form.weekday);
  }
  return { name: form.name.trim(), kind: form.kind, schedule, catch_up: !!form.catch_up, notify: notifyOf(form), timeout_s: Number(form.timeout_s),
           ...(form.kind === "command" ? { command: form.command.trim(), cwd: form.cwd.trim() } : { prompt: form.prompt.trim() }) };
}
