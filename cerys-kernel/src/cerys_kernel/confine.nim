## What a sandboxed run may open: an explicit allowlist, not "everything minus a denylist".
##
## Landlock only knows "allow this path and all below it". The rules name the system trees a command
## needs (read-only), the run's own temp/cwd/grants (writable), and the application's own code
## (read-only, secret-looking files left out). Nothing else in the home folder is reachable by default.

import std/[os, strutils, times]
from std/posix import getuid

var appRuleCache = ""
var appRuleCacheAt = 0.0

const shimDirectory = currentSourcePath().parentDir

{.passC: "-I" & shimDirectory.}
{.compile: "landlock_shim.c".}

proc landlockAbi*(): cint {.
  importc: "sandbox_landlock_abi", header: "landlock_shim.h", sideEffect.}

proc applyLandlock*(rules: cstring): cint {.
  importc: "sandbox_apply_landlock", header: "landlock_shim.h", sideEffect.}
  ## `0` when applied, else `-1`.

const PrivateHome* = [
  # keys and sign-ins
  ".ssh", ".gnupg", ".pki", ".password-store", ".local/share/keyrings",
  ".aws", ".azure", ".kube", ".docker", ".config/gh", ".config/glab-cli", ".config/gcloud",
  ".config/rclone", ".config/op", ".config/Bitwarden", ".config/1Password", ".config/keepassxc",
  ".config/discord", ".config/Signal", ".config/Element", ".config/hub",
  ".config/git/credentials", ".git-credentials", ".netrc", ".npmrc",
  ".pypirc", ".pgpass", ".vault-token", ".my.cnf", ".claude.json",
  ".codex", ".gemini", ".local/share/opencode", ".local/state/opencode",
  # browsers and mail
  ".mozilla", ".librewolf", ".thunderbird", ".zen", ".tor", ".android",
  ".config/mozilla", ".config/chromium", ".config/librewolf",
  ".config/google-chrome", ".config/BraveSoftware", ".config/vivaldi", ".config/microsoft-edge",
  ".cache/mozilla", ".cache/librewolf", ".cache/chromium",
  ".local/share/TelegramDesktop", ".local/share/torbrowser", ".local/share/kwalletd",
  # Cerys Desktop, Cerys and other agents
  ".config/cerys-desktop", ".local/state/cerys-desktop", ".local/state/cerys-edit",
  ".config/cerys", ".local/share/cerys", ".local/share/com.heycerys.app",
  ".claude", ".local/share/fish",
  # what was typed in a shell
  ".bash_history", ".zsh_history", ".python_history", ".psql_history"]

const PrivateAbsolute = [
  "/etc/shadow", "/etc/gshadow", "/etc/ssh", "/etc/sudoers", "/etc/sudoers.d"]

proc realOf(path: string): string =
  ## `path` with its symlinks resolved, as far as it exists.
  try:
    result = expandFilename(path)
  except OSError:
    result = normalizedPath(absolutePath(path))

proc privatePlaces*(extra: openArray[string] = []): seq[string] =
  ## Every path a sandbox must not open: the list above, the places Cerys Desktop's
  ## environment points to, and `extra` (the daemon's own state folder).
  let home = getHomeDir().strip(leading = false, chars = {'/'})
  var places: seq[string]
  if home.len > 1:
    for name in PrivateHome: places.add(home / name)
  for absolute in PrivateAbsolute: places.add(absolute)
  for (variable, below) in [("XDG_RUNTIME_DIR", ""), ("XDG_STATE_HOME", "cerys-desktop"), ("XDG_STATE_HOME", "cerys-edit"),
                            ("XDG_CONFIG_HOME", "cerys-desktop"), ("CERYS_APP_IDENTITY", "")]:
    let value = getEnv(variable)
    if value.len > 1 and value[0] == '/':
      places.add(if below.len > 0: value / below else: value)
  # The opened key, where a session has no XDG_RUNTIME_DIR (sealed.nim, runtimeKeyPath).
  places.add("/run/user" / $int(getuid()))
  places.add("/dev/shm" / ("cerys-desktop-" & $int(getuid())))
  for path in extra:
    if path.len > 1: places.add(path)
  for path in places:
    let real = realOf(path)
    if real != "/" and real notin result: result.add(real)

proc under(path, root: string): bool =
  let p = realOf(path)
  let r = realOf(root)
  p == r or p.startsWith(r & "/")

proc isSecretName(path: string): bool =
  let name = extractFilename(path).toLowerAscii()
  if name.len == 0: return false
  if name == ".env" or name.startsWith(".env.") or name.startsWith("secrets") or
     name == "private_strings.txt" or name == "id_rsa" or name == "id_ed25519" or
     name == "id_ecdsa" or name == "credentials" or name == "credentials.json" or
     name == ".git-credentials" or name == ".pgpass" or name == ".vault-token" or
     name == ".netrc" or name == ".npmrc" or name == ".pypirc" or
     name.endsWith(".key") or name.endsWith(".pem") or name.endsWith(".p12") or
     name.endsWith(".pfx") or name.endsWith(".kdbx"):
    return true
  "secret" in name or "password" in name or "credential" in name

