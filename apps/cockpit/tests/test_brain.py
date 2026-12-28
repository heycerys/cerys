"""Hermetic tests for the Brain module's gateway side (brain_control.py).

The demo link stands in for Cerys's brain_link: no brain, no mic, no sound card.
"""

from __future__ import annotations

import base64
import json
import os
import queue
import stat
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from apps.cockpit import brain_control
from apps.cockpit.brain_control import BrainController, DemoLink, voice_label
from apps.cockpit.gateway import ALLOWED_COMMANDS, EventHub, FakeSession, SessionHost, dispatch_command


def drain(q: queue.Queue, until=None, timeout: float = 3.0) -> list[dict]:
    out: list[dict] = []
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            out.append(q.get(timeout=0.05))
        except queue.Empty:
            pass
        if until is not None and any(until(e) for e in out):
            break
    return out


class RecordingLink:
    """A brain_link stand-in that records what the controller asks of it."""

    def __init__(self):
        self.calls: list = []
        link = self

        class BrainClient:
            def __init__(self, client="cerys-desktop", **_kw):
                link.calls.append(("client", client))

            def voices(self):
                return {"available": True, "voices": ["af_heart", "bm_george", "../evil", 7], "current": "bm_george",
                        "default": "af_heart"}

            def set_voice(self, name):
                link.calls.append(("set_voice", name))
                return name

        class Feed:
            def __init__(self, emit, **_kw):
                self.running = False

            def start(self):
                self.running = True
                link.calls.append(("feed", "start"))

            def stop(self):
                self.running = False
                link.calls.append(("feed", "stop"))

        class Voice:
            def __init__(self, emit, before_mic=None, **kw):
                link.calls.append(("voice", "made", callable(before_mic)))
                link.calls.append(("voice", "barge", kw.get("barge", False)))
                link.hooks = (kw.get("on_say"), kw.get("on_heard"))
                self.on = False
                self.pending = {4: {"id": 4}}

            def status(self):
                return {"on": self.on, "state": "listening" if self.on else "off", "muted": False, "error": "",
                        "pending": []}

            def start(self):
                self.on = True
                link.calls.append(("voice", "start"))

            def stop(self, reason=""):
                self.on = False
                link.calls.append(("voice", "stop"))

            def tap(self):
                link.calls.append(("voice", "tap"))

            def set_muted(self, muted):
                link.calls.append(("voice", "mute" if muted else "unmute"))

            def preview(self):
                link.calls.append(("voice", "preview"))

            def decide(self, pid, allow):
                link.calls.append(("decide", pid, allow))
                return {"id": pid, "ok": True}

        self.BrainClient, self.ActivityFeed, self.VoiceChat = BrainClient, Feed, Voice


class Labels(unittest.TestCase):
    def test_like_the_phone(self):
        self.assertEqual(voice_label("af_heart"), "Heart (American female)")
        self.assertEqual(voice_label("bm_george"), "George (British male)")


