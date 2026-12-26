"use strict";

const $ = (selector) => document.querySelector(selector);
const transcript = $("#transcript");
const approvals = $("#approvals");

let stream = null;
let assistant = null;
let toolCards = [];

// -- small helpers ---------------------------------------------------------
function api(path, body, method = "POST") {
  const headers = body ? { "Content-Type": "application/json" } : {};
  return fetch(path, {
    method,
    credentials: "same-origin",
    headers,
    body: body ? JSON.stringify(body) : undefined,
  });
}

function stripMarkup(text) {
  return String(text || "").replace(/\[[^\]]*\]/g, "");
}

function scroll() {
  transcript.scrollTop = transcript.scrollHeight;
}

function setStatus(text) {
  $("#status").textContent = text;
}

function addMessage(who, text, cls) {
  const wrap = document.createElement("div");
  wrap.className = "msg" + (cls ? " " + cls : "");
  const label = document.createElement("div");
  label.className = "who";
  label.textContent = who;
  const body = document.createElement("div");
  body.className = "body";
  body.textContent = text;
  wrap.append(label, body);
  transcript.append(wrap);
  scroll();
  return body;
}

function addNotice(text, cls) {
  const el = document.createElement("div");
  el.className = "notice" + (cls ? " " + cls : "");
  el.textContent = text;
  transcript.append(el);
  scroll();
}

function addCard(title, body, cls) {
  const card = document.createElement("div");
  card.className = "card" + (cls ? " " + cls : "");
  const h = document.createElement("h3");
  h.textContent = title;
  card.append(h);
  if (body) {
    const p = document.createElement("pre");
    p.textContent = body;
    card.append(p);
  }
  approvals.prepend(card);
  return card;
}

function button(label, cls) {
  const b = document.createElement("button");
  b.type = "button";
  b.textContent = label;
  if (cls) b.className = cls;
  return b;
}

// -- login -----------------------------------------------------------------
async function check() {
  const response = await api("/api/status", null, "GET");
  if (response.ok) {
    showApp();
    connect();
    return;
  }
  showLogin();
}

function showLogin(message) {
  if (stream) {
    stream.close();
    stream = null;
  }
  $("#app").hidden = true;
  $("#login").hidden = false;
  $("#login-error").hidden = !message;
  $("#login-error").textContent = message || "";
  $("#password").focus();
}

function showApp() {
  $("#login").hidden = true;
  $("#app").hidden = false;
  $("#message").focus();
}

$("#login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  $("#login-error").hidden = true;
  const response = await api("/api/login", { password: $("#password").value });
  if (response.ok) {
    $("#password").value = "";
    showApp();
    connect();
    return;
  }
  let message = "Login failed.";
  try {
    const body = await response.json();
    message = body.error || message;
  } catch (error) {
    // keep the generic message
  }
  $("#login-error").textContent = message;
  $("#login-error").hidden = false;
});

// -- event stream ----------------------------------------------------------
function connect() {
  if (stream) stream.close();
  setStatus("connecting…");
  stream = new EventSource("/api/events");
  stream.onmessage = (message) => {
    try {
      handle(JSON.parse(message.data));
    } catch (error) {
      addNotice("Bad event from gateway", "error");
    }
  };
  stream.onerror = () => setStatus("reconnecting…");
}

