"""Does a model fit this computer? An estimate from the size of its file, the window she needs and the memory there is.

It is only an estimate, and everything that shows it says so: a runner packs the model in its own way, and other programs use the
card too. Read here: `nvidia-smi`, /sys/class/drm (AMD) and /proc/meminfo. Nothing is kept. Standard library only.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

NEED_WINDOW = 32768            # her instructions and tools alone take about 22,000 tokens (83,000 characters)
GOOD_WINDOW = 65536            # what she gets when it fits on the card: longer conversations
GIB = 2 ** 30
DESKTOP = GIB                  # of the card, for the screen and other programs
OVERHEAD = GIB * 6 // 10       # what a runner needs besides the model and its window
SYSTEM_RAM = 4 * GIB           # of the ordinary memory, for everything else that runs
ROOM_MIB = 1024                # free VRAM the screen and other programs need (scripts/screen.py ROOM_MIB)
ROOM = ROOM_MIB << 20
DRM, MEMINFO = Path("/sys/class/drm"), Path("/proc/meminfo")

WORDS = {
    "card": "Fits on the graphics card.",
    "partly": "Fits only partly on the graphics card, so it is slower.",
    "memory": "Runs without a graphics card, so it is slow.",
    "too_big": "Too big for this computer.",
    "small_window": "Its window is too small for her instructions and tools.",
    "unknown": "",
}


# ---------- the memory there is ----------

def _nvidia() -> list[dict]:
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total,memory.used", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    cards = []
    for line in out.splitlines():
        parts = [p.strip() for p in line.rsplit(",", 2)]
        if len(parts) == 3 and parts[1].isdigit() and parts[2].isdigit():
            cards.append({"name": parts[0], "total": int(parts[1]) << 20, "used": int(parts[2]) << 20})
    return cards


def _amd() -> list[dict]:
    cards = []
    for path in sorted(DRM.glob("card*/device/mem_info_vram_total")):
        try:
            total = int(path.read_text())
            used = int(path.with_name("mem_info_vram_used").read_text())
        except (OSError, ValueError):
            continue
        if total >= 2 * GIB:                       # less is a processor's own graphics, which borrows ordinary memory
            cards.append({"name": "AMD graphics card", "total": total, "used": used})
    return cards


def hardware() -> dict:
    """{"cards": [{"name", "total", "used"}], "vram", "used", "ram", "ram_used"} (bytes)."""
    cards = _nvidia() or _amd()
    ram = free = 0
    try:
        for line in MEMINFO.read_text().splitlines():
            if line.startswith("MemTotal:"):
                ram = int(line.split()[1]) << 10
            elif line.startswith("MemAvailable:"):
                free = int(line.split()[1]) << 10
    except (OSError, ValueError, IndexError):
        pass
    return {"cards": cards, "vram": sum(c["total"] for c in cards), "used": sum(c.get("used", 0) for c in cards),
            "ram": ram, "ram_used": max(0, ram - free)}


def used_bytes(hw: dict) -> int:
    """VRAM already in use: explicit `used`, else the sum of the cards' used."""
    if isinstance(hw.get("used"), (int, float)):
        return max(0, int(hw["used"]))
    return max(0, sum(int(c.get("used") or 0) for c in hw.get("cards") or []))


def free_bytes(hw: dict) -> int:
    """VRAM free right now, before reserving the desktop margin."""
    return max(0, int(hw.get("vram") or 0) - used_bytes(hw))


def admission(hw: dict | None = None, reserve_mib: int | None = None) -> tuple[bool, str]:
    """Whether her engine may load a model now without taking the screen's/studio's VRAM.

    Returns (ok, reason). When no graphics card is visible it doesn't block (no card to guard)."""
    hw = hardware() if hw is None else hw
    if not hw.get("vram"):
        return True, "no graphics card to reserve on"
    free = free_bytes(hw)
    reserve = max(ROOM_MIB, int(reserve_mib or 0)) << 20
    if free < reserve:
        return False, (f"only {free / GIB:.2f} GiB free on the graphics card; leave at least "
                       f"{reserve / GIB:.2f} GiB for the desktop and other programs"
                       + (f" (vram_reserve_mib {int(reserve_mib or 0)})" if reserve_mib else ""))
    return True, f"{free / GIB:.1f} GiB free on the graphics card"


# ---------- the estimate ----------

def kv_per_token(shape: dict) -> int:
    """Bytes the window takes for each token, from the numbers in the model's header; 0 when they aren't there."""
    get = lambda k: shape.get(k) if type(shape.get(k)) is int and shape[k] > 0 else 0  # noqa: E731
    layers, heads, kv_heads = get("block_count"), get("attention.head_count"), get("attention.head_count_kv")
    per_layer = kv_heads or heads
    if not layers or not per_layer:
        return 0
    key = get("attention.key_length") or (get("embedding_length") // heads if heads else 0)
    value = get("attention.value_length") or key
    # some kinds keep a window in every n-th layer only
    every = get("full_attention_interval") or 1
    return max(1, layers // every) * per_layer * (key + value) * 2


def needs(size: int, shape: dict, window: int) -> int:
    each = kv_per_token(shape)
    room = each * window if each else int(size * 0.12 * window / NEED_WINDOW)       # no numbers: a usual share of the model's size
    return size + room + OVERHEAD


def fit(size: int, shape: dict, hw: dict) -> dict:
    """{"word", "text", "window": what to run it with, "need": bytes}. `shape`: numbers from its header (model_files.header)."""
    own = shape.get("context_length")
    own = own if type(own) is int and own > 0 else None
    if own and own < NEED_WINDOW:
        return _said("small_window", own, 0)
    if not size:
        return _said("unknown", min(own or NEED_WINDOW, NEED_WINDOW), 0)
    free = free_bytes(hw)
    card = max(0, free - DESKTOP) if free >= ROOM else 0
    memory = max(0, int(hw.get("ram") or 0) - SYSTEM_RAM)
    for window in (min(own or GOOD_WINDOW, GOOD_WINDOW), NEED_WINDOW):
        need = needs(size, shape, window)
        if need <= card:
            return _said("card", window, need)
    need = needs(size, shape, NEED_WINDOW)
    word = "too_big" if need > card + memory else "partly" if card else "memory"
    return _said(word, NEED_WINDOW, need)


def _said(word: str, window: int, need: int) -> dict:
    return {"word": word, "text": WORDS[word], "window": window, "need": need}


def biggest_on_card(hw: dict) -> int:
    """About how big a model's file can be and still fit on the card with the window she needs (0: no card or no room)."""
    if not hw.get("vram") or free_bytes(hw) < ROOM:
        return 0
    return max(0, int((free_bytes(hw) - DESKTOP - OVERHEAD) / 1.12))
