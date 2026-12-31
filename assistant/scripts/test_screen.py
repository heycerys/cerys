"""What the screen did after one of her actions (scripts/screen.py, server/hands.py): pages that load, windows that crash, a full
graphics card, the same page twice, clicks that do nothing. A pretend desktop and a pretend clock: nothing is opened.

    .venv/bin/python scripts/test_screen.py
"""
import base64
import io
import os
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

TMP = Path(tempfile.mkdtemp(prefix="assistant-screen-"))
os.environ["ASSISTANT_DATA_DIR"] = str(TMP / "data")
os.environ["ASSISTANT_WORKSPACE"] = str(TMP / "workspace")
os.environ["CERYS_APP_PEER_DIR"] = str(TMP / "peers")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PIL import Image  # noqa: E402

from server import hands, images, llm  # noqa: E402

eyes, fails = hands.eyes, 0
hands.SYSTEMD_RUN = None


def check(name, ok, info=""):
    global fails
    fails += not ok
    print(("PASS " if ok else "FAIL ") + name + (f"  ({info})" if info != "" and not ok else ""))


W, H = 40, 25


def ppm(top=(230, 230, 230), page=(20, 20, 20), dots=0):
    """A window: the browser's own top, and a page of one colour with some dots on it."""
    data = bytearray(bytes(top) * (W * 3) + bytes(page) * (W * (H - 3)))
    for i in range(dots):
        at = (W * 3 + i * 7) * 3
        data[at:at + 3] = bytes((200, i % 256, 90))
    return b"P6\n%d %d\n255\n" % (W, H) + bytes(data)


EMPTY, HALF, MAP = ppm(), ppm(dots=30), ppm(dots=110)


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def settle(script, limit=8.0, still=0.9, least=2.0, **kw):
    """script(t) -> (title or None when the window is gone, picture or None)."""
    c = Clock()

    def window():
        title = script(c.t)[0]
        return None if title is None else {"title": title}
    win, state = eyes.settle(window, lambda _w: script(c.t)[1], limit, still, least, sleep=c.sleep, clock=c, **kw)
    return state, round(c.t, 1), win


# ---- waiting ----
state, t, win = settle(lambda t: ("Maps", EMPTY) if t < 3 else ("London - Maps", HALF) if t < 3.6 else ("London - Maps", MAP), page=True)
check("a page is waited for until it is drawn and still", state == "ready" and 4.4 <= t <= 5.2 and win["title"] == "London - Maps", (state, t, win))
state, t, _ = settle(lambda t: ("Maps", EMPTY), page=True)
check("a page that stays empty is said to be empty, not loaded", state == "empty" and 8 <= t < 8.5, (state, t))
state, t, _ = settle(lambda t: ("Video", ppm(dots=20 + int(t * 10) * 13 % 90)), page=True)
check("a page that never stands still (a video) is there after the limit", state == "ready" and 8 <= t < 8.5, (state, t))
state, t, win = settle(lambda t: ("Maps", EMPTY) if t < 2.4 else (None, None), page=True)
check("a window that goes away is noticed", state == "gone" and t < 3 and win["title"] == "Maps", (state, t, win))
state, t, _ = settle(lambda t: ("Notes", HALF), limit=3, still=0.4, least=0)
check("a program that is there at once costs half a second", state == "ready" and t <= 0.6, (state, t))
state, t, _ = settle(lambda t: ("Notes", None), limit=3, still=0.4, least=0)
check("without pictures it claims nothing about what is drawn", state == "unseen" and eyes.LOADED not in eyes.said(state), (state, t))
load = lambda c, until: (lambda _w: 1.2 if c.t < until and not 3.2 < c.t < 3.6 else 0.1)  # noqa: E731
c = Clock()
_, state = eyes.settle(lambda: {"title": "Maps"}, lambda _w: HALF, 8, 0.9, 2, page=True, work=load(c, 5), sleep=c.sleep, clock=c)
check("grey boxes that stand still aren't the page while the browser is still at work, also with a short pause in it", state == "ready" and 5.8 <= c.t <= 6.3, (state, c.t))
fam = TMP / "proc"
def stat(pid, parent, ticks):  # noqa: E302
    (fam / str(pid)).mkdir(parents=True, exist_ok=True)
    (fam / str(pid) / "stat").write_text(f"{pid} (a (b) c) S {parent} " + "0 " * 9 + f"{ticks} 0 0 0")
