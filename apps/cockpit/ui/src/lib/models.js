// Words for Cerys's models, shared by Settings and the Model tab's dropdown. Free of Svelte, so Node can test it.

export function modelSize(bytes) {
  return bytes > 0 ? `${Math.max(1, Math.round(bytes / 2 ** 30))} GB` : "";
}

/** Every state a model can have, in plain words. Only "ready" can be picked. */
export const STATES = {
  ready: "Ready", not_set_up: "Needs setup", needs_llamacpp: "Needs llama.cpp", unsupported: "Can't run", missing: "Files missing",
  unknown: "Unknown", unusable: "Can't use", failed: "Didn't work", empty: "Empty", no_key: "Key missing",
};

/** Why a model can't be picked, in a few words; "" when it can. `slot` is the slot being changed. */
export function blockedReason(model, slot) {
  if (model.status !== "ready") {
    return STATES[model.status]?.toLowerCase() || "can't run";
  }
  return model.slot && model.slot !== slot ? `already Model ${model.slot}` : "";
}

/** One line of a dropdown: "Name · 55 GB", with the reason when it can't be chosen. */
export function modelOption(model, slot) {
  return [model.title, model.remote ? "leaves this computer" : modelSize(model.size_bytes), blockedReason(model, slot)].filter(Boolean).join(" · ");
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
