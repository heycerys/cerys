"""P5.3 — local notify / send_file delivery tools."""

import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import brain_link
import delivery
import safety
import tools
from shared.peers import PeerMailbox


class FakeBrainClient:
    instances = []

    def __init__(self, *args, **kwargs):
        self.calls = []
        self.raise_exc = None
        self.response = {"item": {"id": 7}}
        FakeBrainClient.instances.append(self)

    def request(self, method, path, body=None, timeout=10.0):
        self.calls.append((method, path, body))
        if self.raise_exc is not None:
            raise self.raise_exc
        return self.response


class DeliveryBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.root = self.base / "proj"
        self.root.mkdir(mode=0o700)
        self.cfg = self.base / "cfg"
        self.cfg.mkdir(mode=0o700)
        self.cache = self.base / "cache"
        self.peers = self.base / "peers"
        self._env = {k: os.environ.get(k) for k in
                     ("CERYS_DESK_CONFIG_DIR", "CERYS_CACHE_DIR", "CERYS_APP_PEER_DIR",
                      "CERYS_APP_PEER_NAME", "CERYS_OUTBOX_DIR", "PATH")}
        os.environ["CERYS_DESK_CONFIG_DIR"] = str(self.cfg)
        os.environ["CERYS_CACHE_DIR"] = str(self.cache)
        os.environ["CERYS_APP_PEER_DIR"] = str(self.peers)
        os.environ["CERYS_APP_PEER_NAME"] = "cerys"
        os.environ.pop("CERYS_OUTBOX_DIR", None)
        self._project = tools.PROJECT_DIR
        tools.PROJECT_DIR = str(self.root)
        self._brain = brain_link.BrainClient
        brain_link.BrainClient = FakeBrainClient
        FakeBrainClient.instances.clear()

    def tearDown(self):
        brain_link.BrainClient = self._brain
        tools.PROJECT_DIR = self._project
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def write(self, rel, content):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            p.write_bytes(content)
        else:
            p.write_text(content)
        return p

    def fake_notify_send(self, rc=0):
        bindir = self.base / "bin"
        bindir.mkdir(exist_ok=True)
        capture = self.base / "notify-args.json"
        script = bindir / "notify-send"
        script.write_text(
            "#!/usr/bin/env python3\n"
            "import json,sys\n"
            f"open({str(capture)!r},'w').write(json.dumps(sys.argv[1:]))\n"
            f"sys.exit({rc})\n")
        os.chmod(script, 0o755)
        os.environ["PATH"] = str(bindir) + os.pathsep + (self._env["PATH"] or "")
        return capture


