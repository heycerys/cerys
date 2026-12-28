#!/usr/bin/env bash
# Static portability gate: Linux-distro-agnostic userland and terminal-agnostic
# shell wiring. This does not run the app; it catches the common regressions
# that would bind a surface to one distro or one terminal.
set -euo pipefail
cd "$(dirname "$0")/.."

fail=0
ok() { printf 'ok: %s\n' "$1"; }
bad() { printf 'portability: %s\n' "$1" >&2; fail=1; }

# The integrated terminal must not assume a distro shell path; it uses $SHELL
# with PATH discovery and a POSIX fallback.
grep -q '_POSIX_PTY' apps/cockpit/pty_host.py \
  && ok "POSIX PTY imports are guarded" \
  || bad "pty_host.py is missing the POSIX PTY guard"
grep -q 'os.environ.get("SHELL")' apps/cockpit/pty_host.py \
  && grep -q 'shutil.which("bash")' apps/cockpit/pty_host.py \
  && grep -q 'shutil.which("sh")' apps/cockpit/pty_host.py \
  && ok "shell discovery uses \$SHELL then PATH bash/sh" \
  || bad "pty_host.py must discover the shell via \$SHELL and shutil.which"
for gate in addons/*/gate.sh; do
  if [ -x "$gate" ]; then "$gate" portability || fail=1; fi
done

# Attachments and state follow XDG/HOME, never a distro path.
grep -q 'XDG_STATE_HOME' apps/cockpit/attachments.py \
  && grep -q 'Path.home()' apps/cockpit/attachments.py \
  && grep -q 'getattr(os, "getuid", None)' apps/cockpit/attachments.py \
  && ok "attachment state uses XDG/HOME and guards POSIX ownership" \
  || bad "attachments.py must discover state via XDG_STATE_HOME/home and guard getuid"
grep -q 'os.defpath' apps/cockpit/pty_host.py \
  && ok "PTY environment supplies a portable default PATH" \
  || bad "pty_host.py must not depend on an inherited PATH being present"

# Editor paths must reject both POSIX and Windows absolute forms.
grep -q 'Path(text).is_absolute()' apps/cockpit/editor_data.py \
  && ok "editor rejects platform-absolute paths" \
  || bad "editor_data.py must reject absolute paths portably"

# The GUI terminal is xterm.js; the smoke exercises a real DA1 reply so fish
# (and other terminals) do not fall back to degraded features.
grep -q 'device queries' scripts/cockpit-ui-smoke.py \
  && ok "terminal device-query smoke is wired" \
  || bad "cockpit-ui-smoke.py must check a DA1 reply"

# Runtime userland must not hardcode a distro shell/interpreter or package
# manager. A /bin/sh fallback is explicitly allowed.
hits=$(grep -RInE '/(usr/)?bin/(fish|bash|python3?)([[:space:]"'"'"']|$)' \
  bin shared apps/cockpit --include='*.py' --include='*.sh' --include='*.js' \
  --include='*.svelte' --exclude-dir=node_modules --exclude-dir=target \
  --exclude-dir=dist --exclude-dir=tests 2>/dev/null |
  grep -v 'hint=' | grep -v 'check-portability' | grep -v 'venv/bin/python' || true)
if [ -n "$hits" ]; then
  bad "hardcoded distro shell/interpreter path:"
  printf '%s\n' "$hits" >&2
else
  ok "no hardcoded distro shell/interpreter paths"
fi

hits=$(grep -RInE '\b(apt-get|apt|dnf|pacman|zypper|apk)\b' \
  bin shared apps/cockpit --include='*.py' --include='*.sh' --include='*.js' \
  --include='*.svelte' --exclude-dir=node_modules --exclude-dir=target \
  --exclude-dir=dist --exclude-dir=tests 2>/dev/null |
  grep -v 'check-portability' || true)
if [ -n "$hits" ]; then
  bad "distro package manager referenced from runtime:"
  printf '%s\n' "$hits" >&2
else
  ok "no distro package-manager calls in runtime"
fi

# The app had another name until 2026-12-27. It must not come back (written so that this line doesn't match itself).
hits=$(git grep -nIE '(^|[^a-z])a[r]da|A[r]da|A[R]DA_' -- . ':!:*/vendor/*' ':!:*.dat' 2>/dev/null | cut -c1-160 || true)
if [ -n "$hits" ]; then
  bad "the app's old name is back:"
  printf '%s\n' "$hits" | head -20 >&2
else
  ok "one name for the app"
fi

if [ "$fail" -ne 0 ]; then
  echo "portability: FAILED" >&2
  exit 1
fi
echo "portability: OK"
