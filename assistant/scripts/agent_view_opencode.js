// Agent View for OpenCode: installed as ~/.config/opencode/plugins/agent-view.js by Cerys's scripts/setup_agents.py; delete the
// file to remove it. It hands what OpenCode says about its sessions to agent_report.py on this computer, which sends on only the
// kind of event, the tool's name and the project folder's name (its own text says exactly what). Never a prompt or an answer.
import { spawn } from "node:child_process";
import { homedir } from "node:os";
import { join } from "node:path";

const REPORTER = join(homedir(), ".local", "share", "agent-view", "agent_report.py");
const WANTED = new Set(["session.execution.started", "session.execution.succeeded", "session.execution.interrupted", "session.execution.failed",
  "session.tool.called", "session.tool.success", "session.tool.failed", "permission.asked", "permission.replied", "session.text.started",
  "session.deleted"]);

let waiting = [], timer = null;

function send() {
  timer = null;
  const rows = waiting.splice(0, 50);
  try {
    const child = spawn("python3", ["-I", "-S", REPORTER, "hook", "opencode"], { stdio: ["pipe", "ignore", "ignore"], detached: true });
    child.on("error", () => {});
    child.stdin.on("error", () => {});
    child.stdin.end(JSON.stringify(rows));
    child.unref();
  } catch { /* Agent View is only a light: OpenCode goes on */ }
}

export default {
  id: "agent-view",
  async setup(ctx) {
    const directory = ctx.location?.directory || "";
    const mine = new Set();                       // sessions seen here: some events don't say where they belong
    const tools = new Map();                      // a call's id -> its tool: only the first event of a call names it (OpenCode 2.5)
    const stop = new AbortController();
    (async () => {
      try {
        for await (const e of ctx.event.subscribe({ signal: stop.signal })) {
          const data = e.data || {}, session = data.sessionID, call = data.id || data.callID;
          if (e.location?.directory === directory && session) mine.add(session);
          if (e.type === "session.tool.input.started" && call) {
            if (tools.size > 500) tools.clear();
            tools.set(call, data.name);
          }
          if (!WANTED.has(e.type) || !session || !mine.has(session)) continue;
          if (e.location?.directory && e.location.directory !== directory) continue;
          const tool = tools.get(call) || data.tool || "";
          if (e.type === "session.tool.success" || e.type === "session.tool.failed") tools.delete(call);
          waiting.push({ type: e.type, session, directory, tool: typeof tool === "string" ? tool : "", at: (e.created || Date.now()) / 1000,
            pid: process.pid, input: e.type === "session.tool.called" ? pick(data.input) : undefined });
          if (!timer) timer = setTimeout(send, 250);
        }
      } catch { /* the server is closing */ }
    })();
    return () => { stop.abort(); if (waiting.length) send(); };
  },
};

// Only a file's path is handed over, and only its name can go further, if the owner wants that.
function pick(input) {
  const path = input && typeof input === "object" ? input.filePath || input.file_path || input.path : "";
  return typeof path === "string" ? { path } : {};
}
