"""P2.11 — opt-in desktop control tools (Hyprland/Wayland, temp dirs, fake desktop only)."""

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import config
import safety
import tools

ENV_KEYS = ("CERYS_DESK_CONFIG_DIR", "CERYS_CACHE_DIR", "CERYS_DESKTOP_TOOLS")
DESKTOP_NAMES = {"open_app", "open_url", "list_windows", "list_workspaces", "switch_workspace",
                 "focus_window", "close_window", "type_text", "press_keys", "move_cursor", "click",
                 "clipboard_get", "clipboard_set", "screenshot"}


def _png(w=64, h=48):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (180, 40, 40)).save(buf, "PNG")
    return buf.getvalue()


def client(addr, cls, title, *, focused=False, hid=5, pid=100, ws="1"):
    return {"address": addr, "class": cls, "initialClass": cls, "title": title,
            "focused": focused, "focusHistoryID": 0 if focused else hid, "pid": pid,
            "workspace": {"name": ws}, "mapped": True}


class DesktopBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.cfg = self.base / "cfg"
        self.cache = self.base / "cache"
        self.cfg.mkdir(mode=0o700)
        self._env = {k: os.environ.get(k) for k in ENV_KEYS}
        os.environ["CERYS_DESK_CONFIG_DIR"] = str(self.cfg)
        os.environ["CERYS_CACHE_DIR"] = str(self.cache)
        os.environ.pop("CERYS_DESKTOP_TOOLS", None)
        self._desktop_env = os.environ.get("XDG_RUNTIME_DIR")
        os.environ["XDG_RUNTIME_DIR"] = str(self.base / "run")
        (self.base / "run").mkdir(mode=0o700)
        self._project = tools.PROJECT_DIR
        tools.PROJECT_DIR = str(self.base)
        tools._DESKTOP_CACHE.update(sig=None, on=False)
        tools._EXT["desktop_names"].clear()
        tools.register_extensions(force=True)
        if "desktop" in sys.modules:
            import desktop
            desktop.DISCOVER_DESKTOP = False
            desktop._policy_cache.update(sig=None, policy=None)
            desktop._entries_cache.update(at=0.0, entries=None)
            desktop._browser_cache.update(at=0.0, value=None)
            desktop._OPENED.clear()
            desktop._LAST_SHOT.clear()
            desktop._CHOSEN_WORKSPACE.update(name="", until=0.0)

    def tearDown(self):
        tools.register_extensions(force=True)
        for name in list(tools._EXT.get("desktop_names") or ()):
            tools.TOOLS.pop(name, None)
        tools._EXT["desktop_names"].clear()
        tools._DESKTOP_CACHE.update(sig=None, on=False)
        tools.PROJECT_DIR = self._project
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        if self._desktop_env is not None:
            os.environ["XDG_RUNTIME_DIR"] = self._desktop_env
        if "desktop" in sys.modules:
            import desktop
            desktop._policy_cache.update(sig=None, policy=None)
            desktop._entries_cache.update(at=0.0, entries=None)
            desktop._OPENED.clear()
            desktop._CHOSEN_WORKSPACE.update(name="", until=0.0)
        self.tmp.cleanup()

    def enable(self):
        os.environ["CERYS_DESKTOP_TOOLS"] = "1"
        tools.register_extensions(force=True)
        import desktop
        desktop.DISCOVER_DESKTOP = False
        desktop._policy_cache.update(sig=None, policy=None)
        return desktop

    def write_config(self, data):
        path = self.cfg / "config.json"
        path.write_text(json.dumps(data))
        os.chmod(path, 0o600)
        import desktop
        desktop._policy_cache.update(sig=None, policy=None)


