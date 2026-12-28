// What she did, read out of the conversation: Home's Pulse and the Repl's rail show it, and a change is drawn line by line.
// The conversation keeps her tools in groups: {type: "activity", tools: [{id, name, kind, path, status, diff, reverted}]}.
import { truncate } from "./format.js";

const ROWS = 6;

function toolRow(tool) {
  const meta = tool.reverted ? "reverted" : tool.status || "";
  if (tool.kind === "edits") return { id: tool.id, kind: "edit", text: truncate(`edited ${tool.path || "a file"}`, 88), meta };
  // The name of a file, never a command, a search or an address: Home is what others see over your shoulder.
  return { id: tool.id, kind: "tool", text: truncate(tool.path ? `${tool.name} · ${tool.path}` : tool.name || "tool", 88), meta };
}

/** Home's Pulse: that she works, what waits for you, then the newest things she did. */
export function pulseRows({ timeline = [], approvals = [], prompts = [], busy = false } = {}) {
  const rows = [];
  if (busy) rows.push({ id: "busy", kind: "cerys", text: "Cerys is working", meta: "one turn" });
  for (const approval of approvals.slice(0, 2)) rows.push({ id: `a-${approval.id}`, kind: "approval", text: "approval waiting", meta: "one use" });
  for (const prompt of prompts.slice(0, 2)) rows.push({ id: `p-${prompt.id}`, kind: "prompt", text: "input waiting", meta: "" });
  for (let i = timeline.length - 1; i >= 0 && rows.length < ROWS; i -= 1) {
    const item = timeline[i];
    if (item.type === "activity") rows.push(...[...(item.tools || [])].reverse().map(toolRow));
    else if (item.type === "notice" || item.type === "error") rows.push({ id: item.id, kind: item.type, text: truncate(item.text, 88), meta: "" });
  }
  return rows.slice(0, ROWS);
}

/** How many changes of this conversation still stand. */
export function countDiffs(timeline = []) {
  return timeline.reduce((n, item) => n + (item.type === "activity" ? (item.tools || []).filter((tool) => tool.diff).length : 0), 0);
}

/** A unified diff as [{kind: "add" | "del" | "hunk" | "head" | "", text}]. A removed line "-- x" reads "--- x" in a diff, like the name of a
 *  file: the numbers of each "@@ -1,3 +1,4 @@" say how many lines belong to it, and only what is outside of them can be a name. */
export function diffLines(text) {
  const lines = String(text || "").split("\n");
  if (lines[lines.length - 1] === "") lines.pop();
  let before = 0, after = 0;
  return lines.map((line, i) => {
    const inside = before > 0 || after > 0;
    const hunk = !inside && /^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@/.exec(line);
    if (hunk) {
      before = Number(hunk[1] ?? 1);
      after = Number(hunk[2] ?? 1);
      return { kind: "hunk", text: line };
    }
    if (!inside && ((line.startsWith("--- ") && lines[i + 1]?.startsWith("+++ ")) || (line.startsWith("+++ ") && lines[i - 1]?.startsWith("--- ")))) return { kind: "head", text: line };
    if (line.startsWith("+")) { after -= 1; return { kind: "add", text: line }; }
    if (line.startsWith("-")) { before -= 1; return { kind: "del", text: line }; }
    if (!line.startsWith("\\")) { before -= 1; after -= 1; }          // "\ No newline at end of file" counts for neither
    return { kind: "", text: line };
  });
}
