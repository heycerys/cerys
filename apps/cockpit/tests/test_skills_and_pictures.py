"""Her skills in Settings, the pictures she looked at, the typing menu, pasted pictures and an approval that lasts (ADR-0044)."""

from __future__ import annotations

import base64
import threading
import unittest
from types import SimpleNamespace

from apps.cockpit.gateway import ALLOWED_COMMANDS, EventHub, FakeSession, SessionHost, dispatch_command
from apps.cockpit.skills_control import SkillsControl


class BrainError(Exception):
    pass


class SkillsAndPictures(unittest.TestCase):
    def setUp(self):
        self.asked, self.answer = [], {"items": []}
        self.host = SessionHost(FakeSession(), EventHub())
        self.addCleanup(self.host.close)
        brain = SimpleNamespace(_module=lambda: SimpleNamespace(BrainError=BrainError), _client=lambda: SimpleNamespace(request=self._request), error="")
        self.demo, self.host.skills = self.host.skills, SkillsControl(brain)

    def _request(self, method, path, body=None, timeout=10.0):
        self.asked.append((method, path, body))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    def call(self, kind, **fields):
        self.assertIn(kind, ALLOWED_COMMANDS)
        return dispatch_command(self.host, {"type": kind, **fields})

    def test_what_reaches_the_brain(self):
        self.call("skills_list")
        self.answer = {"name": "x", "path": "/srv/skills/x"}
        self.assertEqual(self.call("skill_get", name="look"), {"name": "x"})
        self.call("skill_save", name="Release Notes!", description="d", text="t", new=True, surprise=1)
        self.call("skill_switch", name="look", on=False)
        self.call("skill_delete", name="look", confirm=True)
        self.assertEqual(self.asked, [("GET", "/api/skills", None), ("GET", "/api/skills/look", None), ("PUT", "/api/skills/release-notes", {"description": "d", "text": "t", "new": True}),
                                      ("POST", "/api/skills/look/switch", {"on": False}), ("DELETE", "/api/skills/look", None)])

    def test_nothing_happens_by_mistake(self):
        for kind, fields in (("skill_delete", {"name": "look"}), ("skill_get", {"name": "../.."}), ("skill_get", {}), ("skill_switch", {"name": "look", "on": 1}), ("skill_save", {"name": "a", "description": 1, "text": ""})):
            with self.subTest(kind=kind, fields=fields), self.assertRaises(ValueError):
                self.call(kind, **fields)
        self.assertEqual(self.asked, [])

    def test_a_brain_that_is_away(self):
        self.answer = BrainError("Not Found")
        self.assertIn("too old", self.call("skills_list")["error"])
        self.host.skills = self.demo
        self.call("skill_save", name="mine", description="d", text="t")
        self.assertIn("mine", [s["name"] for s in self.call("skills_list")["items"]])

    def test_pictures_only_by_id(self):
        self.assertTrue(self.call("picture", id="1" * 32)["data"].startswith("data:image/"))
        self.assertIn("path", self.call("picture_save", id="1" * 32))
        for bad in ("../" * 11, "/etc/passwd", None, 5, "A" * 32):
            with self.assertRaises(ValueError):
                self.call("picture", id=bad)

    def test_pasted_picture(self):
        got = []
        self.host.session.paste_picture = lambda raw: got.append(raw) or "[picture 1] "
        self.assertEqual(self.call("paste_picture", data=base64.b64encode(b"png").decode()), {"text": "[picture 1] "})
        self.assertEqual(got, [b"png"])
        self.assertEqual(self.call("paste_picture"), {"text": "[picture 1] "})
        for bad in ("not base64!", 5):
            with self.assertRaises(ValueError):
                self.call("paste_picture", data=bad)

    def test_menu(self):
        self.assertEqual(self.call("complete", text="/comm")["items"][0]["insert"], "/commit")
        self.assertEqual(self.call("complete", text=None), {"items": []})

    def test_always_only_where_it_is_offered(self):
        rail = SimpleNamespace(offer_always=True)
        self.host.attach_hooks(SimpleNamespace(RAIL=rail))
        for offered, sent, want in ((True, {"allow": True, "always": True}, "always"), (False, {"allow": True, "always": True}, True), (True, {"allow": False, "always": True}, False), (True, {"allow": True}, True)):
            rail.offer_always, box = offered, []
            waiting = threading.Thread(target=lambda: box.append(self.host.confirm("run it")), daemon=True)
            waiting.start()
            for _ in range(200):
                if self.host._pending:
                    break
                threading.Event().wait(0.01)
            ident, (_kind, _done, _box, event) = next(iter(self.host._pending.items()))
            self.assertEqual(event["always"], offered)
            self.call("approval", id=ident, **sent)
            waiting.join(5)
            self.assertEqual(box, [want])


if __name__ == "__main__":
    unittest.main()
