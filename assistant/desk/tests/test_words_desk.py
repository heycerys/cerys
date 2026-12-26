"""Her words in the line REPL: code in colours, /copy, and files she makes for the owner to take along (both Repls)."""

import io
import os
import re
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rich.console import Console

import cerys
import cerys_ui as ui
import attach
import llm
import session as session_mod
import tools
from safety import Safety

ANSI = re.compile(r"\033\[[0-9;]*m")


class Tty(io.StringIO):
    def isatty(self):
        return True


def shown(text, *, step=1, tty=True):
    out = Tty() if tty else io.StringIO()
    rail = ui.Rail(out=out, width=100)
    rail.begin()
    out.truncate(0), out.seek(0)
    for k in range(0, len(text), step):
        rail.token(text[k:k + step])
    rail.ensure_line()
    return out.getvalue()


def lines(text):
    """What is on the screen, without the rail."""
    return [ln[4:] if ln[2:3] == ui.SKIN.g_rail else ln for ln in ANSI.sub("", text).splitlines()]


PY = 'def pick(rows):\n    """Return\n    `one` row."""\n    return rows[0] * 2  # note'


class CodeTest(unittest.TestCase):
    def test_colours_and_the_same_code(self):
        text = f"Here:\n```python\n{PY}\n```\nDone `x`.\n"
        for step in (1, 5, 400):
            out = shown(text, step=step)
            self.assertEqual(lines(out), ["Here:", *PY.split("\n"), "Done x."])
        def_line = next(ln for ln in out.splitlines() if "pick" in ln)
        self.assertIn(ui._ansi(ui.SKIN.node) + "def", def_line)
        self.assertIn(ui._ansi(ui.SKIN.tool) + "pick", def_line)
        inside = next(ln for ln in out.splitlines() if "one" in ln)                     # still inside the long string
        self.assertIn(ui._ansi(ui.SKIN.code), inside)
        self.assertIn(ui._ansi(ui.SKIN.muted) + "# note", out)

    def test_a_language_nobody_knows_and_a_pipe_stay_plain(self):
        out = shown("```nosuch\na `b` c\n```\n")
        self.assertEqual(lines(out), ["a `b` c"])
        self.assertIn(ui._ansi(ui.SKIN.code) + "a `b` c", out)
        self.assertNotIn("\033", shown(f"```python\n{PY}\n```\n", tty=False))
        self.assertEqual(lines(shown(f"```python\n{PY}\n```\n", tty=False)), PY.split("\n"))

    def test_the_top_50_languages(self):
        # TIOBE, December 2026, without the three that are drawn (Scratch, Ladder Logic, LabVIEW) and Xojo, which Pygments doesn't have.
        names = ("python c java cpp csharp javascript r sql rust php vb go matlab perl swift fortran dart asm delphi sas vb6 lua ada abap julia vbscript plsql objectivec cobol prolog ruby lisp "
                 "kotlin sml scala wolfram d ocaml haskell typescript xslt bat foxpro tsql solidity systemverilog").split()
        missing = [n for n in names if ui._lexer(n) is None]
        self.assertEqual(missing, [])

    def test_cut_off_blank_lines_and_long_blocks(self):
        self.assertEqual(lines(shown("```sh\nls\n\n\necho `date` | x\nhalf")), ["ls", "", "", "echo `date` | x", "half"])
        long = "\n".join(f"a{i} = {i}" for i in range(450))
        self.assertEqual(lines(shown(f"```python\n{long}\n```\n", step=50)), long.split("\n"))

    def test_nothing_new_at_startup(self):
        import subprocess
        code = "import sys, cerys_ui; print('pygments' in sys.modules, 'attach' in sys.modules)"
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=Path(ui.__file__).parent)
        self.assertEqual(r.stdout.split()[1:], ["False"])


class Base(unittest.TestCase):
    capture = False

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cerys-files-"))
        env = {"CERYS_CACHE_DIR": str(self.tmp / "cache"), "XDG_CONFIG_HOME": str(self.tmp / "conf")}
        self.events, self.out = [], io.StringIO()
        for patch in (mock.patch.dict(os.environ, env), mock.patch.object(cerys.VOICE, "say", lambda _t: None), mock.patch.object(cerys.RAIL, "out", self.out)):
            patch.start()
            self.addCleanup(patch.stop)
        self.session = session_mod.CerysSession(capture_console=self.capture, project_context="")
        self.addCleanup(self.session.close)
        self.session.subscribe(self.events.append)
        attach.MADE.clear()
        cerys.conversation.clear()
        self.addCleanup(cerys.conversation.clear)

    def typed(self, line):
        out = io.StringIO()
        with mock.patch.object(cerys, "console", Console(file=out, width=300, no_color=True)):
            self.assertTrue(self.session.command(line))
        return out.getvalue()

    def says(self, text, *replies):
        left = [{"content": r, "tool_calls": [], "raw_tool_calls": [], "usage": {}} for r in replies]
        with mock.patch.object(llm, "chat_with_fallback", side_effect=lambda *a, **k: left.pop(0) if len(left) > 1 else left[0]):
            return self.session.send(text)

    def of(self, kind):
        return [e for e in self.events if e["type"] == kind]