class NotifyTest(DeliveryBase):
    def test_auto_desktop_peer_redaction_and_audit(self):
        capture = self.fake_notify_send()
        out = tools.notify("hello API_KEY = supersecret123456", title="Heads up")  # check_private: ok (fake key: tests redaction)
        self.assertIn("desktop: sent", out)
        self.assertIn("peer: sent", out)
        self.assertNotIn("supersecret123456", out)
        args = json.loads(capture.read_text())
        self.assertIn("Cerys", args)
        self.assertIn("Heads up", args)
        self.assertIn("[REDACTED:secret]", " ".join(args))
        self.assertNotIn("supersecret123456", capture.read_text())
        rows = PeerMailbox().list("cockpit", topic="notify")
        self.assertEqual(len(rows), 1)
        self.assertIn("Heads up", rows[0]["preview"])
        self.assertIn("[REDACTED:secret]", rows[0]["preview"])
        audit = delivery.audit_path()
        self.assertEqual(stat.S_IMODE(audit.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(audit.parent.stat().st_mode), 0o700)
        text = audit.read_text()
        self.assertNotIn("hello", text)
        self.assertNotIn("secret", text)
        self.assertIn('"action": "notify"', text)
        # missing notify-send is a skip, peer still succeeds
        with mock.patch.object(delivery.shutil, "which", return_value=None):
            out = tools.notify("offline note")
        self.assertIn("desktop: skipped (notify-send not found)", out)
        self.assertIn("peer: sent", out)

    def test_brain_channel_and_failure(self):
        out = tools.notify("ping brain API_KEY = supersecret123456", title="Notice",
                           channel="brain")  # check_private: ok (fake key: tests redaction)
        self.assertIn("brain: sent (brain reminder #7)", out)
        self.assertNotIn("supersecret123456", out)
        client = FakeBrainClient.instances[-1]
        method, path, body = client.calls[0]
        self.assertEqual((method, path), ("POST", "/api/reminders"))
        self.assertEqual(body["kind"], "reminder")
        self.assertIn("Notice: ping brain", body["text"])
        self.assertIn("[REDACTED:secret]", body["text"])
        self.assertNotIn("supersecret123456", body["text"])
        self.assertIn("T", body["when"])
        # failure is reported softly and redacted
        class Failing(FakeBrainClient):
            def request(self, method, path, body=None, timeout=10.0):
                raise RuntimeError("boom API_KEY = supersecret999999")
        brain_link.BrainClient = Failing
        out = tools.notify("x", channel="brain")
        self.assertIn("brain: failed", out)
        self.assertNotIn("supersecret999999", out)
        self.assertIn("Error:", tools.notify("", channel="peer"))
        self.assertIn("unknown channel", tools.notify("x", channel="pager"))

    def test_ui_notice_events_for_attached_frontends(self):
        import cerys
        events = []
        old_on = cerys.RAIL.on_event
        cerys.RAIL.on_event = events.append
        try:
            self.fake_notify_send()
            tools.notify("hello cockpit")
            self.write("ready.txt", "payload")
            tools.send_file("ready.txt", destination="cockpit")
        finally:
            cerys.RAIL.on_event = old_on
        notices = [e for e in events if e.get("type") == "notice"]
        self.assertTrue(any("[notify]" in e.get("markup", "") for e in notices))
        file_notice = next((e for e in notices if "[file ready]" in e.get("markup", "")), None)
        self.assertIsNotNone(file_notice)
        self.assertIn("ready.txt", file_notice["markup"])
        self.assertIn(str(delivery.outbox_dir()), file_notice["markup"])

    def test_audit_is_capped(self):
        with mock.patch.object(delivery, "AUDIT_MAX_LINES", 3), \
                mock.patch.object(delivery, "_notify_desktop", return_value=(False, "skipped")), \
                mock.patch.object(delivery, "_notify_peer", return_value=(True, "sent")):
            for i in range(5):
                tools.notify(f"note {i}")
        lines = delivery.audit_path().read_text().splitlines()
        self.assertLessEqual(len(lines), 3)
        self.assertEqual(len(lines), 3)


class SendFileTest(DeliveryBase):
    def test_cockpit_outbox_and_peer_notice(self):
        self.write("data.bin", b"\x00binary payload")
        out = tools.send_file("data.bin", destination="cockpit", note="API_KEY = supersecret123456")  # check_private: ok (fake key: tests redaction)
        self.assertIn("Saved data.bin to the cockpit outbox", out)
        self.assertNotIn("supersecret123456", out)
        files = list(delivery.outbox_dir().iterdir())
        self.assertEqual(len(files), 1)
        target = files[0]
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(target.parent.stat().st_mode), 0o700)
        self.assertEqual(target.read_bytes(), b"\x00binary payload")
        digest = hashlib.sha256(b"\x00binary payload").hexdigest()
        rows = PeerMailbox().list("cockpit", topic="file")
        self.assertEqual(len(rows), 1)
        self.assertIn("data.bin", rows[0]["preview"])
        self.assertNotIn("supersecret123456", rows[0]["preview"])
        message = PeerMailbox().read("cockpit", rows[0]["id"])
        self.assertIn(str(target), message["body"])
        self.assertIn(digest, message["body"])
        self.assertIn("[REDACTED:secret]", message["body"])
        # errors are clear and soft
        self.assertIn("file not found", tools.send_file("missing.txt"))
        self.write("sub/x.txt", "x")
        self.assertIn("not a regular file", tools.send_file("sub"))
        link = self.root / "link.txt"
        link.symlink_to(self.root / "data.bin")
        self.assertIn("symlink", tools.send_file("link.txt"))
        self.assertIn("unknown destination", tools.send_file("data.bin", destination="cloud"))

    def test_outbox_prunes_old_files(self):
        with mock.patch.object(delivery, "MAX_OUTBOX_FILES", 2):
            for i in range(3):
                self.write(f"f{i}.txt", f"content {i}")
                out = tools.send_file(f"f{i}.txt")
                self.assertIn("Saved", out)
        self.assertEqual(len(list(delivery.outbox_dir().iterdir())), 2)

    def test_brain_files_library_text_only(self):
        self.write("notes.txt", "hello brain\n")
        out = tools.send_file("notes.txt", destination="brain", name="../evil/name?.txt",
                              note="API_KEY = supersecret123456")  # check_private: ok (fake key: tests redaction)
        self.assertIn("brain Files library", out)
        self.assertIn("sent/name_.txt", out)
        self.assertNotIn("supersecret123456", out)
        client = FakeBrainClient.instances[-1]
        method, path, body = client.calls[0]
        self.assertEqual((method, path), ("PUT", "/api/files/content"))
        self.assertEqual(body["path"], "sent/name_.txt")
        self.assertEqual(body["text"], "hello brain\n")
        # binary / non-UTF-8 / oversize refused before any brain call
        self.write("bin.dat", b"\x00\x01")
        self.assertIn("text only", tools.send_file("bin.dat", destination="brain"))
        self.write("latin.dat", b"\xff\xfe\xfa")
        self.assertIn("UTF-8", tools.send_file("latin.dat", destination="brain"))
        self.write("big.txt", "x" * 30)
        with mock.patch.object(delivery, "MAX_BRAIN_FILE_CHARS", 10):
            self.assertIn("too large", tools.send_file("big.txt", destination="brain"))
        # brain errors are soft and redacted
        class Failing(FakeBrainClient):
            def request(self, method, path, body=None, timeout=10.0):
                raise RuntimeError("down API_KEY = supersecret999999")
        brain_link.BrainClient = Failing
        out = tools.send_file("notes.txt", destination="brain")
        self.assertIn("could not send to the brain", out)
        self.assertNotIn("supersecret999999", out)