class DesktopRegistrationTest(DesktopBase):
    def test_default_disabled_zero_cost_and_no_import(self):
        for name in DESKTOP_NAMES:
            self.assertNotIn(name, tools.TOOLS)
        names = {t["function"]["name"] for t in tools.build_ollama_tools()}
        self.assertFalse(names & DESKTOP_NAMES)
        self.assertFalse(tools._desktop_enabled())
        env = dict(os.environ)
        env.update({"CERYS_DESK_CONFIG_DIR": str(self.cfg), "CERYS_CACHE_DIR": str(self.cache),
                    "CERYS_ENGINE_CONFIG": str(self.base / "engine.json")})
        env.pop("CERYS_DESKTOP_TOOLS", None)
        script = (
            "import sys; sys.path.insert(0, %r); import tools; "
            "s = tools.build_ollama_tools(); names = {t['function']['name'] for t in s}; "
            "print('desktop' in sys.modules, bool(names & set(%r)))"
        ) % (str(Path(tools.__file__).resolve().parent), sorted(DESKTOP_NAMES))
        r = subprocess.run([sys.executable, "-c", script], env=env,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "False False")

    def test_enable_via_env_and_config_roundtrip(self):
        desktop = self.enable()
        self.assertTrue(DESKTOP_NAMES <= set(tools.TOOLS))
        schema = {t["function"]["name"]: t["function"] for t in tools.build_ollama_tools()}
        self.assertTrue(DESKTOP_NAMES <= set(schema))
        self.assertEqual(schema["click"]["parameters"]["properties"]["x"]["type"], "integer")
        self.assertEqual(schema["click"]["parameters"]["properties"]["button"]["enum"],
                         ["left", "right", "middle"])
        self.assertEqual(schema["open_app"]["parameters"]["properties"]["new_window"]["type"],
                         "boolean")
        self.assertIn("workspace", schema["open_app"]["parameters"]["properties"])
        self.assertIn("region", schema["screenshot"]["parameters"]["properties"])
        os.environ["CERYS_DESKTOP_TOOLS"] = "0"
        tools.register_extensions(force=True)
        self.assertFalse(DESKTOP_NAMES & set(tools.TOOLS))
        os.environ.pop("CERYS_DESKTOP_TOOLS", None)
        self.write_config({"desktop_tools": True})
        tools.register_extensions(force=True)
        self.assertTrue(DESKTOP_NAMES <= set(tools.TOOLS))
        self.write_config({"desktop_tools": False})
        tools.register_extensions(force=True)
        self.assertFalse(DESKTOP_NAMES & set(tools.TOOLS))


class DesktopPolicyTest(DesktopBase):
    def test_allow_and_deny_lists_for_apps_and_origins(self):
        desktop = self.enable()
        self.write_config({"desktop_tools": True, "desktop": {
            "deny_apps": ["firefox"], "allow_origins": ["example.com", "*.wikipedia.org"],
            "deny_origins": ["evil.example.com"]}})
        self.assertIn("deny list", tools.desktop_open_app("firefox"))
        desktop._app_allowed("kitty")                       # not denied
        self.assertEqual(desktop._url_allowed("https://example.com/a"), "example.com")
        self.assertEqual(desktop._url_allowed("https://en.wikipedia.org/"), "en.wikipedia.org")
        with self.assertRaises(desktop.DesktopError) as e:
            desktop._url_allowed("https://other.test/")
        self.assertIn("allow list", str(e.exception))
        with self.assertRaises(desktop.DesktopError) as e:
            desktop._url_allowed("https://sub.evil.example.com/")
        self.assertIn("allow list", str(e.exception))     # not allowed by allow_origins
        self.write_config({"desktop_tools": True, "desktop": {
            "deny_origins": ["bad.test"], "allow_origins": ["*.test"]}})
        with self.assertRaises(desktop.DesktopError) as e:
            desktop._url_allowed("https://bad.test/")
        self.assertIn("deny list", str(e.exception))
        for bad in ("file:///etc/passwd", "javascript:alert(1)", "https://user:pw@example.com",
                    "https:///nohost", "not a url"):
            with self.assertRaises(desktop.DesktopError):
                desktop._url_allowed(bad)
        self.write_config({"desktop_tools": True, "desktop": {"allow_apps": ["kitty*"]}})
        desktop._app_allowed("kitty")
        with self.assertRaises(desktop.DesktopError):
            desktop._app_allowed("spotify")

    def test_bad_config_is_ignored(self):
        desktop = self.enable()
        (self.cfg / "config.json").write_text("not json")
        desktop._policy_cache.update(sig=None, policy=None)
        self.assertEqual(desktop.policy()["deny_apps"], [])


