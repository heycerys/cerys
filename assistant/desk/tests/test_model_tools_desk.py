"""/model status, load, unload, test, scores, library, why, context and history, and settings per model, in both Repls.

The work itself is tested in scripts/test_model_tools.py; here its answers are stand-ins."""

import io
import json
import os
import time
import unittest
from pathlib import Path
from unittest import mock

from rich.console import Console

import cerys
import config
import llm
import session as session_mod

STATUS = {"answering": True, "loaded": True, "busy": False, "model": "m1", "title": "One", "idle_unload_s": 1800, "unloads_in_s": 600,
          "outside": "", "vram_used": 15 * 2 ** 30, "vram_total": 16 * 2 ** 30}
CARD = {"name": "m1", "title": "One [big]", "verdict": "uses her tools reliably (16 of 16)", "tools": {"right": 12, "of": 12},
        "claimed": {"right": 4, "of": 4}, "first_word_s": 0.3, "read_tps": 5000.0, "at": 1797900000, "misses": []}


class ModelToolsTest(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.answers = {}
        self.session = session_mod.CerysSession(project_context="")
        self.addCleanup(self.session.close)
        patch = mock.patch.object(llm, "model_tools", self._tools)
        patch.start()
        self.addCleanup(patch.stop)

    def _tools(self, *args, on_line=None, on_start=None):
        self.calls.append(args)
        answer = self.answers[args[0]]
        if isinstance(answer, Exception):
            raise answer
        on_line("working on it")
        return answer

    def typed(self, line):
        out = io.StringIO()
        with mock.patch.object(cerys, "console", Console(file=out, width=300, no_color=True)):
            self.assertTrue(self.session.command(line))
        return out.getvalue()

    def test_status_load_and_unload(self):
        self.answers = {"status": {"status": STATUS}, "unload": {"status": {**STATUS, "loaded": False, "unloads_in_s": None}}}
        self.assertIn("unloads by itself in 10 min", self.typed("/model status"))
        out = self.typed("/model unload")
        self.assertIn("working on it", out)
        self.assertIn("not in memory", out)

    def test_test_and_scores(self):
        self.answers = {"test": {"scores": [CARD]}, "scores": {"scores": []}}
        self.assertIn("One [big]", self.typed("/model test"))
        self.assertIn("tools 12/12, after empty claims 4/4", self.typed("/model test slots"))
        self.assertEqual(self.calls, [("test",), ("test", "--slots")])
        self.assertIn("Usage", self.typed("/model test everything now"))
        self.assertIn("Nothing is tested yet", self.typed("/model scores"))

    def test_library_why_and_history(self):
        row = {"title": "One", "size_bytes": 20 * 2 ** 30, "slot": 2, "current": False, "unused": False, "last_used": "2026-12-01",
               "status": "ready", "where": "Strata"}
        self.answers = {"library": {"library": [row, {**row, "title": "Two", "slot": None, "unused": True, "last_used": None}]},
                        "why": {"answer": "Her model isn't in memory.", "also": ["It is hot."], "facts": ["a", "b"]},
                        "history": {"history": {"on": True, "rows": [{"day": "2026-12-21", "model": "m1", "requests": 3, "written": 900,
                                                                      "write_tps": 88.0}]}}}
        out = self.typed("/model library")
        self.assertIn("20 GB  One  (slot 2, last used 2026-12-01)", out)
        self.assertIn("Two  (in no slot)", out)
        out = self.typed("/model why")
        self.assertIn("isn't in memory", out)
        self.assertIn("a · b", out)
        self.assertIn("3 answers, 900 tokens written at 88 a second", self.typed("/model history on"))
        with mock.patch.object(cerys, "_confirm", return_value=False):
            self.typed("/model history clear")
        self.assertEqual(self.calls[-1], ("history", "on"))       # nothing is cleared without a yes

    def test_context_reports_the_chosen_window_and_reply_budget(self):
        budget = {"num_ctx": 32768, "num_predict": 8192, "model_limit": 32768, "configured_ctx": 65536}
        with mock.patch.object(llm, "context_budgets", return_value=budget) as reported:
            out = self.typed("/context")
        reported.assert_called_once_with(cerys.MODEL, cerys.THINK)
        self.assertIn("window 32,768", out)
        self.assertIn("reply budget 8,192", out)

    def test_a_refusal_is_shown_and_model_names_still_switch(self):
        self.answers = {"unload": llm.ModelSwitchError("she is answering something right now")}
        self.assertIn("Can't do that: she is answering", self.typed("/model unload"))
        with mock.patch.object(llm, "switch_model", return_value={"changed": False, "model": "coder"}) as switch:
            self.typed("/model coder")
        switch.assert_called_once()

    def test_stop_ends_the_work(self):
        class Proc:
            ended = False

            def poll(self):
                return 143 if self.ended else None

            def terminate(self):
                self.ended = True

        proc = Proc()

        def slow(*_args, on_line=None, on_start=None):
            on_start(proc)
            self.session.cancel()
            for _ in range(100):
                if proc.ended:
                    raise llm.ModelSwitchError("failed (exit 143)")
                time.sleep(0.05)
            raise AssertionError("it was not stopped")
        with mock.patch.object(llm, "model_tools", slow):
            self.assertIn("Stopped.", self.typed("/model test slots"))


class SettingsPerModelTest(unittest.TestCase):
    def setUp(self):
        self.think, self.model = cerys.THINK, cerys.MODEL
        self.engine = Path(os.environ["CERYS_ENGINE_CONFIG"])
        self.addCleanup(self._restore)
        self._run("m1")

    def _restore(self):
        self.engine.unlink(missing_ok=True)
        for name in ("m1", "m2"):
            llm.model_store.set_pref(name, think=None, context=None)
        cerys.THINK, cerys.MODEL, cerys._SETTINGS_SEEN = self.think, self.model, None
        cerys._save_cfg(think=self.think)

    def _run(self, name):
        self.engine.parent.mkdir(parents=True, exist_ok=True)
        self.engine.write_text(json.dumps({"model_name": name, "args": ["--max-context", "131072"]}))
        os.utime(self.engine, ns=(hash(name) % 10 ** 9, hash(name) % 10 ** 9))
        cerys.MODEL = ("cerys", llm.cerys_model_id())
        cerys._refresh_model()

    def test_each_model_remembers_its_thinking_level(self):
        cerys.set_think("low")
        self._run("m2")
        self.assertEqual(cerys.THINK, "low")               # nothing of its own yet: the level in use stays
        cerys.set_think("high")
        self._run("m1")
        self.assertEqual(cerys.THINK, "low")
        self._run("m2")
        self.assertEqual(cerys.THINK, "high")

    def test_a_change_made_elsewhere_is_followed(self):
        cerys.set_think("low")
        llm.model_store.set_pref("m1", think="medium")     # Cerys Desktop's Model tab, or another Repl
        cerys._refresh_model()
        self.assertEqual(cerys.THINK, "medium")

    def test_the_environment_wins(self):
        llm.model_store.set_pref("m1", think="off")
        cerys.THINK, cerys._SETTINGS_SEEN = "high", None
        with mock.patch.dict(os.environ, {"CERYS_THINK": "high"}):
            cerys._refresh_model()
        self.assertEqual(cerys.THINK, "high")

    def test_a_smaller_context_for_one_model(self):
        cfg = config.load()
        self.assertEqual(config.num_ctx(cfg), 131072)
        llm.model_store.set_pref("m1", context=65536)
        self.assertEqual(config.num_ctx(cfg), 65536)
        llm.model_store.set_pref("m1", context=1_000_000)  # never more than the engine has
        self.assertEqual(config.num_ctx(cfg), 131072)
        llm.model_store.set_pref("m1", context=65536)
        self._run("m2")
        self.assertEqual(config.num_ctx(cfg), 131072)


if __name__ == "__main__":
    unittest.main()