proc appRoots(): seq[string] =
  let home = getHomeDir()
  if home.len > 1:
    for name in ["cerys", "think-tank", "ai-think-tank"]:
      let path = home / name
      if dirExists(path): result.add(realOf(path))
  # The checkout this binary was built from (cerys-kernel/bin/cerysd -> its root)
  try:
    let built = parentDir(parentDir(parentDir(getAppFilename())))
    if dirExists(built):
      let real = realOf(built)
      if real notin result: result.add(real)
  except OSError:
    discard
  let configured = getEnv("CERYS_APP_ROOT")
  if configured.len > 1 and dirExists(configured):
    let real = realOf(configured)
    if real notin result: result.add(real)

proc hasSensitiveBelow(path: string, private: seq[string], depth = 0): bool =
  if depth > 12: return true                      # too deep to prove safe: split it
  try:
    for kind, child in walkDir(path):
      if kind in {pcLinkToDir, pcLinkToFile}: continue
      if isSecretName(child): return true
      for place in private:
        if under(child, place): return true
      if dirExists(child):
        let base = extractFilename(child).toLowerAscii()
        if base in [".git", ".venv", "venv", "node_modules", "target"]: continue
        if hasSensitiveBelow(child, private, depth + 1): return true
  except OSError:
    return true
  false

proc addFileTree(path: string, mode: char, private: seq[string], rules: var seq[string],
                 depth = 0, filtered = true) =
  ## Add rules for one path. Directories are added whole unless a secret-looking entry sits below.
  if path.len == 0 or '\n' in path: return
  if symlinkExists(path): return
  for place in private:
    if under(path, place): return
  if isSecretName(path): return
  if not dirExists(path):
    if fileExists(path) and depth <= 32: rules.add(mode & " " & path)
    return
  let base = extractFilename(path).toLowerAscii()
  if base in [".git"]: return
  if not filtered:
    rules.add(mode & " " & path)
    return
  if base in [".venv", "venv", "node_modules", "target"]:
    rules.add(mode & " " & path)
    return
  if hasSensitiveBelow(path, private):
    try:
      for kind, child in walkDir(path):
        if kind in {pcLinkToDir, pcLinkToFile}: continue
        if child in private or isSecretName(child): continue
        addFileTree(child, mode, private, rules, depth + 1, true)
    except OSError:
      discard
  elif depth <= 32:
    rules.add(mode & " " & path)

proc isAppSource(path: string): bool =
  for root in appRoots():
    if under(path, root): return true

proc confinementRules*(private: seq[string], granted: openArray[string] = []): string =
  ## Explicit filesystem allowlist:
  ##  * read-only system trees (binaries, libraries, /etc entries, /proc, /sys);
  ##  * the application's own code read-only (secret-named files/dirs excluded);
  ##  * writable only the run's temp dir, its work dir (unless that is application source),
  ##    and explicit grants outside private/app-source trees.
  var rules: seq[string]
  for path in ["/usr", "/bin", "/sbin", "/lib", "/lib64", "/lib32", "/libx32", "/opt", "/nix",
               "/sys", "/proc", "/run/systemd/resolve"]:
    if dirExists(path):
      addFileTree(path, 'r', private, rules, filtered = false)
  # /etc: every entry read-only except the private ones (shadow, gshadow, ssh, sudoers).
  if dirExists("/etc"):
    try:
      for kind, child in walkDir("/etc"):
        if kind in {pcLinkToDir, pcLinkToFile}: continue
        addFileTree(child, 'r', private, rules, filtered = true)
    except OSError:
      discard
  # A few device nodes programs need; never the whole /dev, and no other devices.
  # (C add_rule skips nodes that don't exist or aren't ours.)
  for dev in ["/dev/null", "/dev/zero", "/dev/urandom", "/dev/random", "/dev/tty"]:
    rules.add("w " & dev)
  # Application code (plugin runner, its libraries): read-only, never writable by default.
  # The tree scan is cached: it changes rarely and would otherwise slow every small run.
  if appRuleCacheAt == 0.0 or epochTime() - appRuleCacheAt > 60.0:
    var appRules: seq[string]
    for root in appRoots():
      for part in ["plugins", "apps/cockpit/plugins", "addons", "cerys-kernel", ".venv"]:
        let path = root / part
        if dirExists(path):
          addFileTree(path, 'r', private, appRules, filtered = true)
      # Top-level files of the app root itself (never a whole-root rule that would cover secrets).
      try:
        for kind, child in walkDir(root):
          if kind == pcFile and not isSecretName(child):
            addFileTree(child, 'r', private, appRules, filtered = true)
      except OSError:
        discard
    appRuleCache = appRules.join("\n")
    appRuleCacheAt = epochTime()
  if appRuleCache.len > 0:
    rules.add(appRuleCache)
  # Granted folders (run dir, cwd/workdir, explicit grants): writable only if not app source/private.
  # A secret-looking file inside a grant is left out by splitting the tree.
  for path in granted:
    if path.len == 0 or '\n' in path: continue
    let real = realOf(path)
    if real == "/" or real.len <= 1 or isAppSource(real): continue
    var insidePrivate = false
    for place in private:
      if under(real, place):
        insidePrivate = true
        break
    if insidePrivate: continue
    addFileTree(real, 'w', private, rules, filtered = true)
  rules.join("\n")