class DesktopWindowsTest(DesktopBase):
    def test_list_windows_and_focus_and_close(self):
        desktop = self.enable()
        clients = [client("0x1", "firefox", "Mozilla Firefox", focused=True, hid=0),
                   client("0x2", "cerys-cockpit", "Cerys Desktop", hid=1),
                   client("0x3", "kitty", "shell", hid=2)]
        calls = []

        def fake_run(argv, timeout=15, input_text=None):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, stdout="ok\n", stderr="")

        with mock.patch.object(desktop, "_hypr_clients", side_effect=lambda: [dict(c) for c in clients]), \
             mock.patch.object(desktop, "_binary", side_effect=lambda name, hint="": f"/usr/bin/{name}"), \
             mock.patch.object(desktop, "_hyprland_ok", return_value=True), \
             mock.patch.object(desktop, "_run_gui", side_effect=fake_run), \
             mock.patch.object(desktop.time, "sleep"):
            out = desktop.list_windows()
            self.assertIn("3 windows open", out)
            self.assertIn("* 1. Firefox", out)
            self.assertIn("Cerys Desktop", out)
            # focus an unfocused window: dispatch + verify via _client
            target = {"addr": "0x3"}

            def fake_clients():
                rows = []
                for c in clients:
                    row = dict(c)
                    row["focused"] = c["address"] == target["addr"]
                    row["focusHistoryID"] = 0 if row["focused"] else c["focusHistoryID"] or 4
                    rows.append(row)
                return rows

            def dispatch(argv, timeout=15, input_text=None):
                calls.append(argv)
                if len(argv) > 2 and "hl.dsp.focus" in argv[2] and "address:0x3" in argv[2]:
                    target["addr"] = "0x3"
                return subprocess.CompletedProcess(argv, 0, stdout="ok\n", stderr="")

            with mock.patch.object(desktop, "_hypr_clients", side_effect=fake_clients), \
                 mock.patch.object(desktop, "_run_gui", side_effect=dispatch):
                focused = desktop.focus_window("kitty")
                self.assertIn("in front now", focused)
                # closing the last-opened window when that is Cerys Desktop without naming it is refused
                desktop._OPENED[:] = [{"address": "0x2", "app": "Cerys Desktop", "t": 0}]
                err = tools.desktop_close_window("last")
                self.assertIn("Cerys Desktop", err)
                self.assertIn("left it open", err)

    def test_close_window_really_closes_and_reports(self):
        desktop = self.enable()
        clients = [client("0x1", "firefox", "Docs", focused=True, hid=0)]
        removed = {"done": False}

        def fake_run(argv, timeout=15, input_text=None):
            if argv[1:3] == ["dispatch", "hl.dsp.window.close({ window = \"address:0x1\" })"]:
                removed["done"] = True
            return subprocess.CompletedProcess(argv, 0, stdout="ok\n", stderr="")

        def fake_clients():
            return [] if removed["done"] else [dict(clients[0])]

        with mock.patch.object(desktop, "_hypr_clients", side_effect=fake_clients), \
             mock.patch.object(desktop, "_binary", side_effect=lambda name, hint="": f"/usr/bin/{name}"), \
             mock.patch.object(desktop, "_hyprland_ok", return_value=True), \
             mock.patch.object(desktop, "_run_gui", side_effect=fake_run), \
             mock.patch.object(desktop.time, "sleep"):
            out = desktop.close_window("firefox")
        self.assertIn("Closed Firefox", out)

    def test_open_app_reuses_existing_window(self):
        desktop = self.enable()
        existing = client("0x1", "firefox", "Mozilla Firefox", focused=True, hid=0)
        with mock.patch.object(desktop, "_hyprland_ok", return_value=True), \
             mock.patch.object(desktop, "_hypr_clients", return_value=[existing]), \
             mock.patch.object(desktop, "_resolve_app",
                               return_value=(["firefox"], "Firefox", {"firefox"})), \
             mock.patch.object(desktop, "_spawn_detached") as spawn:
            out = desktop.open_app("firefox")
        self.assertIn("already open", out)
        spawn.assert_not_called()

    def test_workspaces_fresh_open_and_region_zoom(self):
        desktop = self.enable()
        desk_app = client("0x1", "cerys-cockpit", "Cerys Desktop", ws="1")
        firefox = client("0x2", "firefox", "Mozilla Firefox", ws="1", hid=1)
        monitors = [
            {"id": 0, "name": "HDMI-A-1", "focused": False, "x": -1920, "y": 0, "width": 1920,
             "height": 1080, "scale": 1,
             "activeWorkspace": {"id": 2, "name": "2"}},
            {"id": 1, "name": "DP-1", "focused": True, "x": 0, "y": 0, "width": 2560,
             "height": 1440, "scale": 1,
             "activeWorkspace": {"id": 1, "name": "1"}},
        ]
        state = {"mons": [dict(m) for m in monitors], "clients": [dict(desk_app), dict(firefox)]}
        calls = []

        def fake_run(argv, timeout=15, input_text=None):
            calls.append(argv)
            if argv[0].endswith("hyprctl") and argv[1] == "dispatch":
                expr = argv[2]
                if expr.startswith("hl.dsp.focus({ workspace"):
                    target = expr.split("=")[1].split("}")[0].strip().strip('"')
                    focused = next((m for m in state["mons"] if m.get("focused")), state["mons"][0])
                    focused["activeWorkspace"] = {"name": target,
                                                  "id": int(target) if target.isdigit() else target}
                return subprocess.CompletedProcess(argv, 0, stdout="ok\n", stderr="")
            if argv[0].endswith("hyprctl") and argv[1] == "monitors":
                return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(state["mons"]), stderr="")
            if argv[0].endswith("hyprctl") and argv[1] == "workspaces":
                return subprocess.CompletedProcess(argv, 0, stdout="[]", stderr="")
            if argv[0].endswith("grim"):
                Path(argv[-1]).write_bytes(_png(200, 120))
                return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
            return subprocess.CompletedProcess(argv, 0, stdout="ok\n", stderr="")

        def spawn(argv):
            return None

        with mock.patch.object(desktop, "_hyprland_ok", return_value=True), \
             mock.patch.object(desktop, "_binary", side_effect=lambda name, hint="": f"/usr/bin/{name}"), \
             mock.patch.object(desktop, "_monitors", side_effect=lambda: [dict(m) for m in state["mons"]]), \
             mock.patch.object(desktop, "_hypr_workspaces", return_value=[]), \
             mock.patch.object(desktop, "_hypr_clients",
                               side_effect=lambda: [dict(c) for c in state["clients"]]), \
             mock.patch.object(desktop, "_run_gui", side_effect=fake_run), \
             mock.patch.object(desktop, "_resolve_app",
                               return_value=(["firefox"], "Firefox", {"firefox"})), \
             mock.patch.object(desktop, "_spawn_detached", side_effect=spawn):
            out = desktop.list_workspaces()
            self.assertIn("Next fresh workspace: 3", out)
            self.assertIn("Workspace 1 on DP-1", out)
            out = desktop.switch_workspace("3")
            self.assertIn("Switched to workspace 3", out)
            self.assertTrue(any("hl.dsp.focus({ workspace = 3 })" in " ".join(c) for c in calls))
            shot = desktop.screenshot(region="250,250,500,500")
            self.assertIn("region 250,250,500,500", shot[0])
            self.assertEqual(desktop._LAST_SHOT.get("region"), (250.0, 250.0, 500.0, 500.0))
            # Region screenshot is actually cropped (200x120 -> 100x60).
            from PIL import Image
            shot_path = Path(shot[0].split("saved to ", 1)[1].split(" ", 1)[0])
            self.assertEqual(Image.open(shot_path).size, (100, 60))
        self.assertIn("Error:", tools.desktop_switch_workspace("nope99"))

    def test_open_url_validates_and_spawns_browser(self):
        desktop = self.enable()
        calls = []

        def fake_spawn(argv):
            calls.append(argv)
            return None

        with mock.patch.object(desktop, "_hyprland_ok", return_value=False), \
             mock.patch.object(desktop, "_default_browser",
                               return_value=(["firefox"], "Firefox", {"firefox"})), \
             mock.patch.object(desktop, "_spawn_detached", side_effect=fake_spawn):
            out = desktop.open_url("https://example.com/page")
        self.assertIn("Started Firefox", out)
        self.assertEqual(calls, [["firefox", "https://example.com/page"]])
        self.assertIn("Error:", tools.desktop_open_url("file:///etc/passwd"))
        calls.clear()
        with mock.patch.object(desktop, "_hyprland_ok", return_value=False), \
             mock.patch.object(desktop, "_default_browser",
                               return_value=(["/usr/lib/librewolf/librewolf"], "LibreWolf",
                                             {"librewolf"})), \
             mock.patch.object(desktop, "_spawn_detached", side_effect=fake_spawn):
            out = desktop.open_app("browser")
        self.assertIn("Started LibreWolf", out)
        self.assertEqual(calls, [["/usr/lib/librewolf/librewolf"]])


