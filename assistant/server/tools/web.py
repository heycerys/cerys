"""web_search (SearXNG) and fetch_url (SSRF-guarded, size-capped, readable text)."""
import asyncio
import ipaddress
import socket
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

from .. import net_log, permissions
from ..config import settings
from . import Tool, ToolError, register

S = settings["search"]
F = settings["fetch"]
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"


def _privacy_check(query: str) -> str | None:
    try:
        import importlib.util
        from ..config import ROOT
        spec = importlib.util.spec_from_file_location("server_privacy_query", ROOT / "scripts" / "privacy_query.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.error(query)
    except Exception:
        return None


async def raw_search(query: str, category: str) -> dict:
    """What SearXNG answers. Also for the Repl on another computer of theirs, which has no search of its own (POST /api/search)."""
    if S.get("privacy_filter", True) and (problem := _privacy_check(query)):
        raise ToolError(f"privacy filter: {problem}")
    params = {"q": query, "format": "json", "categories": category, "language": "en"}
    if category == "images":
        params["safesearch"] = S.get("picture_safesearch", 1)
    ok = False
    try:
        # trust_env=False: a proxy set in the environment must not see search terms or fetch_url traffic.
        async with httpx.AsyncClient(timeout=20, trust_env=False) as c:
            r = await c.get(f"{S['searxng_url']}/search", params=params)
            r.raise_for_status()
            found = r.json()
        ok = True
        return found
    except httpx.HTTPError as e:
        raise ToolError(f"search service unavailable ({type(e).__name__})")
    finally:
        net_log.search(S["searxng_url"], "cerys.web_search", len(query.encode()), ok)


async def web_search(query: str, category: str = "general") -> str:
    query = query.strip()
    if not query:
        raise ToolError("empty query")
    if S.get("privacy_filter", True) and (problem := _privacy_check(query)):
        raise ToolError(f"privacy filter: {problem}")
    data = await raw_search(query, category)
    lines = []
    for a in data.get("answers", [])[:2]:
        lines.append(f"Direct answer: {a if isinstance(a, str) else a.get('answer', '')}")
    # Some news results come with an address that has no site in it ("http:///url?..."): last, and without it.
    results = sorted(data.get("results", []), key=lambda r: not _has_site(r.get("url")))[: S["max_results"]]
    for i, res in enumerate(results, 1):
        date = f" ({res['publishedDate'][:10]})" if res.get("publishedDate") else ""
        snippet = " ".join((res.get("content") or "").split())[:400]
        lines.append(f"{i}. {res.get('title', '').strip()}{date}\n   {res['url'] if _has_site(res.get('url')) else '(no address)'}\n   {snippet}")
    if not lines:
        return "No results found."
    return "\n".join(lines)


def _has_site(url) -> bool:
    try:
        return bool(urlsplit(url or "").hostname)
    except ValueError:
        return False


def _resolve_public(host: str, port: int) -> list[str]:
    """Resolve a host and return its global addresses, or refuse if any answer is private.

    `fetch_url` connects to the returned address itself (below), so a name that changes its
    answer between this check and the connection cannot reach a private service (DNS rebinding).
    """
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        raise ToolError(f"could not resolve host {host}")
    ips: list[str] = []
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0].split("%")[0])
        except ValueError:
            raise ToolError(f"could not resolve host {host}")
        if not ip.is_global:
            raise ToolError("that address is on a private network and cannot be fetched")
        try:
            if not permissions._load_rule("netguard").is_public_ip(str(ip)):
                raise ToolError("that address is on a private network and cannot be fetched")
        except ToolError:
            raise
        except Exception:
            raise ToolError("that address is on a private network and cannot be fetched")
        if str(ip) not in ips:
            ips.append(str(ip))
    if not ips:
        raise ToolError(f"could not resolve host {host}")
    return ips


def _host_is_public(host: str, port: int) -> None:
    """Reject anything that resolves to loopback, LAN, tailnet (100.64/10), link-local, etc."""
    _resolve_public(host, port)


def _parse_target(url: str):
    try:
        parts = urlsplit(url)
    except ValueError:
        raise ToolError("invalid URL")
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ToolError("only http and https URLs are allowed")
    if parts.username is not None or parts.password is not None:
        raise ToolError("URLs with a username or password are not allowed")
    try:
        port = parts.port if parts.port is not None else (443 if parts.scheme == "https" else 80)
    except ValueError:
        raise ToolError("invalid port in URL")
    return parts, port


def _ip_url(parts, port: int, ip: str) -> str:
    """The URL to connect to: the checked address, not the name (which could re-resolve)."""
    host = f"[{ip}]" if ":" in ip else ip
    default = 443 if parts.scheme == "https" else 80
    netloc = host if port == default else f"{host}:{port}"
    return urlunsplit((parts.scheme, netloc, parts.path or "/", parts.query, ""))


