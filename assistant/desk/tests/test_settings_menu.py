"""/settings (settings_menu.py): the table is complete, values are checked, one key is kept at a time, and what costs safety or privacy is asked."""

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_TMP = tempfile.mkdtemp(prefix="cerys-settings-")
os.environ.setdefault("CERYS_DESK_CONFIG_DIR", str(Path(_TMP) / "cfg"))

import cerys
import config
import freedom_menu
import mentions
import settings_menu as sm


class SettingsTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(prefix="cerys-settings-")
        self.addCleanup(self.dir.cleanup)
        env = mock.patch.dict(os.environ, {"CERYS_DESK_CONFIG_DIR": self.dir.name})
        env.start()
        self.addCleanup(env.stop)
        for name in ("CERYS_CONFIG_DIR", "CERYS_FREEDOM_FILE"):          # the choice of how free she is goes beside this test's folder
            os.environ.pop(name, None)
        os.environ["CERYS_FREEDOM_FILE"] = str(Path(self.dir.name) / "freedom.json")
        for row in sm.ROWS:
            if row.env:
                os.environ.pop(row.env, None)
        self.cfg, self.asked, self.applied = config.load(), [], []

    def run_(self, arg, yes=True):
        def confirm(text):
            self.asked.append(text)
            return yes
        return "\n".join(t for t, _ in sm.command(arg, self.cfg, confirm=confirm, apply=lambda k, v: self.applied.append((k, v))))

    def saved(self):
        try:
            return json.loads(config.config_path().read_text())
        except FileNotFoundError:
            return {}

    def test_every_setting_is_here_or_says_where_it_is(self):
        groups = ("web_search", "web_fetch", "post_edit")
        keys = {f"{k}.{s}" for k in groups for s in config.DEFAULTS[k]} | {k for k in config.DEFAULTS if k not in groups}
        known = set(sm.BY_KEY) | set(sm.ELSEWHERE)
        self.assertEqual(keys - known, set(), "a setting without a row in settings_menu.ROWS or a line in ELSEWHERE")
        self.assertEqual(known - keys, {"freedom"}, "a row for a setting that is gone")      # freedom has a file of its own
        self.assertEqual(set(sm.BY_KEY) & set(sm.ELSEWHERE), set())

    def test_every_default_and_every_offered_value_is_accepted(self):
        for row in sm.ROWS:
            for word in (sm.shown(row, sm.default(row.key)), *sm.options(row), "default"):
                sm.read(row, word)
            self.assertIn(row.section, sm.SECTIONS)

    def test_the_themes_are_the_real_ones(self):
        import cerys_ui
        self.assertEqual(set(sm.BY_KEY["theme"].choices), {"auto", *cerys_ui.SKINS})

    def test_the_list_a_section_and_one_setting(self):
        every = self.run_("")
        for row in sm.ROWS:
            self.assertIn(row.key, every)
        self.assertNotIn("subagent_max", self.run_("safety"))
        self.assertIn("Default: on", self.run_("sandbox"))

    def test_a_change_is_kept_alone_and_owner_only(self):
        self.assertIn("Saved", self.run_("max_tool_rounds 50"))
        self.assertEqual(self.saved(), {"max_tool_rounds": 50})
        self.assertEqual(stat.S_IMODE(config.config_path().stat().st_mode), 0o600)
        self.assertEqual((self.cfg["max_tool_rounds"], self.applied), (50, [("max_tool_rounds", 50)]))
        self.run_("web_search.max_results 9")
        self.assertEqual(self.saved(), {"max_tool_rounds": 50, "web_search": {"max_results": 9}})
        self.assertEqual(self.cfg["web_search"]["provider"], "auto")
        self.run_("max_tool_rounds default")
        self.assertEqual(self.cfg["max_tool_rounds"], config.DEFAULTS["max_tool_rounds"])

    def test_nonsense_changes_nothing(self):
        for words in ("max_tool_rounds 0", "max_tool_rounds many", "compact_at 5%", "sandbox maybe", "theme pink", "nothing on", "model x"):
            self.assertNotIn("Saved", self.run_(words), words)
        self.assertEqual((self.saved(), self.applied), ({}, []))
        self.assertIn("/model", self.run_("model"))

    def test_shares_can_be_typed_in_three_ways(self):
        for word in ("70%", "0.7", "70"):
            self.assertEqual(sm.read(sm.BY_KEY["compact_at"], word), 0.7)

    def test_what_costs_safety_or_privacy_needs_a_yes(self):
        risky = {"sandbox off", "checkpoints off", "keep_sessions on", "web_search.privacy_filter off", "subagent_write_roles on", "code_mode on", "desktop_tools on"}
        self.assertEqual({f"{r.key} {r.ask[0]}" for r in sm.ROWS if r.ask}, risky)
        for words in risky:
            self.assertIn("Nothing was changed", self.run_(words, yes=False), words)
        self.assertEqual((len(self.asked), self.saved()), (len(risky), {}))
        self.run_("keep_sessions on")
        self.run_("keep_sessions off", yes=False)               # the safe way back asks nothing
        self.assertEqual((len(self.asked), self.saved()), (len(risky) + 1, {"keep_sessions": False}))

    def test_a_variable_decides_and_says_so(self):
        with mock.patch.dict(os.environ, {"CERYS_CHECKPOINTS": "1"}):
            said = self.run_("checkpoints off")
        self.assertIn("CERYS_CHECKPOINTS is set", said)
        self.assertEqual((self.applied, self.saved()), ([], {"checkpoints": False}))

    def test_a_variable_for_one_run_isnt_kept_by_another_change(self):
        usual = config.DEFAULTS["trust"]
        with mock.patch.dict(os.environ, {"CERYS_TRUST": "0" if usual else "1"}), mock.patch.object(cerys, "_cfg", {}):
            cerys._cfg.update(config.load())
            self.assertEqual(cerys._cfg["trust"], not usual)
            cerys._save_cfg(theme="widow")
        self.assertEqual(self.saved(), {"theme": "widow"})
        self.assertEqual(config.load()["trust"], usual)

    def test_a_broken_file_is_left_alone(self):
        config.config_path().write_text("{ not json")
        with self.assertRaises(ValueError):
            config.change("theme", "widow")
        self.assertEqual(config.config_path().read_text(), "{ not json")

    def test_the_menu_offers_names_then_values(self):
        labels = lambda before: [i["label"] for i in mentions.complete(before)]  # noqa: E731
        self.assertEqual(len(labels("/settings ")), len(sm.ROWS))
        self.assertEqual(labels("/settings sand"), ["sandbox"])
        self.assertEqual(labels("/config sandbox "), ["on", "off"])
        self.assertEqual(labels("/settings theme w"), ["widow"])
        item = mentions.complete("/settings sand")[0]
        self.assertEqual("/settings sand"[:-item["back"]] + item["insert"], "/settings sandbox ")

    def test_it_works_through_the_dispatcher(self):
        with mock.patch.object(cerys, "_confirm", return_value=True), mock.patch.object(cerys, "_cfg", {**config.load(), "trust": True}), \
                mock.patch.object(cerys._safety, "trust", True), mock.patch.object(cerys.confined, "_switch", None):
            self.assertTrue(cerys.handle_command("/settings freedom careful", ""))
            self.assertEqual((cerys._safety.trust, cerys._safety.careful), (False, True))
            self.addCleanup(setattr, cerys._safety, "careful", False)
            cerys.handle_command("/settings sandbox off", "")
            self.assertFalse(cerys.confined._switch)
        self.assertEqual(self.saved(), {"sandbox": False})
        self.assertEqual(freedom_menu.rules().load().preset, "careful")


if __name__ == "__main__":
    unittest.main()
