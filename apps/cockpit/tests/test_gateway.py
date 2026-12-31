"""Tests for the cockpit gateway. Hermetic, loopback only."""

from __future__ import annotations

import http.client
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import base64

from apps.cockpit.attachments import MAX_FILE_BYTES, AttachmentStore
from apps.cockpit.gateway import (
    COOKIE,
    EventHub,
    FakeSession,
    SessionHost,
    build_server,
    dispatch_command,
)
from shared.auth.entry_gate import EntryGate
from apps.cockpit import gateway  # noqa: E402
from apps.cockpit.addon_api import CockpitAddon  # noqa: E402
from shared import addons  # noqa: E402
from apps.cockpit.tests import cheap_passwords  # noqa: E402

UI_DIR = Path(__file__).resolve().parents[1] / "ui" / "dev"


class Probe(CockpitAddon):
    """An add-on that only says which command reached it."""
    commands = frozenset({"probe_read", "probe_missing"})

    def dispatch(self, kind, data):
        if kind == "probe_missing":
            raise KeyError("nothing there")
        return {"kind": kind}


class GatewayTest(unittest.TestCase):
    PASSWORD = "correct horse battery"

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name) / "state"
        runtime = Path(self._tmp.name) / "run"
        self.gate = EntryGate(root, runtime)
        self.gate.enrol("owner", self.PASSWORD)
        self.attachments = AttachmentStore(
            Path(self._tmp.name) / "attachments", session_id="gateway-test")
        self.srv, _ = build_server(
            gate=self.gate,
            session=FakeSession(),
            addons={"probe": Probe(None)},
            port=0,
            ui_dir=UI_DIR,
            quiet=True,
            attachments=self.attachments,
        )
        self.thread = threading.Thread(target=self.srv.serve_forever,
                                       daemon=True)
        self.thread.start()
        self.host, self.port = self.srv.server_address[:2]
        self.origin = f"http://127.0.0.1:{self.port}"

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.srv.host.close()
        self.thread.join(timeout=5)
        self._tmp.cleanup()

    def test_an_unread_body_never_becomes_the_next_request(self):
        # /api/lock ignores its body; the leftover "{}" used to break the login that followed on the same connection.
        cookie = self.login()
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        self.addCleanup(conn.close)
        headers = {"Cookie": f"{COOKIE}={cookie}", "Origin": self.origin, "Content-Type": "application/json"}
        for path, body in (("/api/lock", b"{}"), ("/api/nothing", b"{}"),
                           ("/api/login", json.dumps({"password": self.PASSWORD}).encode())):
            conn.request("POST", path, body=body, headers=headers)
            response = conn.getresponse()
            response.read()
        self.assertEqual(response.status, 200)

    # -- helpers --------------------------------------------------------
    def request(self, method, path, body=None, *, cookie=None, bearer=None,
                origin=None, host=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {}
        if cookie:
            headers["Cookie"] = f"{COOKIE}={cookie}"
        if bearer:
            headers["Authorization"] = f"Bearer {bearer}"
        if origin:
            headers["Origin"] = origin
        if host:
            headers["Host"] = host
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=data, headers=headers)
        response = conn.getresponse()
        raw = response.read()
        conn.close()
        return response, raw

    def login(self):
        response, raw = self.request(
            "POST", "/api/login", {"password": self.PASSWORD},
            origin=self.origin,
        )
        self.assertEqual(response.status, 200, raw)
        header = response.getheader("Set-Cookie")
        self.assertIsNotNone(header)
        return header.split(";", 1)[0].split("=", 1)[1]

    def open_events(self, cookie):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", "/api/events",
                     headers={"Cookie": f"{COOKIE}={cookie}",
                              "Origin": self.origin})
        response = conn.getresponse()
        self.assertEqual(response.status, 200)
        return conn, response

    def read_until(self, response, needle, timeout=5.0):
        deadline = time.time() + timeout
        chunks = []
        while time.time() < deadline:
            line = response.fp.readline()
            if not line:
                break
            text = line.decode("utf-8", "replace")
            chunks.append(text)
            if needle in text:
                break
        return "".join(chunks)

    # -- tests ----------------------------------------------------------
    def test_binds_loopback_only(self):
        self.assertEqual(self.host, "127.0.0.1")

    def test_unauthenticated_api_is_locked(self):
        response, raw = self.request("GET", "/api/status")
        self.assertEqual(response.status, 401, raw)

    def test_login_sets_httponly_cookie(self):
        response, raw = self.request(
            "POST", "/api/login", {"password": self.PASSWORD},
            origin=self.origin,
        )
        self.assertEqual(response.status, 200, raw)
        header = response.getheader("Set-Cookie")
        self.assertIn("HttpOnly", header)
        self.assertIn("SameSite=Strict", header)
        self.assertIn("Path=/api", header)
        self.assertNotIn(self.PASSWORD, header)
        body = json.loads(raw)
        self.assertEqual(body["username"], "owner")
        self.assertNotIn("token", body)

    def test_wrong_password_is_refused_without_cookie(self):
        response, raw = self.request(
            "POST", "/api/login", {"password": "definitely not it"},
            origin=self.origin,
        )
        self.assertEqual(response.status, 401, raw)
        self.assertIsNone(response.getheader("Set-Cookie"))

    def test_origin_is_checked(self):
        cookie = self.login()
        response, raw = self.request(
            "POST", "/api/command", {"type": "snapshot"},
            cookie=cookie, origin="http://evil.example",
        )
        self.assertEqual(response.status, 403, raw)

    def test_host_is_checked(self):
        cookie = self.login()
        response, raw = self.request(
            "GET", "/api/status", cookie=cookie, host="evil.example",
        )
        self.assertEqual(response.status, 403, raw)

    def test_bearer_posts_still_need_a_same_origin_or_allowed_origin(self):
        session = self.gate.verify(self.PASSWORD)
        rejected, raw = self.request(
            "POST", "/api/command", {"type": "snapshot"}, bearer=session.token,
        )
        self.assertEqual(rejected.status, 403, raw)
        allowed, raw = self.request(
            "POST", "/api/command", {"type": "snapshot"}, bearer=session.token,
            origin=self.origin,
        )
        self.assertEqual(allowed.status, 200, raw)

    def test_bearer_works_for_non_browser_clients(self):
        session = self.gate.verify(self.PASSWORD)
        response, raw = self.request(
            "GET", "/api/status", bearer=session.token,
        )
        self.assertEqual(response.status, 200, raw)
        self.assertTrue(json.loads(raw)["unlocked"])

    def test_a_queued_message_can_be_taken_back(self):
        host = self.srv.host
        events = host.hub.subscribe()
        with host._queue_lock:
            host._queue[:] = [("q1", "first"), ("q2", "second")]
        self.assertTrue(host.unqueue("q1")["deleted"])
        self.assertEqual(host._queue, [("q2", "second")])
        with self.assertRaises(ValueError):
            host.unqueue("q1")
        seen = []
        while not events.empty():
            seen.append(events.get_nowait())
        self.assertIn({"type": "dequeued", "id": "q1"}, seen)

    def test_command_allowlist_rejects_unknown_types(self):
        cookie = self.login()
        response, raw = self.request(
            "POST", "/api/command", {"type": "open_a_shell"},
            cookie=cookie, origin=self.origin,
        )
        self.assertEqual(response.status, 400, raw)
        self.assertEqual(json.loads(raw)["error"], "unknown command")

    def test_input_streams_events_over_sse(self):
        cookie = self.login()
        conn, response = self.open_events(cookie)
        try:
            sent, raw = self.request(
                "POST", "/api/command", {"type": "input", "text": "hello"},
                cookie=cookie, origin=self.origin,
            )
            self.assertEqual(sent.status, 202, raw)
            blob = self.read_until(response, '"type":"done"')
        finally:
            conn.close()
        self.assertIn('"type":"user"', blob)
        self.assertIn('"type":"assistant_delta"', blob)
        self.assertIn('"type":"done"', blob)

    def test_approval_round_trip(self):
        cookie = self.login()
        conn, response = self.open_events(cookie)
        answer = {}
        worker = threading.Thread(
            target=lambda: answer.__setitem__(
                "value", self.srv.host.confirm("Approve the thing?")),
            daemon=True,
        )
        worker.start()
        try:
            event = None
            deadline = time.time() + 5
            while event is None and time.time() < deadline:
                line = response.fp.readline()
                if not line:
                    break
                text = line.decode("utf-8", "replace")
                if not text.startswith("data: "):
                    continue
                try:
                    row = json.loads(text[6:])
                except json.JSONDecodeError:
                    continue
                if row.get("type") == "approval":
                    event = row
            self.assertIsNotNone(event)
            sent, raw = self.request(
                "POST", "/api/command",
                {"type": "approval", "id": event["id"], "allow": True},
                cookie=cookie, origin=self.origin,
            )
            self.assertEqual(sent.status, 200, raw)
            worker.join(timeout=5)
            self.assertTrue(answer.get("value"))
        finally:
            conn.close()

    def test_lock_clears_the_session(self):
        cookie = self.login()
        sent, raw = self.request(
            "POST", "/api/lock", {}, cookie=cookie, origin=self.origin,
        )
        self.assertEqual(sent.status, 200, raw)
        response, raw = self.request("GET", "/api/status", cookie=cookie)
        self.assertEqual(response.status, 401, raw)

    def test_heartbeat_is_allowlisted_and_refreshes_the_session(self):
        cookie = self.login()
        before = json.loads((self.gate.runtime / "session.json").read_text())
        time.sleep(0.02)
        response, raw = self.request(
            "POST", "/api/command", {"type": "heartbeat"},
            cookie=cookie, origin=self.origin,
        )
        self.assertEqual(response.status, 200, raw)
        body = json.loads(raw)
        self.assertTrue(body["unlocked"])
        after = json.loads((self.gate.runtime / "session.json").read_text())
        self.assertGreaterEqual(after["idle_expires_at"], before["idle_expires_at"])
        self.assertGreater(after.get("last_seen", 0), before.get("last_seen", 0))

    def test_an_add_ons_commands_need_the_login_too(self):
        response, _ = self.request("POST", "/api/command", {"type": "probe_read"})
        self.assertEqual(response.status, 401)
        response, raw = self.request("POST", "/api/command", {"type": "probe_read"}, cookie=self.login(), origin=self.origin)
        self.assertEqual((response.status, json.loads(raw)), (200, {"kind": "probe_read"}))
        response, raw = self.request("POST", "/api/command", {"type": "probe_missing"}, cookie=self.login(), origin=self.origin)
        self.assertEqual(response.status, 404, raw)

    def test_surfaces_use_the_shared_registry_without_leaking_commands(self):
        cookie = self.login()
        response, raw = self.request(
            "POST", "/api/command", {"type": "surfaces"},
            cookie=cookie, origin=self.origin,
        )
        self.assertEqual(response.status, 200, raw)
        body = json.loads(raw)
        self.assertTrue(body["available"])
        rows = {row["id"]: row for row in body["surfaces"]}
        self.assertEqual(set(rows), {"cerys", "editor", *(row["tab"] for row in addons.found())})
        for row in rows.values():
            self.assertEqual(set(row), {"id", "label", "detail", "ready",
                                        "hint", "headless"})
            self.assertNotIn("cmd", row)
            self.assertNotIn("cwd", row)

    def test_pty_commands_require_auth(self):
        response, _ = self.request(
            "POST", "/api/command", {"type": "pty_open", "surface": "editor"})
        self.assertEqual(response.status, 401)

    def test_pty_unknown_surface_is_refused(self):
        cookie = self.login()
        response, raw = self.request(
            "POST", "/api/command", {"type": "pty_open", "surface": "editor"},
            cookie=cookie, origin=self.origin,
        )
        self.assertEqual(response.status, 400, raw)

    def test_upload_requires_auth_and_stages_owner_only(self):
        response, _ = self.request("POST", "/api/command", {
            "type": "upload", "name": "notes.txt", "mime": "text/plain",
            "data": base64.b64encode(b"hello").decode("ascii"),
        })
        self.assertEqual(response.status, 401)
        cookie = self.login()
        response, raw = self.request(
            "POST", "/api/command",
            {"type": "upload", "name": "../../notes.txt", "mime": "text/plain",
             "data": base64.b64encode(b"hello").decode("ascii")},
            cookie=cookie, origin=self.origin,
        )
        self.assertEqual(response.status, 200, raw)
        meta = json.loads(raw)
        path = Path(meta["path"])
        self.assertTrue(path.is_file())
        self.assertEqual(path.name.split("__")[-1], "notes.txt")
        self.assertEqual(path.read_bytes(), b"hello")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
        response, raw = self.request(
            "POST", "/api/command",
            {"type": "discard_upload", "path": str(path)},
            cookie=cookie, origin=self.origin,
        )
        self.assertEqual(response.status, 200, raw)
        self.assertTrue(json.loads(raw)["discarded"])
        self.assertFalse(path.exists())

    def test_upload_rejects_invalid_base64_and_oversize(self):
        cookie = self.login()
        response, raw = self.request(
            "POST", "/api/command",
            {"type": "upload", "name": "x", "mime": "text/plain",
             "data": "not base64"},
            cookie=cookie, origin=self.origin,
        )
        self.assertEqual(response.status, 400, raw)
        oversize = base64.b64encode(b"x" * (MAX_FILE_BYTES + 1)).decode("ascii")
        self.assertGreater(len(oversize), 0)
        response, raw = self.request(
            "POST", "/api/command",
            {"type": "upload", "name": "x", "mime": "text/plain",
             "data": oversize},
            cookie=cookie, origin=self.origin,
        )
        self.assertEqual(response.status, 400, raw)

    def test_static_index_has_csp(self):
        response, raw = self.request("GET", "/")
        self.assertEqual(response.status, 200)
        self.assertIn(b"Cerys Desktop", raw)
        self.assertIsNotNone(response.getheader("Content-Security-Policy"))

    def test_unknown_static_path_is_404(self):
        response, _ = self.request("GET", "/static/../gateway.py")
        self.assertEqual(response.status, 404)


