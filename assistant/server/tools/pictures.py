"""show_image: a photo or picture from the web, in the chat (scripts/web_picture.py has the rules). They see it under her answer, and she sees it too."""
import asyncio
import importlib.util
import io

import httpx
from PIL import Image

from .. import images, net_log
from ..config import ROOT
from . import Tool, ToolError, register, web

_spec = importlib.util.spec_from_file_location("server_web_picture", ROOT / "scripts" / "web_picture.py")
rules = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rules)

_shots: dict[str, bytes] = {}                       # first line of the result -> its picture, until the chat has taken it


def _search(query: str) -> list:
    params = {"q": query, "format": "json", "categories": "images", "language": "en", "safesearch": web.S.get("picture_safesearch", 1)}
    ok = False
    try:
        with httpx.Client(timeout=20, trust_env=False) as c:
            r = c.get(f"{web.S['searxng_url']}/search", params=params)
            r.raise_for_status()
            found = r.json().get("results") or []
        ok = True
        return found
    except (httpx.HTTPError, ValueError, AttributeError) as e:
        raise ToolError(f"search service unavailable ({type(e).__name__})")
    finally:
        net_log.search(web.S["searxng_url"], "cerys.show_image", len(query.encode()), ok)


def _fetch(url: str) -> bytes:
    """Through fetch_url's guard: public addresses only, also after a redirect."""
    async def go() -> bytes:
        return (await asyncio.wait_for(web._guarded_get(url, max_bytes=rules.MAX_BYTES + 1, purpose="cerys.show_image"), rules.TIMEOUT_S))[2]
    return asyncio.run(go())


def _clean(raw: bytes) -> tuple[bytes, int, int]:
    jpeg = images.clean_tool_image(raw, rules.MAX_SIDE, rules.QUALITY)
    with Image.open(io.BytesIO(jpeg)) as im:
        return jpeg, *im.size


def show_image(query: str, number: int = 1) -> str:       # not async: it runs in a thread of its own (tools.run)
    if web.S.get("privacy_filter", True) and (problem := web._privacy_check(str(query or ""))):
        raise ToolError(f"privacy filter: {problem}")
    try:
        found = rules.find(query, number, _search, _fetch, _clean)
    except rules.NoPicture as e:
        raise ToolError(str(e))
    text = rules.words(found)
    while len(_shots) >= 8:
        _shots.pop(next(iter(_shots)))
    _shots[text.partition("\n")[0]] = found["jpeg"]
    return text


def forget() -> None:
    rules.forget()
    _shots.clear()


register(Tool(
    name="show_image",
    description="Show them a photo or picture from the web, right in the chat: \"show me a photo of a cardinal\", \"what does a sextant look like\". It searches, loads the picture and shows it, in one step: "
                "no web_search first, and never a link or a file in its place. One picture per call.",
    parameters={"type": "object", "properties": {
        "query": {"type": "string", "description": "What the picture should show, like \"northern cardinal bird\"."},
        "number": {"type": "integer", "description": "Which result, 1 (default) is the first. For another one, the number the last result named."},
    }, "required": ["query"]},
    handler=show_image,
    status="Finding a picture",
    summarize=lambda a, r: f"Showed a picture: {a.get('query', '')}"[:120],
    image_results=lambda a, r: [p] if (p := _shots.pop(r.partition("\n")[0], None)) else [],
))