function handle(event) {
  switch (event.type) {
    case "hello":
      setStatus("unlocked · " + event.username);
      break;
    case "snapshot":
      renderSession(event);
      break;
    case "user":
      addMessage("You", event.text, "user");
      assistant = null;
      break;
    case "turn_start":
      assistant = addMessage("Cerys", "");
      break;
    case "assistant_delta":
      if (!assistant) assistant = addMessage("Cerys", "");
      assistant.textContent += event.text || "";
      scroll();
      break;
    case "thinking":
    case "notice":
      addNotice(stripMarkup(event.markup || event.text || ""));
      break;
    case "tool_call": {
      const details = document.createElement("details");
      details.className = "tool";
      const summary = document.createElement("summary");
      const args = event.args || {};
      const detail = args.command || args.path || args.query || "";
      summary.textContent = "◉ " + (event.name || "tool") + (detail ? "  " + detail : "");
      const pre = document.createElement("pre");
      pre.textContent = "running…";
      details.append(summary, pre);
      transcript.append(details);
      toolCards.push(pre);
      scroll();
      break;
    }
    case "tool_result": {
      const pre = toolCards.shift();
      if (pre) pre.textContent = event.text || "(no output)";
      scroll();
      break;
    }
    case "diff": {
      const card = document.createElement("div");
      card.className = "card";
      const h = document.createElement("h3");
      h.textContent = "Diff · " + (event.path || "");
      const pre = document.createElement("pre");
      pre.textContent = event.text || "";
      const row = document.createElement("div");
      row.className = "row";
      const revert = button("Revert", "danger");
      revert.addEventListener("click", async () => {
        await api("/api/command", { type: "revert", path: event.path });
      });
      row.append(revert);
      card.append(h, pre, row);
      approvals.prepend(card);
      break;
    }
    case "error":
      addNotice(event.message || "Error", "error");
      break;
    case "done":
      assistant = null;
      $("#message").focus();
      break;
    case "subagent":
      addNotice("subagent " + event.state + " · " + (event.name || "") +
                (event.detail ? " · " + event.detail : ""));
      break;
    case "mode":
      $("#mode").textContent = event.mode || "chat";
      break;
    case "approval":
      if (!event.id) break;              // the blocking hook sends the real one
      if (event.state === "expired") {
        addNotice("Approval expired · denied");
        break;
      }
      addApproval(event);
      break;
    case "prompt":
      if (event.state === "expired") {
        addNotice("Prompt expired");
        break;
      }
      addPrompt(event);
      break;
    case "locked":
      showLogin("Session locked.");
      break;
    case "quit":
      showLogin("Session ended.");
      break;
    default:
      break;
  }
}

function renderSession(snapshot) {
  const list = $("#session");
  list.textContent = "";
  const rows = [
    ["mode", snapshot.mode],
    ["model", snapshot.model],
    ["provider", snapshot.provider],
    ["workdir", snapshot.workdir],
    ["edits", snapshot.edits],
    ["tokens", snapshot.stats ? snapshot.stats.tokens : "—"],
  ];
  for (const [key, value] of rows) {
    const dt = document.createElement("dt");
    dt.textContent = key;
    const dd = document.createElement("dd");
    dd.textContent = value === undefined || value === null ? "—" : String(value);
    list.append(dt, dd);
  }
  $("#mode").textContent = snapshot.mode || "chat";
  setStatus(
    (snapshot.model || "?") +
    (snapshot.local ? " · local" : " · cloud") +
    (snapshot.busy ? " · working" : "")
  );
}

// -- approvals and prompts -------------------------------------------------
async function resolveApproval(id, allow, card) {
  const response = await api("/api/command", { type: "approval", id, allow });
  if (!response.ok) {
    addNotice("Could not resolve the approval", "error");
    return;
  }
  card.classList.add("resolved");
  const row = card.querySelector(".row");
  if (row) row.hidden = true;
  const result = document.createElement("div");
  result.className = "result";
  result.textContent = allow ? "Approved · signed locally" : "Denied · audited";
  card.append(result);
}

function addApproval(event) {
  const card = addCard("Approval required", event.question, "approval");
  const row = document.createElement("div");
  row.className = "row";
  const deny = button("Deny", "danger");
  const allow = button("Approve", "primary");
  deny.addEventListener("click", () => resolveApproval(event.id, false, card));
  allow.addEventListener("click", () => resolveApproval(event.id, true, card));
  row.append(deny, allow);
  card.append(row);
}

function addPrompt(event) {
  const card = addCard("Input required", event.question, "prompt");
  const input = document.createElement("input");
  input.type = event.secret ? "password" : "text";
  input.autocomplete = "off";
  const submit = button("Submit", "primary");
  submit.addEventListener("click", async () => {
    const response = await api("/api/command", {
      type: "prompt", id: event.id, value: input.value,
    });
    if (!response.ok) {
      addNotice("Could not resolve the prompt", "error");
      return;
    }
    card.classList.add("resolved");
    input.disabled = true;
    submit.disabled = true;
  });
  card.append(input, submit);
  input.focus();
}

// -- composer --------------------------------------------------------------
$("#composer").addEventListener("submit", async (event) => {
  event.preventDefault();
  const text = $("#message").value.trim();
  if (!text) return;
  const response = await api("/api/command", { type: "input", text });
  if (!response.ok) {
    let message = "Could not send";
    try {
      message = (await response.json()).error || message;
    } catch (error) {
      // keep the generic message
    }
    addNotice(message, "error");
    return;
  }
  $("#message").value = "";
});

$("#mode").addEventListener("click", async () => {
  await api("/api/command", { type: "next_mode" });
});

$("#lock").addEventListener("click", async () => {
  await api("/api/lock", {});
  showLogin("Session locked.");
});

window.addEventListener("beforeunload", () => {
  if (stream) stream.close();
});

check();
