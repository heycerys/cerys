"""Her pictures (tools look_at and look_at_terminal, pictures.py), what they can type (mentions.py, repl_input.py), kept sessions, `cerys -p`, and the project's rules."""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

DESK = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(DESK))
import cerys  # noqa: E402
import media  # noqa: E402
import memory  # noqa: E402
import mentions  # noqa: E402
import pictures  # noqa: E402
import repl_input  # noqa: E402
import session as session_mod  # noqa: E402
import sessions  # noqa: E402
import tools  # noqa: E402
from safety import Safety  # noqa: E402

look = cerys.llm._load_script("look")


def png(w=300, h=200) -> bytes:
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", (w, h), "#224466").save(out, "PNG")
    return out.getvalue()


class Folder(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="cerys-typing-")
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()
        was = cerys.WORK_DIR
        cerys.set_workdir(str(self.dir))
        self.addCleanup(cerys.set_workdir, was)
        mentions._files["root"] = ""


class Pictures(Folder):
    @unittest.skipUnless(look.browser(), "needs Chromium")
    def test_look_at_gives_her_the_picture_and_what_is_wrong(self):
        (self.dir / "index.html").write_text("<title>Hi</title><div style='width:1600px'>wide</div>")
        got = tools.execute_tool("look_at", {"target": "index.html"})
        self.assertIn("320px wider" if "320px" in got else "wider than the screen", got)
        self.assertEqual(len(got.images), 1)
        meta = pictures.add(got.images[0])
        self.assertEqual(Path(meta["path"]).stat().st_mode & 0o777, 0o600)
        self.assertTrue(pictures.data_url(meta["id"]).startswith("data:image/jpeg;base64,"))

    def test_what_may_be_looked_at(self):
        s = Safety([self.dir])
        self.assertEqual(s.check("chat", "look_at", {"target": "localhost:5173"})[0], "allow")
        self.assertEqual(s.check("chat", "look_at", {"target": "~/.ssh/page.html"})[0], "confirm")
        self.assertEqual(s.check("plan", "look_at", {"target": "a.html"})[0], "allow")
        self.assertEqual(s.check("plan", "look_at_terminal", {"command": "ls"})[0], "blocked")
        self.assertEqual(s.check("auto", "look_at_terminal", {"command": "rm -rf /"})[0], "confirm")
        for outside in ("https://example.com", "http://192.168.1.1/", "http://localhost@example.com/", "file.txt", "nothing.html"):
            self.assertTrue(tools.execute_tool("look_at", {"target": outside}).startswith("Error"), outside)

    def test_only_our_own_pictures_by_id(self):
        self.assertIsNone(pictures.add({"path": "/etc/passwd"}))
        for bad in ("../../x", "/etc/passwd", "", None, "0" * 32):
            with self.assertRaises(pictures.Gone):
                pictures.find(bad)

    def test_drawn_where_a_terminal_can(self):
        meta = media.store_image(png())
        self.assertEqual([pictures.protocol(e) for e in ({"TERM": "xterm-kitty"}, {"TERM_PROGRAM": "ghostty"}, {"TERM_PROGRAM": "iTerm.app"}, {"TERM": "xterm-256color"}, {"TERM": "xterm-kitty", "TMUX": "x"})],
                         ["kitty", "kitty", "iterm", "", ""])
        text = pictures.drawn(meta["path"], "kitty", 80)
        self.assertEqual(text.count("\n"), 1)                                   # one block: a prompt drawn in between would cut it
        self.assertTrue(text.endswith("\n"))
        self.assertTrue(all(len(p.split("\x1b\\")[0].split(";", 1)[1]) <= 4096 for p in text.split("\x1b_G")[1:]))
        self.assertEqual(pictures.for_terminal({"path": meta["path"]}, io.StringIO(), 80), "")

    def test_frontends_hear_of_it(self):
        seen, session = [], session_mod.CerysSession()
        self.addCleanup(session.close)
        session.subscribe(seen.append)
        meta = media.store_image(png())
        with mock.patch.object(cerys.RAIL, "out", io.StringIO()):
            cerys.RAIL.picture({"path": meta["path"], "name": "a page"})
        event = next(e for e in seen if e["type"] == "picture")
        self.assertEqual((event["name"], event["width"]), ("a page", 300))
        self.assertNotIn("path", event)
        self.assertTrue(session.picture(event["id"]).startswith("data:image/jpeg"))
        with self.assertRaises(ValueError):
            session.picture("../x")


