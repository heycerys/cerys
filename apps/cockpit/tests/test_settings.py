"""The Settings page's commands: preferences, the password change, the network log and program keys."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from apps.cockpit.gateway import ALLOWED_COMMANDS, EventHub, FakeSession, SessionHost, dispatch_command  # noqa: E402
from shared import egress, settings, state_crypto  # noqa: E402
from shared.auth import password as password_mod  # noqa: E402
from shared.auth.entry_gate import AuthError, EntryGate  # noqa: E402
from shared.planner import PlannerStore  # noqa: E402
from shared.version import VERSION  # noqa: E402
from apps.cockpit.tests.cheap_passwords import setUpModule, tearDownModule  # noqa: E402,F401

OLD, NEW, OTHER = "old login password", "new login password", "another data password"

KEYS_SCRIPT = '''
import re, os
from pathlib import Path
NAME = re.compile(r"^[a-z][a-z0-9-]{0,23}$")
def keys_dir(): return Path(os.environ["CERYS_DOOR_KEYS"])
def listing(): return [(p.stem, "today") for p in sorted(keys_dir().glob("*.key"))]
def add(name, replace=False):
    path = keys_dir() / f"{name}.key"
    path.write_text("cerys-mk-THE-SECRET")
    return path
def revoke(name): (keys_dir() / f"{name}.key").unlink()
'''


class SettingsCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        for name in ("run", "keys", "cerys/desk", "cerys/scripts"):
            (self.home / name).mkdir(parents=True, mode=0o700)
        (self.home / "cerys/scripts/model_keys.py").write_text(KEYS_SCRIPT)
        env = patch.dict(os.environ, {
            "XDG_STATE_HOME": str(self.home / "state"), "XDG_RUNTIME_DIR": str(self.home / "run"),
            "XDG_CONFIG_HOME": str(self.home / "config"), "CERYS_APP_EDITOR_ROOT": str(self.home),
            "CERYS_APP_DESK_DIR": str(self.home / "cerys/desk"), "CERYS_DOOR_KEYS": str(self.home / "keys"),
            "PYTHONDONTWRITEBYTECODE": "1"})
        env.start()
        self.addCleanup(env.stop)
        for name in ("CERYS_APP_STATE_KEY_FILE", "CERYS_APP_STATE_RUNTIME_KEY", "CERYS_APP_EGRESS_DIR", "CERYS_APP_PLANNER_DIR"):
            os.environ.pop(name, None)
        self.gate = EntryGate()
        self.gate.enrol("owner", OLD)
        self.gate.verify(OLD)
        self.host = SessionHost(FakeSession(), EventHub(), self.gate)
        self.addCleanup(self.host.close)

    def run_command(self, kind, **fields):
        self.assertIn(kind, ALLOWED_COMMANDS)
        return dispatch_command(self.host, {"type": kind, **fields})

    def opens(self, password):
        """Whether this password logs in, without its backoff getting in the way."""
        self.gate._clear_attempts()
        try:
            self.gate.verify(password)
            return True
        except AuthError:
            self.gate._clear_attempts()
            return False


class PreferencesTest(SettingsCase):
    def test_everything_survives_a_restart(self):
        wanted = {"theme": "graphite", "start_tab": "planner", "fullscreen": True, "autolock_min": 5}
        self.run_command("settings_set", **wanted)
        self.host = SessionHost(FakeSession(), EventHub(), EntryGate())
        self.assertEqual(self.run_command("settings_get")["prefs"], wanted)
        mode = stat.S_IMODE(settings.path().stat().st_mode)
        self.assertEqual(mode, 0o600)

    def test_a_wrong_value_is_refused_and_nothing_is_saved(self):
        for bad in ({"theme": "neon"}, {"start_tab": "../etc"}, {"fullscreen": 1}, {"autolock_min": 0},
                    {"autolock_min": 9999}, {"autolock_min": True}, {"autolock_min": "30"}, {"theme": []}):
            with self.subTest(bad), self.assertRaises(ValueError) as caught:
                self.run_command("settings_set", **{"start_tab": "planner", **bad})
            self.assertGreater(len(str(caught.exception)), 10)
        self.assertFalse(settings.path().exists())

    def test_a_damaged_file_or_field_reads_as_the_default(self):
        self.run_command("settings_set", theme="widow", autolock_min=5)
        data = json.loads(settings.path().read_text())
        settings.path().write_text(json.dumps({**data, "autolock_min": 100000, "extra": 1}))
        self.assertEqual(settings.load(), {"theme": "widow", "start_tab": "home", "fullscreen": False, "autolock_min": 30})
        settings.path().write_text("{ not json")
        self.assertEqual(settings.autolock_seconds(), 1800)

    def test_auto_lock_time_reaches_the_gate(self):
        self.run_command("settings_set", autolock_min=5)
        now = [1000.0]
        gate = EntryGate(clock=lambda: now[0])
        gate.verify(OLD)
        now[0] += 299
        self.assertIsNotNone(gate.check_session())
        now[0] += 299
        self.assertIsNotNone(gate.check_session(touch=False))
        now[0] += 2
        self.assertIsNone(gate.check_session())

    def test_thinking_level(self):
        self.assertEqual(self.run_command("settings_think", level="low")["think"], "low")
        with self.assertRaises(ValueError):
            self.run_command("settings_think", level="extreme")
        self.assertEqual(self.run_command("settings_get")["cerys"]["think"], "low")

    def test_unknown_settings_command(self):
        with self.assertRaises(Exception):
            dispatch_command(self.host, {"type": "settings_everything"})

    def test_version_has_one_source(self):
        self.assertEqual(self.run_command("settings_get")["about"]["version"], VERSION)
        window = ROOT / "apps/cockpit/src-tauri"
        for name in ("Cargo.toml", "Cargo.lock"):          # the window can't read shared/version.py
            self.assertIn(f'name = "cerys-cockpit"\nversion = "{VERSION}"\n', (window / name).read_text())
        for name in ("package.json", "ui/package.json", "src-tauri/tauri.conf.json"):
            self.assertNotIn('"version"', (window.parent / name).read_text())
        ui = ROOT / "apps/cockpit/ui/src"
        self.assertEqual([p.name for p in ui.rglob("*.svelte") if f"v{VERSION}" in p.read_text()], [])


class PasswordTest(SettingsCase):
    def change(self, old=OLD, new=NEW, **more):
        return self.run_command("settings_password", old=old, new=new, **more)

    def sealed(self, password=OLD):
        state_crypto.init_state_key(password)
        state_crypto.unlock_state_key(password)
        PlannerStore().save_note(None, title="kept", body="still readable", tags=[], pinned=False, rev=None)
        self.raw_key = state_crypto.load_runtime_key()

    def assert_data_opens_with(self, password):
        state_crypto.lock_state()
        self.assertEqual(state_crypto.unlock_state_key(password), self.raw_key)
        self.assertEqual(len(PlannerStore().notes(None)["notes"]), 1)

    def test_without_encryption(self):
        self.assertEqual(self.change(), {"changed": True, "state": "none"})
        self.assertTrue(self.opens(NEW))
        self.assertFalse(self.opens(OLD))
        self.assertFalse(state_crypto.key_path().exists())

    def test_both_passwords_change_together_and_the_data_stays_readable(self):
        self.sealed()
        self.assertEqual(self.change(), {"changed": True, "state": "unlocked"})
        self.assertTrue(self.opens(NEW))
        self.assert_data_opens_with(NEW)
        with self.assertRaises(state_crypto.WrongPassword):
            state_crypto.unlock_state_key(OLD)
        self.assertEqual([p.name for p in state_crypto.key_path().parent.iterdir()], ["state.key"])
        self.assertEqual(stat.S_IMODE(state_crypto.key_path().stat().st_mode), 0o600)

    def test_it_works_while_the_data_is_locked(self):
        self.sealed()
        state_crypto.lock_state()
        self.assertEqual(self.change()["state"], "locked")
        self.assert_data_opens_with(NEW)

    def test_a_wrong_current_password_changes_nothing_and_backs_off(self):
        self.sealed()
        before = state_crypto.key_path().read_bytes()
        with self.assertRaises(ValueError) as caught:
            self.change(old="not the password")
        self.assertIn("current password is wrong; try again in 1 s", str(caught.exception))
        with self.assertRaises(ValueError) as caught:
            self.change()
        self.assertIn("too many failed attempts", str(caught.exception))
        self.assertEqual(state_crypto.key_path().read_bytes(), before)
        self.assertTrue(self.opens(OLD))

    def test_a_bad_new_password_changes_nothing(self):
        self.sealed()
        before = state_crypto.key_path().read_bytes()
        for bad in ("short", "x" * 2000, "unpaired \ud800 surrogate"):
            with self.subTest(bad[:20]), self.assertRaises(ValueError) as caught:
                self.change(new=bad)
            self.assertNotIn(bad, str(caught.exception))
            self.assertNotIn("surrogate", str(caught.exception))
        self.assertEqual(state_crypto.key_path().read_bytes(), before)
        self.assertTrue(self.opens(OLD))

    def test_data_with_its_own_password_asks_for_it(self):
        self.sealed(OTHER)
        answer = self.change()
        self.assertTrue(answer["need_data_password"])
        self.assertEqual(self.gate.retry_after(), 0, "not asked for yet, so not a wrong guess")
        self.assertTrue(self.opens(OLD))
        for expected in (1, 2):                    # guessing the data's password waits longer each time
            with self.assertRaises(ValueError):
                self.change(data_password="wrong data password")
            self.assertAlmostEqual(self.gate.retry_after(), expected, delta=0.9)
            data = json.loads(self.gate.attempts.read_text())
            self.gate.attempts.write_text(json.dumps({**data, "locked_until": 0}))
            os.chmod(self.gate.attempts, 0o600)
        self.assert_data_opens_with(OTHER)
        self.assertTrue(self.change(data_password=OTHER)["changed"])
        self.assertTrue(self.opens(NEW))
        self.assert_data_opens_with(NEW)

    def test_a_login_that_cannot_be_saved_puts_the_key_back(self):
        self.sealed()
        before = state_crypto.key_path().read_bytes()
        with patch("shared.auth.entry_gate._write_json", side_effect=OSError(28, "No space left on device")), \
                self.assertRaises(ValueError) as caught:
            self.change()
        self.assertIn("No space left", str(caught.exception))
        self.assertEqual(state_crypto.key_path().read_bytes(), before)
        self.assertTrue(self.opens(OLD))
        self.assert_data_opens_with(OLD)

    def test_a_key_file_that_cannot_be_written_changes_nothing(self):
        self.sealed()
        before = state_crypto.key_path().read_bytes()
        for broken in ("os.replace", "tempfile.mkstemp", "os.fsync"):
            with self.subTest(broken), patch(f"shared.state_crypto.{broken}", side_effect=OSError(28, "No space left")), \
                    self.assertRaises(ValueError):
                self.change()
            self.assertEqual(state_crypto.key_path().read_bytes(), before)
        self.assertTrue(self.opens(OLD))
        self.assert_data_opens_with(OLD)

    def test_a_new_key_file_that_does_not_open_is_never_used(self):
        self.sealed()
        before = state_crypto.key_path().read_bytes()
        with patch("shared.state_crypto.wrap_key", return_value=state_crypto.wrap_key(NEW, b"x" * 32)), \
                self.assertRaises(ValueError) as caught:
            self.change()
        self.assertIn("nothing was changed", str(caught.exception))
        self.assertEqual(state_crypto.key_path().read_bytes(), before)

    def test_a_kill_at_any_moment_loses_nothing(self):
        """Really kill the process at each step. One of the two passwords must open each file."""
        program = """