class Controller(unittest.TestCase):
    def setUp(self):
        self.hub = EventHub()
        self.events = self.hub.subscribe()
        self.tmp = tempfile.TemporaryDirectory()        # the Brain's prefs now shape voice mode: never the owner's
        self.env = mock.patch.dict(os.environ, {"XDG_STATE_HOME": self.tmp.name})
        self.env.start()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.env.stop)

    def test_voice_actions_and_watch(self):
        link = RecordingLink()
        b = BrainController(self.hub, link=link)
        self.assertTrue(b.state()["available"])
        b.watch(True)
        self.assertIn(("feed", "start"), link.calls)
        b.watch(False)
        self.assertIn(("feed", "stop"), link.calls)
        b.voice("start")
        self.assertEqual(link.calls[-1], ("voice", "start"))
        self.assertIn(("voice", "made", True), link.calls, "the desk's own ears get stopped before the mic opens")
        self.assertIn(("voice", "barge", True), link.calls,
                      "voice barge-in is back on by default")
        self.assertEqual(link.calls.count(("feed", "start")), 2, "voice mode watches her activity too")
        b.watch(False)
        self.assertEqual(link.calls.count(("feed", "stop")), 1, "the feed stays on while voice mode is on")
        b.voice("tap")
        b.voice("mute")
        b.voice("unmute")
        self.assertEqual(link.calls[-3:], [("voice", "tap"), ("voice", "mute"), ("voice", "unmute")])
        with self.assertRaises(ValueError):
            b.voice("explode")
        b.voice("stop")
        self.assertEqual(link.calls[-2:], [("voice", "stop"), ("feed", "stop")])

    def test_voices_are_filtered_and_labelled(self):
        b = BrainController(self.hub, link=RecordingLink())
        v = b.voices()
        self.assertEqual(v["voices"], [{"id": "af_heart", "label": "Heart (American female)"},
                                       {"id": "bm_george", "label": "George (British male)"}])
        self.assertEqual(v["current"], "bm_george")

    def test_set_voice_previews_and_validates(self):
        link = RecordingLink()
        b = BrainController(self.hub, link=link)
        self.assertEqual(b.set_voice("bf_emma"), {"current": "bf_emma"})
        self.assertIn(("set_voice", "bf_emma"), link.calls)
        for _ in range(50):
            if ("voice", "preview") in link.calls:
                break
            time.sleep(0.02)
        self.assertIn(("voice", "preview"), link.calls)
        for bad in ("../../etc", "", None, 5, "AF_HEART"):
            with self.assertRaises(ValueError):
                b.set_voice(bad)

    def test_confirm_only_known_cards(self):
        link = RecordingLink()
        b = BrainController(self.hub, link=link)
        with self.assertRaises(KeyError):
            b.confirm(4, True)                  # no voice mode yet
        b.voice("start")
        self.assertEqual(b.confirm("4", True)["id"], 4)
        self.assertEqual(link.calls[-1], ("decide", 4, True))
        with self.assertRaises(KeyError):
            b.confirm(99, True)
        with self.assertRaises(ValueError):
            b.confirm("x", True)

    def test_close_turns_the_mic_off(self):
        link = RecordingLink()
        b = BrainController(self.hub, link=link)
        b.voice("start")
        b.close()
        self.assertIn(("voice", "stop"), link.calls)
        self.assertFalse(b.state()["watching"])

    def test_without_cerys(self):
        b = BrainController(self.hub)
        b._link = None
        import builtins
        real = builtins.__import__

        def no_link(name, *a, **k):
            if name == "brain_link":
                raise ImportError(name)
            return real(name, *a, **k)
        builtins.__import__ = no_link
        try:
            s = b.state()
            self.assertFalse(s["available"])
            self.assertIn("isn't available", s["error"])
            with self.assertRaises(ValueError):
                b.voice("start")
            self.assertFalse(b.voices()["available"])
            self.assertFalse(b.watch(True)["watching"])
        finally:
            builtins.__import__ = real

    def test_demo_walks_through_voice_states(self):
        b = BrainController(self.hub, demo=True)
        self.assertTrue(b.state()["demo"])
        b.watch(True)
        b.voice("start")
        got = drain(self.events, until=lambda e: e.get("event") == "state" and e.get("state") == "listening")
        self.assertTrue(any(e.get("type") == "brain_activity" and e.get("kind") == "status" for e in got))
        self.assertTrue(any(e.get("event") == "state" and e.get("state") == "listening" for e in got))
        got = drain(self.events, until=lambda e: e.get("event") == "level" and e.get("v", 0) > 0.2)
        self.assertTrue(any(e.get("event") == "level" for e in got))
        self.assertEqual(b.set_voice("bf_emma")["current"], "bf_emma")
        self.assertEqual(b.voices()["current"], "bf_emma")
        b.close()
        self.assertFalse(b.state()["voice"]["on"])


class Dispatch(unittest.TestCase):
    def setUp(self):
        self.hub = EventHub()
        self.link = RecordingLink()
        self.host = SessionHost(FakeSession(), self.hub, brain=BrainController(self.hub, link=self.link))

    def tearDown(self):
        self.host.close()

    def call(self, payload):
        return dispatch_command(self.host, payload)

    def test_commands_are_allowlisted(self):
        for kind in ("brain_state", "brain_watch", "brain_voice", "brain_voices", "brain_voice_set",
                     "brain_confirm"):
            self.assertIn(kind, ALLOWED_COMMANDS)

    def test_dispatch(self):
        self.assertTrue(self.call({"type": "brain_state"})["available"])
        self.assertTrue(self.call({"type": "brain_watch", "on": True})["watching"])
        self.assertTrue(self.call({"type": "brain_voice", "action": "start"})["voice"]["on"])
        self.assertEqual(self.call({"type": "brain_voices"})["current"], "bm_george")
        self.assertEqual(self.call({"type": "brain_voice_set", "voice": "af_heart"})["current"], "af_heart")
        self.assertEqual(self.call({"type": "brain_confirm", "id": 4, "allow": False})["id"], 4)
        with self.assertRaises(ValueError):
            self.call({"type": "brain_voice", "action": ""})
        with self.assertRaises(ValueError):
            self.call({"type": "brain_voice_set", "voice": {"x": 1}})

    def test_lock_ends_voice_mode(self):
        self.call({"type": "brain_voice", "action": "start"})
        self.host.lock()
        self.assertIn(("voice", "stop"), self.link.calls)
        self.assertFalse(self.call({"type": "brain_state"})["voice"]["on"])

    def test_demo_host_uses_the_demo_link(self):
        from apps.cockpit.gateway import build_host
        _gate, host, _adapter = build_host(demo=True)
        try:
            self.assertTrue(dispatch_command(host, {"type": "brain_state"})["demo"])
        finally:
            host.close()


