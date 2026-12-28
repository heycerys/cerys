// Words for the Model tab's "Her models" page. Free of Svelte, so Node can test it.

export const THINK = [["", "Default"], ["off", "Off"], ["low", "Low"], ["medium", "Medium"], ["high", "High"]];

/** "in 24 min", "in under a minute" */
export function inMinutes(seconds) {
  return seconds < 60 ? "in under a minute" : `in ${Math.round(seconds / 60)} min`;
}

/** What her engine is doing, in one line. `left`: seconds until it unloads by itself, counted down here. */
export function memoryLine(status, left) {
  if (!status) return "";
  if (!status.answering) return `${status.runs_on && status.runs_on !== "Strata" ? status.runs_on : "Her engine"} isn't answering`;
  if (!status.loaded) return "Not in memory. It loads with her next answer";
  if (status.busy) return "In memory, and she is answering";
  return left === null || left === undefined ? "In memory" : `In memory, unloads by itself ${inMinutes(left)}`;
}

/** The sizes a context can be limited to: halves of the longest, down to 16k. */
export function contextChoices(longest) {
  const out = [];
  for (let n = longest / 2; n >= 16384; n /= 2) out.push(Math.round(n));
  return out;
}

export const contextLabel = (tokens) => `${Math.round(tokens / 1024)}k tokens`;

/** The colour of one part of a score, {right, of}: good, warn or crit. */
export const scoreTone = ({ right, of }) => (right === of ? "good" : right / of >= 0.75 ? "warn" : "crit");

/** The colour of a model's grade (model_tools.GRADES): "well", "slips" or "talks". */
export const gradeTone = (grade) => ({ well: "good", slips: "warn", talks: "crit" })[grade] || "";

/** Where a model stands: "Model 2", "In use", "In no slot". */
export function standing(m) {
  if (m.current) return m.slot ? `In use · Model ${m.slot}` : "In use";
  if (m.slot) return `Model ${m.slot}`;
  return m.unused ? "In no slot" : "";
}

/** One bar per day: the tokens she wrote, and the speed over the whole day. Oldest first. */
export function byDay(rows, days = 30) {
  const found = new Map();
  for (const r of rows) {
    const d = found.get(r.day) || { day: r.day, written: 0, ms: 0, requests: 0 };
    d.written += r.written; d.ms += r.write_ms; d.requests += r.requests;
    found.set(r.day, d);
  }
  return [...found.values()].sort((a, b) => (a.day < b.day ? -1 : 1)).slice(-days)
    .map((d) => ({ ...d, tps: d.ms ? (d.written * 1000) / d.ms : null }));
}