hz, c = os.sysconf("SC_CLK_TCK"), Clock()  # noqa: E305
for row in ((10, 1, 5), (11, 10, 5), (12, 11, 5), (99, 1, 5)):
    stat(*row)
work = eyes.Work(fam, c)
first, c.t = work({"pid": 10}), 1.0
stat(12, 11, 5 + hz), stat(99, 1, 5 + 9 * hz)
check("a program's work counts with what it started, and nobody else's", first is None and work({"pid": 10}) == 1.0 and work({}) is None)
blink = [ppm(dots=30), ppm(dots=30)[:-3] + b"\xff\xff\xff"]
state, t, _ = settle(lambda t: ("Editor", blink[int(t * 6) % 2]), limit=3, still=0.4, least=0)
check("a cursor that blinks doesn't count as moving", state == "ready" and t < 1, (state, t))
check("the browser's own top doesn't make a page look drawn", eyes.empty(EMPTY, eyes.BROWSER_BAR) and not eyes.empty(EMPTY) and not eyes.empty(HALF, eyes.BROWSER_BAR))


# ---- fast paths ----
c, calls = Clock(), []
win, state = eyes.settle(lambda: None, lambda _w: calls.append(1) or HALF, 4.0, 0.3, sleep=c.sleep, clock=c)
check("no window: settle returns at once without a picture", state == "gone" and calls == [] and c.t == 0, (state, calls, c.t))
c, calls = Clock(), []
win, state = eyes.settle(lambda: {}, lambda _w: calls.append(1) or HALF, 4.0, 0.3, sleep=c.sleep, clock=c)
check("an empty window mapping counts as gone too (no grim polling)", state == "gone" and calls == [] and c.t == 0, (state, calls, c.t))
c, calls = Clock(), []
win, state = eyes.settle(lambda: {"title": "App"}, lambda _w: calls.append(1) or None, 4.0, 0.3, sleep=c.sleep, clock=c)
check("a failed grab is not polled again every step", state == "unseen" and len(calls) == 1, (state, calls))
c = Clock()
win, state = eyes.settle(lambda: {"title": "Maps"}, lambda _w: MAP, eyes.PAGE_S, eyes.PAGE_STILL_S, eyes.PAGE_MIN_S,
                         page=True, sleep=c.sleep, clock=c)
check("a normal page with the real defaults settles within 2 s", state == "ready" and c.t <= 2.0, (state, c.t))


# ---- opening ----
class Proc:
    def __init__(self, pid):
        self.pid, self.rc = pid, None

    def poll(self):
        return self.rc


class Desk:
    """A desktop on which a browser is started. crashes: how many of its starts end that way; soft_too: also without the card."""
    def __init__(self, crashes=0, soft_too=False, ends=-11, picture=MAP, running=False):
        self.windows, self.starts, self.crashes, self.soft_too, self.ends, self.picture = [], [], crashes, soft_too, ends, picture
        if running:
            self.windows.append(self.window(1, "Old"))

    @staticmethod
    def window(pid, title):
        return {"address": f"0x{pid:x}", "class": "librewolf", "title": title, "pid": pid, "focusHistoryID": 0, "at": [0, 0], "size": [800, 500],
                "workspace": {"name": "3"}}

    def spawn(self, argv, soft=False):
        proc = Proc(100 + len(self.starts))
        self.starts.append(soft)
        self.windows.append(dict(self.window(proc.pid, "London - Maps"), looks=0, dies=len(self.starts) <= self.crashes and (self.soft_too or not soft), proc=proc))
        return proc

    def clients(self):
        for w in list(self.windows):
            if "looks" in w:
                w["looks"] += 1
                if w["dies"] and w["looks"] > 4:
                    self.windows.remove(w)
                    w["proc"].rc = self.ends
        return [dict(w) for w in self.windows]