class DesktopSettleTest(DesktopBase):
    """The Repl's hands behave as the brain's (scripts/test_screen.py has the details): the shared file is wired in."""
    URL = "https://maps.example/london"

    def opening(self, desktop, dies=(), free=8000):
        windows, starts, procs = [], [], []

        class Proc:
            def __init__(self, pid):
                self.pid, self.rc, self.looks = pid, None, 0

            def poll(self):
                return self.rc

        def spawn(argv, soft=False):
            procs.append(Proc(100 + len(starts)))
            starts.append(soft)
            windows.append({**client(f"0x{procs[-1].pid:x}", "librewolf", "London", focused=True, hid=0), "pid": procs[-1].pid, "at": [0, 0], "size": [80, 50]})
            return procs[-1]

        def clients():
            for p in procs:
                p.looks += 1
                if procs.index(p) in dies and p.looks > 4 and p.rc is None:
                    p.rc = -11
                    windows[:] = [w for w in windows if w["pid"] != p.pid]
            return [dict(w) for w in windows]
        eyes = desktop.eyes
        page = b"P6\n4 25\n255\n" + bytes(range(256)) + bytes(44)
        with mock.patch.multiple(eyes, PAGE_S=0.4, PAGE_MIN_S=0.1, PAGE_STILL_S=0.03, STEP_S=0.01, card_free_mib=lambda: free, without_card=lambda: {"LIBGL_ALWAYS_SOFTWARE": "1"}), \
             mock.patch.multiple(desktop, _hyprland_ok=lambda: True, _hypr_clients=clients, _spawn_detached=spawn, _grab=lambda *_a: page, _focus=lambda c: c, CRASH_WAIT_S=0.2,
                                 _target_workspace=lambda _w="": None, _default_browser=lambda: (["/usr/bin/librewolf"], "LibreWolf", {"librewolf"})):
            desktop._OPENED.clear()
            return [tools.desktop_open_url(self.URL), tools.desktop_open_url(self.URL)], starts

    def test_a_page_is_waited_for_and_opened_once(self):
        (first, again), starts = self.opening(self.enable())
        self.assertIn("It has finished loading.", first)
        self.assertIn("still open from a moment ago", again)
        self.assertEqual(starts, [False])

    def test_a_crash_is_tried_once_without_the_card_and_then_told(self):
        (first, _), starts = self.opening(self.enable(), dies=(0,))
        self.assertIn("draws with the processor", first)
        self.assertEqual(starts, [False, True])
        (first, _), starts = self.opening(self.enable(), dies=(0, 1, 2, 3))
        self.assertTrue(first.startswith("Error:") and "crashed" in first, first)
        self.assertEqual(starts[:2], [False, True])

    def test_a_full_card_is_not_even_tried(self):
        self.assertEqual(self.opening(self.enable(), free=600)[1], [True])


