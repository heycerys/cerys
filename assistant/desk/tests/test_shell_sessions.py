"""P0.1 — persistent / background / PTY shell sessions (temp dirs only, no real cache)."""

import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import tools
import shell_sessions
from safety import Safety

DESK = Path(__file__).resolve().parent.parent
REPO = Path(__file__).resolve().parents[2]


def _sid(text: str) -> str:
    m = re.search(r"shell (sh\d+-[0-9a-f]+) ", text)
    assert m, text
    return m.group(1)


def _pid(text: str) -> int:
    m = re.search(r"\(pid (\d+)\)", text)
    assert m, text
    return int(m.group(1))


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # a zombie still answers kill(0); check /proc state too
    try:
        state = Path(f"/proc/{pid}/stat").read_text().split(") ", 1)[1][0]
        return state != "Z"
    except OSError:
        return False


def _spill(text: str) -> Path:
    m = re.search(r"spill: (\S+)", text)
    assert m, text
    return Path(m.group(1))


def _wait(pred, timeout=5.0, step=0.02):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        out = pred()
        if out:
            return out
        time.sleep(step)
    return pred()


class ShellTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name) / "proj"
        cls.root.mkdir()
        cls._old_cache = os.environ.get("CERYS_CACHE_DIR")
        cls._old_project = tools.PROJECT_DIR
        os.environ["CERYS_CACHE_DIR"] = str(Path(cls.tmp.name) / "cache")
        tools.PROJECT_DIR = str(cls.root)

    @classmethod
    def tearDownClass(cls):
        tools.close_auxiliary()
        tools.PROJECT_DIR = cls._old_project
        if cls._old_cache is None:
            os.environ.pop("CERYS_CACHE_DIR", None)
        else:
            os.environ["CERYS_CACHE_DIR"] = cls._old_cache
        cls.tmp.cleanup()

    def tearDown(self):
        tools.close_auxiliary()

    def test_foreground_completes_with_exit_code_and_output(self):
        out = tools.shell_start("echo fg-out; exit 3", background=False)
        self.assertIn("exited (code 3)", out)
        self.assertIn("fg-out", out)
        self.assertLess(out.index("fg-out"), 400)

    def test_foreground_timeout_stops_process(self):
        t0 = time.monotonic()
        out = tools.shell_start("sleep 30", background=False, timeout_s=1)
        self.assertLess(time.monotonic() - t0, 4.0)
        self.assertIn("timed out", out)
        self.assertRegex(out, r"exited \(signal 15\)")

    def test_cwd_is_respected(self):
        sub = self.root / "sub"
        sub.mkdir(exist_ok=True)
        out = tools.shell_start("pwd", cwd="sub", background=False)
        self.assertIn(str(sub.resolve()), out)
        self.assertIn("Error: working directory not found", tools.shell_start("ls", cwd="nope"))

    def test_background_poll_returns_incremental_output_and_exit(self):
        started = tools.shell_start("echo one; sleep 0.25; echo two")
        sid = _sid(started)
        self.assertIn(sid, tools.shell_list())
        self.assertIn("running", tools.shell_list())
        first = tools.shell_poll(sid, wait_ms=1000)
        self.assertIn("one", first)
        self.assertIn("running", first)
        end = time.monotonic() + 4
        last = first
        while time.monotonic() < end and "exited" not in last:
            last = tools.shell_poll(sid, wait_ms=500)
            if "two" in last:
                break
        self.assertIn("two", last)
        end = time.monotonic() + 4
        while time.monotonic() < end and "exited" not in last:
            last = tools.shell_poll(sid, wait_ms=500)
        self.assertIn("exited (code 0)", last)

    def test_pipe_stdin(self):
        sid = _sid(tools.shell_start("cat"))
        wrote = tools.shell_write(sid, "hello-pipe\n", wait_ms=500)
        self.assertIn("Wrote 11 bytes", wrote)
        self.assertIn("hello-pipe", wrote)
        stopped = tools.shell_stop(sid)
        self.assertIn("exited", stopped)

    def test_pty_echo_and_ctrl_c(self):
        sid = _sid(tools.shell_start("cat", tty=True))
        wrote = tools.shell_write(sid, "tty-hi\n", wait_ms=1000)
        got = [wrote]                                        # a busy computer brings it in pieces
        self.assertTrue(_wait(lambda: got[-1].rstrip().endswith("hi") or got.append(tools.shell_poll(sid, wait_ms=200))))
        self.assertIn("running", tools.shell_poll(sid, wait_ms=0))
        cut = tools.shell_write(sid, "\x03", wait_ms=1500)
        self.assertIn("Ctrl+C", cut)
        self.assertIn("exited", cut)
        self.assertIn("signal 2", cut)
        self.assertIn("already exited", tools.shell_write(sid, "x\n"))

    def test_stop_kills_process_group_including_children(self):
        mark = f"30.{os.getpid()}"                           # by its words: in the sandbox it has another number
        started = tools.shell_start(f"sleep {mark} & wait")
        sid, parent = _sid(started), _pid(started)

        def child():
            return subprocess.run(["pgrep", "-xf", f"sleep {mark}"], capture_output=True, text=True).stdout.split()
        self.assertTrue(_wait(child))
        self.assertTrue(_alive(parent))
        out = tools.shell_stop(sid)
        self.assertIn("exited", out)
        self.assertTrue(_wait(lambda: not _alive(parent) and not child(), timeout=3))

    def test_spill_file_is_complete_owner_only_and_reply_is_capped(self):
        out = tools.shell_start("python3 -c \"print('y' * 200000)\"", background=False)
        self.assertLess(len(out), 20000)
        self.assertIn("truncated", out)
        path = _spill(out)
        self.assertTrue(path.is_file())
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
        self.assertGreaterEqual(path.stat().st_size, 200000)
        self.assertNotIn("base64", out)

    def test_poll_caps_returned_chars_and_notes_spill(self):
        sid = _sid(tools.shell_start("python3 -c \"print('z' * 50000); import time; time.sleep(0.2)\""))
        out = tools.shell_poll(sid, wait_ms=1000, max_chars=2000)
        self.assertIn("truncated", out)
        self.assertLess(len(out), 3000)
        self.assertTrue(_spill(out).exists())

    def test_session_cap_prunes_exited_and_refuses_when_full(self):
        old = shell_sessions.MAX_SESSIONS
        shell_sessions.MAX_SESSIONS = 2
        try:
            a = _sid(tools.shell_start("cat"))
            b = _sid(tools.shell_start("cat"))
            full = tools.shell_start("cat")
            self.assertIn("too many shell sessions", full)
            tools.shell_stop(a)
            c = _sid(tools.shell_start("cat"))
            self.assertNotEqual(c, a)
            self.assertIn(c, tools.shell_list())
            tools.shell_stop(b)
            tools.shell_stop(c)
        finally:
            shell_sessions.MAX_SESSIONS = old

    def test_unknown_session_errors(self):
        self.assertIn("unknown shell session", tools.shell_poll("nope"))
        self.assertIn("unknown shell session", tools.shell_write("nope", "x"))
        self.assertIn("unknown shell session", tools.shell_stop("nope"))
        self.assertIn("unsupported signal", tools.shell_stop("nope", "BOGUS"))

    def test_close_auxiliary_kills_running_sessions(self):
        started = tools.shell_start("sleep 30")
        sid, pid = _sid(started), _pid(started)
        self.assertTrue(_alive(pid))
        tools.close_auxiliary()
        self.assertTrue(_wait(lambda: not _alive(pid), timeout=3))
        self.assertEqual(tools.shell_list(), "No shell sessions.")


class ShellSafetyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve() / "proj"
        self.root.mkdir()
        self.attach = (Path(self.tmp.name) / "attachments").resolve()
        self.attach.mkdir()
        self.ask = Safety([self.root], trust=False)
        self.ask.boxed = lambda: True
        self.trust = Safety([self.root], trust=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_plan_mode_blocks_start_write_stop_but_allows_poll_list(self):
        for tool, args in (("shell_start", {"command": "ls"}),
                           ("shell_write", {"session_id": "sh1", "input": "ls\n"}),
                           ("shell_stop", {"session_id": "sh1"})):
            self.assertEqual(self.ask.check("plan", tool, args)[0], "blocked", tool)
        for tool, args in (("shell_poll", {"session_id": "sh1"}), ("shell_list", {})):
            self.assertEqual(self.ask.check("plan", tool, args)[0], "allow", tool)

    def test_ask_mode_confirms_shell_write_every_time_and_dangerous_start(self):
        self.assertEqual(self.ask.check("chat", "shell_write",
                                        {"session_id": "s", "input": "ls\n"})[0], "confirm")
        self.assertEqual(self.ask.check("chat", "shell_write",
                                        {"session_id": "s", "input": "rm -rf /"})[0], "confirm")
        self.assertEqual(self.ask.check("chat", "shell_start",
                                        {"command": "echo hi"})[0], "allow")
        self.assertEqual(self.ask.check("chat", "shell_start",
                                        {"command": "rm -rf /"})[0], "confirm")

    def test_trust_mode_allows_normal_but_keeps_hard_floor(self):
        self.assertEqual(self.trust.check("chat", "shell_start",
                                          {"command": "echo hi"})[0], "allow")
        self.assertEqual(self.trust.check("chat", "shell_write",
                                          {"session_id": "s", "input": "ls\n"})[0], "allow")
        for cmd in ("rm -rf /", "mkfs.ext4 /dev/sdb1", "shutdown -h now"):
            self.assertEqual(self.trust.check("chat", "shell_start", {"command": cmd})[0],
                             "confirm", cmd)
            self.assertEqual(self.trust.check("chat", "shell_write",
                                              {"session_id": "s", "input": cmd + "\n"})[0],
                             "confirm", cmd)

    def test_own_source_still_needs_the_grant(self):
        cmd = f"sed -i s/a/b/ {REPO / 'desk' / 'shell_sessions.py'}"
        self.assertEqual(self.trust.check("chat", "shell_start", {"command": cmd})[0], "confirm")
        self.assertEqual(self.trust.check("chat", "shell_write",
                                          {"session_id": "s", "input": cmd + "\n"})[0], "confirm")

    def test_read_only_attachment_cwd_is_blocked(self):
        verdict, reason = self.ask.check("chat", "shell_start",
                                         {"command": "ls", "cwd": str(self.attach)})
        self.assertEqual(verdict, "confirm")  # outside roots in ask mode
        self.ask.read_roots.append(self.attach)
        verdict, reason = self.ask.check("chat", "shell_start",
                                         {"command": "ls", "cwd": str(self.attach)})
        self.assertEqual(verdict, "blocked")
        self.assertIn("read-only attachment", reason)

    def test_tools_are_registered_and_typed(self):
        schema = {t["function"]["name"]: t["function"] for t in tools.build_ollama_tools()}
        start = schema["shell_start"]["parameters"]["properties"]
        self.assertEqual(start["tty"]["type"], "boolean")
        self.assertEqual(start["background"]["type"], "boolean")
        self.assertEqual(start["timeout_s"]["type"], "integer")
        self.assertIn("command", schema["shell_start"]["parameters"]["required"])
        self.assertEqual(schema["shell_poll"]["parameters"]["properties"]["wait_ms"]["type"], "integer")
        self.assertIn("shell_list", tools.TOOLS)


class ShellLifecycleTest(unittest.TestCase):
    """Process-level checks: session close and headless --task leave no process behind."""

    def test_session_close_and_headless_cleanup(self):
        tmp = tempfile.TemporaryDirectory()
        try:
            env = dict(os.environ)
            env.update({
                "CERYS_DESK_CONFIG_DIR": str(Path(tmp.name) / "cfg"),
                "CERYS_USER_MEMORY": str(Path(tmp.name) / "mem.md"),
                "CERYS_APP_PEER_DIR": str(Path(tmp.name) / "peers"),
                "CERYS_VOICE_FILE": str(Path(tmp.name) / "voice.json"),
                "CERYS_ACTIVITY": "0",
                "CERYS_CACHE_DIR": str(Path(tmp.name) / "cache"),
                "CERYS_BRAIN_URL": "http://127.0.0.1:9",
                "CERYS_ENGINE_CONFIG": str(Path(tmp.name) / "engine.json"),
                "CERYS_NO_ECHO_CANCEL": "1",
            })
            root = Path(tmp.name) / "proj"
            root.mkdir()
            script = r'''
import os, time, sys
sys.path.insert(0, os.environ["DESK"])
import tools, cerys, session as session_mod

def alive(pid):
    try:
        st = open(f"/proc/{pid}/stat").read().split(") ", 1)[1][0]
        return st != "Z"
    except OSError:
        return False

s = session_mod.CerysSession()
out = tools.shell_start("sleep 30")
sid = out.split()[2]
pid = int(out.split("(pid ")[1].split(")")[0])
s.close()
for _ in range(50):
    if not alive(pid):
        break
    time.sleep(0.05)
print("SESSION", not alive(pid))
alive_pids = []
def fake_chat(task, ctx):
    o = tools.shell_start("sleep 30")
    alive_pids.append(int(o.split("(pid ")[1].split(")")[0]))
    return "done"
cerys.chat = fake_chat
cerys.run_headless("t", ".", None)
for _ in range(50):
    if not any(alive(p) for p in alive_pids):
        break
    time.sleep(0.05)
print("HEADLESS", not any(alive(p) for p in alive_pids))
'''
            env["DESK"] = str(DESK)
            r = subprocess.run([sys.executable, "-c", script], env=env, cwd=str(root),
                               capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr[-2000:])
            self.assertIn("SESSION True", r.stdout)
            self.assertIn("HEADLESS True", r.stdout)
        finally:
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
