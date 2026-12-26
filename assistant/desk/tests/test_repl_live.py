"""The line REPL as they see it: the real program in a hidden terminal, with a scripted stand-in for her model. What the other tests can't notice (they
read text, not a screen): for three days in December 2026 every colour was printed as "?[38;2;...m", words fell out of her answers, and a question
of hers could not be answered. Needs tmux and Chromium."""
import concurrent.futures
import json
import os
import re
import shlex
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

DESK = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(DESK))
import llm  # noqa: E402
from safety import Safety  # noqa: E402

look = llm._load_script("look")
CORES = len(os.sched_getaffinity(0))
SLOWER = 1 if CORES > 7 else 3          # a small computer gets more time to answer
LONG = "Here is `code` and **bold** text, and a longer sentence that goes on for a while so that it has to wrap at the edge of the window, the way her answers usually do."


def run(steps, keys, wait=0.0, cfg=None, args="", files=None):
    """(the screen as text, what she was sent, the project folder's files)"""
    with tempfile.TemporaryDirectory(prefix="cerys-live-") as tmp:
        t = Path(tmp)
        for d in ("run", "cfg", "proj"):
            (t / d).mkdir(mode=0o700)
        (t / "cfg" / "config.json").write_text(json.dumps(cfg or {}))
        for name, text in (files or {}).items():
            (t / "proj" / name).write_text(text)
        env = {**os.environ, "CERYS_DESK_CONFIG_DIR": f"{t}/cfg", "CERYS_CACHE_DIR": f"{t}/cache", "CERYS_USER_MEMORY": f"{t}/mem.md", "CERYS_APP_PEER_DIR": f"{t}/peers", "CERYS_VOICE_FILE": f"{t}/v.json",
               "XDG_STATE_HOME": f"{t}/state", "XDG_RUNTIME_DIR": f"{t}/run", "REPL_SCRIPT": json.dumps(steps), "REPL_LOG": f"{t}/log"}
        for name in ("COLUMNS", "LINES", "CERYS_EDIT_AGENT_FD"):
            env.pop(name, None)
        shot = look.terminal(f"{shlex.quote(sys.executable)} {shlex.quote(str(DESK / 'tests' / 'repl_with_script.py'))} {args}", cwd=t / "proj", keys=keys, wait=wait * SLOWER, env=env, ready="· thinking", longest=60)
        log = Path(env["REPL_LOG"])
        sent = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
        return shot["text"], sent, {p.name: p.read_text() for p in (t / "proj").iterdir() if p.is_file()}


