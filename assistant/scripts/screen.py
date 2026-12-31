"""What the screen did after one of her actions, for the brain (server/hands.py) and the Repls (desk/desktop.py).

A program that was started has a window long before it shows anything, and it can be gone again two seconds later. Her model
can't know either: it believes the result it gets, and a picture it asks for right away is of an empty window (2026-12-30:
18 seconds spent on reading a black page, and with another model a browser that crashed was opened again and again). So the
hands wait here until the window has drawn itself and is still, and say what became of it. It is the same for every model.

It looks at small copies of the screen (a tenth of its size) that stay in memory and are thrown away at once: nothing is
stored, nothing is sent. Standard library only, for the laptop's helper uses it too.
"""
from __future__ import annotations

import operator
import os
import re
import subprocess
import time
from pathlib import Path

SCALE = 0.1                  # of the copies that are compared
STEP_S = 0.15
MOVING = 0.002               # share of a copy that may change in a still window: a cursor that blinks, a clock
EMPTY = 0.995                # one colour over this much of a page: nothing is drawn yet
BROWSER_BAR = 0.12           # the top of a browser window is there long before the page
PAGE_S, APP_S = 4.0, 2.0     # how long to wait for a page, and for a program, to draw itself
PAGE_MIN_S = 1.0             # a page is watched at least this long: a browser that can't get memory crashes in its first seconds
STILL_S, PAGE_STILL_S = 0.4, 0.9        # so long nothing moves
BUSY = 0.4                   # of one processor core: a program that uses more is still at work (measured: 1.0 to 1.9 while Google Maps
                             # loads, also in the 2 seconds in which only its grey boxes stand there; 0.0 to 0.25 when it is done)


# --- small copies of the screen -----------------------------------------------------------------------

