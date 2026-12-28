// What the Settings page and its rail share. A new section is one entry here and one branch in SettingsView.

export const SETTINGS_SECTIONS = [
  ["general", "◆", "General"],
  ["models", "▣", "Models"],
  ["cerys", "◉", "Cerys"],
  ["freedom", "◐", "How free she is"],
  ["skills", "✦", "Skills"],
  ["mcp", "⧉", "MCP servers"],
  ["notifications", "◷", "Notifications"],
  ["telegram", "➤", "Telegram"],
  ["privacy", "◈", "Privacy and security"],
  ["keys", "◇", "Keys"],
  ["shortcuts", "⌘", "Shortcuts"],
  ["about", "◎", "About"],
];

export const THEMES = [
  ["moonsilk", "Moonsilk"], ["graphite", "Graphite"], ["parchment", "Parchment"], ["widow", "Widow"],
];

export const START_TABS = [
  ["home", "Home"], ["brain", "Brain"], ["thinktank", "Think Tank"], ["model", "Model"], ["planner", "Planner"],
  ["agents", "Agents"],
  ["editor", "Editor"], ["cerys", "Repl"],
];

export const THINK_LABELS = { off: "Off", low: "Low", medium: "Medium", high: "High" };

// App.svelte's onKey is what really answers these; keep the two together.
export const SHORTCUTS = [
  ["Everywhere", [
    ["Ctrl+K", "Command palette"], ["Ctrl+,", "Settings"], ["Ctrl+L", "Lock Cerys Desktop"], ["F11", "Fullscreen"],
    ["F1", "Ask Cerys for help"], ["Right-click", "What you can do with the thing under the pointer"],
  ]],
  ["Repl", [
    ["/", "Commands and skills"], ["@", "A file for her to read"], ["!", "Run a command yourself; she sees the result"], ["Ctrl+V", "Also pastes a picture"],
    ["Shift+Tab", "Next mode"], ["Y or Enter", "Allow the request on screen"], ["N or Esc", "Refuse it"],
  ]],
  ["Editor", [
    ["Ctrl+S", "Save"], ["Ctrl+P", "Go to a file"], ["Ctrl+Shift+F", "Search the project"], ["Ctrl+Shift+M", "Markdown as a page, CSV as a table"], ["Ctrl+/", "Make a line a comment"], ["Ctrl+B", "Sidebar"],
    ["Ctrl+`", "Terminal"],
  ]],
  ["Brain", [
    ["Space", "Start talking, or interrupt her"], ["M", "Mute the microphone"], ["Esc", "End voice mode"],
  ]],
  ["Side answer (/btw)", [["C", "Copy it"], ["Esc", "Close it"]]],
];

// How her Telegram stands, in a sentence (the phone app and /telegram say the same).
export function telegramState(s) {
  const bot = `@${s.bot}`;
  const text = {
    no_bot: "Not set up. Nothing talks to Telegram.",
    off: `Switched off. Her bot is ${bot}.`,
    unpaired: `${bot} is ready. Pair your account, so that she listens to you and to nobody else.`,
    pairing: `${bot} is waiting for you to press Start.`,
    connecting: `Connecting as ${bot}…`,
    connected: `Connected as ${bot}, for your account only.`,
    error: `${bot}: ${s.error}.`,
  }[s.state] || s.state;
  return text + (s.strangers ? ` ${s.strangers} message${s.strangers === 1 ? "" : "s"} from other people ignored.` : "");
}