class Typing(Folder):
    def test_menu(self):
        labels = [i["label"] for i in mentions.complete("/re")]
        for name in ("/resume", "/review", "/research"):
            self.assertIn(name, labels)
        self.assertTrue(all(i["hint"] for i in mentions.complete("/")))
        self.assertEqual(mentions.complete("hello /re"), [])
        for command in ("/model", "/sessions", "/pictures", "/skill", "/agents", "/tasks", "/telegram", "/undo", "/files", "/copy", "/queue", "/voice"):
            self.assertIn(command, mentions.commands(), command)

    def test_files(self):
        (self.dir / "src").mkdir()
        for name in ("src/app.py", "src/my notes.md", ".env", "server.key"):
            (self.dir / name).write_text("secret-or-not")
        labels = [i["label"] for i in mentions.complete("see @")]
        self.assertIn("src/app.py", labels)
        self.assertFalse({".env", "server.key"} & set(labels))
        self.assertEqual(mentions.complete("see @app")[0]["insert"], "@src/app.py")
        self.assertEqual(mentions.complete("see @notes")[0]["insert"], '@"src/my notes.md"')
        self.assertEqual(mentions.complete("mail me@app"), [])
        block, pics, notes = mentions.expand('look at @src/app.py, @"src/my notes.md" and @.env, thanks @somebody')
        self.assertEqual((block.count("secret-or-not"), pics, len(notes)), (2, [], 1))
        (self.dir / "p.png").write_bytes(png())
        self.assertEqual(len(mentions.expand("what is @p.png?")[1]), 1)
        (self.dir / "l.txt").write_text("\n".join(f"line{n}" for n in range(1, 30)))
        block = mentions.expand("@l.txt#3-4")[0]
        self.assertIn("line4", block)
        self.assertNotIn("line5", block)

    def test_pasted_picture_goes_with_its_words(self):
        session = session_mod.CerysSession()
        self.addCleanup(session.close)
        got = []

        def model(conversation, *_a, **_k):
            got.append(conversation[-1])
            return {"content": "ok", "tool_calls": [], "raw_tool_calls": [], "usage": {}}
        with mock.patch.object(cerys.llm, "chat_with_fallback", model), mock.patch.object(cerys.RAIL, "out", io.StringIO()):
            self.assertEqual(session.paste_picture(png()), "[picture 1] ")
            session.send("[picture 1] what is this")
            session.paste_picture(png())
            session.send("I took it out again")
        self.addCleanup(cerys.conversation.clear)
        self.assertEqual([len(m.get("images", [])) for m in got], [1, 0])

    def test_live_out(self):
        class Out(io.StringIO):
            pass
        inner, out = Out(), None
        out = repl_input.LiveOut(inner)
        out.write("\r| one")
        out.write("\r| two")
        self.assertEqual((inner.getvalue(), out.live()), ("", "| two"))
        out.write("\r\x1b[K")
        self.assertEqual(out.live(), "")
        out.write("\x1b[1mHello ")
        out.write("there\x1b[0m\nnext")
        self.assertEqual((inner.getvalue(), out.live()), ("\x1b[1mHello there\x1b[0m\n", "next"))
        out.close()
        self.assertIn("next", inner.getvalue())

    def test_a_yes_that_lasts(self):
        s = Safety([self.dir], trust=False)
        one, two = {"command": "npm install a"}, {"command": "npm install b"}
        self.assertEqual(s.check("chat", "run_shell", one)[0], "confirm")
        self.assertTrue(s.can_always("run_shell", one))
        s.always("run_shell", one)
        self.assertEqual(s.check("chat", "run_shell", two)[0], "allow")
        for never in ("npm install b && rm -rf ~", "sudo npm install", "rm -r x", "git push --force", "git reset --hard", "npm run x"):
            verdict = s.check("chat", "run_shell", {"command": never})[0]
            self.assertTrue(verdict == "confirm" or never == "npm run x", never)
            self.assertFalse(s.can_always("run_shell", {"command": never}) and never != "npm run x", never)
        self.assertFalse(s.can_always("save_skill", {"name": "x"}))