class DeliverySafetyTest(DeliveryBase):
    def test_safety_plan_attachments_classification_and_lazy(self):
        self.write("inside.txt", "ok")
        self.write(".env", "SECRET=x")
        outside = self.base / "outside.txt"
        outside.write_text("out")
        s = safety.Safety([self.root], trust=False)
        self.assertEqual(s.check("chat", "send_file", {"path": "inside.txt"})[0], "allow")
        verdict, reason = s.check("chat", "send_file", {"path": ".env"})
        self.assertEqual(verdict, "confirm")
        self.assertTrue(s.is_critical("send_file", {"path": ".env"}))
        verdict, reason = s.check("chat", "send_file", {"path": str(outside)})
        self.assertEqual(verdict, "confirm")
        self.assertIn("outside", reason)
        self.assertEqual(s.check("plan", "send_file", {"path": "inside.txt"})[0], "blocked")
        self.assertEqual(s.check("plan", "notify", {"message": "hi"})[0], "blocked")
        st = safety.Safety([self.root], trust=True)
        self.assertEqual(st.check("chat", "send_file", {"path": ".env"})[0], "confirm")
        # read-only attachment read is allowed, writes still blocked
        att = self.base / "attached"
        att.mkdir()
        (att / "a.txt").write_text("att")
        s.add_read_root(att)
        self.assertEqual(s.check("plan", "send_file", {"path": str(att / "a.txt")})[0], "blocked")
        self.assertEqual(s.check("chat", "send_file", {"path": str(att / "a.txt")})[0], "allow")
        for name in ("notify", "send_file"):
            self.assertIn(name, safety.LOCAL_WRITE_TOOLS)
            self.assertIn(name, tools.TOOLS)
            self.assertIn(f"{name}(", tools.tools_list(name))
        self.assertIn("local-write", tools.tools_describe("send_file"))
        env = dict(os.environ)
        env.update({"CERYS_ENGINE_CONFIG": str(self.base / "no-engine.json")})
        script = ("import sys; sys.path.insert(0, %r); import tools; "
                  "print('delivery' in sys.modules)") % str(Path(tools.__file__).resolve().parent)
        r = subprocess.run([sys.executable, "-c", script], env=env,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "False")


if __name__ == "__main__":
    unittest.main()