def grab(grim: str, rect: tuple[int, int, int, int], env: dict, scale: float = SCALE) -> bytes | None:
    """That part of the screen (x, y, width, height in the layout), small, as a raw picture; None when it can't be had."""
    x, y, w, h = (int(v) for v in rect)
    if w < 1 or h < 1:
        return None
    try:
        r = subprocess.run([grim, "-g", f"{x},{y} {w}x{h}", "-s", f"{scale:g}", "-t", "ppm", "-"], env=env,
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 and r.stdout.startswith(b"P6") else None


def rect_of(window: dict | None) -> tuple[int, int, int, int] | None:
    """Where Hyprland has a window."""
    try:
        (x, y), (w, h) = window["at"], window["size"]
        return int(x), int(y), int(w), int(h)
    except (KeyError, TypeError, ValueError):
        return None


def moved(a: bytes, b: bytes) -> float:
    """How much of the picture is different, 0 to 1."""
    if a == b:
        return 0.0
    if len(a) != len(b):
        return 1.0
    return sum(map(operator.ne, a, b)) / max(1, len(a))


def empty(ppm: bytes, skip: float = 0.0) -> bool:
    """Is it one colour? skip: the share at its top that doesn't count."""
    m = re.match(rb"P6\s+(\d+)\s+(\d+)\s+\d+\s", ppm)
    if m is None:
        return False
    w, h, data = int(m[1]), int(m[2]), ppm[m.end():]
    data = data[int(h * skip) * w * 3:]
    if len(data) < 3:
        return False
    colours: dict[bytes, int] = {}
    for i in range(0, len(data) - 2, 3):
        c = data[i:i + 3]
        colours[c] = colours.get(c, 0) + 1
    return max(colours.values()) / (len(data) // 3) >= EMPTY


class Work:
    """How much of a processor core a window's program has used since the last look, with everything it started (a browser draws
    each page in a program of its own). Only times are read, at most SCAN_MAX processes. None at the first look, and when it can't be told."""
    SCAN_MAX = 512

    def __init__(self, proc: Path = Path("/proc"), clock=time.monotonic):
        self.proc, self.clock, self.last = proc, clock, None

    def __call__(self, window: dict | None) -> float | None:
        used, now = self._used((window or {}).get("pid")), self.clock()
        last, self.last = self.last, (used, now)
        if not used or last is None or now <= last[1]:
            return None
        return sum(t - last[0].get(pid, 0) for pid, t in used.items()) / os.sysconf("SC_CLK_TCK") / (now - last[1])

    def _stat(self, pid: int) -> tuple[int, int] | None:
        try:
            f = (self.proc / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()
            return int(f[11]) + int(f[12]), int(f[1])
        except (OSError, IndexError, ValueError):
            return None

    def _used(self, root) -> dict[int, int]:
        if not root:
            return {}
        times: dict[int, int] = {}
        # Prefer the kernel's per-process children list: only this window's family is read, not every process.
        todo, seen = [int(root)], set()
        while todo and len(seen) < self.SCAN_MAX:
            pid = todo.pop()
            if pid in seen:
                continue
            seen.add(pid)
            rec = self._stat(pid)
            if rec is None:
                continue
            times[pid] = rec[0]
            try:
                kids = (self.proc / str(pid) / "task" / str(pid) / "children").read_text().split()
                todo.extend(int(k) for k in kids if k.isdigit())
            except OSError:
                times.clear()
                break
        else:
            return times
        # Fallback for a /proc stand-in or an older kernel: scan all pids, capped, keeping the window's tree.
        if not times:
            all_times: dict[int, int] = {}
            children: dict[int, list[int]] = {}
            try:
                pids = [int(d) for d in os.listdir(self.proc) if d.isdigit()]
            except OSError:
                return {}
            for pid in pids[: self.SCAN_MAX]:
                rec = self._stat(pid)
                if rec is None:
                    continue
                all_times[pid] = rec[0]
                children.setdefault(rec[1], []).append(pid)
            todo, family = [int(root)], {}
            while todo:
                pid = todo.pop()
                if pid in all_times and pid not in family:
                    family[pid] = all_times[pid]
                    todo += children.get(pid, [])
            return family
        return times


# --- waiting ------------------------------------------------------------------------------------------

def settle(window, picture, limit: float, still: float, least: float = 0.0, page: bool = False, fill: bool = True, work=None,
           sleep=time.sleep, clock=time.monotonic) -> tuple[dict | None, str]:
    """Waits until a window has drawn itself, nothing in it moves and its program is quiet, for `still` seconds; `limit` seconds at most.
    window() -> the window as it is now, None/empty when it is gone; picture(window) -> a small copy of it, or None; work: a Work().
    page: the top of the window is the browser's own. fill: one colour means that nothing is drawn yet.
    Fast paths: no window means no grab; a failed grab is not polled again for the same window; polling backs off when nothing changes.
    -> (the window, "ready" | "empty": nothing drawn yet | "unseen": there are no pictures here | "gone")."""
    t0 = since = clock()
    now, last, title, blank = None, None, None, False
    step = max(0.001, float(STEP_S))
    max_step = max(step, min(0.4, step * 3))
    failed_for = None
    while True:
        latest = window()
        if not latest:
            return now, "gone"
        now, t = latest, clock()
        ident = (now.get("address"), now.get("pid")) if isinstance(now, dict) else id(now)
        shot = None
        if failed_for != ident:
            shot = picture(latest)
            if shot is None:
                failed_for = ident
        changed = False
        if shot is not None:
            blank = fill and empty(shot, BROWSER_BAR if page else 0.0)
            if last is None or moved(last, shot) > MOVING:
                since, changed, step = t, True, max(0.001, float(STEP_S))
            last = shot
        if now.get("title") != title or work is not None and (work(now) or 0) > BUSY:
            since, title, changed, step = t, now.get("title"), True, max(0.001, float(STEP_S))
        state = "unseen" if last is None else "empty" if blank else "ready"
        if t - t0 >= limit or state != "empty" and t - since >= still and t - t0 >= least:
            return now, state
        if not changed:
            step = min(max_step, step * 2)
        sleep(step)


def closer(x: float, y: float, side: int = 300) -> str:
    """After a click on a whole screen that did nothing: the part around it (0 to 1000 across the monitor), to look at before the next one."""
    left, top = (int(min(1000 - side, max(0, v - side / 2))) for v in (x, y))
    return f'Look closer before you try again: screenshot with region="{left},{top},{side},{side}", then click on that picture.'


# --- pictures she has seen ----------------------------------------------------------------------------
ACTING = frozenset({"open_app", "open_url", "click", "press_keys", "type_text", "focus_window", "close_window", "switch_workspace"})      # after these the screen is another


USED = "\n(This earlier picture isn't shown to you again; take a new screenshot to see the screen now.)"
# A screenshot for a model on this computer, which reads pictures on the processor: 896 wide, and both sides a multiple of 28, for
# these models cut a picture into squares of that size and squeeze it until it fits. Measured (NemoChonk, seven buttons on
# a 2560 x 1440 screen): 896 x 504 hit 6 in 10 s each, 768 x 432 hit 3 in 8 s, 1024 x 576 hit 4 in 15 s; the whole 1400 takes 30 s.
SIDE, GRID = 896, 28


def fitted(width: int, height: int, side: int = SIDE) -> tuple[int, int]:
    """Its size for her. Places on it are told from 0 to 1000, so it doesn't matter that it is a hair wider or narrower."""
    by = min(1.0, side / max(width, height, 1))
    return tuple(max(1, round(v * by / GRID)) * GRID for v in (width, height))


def smaller(raw: bytes, side: int = SIDE) -> bytes:
    """A picture as a JPEG of that size. The same every time, for what she has read before has to stay as it was."""
    import io

    from PIL import Image
    with Image.open(io.BytesIO(raw)) as im:
        out = io.BytesIO()
        im.convert("RGB").resize(fitted(*im.size, side), Image.Resampling.LANCZOS).save(out, "JPEG", quality=85)
        return out.getvalue()


class Rereads:
    """Does her model read a picture again at every step? Glimmer's engine keeps what it has read, NemoChonk's does not: a click after
    a screenshot took as long as the screenshot itself (28 s, 2026-12-30). No list of models: it is noticed, by a step without a
    new picture that takes about as long as the one with it, twice in a row. Then a screenshot she has acted on is put away."""
    LONG_S = 3.0

    def __init__(self):
        self.slow: dict[str, int] = {}              # model -> such steps in a row; in memory only

    def known(self, model: str) -> bool:
        return self.slow.get(model, 0) >= 2

    def step(self, model: str, took: float, new: bool, any_picture: bool, before: float) -> float:
        """After every step. before: what this returned after the last one, 0 at first."""
        if new:
            return took
        if any_picture and before > self.LONG_S:
            self.slow[model] = self.slow.get(model, 0) + 1 if took > before / 2 else 0
        return before


def used_shots(messages: list[tuple]) -> list[int]:
    """Which messages are screenshots that are over: she has done something since, or has a newer one. A message is (role, tool, has a picture)."""
    out, over = [], False
    for i in range(len(messages) - 1, -1, -1):
        role, tool, picture = messages[i]
        if role == "tool" and tool == "screenshot" and picture:
            if over:
                out.append(i)
            over = True
        elif role == "tool" and tool in ACTING:
            over = True
    return out


# --- a full graphics card -----------------------------------------------------------------------------
# A model that is bigger than the card takes all of it (NemoChonk: 15.1 of 16.3 GB), and then a browser can't get any for its
# pages: LibreWolf crashed inside the graphics driver 2 seconds after it had opened Google Maps, and she opened it again
#. With less than this free, a browser she starts draws with the processor instead.
ROOM_MIB = 1024
_MESA = (Path("/usr/share/glvnd/egl_vendor.d/50_mesa.json"), Path("/etc/glvnd/egl_vendor.d/50_mesa.json"))
_DRM = Path("/sys/class/drm")


def card_free_mib(run=subprocess.run) -> int | None:
    """Free memory of the graphics card in MiB (the fullest one's, with several); None when it can't be told."""
    free: list[int] = []
    try:
        r = run(["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5)
        if r.returncode == 0:
            free = [int(line) for line in r.stdout.split() if line.isdigit()]
    except (OSError, subprocess.SubprocessError):
        pass
    if not free:
        for total in _DRM.glob("card*/device/mem_info_vram_total"):
            try:
                free.append((int(total.read_text()) - int(total.with_name("mem_info_vram_used").read_text())) >> 20)
            except (OSError, ValueError):
                continue
    return min(free) if free else None


def without_card() -> dict[str, str]:
    """The variables that make a program draw with the processor; none when this computer can't do that."""
    mesa = next((p for p in _MESA if p.is_file()), None)
    if mesa is None:
        return {}
    return {"LIBGL_ALWAYS_SOFTWARE": "1", "__GLX_VENDOR_LIBRARY_NAME": "mesa", "__EGL_VENDOR_LIBRARY_FILENAMES": str(mesa)}


# --- what she is told ---------------------------------------------------------------------------------
LOADED = "It has finished loading."            # server/llm.py goes by these words: then no picture is needed to check it
UNCHANGED = "Nothing on the screen changed, so that may not have done anything."
SOFT = "The graphics card is full, so it draws with the processor and is a bit slower."


def said(state: str, soft: bool = False, waited: float = 0) -> str:
    """What became of a window that was opened, to put after the sentence that says where it is."""
    words = [LOADED] if state == "ready" else [
        f"There is still nothing in it after {waited:.0f} seconds; it may be loading slowly."] if state == "empty" else []
    return "".join(" " + w for w in words + ([SOFT] if soft else []))


def crashed(label: str, tries: int, free: int | None) -> str:
    """For a window that closed by itself right after it opened."""
    why = (f" The graphics card has only {free} MB left (my model takes the rest), which is the likely reason."
           if free is not None and free < ROOM_MIB else "")
    return (f"{label} opened, but its window closed again by itself right away" + (f", {tries} times" if tries > 1 else "")
            + f": it crashed.{why} Don't open it again now; tell them what happened.")