URL = "https://maps.example/london"


def on(desk, what, free=8000, soft=True):
    small = dict(PAGE_S=0.4, APP_S=0.3, PAGE_MIN_S=0.1, PAGE_STILL_S=0.03, STILL_S=0.03, STEP_S=0.01, card_free_mib=lambda: free,
                 without_card=lambda: {"LIBGL_ALWAYS_SOFTWARE": "1"} if soft else {})
    with patch.multiple(eyes, **small), patch.multiple(
            hands, _hypr_clients=desk.clients, _hyprland_ok=lambda: True, _spawn_detached=desk.spawn, _grab=lambda *_a: desk.picture, CRASH_WAIT_S=0.2, GUI_WAIT_S=1.0,
            _target_workspace=lambda _w="": None, _focus=lambda c: c, _default_browser=lambda: (["/usr/bin/librewolf"], "LibreWolf", {"librewolf"})):
        try:
            return what()
        except hands.HandsError as e:
            return f"refused: {e}"


def fresh(desk, **kw):
    hands._OPENED.clear()
    return on(desk, lambda: hands.open_url(URL), **kw)


desk = Desk()
said = fresh(desk)
check("a page that loads: the result says so, and no picture is needed to see it", eyes.LOADED in said and bool(llm._IN_FRONT.search(said)) and desk.starts == [False], said)
again = on(desk, lambda: hands.open_url(URL))
check("the same page again a moment later: its window comes to the front, nothing is opened", len(desk.starts) == 1 and "still open" in again and bool(llm._IN_FRONT.search(again)), again)
on(desk, lambda: hands.open_url(URL, workspace="current"))
check("one more when she says where", len(desk.starts) == 2)
with patch.object(hands, "AGAIN_S", 0):
    on(desk, lambda: hands.open_url(URL))
check("and later it is opened as ever", len(desk.starts) == 3)

desk = Desk(picture=EMPTY)
said = fresh(desk)
check("a page that is still empty: said so, and she may look", "nothing in it" in said and eyes.LOADED not in said and not llm._IN_FRONT.search(said), said)

desk = Desk(crashes=1)
said = fresh(desk)
check("a browser that crashes is started once more without the graphics card", desk.starts == [False, True] and eyes.LOADED in said and eyes.SOFT in said, (desk.starts, said))
desk = Desk(crashes=9, soft_too=True)
said = fresh(desk)
check("crashed twice: an error that says so, and no third try", desk.starts == [False, True] and said.startswith("refused:") and "crashed" in said and "Don't open it again" in said, (desk.starts, said))
desk = Desk(crashes=9)
said = fresh(desk, soft=False)
check("where it can't draw without the card it isn't tried again", desk.starts == [False] and "crashed" in said, (desk.starts, said))
desk = Desk()
said = fresh(desk, free=600)
check("a full graphics card: the browser doesn't even try to use it", desk.starts == [True] and eyes.SOFT in said, (desk.starts, said))
desk = Desk(running=True)
said = fresh(desk, free=600)
check("a browser that runs already opens the page itself: nothing is said about how it draws", desk.starts == [False] and eyes.SOFT not in said, (desk.starts, said))
desk = Desk(crashes=1, ends=0)
said = fresh(desk)
check("a window that somebody closed isn't a crash, and isn't opened again", desk.starts == [False] and "closed again" in said and "crashed" not in said, (desk.starts, said))