PNG = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 64).decode()


class ChatLink(DemoLink):
    """The demo link with a chat that records what she was shown and can raise a confirmation card."""

    def __init__(self, reply=("Lovely", " [chuckle] ", "triangle."), pending=None, fail=None):
        super().__init__()
        link = self
        self.confirmed: list = []
        base = self.BrainClient

        class BrainClient(base):
            def chat(self, text=None, *, image=None, holder=None, continue_after=None, **_kw):
                link.sent.append({"text": text, "image": image, "continue_after": continue_after})
                if fail:
                    raise link.BrainError(fail)
                yield {"type": "start", "conversation_id": 3}
                if pending and not continue_after:
                    yield {"type": "pending", "id": pending, "tool": "run_command"}
                for piece in reply:
                    yield {"type": "token", "text": piece}
                yield {"type": "done"}

            def confirm(self, pid):
                link.confirmed.append(pid)
                return {"ok": True, "can_continue": True, "conversation_id": 3}

            def cancel(self, pid):
                link.confirmed.append(-pid)
                return {"ok": True}

        self.BrainClient = BrainClient


class Board(unittest.TestCase):
    """The sketchboard: owner-only, capped, cleared by Clear; Send shows her the board."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"XDG_STATE_HOME": self.tmp.name})
        self.env.start()
        self.hub = EventHub()
        self.events = self.hub.subscribe()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def brain(self, link=None):
        return BrainController(self.hub, link=link or ChatLink())

    def test_saved_owner_only_and_cleared(self):
        b = self.brain()
        self.assertEqual(b.board()["board"]["text"], "", "an empty board to start")
        b.board_save({"text": "plan: wire the hall", "strokes": [{"c": "#FFAA00", "w": 99, "p": [[-5, 20], [9999, 30]]}]})
        path = Path(self.tmp.name) / "cerys-desktop" / "brain-board.json"
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
        board = b.board()["board"]
        self.assertEqual(board["text"], "plan: wire the hall")
        self.assertEqual(board["strokes"][0], {"c": "#ffaa00", "w": 24.0, "e": False, "p": [[0.0, 20.0], [1000.0, 30.0]]},
                         "points stay inside the board, widths and colours are clamped")
        b.board_clear("text")
        self.assertEqual(b.board()["board"]["text"], "")
        self.assertEqual(len(b.board()["board"]["strokes"]), 1, "clearing the text keeps the drawing")
        b.board_clear("all")
        self.assertFalse(path.exists(), "Clear all deletes the file")
        with self.assertRaises(ValueError):
            b.board_clear("everything")

    def test_caps_and_refusals(self):
        b = self.brain()
        with self.assertRaises(ValueError):
            b.board_save({"text": "x" * (brain_control.BOARD_MAX_TEXT + 1)})
        with self.assertRaises(ValueError):
            b.board_save({"text": 7})
        many = [{"p": [[1, 1]] * 500} for _ in range(400)]
        b.board_save({"strokes": many})
        total = sum(len(s["p"]) for s in b.board()["board"]["strokes"])
        self.assertLessEqual(total, brain_control.BOARD_MAX_POINTS, "the drawing is capped")
        self.assertLessEqual(len(json.dumps(b.board()["board"])), brain_control.BOARD_MAX_BYTES)

    def test_symlinks_are_refused(self):
        b = self.brain()
        root = Path(self.tmp.name) / "cerys-desktop"
        root.mkdir(mode=0o700)
        target = Path(self.tmp.name) / "elsewhere.json"
        target.write_text('{"text": "not mine"}')
        (root / "brain-board.json").symlink_to(target)
        self.assertEqual(b.board()["board"]["text"], "", "a symlinked board is never read")
        with self.assertRaises(ValueError):
            b.board_save({"text": "x"})
        self.assertEqual(target.read_text(), '{"text": "not mine"}', "nor written through")

    def test_send_shows_her_the_board_and_writes_her_answer(self):
        link = ChatLink()
        b = self.brain(link)
        out = b.board_send("what is this?", PNG)
        self.assertTrue(out["sending"])
        got = drain(self.events, until=lambda e: e.get("type") == "brain_board" and e.get("event") == "reply")
        reply = [e for e in got if e.get("event") == "reply"][0]
        self.assertEqual(reply["text"], "Lovely triangle.", "voice cues are left out of her written answer")
        self.assertEqual(link.sent[0]["image"], PNG, "the drawing goes as a picture")
        self.assertIn("sketchboard", link.sent[0]["text"])
        self.assertIn("what is this?", link.sent[0]["text"])
        thread = b.board()["board"]["thread"]
        self.assertEqual([t["who"] for t in thread], ["you", "cerys"])
        self.assertTrue(thread[0]["sketch"])
        self.assertFalse(b.board()["sending"])

    def test_one_entry_can_be_deleted(self):
        b = self.brain(ChatLink())
        b.board_send("what is this?", PNG)
        drain(self.events, until=lambda e: e.get("type") == "brain_board" and e.get("event") == "reply")
        thread = b.board()["board"]["thread"]
        with self.assertRaises(ValueError):
            b.board_forget(0, "not its time")
        with self.assertRaises(ValueError):
            b.board_forget(5, thread[0]["at"])
        out = b.board_forget(0, thread[0]["at"])
        self.assertTrue(out["deleted"])
        self.assertEqual([t["who"] for t in b.board()["board"]["thread"]], ["cerys"])
        path = Path(self.tmp.name) / "cerys-desktop" / "brain-board.json"
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_send_refuses_bad_input_and_a_second_send(self):
        b = self.brain(ChatLink())
        with self.assertRaises(ValueError):
            b.board_send("", None)
        with self.assertRaises(ValueError):
            b.board_send("hi", "data:image/jpeg;base64,AAAA")
        with self.assertRaises(ValueError):
            b.board_send("hi", "data:image/png;base64,***")
        b._sending = True
        with self.assertRaises(ValueError):
            b.board_send("hi")
        b._sending = False

    def test_send_errors_are_said_on_the_board(self):
        b = self.brain(ChatLink(fail="brain away"))
        b.board_send("hello")
        got = drain(self.events, until=lambda e: e.get("type") == "brain_board" and e.get("event") == "error")
        self.assertTrue(any(e.get("event") == "error" and "brain away" in e.get("text", "") for e in got))
        self.assertFalse(b.board()["sending"])

    def test_a_card_from_the_board_is_confirmed_by_the_board(self):
        link = ChatLink(pending=11)
        b = self.brain(link)
        b.board_send("delete the temp file")
        got = drain(self.events, until=lambda e: e.get("event") == "reply")
        self.assertTrue(any(e.get("event") == "pending" and e["card"]["id"] == 11 for e in got))
        res = b.confirm(11, True)
        self.assertTrue(res["ok"])
        self.assertEqual(link.confirmed, [11])
        drain(self.events, until=lambda e: e.get("event") == "reply")
        self.assertEqual(link.sent[-1]["continue_after"], 11, "she reports how it went, on the board")
        with self.assertRaises(KeyError):
            b.confirm(11, True)

    def test_prefs_are_owner_only_and_bounded(self):
        b = self.brain()
        self.assertEqual(b.prefs(), {"nudges": False, "return_min": 10, "keywords": True, "barge": True},
                         "nudges are off by default; her keywords and voice barge-in are on")
        self.assertEqual(b.prefs_set({"nudges": True, "return_min": 999}),
                         {"nudges": True, "return_min": 120, "keywords": True, "barge": True})
        self.assertEqual(b.prefs_set({"keywords": False, "barge": "no"}),
                         {"nudges": True, "return_min": 120, "keywords": False, "barge": False})
        path = Path(self.tmp.name) / "cerys-desktop" / "brain-prefs.json"
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(b.prefs_set({"nudges": "yes"})["nudges"], False, "only a real true turns them on")

    def test_lock_stops_a_send(self):
        b = self.brain(ChatLink())
        b._sending = True
        b._send_holder = {}
        holder = b._send_holder
        b.close()
        self.assertTrue(holder.get("cancelled"))

    def test_board_commands_are_allowlisted_and_dispatch(self):
        host = SessionHost(FakeSession(), self.hub, gate=None, brain=self.brain())
        try:
            for kind in ("brain_board", "brain_board_save", "brain_board_clear", "brain_board_send", "brain_prefs_set"):
                self.assertIn(kind, ALLOWED_COMMANDS)
            self.assertEqual(dispatch_command(host, {"type": "brain_board_save", "text": "hi"})["chars"], 2)
            self.assertEqual(dispatch_command(host, {"type": "brain_board"})["board"]["text"], "hi")
            self.assertTrue(dispatch_command(host, {"type": "brain_prefs_set", "nudges": True})["nudges"])
            self.assertEqual(dispatch_command(host, {"type": "brain_board_clear", "what": "all"})["cleared"], "all")
        finally:
            host.close()


class Words(unittest.TestCase):
    """Session 9: her keywords while you talk, and what you can tell her about them."""

    def setUp(self):
        self.hub = EventHub()
        self.events = self.hub.subscribe()
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"XDG_STATE_HOME": self.tmp.name, "CERYS_APP_BRAIN_BARGE": ""})
        self.env.start()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.env.stop)

    def drain(self):
        out = []
        while not self.events.empty():
            out.append(self.events.get_nowait())
        return [e for e in out if e.get("type") == "brain_words"]

    def test_keywords_pick_the_words_that_carry_a_sentence(self):
        kw = brain_control.keywords
        self.assertEqual(kw("The galaxy is about a hundred thousand light years across, give or take."),
                         [{"word": "galaxy", "form": "galaxy"}], "a word that names a shape brings the shape")
        self.assertEqual(kw("Sure, I can do that."), [], "small talk forms nothing")
        self.assertEqual(kw("[laughs] Okay, that's actually hilarious."), [{"word": "hilarious", "form": "word"}],
                         "voice cues are never words")
        two = kw("Your Python script crashed because the database connection timed out.")
        self.assertEqual([w["word"] for w in two], ["Python", "connection"], "names win, in the order she says them")
        self.assertEqual(kw("The galaxy again.", recent=["galaxy"]), [], "a word she just showed isn't repeated")
        self.assertTrue(all(len(w["word"]) <= 16 for w in kw("Pneumonoultramicroscopicsilicovolcanoconiosis, " * 3)))

    def test_voice_commands_match_the_whole_thing_you_said(self):
        vc = brain_control.voice_command
        for text, want in (("stop showing the words", "off"), ("Cerys, no more words please", "off"),
                           ("don't show words anymore", "off"), ("show the words again", "on"),
                           ("we're done", "end"), ("Okay, we're done for now. Thanks!", "end"),
                           ("goodbye", "end"), ("that's all for now", "end"),
                           ("we're done with the deck, what's next?", None), ("tell me about the stars", None),
                           ("what words did you use?", None), ("", None)):
            self.assertEqual(vc(text), want, text)

    def test_the_controller_hands_the_brain_her_keywords_and_takes_your_commands(self):
        link = RecordingLink()
        b = BrainController(self.hub, link=link)
        b.voice("start")
        on_say, on_heard = link.hooks
        on_say("The galaxy is about a hundred thousand light years across, give or take.", 3.2)
        said = self.drain()
        self.assertEqual(said, [{"type": "brain_words", "event": "say", "words": [{"word": "galaxy", "form": "galaxy"}],
                                 "seconds": 3.2}])
        self.assertNotIn("light years", json.dumps(said), "only the keyword, never the sentence")
        self.assertIsNone(on_heard("tell me more"))
        self.assertEqual(self.drain(), [{"type": "brain_words", "event": "turn"}])
        reply = on_heard("stop showing the words")
        self.assertEqual(reply, {"say": "Okay, no more words on the screen.", "then": None})
        self.assertEqual(self.drain()[-1]["event"], "off")
        self.assertEqual(on_heard("we're done")["then"], "stop", "the conversation is over: voice mode ends after it")
        b.prefs_set({"keywords": False})
        on_say("The galaxy is huge.", 2)
        self.assertEqual([e for e in self.drain() if e["event"] == "say"], [], "the preference turns words off entirely")
        on_heard("show the words again")
        self.assertTrue(b.prefs()["keywords"], "asking for the words back turns the preference back on")

    def test_barge_follows_the_preference_and_the_switch(self):
        link = RecordingLink()
        b = BrainController(self.hub, link=link)
        b.prefs_set({"barge": False})
        b.voice("start")
        self.assertIn(("voice", "barge", False), link.calls)
        with mock.patch.object(brain_control, "BARGE_ENV", "1"):
            self.assertTrue(b.state()["barge"], "CERYS_APP_BRAIN_BARGE=1 forces it on")
        with mock.patch.object(brain_control, "BARGE_ENV", "0"):
            b.prefs_set({"barge": True})
            self.assertFalse(b.state()["barge"], "CERYS_APP_BRAIN_BARGE=0 forces it off")


if __name__ == "__main__":
    unittest.main()