class PicturesForHerTest(DesktopBase):
    def test_screenshots_are_small_and_aimed_at_and_put_away(self):
        import base64
        import io

        import llm
        from PIL import Image
        shot = Path(self.cfg) / "s.jpg"
        shot.write_bytes(_png(1400, 788))
        msgs = [{"role": "user", "content": "x"}, {"role": "tool", "tool_name": "screenshot", "tool_call_id": "a", "content": "Shot.", "images": [{"path": str(shot), "mime": "image/png"}]}]
        width = lambda m: Image.open(io.BytesIO(base64.b64decode(m["content"][1]["image_url"]["url"].split(",")[1]))).width  # noqa: E731
        self.assertEqual(width(llm._to_openai(msgs, "S", "local")[2]), llm.eyes.SIDE)
        self.assertEqual(width(llm._to_openai(msgs, "S")[2]), 1400)
        self.assertTrue(llm._aiming(msgs))
        used = [*msgs, {"role": "tool", "tool_name": "click", "tool_call_id": "b", "content": "Clicked."}]
        self.assertFalse(llm._aiming(used))
        self.assertIsInstance(llm._to_openai(used, "S", "local")[2]["content"], list)
        with mock.patch.object(llm._rereads, "known", return_value=True):
            self.assertEqual(llm._to_openai(used, "S", "local")[2]["content"], "Shot." + llm.eyes.USED)
            self.assertIsInstance(llm._to_openai(msgs, "S", "local")[2]["content"], list)