# ---- in a place of its own ----
with patch.object(hands, "SYSTEMD_RUN", "/usr/bin/systemd-run"):
    run = TMP / "run"
    (run / "systemd").mkdir(parents=True)
    env = {"PATH": "/usr/bin:/bin", "XDG_RUNTIME_DIR": str(run)}
    check("without a systemd of their it is started as before", hands._own_scope(["true"], env) == ["true"])
    (run / "systemd/private").touch()
    inside = hands._own_scope(["true", "--x"], env)
    check("a program she starts isn't a part of the brain: a restart of the brain leaves its window open", "--scope" in inside and inside[-3:] == ["--", "true", "--x"], inside)
    check("a program that isn't there is still a clean error", hands._own_scope(["no-such-program-here"], env) == ["no-such-program-here"])


# ---- clicks and keys ----
class Front:
    def __init__(self, after):
        self.now, self.after = ({"address": "0x1", "class": "librewolf", "title": "A", "at": [0, 0], "size": [80, 50]}, HALF), after

    def act(self):
        self.now = self.after


def did(after):
    front = Front(after)
    with patch.multiple(eyes, STILL_S=0.02, STEP_S=0.01), patch.multiple(hands._Watch, WAIT_S=0.2, PAGE_WAIT_S=0.2), \
            patch.multiple(hands, _front=lambda: front.now[0], _grab=lambda *_a: front.now[1]):
        with hands._Watch() as w:
            front.act()
        return w.said()


same = Front(None).now[0]
check("a click that changed nothing: she is told", did((same, HALF)).strip() == eyes.UNCHANGED)
check("one that changed something: nothing to add", did((same, MAP)) == "")
check("another page: its title", "The window now shows" in did((dict(same, title="B"), MAP)))
check("another window: its name", "is in front now" in did((dict(same, address="0x2", title="Dialog"), MAP)))
_old_still, _old_step = eyes.STILL_S, eyes.STEP_S
eyes.STILL_S, eyes.STEP_S = 0.4, 0.15
try:
    front = Front(None)
    front.now = (same, HALF)
    with patch.multiple(hands, _front=lambda: front.now[0], _grab=lambda *_a: front.now[1]):
        t0 = time.monotonic()
        with hands._Watch() as w:
            pass
        out = w.said()
        dt = time.monotonic() - t0
    check("a stable click/type finishes within one step, not a full settle", out.strip() == eyes.UNCHANGED and dt <= 0.16,
          (out, round(dt, 3)))
finally:
    eyes.STILL_S, eyes.STEP_S = _old_still, _old_step

def nobody():
    raise hands.HandsError("no window list")


with patch.object(hands, "_front", nobody):
    with hands._Watch() as w:
        pass
    check("a click that worked isn't an error because the windows can't be listed", w.said() == "")

# ---- the graphics card, and what is kept ----
runs = lambda out, rc=0: lambda *_a, **_k: type("R", (), {"returncode": rc, "stdout": out})()  # noqa: E731
check("free memory of the fullest card", eyes.card_free_mib(runs("630\n9000\n")) == 630)
check("a nearly full card (600 MiB free) is read from nvidia-smi", eyes.card_free_mib(runs("600\n")) == 600)
mesa = TMP / "mesa.json"
mesa.write_text("{}")
with patch.object(eyes, "_MESA", (mesa,)):
    check("and that picks the software renderer for a browser", "LIBGL_ALWAYS_SOFTWARE" in eyes.without_card())
with patch.object(eyes, "_MESA", (TMP / "no-mesa.json",)):
    check("without Mesa nothing is claimed", eyes.without_card() == {})
desk = Desk()
said = fresh(desk, free=eyes.card_free_mib(runs("600\n")))
check("a browser launch on 600 MiB free uses software rendering once, no crash loop", desk.starts == [True] and eyes.SOFT in said, (desk.starts, said))
with patch.object(eyes, "_DRM", TMP):
    check("no card that can be asked: nothing is claimed", eyes.card_free_mib(runs("", 9)) is None)
argv = []
with patch.object(eyes.subprocess, "run", lambda a, **_k: argv.append(a) or type("R", (), {"returncode": 0, "stdout": MAP})()):
    check("the small copies go through memory, never into a file", eyes.grab("grim", (0, 0, 10, 10), {}) == MAP and argv[0][-1] == "-", argv)

