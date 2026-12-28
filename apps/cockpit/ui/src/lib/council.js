// The council in session, as the Think Tank's page keeps it (CouncilView.svelte): what the app says, and its events one by one.

/** No council. */
export function idleLive() {
  return { running: false, council_id: null, motion: "", idea_id: null, status: "", seats: [], rounds: 0,
    phase: "", round: 0, phase_label: "", paused: false, ending: "", lines: [], current: null, usage: {},
    verdict: null, notes: [], error: "", warning: "", started_at: null, log: [] };
}

/** What the app says about a council, with every field there. */
export function normalizeLive(raw) {
  const base = idleLive();
  if (!raw || typeof raw !== "object") return base;
  return {
    ...base, ...raw,
    lines: Array.isArray(raw.lines) ? raw.lines : [],
    seats: Array.isArray(raw.seats) ? raw.seats : [],
    notes: Array.isArray(raw.notes) ? raw.notes : [],
    log: Array.isArray(raw.log) ? raw.log : [],
    usage: raw.usage && typeof raw.usage === "object" ? raw.usage : {},
  };
}

/** The page's council and a newer answer about it as one. The answer can be late: about a council that `putAway` cleared from the page, or
 *  about the one before while the next is in session. Then the page stays as it is. */
export function mergeLive(prev, next, putAway = null) {
  const incoming = normalizeLive(next);
  if (incoming.council_id && !incoming.running && (incoming.council_id === putAway || isAboutAnother(prev, incoming))) return prev || idleLive();
  if (!prev || !prev.council_id || !incoming.council_id || prev.council_id !== incoming.council_id) {
    return incoming;
  }
  const bySeq = new Map();
  for (const line of prev.lines || []) bySeq.set(line.seq, line);
  for (const line of incoming.lines || []) bySeq.set(line.seq, line);
  const lines = [...bySeq.values()].sort((a, b) => (a.seq || 0) - (b.seq || 0));
  let current = incoming.current || null;
  if (prev.current && (!current || prev.current.seq === current.seq)) {
    if (!current || (prev.current.text || "").length > (current.text || "").length) current = prev.current;
  }
  const out = { ...incoming, lines, current };
  const prevDone = !prev.running && prev.status && prev.status !== "running";
  const nextLive = incoming.running || incoming.status === "running";
  if (prevDone && nextLive) {
    out.running = false;
    out.status = prev.status;
  }
  return out;
}

/** Whether this is about another council than the one in session on the page. */
export function isAboutAnother(live, about) {
  return !!live?.running && !!about?.council_id && about.council_id !== live.council_id;
}

/** A council has begun: nothing of the one before stays, above all not its "stopping". */
export function beginLive(live, ev) {
  const same = !!live?.council_id && live.council_id === ev.council_id;
  const base = same || (live?.running && !live.council_id) ? normalizeLive(live) : idleLive();
  return { ...base, council_id: ev.council_id || base.council_id, motion: ev.motion || base.motion || live?.motion || "", idea_id: ev.idea_id ?? base.idea_id, seats: ev.seats || [],
    rounds: ev.rounds || base.rounds, warning: ev.warning || "", usage: ev.usage || base.usage, started_at: ev.started_at || base.started_at, running: true, status: "running" };
}