class DesktopInputTest(DesktopBase):
    def test_type_text_and_press_keys(self):
        desktop = self.enable()
        seen = []

        def fake_run(argv, timeout=15, input_text=None):
            seen.append(argv)
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        with mock.patch.object(desktop, "_hyprland_ok", return_value=False), \
             mock.patch.object(desktop, "_wtype", return_value="/usr/bin/wtype"), \
             mock.patch.object(desktop, "_run_gui", side_effect=fake_run):
            out = desktop.type_text("hello world")
            self.assertIn("Typed 11 characters into the window in front", out)
            self.assertEqual(seen[-1], ["/usr/bin/wtype", "--", "hello world"])
            out = desktop.press_keys("ctrl+l, example.com, Return")
        self.assertIn("Pressed ctrl+l, typed 'example.com', Return", out)
        joined = " ".join(" ".join(a) for a in seen)
        self.assertIn("-M ctrl -P l -p l -m ctrl", joined)
        self.assertIn("Return", joined)
        self.assertIn("Error:", tools.desktop_type_text(""))
        self.assertIn("too much", tools.desktop_type_text("x" * 8001))

    def test_input_refuses_app_in_front_unless_named(self):
        desktop = self.enable()
        clients = [client("0x1", "cerys-cockpit", "Cerys Desktop", focused=True, hid=0)]
        with mock.patch.object(desktop, "_hyprland_ok", return_value=True), \
             mock.patch.object(desktop, "_hypr_clients", return_value=clients), \
             mock.patch.object(desktop, "_wtype", return_value="/usr/bin/wtype"):
            out = tools.desktop_type_text("hi")
        self.assertIn("Cerys Desktop is in front", out)

    def test_mouse_scaling_click_and_clipboard(self):
        desktop = self.enable()
        monitors = [{"name": "DP-1", "x": 100, "y": 50, "width": 2000, "height": 1000,
                     "scale": 1.0, "focused": True, "transform": 0}]
        dispatches = []

        def fake_run(argv, timeout=15, input_text=None):
            dispatches.append({"argv": argv, "input": input_text})
            if argv[-1] == "cursorpos":
                return subprocess.CompletedProcess(argv, 0, stdout="1100,550\n", stderr="")
            if argv[0].endswith("wl-paste"):
                return subprocess.CompletedProcess(argv, 0, stdout="clip text", stderr="")
            if argv[0].endswith("wl-copy"):
                return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
            return subprocess.CompletedProcess(argv, 0, stdout="ok\n", stderr="")

        with mock.patch.object(desktop, "_hyprland_ok", return_value=True), \
             mock.patch.object(desktop, "_binary", side_effect=lambda name, hint="": f"/usr/bin/{name}"), \
             mock.patch.object(desktop, "_monitors", return_value=monitors), \
             mock.patch.object(desktop, "_run_gui", side_effect=fake_run), \
             mock.patch.object(desktop, "_cursor_pos", return_value=(1100, 550)), \
             mock.patch.object(desktop, "_ydotool", return_value="/usr/bin/ydotool"), \
             mock.patch.object(desktop, "_hypr_clients", return_value=[client("0x1", "kitty", "t", focused=True)]):
            out = desktop.move_cursor(500, 500)
            self.assertIn("desktop pixel 1100,550", out)
            out = desktop.click("left", 500, 500)
            self.assertIn("Clicked left", out)
            self.assertEqual(desktop.clipboard_get(), "clip text")
            self.assertIn("Copied 5 characters", desktop.clipboard_set("hello"))
        self.assertTrue(any("hl.dsp.cursor.move" in " ".join(x["argv"]) for x in dispatches))
        self.assertIn("Error:", tools.desktop_move_cursor(1001, 0))
        self.assertIn("Error:", tools.desktop_click("sideways"))


