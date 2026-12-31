"""A tmux-backed workspace of module tabs.

The workspace is presentation and process supervision, not authority.  It owns
one tmux server (``-L cerys`` by default) with one window per ready surface;
the tab bar is tmux's status line and ``Alt+1..9`` select the first nine
windows.  Detach and reattach are tmux's, so a module keeps its state.

Nothing here reads or writes Cerys Desktop credentials beyond the entry gate the
caller already passed.  The tmux socket directory is checked to be owner-only
before the session is trusted.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from shared.surfaces import Surface


class WorkspaceError(RuntimeError):
    """The workspace could not be started, inspected or trusted."""


def _default_server() -> str:
    return os.environ.get("CERYS_APP_TMUX_SERVER", "cerys").strip() or "cerys"


def _default_session() -> str:
    return os.environ.get("CERYS_APP_WORKSPACE_SESSION", "cerys").strip() or "cerys"


class TmuxWorkspace:
    """One tmux session whose windows are the ready surfaces."""

    def __init__(
        self,
        *,
        session: str | None = None,
        server: str | None = None,
        tmux: str | None = None,
        run=None,
        passthrough=None,
    ):
        self.session = session or _default_session()
        self.server = server or _default_server()
        self.tmux = tmux or shutil.which("tmux") or "tmux"
        self._run = run or self._subprocess
        self._passthrough_run = passthrough or self._subprocess_passthrough

    # -- process plumbing -------------------------------------------------

    def available(self) -> bool:
        return bool(shutil.which(self.tmux) or Path(self.tmux).exists())

    def _subprocess(self, argv, timeout=10.0):
        try:
            return subprocess.run(argv, text=True, capture_output=True,
                                  timeout=timeout)
        except FileNotFoundError as exc:
            raise WorkspaceError("tmux is not installed") from exc
        except subprocess.TimeoutExpired as exc:
            raise WorkspaceError(f"tmux did not answer within {timeout:.0f}s") from exc

    def _subprocess_passthrough(self, argv):
        try:
            return subprocess.run(argv)
        except FileNotFoundError as exc:
            raise WorkspaceError("tmux is not installed") from exc

    def _cmd(self, *args, check=True, timeout=10.0):
        argv = [self.tmux, "-L", self.server, *map(str, args)]
        proc = self._run(argv, timeout=timeout)
        if check and getattr(proc, "returncode", 0) != 0:
            detail = (getattr(proc, "stderr", "") or
                      getattr(proc, "stdout", "") or "").strip()
            raise WorkspaceError(detail or f"tmux exited {proc.returncode}")
        return proc

    def _text(self, *args) -> str:
        proc = self._cmd(*args)
        return (getattr(proc, "stdout", "") or "").strip()

    # -- lifecycle --------------------------------------------------------

    def has_session(self) -> bool:
        if not self.available():
            return False
        try:
            proc = self._cmd("has-session", "-t", self.session, check=False)
        except WorkspaceError:
            return False
        return getattr(proc, "returncode", 1) == 0

    def _new_session(self, first: Surface) -> None:
        argv = [self.tmux, "-L", self.server, "-f", "/dev/null",
                "new-session", "-d", "-s", self.session,
                "-n", first.id]
        if first.cwd and first.cwd.is_dir():
            argv += ["-c", str(first.cwd)]
        argv += ["--", *first.cmd]
        proc = self._run(argv, timeout=10.0)
        if getattr(proc, "returncode", 0) != 0:
            detail = (getattr(proc, "stderr", "") or "").strip()
            raise WorkspaceError(detail or "tmux session did not start")

    def _set_options(self) -> None:
        options = [
            ("base-index", "1"),
            ("pane-base-index", "1"),
            ("renumber-windows", "on"),
            ("allow-rename", "off"),
            ("automatic-rename", "off"),
            ("remain-on-exit", "on"),
            ("history-limit", "10000"),
            ("focus-events", "on"),
            ("set-titles", "on"),
            ("set-titles-string", "cerys · #W"),
            ("default-terminal", "tmux-256color"),
            ("status-interval", "2"),
            ("status-left-length", "24"),
            ("status-left", " cerys "),
            ("status-right", "#{?client_prefix,prefix,} %H:%M "),
            ("window-status-format",
             " #I #W#{?pane_dead,#[fg=red] ✗#[default],} "),
            ("window-status-current-format",
             "#[reverse] #I #W#{?pane_dead,#[fg=red] ✗#[default],} #[default]"),
            ("window-status-activity-style", "fg=yellow"),
            ("window-status-bell-style", "fg=yellow"),
        ]
        for key, value in options:
            self._cmd("set-option", "-g", key, value, check=False)
        # Truecolor when the host terminal advertises it.  Best effort: an old
        # tmux without terminal-features must still run the workspace.
        self._cmd("set-option", "-g", "terminal-features", ",*:RGB", check=False)

    def ensure(self, surfaces: list[Surface]) -> None:
        """Create or reconcile the session.  Idempotent."""
        if not self.available():
            raise WorkspaceError(
                "tmux is required for the workspace; install it or use "
                "`cerys-desktop --menu`")
        ready = [surface for surface in surfaces if surface.ready and surface.cmd]
        if not ready:
            raise WorkspaceError("no ready surfaces to open")

        if not self.has_session():
            first = ready[0]
            self._new_session(first)
            # tmux has no server until the first session exists; options set
            # before that are silently dropped.
            self._set_options()
        else:
            self._set_options()

        existing = {window["name"] for window in self.windows()}
        for surface in ready:
            if surface.id in existing:
                continue
            # Trailing colon: target the session, not its current window.
            # tmux 3.8 resolves a bare session name to the active window's
            # index and fails with "index N in use".
            args = ["new-window", "-d", "-t", f"{self.session}:", "-n", surface.id]
            if surface.cwd and surface.cwd.is_dir():
                args += ["-c", str(surface.cwd)]
            self._cmd(*args, "--", *surface.cmd)

        self.verify_permissions()
        self._bind_tabs()

    def _bind_tabs(self) -> None:
        """Alt+1..9 -> the first nine windows, by their real index."""
        for position, window in enumerate(self.windows()[:9], 1):
            self._cmd("bind", "-n", f"M-{position}", "select-window",
                      "-t", f"{self.session}:{window['index']}", check=False)
        self._cmd("bind", "-n", "M-0", "last-window", check=False)

    def windows(self) -> list[dict]:
        if not self.has_session():
            return []
        text = self._text("list-windows", "-t", self.session,
                          "-F", "#{window_index}\t#{window_name}\t#{window_active}\t#{pane_dead}")
        rows = []
        for line in text.splitlines():
            parts = line.split("\t")
            if len(parts) < 3:
                continue
            try:
                index = int(parts[0])
            except ValueError:
                continue
            rows.append({"index": index, "name": parts[1],
                         "active": parts[2] == "1",
                         "dead": len(parts) > 3 and parts[3] == "1"})
        return rows

    def respawn(self, surface: Surface) -> None:
        """Restart one exited module pane in place and focus its tab.

        ``remain-on-exit`` keeps the pane (and its error output) visible until
        the human or a tool asks for a fresh process.
        """
        if not surface.cmd:
            raise WorkspaceError(f"{surface.id} has no command to respawn")
        for window in self.windows():
            if window["name"] != surface.id:
                continue
            self._cmd("respawn-pane", "-k", "-t",
                      f"{self.session}:{window['index']}", "--", *surface.cmd)
            self.focus(surface.id)
            return
        raise WorkspaceError(f"{surface.id} is not open in the workspace")

    def attached_clients(self) -> int:
        if not self.has_session():
            return 0
        text = self._text("list-clients", "-F", "#{client_tty}")
        return len([line for line in text.splitlines() if line.strip()])

    def client_activity(self) -> int | None:
        """Epoch seconds of the most recent client input, or None."""
        if not self.has_session():
            return None
        text = self._text("list-clients", "-F", "#{client_activity}")
        values = []
        for line in text.splitlines():
            try:
                values.append(int(line.strip()))
            except ValueError:
                continue
        return max(values) if values else None

    def focus(self, surface_id: str) -> None:
        for window in self.windows():
            if window["name"] == surface_id:
                self._cmd("select-window", "-t", f"{self.session}:{window['index']}")
                return
        raise WorkspaceError(f"{surface_id} is not open in the workspace")

    def grouped_session(self, surface_id: str) -> str:
        """Create/reuse a grouped session with this module's window current.

        Kitty tabs attach to their own grouped session, so each native tab has
        an independent current window while every session still shares the same
        windows and the tmux server remains the state holder.
        """
        window = next((w for w in self.windows() if w["name"] == surface_id), None)
        if window is None:
            raise WorkspaceError(f"{surface_id} is not open in the workspace")
        name = f"{self.session}-view-{surface_id}"
        proc = self._cmd("has-session", "-t", name, check=False)
        if getattr(proc, "returncode", 1) != 0:
            self._cmd("new-session", "-d", "-s", name, "-t", self.session)
        self._cmd("select-window", "-t", f"{name}:{window['index']}")
        return name

    def open(self, surface: Surface, surfaces: list[Surface] | None = None) -> None:
        """Make one surface visible, starting the workspace if necessary."""
        self.ensure(surfaces if surfaces is not None else [surface])
        self.focus(surface.id)

    def attach(self, *, control: bool = False) -> int:
        if not self.has_session():
            raise WorkspaceError("the workspace is not running")
        argv = [self.tmux, "-L", self.server]
        if control:
            argv.append("-CC")
        argv += ["attach-session", "-t", self.session]
        proc = self._passthrough_run(argv)
        return int(getattr(proc, "returncode", 0) or 0)

    def detach_clients(self) -> None:
        if not self.has_session():
            return
        self._cmd("detach-client", "-s", self.session, check=False)
        # Also detach clients attached to grouped sessions (e.g. Kitty tabs).
        proc = self._cmd("list-clients", "-F", "#{client_tty}\t#{session_name}", check=False)
        prefix = f"{self.session}-view-"
        for line in (getattr(proc, "stdout", "") or "").splitlines():
            tty, _, sess = line.partition("\t")
            if tty.strip() and (sess == self.session or sess.startswith(prefix)):
                self._cmd("detach-client", "-t", tty.strip(), check=False)

    def stop(self) -> None:
        if self.has_session():
            self._cmd("kill-server", check=False)

    def status(self) -> dict:
        running = self.has_session()
        return {
            "session": self.session,
            "server": self.server,
            "running": running,
            "windows": self.windows(),
            "attached": self.attached_clients() if running else 0,
        }

    def socket_path(self) -> Path | None:
        if not self.has_session():
            return None
        try:
            text = self._text("display-message", "-p", "-t", self.session,
                              "#{socket_path}")
        except WorkspaceError:
            return None
        return Path(text) if text else None

    def verify_permissions(self) -> None:
        """Refuse a session whose socket directory is group/other accessible."""
        path = self.socket_path()
        if path is None:
            return
        parent = path.parent
        try:
            st = parent.stat()
            mode = st.st_mode
        except OSError as exc:
            raise WorkspaceError(f"cannot stat the tmux socket directory: {exc}") from exc
        if st.st_uid != os.getuid():
            raise WorkspaceError(
                f"tmux socket directory is not owned by this user: {parent}")
        if mode & 0o077:
            raise WorkspaceError(
                f"tmux socket directory is not owner-only: {parent} "
                f"(mode {mode & 0o777:o}); set TMUX_TMPDIR to a 0700 directory")