def _ascii_host(host: str) -> str:
    try:
        return host.encode("idna").decode("ascii")
    except UnicodeError:
        raise ToolError("invalid host name")


def _host_header(parts, port: int) -> str:
    """The original Host header while connecting to the pinned IP."""
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    else:
        host = _ascii_host(host)
    default = 443 if parts.scheme == "https" else 80
    return host if port == default else f"{host}:{port}"


def _sni_hostname(host: str) -> str | None:
    """TLS SNI is the original name; literal IPs must not be sent as SNI (RFC 6066)."""
    try:
        ipaddress.ip_address(host)
        return None
    except ValueError:
        return _ascii_host(host)


async def _guarded_get(url: str, max_bytes: int = 0, purpose: str = "cerys.web_fetch") -> tuple[str, str, bytes]:
    """Every site it connects to is a row in the network log, also after a redirect. A refused address isn't one."""
    max_bytes = max_bytes or F["max_bytes"]
    async with httpx.AsyncClient(timeout=F["timeout_s"], follow_redirects=False,
                                 headers={"User-Agent": UA, "Accept-Language": "en"},
                                 trust_env=False) as c:
        for _ in range(5):
            parts, port = _parse_target(url)
            if rule := permissions.freedom.blocks_site(parts.hostname):      # their own list, at every step of a redirect
                raise ToolError(permissions.freedom.refused(rule))
            ips = await asyncio.to_thread(_resolve_public, parts.hostname, port)
            target = _ip_url(parts, port, ips[0])
            headers = {"Host": _host_header(parts, port)}
            sni = _sni_hostname(parts.hostname) if parts.scheme == "https" else None
            extensions = {"sni_hostname": sni} if sni else None
            asked, ok = url, False
            try:
                async with c.stream("GET", target, headers=headers, extensions=extensions) as r:
                    if r.is_redirect and "location" in r.headers:
                        ok = True
                        url = urljoin(url, r.headers["location"])
                        continue
                    if r.status_code >= 400:
                        raise ToolError(f"page returned HTTP {r.status_code}")
                    ctype = r.headers.get("content-type", "").split(";")[0].strip().lower()
                    body = bytearray()
                    async for chunk in r.aiter_bytes():
                        body += chunk
                        if len(body) > max_bytes:
                            break  # keep what we have; it's truncated anyway
                    ok = True
                    return url, ctype, bytes(body[:max_bytes])
            finally:
                net_log.request(asked, purpose, len(asked.encode()), ok)
    raise ToolError("too many redirects")


def _extract_text(html: bytes, url: str) -> str:
    import trafilatura
    text = trafilatura.extract(html, url=url, include_comments=False, include_tables=True,
                               favor_recall=True)
    if not text:
        import re
        s = html.decode("utf-8", "replace")
        s = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", s)
        text = re.sub(r"<[^>]+>", " ", s)
    return " ".join(text.split()) if len(text) < 200 else text


async def fetch_url(url: str) -> str:
    try:
        final_url, ctype, body = await _guarded_get(url.strip())
    except httpx.HTTPError as e:
        raise ToolError(f"could not fetch the page ({type(e).__name__})")
    if ctype in ("text/html", "application/xhtml+xml", ""):
        text = await asyncio.to_thread(_extract_text, body, final_url)
    elif ctype.startswith("text/") or ctype in ("application/json", "application/xml") or ctype.endswith(("+json", "+xml")):      # geo+json: weather.gov
        text = body.decode("utf-8", "replace")
    else:
        raise ToolError(f"unsupported content type {ctype}")
    max_chars = F["max_chars"]
    note = f"\n[truncated to {max_chars} characters]" if len(text) > max_chars else ""
    return f"URL: {final_url}\n\n{text[:max_chars]}{note}"


register(Tool(
    name="web_search",
    description="Search the web. Use for news, current events, prices, weather, or anything you are unsure about. Returns titles, URLs and snippets.",
    parameters={"type": "object", "properties": {
        "query": {"type": "string", "description": "Search query"},
        "category": {"type": "string", "enum": ["general", "news"],
                     "description": "Use 'news' for recent news and current events"},
    }, "required": ["query"]},
    handler=web_search,
    status="Searching the web",
    summarize=lambda a, r: f"Searched: {a.get('query', '')}",
))

register(Tool(
    name="fetch_url",
    description="Fetch a web page and return its readable text (truncated). Use after web_search when snippets are not enough.",
    parameters={"type": "object", "properties": {
        "url": {"type": "string", "description": "Full http(s) URL"},
    }, "required": ["url"]},
    handler=fetch_url,
    status="Reading a web page",
    summarize=lambda a, r: f"Read {urlsplit(a.get('url', '')).hostname or 'page'}",
))
