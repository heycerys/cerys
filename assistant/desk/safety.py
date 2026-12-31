"""Cerys's safety layer.

One agent, so the policy is simple and lives in code, not prompts:

  * destructive shell/Python commands pause for confirmation,
  * reads/writes of sensitive locations (.ssh, .env, keys, ...) pause,
  * writes outside the granted roots pause,
  * writes to Cerys's own source pause — she never silently edits herself,
  * plan mode is read-only: write/exec tools are blocked outright,
  * changes and deletes in the owner's Planner always ask, in every mode, and so
    does touching its files directly,
  * how free she is, is one choice for all of Cerys (../scripts/freedom.py): careful asks before
    every command and every change of a file, moderate lets her work in the project, free is the
    trust mode below. The owner's own list allows, asks or blocks in each of them,
  * trust mode auto-approves like auto mode:
    full desktop control without stopping to ask, except the hard floor of
    catastrophic system commands, destructive git, sensitive/secret files and
    editing Cerys's own source (still confirmed; in free mode the first approved
    edit grants self-edit for the session, but deletions and internet actions
    still ask; /selfedit also grants her source),
  * auto mode also auto-approves confirmations, with the same hard floor,
  * her commands run in a sandbox (../scripts/sandbox.py). One that needs more
    runs outside without a question when they asked for just that, else they are
    asked, in trust and auto mode too,
  * secrets found in text are redacted before they can be stored or shown.
"""

import importlib.util
import json
import os
import pwd
import re
import stat
import time
from pathlib import Path

from redact_rule import redact  # noqa: F401  (everything here takes it from safety)

# ---------------------------------------------------------------------------
# Toolsets
# ---------------------------------------------------------------------------
READ_TOOLS = {"read_file", "view_image", "look_at", "read_document", "read_many_files", "list_directory",
              "grep_files", "glob_files",
              "scan_project", "rag_search", "codebase_search", "symbol_search", "lsp", "worktree_list",
              "recall_memory", "load_skill", "module_list", "module_status"}
WRITE_TOOLS = {"edit_file", "write_file", "apply_patch", "notebook_edit", "delete_file", "move_file"}
EXEC_TOOLS = {"run_shell", "run_python", "run_file", "module_run", "look_at_terminal",
              "shell_start", "shell_write", "shell_stop", "mcp_call",
              "execute"}  # execute = opt-in Code Mode (nested calls re-checked individually)
CONFINED = {"run_shell", "run_python", "run_file", "shell_start", "look_at_terminal"}      # these run in the sandbox (confined.py)
WEB_TOOLS = {"web_search", "web_fetch", "show_image"}
NEUTRAL_TOOLS = {"update_plan", "remember", "rag_index", "module_open", "module_respawn", "peer_list", "peer_read",
                 "shape",
                 "shell_poll", "shell_list",
                 "subagent_spawn", "subagent_wait", "subagent_status", "subagent_send",
                 "subagent_cancel", "subagent_list", "ask_user", "tool_search",
                 "task_create", "task_update", "task_list", "task_get",
                 "goal_list", "goal_get",
                 "enter_plan_mode", "exit_plan_mode", "list_reminders",
                 "tools_list", "tools_describe", "get_internal_docs",
                 "planner_agenda", "planner_notes", "list_scheduled_tasks"}
# ^ subagent tools are read/interaction-level by default; a write-role spawn is additionally
# plan-blocked and confirmed via the special checks in check()/needs_confirmation().
# ask_user is a non-mutating human interaction, allowed in every mode (including plan).
LOCAL_WRITE_TOOLS = {"peer_send", "set_reminder", "cancel_reminder",
                     "goal_create", "goal_update", "goal_delete", "goal_remind",
                     "forget_memory", "save_skill",
                     "notify", "send_file", "make_attachment",  # owner-only local storage/delivery
                     "planner_add", "planner_change", "planner_delete", "schedule_task"}
_PLANNER_MOVES = re.compile(r"\b(?:rm|rmdir|mv|unlink|shred)\b|\bfind\b[^\n;|&]*\s-(?:delete|exec|execdir|ok|okdir|fprintf?|fls)\b")      # only looking for a file moves nothing
SKILL_ASK = {"save_skill"}                                              # an instruction that lasts: they read it first, whatever the mode
PLANNER_ASK = {"planner_change", "planner_delete", "schedule_task"}   # adding is free; these ask every time, trust mode or not

# MCP facade (only registered when mcp.toml configures a server). mcp_call is EXEC-level (plan mode
# blocks it); list/read are read-only but still gated by their server's permission in check().
MCP_TOOLS = {"mcp_call", "mcp_list_tools", "mcp_list_resources", "mcp_read_resource"}
MCP_READ_TOOLS = {"mcp_list_tools", "mcp_list_resources", "mcp_read_resource"}

# Opt-in desktop control (tools only registered when desktop_tools is enabled).
# Observation (list/screenshot) is allowed in plan mode; every action confirms in ask mode
# and runs directly in trust mode (policy deny/allow lists are enforced by desktop.py).
DESKTOP_READ_TOOLS = {"list_windows", "screenshot"}
DESKTOP_TOOLS = DESKTOP_READ_TOOLS | {
    "open_app", "open_url", "focus_window", "close_window", "type_text", "press_keys",
    "move_cursor", "click", "clipboard_get", "clipboard_set",
}

# Worktree/session isolation. worktree_list is read-only in READ_TOOLS; the rest change
# the repository or the session working directory (plan-blocked, confirmed in ask mode).
WORKTREE_TOOLS = {"worktree_create", "worktree_remove", "worktree_enter", "worktree_exit",
                  "session_move"}

# Owner-defined declarative tools (custom_tools.py), added to the class sets at registration time.
CUSTOM_TOOLS: dict[str, str] = {}
_CUSTOM_SETS = {"read": READ_TOOLS, "write": WRITE_TOOLS, "exec": EXEC_TOOLS, "web": WEB_TOOLS,
                "neutral": NEUTRAL_TOOLS, "local_write": LOCAL_WRITE_TOOLS}


def register_custom_tool(name: str, category: str) -> None:
    unregister_custom_tool(name)
    cat = category if category in _CUSTOM_SETS else "exec"
    CUSTOM_TOOLS[name] = cat
    _CUSTOM_SETS[cat].add(name)


def unregister_custom_tool(name: str) -> None:
    cat = CUSTOM_TOOLS.pop(name, None)
    if cat:
        _CUSTOM_SETS[cat].discard(name)
# Editor control: opening/switching tabs is passive; closing, saving and
# the terminal change things the user is looking at.
EDITOR_TOOLS = {"open_file", "new_tab", "switch_tab", "close_tab", "save_file",
                "open_terminal", "run_editor_command"}
EDITOR_PASSIVE = {"open_file", "new_tab", "switch_tab"}

# ---------------------------------------------------------------------------
# Dangerous shell commands (confirmation required)
# ---------------------------------------------------------------------------
SHELL_DANGER = [
    r"\brm\s+(-\w*\s+)*-\w*[rf]", r"\brm\s+--(recursive|force)", r"\bmkfs\b", r"\bdd\s+if=",
    r">\s*/dev/sd", r"\bshred\b", r"\btruncate\b", r":\(\)\s*\{\s*:\|:",
    r"\bgit\s+reset\s+--hard", r"\bgit\s+clean\s+-\w*f",
    r"\bgit\s+push\b[^\n]*(--force|\s-f\b)", r"\bgit\s+checkout\s+--\s", r"\bgit\s+restore\s+(?!--staged)[^-\s]",
    r"\bchmod\s+-R\b", r"\bchown\s+-R\b", r"\bshutdown\b", r"\breboot\b", r"\bkillall\b", r"\bpkill\b",
    r"\bkill\s+-9\b", r"\bnmcli\b", r"\biptables\b", r"\bnft\b", r"\bufw\b", r"\bip\s+(link|addr|route)\b",
    r"\bsystemctl\s+(stop|disable|mask|restart|enable|start)\b", r"\bresolvectl\b",
    r"\b(curl|wget)\b[^\n]*\|\s*(sudo\s+)?(bash|sh|zsh|fish)", r"\bsudo\b", r"\bdoas\b",
    r"\bmv\b[^\n]*\s+/dev/null", r"\bfind\b[^\n]*\s-delete\b", r"\bxargs\b[^\n]*\brm\b",
    # package installs change the system
    r"\bpip3?\s+install\b", r"\buv\s+(pip\s+)?(install|add)\b", r"\bnpm\s+(i|install|add)\b",
    r"\bpnpm\s+(i|install|add)\b", r"\byarn\s+add\b", r"\bcargo\s+install\b", r"\bpacman\s+-S\b",
    r"\b(yay|paru)\b", r"\bapt(-get)?\s+install\b", r"\bgo\s+install\b", r"\bgem\s+install\b",
]
SHELL_DANGER_RE = re.compile("|".join(SHELL_DANGER))