class Kept(Folder):
    def test_off_until_he_wants_it(self):
        self.assertFalse(cerys.config.DEFAULTS["keep_sessions"])
        with mock.patch.dict(cerys._cfg, keep_sessions=False), mock.patch.object(cerys, "conversation", [{"role": "user", "content": "hello"}]):
            cerys._keep_session()
        self.assertEqual(sessions.listed(cerys.CACHE_DIR, str(self.dir)), [])

    def test_kept_found_and_gone_on_with(self):
        sessions.new()
        key = "sk-" + "a1B2" * 8
        talk = [{"role": "user", "content": f"fix the door, my key is {key}"}, {"role": "assistant", "content": "Done."}]
        with mock.patch.dict(cerys._cfg, keep_sessions=True), mock.patch.object(cerys, "conversation", talk):
            cerys._keep_session()
            cerys._keep_session()
        rows = sessions.listed(cerys.CACHE_DIR, str(self.dir))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["path"].stat().st_mode & 0o777, 0o600)
        self.assertNotIn(key, rows[0]["path"].read_text())
        self.assertTrue(rows[0]["path"].match("conversation_*.json"))           # what the clean-up and "Forget everything" look for
        self.assertEqual(sessions.listed(cerys.CACHE_DIR, "/somewhere/else"), [])
        self.addCleanup(cerys.conversation.clear)
        self.assertTrue(cerys.resume_session("door"))
        self.assertEqual(cerys.conversation[-1]["content"], "Done.")
        rows[0]["path"].unlink()
        self.assertFalse(cerys.resume_session())

    def test_print(self):
        script = ("import sys, os; sys.path.insert(0, os.environ['DESK']); import cerys\n"
                  "cerys.llm.chat_with_fallback = lambda c, s, on_token=None, **k: (on_token('The '), on_token('answer.'), {'content': 'The answer. ' + str(len(c[-1]['content'])), 'tool_calls': [], 'raw_tool_calls': [], 'usage': {}})[-1]\n"
                  "cerys._refresh_model = lambda: cerys.MODEL\nsys.exit(cerys.main())")
        env = {**os.environ, "DESK": str(DESK)}
        go = lambda *a, stdin="": subprocess.run([sys.executable, "-c", script, *a], input=stdin, capture_output=True, text=True, cwd=self.dir, env=env, timeout=60)  # noqa: E731
        self.assertEqual(go("-p", "hi").stdout, "The answer. 2\n")
        self.assertEqual(go("-p", "hi", stdin="12345\n").stdout, "The answer. 9\n")
        one = json.loads(go("-p", "hi", "--output-format", "json").stdout)
        self.assertEqual((one["ok"], one["text"]), (True, "The answer. 2"))
        lines = [json.loads(x) for x in go("-p", "hi", "--output-format", "stream-json", "--mode", "plan").stdout.splitlines()]
        self.assertEqual((lines[0]["type"], lines[-1]["type"]), ("assistant_delta", "result"))
        self.assertEqual(go("-p").returncode, 2)
        end, kept_open = os.pipe()                       # somebody who starts her and never closes this
        self.addCleanup(lambda: (os.close(end), os.close(kept_open)))
        got = subprocess.run([sys.executable, "-c", script, "-p", "hi"], stdin=end, capture_output=True, text=True, cwd=self.dir, env=env, timeout=30)
        self.assertEqual(got.stdout, "The answer. 2\n")

    def test_project_rules(self):
        (self.dir / ".git").mkdir()
        (self.dir / "sub").mkdir()
        self.assertEqual(memory.project_rules(str(self.dir / "sub")), "")
        (self.dir / "CLAUDE.md").write_text("Use tabs.")
        self.assertIn("Use tabs.", memory.startup_context(str(self.dir / "sub"))["project"])
        (self.dir / "AGENTS.md").write_text("Use spaces.")
        self.assertIn("Use spaces.", memory.startup_context(str(self.dir))["project"])
        self.assertNotIn("Use tabs.", memory.startup_context(str(self.dir))["project"])


if __name__ == "__main__":
    unittest.main()
