function isTauri() {
  return typeof window !== "undefined" &&
    ("__TAURI_INTERNALS__" in window || "__TAURI__" in window);
}

function randomCid() {
  if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID();
  return `${Date.now().toString(36)}-${Math.random().toString(16).slice(2)}-${Math.random().toString(16).slice(2)}`;
}
// leave a button spinning forever. Long operations run in the background and
// answer at once, so this is only a ceiling.
const REQUEST_TIMEOUT_MS = 5 * 60 * 1000;

class HttpTransport {
  constructor() {
    this.name = "http";
    this.stream = null;
    this.onEvent = null;
  }

  async status() {
    const response = await fetch("/api/status", { credentials: "same-origin" });
    if (response.status === 401) return { unlocked: false };
    if (!response.ok) throw new Error("gateway unavailable");
    return response.json();
  }

  async login(password) {
    const response = await fetch("/api/login", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password }),
    });
    let body = {};
    try { body = await response.json(); } catch (error) { /* keep empty */ }
    if (!response.ok) throw new Error(body.error || "login failed");
    return body;
  }

  connect(onEvent) {
    this.onEvent = onEvent;
    if (this.stream) this.stream.close();
    this.stream = new EventSource("/api/events");
    this.stream.onmessage = (message) => {
      try { onEvent(JSON.parse(message.data)); } catch (error) { /* ignore bad event */ }
    };
    this.stream.onerror = () => { /* EventSource reconnects */ };
  }

  async request(command) {
    const response = await fetch("/api/command", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(command),
    });
    let body = {};
    try { body = await response.json(); } catch (error) { /* keep empty */ }
    if (!response.ok) {
      if (response.status === 401 || body.error === "locked") {
        this.onEvent?.({ type: "locked" });
      }
      throw new Error(body.error || `command failed (${response.status})`);
    }
    return body;
  }

  // auto: the owner left. Long runs go on; "Lock now" stops them.
  async lock({ auto = false } = {}) {
    const response = await fetch("/api/lock", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ auto }),
    });
    return response.ok;
  }

  // Locked: stop the event stream; connect() opens a new one after login.
  disconnect() {
    this.close();
  }

  close() {
    if (this.stream) {
      this.stream.close();
      this.stream = null;
    }
  }
}

class StdioTransport {
  constructor() {
    this.name = "tauri";
    this.onEvent = null;
    this.pending = new Map();
    this.unlisten = null;
    this.ready = null;
  }

  _ensureReady() {
    if (!this.ready) {
      this.ready = this._start().catch((error) => {
        this.ready = null;
        throw error;
      });
    }
    return this.ready;
  }

  async _start() {
    const [{ invoke }, { listen }] = await Promise.all([
      import("@tauri-apps/api/core"),
      import("@tauri-apps/api/event"),
    ]);
    this.invoke = invoke;
    this.unlisten = await listen("cockpit-event", (message) => {
      const payload = message.payload || {};
      if (payload.type === "event" && payload.event) {
        if (payload.event.type === "gateway_exit") {
          this._failAll("the cockpit gateway stopped; restart the cockpit");
        }
        this.onEvent?.(payload.event);
        return;
      }
      if (payload.type === "hello") {
        this.onEvent?.({ type: "hello", ...payload });
        return;
      }
      if (payload.type === "result" || payload.type === "error") {
        const key = payload.cid ?? payload.id;
        const pending = this.pending.get(key);
        if (!pending) return;
        this.pending.delete(key);
        clearTimeout(pending.timer);
        if (payload.ok === false || payload.type === "error") {
          if (payload.error === "locked") this.onEvent?.({ type: "locked" });
          pending.reject(new Error(payload.error || "command failed"));
        } else {
          pending.resolve(payload.result ?? payload);
        }
      }
    });
  }

  _failAll(message) {
    const pending = [...this.pending.values()];
    this.pending.clear();
    for (const entry of pending) {
      clearTimeout(entry.timer);
      entry.reject(new Error(message));
    }
  }

  async status() {
    return this.request({ type: "status" });
  }

  async login(password) {
    return this.request({ type: "login", password });
  }

  connect(onEvent) {
    this.onEvent = onEvent;
  }

  async request(command) {
    await this._ensureReady();
    // `cid` correlates the reply. Never put it in `id`: that field belongs to
    // the command (a PTY session, an approval request, an entity, a dossier).
    // Overwriting it broke every keystroke, approval and dossier open in the
    // desktop shell with "not found or expired".
    const cid = randomCid();
    const promise = new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        if (this.pending.delete(cid)) {
          reject(new Error("the cockpit gateway did not answer"));
        }
      }, REQUEST_TIMEOUT_MS);
      this.pending.set(cid, { resolve, reject, timer });
    });
    try {
      await this.invoke("cockpit_command", { command: { ...command, cid } });
    } catch (error) {
      const entry = this.pending.get(cid);
      if (entry) clearTimeout(entry.timer);
      this.pending.delete(cid);
      // Tauri rejects with a plain string; keep its text visible in the UI.
      throw error instanceof Error ? error : new Error(`gateway unavailable: ${error}`);
    }
    return promise;
  }

  async lock({ auto = false } = {}) {
    await this.request({ type: "lock", auto });
    return true;
  }

  // Locked: stop handing events to the UI but keep the Tauri listener, which
  // also carries command results. Dropping it here meant the next login never
  // got its reply and the window sat on the login screen.
  disconnect() {
    this.onEvent = null;
  }

  close() {
    this.onEvent = null;
    if (this.unlisten) {
      this.unlisten();
      this.unlisten = null;
    }
    this._failAll("the cockpit closed");
  }
}

export function createTransport() {
  return isTauri() ? new StdioTransport() : new HttpTransport();
}

export { isTauri };
