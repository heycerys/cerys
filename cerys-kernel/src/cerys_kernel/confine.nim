## What a sandboxed run may open: everything the user can, except the
## places that hold keys, sessions and other private state.
##
## Landlock only knows "allow this path and all below it". To leave one folder
## out, its parents are walked and everything beside it is allowed. So a sandbox
## can't list `/` or the home folder itself, and can't create a file right in
## them; what lies below works as before.

import std/[os, strutils]
from std/posix import getuid

const shimDirectory = currentSourcePath().parentDir

{.passC: "-I" & shimDirectory.}
{.compile: "landlock_shim.c".}

proc landlockAbi*(): cint {.
  importc: "sandbox_landlock_abi", header: "landlock_shim.h", sideEffect.}

proc applyLandlock*(rules: cstring): cint {.
  importc: "sandbox_apply_landlock", header: "landlock_shim.h", sideEffect.}
  ## `0` when applied (or when this kernel has no Landlock), else `-1`.

const PrivateHome* = [
  # keys and sign-ins
  ".ssh", ".gnupg", ".pki", ".password-store", ".local/share/keyrings",
  ".aws", ".azure", ".kube", ".docker", ".config/gh", ".config/gcloud",
  ".config/git/credentials", ".git-credentials", ".netrc", ".npmrc",
  ".pypirc", ".pgpass", ".vault-token",
  # browsers and mail
  ".mozilla", ".thunderbird", ".config/mozilla", ".config/chromium",
  ".config/google-chrome", ".config/BraveSoftware",
  # Cerys Desktop, Cerys and other agents
  ".config/cerys-desktop", ".local/state/cerys-desktop", ".local/state/cerys-edit", ".config/cerys",
  ".local/share/cerys", ".claude", ".claude.json",
  # what was typed in a shell
  ".bash_history", ".zsh_history", ".python_history", ".local/share/fish"]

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

proc confinementRules*(private: seq[string], granted: openArray[string] = []): string =
  ## The rules for one run. `granted` is the run's own temp folder and its working
  ## folder, which was part of what the human approved. The home folder's own files and its hidden folders
  ## (`.bashrc`, `.config/autostart`...) can be read but not changed.
  let home = realOf(getHomeDir())
  var rules: seq[string]

  proc holdsPrivate(path: string): bool =
    let below = if path == "/": "/" else: path & "/"
    for place in private:
      if place.startsWith(below): return true

  proc walk(dir: string, mode: char) =
    for kind, path in walkDir(dir):
      if kind in {pcLinkToDir, pcLinkToFile} or '\n' in path or path in private:
        continue                 # a link's target is judged where it really is
      let here =
        if dir == home and (kind == pcFile or extractFilename(path).startsWith(".")): 'r'
        else: mode
      if kind == pcDir and holdsPrivate(path): walk(path, here)
      else: rules.add(here & " " & path)

  walk("/", 'w')
  for path in granted:
    let real = realOf(path)
    if '\n' notin real and not holdsPrivate(real): rules.add("w " & real)
  rules.join("\n")
