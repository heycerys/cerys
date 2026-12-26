"""A picture from the web for the owner ("show me a photo of a cardinal"): which of a picture search's results to try and when one is good. The
same for the brain (server/tools/pictures.py, the phone) and the desk (desk/tools.py, both Repls). Standard library only; each side brings its own
search, its guarded download and its cleaning.

The picture is fetched by this computer, never by the phone or the window, and only a cleaned copy is shown. One site after the other until one
gives a real picture: many refuse, or answer with a page. A search's list stays in memory for a quarter of an hour, so "another one" is really
another one (the search mixes its order every time) and costs no second search. Nothing is written down here.
"""
from __future__ import annotations

import time
from typing import Callable
from urllib.parse import urlsplit

MAX_BYTES = 12_000_000
MAX_SIDE, QUALITY = 1280, 85
MIN_SIDE = 200                        # smaller is an icon or a placeholder
TRIES = 6                             # sites asked for one picture
TIMEOUT_S = 8
KEEP_LISTS, KEEP_S = 4, 900
NONE = "no picture of that could be loaded. Tell them so in a few words; don't put a link or a file in its place"
_NEVER = ("lookaside.instagram.com", "lookaside.fbsbx.com", "encrypted-tbn0.gstatic.com")            # these answer with a page, or a tiny copy
_LAST = ("pinimg.com", "alamy.com", "shutterstock.com", "gettyimages.com", "istockphoto.com", "dreamstime.com", "depositphotos.com", "123rf.com", "ftcdn.net")   # copies, and watermarks
_lists: dict[str, tuple[float, list[dict]]] = {}


class NoPicture(ValueError):
    """Safe to show."""


def _host(url: str) -> str:
    try:
        parts = urlsplit(url)
        return (parts.hostname or "").removeprefix("www.") if parts.scheme in ("http", "https") else ""
    except ValueError:
        return ""


def _is(host: str, sites: tuple[str, ...]) -> bool:
    return any(host == s or host.endswith("." + s) for s in sites)


def candidates(results: list) -> list[dict]:
    """The search's pictures worth trying, in its order, the poor sources last: {"image", "page", "host", "title"}."""
    good, poor, seen = [], [], set()
    for r in results or []:
        if not isinstance(r, dict):
            continue
        image = str(r.get("img_src") or "").strip()
        image = "https:" + image if image.startswith("//") else image
        host, page = _host(image), str(r.get("url") or "").strip()
        if not host or image in seen or _is(host, _NEVER) or urlsplit(image).path.lower().endswith((".svg", ".gif")):
            continue
        seen.add(image)
        title = " ".join("".join(c if c.isprintable() else " " for c in str(r.get("title") or "")).replace('"', "'").split())
        item = {"image": image, "page": page if _host(page) and not any(c.isspace() for c in page) else "", "title": title[:80].strip() or "A picture"}
        item["host"] = _host(item["page"]) or host
        (poor if _is(host, _LAST) else good).append(item)
    return good + poor


def is_picture(raw: bytes) -> bool:
    """A JPEG, PNG or WebP by its first bytes, whatever the site calls it. Nothing else gets as far as being decoded."""
    return raw[:3] == b"\xff\xd8\xff" or raw[:8] == b"\x89PNG\r\n\x1a\n" or (raw[:4] == b"RIFF" and raw[8:12] == b"WEBP")


def find(query: str, number: int, search: Callable[[str], list], fetch: Callable[[str], bytes], clean: Callable[[bytes], tuple[bytes, int, int]]) -> dict:
    """The picture `number` of a search (or the next one that loads): {"jpeg", "width", "height", "title", "host", "page", "number"}, or NoPicture.
    `search` gives the raw results, `fetch` a picture's bytes, `clean` a metadata-free JPEG with its size; the last two may raise anything."""
    key, now = " ".join(query.lower().split()), time.monotonic()
    if not key:
        raise NoPicture("say what the picture should show")
    for old in [k for k, (at, _) in list(_lists.items()) if now - at > KEEP_S]:
        del _lists[old]
    found = _lists[key][1] if key in _lists else candidates(search(query))
    _lists.pop(key, None)
    if not found:
        raise NoPicture(NONE)
    _lists[key] = (now, found)
    while len(_lists) > KEEP_LISTS:
        del _lists[next(iter(_lists))]
    first = max(1, int(number or 1))
    for n, c in enumerate(found[first - 1:first - 1 + TRIES], first):
        try:
            raw = fetch(c["image"])
            if len(raw) > MAX_BYTES or not is_picture(raw):
                continue
            jpeg, width, height = clean(raw)
        except Exception:  # noqa: BLE001 - this site doesn't give it: the next one
            continue
        if min(width, height) >= MIN_SIDE:
            return {**c, "jpeg": jpeg, "width": width, "height": height, "number": n}
    raise NoPicture(NONE)


def forget() -> None:
    _lists.clear()


def words(p: dict) -> str:
    """What she gets with the picture. `caption` reads the first line, and the page has a line of its own (server/llm.py sources)."""
    return (f'Showing "{p["title"]}" from {p["host"]} ({p["width"]}x{p["height"]}).\n' + (f"Page:\n{p['page']}\n" if p["page"] else "")
            + f"They see this picture in the chat already, and you see it here. If it isn't what they asked for, or they want another one: the same query with number={p['number'] + 1}.")


def caption(result: str) -> str:
    """What stands under it: its title and where it is from."""
    head, _, rest = str(result or "").partition('Showing "')[2].partition('" from ')
    return f"{head}, {rest.split(' ', 1)[0]}"[:120] if head and rest else "A picture from the web"