class DesktopScreenshotAuditTest(DesktopBase):
    def test_screenshot_attaches_cleaned_image_and_audits_owner_only(self):
        desktop = self.enable()
        png = _png()

        def fake_run(argv, timeout=15, input_text=None):
            Path(argv[-1]).write_bytes(png)
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        with mock.patch.object(desktop, "_binary", side_effect=lambda name, hint="": f"/usr/bin/{name}"), \
             mock.patch.object(desktop, "_monitors", return_value=[]), \
             mock.patch.object(desktop, "_run_gui", side_effect=fake_run):
            result = tools.execute_tool("screenshot", {})
        self.assertIsInstance(result, tools.ToolResult)
        self.assertIn("Screenshot of all screens saved to", str(result))
        self.assertNotIn("base64", str(result).lower())
        self.assertEqual(len(result.images), 1)
        img = Path(result.images[0]["path"])
        self.assertTrue(img.is_file())
        self.assertEqual(result.images[0]["mime"], "image/jpeg")
        self.assertEqual(img.stat().st_mode & 0o777, 0o600)
        shot = Path(str(result).split("saved to ", 1)[1].split(" ", 1)[0])
        self.assertTrue(shot.is_file())
        self.assertEqual(shot.stat().st_mode & 0o777, 0o600)
        self.assertEqual(shot.parent.stat().st_mode & 0o777, 0o700)
        audit = desktop.audit_path()
        self.assertTrue(audit.is_file())
        self.assertEqual(audit.stat().st_mode & 0o777, 0o600)
        rows = [json.loads(line) for line in audit.read_text().splitlines()]
        self.assertEqual(rows[-1]["tool"], "screenshot")
        self.assertEqual(rows[-1]["outcome"], "ok")
        # typed text must never appear in the audit log
        with mock.patch.object(desktop, "_hyprland_ok", return_value=False), \
             mock.patch.object(desktop, "_wtype", return_value="/usr/bin/wtype"), \
             mock.patch.object(desktop, "_run_gui",
                               return_value=subprocess.CompletedProcess(["wtype"], 0, "", "")):
            tools.desktop_type_text("super-secret-typing")
        rows = [json.loads(line) for line in audit.read_text().splitlines()]
        self.assertNotIn("super-secret-typing", audit.read_text())
        self.assertEqual(rows[-1]["tool"], "type_text")
        self.assertEqual(rows[-1]["target"], "19 chars")

    def test_screenshot_prunes_old_shots_and_safety_modes(self):
        desktop = self.enable()
        self.write_config({"desktop_tools": True, "desktop": {"keep_screenshots": 10}})
        desk = self.base / "proj"
        desk.mkdir()
        s = safety.Safety([desk], trust=False)
        s.careful = True
        self.assertEqual(s.check("chat", "open_app", {"app": "kitty"})[0], "confirm")
        self.assertEqual(s.check("chat", "type_text", {"text": "hi"})[0], "confirm")
        self.assertEqual(s.check("plan", "open_app", {"app": "kitty"})[0], "blocked")
        self.assertEqual(s.check("plan", "type_text", {"text": "hi"})[0], "blocked")
        self.assertEqual(s.check("plan", "list_windows", {})[0], "confirm")  # ask mode still confirms
        self.assertEqual(s.check("plan", "screenshot", {})[0], "confirm")
        st = safety.Safety([desk], trust=True)
        self.assertEqual(st.check("chat", "open_app", {"app": "kitty"})[0], "allow")
        self.assertEqual(st.check("plan", "open_app", {"app": "kitty"})[0], "blocked")
        self.assertEqual(st.check("plan", "list_windows", {})[0], "allow")

        d = desktop.shots_dir()
        for i in range(15):
            old = d / f"shot-old-{i}.png"
            old.write_bytes(b"x")
            os.chmod(old, 0o600)
        png = _png()

        def fake_run(argv, timeout=15, input_text=None):
            Path(argv[-1]).write_bytes(png)
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        with mock.patch.object(desktop, "_binary", side_effect=lambda name, hint="": f"/usr/bin/{name}"), \
             mock.patch.object(desktop, "_monitors", return_value=[]), \
             mock.patch.object(desktop, "_run_gui", side_effect=fake_run):
            desktop.screenshot()
        left = list(d.glob("shot-*.png"))
        self.assertLessEqual(len(left), 10)


if __name__ == "__main__":
    unittest.main()