class DeleteDispatchTest(unittest.TestCase):
    """Session 9: one right-click Delete, routed to each item's owner, always confirmed, never anything else."""

    def setUp(self):
        from types import SimpleNamespace
        self.calls = []
        rec = lambda name: (lambda *a, **k: self.calls.append((name, a, k)) or {"ok": True})  # noqa: E731
        self.host = SimpleNamespace(
            thinktank=SimpleNamespace(delete=rec("tt")),
            addons={"probe": SimpleNamespace(deletes={"probe_thing"}, delete=rec("probe"))},
            brain=SimpleNamespace(board_forget=rec("board")), unqueue=rec("queue"))
        deletable = patch("apps.cockpit.gateway.DELETABLE", gateway.DELETABLE | {"probe_thing"})
        deletable.start()
        self.addCleanup(deletable.stop)

    def test_routes_each_kind_and_needs_confirmation(self):
        from apps.cockpit.gateway import ALLOWED_COMMANDS, dispatch_delete
        self.assertIn("data_delete", ALLOWED_COMMANDS)
        for what in ("thinktank_run", "probe_thing", "brain_board_entry"):
            with self.assertRaises(ValueError):
                dispatch_delete(self.host, {"what": what, "id": 1})
            with self.assertRaises(ValueError):
                dispatch_delete(self.host, {"what": what, "id": 1, "confirm": "yes"})
        for what in ("probe_run", "editor_file", "brain", "", "thinktank_"):
            with self.assertRaises(ValueError):
                dispatch_delete(self.host, {"what": what, "id": 1, "confirm": True})
        self.assertEqual(self.calls, [])
        for what in ("thinktank_run", "thinktank_idea", "probe_thing", "brain_board_entry", "repl_queued"):
            dispatch_delete(self.host, {"what": what, "id": "7", "at": "t", "confirm": True})
        self.assertEqual([c[0] for c in self.calls], ["tt", "tt", "probe", "board", "queue"])
        self.assertEqual(self.calls[0][1], ("run", "7"))
        self.assertEqual(self.calls[2][1][0], "probe_thing")
        self.assertEqual(self.calls[3][1], ("7", "t"))


