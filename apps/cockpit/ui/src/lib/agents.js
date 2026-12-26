// Words for Agent View, the same as the phone app's (Cerys's web/agents.js). Free of Svelte, so Node can test it.
export const GROUPS = [["waiting", "Needs you"], ["working", "Working"], ["quiet", "Running, says nothing"], ["idle", "Resting"], ["ended", "Finished"]];

const cap = (text) => (text ? text[0].toUpperCase() + text.slice(1) : text);

export function span(seconds) {
  const s = Math.max(0, Math.floor(seconds));
  if (s < 60) return `${s} s`;
  if (s < 3600) return `${Math.floor(s / 60)} min`;
  return s < 172800 ? `${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} min` : `${Math.floor(s / 86400)} days`;
}

export function does(a) {
  if (a.state === "ended") return "Finished";
  if (a.state === "idle") return a.doing ? cap(a.doing) : "Resting";
  if (a.state === "quiet") return a.how === "seen" ? "Running (it doesn't report what it does)" : "Nothing new for a while";
  return cap(a.doing || "working") + (a.detail ? `: ${a.detail}` : "");
}

export function meta(a) {
  const many = (n, word) => (n ? `${n} ${word}${n === 1 ? "" : "s"}` : "");
  return [a.project, many(a.tools, "step"), many(a.helpers, "helper")].filter(Boolean).join(" · ");
}

export const stepText = (s) => cap(s.doing) + (s.detail ? `: ${s.detail}` : "");

/** [[state, title, agents]], only the groups with somebody in them; the newest first. */
export function grouped(agents, device = "") {
  return GROUPS.map(([state, title]) => [state, title, agents.filter((a) => a.state === state && (!device || a.device === device)).sort((x, y) => y.seen - x.seen)])
    .filter(([, , rows]) => rows.length);
}

export function summary(info) {
  if (!info) return "Looking…";
  if (!info.available) return info.error;
  if (!info.settings.on) return "Agent View is off";
  const n = (state) => info.agents.filter((a) => a.state === state).length;
  if (!info.agents.length) return "No agent is at work on your computers";
  return [n("waiting") ? `${n("waiting")} need${n("waiting") === 1 ? "s" : ""} you` : "", `${n("working")} working`].filter(Boolean).join(", ");
}