class CopyTest(Base):
    def test_what_is_copied(self):
        got = []
        cerys.conversation.append({"role": "assistant", "content": "Two:\n```python\na = 1\n```\nand\n```sh\nls `x`\n```\nBye."})
        with mock.patch.object(ui, "to_clipboard", lambda t: got.append(t) or True):
            self.assertIn("code block 2 of 2", self.typed("/copy"))
            self.typed("/copy 1")
            self.typed("/copy all")
            self.assertIn("has 2 code blocks", self.typed("/copy 3"))
            cerys.conversation.append({"role": "assistant", "content": "Just words."})
            self.assertIn("the answer", self.typed("/copy"))
        self.assertEqual(got, ["ls `x`", "a = 1", cerys.conversation[0]["content"], "Just words."])
        self.assertEqual(self.of("clipboard"), [])

    def test_the_terminal_way(self):
        out = Tty()
        with mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": ""}), mock.patch.object(sys, "__stdout__", out):
            self.assertTrue(ui.to_clipboard("hé"))
            self.assertEqual(out.getvalue(), "\033]52;c;aMOp\a")
            self.assertFalse(ui.to_clipboard("x" * 80_000))
        with mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": ""}), mock.patch.object(sys, "__stdout__", io.StringIO()):
            self.assertFalse(ui.to_clipboard("x"))


class AppCopyTest(Base):
    capture = True

    def test_app_gets_the_text_and_copies_it_itself(self):
        cerys.conversation.append({"role": "assistant", "content": "Hi `x`."})
        with mock.patch.object(ui, "to_clipboard", side_effect=AssertionError("not from the gateway")):
            self.session.command("/copy")
        self.assertEqual([e["text"] for e in self.of("clipboard")], ["Hi `x`."])


class FilesTest(Base):
    def test_the_tool(self):
        out = tools.make_attachment("a/b/list.md", "# Hi\n")
        self.assertIn("Made list.md", out)
        (event,) = self.of("attachment")
        path = Path(event["path"])
        self.assertEqual((path.name, path.read_text()), ("list.md", "# Hi\n"))
        self.assertEqual([stat.S_IMODE(p.stat().st_mode) for p in (path, path.parent, path.parent.parent)], [0o600, 0o700, 0o700])
        self.assertIn(str(path), self.out.getvalue().replace("~", str(Path.home())))
        for name, content in ((".env", "x"), ("id_rsa", "x"), ("a.pdf", "x"), ("a.txt", ""), ("a.txt", "x" * 1_000_001)):
            self.assertTrue(tools.make_attachment(name, content).startswith("Error:"), name)
        self.assertEqual(len(attach.MADE), 1)

    def test_who_may(self):
        safety = Safety([self.tmp])
        self.assertEqual(safety.check("chat", "make_attachment", {"name": "a.md", "content": "x"})[0], "allow")
        self.assertEqual(safety.check("plan", "make_attachment", {"name": "a.md", "content": "x"})[0], "blocked")

    def test_the_list_and_a_copy(self):
        self.assertIn("no files", self.typed("/files"))
        tools.make_attachment("list.md", "x")
        self.assertIn("1  list.md  (Markdown, 1 B)", self.typed("/files"))
        folder = self.tmp / "down"
        folder.mkdir()
        (self.tmp / "conf").mkdir()
        (self.tmp / "conf" / "user-dirs.dirs").write_text(f'XDG_DOWNLOAD_DIR="{folder}"\n')
        self.typed("/files save 1")
        self.typed("/files save 1")
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["list (2).md", "list.md"])
        self.assertIn("no folder", self.typed("/files save 1 /nowhere/at/all"))
        self.assertIn("No such file", self.typed("/files save 2"))
        self.assertEqual(Path(self.session.save_attachment(attach.MADE[0]["id"])).name, "list (3).md")
        for ident in ("../../etc/passwd", "0" * 32, ""):
            with self.assertRaises(ValueError):
                self.session.save_attachment(ident)
        with mock.patch.object(attach.subprocess, "Popen") as run:
            self.session.open_attachment_folder(attach.MADE[0]["id"])
        self.assertEqual(run.call_args[0][0], ["xdg-open", str(Path(attach.MADE[0]["path"]).parent)])

    def test_asked_for_a_file_there_is_one(self):
        self.says("make me a csv I can take with me: two planets", "Here:\n```csv\nname\nMars\n```\n")
        (event,) = self.of("attachment")
        self.assertEqual((event["name"], Path(event["path"]).read_text()), ("two-planets.csv", "name\nMars\n"))
        self.events.clear()
        self.says("make a file called notes.md", "Sure: where should it go?")                 # in a project: ordinary work
        self.says("what is a file system?", "A way to keep files.")
        self.assertEqual(self.of("attachment"), [])
        self.assertNotIn("No file was made", self.out.getvalue())
        self.says("could I get that as a file?", "I've made the file for you.")
        self.assertIn("No file was made", self.out.getvalue())
        with mock.patch.object(cerys, "NONINTERACTIVE", True):                                 # a job never leaves files behind
            self.says("make me a csv I can take with me: moons", "Io")
        self.assertEqual(self.of("attachment"), [])


if __name__ == "__main__":
    unittest.main()