class ScriptedHostSession(FakeSession):
    """Real-ish send/btw behaviour with a controllable slow turn."""

    def __init__(self):
        super().__init__()
        self.sends = []
        self.btw_calls = []
        self.started = threading.Event()
        self.release = threading.Event()

    def send(self, text):
        self.sends.append(text)
        self.emit({"type": "user", "text": text})
        self.emit({"type": "turn_start"})
        if text == "slow":
            self.started.set()
            self.release.wait(3.0)
        self.emit({"type": "assistant_delta", "text": f"reply {text}"})
        self.emit({"type": "done", "text": f"reply {text}"})
        return f"reply {text}"

    def btw(self, question, *, context=None):
        self.btw_calls.append((question, context))
        self.emit({"type": "turn_start"})
        self.emit({"type": "assistant_delta", "text": "side: "})
        self.emit({"type": "assistant_delta", "text": question})
        self.emit({"type": "turn_end"})
        return f"side: {question}"


class UsageSession(FakeSession):
    """Controllable exact snapshot for the live-usage projection tests."""

    def __init__(self):
        super().__init__()
        self.exact = {}
        self.snapshot_calls = 0
        self.set_exact(prompt=100, completion=10, used=200, limit=1000,
                       emit=False)

    def snapshot(self):
        self.snapshot_calls += 1
        snap = super().snapshot()
        snap["stats"] = dict(self.exact["stats"])
        snap["context"] = dict(self.exact["context"])
        return snap

    def set_exact(self, *, prompt=100, completion=10, used=200, limit=1000,
                  emit=True):
        self.exact = {
            "stats": {"tool_calls": 0, "tokens": completion,
                      "prompt_tokens": prompt,
                      "completion_tokens": completion,
                      "total_tokens": prompt + completion},
            "context": {"used": used, "limit": limit,
                        "budget": int(limit * 0.55),
                        "percent": round(used / limit * 100, 1) if limit else 0.0,
                        "compactions": 0},
        }
        if emit:
            self.emit({"type": "snapshot", **self.exact})