# ---- the pictures she gets ----
R = eyes.Rereads()
s1 = R.step("m", 7.0, True, True, 0.0)
s1 = R.step("m", 6.5, False, True, s1)
check("one slow step proves nothing", s1 == 7.0 and not R.known("m"))
R.step("m", 6.9, False, True, s1)
check("two in a row: this model reads its pictures again every time", R.known("m") and not R.known("other"))
for t in (6.0, 0.4, 6.0):
    R.step("g", t, False, True, 7.0)
check("a quick step in between: it doesn't", not R.known("g"))
row = [("user", None, False), ("tool", "screenshot", True), ("assistant", None, False), ("tool", "click", False), ("tool", "screenshot", True), ("assistant", None, False)]
check("a screenshot is over when she has acted or has a newer one, the last one isn't", eyes.used_shots(row) == [1] and eyes.used_shots(row[:3]) == [] and eyes.used_shots(row[:4]) == [1])
check("a photo of theirs or a page she looked at is never put away", eyes.used_shots([("user", None, True), ("tool", "look_at", True), ("tool", "click", False)]) == [])
png = io.BytesIO()
Image.new("RGB", (2560, 1440), "steelblue").save(png, "PNG")
name = images.save(images.clean_tool_image(png.getvalue()))
side = lambda tool, here: max(Image.open(io.BytesIO(base64.b64decode(llm._picture_for_her(tool, name, here).split(",")[1]))).size)  # noqa: E731
check("a model here gets a screenshot small, one elsewhere gets all of it, and so does they", (side("screenshot", True), side("screenshot", False), side("look_at", True)) == (eyes.SIDE, 1400, 1400))
check("both sides fit the squares that these models cut a picture into", eyes.fitted(2560, 1440) == (896, 504) and eyes.fitted(768, 432) == (756, 420) and eyes.fitted(1920, 1200) == (896, 560) and eyes.fitted(9, 3000) == (28, 896))
check("and it is the same picture every time (prompt cache)", llm._picture_for_her("screenshot", name, True) == llm._picture_for_her("screenshot", name, True))
check("after a miss she is told where to look closer", 'region="811,0,300,300"' not in eyes.closer(961, 89) and 'region="700,0,300,300"' in eyes.closer(961, 89) and 'region="350,350,300,300"' in eyes.closer(500, 500))
shot = [{"role": "user", "content": "x"}, {"role": "tool", "name": "screenshot", "content": [{"type": "text", "text": "Shot."}, {"type": "image_url"}]}]
click = {"role": "tool", "name": "click", "content": "Clicked."}
check("right after a screenshot she aims, otherwise she talks", llm._aiming(shot) and not llm._aiming([*shot, click]) and not llm._aiming(shot[:1]))
later = [*shot, click]
llm._put_away(later)
check("nothing is put away while nobody knows that it costs time", isinstance(later[1]["content"], list))
with patch.object(llm._rereads, "known", lambda _m: True):
    llm._put_away(later)
check("then the used one is a note, the same as in a later answer", later[1]["content"] == "Shot." + llm.OLD_SCREENSHOT_NOTE)

# ---- "Can you open ...?" ----
Q = llm._is_voice_question
asks = ["Can you open Google Maps and go to London?", "Could you please close the browser?", "Can you just play some music?", "Would you go to workspace three?"]
wants = ["Can you tell me the time?", "What is on my screen?", "Can you open the log and tell me what it says?", "Is the browser open?", "Can you read it to me?", "How do I open Maps?"]
check("a request with a question mark is a request", not any(map(Q, asks)), [a for a in asks if Q(a)])
check("and a question stays a question", all(map(Q, wants)), [w for w in wants if not Q(w)])

print(f"\n{'all passed' if not fails else f'{fails} failed'}")
sys.exit(bool(fails))