import os, sys
sys.path.insert(0, sys.argv[1])
step, seen = int(sys.argv[2]), 0
real = {name: getattr(os, name) for name in ("replace", "fsync", "unlink", "open")}
def stop(name):
    def call(*a, **k):
        global seen
        seen += 1
        if seen == step:
            os._exit(9)
        return real[name](*a, **k)
    return call
from shared import state_crypto
from shared.auth import password, entry_gate
for module in (state_crypto, entry_gate):           # as cheap_passwords; the tests' package would move the state folder
    module.OPSLIMIT, module.MEMLIMIT = 1, 8 * 1024 * 1024
for name in real:
    setattr(os, name, stop(name))
password.change_password(entry_gate.EntryGate(), sys.argv[3], sys.argv[4])
"""
        self.sealed()
        login, key = self.gate.credentials.read_bytes(), state_crypto.key_path().read_bytes()
        killed, mixed = 0, 0
        for step in range(1, 80):
            self.gate._clear_attempts()
            state_crypto._write_private(self.gate.credentials, login)
            state_crypto._write_private(state_crypto.key_path(), key)
            done = subprocess.run([sys.executable, "-c", program, str(ROOT), str(step), OLD, NEW],
                                  capture_output=True, text=True)
            logs_in = [p for p in (OLD, NEW) if self.opens(p)]
            self.assertEqual(len(logs_in), 1, f"step {step}")
            state_crypto.lock_state()
            opened = []
            for attempt in (OLD, NEW):
                try:
                    self.assertEqual(state_crypto.unlock_state_key(attempt), self.raw_key)
                    opened.append(attempt)
                except state_crypto.WrongPassword:
                    pass
            self.assertEqual(len(opened), 1, f"step {step}")
            mixed += opened != logs_in
            if done.returncode == 0:
                self.assertEqual((logs_in, opened), ([NEW], [NEW]))
                break
            self.assertEqual(done.returncode, 9, done.stderr)
            killed += 1
        else:
            self.fail("the change never finished")
        self.assertGreater(killed, 5)
        # After the worst moment the login works, and the page can bring the two together again.
        self.assertGreater(mixed, 0)
        self.gate._clear_attempts()
        state_crypto._write_private(self.gate.credentials, login)
        self.assertTrue(self.change()["need_data_password"])
        self.assertTrue(self.change(data_password=NEW)["changed"])
        self.assert_data_opens_with(NEW)

    def test_two_changes_at_once(self):
        self.sealed()
        results = []

        def go(new):
            try:
                results.append(self.change(new=new)["changed"] and new)
            except ValueError:
                pass
        threads = [threading.Thread(target=go, args=(f"new password number {n}",)) for n in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertGreaterEqual(len(results), 1)
        self.gate._clear_attempts()
        winner = next(r for r in results if self.opens(r))
        self.assert_data_opens_with(winner)

    def test_the_terminal_command_does_the_same(self):
        self.sealed()
        from shared.auth import cli
        with patch("shared.auth.cli.getpass.getpass", side_effect=[OLD, NEW, NEW]), patch("builtins.print"):
            self.assertEqual(cli.main(["set-password"]), 0)
        self.assertTrue(self.opens(NEW))
        self.assert_data_opens_with(NEW)

    def test_a_gate_in_another_folder_leaves_the_key_alone(self):
        self.sealed()
        before = state_crypto.key_path().read_bytes()
        from shared.auth import cli
        other = self.home / "elsewhere"
        EntryGate(other, other).enrol("owner", OLD)
        with patch("shared.auth.cli.getpass.getpass", side_effect=[OLD, NEW, NEW]), patch("builtins.print"):
            self.assertEqual(cli.main(["--state-root", str(other), "set-password"]), 0)
        self.assertEqual(state_crypto.key_path().read_bytes(), before)

    def test_no_password_is_kept_or_repeated(self):
        self.sealed()
        said = [self.change(), self.run_command("settings_get")]
        with self.assertRaises(ValueError) as caught:
            self.change(old="a wrong secret", new="another secret")
        said.append(str(caught.exception))
        text = json.dumps(said)
        for secret in (OLD, NEW, "a wrong secret", "another secret"):
            self.assertNotIn(secret, text)
            self.assertEqual([str(p) for p in self.home.rglob("*")
                              if p.is_file() and secret.encode() in p.read_bytes()], [])

    def test_module_reports_the_lock_file(self):
        fd = os.open(self.gate.root / "password.lock", os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        password_mod.fcntl.flock(fd, password_mod.fcntl.LOCK_EX)
        with self.assertRaises(ValueError) as caught:
            self.change()
        self.assertIn("somewhere else", str(caught.exception))
        self.assertTrue(self.opens(OLD))


class LogAndKeysTest(SettingsCase):
    def test_clearing_the_network_log(self):
        egress.record(destination="example.com:443", purpose="test.call", data_class="public")
        (egress.ledger_dir() / "keep.txt").write_text("not a log")
        with self.assertRaises(ValueError):
            self.run_command("settings_egress_clear")
        self.assertEqual(egress.summary()["count"], 1)
        self.assertEqual(self.run_command("settings_egress_clear", confirm=True), {"removed": 1})
        self.assertEqual(egress.summary()["count"], 0)
        self.assertTrue((egress.ledger_dir() / "keep.txt").exists())

    def test_program_keys_are_never_shown(self):
        with patch.object(self.host.settings, "demo", False):
            made = self.run_command("settings_key_add", name="notes")
            self.assertTrue(made["file"].endswith("notes.key"))
            self.assertNotIn("SECRET", json.dumps([made, self.run_command("settings_keys")]))
            for bad in ("../x", "Notes", "", None, "a\n"):
                with self.assertRaises(ValueError):
                    self.run_command("settings_key_add", name=bad)
            with self.assertRaises(ValueError):
                self.run_command("settings_key_add", name="notes")
            with self.assertRaises(ValueError):
                self.run_command("settings_key_revoke", name="notes")
            self.assertEqual(self.run_command("settings_key_revoke", name="notes", confirm=True)["keys"], [])

    def test_without_cerys_the_keys_say_so(self):
        (self.home / "cerys/scripts/model_keys.py").unlink()
        self.assertFalse(self.run_command("settings_keys")["available"])

    def test_health_is_the_doctors_report(self):
        rows = self.run_command("settings_health")["rows"]
        self.assertIn("python", [row["name"] for row in rows])
        self.assertTrue(all(set(row) == {"ok", "name", "detail"} for row in rows))


if __name__ == "__main__":
    unittest.main()