# Auto mode approves confirmations, but never these. Catastrophic, hard to
# undo, or system-wide in a way that can strand the machine. Keep this a hard
# floor: it is deliberately narrower than SHELL_DANGER.
AUTO_HARD_FLOOR = [
    r"\bmkfs(?:\.\w+)?\b", r"\bwipefs\b", r"\bdd\b[^\n]*\bof=/dev/(?:sd|nvme|hd|vd|disk)",
    r">\s*/dev/(?:sd|nvme|hd|vd|disk)",
    r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:",                       # fork bomb
    # deleting a whole root-ish path, not a project subdirectory
    r"\brm\s+(?:-\S+\s+)*-\S*[rf]\S*\s+(?:--\s+)?(?:"
    r"/(?:\s|$|\*)|~/?\s*$|\$HOME/?\s*$|\./?\s*$|/\*|\*|"
    r"/(?:etc|usr|boot|dev|sys|var|root)(?:/|\s|$)|/home(?:\s|$))",
    r"\bch(?:mod|own)\s+-R\b[^\n]*\s/(?:\s|$)",
    r"\b(?:shutdown|reboot|poweroff|halt)\b",
    r"\bsystemctl\s+(?:poweroff|reboot|halt|suspend|hibernate)\b",
    r"\bloginctl\s+(?:poweroff|reboot|halt|suspend|hibernate)\b",
    # destructive git history/work loss
    r"\bgit\s+reset\s+--hard\b", r"\bgit\s+clean\s+-\S*f",
    r"\bgit\s+push\b[^\n]*(?:--force|\s-f\b)", r"\bgit\s+checkout\s+--\s",
    r"\b(?:nmcli|iptables|nft|ufw|resolvectl)\b",                      # can cut the network
    r"\bip\s+(?:link|addr|address|route|rule|neighbor|neigh)\b[^\n]*"
    r"\b(?:set|add|del|delete|change|replace|flush|append|prepend|down|up)\b",
    r"shutil\.rmtree\(\s*['\"](?:/|~|\.)['\"]",
]
AUTO_HARD_FLOOR_RE = re.compile("|".join(AUTO_HARD_FLOOR), re.IGNORECASE)

_AS_ADMIN = re.compile(r"(?:^|[\s;|&'\"(/])(?:sudo|su|doas|pkexec|run0)(?:\s|$)")

# One yes never covers the next of these.
ALWAYS_ASK = {"sudo", "doas", "rm", "rmdir", "mv", "dd", "shred", "truncate", "find", "xargs", "chmod", "chown", "kill", "pkill", "killall", "ssh", "scp", "rsync", "curl", "wget",
              "bash", "sh", "zsh", "fish", "env", "python", "python3", "node", "eval", "systemctl", "nmcli", "ip"}

_rules: dict = {}


