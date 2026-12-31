"""What an audit found in the launcher, the shared modules and the cockpit, tried again."""

from __future__ import annotations

import json
import os
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from shared import daemon, egress, peers, sealed_json, state_crypto  # noqa: E402
from shared.auth import entry_gate  # noqa: E402
from apps.cockpit import brain_control, model_control, thinktank_control  # noqa: E402
from apps.cockpit.editor_data import EditorConflict, EditorData  # noqa: E402
from apps.cockpit.gateway import EventHub, FakeSession, SessionHost, dispatch_command  # noqa: E402
from apps.cockpit.tests.cheap_passwords import LEAST  # noqa: E402

PASSWORD = "correct horse"


class Sandbox(unittest.TestCase):
    """Every path of Cerys Desktop's in a folder of its own."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "run").mkdir(mode=0o700)
        env = {"XDG_STATE_HOME": str(self.dir / "state"), "XDG_RUNTIME_DIR": str(self.dir / "run"),
               "XDG_CONFIG_HOME": str(self.dir / "config")}
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        for name in ("CERYS_APP_IDENTITY", "CERYS_APP_EGRESS_DIR", "CERYS_APP_PEER_DIR", "CERYS_APP_SOCKET"):
            os.environ.pop(name, None)

    def encrypt(self) -> bytes:
        with mock.patch.multiple(state_crypto, **LEAST):
            state_crypto.init_state_key(PASSWORD)
            return state_crypto.unlock_state_key(PASSWORD)


class Passwords(Sandbox):
    def test_a_new_key_file_says_what_it_costs(self):
        key = state_crypto.new_key()
        blob = state_crypto.wrap_key(PASSWORD, key)
        self.assertEqual(state_crypto._COST.unpack(blob[6:14]), (3, 256 * 1024))
        self.assertEqual(state_crypto.unwrap_key(PASSWORD, blob), key)
        with mock.patch.multiple(state_crypto, **LEAST):        # other numbers in the code, same file
            self.assertEqual(state_crypto.unwrap_key(PASSWORD, blob), key)

    def test_an_impossible_cost_is_refused(self):
        blob = state_crypto.wrap_key(PASSWORD, state_crypto.new_key())
        with self.assertRaisesRegex(state_crypto.StateCryptoError, "impossible"):
            state_crypto.unwrap_key(PASSWORD, blob[:10] + b"\xff\xff\xff\xff" + blob[14:])

    def test_an_older_key_file_opens_and_is_wrapped_again(self):
        key, salt = state_crypto.new_key(), b"s" * 16
        derived = state_crypto.derive_key(PASSWORD, salt, *state_crypto.LEGACY)
        old = state_crypto.MAGIC_KEY_1 + salt + state_crypto._secretbox_encrypt(derived, key)
        state_crypto._write_private(state_crypto.key_path(), old)
        with self.assertRaises(state_crypto.WrongPassword):
            state_crypto.unlock_state_key("another password")
        self.assertEqual(state_crypto.key_path().read_bytes(), old)
        self.assertEqual(state_crypto.unlock_state_key(PASSWORD), key)
        self.assertTrue(state_crypto.key_path().read_bytes().startswith(state_crypto.MAGIC_KEY))
        self.assertEqual(state_crypto.unlock_state_key(PASSWORD), key)

    def test_an_older_login_is_hashed_again(self):
        gate = entry_gate.EntryGate()
        with mock.patch.multiple(entry_gate, OPSLIMIT=2, MEMLIMIT=64 * 1024 * 1024):
            gate.enrol("owner", PASSWORD)
        self.assertIn("m=65536,t=2", json.loads(gate.credentials.read_text())["hash"])
        gate.verify(PASSWORD)
        self.assertIn("m=262144,t=3", json.loads(gate.credentials.read_text())["hash"])
        gate.verify(PASSWORD)

    def test_every_lock_takes_the_data_key_along(self):
        self.encrypt()
        from shared.auth.cli import main
        with mock.patch("builtins.print"):
            main(["lock"])
        self.assertFalse(state_crypto.runtime_key_path().exists())


class Shared(Sandbox):
    def test_only_an_address_is_loopback(self):
        for here in ("127.0.0.1:80", "127.9.9.9:80", "localhost:1", "[::1]:443"):
            self.assertTrue(egress.is_loopback(here), here)
        for away in ("0.0.0.0:8080", "127.example.org:443", "127.0.0.1.example.org:443", "example.org:443", "10.0.0.1:80", "process:x"):
            self.assertFalse(egress.is_loopback(away), away)

    def test_a_damaged_message_does_not_close_the_mailbox(self):
        key = self.encrypt()
        box = peers.PeerMailbox(key=key)
        first = box.send("ann", body="one")
        bad = box.inbox / f"{first['id']}.enc"
        raw = bad.read_bytes()
        bad.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))       # flipped: a fixed byte is the right one once in 256 runs
        second = box.send("ann", body="two")
        self.assertEqual([row["preview"] for row in box.list("bob")], ["two"])
        self.assertEqual(box.damaged, [bad.name])
        self.assertTrue(bad.exists(), "never deleted by itself")
        self.assertEqual(box.send("bob", body="hi", reply_to=second["id"])["reply_to"], second["id"])

    def test_a_number_in_a_file_is_not_a_program(self):
        other = subprocess.Popen(["sleep", "30"])
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        for _ in range(100):                   # /proc has no command line in the moment it starts
            if daemon.pid_runs(other.pid, "sleep"):
                break
            time.sleep(0.01)
        self.assertTrue(daemon.pid_runs(other.pid, "sleep"))
        self.assertFalse(daemon.pid_runs(other.pid, "cerys-cockpit"))
        self.assertFalse(daemon.pid_runs(0, "sleep"))
        (self.dir / "state" / "cerys-desktop").mkdir(parents=True)
        (self.dir / "state" / "cerys-desktop" / "cockpit.pid").write_text(f"{other.pid}\n")
        out = subprocess.run([sys.executable, str(ROOT / "bin" / "cerys-desktop"), "cockpit", "--stop"], capture_output=True,
                             text=True, timeout=30)
        self.assertIn("not running", out.stdout)
        self.assertIsNone(other.poll(), "cerys-desktop stopped a program that isn't its own")

    def test_a_private_file_follows_the_key(self):
        path = state_crypto.state_root() / "thing.json"
        load = lambda: sealed_json.load(path, "the thing", max_bytes=1000)  # noqa: E731
        self.assertIsNone(load())
        sealed_json.save(path, {"a": "plain"}, "the thing", max_bytes=1000)
        self.encrypt()
        self.assertEqual(load(), {"a": "plain"}, "an older plain file is still read")
        sealed_json.save(path, {"a": "sealed"}, "the thing", max_bytes=1000)
        self.assertFalse(path.exists())
        self.assertNotIn(b"sealed", sealed_json.sealed_path(path).read_bytes())
        self.assertEqual(load(), {"a": "sealed"})
        state_crypto.lock_state()
        for act in (load, lambda: sealed_json.save(path, {}, "the thing", max_bytes=1000)):
            with self.assertRaises(sealed_json.Locked):
                act()


@unittest.skipUnless(daemon.CERYSD.exists(), "cerysd is not built")
class Kernel(Sandbox):
    def tearDown(self):
        live = daemon.status()
        if live:
            os.kill(live["pid"], signal.SIGTERM)
            for _ in range(80):
                if not daemon.pid_alive(live["pid"]):
                    break
                try:
                    os.waitpid(live["pid"], os.WNOHANG)
                except ChildProcessError:
                    pass
                time.sleep(0.05)

    def test_it_starts_knowing_its_owner_and_an_approval_goes_through(self):
        live, message = daemon.ensure()
        self.assertIsNotNone(live, message)
        client = daemon._client()
        self.assertEqual(stat.S_IMODE(client.identity_path().stat().st_mode), 0o600)
        self.assertEqual(client.call(live["socket"], "app.status")["issuers"], 1)
        self.assertIn("attached", daemon.ensure()[1])
        asked = client.call(live["socket"], "approval.request",
                            {"action": "exec", "command": ["/bin/echo", "yes"], "requested_by": "editor"})
        receipt = client.load_identity().receipt(asked, client.human_id(), "approved")
        client.call(live["socket"], "approval.grant", {"receipt": receipt})
        ran = client.call(live["socket"], "task.run", {"receipt_id": receipt["id"], "task": asked["task"],
                                                       "command": ["/bin/echo", "yes"], "subject": "editor"})
        self.assertEqual(ran["result"]["stdout"], "yes\n")

    def test_it_comes_back_after_a_crash(self):
        live, _ = daemon.ensure()
        os.kill(live["pid"], signal.SIGKILL)
        os.waitpid(live["pid"], 0)
        again, message = daemon.ensure()
        self.assertIsNotNone(again, message)
        self.assertNotEqual(again["pid"], live["pid"])

    def test_a_key_others_can_read_is_not_used(self):
        client = daemon._client()
        client.create_identity()
        client.identity_path().chmod(0o644)
        live, message = daemon.ensure()
        self.assertIsNotNone(live)
        self.assertIn("chmod 600", message)


class Editor(Sandbox):
    def setUp(self):
        super().setUp()
        self.root = self.dir / "project"
        self.root.mkdir()
        self.editor = EditorData(self.root)

    def test_somebody_elses_change_is_not_overwritten(self):
        (self.root / "a.txt").write_text("one")
        rev = self.editor.read("a.txt")["rev"]
        (self.root / "a.txt").write_text("two, by Cerys")
        with self.assertRaisesRegex(EditorConflict, "changed on disk"):
            self.editor.write("a.txt", "mine", rev)
        self.assertEqual((self.root / "a.txt").read_text(), "two, by Cerys")
        rev = self.editor.write("a.txt", "mine", None)["rev"]            # the owner said: overwrite
        rev = self.editor.write("a.txt", "mine again", rev)["rev"]
        self.assertEqual(rev, self.editor.read("a.txt")["rev"])
        (self.root / "a.txt").unlink()
        with self.assertRaisesRegex(EditorConflict, "deleted"):
            self.editor.write("a.txt", "x", rev)

    def test_a_new_file_does_not_replace_one(self):
        self.editor.write("new.txt", "", "")
        with self.assertRaisesRegex(EditorConflict, "already exists"):
            self.editor.write("new.txt", "", "")

    def test_the_page_gets_a_conflict_as_an_answer(self):
        host = SessionHost(FakeSession(), EventHub(), editor=self.editor)
        self.addCleanup(host.close)
        (self.root / "a.txt").write_text("one")
        answer = dispatch_command(host, {"type": "editor_write", "path": "a.txt", "text": "x", "base": "old"})
        self.assertIn("changed on disk", answer["conflict"])

    def test_secrets_are_neither_listed_nor_searched(self):
        hidden = [".env", ".env.local", "prod.env.bak", "a.key", "my-secret.txt", "secrets.yaml", ".git-credentials",
                  ".bash_history", ".vault-token", "service-account.json", "id_ed25519.pub", ".claude.json"]
        for name in [*hidden, "notes.txt"]:
            (self.root / name).write_text("needle")
        self.assertEqual([row["name"] for row in self.editor.tree()["entries"]], ["notes.txt"])
        self.assertEqual({hit["path"] for hit in self.editor.search("needle")["hits"]}, {"notes.txt"})
        for name in hidden:
            with self.assertRaises(ValueError):
                self.editor.read(name)

    def test_a_pipe_in_the_folder_does_not_hang_a_search(self):
        os.mkfifo(self.root / "pipe")
        (self.root / "notes.txt").write_text("needle")
        found = []
        thread = threading.Thread(target=lambda: found.append(self.editor.search("needle")), daemon=True)
        thread.start()
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(found[0]["hits"]), 1)
        self.assertEqual([row["name"] for row in self.editor.tree()["entries"]], ["notes.txt"])


class SealedCockpit(Sandbox):
    def test_the_sketchboard(self):
        board = brain_control.BrainController(EventHub(), demo=True)
        board.board_save({"text": "before"})
        self.encrypt()
        self.assertEqual(board.board()["board"]["text"], "before")
        board.board_save({"text": "a private thought"})
        path = brain_control.board_path()
        self.assertFalse(path.exists())
        self.assertNotIn(b"private thought", sealed_json.sealed_path(path).read_bytes())
        state_crypto.lock_state()
        self.assertIn("locked", board.board()["error"])
        with self.assertRaises(ValueError):
            board.board_save({"text": "this must not replace it"})
        with mock.patch.multiple(state_crypto, **LEAST):
            state_crypto.unlock_state_key(PASSWORD)
        self.assertEqual(board.board()["board"]["text"], "a private thought")
        board.board_clear("all")
        self.assertFalse(sealed_json.sealed_path(path).exists())

    def test_the_model_keys(self):
        self.encrypt()
        model = model_control.ModelController(discover=False)
        model.key_set("telemetry", "tkey-1234")
        model.key_set("metrics", "mkey-1234")
        self.assertFalse(model_control.keys_path().exists())
        self.assertNotIn(b"tkey", sealed_json.sealed_path(model_control.keys_path()).read_bytes())
        self.assertTrue(model.connection()["telemetry_key_set"])
        state_crypto.lock_state()
        self.assertFalse(model.connection()["telemetry_key_set"], "the dashboard goes on without them")
        with self.assertRaises(ValueError):
            model.key_clear("metrics")


class ThinkTankLog(Sandbox):
    """Its runs go out to the web and, if the owner chose so, to a model somewhere else. The log has to say so."""

    class Data:
        available, error = True, ""

        def __init__(self, provider):
            self.provider = provider

        def settings(self):
            return {"provider": self.provider, "cerys": {"base_url": "http://127.0.0.1:8190/v1"},
                    "ollama": {"base_url": "http://localhost:11434"}, "api": {"base_url": "https://api.example.com/v1"}}

        def routes(self):
            return {"scout": {"provider": self.provider, "model": "m"}, "judge": {"provider": "cerys", "model": "cerys"}}

    def rows(self, provider, stages, status="completed", said=None, ask_first=True):
        """``said``: what the owner answered to the run's searches; None: it never asked."""
        tank = thinktank_control.ThinkTankController(EventHub(), self.Data(provider), report=lambda _e: None)
        tank._live.update(running=True, status="running")
        tank._run_hosts, tank._ask_first = tank._hosts(tank.data.routes), ask_first
        for stage in stages:
            tank._handle({"event": "stage", "stage": stage})
            if stage == "research" and said is not None:
                tank._handle({"event": "search_request", "id": 1, "why": "w", "searches": [{"q": "farm news", "flags": []}]})
                tank.answer_search(1, said)
        tank._handle({"event": "done", "status": status})
        tank._finish(0)
        return {(row["purpose"], row["destination"], row["outcome"]) for row in egress.read_events()}

    def test_a_run_with_a_model_elsewhere(self):
        self.assertEqual(self.rows("api", ["research", "judge"], said=["farm news"]), {
            ("thinktank.web", "process:think-tank", "ok"), ("thinktank.llm", "api.example.com:443", "ok")})

    def test_a_run_with_models_here(self):
        self.assertEqual(self.rows("ollama", ["research"], said=["farm news"]), {("thinktank.web", "process:think-tank", "ok")})

    def test_a_run_whose_searches_he_refused(self):
        self.assertEqual(self.rows("ollama", ["research", "judge"], said=[]), set())

    def test_a_run_that_may_search_without_asking(self):
        self.assertEqual(self.rows("ollama", ["research"], ask_first=False),
                         {("thinktank.web", "process:think-tank", "unknown")})

    def test_a_run_that_never_got_to_the_web(self):
        self.assertEqual(self.rows("api", [], "failed"), set())


if __name__ == "__main__":
    unittest.main()