class FakeLiveStrata:
    """Stands in for ModelController.live_usage(): scripted Strata samples."""

    def __init__(self, *, reachable=True):
        self.reachable = reachable
        self.recent = []
        self.requests = []
        self.rates = {}
        self.live = {}
        self.calls = 0

    def live_usage(self):
        self.calls += 1
        if not self.reachable:
            return None
        return {"live": dict(self.live), "rates": dict(self.rates),
                "requests": [dict(row) for row in self.requests],
                "recent": [dict(row) for row in self.recent]}


class StreamingBtwSession(ScriptedHostSession):
    """A /btw answer that can be paused mid-stream, for clear/cancel tests."""

    def __init__(self):
        super().__init__()
        self.btw_started = threading.Event()
        self.btw_release = threading.Event()

    def btw(self, question, *, context=None):
        self.btw_calls.append((question, context))
        self.emit({"type": "assistant_delta", "text": "half "})
        self.btw_started.set()
        self.btw_release.wait(3.0)
        self.emit({"type": "assistant_delta", "text": "late"})
        self.emit({"type": "turn_end"})
        return "half late"


class QueueAndBtwTest(unittest.TestCase):
    def _drain(self, events):
        rows = []
        while True:
            try:
                rows.append(events.get_nowait())
            except Exception:
                break
        return rows

    def _wait(self, predicate, timeout=3.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if predicate():
                return True
            time.sleep(0.01)
        return predicate()

    def test_typed_queue_command_is_answered_here_and_never_reaches_her(self):
        session = ScriptedHostSession()
        hub = EventHub()
        host = SessionHost(session, hub)
        events = hub.subscribe()
        host.input("/queue")
        self.assertIn("Nothing is queued", events.get(timeout=2.0)["markup"])
        self.assertFalse(host.busy())
        self.assertEqual(session.sends, [])

    def test_queue_promote_and_send_now_override_order(self):
        session = ScriptedHostSession()
        hub = EventHub()
        host = SessionHost(session, hub)
        events = hub.subscribe()
        host.input("slow")
        self.assertTrue(session.started.wait(2.0))
        host.input("one")
        host.input("two")
        rows = []
        while len(rows) < 2:
            event = events.get(timeout=2.0)
            if event.get("type") == "queued":
                rows.append(event)
        ids = {event["text"]: event["id"] for event in rows}
        promoted = host.promote_queued(ids["two"])
        self.assertTrue(promoted["priority"])
        with host._queue_lock:
            self.assertEqual(host._queue_now[0][1], "two")
        host.send_queued_now(ids["one"])
        with host._queue_lock:
            self.assertEqual([text for _qid, text in host._queue_now], ["one", "two"])
        session.release.set()
        self.assertTrue(self._wait(lambda: session.sends == ["slow", "one", "two"]))
        self.assertTrue(self._wait(lambda: not host.busy()))
        seen = self._drain(events)
        types = [event.get("type") for event in seen]
        self.assertIn("queue_reordered", types)
        self.assertIn("dequeued", types)
        with host._queue_lock:
            self.assertEqual(host._queue, [])
            self.assertEqual(host._queue_now, [])

    def test_btw_runs_beside_a_busy_turn_with_readonly_context(self):
        session = ScriptedHostSession()
        hub = EventHub()
        host = SessionHost(session, hub)
        events = hub.subscribe()
        host.input("slow")
        # The main turn is busy; put some visible context on the transcript.
        self.assertTrue(session.started.wait(2.0))
        session.emit({"type": "user", "text": "please fix the parser"})
        session.emit({"type": "assistant_delta", "text": "working on the parser"})
        host.input("/btw what are we doing?")
        self.assertTrue(self._wait(lambda: session.btw_calls))
        question, context = session.btw_calls[0]
        self.assertEqual(question, "what are we doing?")
        self.assertIn("slow", context)
        self.assertIn("please fix the parser", context)
        self.assertIn("working on the parser", context)
        collected = []
        deadline = time.time() + 2.0
        while time.time() < deadline:
            try:
                event = events.get(timeout=0.05)
            except Exception:
                break
            collected.append(event)
            if event.get("type") == "done":
                # the slow main turn is still running; btw events must not end it
                break
        btw_types = [e["type"] for e in collected if str(e.get("type", "")).startswith("btw_")]
        self.assertIn("btw_start", btw_types)
        self.assertIn("btw_delta", btw_types)
        self.assertIn("btw_end", btw_types)
        delta = "".join(e.get("text", "") for e in collected if e.get("type") == "btw_delta")
        self.assertEqual(delta, "side: what are we doing?")
        # No side-channel text leaked into the main transcript events.
        main_deltas = "".join(
            e.get("text", "") for e in collected
            if e.get("type") == "assistant_delta")
        self.assertNotIn("side:", main_deltas)
        self.assertNotIn("side: what are we doing?", session.sends)
        with host._queue_lock:
            self.assertEqual(host._queue, [])
        session.release.set()
        self.assertTrue(self._wait(lambda: not host.busy()))
        snapshot = host.snapshot()
        self.assertFalse(snapshot["btw"]["active"])
        self.assertEqual(snapshot["btw"]["text"], "side: what are we doing?")

    def test_dispatch_exposes_btw_and_queue_overrides(self):
        session = ScriptedHostSession()
        hub = EventHub()
        host = SessionHost(session, hub)
        accepted = dispatch_command(host, {
            "type": "btw_ask", "question": "what changed?"})
        self.assertTrue(accepted["accepted"])
        self.assertTrue(self._wait(lambda: host.snapshot()["btw"]["text"] == "side: what changed?"))
        cleared = dispatch_command(host, {"type": "btw_clear"})
        self.assertEqual(cleared, {"cleared": True})
        self.assertFalse(host.snapshot()["btw"]["active"])
        self.assertEqual(host.snapshot()["btw"]["text"], "")
        with self.assertRaises(ValueError):
            dispatch_command(host, {"type": "queue_promote", "id": "missing"})
        with self.assertRaises(ValueError):
            dispatch_command(host, {"type": "queue_send_now", "id": "missing"})

    def test_clear_suppresses_late_events_from_inflight_btw(self):
        session = StreamingBtwSession()
        hub = EventHub()
        host = SessionHost(session, hub)
        events = hub.subscribe()
        host.input("/btw streaming question")
        self.assertTrue(session.btw_started.wait(2.0))
        self.assertTrue(self._wait(lambda: host.snapshot()["btw"]["text"] == "half "))
        host.input("/clearbtw")
        session.btw_release.set()
        # Wait for the old side thread to unwind and regain the serial lock.
        self.assertTrue(self._wait(lambda: host._btw_thread is None))
        self.assertFalse(host.snapshot()["btw"]["active"])
        self.assertEqual(host.snapshot()["btw"]["text"], "")
        seen = self._drain(events)
        late_deltas = [e for e in seen if e.get("type") == "btw_delta"
                       and e.get("text") == "late"]
        self.assertEqual(late_deltas, [])
        # No btw_end after the clear event.
        kinds = [e.get("type") for e in seen]
        if "btw_clear" in kinds:
            after = kinds[kinds.index("btw_clear") + 1:]
            self.assertNotIn("btw_end", after)
            self.assertNotIn("btw_delta", after)

    def test_clearing_btw_removes_side_state(self):
        session = ScriptedHostSession()
        hub = EventHub()
        host = SessionHost(session, hub)
        events = hub.subscribe()
        host.input("/btw quick question")
        self.assertTrue(self._wait(lambda: session.btw_calls))
        self.assertTrue(self._wait(lambda: host.snapshot()["btw"]["text"] == "side: quick question"))
        host.input("/clearbtw")
        self.assertEqual(host.snapshot()["btw"]["text"], "")
        seen = self._drain(events)
        self.assertIn("btw_clear", [e.get("type") for e in seen])


class LiveUsageTest(unittest.TestCase):
    def _drain(self, events):
        rows = []
        while True:
            try:
                rows.append(events.get_nowait())
            except Exception:
                break
        return rows

    @staticmethod
    def _usage(rows):
        return [row for row in rows if row.get("type") == "usage"]

    def test_live_usage_projects_deltas_and_reconciles_with_snapshot(self):
        session = UsageSession()
        hub = EventHub()
        host = SessionHost(session, hub)
        self.assertEqual(session.snapshot_calls, 1)
        events = hub.subscribe()
        with patch("apps.cockpit.gateway.USAGE_EMIT_INTERVAL", 0.0):
            session.emit({"type": "user", "text": "x" * 40})
            rows = self._drain(events)
            self.assertEqual([row["type"] for row in rows], ["usage", "user"])
            first = rows[0]
            self.assertTrue(first["live"])
            self.assertEqual(first["stats"]["prompt_tokens"], 100)
            self.assertEqual(first["stats"]["completion_tokens"], 10)
            self.assertEqual(first["stats"]["tokens"], 10)
            self.assertEqual(first["stats"]["total_tokens"], 110)
            self.assertEqual(first["context"]["used"], 210)
            self.assertEqual(first["context"]["percent"], 21.0)

            session.emit({"type": "assistant_delta", "text": "y" * 40})
            usage = self._usage(self._drain(events))
            self.assertEqual(len(usage), 1)
            self.assertEqual(usage[0]["stats"]["completion_tokens"], 20)
            self.assertEqual(usage[0]["stats"]["tokens"], 20)
            self.assertEqual(usage[0]["stats"]["total_tokens"], 120)
            self.assertEqual(usage[0]["context"]["used"], 220)
            self.assertEqual(usage[0]["context"]["percent"], 22.0)

            session.set_exact(prompt=150, completion=27, used=230, limit=1000)
            rows = self._drain(events)
            self.assertEqual([row["type"] for row in rows], ["snapshot"])
            self.assertEqual(rows[0]["stats"]["completion_tokens"], 27)
            self.assertEqual(rows[0]["stats"]["total_tokens"], 177)
            self.assertEqual(rows[0]["context"]["used"], 230)

            session.emit({"type": "assistant_delta", "text": "z" * 8})
            usage = self._usage(self._drain(events))
            self.assertEqual(len(usage), 1)
            self.assertEqual(usage[0]["stats"]["completion_tokens"], 29)
            self.assertEqual(usage[0]["stats"]["total_tokens"], 179)
            self.assertEqual(usage[0]["context"]["used"], 232)

    def test_snapshot_command_returns_live_projection_while_streaming(self):
        session = UsageSession()
        hub = EventHub()
        host = SessionHost(session, hub)
        with patch("apps.cockpit.gateway.USAGE_EMIT_INTERVAL", 0.0):
            session.emit({"type": "user", "text": "a" * 20})
            session.emit({"type": "assistant_delta", "text": "b" * 20})
        snap = host.snapshot()
        self.assertEqual(snap["stats"]["completion_tokens"], 15)
        self.assertEqual(snap["stats"]["total_tokens"], 115)
        self.assertEqual(snap["context"]["used"], 210)

    def test_usage_events_are_throttled_and_done_flushes(self):
        session = UsageSession()
        hub = EventHub()
        host = SessionHost(session, hub)
        events = hub.subscribe()
        clock = [100.0]
        fake_time = SimpleNamespace(monotonic=lambda: clock[0])
        with patch("apps.cockpit.gateway.USAGE_EMIT_INTERVAL", 0.05), \
             patch("apps.cockpit.gateway.time", fake_time):
            session.emit({"type": "assistant_delta", "text": "a" * 40})
            usage = self._usage(self._drain(events))
            self.assertEqual(len(usage), 1)
            self.assertEqual(usage[0]["stats"]["completion_tokens"], 20)

            clock[0] = 100.01
            session.emit({"type": "assistant_delta", "text": "b" * 40})
            self.assertEqual(self._usage(self._drain(events)), [])

            session.emit({"type": "done", "text": ""})
            rows = self._drain(events)
            self.assertEqual([row["type"] for row in rows], ["usage", "done"])
            self.assertEqual(rows[0]["stats"]["completion_tokens"], 30)
            self.assertEqual(rows[0]["context"]["used"], 220)

    def test_strata_live_usage_counts_turn_requests_exactly(self):
        session = UsageSession()
        hub = EventHub()
        strata = FakeLiveStrata()
        strata.recent = [{"id": "old", "time": 1.0, "prompt_tokens": 900,
                          "output_tokens": 400}]
        strata.requests = [{"id": "btw", "prompt_tokens": 50, "prompt_read": 50,
                            "generated": 5, "state": "decoding"}]
        host = SessionHost(session, hub, model=strata)
        events = hub.subscribe()
        with patch("apps.cockpit.gateway.USAGE_EMIT_INTERVAL", 0.0):
            session.emit({"type": "user", "text": "hello"})
            rows = self._drain(events)
            # Strata is reachable but has not admitted this turn's request yet.
            self.assertEqual(self._usage(rows)[0]["turn"]["phase"], "waiting")

            # Prefill: the request in flight is the context window, exactly.
            strata.requests.append({"id": "r1", "prompt_tokens": 600,
                                    "prompt_read": 240, "generated": 0,
                                    "state": "prefill"})
            strata.rates = {"prefill_tok_s": 1200.0, "answer_tok_s": 40.0}
            usage = host._live_tick()
            self.assertEqual(usage["turn"]["source"], "strata")
            self.assertEqual(usage["turn"]["phase"], "reading")
            self.assertEqual(usage["turn"]["prompt_read"], 240)
            self.assertEqual(usage["turn"]["prompt_total"], 600)
            self.assertEqual(usage["turn"]["tok_s"], 1200.0)
            self.assertEqual(usage["turn"]["tokens"], 0)
            self.assertEqual(usage["context"]["used"], 600)
            self.assertEqual(usage["context"]["percent"], 60.0)
            self.assertEqual(usage["stats"]["prompt_tokens"], 340)

            # Decode: real generated tokens, ignoring the streamed characters
            # and the unrelated request that was already running.
            session.emit({"type": "assistant_delta", "text": "z" * 400})
            strata.requests[-1].update(prompt_read=600, generated=37, state="decoding")
            usage = host._live_tick()
            self.assertEqual(usage["turn"]["phase"], "generating")
            self.assertEqual(usage["turn"]["tokens"], 37)
            self.assertEqual(usage["turn"]["tok_s"], 40.0)
            self.assertEqual(usage["stats"]["completion_tokens"], 47)
            self.assertEqual(usage["context"]["used"], 637)
            self.assertEqual(host.snapshot()["stats"]["completion_tokens"], 47)

            # The call finishes and the session reports exact totals.
            strata.requests.pop()
            strata.recent.insert(0, {"id": "r1", "time": time.time(),
                                     "prompt_tokens": 600, "output_tokens": 41})
            host._live_tick()
            session.set_exact(prompt=700, completion=51, used=650, limit=1000)
            self._drain(events)
            self.assertEqual(host.snapshot()["stats"]["completion_tokens"], 51)

            # A tool loop's second call adds on top without double counting.
            strata.requests.append({"id": "r2", "prompt_tokens": 660,
                                    "prompt_read": 660, "generated": 9,
                                    "state": "decoding"})
            usage = host._live_tick()
            self.assertEqual(usage["turn"]["tokens"], 50)
            self.assertEqual(usage["turn"]["requests"], 2)
            self.assertEqual(usage["stats"]["completion_tokens"], 60)
            self.assertEqual(usage["context"]["used"], 669)

            strata.requests.pop()
            strata.recent.insert(0, {"id": "r2", "time": time.time(),
                                     "prompt_tokens": 660, "output_tokens": 12})
            self._drain(events)
            session.emit({"type": "done", "text": ""})
            rows = self._drain(events)
            self.assertEqual([row["type"] for row in rows], ["usage", "done"])
            self.assertEqual(rows[0]["turn"]["tokens"], 53)
            self.assertEqual(rows[0]["stats"]["completion_tokens"], 63)
            session.set_exact(prompt=1360, completion=63, used=700, limit=1000)
            self._drain(events)
            snap = host.snapshot()
            self.assertEqual(snap["stats"]["completion_tokens"], 63)
            self.assertEqual(snap["context"]["used"], 700)

    def test_strata_prompt_progress_comes_from_engine_live_block(self):
        session = UsageSession()
        hub = EventHub()
        strata = FakeLiveStrata()
        host = SessionHost(session, hub, model=strata)
        session.emit({"type": "user", "text": "hi"})
        # Strata's single-request path leaves the row's prompt_read at 0.
        strata.requests = [{"id": "r1", "prompt_tokens": 21000, "prompt_read": 0,
                            "generated": 0, "state": "reading"}]
        strata.live = {"state": "reading", "prompt_read": 8200,
                       "prompt_total": 21000, "prompt_tokens": 21000}
        with patch("apps.cockpit.gateway.USAGE_EMIT_INTERVAL", 0.0):
            turn = host._live_tick()["turn"]
        self.assertEqual(turn["phase"], "reading")
        self.assertEqual(turn["prompt_read"], 8200)
        self.assertEqual(turn["prompt_total"], 21000)
        # Progress never runs backwards between samples.
        strata.live = {"state": "reading", "prompt_read": 300,
                       "prompt_total": 21000, "prompt_tokens": 21000}
        host._live_tick()
        with host._usage_lock:
            self.assertEqual(host._live_turn_view_locked()["prompt_read"], 8200)

    def test_strata_prompt_progress_ignores_another_request(self):
        session = UsageSession()
        hub = EventHub()
        strata = FakeLiveStrata()
        host = SessionHost(session, hub, model=strata)
        session.emit({"type": "user", "text": "hi"})
        strata.requests = [
            {"id": "r1", "prompt_tokens": 21000, "prompt_read": 0,
             "generated": 0, "state": "reading"},
            {"id": "side", "prompt_tokens": 400, "prompt_read": 0,
             "generated": 0, "state": "reading"},
        ]
        strata.live = {"state": "reading", "prompt_read": 380,
                       "prompt_total": 400, "prompt_tokens": 400}
        host._live_tick()
        with host._usage_lock:
            rows = host._live_turn["requests"]
            self.assertEqual(rows["r1"]["read"], 0)

    def test_strata_request_first_seen_after_snapshot_is_not_double_counted(self):
        session = UsageSession()
        hub = EventHub()
        strata = FakeLiveStrata()
        host = SessionHost(session, hub, model=strata)
        session.emit({"type": "user", "text": "hi"})
        # A short call finishes and is reported before any poll saw it.
        session.set_exact(prompt=130, completion=14, used=230, limit=1000)
        strata.recent = [{"id": "fast", "time": time.time() - 0.5,
                          "prompt_tokens": 30, "output_tokens": 4}]
        usage = host._live_tick()
        self.assertEqual(usage["turn"]["tokens"], 4)
        self.assertEqual(usage["stats"]["completion_tokens"], 14)
        self.assertEqual(host.snapshot()["stats"]["completion_tokens"], 14)

    def test_live_usage_falls_back_to_estimate_without_strata(self):
        session = UsageSession()
        hub = EventHub()
        strata = FakeLiveStrata(reachable=False)
        host = SessionHost(session, hub, model=strata)
        events = hub.subscribe()
        with patch("apps.cockpit.gateway.USAGE_EMIT_INTERVAL", 0.0):
            session.emit({"type": "user", "text": ""})
            session.emit({"type": "assistant_delta", "text": "y" * 40})
            usage = self._usage(self._drain(events))
        self.assertEqual(usage[-1]["turn"]["source"], "estimate")
        self.assertEqual(usage[-1]["turn"]["tokens"], 10)
        self.assertEqual(usage[-1]["stats"]["completion_tokens"], 20)

    def test_what_a_runner_reads_is_shown_until_the_first_word(self):
        for reachable in (False, True):               # without Strata at all, and with it idle beside the runner
            with self.subTest(strata=reachable), patch("apps.cockpit.gateway.USAGE_EMIT_INTERVAL", 0.0), patch("apps.cockpit.gateway.LIVE_POLL_INTERVAL", 0):
                session, hub, now = UsageSession(), EventHub(), [None]
                session.reading = lambda: now[0]
                host = SessionHost(session, hub, model=FakeLiveStrata(reachable=reachable))
                events = hub.subscribe()
                session.emit({"type": "user", "text": "hi"})
                now[0] = {"text": "reading her instructions, about 24%, about 6 minutes left", "share": 0.24, "left_s": 360, "tokens": 17329}
                turn = host._live_tick()["turn"]
                self.assertEqual((turn["source"], turn["phase"], turn["text"]), ("runner", "reading", now[0]["text"]))
                self.assertIsNone(host._live_tick(), "nothing moved")
                now[0] = {**now[0], "text": "reading her instructions, about 50%, about 4 minutes left"}
                self.assertIn("50%", host._live_tick()["turn"]["text"])
                now[0] = None
                self.assertNotEqual(host._live_tick()["turn"]["phase"], "reading")
                session.emit({"type": "assistant_delta", "text": "Hello."})
                self.assertEqual(self._usage(self._drain(events))[-1]["turn"]["phase"], "generating")

    def test_live_poll_thread_stops_when_turn_ends(self):
        session = UsageSession()
        hub = EventHub()
        strata = FakeLiveStrata()
        host = SessionHost(session, hub, model=strata)
        with patch("apps.cockpit.gateway.LIVE_POLL_INTERVAL", 0.01):
            session.emit({"type": "user", "text": "go"})
            deadline = time.time() + 2.0
            while strata.calls < 4 and time.time() < deadline:
                time.sleep(0.01)
            self.assertGreaterEqual(strata.calls, 4)
            session.emit({"type": "done", "text": ""})
            time.sleep(0.05)
            settled = strata.calls
            time.sleep(0.1)
        self.assertEqual(strata.calls, settled)
        self.assertFalse(any(t.name == "cerys-desktop-live-usage" and t.is_alive()
                             for t in threading.enumerate()))

    def test_btw_side_channel_does_not_move_main_usage(self):
        session = ScriptedHostSession()
        hub = EventHub()
        host = SessionHost(session, hub)
        events = hub.subscribe()
        dispatch_command(host, {
            "type": "btw_ask", "question": "hello?"})
        deadline = time.time() + 2.0
        while time.time() < deadline:
            if "side:" in host.snapshot()["btw"]["text"]:
                break
            time.sleep(0.01)
        rows = self._drain(events)
        self.assertTrue(any(row.get("type") == "btw_delta" for row in rows))
        self.assertEqual(self._usage(rows), [])


_HERMETIC = []


def setUpModule():
    # Hosts built without a model= get a real ModelController, which would
    # read the developer's local Strata; keep these tests off the network.
    _HERMETIC[:] = [
        patch("apps.cockpit.gateway.LIVE_POLL_INTERVAL", 0),
        patch("apps.cockpit.gateway.ModelController.live_usage",
              lambda self, *args, **kwargs: None),
    ]
    for item in _HERMETIC:
        item.start()
    cheap_passwords.setUpModule()


def tearDownModule():
    cheap_passwords.tearDownModule()
    for item in reversed(_HERMETIC):
        item.stop()


if __name__ == "__main__":
    unittest.main()