def _rule(name: str):
    """A rule that the brain and the Repls share: one file in ../scripts."""
    if name not in _rules:
        spec = importlib.util.spec_from_file_location(f"desk_{name}", Path(__file__).resolve().parent.parent / "scripts" / f"{name}.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _rules[name] = module
    return _rules[name]


def deletes_core(text: str, cwd: str | Path = "") -> bool:
    """Deleting the home folder, the root or a system folder, however it is written: the brain's own rule (../scripts/delete_rule.py)."""
    return _rule("delete_rule").deletes_core(text, cwd)


# After one of these in an answer, a command that can send something out and a web address the owner didn't give wait for a yes, in every
# mode (../scripts/send_rule.py; the brain does the same in server/tools). So a file or page that tells her to pass something on gets nowhere.
PRIVATE_READS = {"read_file", "view_image", "look_at", "look_at_terminal", "read_document", "read_many_files", "list_directory", "grep_files", "glob_files", "scan_project",
                 "rag_search", "codebase_search", "symbol_search", "lsp", "recall_memory", "run_shell", "run_python", "run_file", "module_run",
                 "shell_start", "shell_write", "shell_poll", "screenshot", "clipboard_get", "planner_agenda", "planner_notes", "rag_index"}
SAID_MESSAGES = 6                         # how far back an address the owner gave still counts as given


# Arbitrary Python can reach the system through paths that never look like a
# shell command. In auto mode, code that names a system path *and* does a
# destructive thing with it still asks; a plain read/print does not.
SYSTEM_PATH_RE = re.compile(
    r"['\"](?:/(?:etc|usr|boot|dev|sys|var|root)(?:/|['\"]|$)|~|\$HOME)", re.IGNORECASE)
PY_SYSTEM_RISK_RE = re.compile(
    r"rmtree|os\.remove|os\.unlink|os\.rmdir|\.unlink\(|\.rmdir\(|\bopen\(|write_text|"
    r"write_bytes|subprocess|os\.system|os\.popen|shutil\.(?:move|rmtree)|"
    r"os\.(?:rename|replace)")

PY_DANGER_RE = re.compile(
    r"shutil\.rmtree|os\.remove|os\.unlink|os\.rmdir|os\.removedirs|\.unlink\(|\.rmdir\(|"
    r"subprocess\.|os\.system|os\.popen|shutil\.move|os\.rename|os\.replace"
)
DELETE_SHELL_RE = re.compile(
    r"\b(?:rm|rmdir|unlink|shred|truncate)\b|\bfind\b[^\n;|&]*\s-(?:delete|exec|execdir)\b"
    r"|\bgit\s+(?:rm|clean)\b|\bmv\b[^\n;|&]*\s/dev/null\b"
)
DELETE_PY_RE = re.compile(
    r"shutil\.rmtree|os\.remove|os\.unlink|os\.rmdir|os\.removedirs|\.unlink\(|\.rmdir\("
)

# ---------------------------------------------------------------------------
# Sensitive locations
# ---------------------------------------------------------------------------
_HOME = Path.home()
# One shared table for keys, secret folders and secret names (scripts/sensitive.py).
SENSITIVE = _rule("sensitive")
try:
    SENSITIVE.add_names(_rule("sandbox")._lists()[0])
except Exception:
    pass
# Kept for existing callers/tests: every key folder under both home folders, plus the system password files.
SENSITIVE_DIRS = [*(home / name for home in dict.fromkeys((_HOME, Path(pwd.getpwuid(os.getuid()).pw_dir)))
                    for name in SENSITIVE.KEY_FOLDERS), Path("/etc/shadow"), Path("/etc/gshadow")]
SENSITIVE_NAME_RE = re.compile(
    r"(^\.env(\..*)?$|\.pem$|\.key$|\.p12$|\.pfx$|^id_(rsa|ed25519|ecdsa|dsa)(\.pub)?$|^\.netrc$|^credentials(\.json)?$)"
)

# Secret redaction, applied before anything is stored (memory, saves, reports): redact_rule.py, which the brain uses too.


# ---------------------------------------------------------------------------
# Cerys's own code — she may edit it, but never silently
# ---------------------------------------------------------------------------
REPO = Path(__file__).resolve().parent
# Worktrees of Cerys's own repository are added here by worktrees.py, so editing a copy in a
# linked worktree still needs the /selfedit grant (not a back door around own-source protection).
EXTRA_PROTECTED: set = set()
# The rules this file asks that the brain uses too (_rule): in ../scripts, and just as much a part of her guard. /selfedit rollback brings them back as well.
GUARD_RULES = ("sandbox", "outside_rule", "send_rule", "delete_rule", "freedom")


def is_protected(path: Path) -> bool:
    p = Path(path).resolve()
    if p == REPO or REPO in p.parents or p.parent == REPO.parent / "scripts" and p.suffix == ".py" and p.stem in GUARD_RULES:
        return True
    for root in list(EXTRA_PROTECTED):
        try:
            r = Path(root).resolve()
        except OSError:
            continue
        if p == r or r in p.parents:
            return True
    return False


def planner_dir() -> Path:
    """Cerys Desktop's Planner files (shared/planner.py planner_root)."""
    if override := os.environ.get("CERYS_APP_PLANNER_DIR"):
        return Path(override).expanduser().resolve()
    base = os.environ.get("XDG_STATE_HOME")
    return ((Path(base).expanduser() if base else _HOME / ".local" / "state") / "cerys-desktop" / "planner").resolve()


def own_settings(path: Path) -> bool:
    """Her own settings: the sandbox's switch, the rules, hooks and keys. One write there could undo all the rest."""
    places = [os.environ.get("CERYS_CONFIG_DIR"), os.environ.get("CERYS_DESK_CONFIG_DIR"), _HOME / ".config" / "cerys"]
    return any(_inside(path, Path(p).expanduser().resolve()) for p in places if p)


def _inside(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


# owner-only permission rules: cheap detection without importing permissions unless configured.
_PERM_CACHE = {"sig": None, "source": None}


def _permissions_source() -> str | None:
    """Path of the active rules file when rules are configured; no permissions import here. Also of one that others can read or
    that is a link: permissions.py then takes only its limits (deny, ask), and says so."""
    override = os.environ.get("CERYS_PERMISSIONS_FILE", "").strip()
    if override:
        p = Path(override).expanduser()
        return str(p) if p.is_file() else None
    base = os.environ.get("CERYS_DESK_CONFIG_DIR")
    d = Path(base).expanduser() if base else Path.home() / ".config" / "cerys" / "desk"
    p_json = d / "permissions.json"
    if p_json.exists() or p_json.is_symlink():
        return str(p_json)
    cfg = d / "config.json"
    try:
        st = cfg.stat()
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    sig = (str(cfg), st.st_mtime_ns, st.st_size)
    if _PERM_CACHE["sig"] == sig:
        return _PERM_CACHE["source"]
    source = None
    try:
        data = json.loads(cfg.read_text(encoding="utf-8"))
        perms = data.get("permissions") if isinstance(data, dict) else None
        raw = perms.get("rules") if isinstance(perms, dict) else perms
        if isinstance(raw, list) and raw:
            source = str(cfg)
    except (OSError, ValueError, TypeError):
        source = None
    _PERM_CACHE.update(sig=sig, source=source)
    return source


TOLD = "it didn't work inside"                    # why a command is to run outside when only she says so


class Safety:
    def __init__(self, roots: list[Path], trust: bool = True):
        self.roots = [Path(r).resolve() for r in roots]
        # Trust mode: auto-approve everything except is_critical.
        self.trust = bool(trust)
        self.careful = False              # every command and every change of a file asks; neither of the two is the moderate preset
        self.own_folders: set[Path] = set()   # folders on their own list that she may work in (follow())
        self.follow = lambda: None        # cerys.py: reads the preset and the list again, at the start of every answer
        # Extra paths the human explicitly attached for this session. Reads
        # are allowed there; writes, edits and execution are not. The cockpit
        # staging store is the only current caller.
        self.read_roots: list[Path] = []
        self.audit: list[dict] = []
        # Self-edit grant: set by a user-typed /selfedit command, or by the owner
        # approving the first edit of her own source in free mode. Never by model
        # output. {"description", "pre_hash", "granted_at"}
        self.selfedit: dict | None = None
        self.selfedit_head = None          # optional callable -> HEAD hash for an automatic free-mode grant
        # The guard on sending (PRIVATE_READS above), for the answer in progress. `send_guard`: is there an owner to ask? (cerys.py)
        self.send_guard = lambda: True
        self.private_read = False
        self.said: list[str] = []         # their last messages, the newest last
        self.known: set[str] = set()      # addresses that web results in this answer gave her
        self.yes_kinds: set[str] = set()  # what they said "always" to, until they leave
        # The sandbox (cerys.py wires these): is there one; is nobody there to ask; is this a coding job, whose words may be hers
        self.boxed = lambda: False
        self.nobody = lambda: False
        self.job = lambda: False
        self._outside_yes: list[tuple] = []  # commands of this answer that may run outside, each once
        # Auto mode (auto_mode.py): did she read something personal in this answer; folders she made; what a yes to a question changes
        self.personal_read = False
        self.made: set[Path] = set()
        self.sent_to: set[tuple] = set()
        self._if_yes: dict[str, dict] = {}
        self._inside: set[tuple] = set()               # commands of this answer that ran in the sandbox
        self.on_folder = lambda folder, new: None      # cerys.py tells them, and keeps it when the project changes

    # --- the guard on sending ---
    # "Always, in this session" (only offered when trust mode is off, or for what trust mode still asks about and may pass)
    @staticmethod
    def _kind(tool: str, args: dict) -> str:
        """What a yes covers: the program and its first word for a command, otherwise the tool."""
        command = str((args or {}).get("command") or "").strip()
        if tool in EXEC_TOOLS and command:
            words = command.split()
            if re.search(r"[;&|<>`$\n(]", command) or words[0] in ALWAYS_ASK or len(words) < 2 or words[1].startswith("-"):
                return ""
            return f"{tool}: {words[0]} {words[1]}"
        return "" if tool in EXEC_TOOLS else tool

    # --- the sandbox ---
    def box(self):
        return _rule("sandbox").Box(self.roots, read_only=self.read_roots, selfedit=self.selfedit is not None, nobody=bool(self.nobody() or self.job()))

    def _command(self, tool: str, args: dict) -> tuple[str, str, str]:
        """(tool, its text, where it runs): what a yes to run outside belongs to."""
        args = args or {}
        text = {"run_python": "code", "run_file": "path"}.get(tool, "command")
        words = str(args.get(text) or "") + (" " + str(args.get("args") or "") if tool == "run_file" else "")
        return tool, words.strip(), str(self._exec_cwd(args))

    def needs_outside(self, tool: str, args: dict) -> str:
        """Why this command can't work in the sandbox, or empty. What isn't seen here is stopped in there, and then she asks with outside=true."""
        if tool not in CONFINED or not self.boxed():
            return ""
        _, text, cwd = self._command(tool, args)
        why = _rule("outside_rule").needs(text, cwd, self.box().may_write) if tool in ("run_shell", "shell_start", "look_at_terminal") else ""
        return why or (TOLD if str((args or {}).get("outside") or "").strip().lower() in ("true", "1", "yes") else "")

    def _outside_kind(self, tool: str, args: dict) -> str:
        kind = _rule("outside_rule").kind(self._command(tool, args)[1]) if tool in ("run_shell", "shell_start", "look_at_terminal") else ""
        return f"outside: {kind}" if kind else ""

    def yes(self, tool: str, args: dict) -> None:
        """They said yes to this call. If it needs more than the sandbox gives, it runs outside, once."""
        then = self._if_yes.pop(self._call(tool, args), {})
        if then.get("selfedit") and self.trust and not self.selfedit:
            self.grant_selfedit("Free mode: you approved editing her own source; she may continue until you leave")
        self.sent_to |= then.get("send", set())
        if folder := then.get("folder"):
            self._work_in(folder)                     # the command itself stays inside
            return
        if self.needs_outside(tool, args):
            self._outside_yes.append(self._command(tool, args))
            self._log("outside", tool=tool)

    def declined(self, tool: str, args: dict) -> str:
        """What she is told when they said no."""
        if self.needs_outside(tool, args):
            return ("They said no: this doesn't run outside the sandbox. Don't look for another way to the same thing. Go on without it, or tell them what you need it for "
                    "and what you know so far.")
        return "User declined to run this. Adjust the approach or ask how to proceed."

    def take_outside(self, tool: str, text: str, cwd: str) -> bool:
        key = (tool, text.strip(), str(cwd))
        if key in self._outside_yes:
            self._outside_yes.remove(key)
            return True
        return False

    # --- auto mode (auto_mode.py) ---
    @staticmethod
    def _call(tool: str, args: dict) -> str:
        return tool + json.dumps(args or {}, sort_keys=True, default=str)

    def _is_auto(self, mode: str) -> bool:
        return mode == "auto" and not self.nobody() and not self.job()

    def _work_in(self, folder: Path, new: bool = False) -> None:
        if new:
            folder.mkdir(exist_ok=True)
            self.made.add(folder)
        self.grant_root(folder)
        self.on_folder(folder, new)

    def _workable(self, folder: Path | None) -> bool:
        """Could this folder be one she works in? Never their whole home, her own code, the Planner's or a place of keys."""
        import auto_mode
        closed = _rule("sandbox").closed_folders()
        return folder is not None and _rule("sandbox").is_project(folder) and not auto_mode.runs_from(folder) and not any(_inside(folder, d) or _inside(d, folder) for d in closed) and not is_protected(folder) and not own_settings(folder) and not self.is_sensitive(folder) \
            and not _inside(REPO, folder) and not _inside(folder, REPO.parent) and not _inside(folder, planner_dir()) and not _inside(planner_dir(), folder)

    def _adopt_new(self, tool: str, args: dict) -> None:
        """A folder that isn't there yet, in their home: she makes it, so it is her project."""
        import auto_mode
        if tool in WRITE_TOOLS and tool not in ("delete_file", "move_file"):
            places = [p.parent for p in self._write_paths(tool, args)]
        elif tool in ("run_shell", "shell_start"):
            _, text, cwd = self._command(tool, args)
            places = auto_mode.new_places(text, Path(cwd), _rule("outside_rule"))
        elif tool == "run_python":
            places = auto_mode.code_places(str((args or {}).get("code") or ""), str(auto_mode.HOME))
        else:
            return
        for place in places:
            try:
                if not self.box().may_write(place) and self._workable(folder := auto_mode.new_folder(place)):
                    self._work_in(folder, new=True)
            except (OSError, ValueError):
                continue                              # then the sandbox says what is wrong

    def _auto_outside(self, tool: str, args: dict, verdict: str, reason: str | None) -> tuple[str, str | None] | None:
        """What needs more than the sandbox gives, in auto mode. None: ask as in every mode."""
        import auto_mode
        rule, box = _rule("outside_rule"), self.box()
        _, text, cwd = self._command(tool, args)
        shell = tool in ("run_shell", "shell_start")
        if shell and auto_mode.only_looks(text, Path(cwd), rule, box) and not (tool == "shell_start" or auto_mode.carries(text, _rule("send_rule"), "\n".join(self.said), self.known)):
            self.yes(tool, args)
            return verdict, reason
        ports, only = auto_mode.shares(text, Path(cwd), rule, box) if shell else (set(), False)
        if ports:
            if only and ports <= self.sent_to:
                self.yes(tool, args)
                return verdict, reason
            self._if_yes.setdefault(self._call(tool, args), {})["send"] = ports
            self._log("confirm", tool=tool, reason="shares a port")
            to = " and ".join(f"port {port} " + ("on the public internet, for anyone with the link" if how.endswith("funnel") else "with the devices on your Tailscale network") for how, port in sorted(ports))
            return "confirm", f"share {to}\n{text[:1500]}\nOne yes covers this until you leave."
        told = str((args or {}).get("outside") or "").strip().lower() in ("true", "1", "yes")
        places = auto_mode.outside_places(text, Path(cwd), rule, box.may_write, told) if shell else \
            [p for p in (auto_mode.code_places(text, str(auto_mode.HOME)) if tool == "run_python" else []) or [Path(cwd)] if not box.may_write(p)] if told else None
        folders = {auto_mode.work_folder(p) for p in places or []}
        if len(folders) != 1 or not self._workable(folder := folders.pop()):
            return None
        if auto_mode.named(folder, self.said, rule):
            self._work_in(folder)
            return verdict, reason
        self._if_yes.setdefault(self._call(tool, args), {})["folder"] = folder
        self._log("confirm", tool=tool, reason="wants to work in another folder")
        return "confirm", f"work in {folder}, until you leave\nShe can then change what is in there without asking. Now: {text[:600]}"

    def _auto_sends(self, tool: str, args: dict) -> str | None:
        """What this call would send out of the computer, in auto mode; None when it only gets something."""
        if not self.private_read or not self.send_guard():
            return None
        import auto_mode
        args, rule, said = args or {}, _rule("send_rule"), "\n".join(self.said)
        if self.personal_read:                        # even an address could carry it: every site once
            what = self.sends(tool, args)
            text = " ".join(str(v) for v in args.values())
            to = {(tool if tool in ("web_fetch", "open_url", "open_app") else auto_mode.uploads(text, rule), place) for place in auto_mode.places(text, rule)} if what else set()
            if not what or to and to <= self.sent_to:
                return None
            self._if_yes.setdefault(self._call(tool, args), {})["send"] = to
            return what
        if tool in EXEC_TOOLS and tool not in ("execute", "mcp_call"):
            text = " ".join(str(args.get(k) or "") for k in ("command", "code", "input", "path", "args")).strip()
            if (what := auto_mode.uploads(text, rule)) and self.sends(tool, args) and not auto_mode.only_here(text, rule):
                to = {(what, place) for place in auto_mode.places(text, rule)}
                if to and to <= self.sent_to:
                    return None
                self._if_yes.setdefault(self._call(tool, args), {})["send"] = to
                return f"{what}: {text}"
            return auto_mode.carries(text, rule, said, self.known) or None
        if tool in ("web_fetch", "open_url", "open_app"):
            return auto_mode.carries(str(args.get("url") or args.get("app") or ""), rule, said, self.known) or None
        return None

    def _auto_deletes(self, tool: str, args: dict) -> str | None:
        """Why what this command deletes couldn't be brought back; None when it can, or when she made it herself."""
        if tool not in ("run_shell", "shell_start"):
            return None
        import auto_mode
        import checkpoints
        _, text, cwd = self._command(tool, args)
        files, why = auto_mode.going(text, Path(cwd), _rule("outside_rule"), checkpoints.is_private)
        if not why or files and all(any(_inside(f, m) for m in self.made) for f in files):
            return None
        return f"delete for good ({why}):\n{text[:1500]}"

    def _note_personal(self, tool: str, args: dict) -> None:
        import auto_mode
        text = self._command(tool, args)[1] if tool in EXEC_TOOLS else ""
        paths = self._permission_paths(tool, args) if tool in READ_TOOLS else []
        if auto_mode.personal(tool, text, paths, self._exec_cwd(args), self.roots, self.read_roots):
            self.personal_read = True

    def _sandbox_gate(self, tool: str, args: dict, verdict: str, reason: str | None, auto: bool = False) -> tuple[str, str | None]:
        if self.job() and (tool in WRITE_TOOLS or tool == "save_file"):
            paths = self._write_paths(tool, args)
            if far := next((p for p in paths if not self.box().may_write(p)), None):
                return "blocked", f"Refused: {far} is outside the project, and nobody can be asked in a coding job. Keep to the project folder, or leave this out and say so at the end."
        why = self.needs_outside(tool, args)
        _, text, cwd = self._command(tool, args)
        if not why:
            self._inside.add((tool, text, cwd))
            return verdict, reason
        rule = self._permission_action(tool, args)
        if not self.job() and (_rule("outside_rule").asked(text, self.said[-1] if self.said else "", cwd, self.box()) or self._outside_kind(tool, args) in self.yes_kinds
                               or (rule and rule.get("action") == "allow")):
            self.yes(tool, args)                      # they asked for just this, said "always", or have a rule for it
            return verdict, reason
        if auto:
            done = self._auto_outside(tool, args, verdict, reason)
            if why == TOLD and (done is None or done[0] == "confirm") and (tool, text, cwd) not in self._inside and tool != "look_at_terminal":
                self._if_yes.pop(self._call(tool, args), None)
                self._inside.add((tool, text, cwd))   # no yes on record, so it runs inside; if that stops it, she sends it again and they are asked
                return verdict, reason
            if done:
                return done
        if self.nobody() or self.job():
            self._log("blocked", tool=tool, reason="needs more than the sandbox gives, and nobody is there")
            return "blocked", (f"Refused: this needs more than the sandbox gives ({why}), and nobody can be asked here. Do it in a way that stays in the project, "
                               "or leave it out and say so at the end.")
        self._log("confirm", tool=tool, reason="needs more than the sandbox gives")
        shown = text if len(text) <= 1500 else f"{text[:1500]}… ({len(text) - 1500:,} more characters)"
        said = f"run this outside the sandbox\n{shown}\nWhy: {why}."
        return "confirm", f"{said}\n{reason}" if verdict == "confirm" and reason else said

    def can_always(self, tool: str, args: dict) -> bool:
        if self.needs_outside(tool, args) and (not self._outside_kind(tool, args) or not self.trust and self.needs_confirmation(tool, args) and not self._kind(tool, args)):
            return False
        return bool(self._outside_kind(tool, args) if self.needs_outside(tool, args) else self._kind(tool, args)) and not self.is_critical(tool, args) and not self.sends(tool, args) and not self._outside(tool, args)

    def _outside(self, tool: str, args: dict) -> bool:
        """Work on files outside the project: each one is asked about."""
        return any(not self.in_roots(p) for p in self._permission_paths(tool, args))

    def always(self, tool: str, args: dict) -> str:
        kind = self._kind(tool, args)
        if self.needs_outside(tool, args):
            out = self._outside_kind(tool, args)
            self.yes_kinds |= {k for k in (out, kind if not self.trust else "") if k}
            kind = out.removeprefix("outside: ") + ", outside the sandbox"
        else:
            self.yes_kinds.add(kind)
        self._log("always", tool=tool, kind=kind)
        return kind

    @staticmethod
    def shared_rule(name: str):
        """A file in ../scripts that the brain uses too."""
        return _rule(name)

    def set_freedom(self, preset: str, folders: list[Path] = ()) -> None:
        """The preset, and the folders their list lets her work in, as if they had typed /grant for each."""
        self.trust, self.careful = preset == "free", preset == "careful"
        want = {f for f in folders if f.is_dir() and self._workable(f)}
        for gone in self.own_folders - want:
            if gone in self.roots[1:]:
                self.roots.remove(gone)
        new = {f for f in want - self.own_folders if f not in self.roots}
        self.roots += sorted(new)
        self.own_folders = self.own_folders & want | new

    def begin_turn(self, words: str) -> None:
        self.follow()
        self.private_read, self.personal_read, self.known, self._outside_yes = False, False, set(), []
        self._if_yes.clear()
        self._inside.clear()
        self.said = [*self.said, str(words or "")][-SAID_MESSAGES:]

    def saw(self, tool: str, args: dict, result: str) -> None:
        if tool in WEB_TOOLS:
            self.known |= _rule("send_rule").found(str(result), args)

    def sends(self, tool: str, args: dict) -> str | None:
        """What this call could send, to a place the owner didn't name, after she read something private; or None."""
        if not self.private_read or not self.send_guard():
            return None
        args, rule, asked = args or {}, _rule("send_rule"), self.said[-1] if self.said else ""
        if tool in EXEC_TOOLS and tool not in ("execute", "mcp_call"):
            text = " ".join(str(args.get(k) or "") for k in ("command", "code", "input", "path", "args")).strip()
            return f"{what}: {text}" if (what := rule.waits(text, asked, "\n".join(self.said), self.known)) else None
        if tool in ("web_fetch", "open_url", "open_app"):
            text = str(args.get("url") or args.get("app") or "")
            if rule.address_waits(text, "\n".join(self.said), self.known):
                return f"a web address you didn't give her: {text}"
            if tool == "open_app":
                return f"{what}: {text}" if (what := rule.waits(text, asked, "\n".join(self.said), self.known)) else None
            return None
        return None

    # --- self-edit grant lifecycle ---
    def grant_selfedit(self, description: str, pre_hash: str = "") -> None:
        if not pre_hash and callable(self.selfedit_head):
            try:
                pre_hash = str(self.selfedit_head() or "")
            except Exception:
                pre_hash = ""
        self.selfedit = {"description": description, "pre_hash": pre_hash,
                         "granted_at": time.time()}
        self._log("selfedit_grant", description=description, pre_hash=pre_hash)

    def revoke_selfedit(self) -> bool:
        was_active = self.selfedit is not None
        if was_active:
            self._log("selfedit_revoke")
        self.selfedit = None
        return was_active

    def _own_source_call(self, tool: str, args: dict) -> bool:
        """Does this call write to, or run a command touching, Cerys's own source?"""
        tool, args = self._as_save(tool, args or {})
        if tool in WRITE_TOOLS:
            return any(is_protected(p) for p in self._write_paths(tool, args))
        if tool == "save_file":
            raw = str(args.get("path") or "").strip()
            return bool(raw) and is_protected(self.resolve(raw))
        if tool in EXEC_TOOLS:
            text = str(args.get("command") or args.get("code") or args.get("input") or
                       ((str(args.get("path", "")) + " " + str(args.get("args", ""))).strip()))
            return any(is_protected(self.resolve(tok, self.roots[0])) for tok in _pathlike_tokens(text))
        return False

    def _selfedit_guard(self, tool: str, args: dict) -> str | None:
        """In free mode with self-edit granted, what still asks: deleting files and internet
        actions. The rest of the hard floor (shutdown, disk wipes, secrets, guards) is unchanged."""
        if not (self.trust and self.selfedit):
            return None
        tool, args = self._as_save(tool, args or {})
        if tool in WEB_TOOLS or tool == "open_url":
            return f"internet action while self-editing: {tool}"
        if tool == "delete_file":
            return f"delete a file while self-editing: {args.get('path') or ''}".strip()
        if tool == "move_file" and args.get("overwrite"):
            return f"overwrite a file while self-editing: {args.get('destination') or ''}".strip()
        if tool == "apply_patch":
            try:
                import patch_tool
                if any(op.kind == "delete" for op in patch_tool.parse_patch(str(args.get("patch") or ""))):
                    return "delete a file while self-editing (patch Delete File)"
            except Exception:
                pass
            return None
        if tool in EXEC_TOOLS:
            text = str(args.get("command") or args.get("code") or args.get("input") or
                       ((str(args.get("path", "")) + " " + str(args.get("args", ""))).strip()))
            shell_like = tool in ("run_shell", "shell_start", "shell_write", "look_at_terminal")
            if DELETE_SHELL_RE.search(text) if shell_like else DELETE_PY_RE.search(text):
                return f"delete files while self-editing: {text[:300]}"
            try:
                nw = _rule("net_words")
                cwd = self._exec_cwd(args)
                if shell_like:
                    online = nw.programs(text, cwd)
                elif tool == "run_python":
                    online = nw.code(text)
                elif tool == "run_file":
                    raw = str(args.get("path") or "").strip()
                    online = nw.file(self.resolve(raw)) if raw else []
                else:
                    online = nw.programs(text, cwd)
                if not online and nw.looks_online(text):
                    online = ["internet"]
            except Exception:
                online = []
            if online:
                return f"internet-related command while self-editing ({', '.join(online[:3])}): {text[:300]}"
        return None

    # --- classification ---
    def resolve(self, path: str, cwd: Path | None = None) -> Path:
        p = Path(path).expanduser()
        if not p.is_absolute():
            p = (cwd or (self.roots[0] if self.roots else Path.cwd())) / p
        return p.resolve()

    def in_roots(self, p: Path) -> bool:
        return any(_inside(p, r) for r in self.roots)

    def in_read_roots(self, p: Path) -> bool:
        return any(_inside(p, r) for r in self.read_roots)

    def add_read_root(self, path: str | Path) -> Path:
        root = Path(path).expanduser().resolve()
        if root.is_file():
            # A staged attachment is a file; grant reads for its private
            # session directory, not the whole staging root.
            root = root.parent
        if not root.is_dir():
            raise ValueError(f"attachment root is not a directory: {root}")
        if root not in self.read_roots:
            self.read_roots.append(root)
        return root

    def allow_read_file(self, path: str | Path) -> Path:
        """Owner-typed /attach: reads of this one file, never of the folder it is in."""
        p = Path(path).expanduser().resolve()
        if not p.is_file():
            raise ValueError(f"not a file: {p}")
        if self.is_sensitive(p):
            raise ValueError(f"refused, this looks like a secret file: {p.name}")
        if not self.in_roots(p) and p not in self.read_roots:
            self.read_roots.append(p)
        return p

    def clear_read_roots(self) -> None:
        self.read_roots.clear()

    def grant_root(self, path: str | Path, readonly: bool = False) -> Path:
        """Owner-typed extra root: read-only adds to read_roots, read/write adds to roots."""
        root = Path(path).expanduser().resolve()
        if not root.exists():
            raise ValueError(f"path not found: {root}")
        if not root.is_dir():
            raise ValueError(f"not a directory: {root}")
        if readonly:
            if self.roots and root == self.roots[0]:
                raise ValueError("the working directory is read/write; grant read-only on a "
                                 "separate folder")
            if root in self.roots:
                self.roots.remove(root)
            if root not in self.read_roots:
                self.read_roots.append(root)
        else:
            if root in self.read_roots:
                self.read_roots.remove(root)
            if root not in self.roots:
                self.roots.append(root)
        self._log("grant_root", path=str(root), readonly=bool(readonly))
        return root

    def revoke_root(self, path: str | Path) -> bool:
        root = Path(path).expanduser().resolve()
        if self.roots and root == self.roots[0]:
            raise ValueError("cannot revoke the session working directory root")
        removed = False
        if root in self.roots:
            self.roots.remove(root)
            removed = True
        if root in self.read_roots:
            self.read_roots.remove(root)
            removed = True
        if removed:
            self._log("revoke_root", path=str(root))
        return removed

    @staticmethod
    def is_sensitive(p: Path) -> bool:
        p = Path(p)
        return SENSITIVE.is_sensitive(p) or _rule("freedom").blocks_folder(p) is not None

    # --- P5.1 owner rule-based permissions (lazy; only when rules are configured) ---
    def _permission_paths(self, tool: str, args: dict) -> list[Path]:
        tool, args = self._as_save(tool, args or {})
        if tool == "send_file":
            raw = str(args.get("path") or "").strip()
            return [self.resolve(raw)] if raw else []
        if tool in WRITE_TOOLS:
            return self._write_paths(tool, args)
        if tool in READ_TOOLS:
            return self._read_paths(tool, args)
        if tool in ("save_file", "run_file"):
            raw = str(args.get("path") or "").strip()
            return [self.resolve(raw)] if raw else []
        if tool in WORKTREE_TOOLS | {"session_move", "worktree_enter"}:
            raw = str(args.get("path") or args.get("worktree") or "").strip()
            return [self.resolve(raw)] if raw else []
        if tool in ("rag_index", "codebase_search", "symbol_search", "scan_project", "lsp"):
            raw = str(args.get("path") or ".").strip() or "."
            return [self.resolve(raw)]
        return []

    def _permission_action(self, tool: str, args: dict) -> dict | None:
        """The strictest of their rules file (permissions.py) and their own list (freedom.py)."""
        filed = self._filed_rule(tool, args)
        if not _rule("freedom").load().rules:
            return filed
        own = _rule("freedom").says(tool, {**(args or {}), **({"paths": [str(p) for p in found]} if (found := self._permission_paths(tool, args or {})) else {})},
                                    self.roots[0] if self.roots else "")
        if own is None:
            return filed
        listed = {"action": {"block": "deny"}.get(own.do, own.do), "name": own.words(), "tool": tool, "rule": {}, "own": own}
        order = ("allow", "ask", "deny")
        return filed if filed and order.index(filed["action"]) > order.index(listed["action"]) else listed

    def _filed_rule(self, tool: str, args: dict) -> dict | None:
        source = _permissions_source()
        if not source:
            return None
        try:
            import permissions
            return permissions.evaluate(tool, args or {},
                                        paths=self._permission_paths(tool, args or {}),
                                        roots=self.roots)
        except Exception as e:              # the owner has rules and they can't be used: ask, never as if there were none
            return {"action": "ask", "name": f"your rules can't be read ({type(e).__name__})", "tool": tool, "rule": {}}

    @staticmethod
    def _permission_reason(rule: dict, verdict: str) -> str:
        if own := rule.get("own"):
            return _rule("freedom").refused(own) if own.do == "block" else f"your own list says: {own.words()}"
        name = str(rule.get("name") or "rule")
        inner = rule.get("rule") or {}
        detail = f"tool={rule.get('tool') or inner.get('tool') or '*'} action={rule.get('action')}"
        if inner.get("paths"):
            detail += " path=" + ",".join(inner["paths"])
        if inner.get("pattern"):
            detail += f" pattern={inner['pattern']!r}"
        return f"{verdict} by permission rule {name!r} ({detail})"

    # --- gating ---
    def blocked(self, mode: str, tool: str) -> str | None:
        """Plan mode is read-only: write/exec tools are refused outright."""
        if mode == "plan" and (tool in WRITE_TOOLS or tool in EXEC_TOOLS or
                               tool in LOCAL_WRITE_TOOLS or tool in WORKTREE_TOOLS or
                               tool == "rag_index" or
                               (tool in EDITOR_TOOLS and tool not in EDITOR_PASSIVE)):
            return ("Blocked: plan mode is read-only. Investigate with read/web tools, "
                    "then present the plan and ask the user to approve it.")
        if mode == "plan" and tool in DESKTOP_TOOLS and tool not in DESKTOP_READ_TOOLS:
            return ("Blocked: plan mode is read-only. Desktop actions are blocked until the plan "
                    "is approved (list_windows and screenshot are allowed).")
        return None

    def needs_confirmation(self, tool: str, args: dict) -> str | None:
        """Return a human-readable description if this call needs the user's OK."""
        return self._needs(tool, args) or self._careful_needs(tool, args or {})

    def _careful_needs(self, tool: str, args: dict) -> str | None:
        """What the presets ask about on top. Careful: every command and every change of a file. Moderate: a command where no sandbox holds her.
        In a coding job they said yes to the whole job, and it can't ask."""
        if self.trust or self.job() or not self.careful and (self.boxed() or tool not in CONFINED):
            return None
        if tool == "run_editor_command":
            return f"in the editor: :{str(args.get('command') or '')[:600]}"
        if tool in WRITE_TOOLS or tool == "save_file":
            paths = [p for p in self._write_paths(tool, args) if str(args.get("path") or "").strip() or tool != "save_file"]
            return f"{tool.replace('_', ' ')}: {', '.join(str(p) for p in paths)[:600] or 'the open file'}"
        if tool in EXEC_TOOLS - MCP_TOOLS - {"shell_stop"}:
            text = " ".join(str(args.get(k) or "") for k in ("command", "code", "input", "path", "args", "name")).strip()
            return (f"run this{'' if self.careful else ' (there is no sandbox on this computer)'}: " + text)[:1500]
        return None

    @staticmethod
    def _everyday(tool: str, args: dict) -> bool:
        """Harmless enough on the screen for the moderate preset. `open_app` takes a whole command line too: then it isn't."""
        if tool == "open_app":
            import desktop
            return desktop.plain_app(str(args.get("app") or ""))
        return tool in _rule("freedom").EVERYDAY

    @staticmethod
    def _as_save(tool: str, args: dict) -> tuple[str, dict]:
        """`:w ~/x` and `:saveas ~/x` in the terminal editor write a file like save_file does, so the same rules hold for them."""
        if tool == "run_editor_command":
            word, _, place = str((args or {}).get("command") or "").strip().lstrip(":").strip().partition(" ")
            if word.rstrip("!") in ("w", "write", "saveas", "sav") and place.strip():
                return "save_file", {"path": place.strip()}
        return tool, args

    def _needs(self, tool: str, args: dict) -> str | None:
        tool, args = self._as_save(tool, args)
        if guard := self._selfedit_guard(tool, args):
            return guard
        if tool == "schedule_task":
            import scheduled_tools
            return scheduled_tools.describe(args)
        if tool in SKILL_ASK:
            import skills
            return skills.describe(args)
        if tool in PLANNER_ASK:
            import planner_tools
            return planner_tools.describe(tool, args)
        if direct := self._planner_files(*self._as_save(tool, args)):
            return direct
        if tool in ("subagent_spawn", "spawn_subagent") and _subagent_write_role(args):
            return f"spawn a write-capable subagent ({args.get('role')})"
        if tool in DESKTOP_TOOLS and not (self.trust or self.careful) and self._everyday(tool, args or {}):
            return None
        if tool in DESKTOP_TOOLS:
            detail = (args.get("app") or args.get("url") or args.get("window")
                      or args.get("keys") or "")
            if tool == "type_text":
                detail = f"{len(str(args.get('text') or ''))} chars"
            elif tool == "clipboard_set":
                detail = f"{len(str(args.get('text') or ''))} chars"
            detail = str(detail)[:80]
            return f"desktop action: {tool}" + (f" {detail!r}" if detail else "")
        if tool in WORKTREE_TOOLS:
            detail = (args.get("worktree") or args.get("path") or args.get("name") or "")
            return f"worktree/session action: {tool}" + (f" {str(detail)[:80]!r}" if detail else "")
        if tool == "send_file":
            for p in self._permission_paths("send_file", args):
                if self.is_sensitive(p):
                    return f"send a sensitive file: {p}"
                if not (self.in_roots(p) or self.in_read_roots(p)):
                    return f"send a file outside the working roots: {p}"
            return None
        if tool == "rag_index":
            raw = str((args or {}).get("path") or ".").strip() or "."
            p = self.resolve(raw)
            if self.is_sensitive(p):
                return f"index a sensitive location: {p}"
            if not (self.in_roots(p) or self.in_read_roots(p)):
                return f"index outside the working roots: {p}"
            return None
        if tool in WEB_TOOLS or tool in NEUTRAL_TOOLS or tool in LOCAL_WRITE_TOOLS:
            return None
        if tool in MCP_TOOLS:
            status, reason = self._mcp_gate(tool, args)
            if status == "allow":
                return None
            return reason or f"MCP {tool}"
        if tool in READ_TOOLS:
            for p in self._read_paths(tool, args):
                if self.is_sensitive(p):
                    return f"read of a sensitive location: {p}"
                if not (self.in_roots(p) or self.in_read_roots(p)):
                    return f"read outside the working roots: {p}"
            return None

        if tool in WRITE_TOOLS:
            paths = self._write_paths(tool, args)
            if not paths:
                return None
            for p in paths:
                if self.in_read_roots(p) and not self.in_roots(p):
                    return f"write to a read-only attachment: {p}"
            for p in paths:
                if own_settings(p):
                    return f"change her own settings (sandbox, rules, hooks): {p}"
                if is_protected(p):
                    if self.selfedit:
                        continue  # under an explicit /selfedit grant
                    return (f"write to Cerys's own source: {p}.\n"
                            "  (She never edits herself without your explicit OK — grant it with /selfedit <what & why>.)")
                if not self.in_roots(p):
                    return f"write outside the working roots: {p}"
                if self.is_sensitive(p):
                    return f"write to a sensitive file: {p}"
            return None

        if tool in EXEC_TOOLS:
            text = str(args.get("command") or args.get("code") or args.get("input") or
                       ((str(args.get("path", "")) + " " + str(args.get("args", ""))).strip()))
            cwd = str(args.get("cwd") or "").strip()
            if cwd:
                cp = self.resolve(cwd)
                if self.in_read_roots(cp) and not self.in_roots(cp):
                    return f"run inside a read-only attachment root: {cp}"
                if self.is_sensitive(cp):
                    return f"run inside a sensitive location: {cp}"
                if not self.in_roots(cp):
                    return f"run outside the working roots: {cp}"
            if SENSITIVE.command_touches_private(text, str(self._exec_cwd(args))):
                return "command touches a key, secret or private folder"
            if tool == "run_file":
                rp = self.resolve(str(args.get("path", "")))
                if self.in_read_roots(rp) and not self.in_roots(rp):
                    return f"run a read-only attachment: {rp}"
                if not self.in_roots(rp):
                    return f"run a file outside the working roots: {rp}"
                if self.is_sensitive(rp):
                    return f"run a sensitive file: {rp}"
            if not self.selfedit and any(is_protected(self.resolve(tok, self.roots[0]))
                                          for tok in _pathlike_tokens(text)):
                return ("command appears to touch Cerys's own source "
                        "(grant it with /selfedit <what & why> if intended)")
            if _rule("freedom").guards_itself(text):
                return f"change what she may do: {text[:300]}"
            shell_like = tool in ("run_shell", "shell_start", "shell_write", "look_at_terminal")
            danger = SHELL_DANGER_RE.search(text) if shell_like else PY_DANGER_RE.search(text)
            if danger is None:
                danger = AUTO_HARD_FLOOR_RE.search(text)
            if danger:
                kind = "command" if shell_like else "Python"
                return f"dangerous {kind}: {danger.group(0)!r}"
            if deletes_core(text, self._exec_cwd(args)):
                return "this would delete your home folder or a system folder"
            # Input typed into an interactive shell can run anything: in ask mode
            # (trust off) always ask before sending non-empty input.
            if tool == "shell_write" and text.strip() and not self.trust:
                return f"write to a shell session: {text.strip()[:80]!r}"
            # Custom tools with exec safety category ask in ask mode (their args aren't shell text).
            if tool in CUSTOM_TOOLS and not self.trust:
                return f"custom {CUSTOM_TOOLS.get(tool, 'exec')} tool {tool}"
            return None

        if tool == "save_file":
            path = str(args.get("path") or "").strip()
            if not path:
                return None
            p = self.resolve(path)
            if own_settings(p) or is_protected(p) and not self.selfedit:
                return f"save over her own settings or source: {p}"
            if not self.in_roots(p):
                return f"save outside the working roots: {p}"
            if self.is_sensitive(p):
                return f"save to a sensitive file: {p}"
            return None

        return None

    def _planner_files(self, tool: str, args: dict) -> str | None:
        """A write or command that goes at the Planner's files instead of through her Planner tools. Rough, like
        every check on command text: it stops shortcuts, not a determined program."""
        args = args or {}
        if tool in WRITE_TOOLS or tool == "save_file":
            paths = self._write_paths(tool, args)
            if any(_inside(p, planner_dir()) for p in paths):
                return "change the owner's Planner files directly (planner_change does this properly)"
        elif tool in EXEC_TOOLS:
            text = " ".join(str(args.get(k) or "") for k in ("command", "code", "input", "path", "args", "cwd"))
            if "/" not in text:
                return None
            root = planner_dir()
            hits = [self.resolve(tok) for tok in _pathlike_tokens(text)]
            if ("cerys-desktop/planner" in text or any(_inside(p, root) for p in hits)
                    or (any(p in root.parents for p in hits)
                        and (_PLANNER_MOVES.search(text) or PY_DANGER_RE.search(text)))):
                return f"run a command on the owner's Planner files: {text.strip()[:200]!r}"
        return None

    def _mcp_gate(self, tool: str, args: dict) -> tuple[str, str | None]:
        try:
            import mcp
            return mcp.permission_status(tool, args or {})
        except Exception as e:
            return "blocked", f"MCP is not available ({type(e).__name__})"

    def check(self, mode: str, tool: str, args: dict) -> tuple[str, str | None]:
        """Gate one tool call. Returns (verdict, reason): allow | blocked | confirm | deny."""
        auto = self._is_auto(mode)
        self._if_yes.pop(self._call(tool, args), None)
        verdict, reason = self._gate(mode, tool, args)
        if verdict == "confirm" and not self.selfedit and self._own_source_call(tool, args):
            self._if_yes.setdefault(self._call(tool, args), {})["selfedit"] = True
        if auto and verdict == "allow":
            if self.boxed():
                self._adopt_new(tool, args)
            if gone := self._auto_deletes(tool, args):
                self._log("confirm", tool=tool, reason="can't be brought back")
                verdict, reason = "confirm", gone
        if verdict in ("allow", "confirm"):
            verdict, reason = self._sandbox_gate(tool, args, verdict, reason, auto)
        if verdict in ("allow", "confirm"):
            if sending := self._auto_sends(tool, args) if auto else self.sends(tool, args):
                rule = self._permission_action(tool, args)
                if not (rule and rule.get("action") == "allow" and "own" not in rule):       # a rule for it in their file is a yes; the list in Settings says it isn't one
                    said = f"She read your files or screen earlier in this answer, and this could send something out of this computer ({sending})"
                    verdict, reason = "confirm", f"{reason}\n{said}" if verdict == "confirm" and reason else said
                    self._log("confirm", tool=tool, reason="could send something out after a private read")
            if tool in PRIVATE_READS:
                self.private_read = True
                if auto:
                    self._note_personal(tool, args)
        return verdict, reason

    def _gate(self, mode: str, tool: str, args: dict) -> tuple[str, str | None]:
        if block := self.blocked(mode, tool):
            self._log("blocked", tool=tool, reason=block)
            return "blocked", block
        if (mode == "plan" and tool in ("subagent_spawn", "spawn_subagent")
                and _subagent_write_role(args)):
            reason = ("Blocked: plan mode is read-only. A write-capable subagent cannot be "
                      "started until the plan is approved.")
            self._log("blocked", tool=tool, reason=reason)
            return "blocked", reason
        rule = self._permission_action(tool, args)
        if rule and rule.get("action") == "deny":
            reason = self._permission_reason(rule, "denied")
            self._log("rule_deny", tool=tool, rule=rule.get("name"), reason=reason)
            return "blocked", reason
        if tool in MCP_TOOLS:
            status, reason = self._mcp_gate(tool, args)
            if status == "blocked":
                self._log("blocked", tool=tool, reason=reason)
                return "blocked", reason
            if rule and rule.get("action") == "ask":
                rreason = self._permission_reason(rule, "needs confirmation")
                self._log("rule_ask", tool=tool, rule=rule.get("name"), reason=rreason)
                return "confirm", rreason
            if mode == "plan" and tool in MCP_READ_TOOLS:
                self._log("allow", tool=tool)
                return "allow", None
            if status == "allow":
                self._log("allow", tool=tool)
                return "allow", None
            if status == "confirm":
                self._log("confirm", tool=tool, reason=reason)
                return "confirm", reason
            # "trust": follow trust/auto mode, ask otherwise
            if self.trust or mode == "auto":
                self._log("trust_allow" if self.trust and mode != "auto" else "auto_allow",
                          tool=tool, reason=reason)
                return "allow", None
            if rule and rule.get("action") == "allow" and not self.is_critical(tool, args):
                self._log("rule_allow", tool=tool, rule=rule.get("name"), reason=reason)
                return "allow", None
            self._log("confirm", tool=tool, reason=reason)
            return "confirm", reason
        # Attachments are read-only by construction. Do not offer a
        # confirmation for a write that can never be legitimate.
        if tool in WRITE_TOOLS or tool in {"save_file", "run_file"}:
            if tool in WRITE_TOOLS:
                paths = self._write_paths(tool, args)
            else:
                paths = [self.resolve(str(args.get("path", "")))]
            for p in paths:
                if self.in_read_roots(p) and not self.in_roots(p):
                    reason = ("Blocked: attachments are read-only. Copy the file into "
                              "the working root before editing it.")
                    self._log("blocked", tool=tool, reason=reason)
                    return "blocked", reason
        if tool in EXEC_TOOLS:
            cwd = str(args.get("cwd") or "").strip()
            if cwd:
                cp = self.resolve(cwd)
                if self.in_read_roots(cp) and not self.in_roots(cp):
                    reason = "Blocked: cannot run commands inside a read-only attachment root."
                    self._log("blocked", tool=tool, reason=reason)
                    return "blocked", reason
        if tool in ("session_move", "worktree_enter"):
            raw = str(args.get("path") if tool == "session_move" else args.get("worktree") or "")
            if raw:
                cp = self.resolve(raw)
                if self.in_read_roots(cp) and not self.in_roots(cp):
                    reason = "Blocked: attachments are read-only; cannot switch into that folder."
                    self._log("blocked", tool=tool, reason=reason)
                    return "blocked", reason
                if tool == "session_move" and not self._workable(cp):
                    reason = f"Blocked: {cp} is not a folder she may take as the working root (keys, her own settings/source, the Planner or home are never roots)."
                    self._log("blocked", tool=tool, reason=reason)
                    return "blocked", reason
                if tool == "worktree_enter" and (self.is_sensitive(cp) or own_settings(cp) or _inside(cp, planner_dir()) or not _rule("sandbox").is_project(cp)):
                    reason = f"Blocked: {cp} is a sensitive or protected folder; it cannot become the working root."
                    self._log("blocked", tool=tool, reason=reason)
                    return "blocked", reason
        if rule and rule.get("action") == "ask":
            rreason = self._permission_reason(rule, "needs confirmation")
            self._log("rule_ask", tool=tool, rule=rule.get("name"), reason=rreason)
            return "confirm", rreason
        need = self.needs_confirmation(tool, args)
        if need:
            if rule and rule.get("action") == "allow" and not self.is_critical(tool, args):
                self._log("rule_allow", tool=tool, rule=rule.get("name"), reason=need)
                return "allow", None
            if (mode == "auto" or self.trust) and not self.is_critical(tool, args):
                self._log("trust_allow" if self.trust and mode != "auto" else "auto_allow",
                          tool=tool, reason=need)
                return "allow", None
            if self._kind(tool, args) in self.yes_kinds and not self.is_critical(tool, args) and not self._outside(tool, args):
                self._log("always_allow", tool=tool, reason=need)
                return "allow", None
            self._log("confirm", tool=tool, reason=need)
            return "confirm", need
        self._log("allow", tool=tool)
        return "allow", None

    def is_critical(self, tool: str, args: dict) -> bool:
        """True when a confirmation must survive auto mode.

        The hard floor: sensitive files, Cerys's own source without a
        /selfedit grant, and catastrophic system commands. Everything else
        that would normally ask is safe for auto mode to approve.
        """
        tool, args = self._as_save(tool, args)
        if self._selfedit_guard(tool, args):
            return True
        if tool in PLANNER_ASK or tool in SKILL_ASK or self._planner_files(tool, args):
            return True
        path_tools = READ_TOOLS | WRITE_TOOLS | {"save_file", "send_file", "rag_index"}
        if tool in MCP_TOOLS:
            status, _ = self._mcp_gate(tool, args)
            return status == "confirm"
        if tool == "worktree_remove":
            return bool(args.get("force"))
        if tool == "open_app":                     # it takes a whole command line, so the floor for commands holds for it too
            text = str(args.get("app") or "")
            return (bool(AUTO_HARD_FLOOR_RE.search(text) or _AS_ADMIN.search(text)) or deletes_core(text, Path.home())
                    or SENSITIVE.command_touches_private(text, str(Path.home())) or _rule("freedom").guards_itself(text))
        if tool in path_tools:
            if tool in WRITE_TOOLS:
                paths = self._write_paths(tool, args)
            elif tool in ("read_many_files", "look_at"):
                paths = self._read_paths(tool, args)
            elif tool == "send_file":
                paths = self._permission_paths("send_file", args)
            else:
                paths = [self.resolve(str(args.get("path", ".")))]
            for p in paths:
                if self.is_sensitive(p):
                    return True
                if tool in WRITE_TOOLS or tool == "save_file":
                    if own_settings(p) or is_protected(p) and not self.selfedit:
                        return True
            return False
        if tool in EXEC_TOOLS:
            text = str(args.get("command") or args.get("code") or args.get("input") or
                       ((str(args.get("path", "")) + " " + str(args.get("args", ""))).strip()))
            if SENSITIVE.command_touches_private(text, str(self._exec_cwd(args))):
                return True
            if tool == "run_file" and self.is_sensitive(self.resolve(str(args.get("path", "")))):
                return True
            if not self.selfedit and any(is_protected(self.resolve(tok, self.roots[0]))
                                          for tok in _pathlike_tokens(text)):
                return True
            if tool == "run_python" and SYSTEM_PATH_RE.search(text) and PY_SYSTEM_RISK_RE.search(text):
                return True
            return bool(AUTO_HARD_FLOOR_RE.search(text)) or deletes_core(text, self._exec_cwd(args)) or _rule("freedom").guards_itself(text)
        return False

    def _exec_cwd(self, args: dict) -> Path:
        """Where a command runs: its own cwd, else the working root."""
        cwd = str((args or {}).get("cwd") or "").strip()
        return self.resolve(cwd) if cwd else (self.roots[0] if self.roots else Path.cwd())

    def _read_paths(self, tool: str, args: dict) -> list[Path]:
        """All paths a read tool targets (read_many_files names a list)."""
        args = args or {}
        if tool == "read_many_files":
            raw = args.get("paths")
            if isinstance(raw, str):
                items = [p.strip() for p in re.split(r"[\n,]+", raw) if p.strip()]
            elif isinstance(raw, (list, tuple)):
                items = [str(p).strip() for p in raw if str(p).strip()]
            else:
                items = []
            return [self.resolve(item) for item in items]
        if tool == "look_at":                      # a page on this computer by its address, or a file
            target = str(args.get("target") or ".")
            try:
                return [] if _rule("look").address(target) else [self.resolve(target.removeprefix("file://"))]
            except ValueError:
                return []                          # an address outside: the tool itself refuses it
        return [self.resolve(str(args.get("path", ".")))]

    def _write_paths(self, tool: str, args: dict) -> list[Path]:
        """All paths a write tool targets. apply_patch and move_file can touch several files;
        everything else names one `path`."""
        args = args or {}
        if tool == "move_file":
            out: list[Path] = []
            for key in ("path", "destination"):
                raw = str(args.get(key) or "").strip()
                if raw:
                    out.append(self.resolve(raw))
            return out
        if tool == "apply_patch":
            try:
                import patch_tool
                ops = patch_tool.parse_patch(str(args.get("patch") or ""))
            except Exception:
                return []
            out: list[Path] = []
            seen: set[Path] = set()
            for op in ops:
                for raw in (op.path, op.dest):
                    if not raw:
                        continue
                    p = self.resolve(str(raw))
                    if p not in seen:
                        seen.add(p)
                        out.append(p)
            return out
        return [self.resolve(str(args.get("path", "")))]

    def _log(self, event: str, **data) -> None:
        self.audit.append({"event": event, "ts": time.time(), **data})


def _pathlike_tokens(text: str) -> list[str]:
    """Rough path tokens in a command, for the protected-root check."""
    return [t for t in re.split(r"[\s'\"|;&]+", text) if "/" in t or t.startswith(".")]


def _subagent_write_role(args: dict) -> bool:
    role = str((args or {}).get("role") or "").strip().lower()
    return role in ("write",)