@unittest.skipUnless(shutil.which("tmux") and look.browser(), "needs tmux and Chromium")
class LiveRepl(unittest.TestCase):
    CASES = {
        "answer": lambda: run([{"tool": "list_directory", "args": {"path": "."}}, {"say": LONG}], "hello, Enter", 2.5),
        "slow": lambda: run([{"say": LONG, "pace": 0.05}], "hello, Enter", 3.5),
        "yes": lambda: run([{"tool": "run_shell", "args": {"command": "git reset --hard; echo ran > ran.txt"}}, {"say": "Finished."}], "go, Enter, y, Enter", 2),
        "no": lambda: run([{"tool": "run_shell", "args": {"command": "git reset --hard; echo ran > ran.txt"}}, {"say": "Then not."}], "go, Enter, n, Enter", 2),
        "other": lambda: run([{"tool": "run_shell", "args": {"command": "git reset --hard; echo ran > ran.txt"}}, {"say": "Then not."}], "go, Enter, yellow, Enter", 1.5),
        "always": lambda: run([{"tool": "run_shell", "args": {"command": "npm install --dry-run nothing-x"}}, {"tool": "run_shell", "args": {"command": "npm install --dry-run nothing-y"}}, {"say": "Both."}],
                              "go, Enter, a, Enter", 4, {"trust": False}),
        "outside": lambda: run([{"tool": "run_shell", "args": {"command": "docker ps --filter name=nothing-like-this"}}, {"say": "Then not."}], "how is it?, Enter, n, Enter", 1.5),
        "stopped": lambda: run([{"tool": "run_shell", "args": {"command": "python3 -c \"import os; open(os.path.expanduser('~/cerys-was-here'), 'w')\""}}, {"say": "I'll stay in the project."}], "go, Enter", 1.5),
        "look": lambda: run([{"tool": "write_file", "args": {"path": "index.html", "content": "<title>Shop</title><h1>Shop</h1>"}}, {"say": "Done."}, {"tool": "look_at", "args": {"target": "index.html"}},
                             {"say": "Seen."}], "make a page, Enter", 5),
        "menu": lambda: run([], "/comm", 0.8),
        "own": lambda: run([{"say": "Fine."}], "!echo from-them, Enter, read @a.txt and @.env, Escape, Enter", 1.5, files={"a.txt": "inside a", ".env": "KEY=hidden-value"}),
        "stop": lambda: run([{"say": "one two three four five six seven eight", "pace": 1.0}], "count, Enter, Escape", 1.5),      # slow, so the key comes in between
    }

    @classmethod
    def setUpClass(cls):
        with concurrent.futures.ThreadPoolExecutor(max(1, min(10, CORES // 2))) as pool:      # each has a terminal and folders of its own; a small computer does a few at a time
            cls.got = {name: pool.submit(case) for name, case in cls.CASES.items()}

    def test_colours_are_colours(self):
        for name in ("answer", "yes", "look"):
            self.assertNotRegex(self.got[name].result()[0], r"\[[0-9;]+m|\?\[")

    def test_no_word_is_lost(self):
        for name in ("answer", "slow"):
            text = " ".join(re.sub(r"^\W+", "", line) for line in self.got[name].result()[0].splitlines())
            self.assertIn(re.sub(r"[`*]", "", LONG), re.sub(r"\s+", " ", text))

    def test_a_question_can_be_answered(self):
        text, _, files = self.got["yes"].result()
        self.assertIn("allow it?", text)
        self.assertIn("Finished.", text)
        self.assertEqual(files.get("ran.txt"), "ran\n")
        text, sent, files = self.got["no"].result()
        self.assertNotIn("ran.txt", files)
        self.assertIn("declined", sent[-1]["content"])

    def test_only_an_answer_is_an_answer(self):
        text, sent, files = self.got["other"].result()
        self.assertNotIn("ran.txt", files)
        self.assertIn("Queued", text)
        self.assertEqual(len(sent), 1)                     # she still waits

    def test_always_covers_the_next_one(self):
        text, sent, _ = self.got["always"].result()
        self.assertIn("a always", text)
        self.assertEqual(text.count("allow it?"), 1)
        self.assertEqual(len(sent), 3)

    @unittest.skipIf(Safety.shared_rule("sandbox").why_not(), "there is no sandbox on this computer")
    def test_more_than_the_sandbox_gives_is_asked(self):
        text, sent, _ = self.got["outside"].result()
        for words in ("run this outside the sandbox", "docker ps --filter name=nothing-like-this", "Why: it talks to Docker, and that is full control of this computer.", "a always", "Then not."):
            self.assertIn(words, text)
        self.assertIn("They said no", sent[-1]["content"])
        text, sent, _ = self.got["stopped"].result()
        self.assertNotIn("allow it?", text)
        self.assertIn("[Sandbox] The command was stopped from writing", sent[-1]["content"])

    def test_she_looks_before_she_says_done(self):
        text, sent, _ = self.got["look"].result()
        self.assertTrue(any("haven't looked at it" in str(m["content"]) for m in sent))
        self.assertIn("/pictures 1", text)
        self.assertEqual(len(sent[-1]["images"]), 1)

    def test_menu_and_what_he_types(self):
        self.assertIn("/commit", self.got["menu"].result()[0])
        text, sent, _ = self.got["own"].result()
        self.assertIn("from-them", text)
        self.assertIn("inside a", sent[0]["content"])
        self.assertIn("echo from-them", sent[0]["content"])
        self.assertNotIn("hidden-value", json.dumps(sent))

    def test_escape_stops_her(self):
        text, _, _ = self.got["stop"].result()
        self.assertIn("Stopping", text)
        self.assertNotIn("eight", text)


if __name__ == "__main__":
    unittest.main()
