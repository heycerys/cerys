// Words for Cerys's models, shared by Settings and the Model tab's dropdown. Free of Svelte, so Node can test it.

export function modelSize(bytes) {
  return bytes > 0 ? `${Math.max(1, Math.round(bytes / 2 ** 30))} GB` : "";
}

/** Every state a model can have, in plain words. Only "ready" can be picked. */
export const STATES = {
  ready: "Ready", can_use: "Can be used", not_set_up: "Needs setup", needs_llamacpp: "Needs llama.cpp", unsupported: "Can't run", missing: "Files missing",
  unknown: "Unknown", unusable: "Can't use", failed: "Didn't work", empty: "Empty", no_key: "Key missing", too_big: "Too big",
  small_window: "Window too small", not_running: "Not running",
};

const FITS = { card: "Fits on the graphics card", partly: "Fits only partly, so slower", memory: "Without a graphics card, so slow", too_big: "Too big" };

/** Whether it fits this computer, in a few words. It is an estimate, and whatever shows it says so. */
export const fitWord = (model) => FITS[model.fit] || "";

/** The programs here that can run it now, the best one first: [{runner, title}]. */
export function usableOn(model) {
  const rows = (model.runs_on || []).filter((r) => r.ok && r.runner !== "strata");
  return rows.sort((a, b) => (b.runner === model.best) - (a.runner === model.best));
}

/** A click is enough: Ollama or llama.cpp can run it, or Strata has set it up and it is in none of her slots. */
export const oneClick = (model) => model.status === "can_use" || (model.kind === "strata" && model.status === "ready" && !model.slot && !model.active);

/** What the question before that click says. `how`: the program that runs it. */
export function useQuestion(model, how) {
  const kept = "If it doesn't work, she keeps the model she has.";
  if (model.kind !== "strata") {
    return `Use ${model.title}?\n\n${how} loads it, and it is tested with a few fixed questions. Then Cerys uses it everywhere, also on your phone. ${kept}`;
  }
  return `Use ${model.title}?\n\n${model.first ? `${model.first} Then ` : ""}Cerys uses it everywhere, also on your phone. ${model.first ? kept : "Her next answer waits for the model to load."}`;
}

/** "Ollama, llama.cpp", with what Strata needs. */
export function runsOn(model) {
  if (model.kind === "strata") return `Strata ${model.strata || ""}`.trim();
  return (model.runs_on || []).map((r) => (r.runner === "strata" ? "Strata, once set up" : r.ok ? r.title : `${r.title} (not running)`)).join(", ");
}

/** Why a model can't be picked, in a few words; "" when it can. `slot` is the slot being changed. */
export function blockedReason(model, slot) {
  if (model.status !== "ready") {
    return STATES[model.status]?.toLowerCase() || "can't run";
  }
  return model.slot && model.slot !== slot ? `already Model ${model.slot}` : "";
}

/** One line of a dropdown: "Name · 55 GB", with the reason when it can't be chosen. */
export function modelOption(model, slot) {
  return [model.title, model.remote ? "leaves this computer" : modelSize(model.size_bytes), model.runner ? model.where : "",
    model.tools === "no" ? "only talks" : "", blockedReason(model, slot)].filter(Boolean).join(" · ");
}

/** Sends a command that may switch her. If the model runs somewhere else, asks first, every time. False: the owner said no. */
export async function withConsent(send, request, ask = (text) => window.confirm(text)) {
  const answer = await send(request);
  if (!answer?.needs_consent) return answer;
  if (!ask(`${answer.needs_consent}\n\nMake it active?`)) return false;
  return send({ ...request, agreed: true });
}

/** "Model 2 · Name", as the Model tab lists the slots. */
export function slotOption(row) {
  const why = row.status === "ready" ? "" : blockedReason(row);
  return [`Model ${row.number}`, row.status === "empty" ? "" : row.title, row.remote ? "leaves this computer" : "", why].filter(Boolean).join(" · ");
}
