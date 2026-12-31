"""Web search and guarded fetch for the desk.

Local-first search: SearXNG on the owner's machine first (configurable URL);
DuckDuckGo is only an explicit opt-in fallback ("fallback": "ddg"), never the
default. Fetch is ported from the brain's guarded implementation:

  * only http/https, no credentials in URLs, no proxy env (trust_env=False)
  * DNS answers must be global/public; every redirect hop is re-checked
  * HTTP connects to the checked IP with the original Host header + TLS SNI
    (no DNS-rebinding window)
  * timeouts, max bytes, max redirects, bounded extraction and owner-only
    cache/spill files under the desk cache
  * prompt extraction is local lexical relevance (no hidden LLM call)
  * PDF text via desk media helper (pdftotext); markdown/text/html modes
  * every network attempt is recorded in net_ledger

This module is imported lazily by tools.web_search/web_fetch (zero startup cost).
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import socket
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

import net_ledger

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/130.0 Safari/537.36")

SEARCH_DEFAULTS = {
    "provider": "auto",              # auto | searxng | ddg
    "searxng_url": "http://127.0.0.1:8888",
    "fallback": "none",              # ddg|duckduckgo|true -> explicit third-party fallback; none/false -> local only
    "timeout_s": 20,
    "max_results": 6,
    "privacy_filter": True,          # deterministic local rejection of secrets/paths/code-like queries
    "max_per_turn": 6,               # per user-turn search budget (0 = unlimited)
    "cache_ttl_s": 7 * 24 * 3600,    # search result cache TTL
    "fresh_ttl_s": 24 * 3600,        # shorter TTL for "latest/news/version/..." queries
    "max_cache_entries": 128,
    "picture_safesearch": 1,         # show_image: 0 off, 1 moderate, 2 strict
}
FETCH_DEFAULTS = {
    "timeout_s": 15,
    "max_bytes": 5_000_000,
    "max_chars": 8000,
    "max_redirects": 5,
    "cache_ttl_s": 3600,
    "max_cache_entries": 64,
    "max_spill_files": 40,
    "max_per_turn": 8,               # per user-turn network fetch budget (0 = unlimited; cache hits free)
}
MAX_SEARCH_CACHE_BYTES = 128 * 1024
MAX_EXTRACT_CHARS = 500_000
MAX_CACHE_CHARS = 200_000
MAX_CACHE_BYTES = 256 * 1024   # cap one cache JSON payload


class WebError(ValueError):
    """A safe-to-show web search/fetch failure."""


def _truthy(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def _num(value, default, lo, hi, *, integer=False):
    try:
        n = int(value) if integer else float(value)
    except (TypeError, ValueError):
        n = default
    if integer:
        n = int(n)
    return max(lo, min(hi, n))


def _cfg_section(name: str, defaults: dict) -> dict:
    out = dict(defaults)
    try:
        import config
        raw = config.load().get(name)
        if isinstance(raw, dict):
            out.update(raw)
    except Exception:
        pass
    return out


def _search_cfg() -> dict:
    cfg = _cfg_section("web_search", SEARCH_DEFAULTS)
    for env, key in (("CERYS_WEB_SEARCH_PROVIDER", "provider"),
                     ("CERYS_WEB_SEARCH_FALLBACK", "fallback"),
                     ("CERYS_SEARXNG_URL", "searxng_url")):
        if v := os.environ.get(env):
            cfg[key] = v
    if v := os.environ.get("CERYS_WEB_SEARCH_TIMEOUT"):
        cfg["timeout_s"] = _num(v, SEARCH_DEFAULTS["timeout_s"], 1, 120)
    if "CERYS_WEB_PRIVACY_FILTER" in os.environ:
        cfg["privacy_filter"] = _truthy(os.environ.get("CERYS_WEB_PRIVACY_FILTER"))
    if v := os.environ.get("CERYS_WEB_SEARCH_MAX_PER_TURN"):
        cfg["max_per_turn"] = _num(v, SEARCH_DEFAULTS["max_per_turn"], 0, 100, integer=True)
    if v := os.environ.get("CERYS_WEB_SEARCH_CACHE_TTL"):
        cfg["cache_ttl_s"] = _num(v, SEARCH_DEFAULTS["cache_ttl_s"], 0, 30 * 24 * 3600)
    return cfg


def _fetch_cfg() -> dict:
    cfg = _cfg_section("web_fetch", FETCH_DEFAULTS)
    if v := os.environ.get("CERYS_WEB_FETCH_CACHE_TTL"):
        cfg["cache_ttl_s"] = _num(v, FETCH_DEFAULTS["cache_ttl_s"], 0, 7 * 24 * 3600)
    if v := os.environ.get("CERYS_WEB_MAX_BYTES"):
        cfg["max_bytes"] = _num(v, FETCH_DEFAULTS["max_bytes"], 100, 50 * 1024 * 1024, integer=True)
    if v := os.environ.get("CERYS_WEB_MAX_CHARS"):
        cfg["max_chars"] = _num(v, FETCH_DEFAULTS["max_chars"], 50, 50_000, integer=True)
    if v := os.environ.get("CERYS_WEB_FETCH_MAX_PER_TURN"):
        cfg["max_per_turn"] = _num(v, FETCH_DEFAULTS["max_per_turn"], 0, 100, integer=True)
    return cfg


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Privacy filter, per-turn budgets, search cache
# ---------------------------------------------------------------------------

_QUERY_PATH_RE = re.compile(
    r"(?i)(?:^|\s)(?:(?:~|\.{1,2})/[^\s]+|/[^\s]+/[^\s]+|[A-Za-z]:\\[^\s]+)")
_QUERY_CODE_RE = re.compile(
    r"[{};]|\b(?:def|class|function|import|from)\s+[A-Za-z_]\w*\s*[\(:=]|"
    r"\bselect\b.+\bfrom\b|\binsert\s+into\b", re.IGNORECASE)
_FRESH_RE = re.compile(
    r"(?i)\b(latest|newest|news|today|tonight|yesterday|current|currently|now|version|"
    r"release|released|update|changelog|price|weather|score|stock)\b")


def _privacy_error(query: str) -> str | None:
    """Deterministic local privacy check for search queries (no network); shared with the brain."""
    q = str(query or "")
    if "\n" in q or "\r" in q:
        return "query has multiple lines; keep it to a short search query (no file contents)"
    if len(q) > 500:
        return "query is too long (max 500 characters); summarize it"
    try:
        import safety
        if safety.redact(q) != q:
            return "query looks like it contains a secret; remove it before searching"
        if problem := safety.Safety.shared_rule("privacy_query").error(q):
            return problem
    except Exception:
        pass
    if _QUERY_PATH_RE.search(q):
        return "query contains a local file path; remove paths before searching"
    if _QUERY_CODE_RE.search(q):
        return "query looks like code; describe what you need instead of pasting code"
    return None


_BUDGET = {"token": None, "search": 0, "fetch": 0}


def reset_turn_budget() -> None:
    """Forget per-turn web budgets/counters (cerys starts each turn with a fresh TURN_ID)."""
    _BUDGET.update(token=None, search=0, fetch=0)


def _turn_token():
    cerys = sys.modules.get("cerys")
    if cerys is None or not getattr(cerys, "TOOL_TURN_ACTIVE", False):
        return None
    return getattr(cerys, "TURN_ID", 0)


def _check_budget(kind: str, limit) -> tuple[bool, int]:
    """Consume one per-turn network action; returns (allowed, limit). Inactive turns are unlimited."""
    try:
        lim = int(limit or 0)
    except (TypeError, ValueError):
        lim = 0
    if lim <= 0:
        return True, lim
    token = _turn_token()
    if token is None:
        return True, lim
    if _BUDGET["token"] != token:
        _BUDGET.update(token=token, search=0, fetch=0)
    if _BUDGET[kind] >= lim:
        return False, lim
    _BUDGET[kind] += 1
    return True, lim


def _search_cache_key(query: str, max_results: int, provider: str, fallback: str) -> str:
    raw = f"{query}\x00{max_results}\x00{provider}\x00{fallback}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _search_ttl(cfg: dict, query: str) -> float:
    ttl = _num(cfg.get("cache_ttl_s"), SEARCH_DEFAULTS["cache_ttl_s"], 0, 30 * 24 * 3600)
    if ttl <= 0:
        return 0
    if _FRESH_RE.search(str(query or "")):
        fresh = _num(cfg.get("fresh_ttl_s"), SEARCH_DEFAULTS["fresh_ttl_s"], 0, 30 * 24 * 3600)
        ttl = min(ttl, fresh)
    return ttl


def _search_cache_get(key: str, query: str, max_results: int, ttl: float):
    if ttl <= 0:
        return None
    try:
        d = _cache_root() / "web" / "search_cache"
        if d.is_symlink():
            return None
        path = d / f"{key}.json"
        if path.is_symlink() or not path.is_file():
            return None
        if time.time() - path.stat().st_mtime > ttl:
            try:
                path.unlink()
            except OSError:
                pass
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        if (not isinstance(data, dict) or data.get("query") != query
                or data.get("max_results") != max_results
                or not isinstance(data.get("result"), str)):
            return None
        return data["result"]
    except Exception:
        return None


def _search_cache_put(key: str, query: str, max_results: int, result: str, cfg: dict) -> None:
    if not result or result == "No results found.":
        return
    ttl = _search_ttl(cfg, query)
    if ttl <= 0:
        return
    try:
        d = _web_dir("search_cache")
        payload = json.dumps({"query": query, "max_results": max_results, "result": result,
                              "cached_at": time.time()}, ensure_ascii=False).encode("utf-8")
        if len(payload) > MAX_SEARCH_CACHE_BYTES:
            return
        fd, tmp_name = tempfile.mkstemp(prefix=".scache-", suffix=".tmp", dir=str(d))
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(payload)
            os.chmod(tmp, 0o600)
            os.replace(tmp, d / f"{key}.json")
        except Exception:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise
        _prune_cache(d, _num(cfg.get("max_cache_entries"),
                             SEARCH_DEFAULTS["max_cache_entries"], 1, 512, integer=True), ttl)
    except Exception:
        pass


def _format_results(results: list, max_results: int) -> str:
    lines = []
    for i, r in enumerate(list(results)[:max_results], 1):
        if not isinstance(r, dict):
            continue
        title = str(r.get("title") or "").strip()
        url = str(r.get("url") or r.get("href") or "").strip()
        snippet = " ".join(str(r.get("content") or r.get("body") or r.get("snippet") or "").split())
        if len(snippet) > 400:
            snippet = snippet[:397] + "..."
        date = str(r.get("publishedDate") or r.get("published_date") or "").strip()[:10]
        if date and date not in title:
            title = f"{title} ({date})" if title else date
        lines.append(f"[{i}] {title}\n    {url}\n    {snippet}")
    return "\n\n".join(lines)


def _searxng_search(query: str, max_results: int, cfg: dict) -> str:
    base = str(cfg.get("searxng_url") or "").rstrip("/")
    if not base.startswith(("http://", "https://")):
        raise WebError("invalid searxng_url")
    endpoint = f"{base}/search"
    params = {"q": query, "format": "json", "categories": "general", "language": "en"}
    timeout = _num(cfg.get("timeout_s"), SEARCH_DEFAULTS["timeout_s"], 1, 120)
    succeeded = False
    try:
        with httpx.Client(timeout=timeout, trust_env=False, follow_redirects=False,
                          headers={"User-Agent": UA}) as client:
            r = client.get(endpoint, params=params)
            r.raise_for_status()
            data = r.json()
        succeeded = True
    except WebError:
        raise
    except Exception as e:
        raise WebError(f"search service unavailable ({type(e).__name__})") from e
    finally:
        net_ledger.record_search(base, "cerys.web_search", bytes_sent=len(query.encode("utf-8")),
                                 outcome="ok" if succeeded else "error")
    return _format_data(data, max_results)


def _brain_elsewhere() -> str:
    """The address of her brain when it runs on another computer of their (this is the laptop), else empty."""
    url = os.environ.get("CERYS_BRAIN_URL", "").strip()
    try:
        host = urlsplit(url).hostname or ""
    except ValueError:
        return ""
    return url if host and host not in ("localhost", "127.0.0.1", "::1") else ""


def _brain_search(query: str, category: str, purpose: str) -> dict:
    """Through the brain's own search, so the words stay with them."""
    import brain_link
    ok = False
    try:
        data = brain_link.BrainClient(client="desk").request("POST", "/api/search", {"query": query, "category": category}, timeout=25)
        ok = True
        return data
    except brain_link.BrainError as e:
        raise WebError(str(e)) from e
    finally:
        net_ledger.record_url(_brain_elsewhere(), purpose, "private", outcome="ok" if ok else "error")


def _format_data(data, max_results: int) -> str:
    if not isinstance(data, dict):
        raise WebError("search service returned an invalid response")
    lines: list[str] = []
    for answer in (data.get("answers") or [])[:2]:
        text = answer if isinstance(answer, str) else str(answer.get("answer") or "")
        if text.strip():
            lines.append(f"Direct answer: {text.strip()}")
    results = data.get("results") or []
    if results:
        formatted = _format_results(results, max_results)
        if formatted:
            lines.append(formatted)
    return "\n\n".join(lines) if lines else "No results found."


def _ddg_search(query: str, max_results: int) -> str:
    try:
        from ddgs import DDGS
    except ImportError:
        from duckduckgo_search import DDGS
    succeeded = False
    try:
        with DDGS() as ddgs:
            results = list(ddgs.text(query, max_results=max_results))
        succeeded = True
        if not results:
            return "No results found."
        return _format_results(results, max_results) or "No results found."
    except Exception as e:
        raise WebError(f"search error: {e}") from e
    finally:
        net_ledger.record_process("ddgs", "cerys.web_search", "private",
                                  outcome="ok" if succeeded else "error")


def web_search(query: str, max_results: int = 5) -> str:
    query = str(query or "").strip()
    if not query:
        return "Search error: empty query"
    max_results = _num(max_results, 5, 1, 20, integer=True)
    cfg = _search_cfg()
    if _truthy(cfg.get("privacy_filter", True)):
        problem = _privacy_error(query)
        if problem:
            return f"Search error: privacy filter: {problem}"
    provider = str(cfg.get("provider") or "auto").strip().lower()
    fallback = str(cfg.get("fallback") or "").strip().lower()
    fallback_ok = fallback in ("1", "true", "yes", "on", "ddg", "duckduckgo")
    if provider in ("ddg", "duckduckgo"):
        order = ["ddg"]
    elif provider == "searxng":
        order = ["searxng", "ddg"] if fallback_ok else ["searxng"]
    elif provider == "auto":
        order = ["searxng", "ddg"] if fallback_ok else ["searxng"]
    else:
        order = ["searxng", "ddg"] if fallback_ok else ["searxng"]
    ttl = _search_ttl(cfg, query)
    key = _search_cache_key(query, max_results, provider, fallback)
    cached = _search_cache_get(key, query, max_results, ttl) if ttl > 0 else None
    if cached is not None:
        return cached
    max_per_turn = _num(cfg.get("max_per_turn"), SEARCH_DEFAULTS["max_per_turn"], 0, 100,
                        integer=True)
    allowed, limit = _check_budget("search", max_per_turn)
    if not allowed:
        return (f"Search error: per-turn search budget reached ({limit} searches); use what you "
                "already have or ask the user before searching more.")
    errors: list[str] = []
    if "searxng" in order and _brain_elsewhere():
        order.insert(order.index("searxng") + 1, "brain")
    for name in order:
        try:
            if name == "searxng":
                result = _searxng_search(query, max_results, cfg)
            elif name == "brain":
                result = _format_data(_brain_search(query, "general", "cerys.web_search"), max_results)
            else:
                result = _ddg_search(query, max_results)
            _search_cache_put(key, query, max_results, result, cfg)
            if name == "ddg" and errors:           # the owner should know that these words went to somebody else
                result = ("[The local search isn't answering, so this search went to DuckDuckGo because your settings allow that fallback. "
                          "Tell the user so. (Searches stay on this computer's own search with fallback=none.)]\n\n" + result)
            return result
        except WebError as e:
            errors.append(f"{name}: {e}")
        except Exception as e:
            errors.append(f"{name}: {type(e).__name__}: {e}")
    return "Search error: " + ("; ".join(errors) if errors else "no provider configured")


# ---------------------------------------------------------------------------
# A picture from the web, to show them (../scripts/web_picture.py; the brain does the same in server/tools/pictures.py)
# ---------------------------------------------------------------------------

def find_picture(rules, query: str, number: int, clean) -> dict:
    """Through the local search and the guarded fetch; where there is no local search, through the brain's (the laptop), else DuckDuckGo if web_search
    may do that too: then the result has "elsewhere". Raises WebError or rules.NoPicture."""
    cfg = _search_cfg()
    if _truthy(cfg.get("privacy_filter", True)) and (problem := _privacy_error(query)):
        raise WebError(f"privacy filter: {problem}")
    allowed, limit = _check_budget("search", _num(cfg.get("max_per_turn"), SEARCH_DEFAULTS["max_per_turn"], 0, 100, integer=True))
    if not allowed:
        raise WebError(f"per-turn search budget reached ({limit} searches)")

    safe, elsewhere = _num(cfg.get("picture_safesearch"), 1, 0, 2, integer=True), []
    fallback_ok = str(cfg.get("fallback") or "").strip().lower() in ("1", "true", "yes", "on", "ddg", "duckduckgo") and str(cfg.get("provider") or "auto").strip().lower() != "searxng"

    def search(q: str) -> list:
        try:
            if str(cfg.get("provider") or "").strip().lower() not in ("ddg", "duckduckgo"):
                return local(q)
        except WebError:
            if _brain_elsewhere():
                try:
                    return _brain_search(q, "images", "cerys.show_image").get("results") or []
                except WebError:
                    pass
            if not fallback_ok:
                raise
        ok = False
        try:
            from ddgs import DDGS
            with DDGS() as ddgs:
                found = list(ddgs.images(q, safesearch=("off", "moderate", "on")[safe], max_results=30))
            ok = True
        except Exception as e:  # noqa: BLE001
            raise WebError(f"search service unavailable ({type(e).__name__})") from e
        finally:
            net_ledger.record_process("ddgs", "cerys.show_image", "private", outcome="ok" if ok else "error")
        elsewhere.append(True)
        return [{"img_src": r.get("image"), "url": r.get("url"), "title": r.get("title")} for r in found if isinstance(r, dict)]

    def local(q: str) -> list:
        base, ok = str(cfg.get("searxng_url") or "").rstrip("/"), False
        if not base.startswith(("http://", "https://")):
            raise WebError("invalid searxng_url")
        try:
            with httpx.Client(timeout=_num(cfg.get("timeout_s"), SEARCH_DEFAULTS["timeout_s"], 1, 120), trust_env=False, follow_redirects=False, headers={"User-Agent": UA}) as client:
                r = client.get(f"{base}/search", params={"q": q, "format": "json", "categories": "images", "language": "en",
                                                         "safesearch": safe})
                r.raise_for_status()
                found = r.json().get("results") or []
            ok = True
            return found
        except Exception as e:  # noqa: BLE001
            raise WebError(f"search service unavailable ({type(e).__name__})") from e
        finally:
            net_ledger.record_search(base, "cerys.show_image", bytes_sent=len(q.encode("utf-8")), outcome="ok" if ok else "error")

    def fetch(url: str) -> bytes:
        return _guarded_get(url, timeout=rules.TIMEOUT_S, max_bytes=rules.MAX_BYTES + 1, max_redirects=5, purpose="cerys.show_image")[2]

    return {**rules.find(query, number, search, fetch, clean), "elsewhere": bool(elsewhere)}


# ---------------------------------------------------------------------------
# Guarded fetch (SSRF / DNS-rebind / redirect / size guards)
# ---------------------------------------------------------------------------

def _resolve_public(host: str, port: int) -> list[str]:
    """Resolve a host and return its global addresses, refusing if any answer is private."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        raise WebError(f"could not resolve host {host}")
    ips: list[str] = []
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0].split("%")[0])
        except ValueError:
            raise WebError(f"could not resolve host {host}")
        import importlib.util
        spec = importlib.util.spec_from_file_location("cerys_netguard", Path(__file__).resolve().parent.parent / "scripts" / "netguard.py")
        netguard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(netguard)
        if not ip.is_global or not netguard.is_public_ip(str(ip)):
            raise WebError("that address is on a private network and cannot be fetched")
        if str(ip) not in ips:
            ips.append(str(ip))
    if not ips:
        raise WebError(f"could not resolve host {host}")
    return ips


def _host_is_public(host: str, port: int) -> None:
    _resolve_public(host, port)


def _parse_target(url: str):
    try:
        parts = urlsplit(url)
    except ValueError:
        raise WebError("invalid URL")
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise WebError("only http and https URLs are allowed")
    if parts.username is not None or parts.password is not None:
        raise WebError("URLs with a username or password are not allowed")
    try:
        port = parts.port if parts.port is not None else (443 if parts.scheme == "https" else 80)
    except ValueError:
        raise WebError("invalid port in URL")
    return parts, port


def _ip_url(parts, port: int, ip: str) -> str:
    host = f"[{ip}]" if ":" in ip else ip
    default = 443 if parts.scheme == "https" else 80
    netloc = host if port == default else f"{host}:{port}"
    return urlunsplit((parts.scheme, netloc, parts.path or "/", parts.query, ""))


def _ascii_host(host: str) -> str:
    try:
        return host.encode("idna").decode("ascii")
    except UnicodeError:
        raise WebError("invalid host name")


def _host_header(parts, port: int) -> str:
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    else:
        host = _ascii_host(host)
    default = 443 if parts.scheme == "https" else 80
    return host if port == default else f"{host}:{port}"


def _sni_hostname(host: str) -> str | None:
    try:
        ipaddress.ip_address(host)
        return None
    except ValueError:
        return _ascii_host(host)


def _on_his_list(host: str) -> str:
    """What she is told when the owner's own list blocks this site, else empty."""
    from safety import Safety
    rule = Safety.shared_rule("freedom")
    row = rule.blocks_site(host)
    return rule.refused(row) if row else ""


def _guarded_get(url: str, *, timeout: float, max_bytes: int, max_redirects: int, purpose: str = "cerys.web_fetch"):
    """Return (final_url, ctype, body_bytes, truncated). Every site it connects to is a row in the network log, also after a
    redirect. A refused address isn't one."""
    current = url
    with httpx.Client(timeout=timeout, follow_redirects=False,
                      headers={"User-Agent": UA, "Accept-Language": "en"},
                      trust_env=False) as client:
        for _ in range(max(0, max_redirects) + 1):
            parts, port = _parse_target(current)
            if refused := _on_his_list(parts.hostname):              # at every step of a redirect
                raise WebError(refused)
            ips = _resolve_public(parts.hostname, port)
            target = _ip_url(parts, port, ips[0])
            headers = {"Host": _host_header(parts, port)}
            sni = _sni_hostname(parts.hostname) if parts.scheme == "https" else None
            extensions = {"sni_hostname": sni} if sni else None
            kwargs = {"headers": headers}
            if extensions:
                kwargs["extensions"] = extensions
            asked, ok = current, False
            try:
                with client.stream("GET", target, **kwargs) as r:
                    if r.is_redirect and "location" in r.headers:
                        ok = True
                        current = urljoin(current, r.headers["location"])
                        continue
                    if r.status_code >= 400:
                        raise WebError(f"page returned HTTP {r.status_code}")
                    ctype = r.headers.get("content-type", "").split(";")[0].strip().lower()
                    body = bytearray()
                    truncated = False
                    for chunk in r.iter_bytes():
                        body += chunk
                        if len(body) > max_bytes:
                            truncated = True
                            break
                    ok = True
                    return current, ctype, bytes(body[:max_bytes]), truncated
            finally:
                net_ledger.record_url(asked, purpose, "private", bytes_sent=len(asked.encode("utf-8")), outcome="ok" if ok else "error")
    raise WebError("too many redirects")


# ---------------------------------------------------------------------------
# HTML extraction (text / markdown / html)
# ---------------------------------------------------------------------------

_BLOCK_TAGS = {
    "p", "div", "section", "article", "main", "aside", "blockquote", "pre",
    "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "table", "tr",
    "thead", "tbody", "tfoot", "dl", "dt", "dd", "figure", "figcaption", "hr",
}


def _clean_tree(raw_html: str):
    try:
        from lxml import html as lxml_html
        tree = lxml_html.fromstring(raw_html)
    except Exception:
        return None
    for el in tree.xpath("//script|//style|//noscript|//nav|//footer|//header|//form|//svg|//iframe"):
        parent = el.getparent()
        if parent is not None:
            parent.remove(el)
    return tree


def _no_lxml_text(raw_html: str) -> str:
    text = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", raw_html)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def _html_to_text(raw_html: str) -> str:
    tree = _clean_tree(raw_html)
    if tree is None:
        return _no_lxml_text(raw_html)
    parts: list[str] = []

    def walk(el) -> None:
        tag = el.tag.lower() if isinstance(el.tag, str) else ""
        if tag == "br":
            parts.append("\n")
            return
        block = tag in _BLOCK_TAGS
        if block and parts and parts[-1] not in ("", "\n"):
            parts.append("\n")
        if el.text:
            parts.append(el.text)
        for child in el:
            walk(child)
            if child.tail:
                parts.append(child.tail)
        if block:
            parts.append("\n")

    walk(tree)
    raw = "".join(parts)
    out: list[str] = []
    blank = 0
    for line in raw.splitlines():
        cleaned = re.sub(r"[ \t\r\f\v]+", " ", line).strip()
        if not cleaned:
            blank += 1
            if blank > 1:
                continue
        else:
            blank = 0
        out.append(cleaned)
    return "\n".join(out).strip()


def _md_inline(el, base_url: str) -> str:
    tag = el.tag.lower() if isinstance(el.tag, str) else ""
    bits: list[str] = []
    if el.text:
        bits.append(el.text)
    for child in el:
        ctag = child.tag.lower() if isinstance(child.tag, str) else ""
        if ctag == "br":
            bits.append("\n")
        elif ctag == "a":
            href = child.get("href") or ""
            label = _md_inline(child, base_url)
            href_abs = urljoin(base_url, href) if href else ""
            bits.append(f"[{label}]({href_abs})" if href_abs else label)
        elif ctag in ("strong", "b"):
            bits.append(f"**{_md_inline(child, base_url)}**")
        elif ctag in ("em", "i"):
            bits.append(f"*{_md_inline(child, base_url)}*")
        elif ctag == "code":
            bits.append(f"`{child.text_content()}`")
        elif ctag == "img":
            alt = child.get("alt") or ""
            src = child.get("src") or ""
            bits.append(f"![{alt}]({urljoin(base_url, src) if src else ''})")
        else:
            bits.append(_md_inline(child, base_url))
        if child.tail:
            bits.append(child.tail)
    return "".join(bits)


def _html_to_markdown(raw_html: str, base_url: str) -> str:
    tree = _clean_tree(raw_html)
    if tree is None:
        return _no_lxml_text(raw_html)
    body = tree.find("body")
    if body is None:
        body = tree

    def render(el) -> str:
        tag = el.tag.lower() if isinstance(el.tag, str) else ""
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            text = " ".join(_md_inline(el, base_url).split())
            return ("#" * int(tag[1])) + " " + text + "\n\n"
        if tag == "p":
            text = _md_inline(el, base_url).strip()
            return text + "\n\n" if text else ""
        if tag == "br":
            return "\n"
        if tag in ("ul", "ol"):
            lines = []
            items = [c for c in el if isinstance(c.tag, str) and c.tag.lower() == "li"]
            for i, li in enumerate(items, 1):
                text = " ".join(_md_inline(li, base_url).split())
                prefix = "- " if tag == "ul" else f"{i}. "
                lines.append(prefix + text)
            return "\n".join(lines) + "\n\n"
        if tag == "li":
            return "- " + " ".join(_md_inline(el, base_url).split()) + "\n"
        if tag == "a":
            return _md_inline(el, base_url)
        if tag in ("strong", "b"):
            return f"**{_md_inline(el, base_url)}**"
        if tag in ("em", "i"):
            return f"*{_md_inline(el, base_url)}*"
        if tag == "code":
            return f"`{el.text_content()}`"
        if tag == "pre":
            return "```\n" + el.text_content().strip() + "\n```\n\n"
        if tag == "blockquote":
            text = " ".join(_md_inline(el, base_url).split())
            return "> " + text.replace("\n", "\n> ") + "\n\n"
        if tag == "hr":
            return "---\n\n"
        if tag == "img":
            alt = el.get("alt") or ""
            src = el.get("src") or ""
            return f"![{alt}]({urljoin(base_url, src) if src else ''})"
        return "".join(render(child) for child in el)

    md = render(body)
    md = re.sub(r"\n{3,}", "\n\n", md)
    return md.strip()


def _extract_content(final_url: str, ctype: str, body: bytes, mode: str) -> str:
    if ctype == "application/pdf" or body.startswith(b"%PDF-"):
        import media
        try:
            text = media.pdf_text_from_bytes(body, display=final_url)
        except media.MediaError as e:
            raise WebError(str(e)) from e
        return text[:MAX_EXTRACT_CHARS]
    looks_html = ctype in ("text/html", "application/xhtml+xml", "") and (
        ctype != "" or body.lstrip()[:1] == b"<")
    if looks_html:
        raw_html = body.decode("utf-8", "replace")
        if mode == "html":
            return raw_html[:MAX_EXTRACT_CHARS]
        if mode == "markdown":
            return _html_to_markdown(raw_html, final_url)[:MAX_EXTRACT_CHARS]
        return _html_to_text(raw_html)[:MAX_EXTRACT_CHARS]
    if ctype.startswith("text/") or ctype == "" or ctype in (
            "application/json", "application/xml", "application/javascript",
            "application/x-yaml", "application/yaml") or ctype.endswith(("+json", "+xml")):
        return body.decode("utf-8", "replace")[:MAX_EXTRACT_CHARS]
    raise WebError(f"unsupported content type {ctype or 'unknown'}")


# ---------------------------------------------------------------------------
# Prompt extraction (local lexical relevance; no LLM call)
# ---------------------------------------------------------------------------

_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "what", "when",
    "where", "which", "who", "why", "how", "are", "was", "were", "into",
    "about", "than", "then", "have", "has", "had", "not", "but", "you",
    "your", "its", "our", "can", "could", "should", "would", "will", "does",
    "did", "please", "tell", "give", "find", "only", "also", "any", "all",
}


def _focus_text(text: str, prompt: str, max_chars: int) -> str:
    terms = []
    seen = set()
    for word in re.findall(r"[a-zA-Z0-9_][a-zA-Z0-9_-]{2,}", str(prompt or "").lower()):
        if word in _STOPWORDS or word in seen:
            continue
        seen.add(word)
        terms.append(word)
        if len(terms) >= 24:
            break
    if not terms:
        return text[:max_chars]
    blocks = [b.strip() for b in re.split(r"\n\s*\n+", text) if b.strip()]
    if len(blocks) <= 1:
        # single block: split into rough sentence groups of ~600 chars
        chunks = re.split(r"(?<=[.!?])\s+", text)
        blocks = []
        buf = ""
        for chunk in chunks:
            if buf and len(buf) + len(chunk) > 700:
                blocks.append(buf.strip())
                buf = chunk
            else:
                buf = (buf + " " + chunk).strip()
        if buf.strip():
            blocks.append(buf.strip())
    scored = []
    for idx, block in enumerate(blocks):
        low = block.lower()
        score = sum(low.count(term) for term in terms)
        if score > 0:
            scored.append((score, idx, block))
    if not scored:
        return text[:max_chars]
    selected: list[tuple[int, str]] = []
    used = 0
    for score, idx, block in sorted(scored, key=lambda item: (-item[0], item[1])):
        if used + len(block) > max_chars and selected:
            continue
        selected.append((idx, block))
        used += len(block) + 2
        if used >= max_chars:
            break
    selected.sort(key=lambda item: item[0])
    out = "\n\n".join(block for _, block in selected)
    if len(out) > max_chars:
        out = out[:max_chars]
    return out


# ---------------------------------------------------------------------------
# Owner-only cache + spill
# ---------------------------------------------------------------------------

def _cache_root() -> Path:
    override = os.environ.get("CERYS_CACHE_DIR")
    return Path(override).expanduser() if override else Path.home() / ".cache" / "cerys"


def _web_dir(sub: str) -> Path:
    base = _cache_root() / "web"
    if base.is_symlink():
        raise WebError("web cache directory is a symlink")
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(base, 0o700)
    except OSError:
        pass
    d = base / sub
    if d.is_symlink():
        raise WebError("web cache directory is a symlink")
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    return d


def _cache_key(url: str, mode: str) -> str:
    return hashlib.sha256(f"{url}\x00{mode}".encode("utf-8")).hexdigest()[:32]


def _cache_get(url: str, mode: str, ttl: float):
    if ttl <= 0:
        return None
    try:
        d = _cache_root() / "web" / "cache"
        if d.is_symlink():
            return None
        path = d / f"{_cache_key(url, mode)}.json"
        if path.is_symlink() or not path.is_file():
            return None
        if time.time() - path.stat().st_mtime > ttl:
            try:
                path.unlink()
            except OSError:
                pass
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("url") != url or data.get("mode") != mode:
            return None
        if not isinstance(data.get("text"), str) or not isinstance(data.get("final_url"), str):
            return None
        return data
    except Exception:
        return None


def _prune_cache(d: Path, max_entries: int, ttl: float) -> None:
    try:
        files = [p for p in d.iterdir() if p.is_file() and not p.is_symlink()]
    except OSError:
        return
    now = time.time()
    keep = []
    for p in files:
        try:
            st = p.stat()
        except OSError:
            continue
        if ttl > 0 and now - st.st_mtime > ttl:
            try:
                p.unlink()
            except OSError:
                pass
        else:
            keep.append((st.st_mtime, p))
    keep.sort(key=lambda item: item[0], reverse=True)
    for _, old in keep[max(0, max_entries):]:
        try:
            old.unlink()
        except OSError:
            pass


def _cache_put(url: str, mode: str, final_url: str, ctype: str,
               text: str, truncated: bool, cfg: dict) -> None:
    ttl = _num(cfg.get("cache_ttl_s"), FETCH_DEFAULTS["cache_ttl_s"], 0, 7 * 24 * 3600)
    if ttl <= 0 or len(text) > MAX_CACHE_CHARS:
        return
    try:
        d = _web_dir("cache")
        payload = json.dumps({
            "url": url, "mode": mode, "final_url": final_url,
            "content_type": ctype, "text": text, "truncated": bool(truncated),
            "fetched_at": time.time(),
        }, ensure_ascii=False).encode("utf-8")
        if len(payload) > MAX_CACHE_BYTES:
            return
        fd, tmp_name = tempfile.mkstemp(prefix=".cache-", suffix=".tmp", dir=str(d))
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(payload)
            os.chmod(tmp, 0o600)
            os.replace(tmp, d / f"{_cache_key(url, mode)}.json")
        except Exception:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise
        _prune_cache(d, _num(cfg.get("max_cache_entries"), FETCH_DEFAULTS["max_cache_entries"],
                             1, 512, integer=True), ttl)
    except Exception:
        pass


def _spill_text(text: str, cfg: dict) -> Path:
    d = _web_dir("spills")
    name = hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:20] + ".txt"
    path = d / name
    try:
        fd, tmp_name = tempfile.mkstemp(prefix=".spill-", suffix=".tmp", dir=str(d))
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(text.encode("utf-8", "replace"))
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)
        except Exception:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise
        try:
            files = sorted((p for p in d.iterdir() if p.is_file() and not p.is_symlink()),
                           key=lambda p: p.stat().st_mtime, reverse=True)
            limit = _num(cfg.get("max_spill_files"), FETCH_DEFAULTS["max_spill_files"],
                         1, 500, integer=True)
            for old in files[limit:]:
                try:
                    old.unlink()
                except OSError:
                    pass
        except OSError:
            pass
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    except Exception as e:
        raise WebError(f"could not spill fetched content ({type(e).__name__})") from e
    return path


# ---------------------------------------------------------------------------
# Public fetch
# ---------------------------------------------------------------------------

def web_fetch(url: str, mode: str = "text", prompt: str = "", max_chars: int = 0) -> str:
    url = str(url or "").strip()
    if not url:
        return "Fetch error: empty URL"
    mode = str(mode or "text").strip().lower()
    if mode not in ("text", "markdown", "html"):
        return "Fetch error: mode must be 'text', 'markdown' or 'html'"
    cfg = _fetch_cfg()
    chars = max_chars if max_chars not in (None, "", 0) else cfg.get("max_chars")
    chars = _num(chars, FETCH_DEFAULTS["max_chars"], 50, 50_000, integer=True)
    timeout = _num(cfg.get("timeout_s"), FETCH_DEFAULTS["timeout_s"], 1, 120)
    max_bytes = _num(cfg.get("max_bytes"), FETCH_DEFAULTS["max_bytes"], 100, 50 * 1024 * 1024,
                     integer=True)
    max_redirects = _num(cfg.get("max_redirects"), FETCH_DEFAULTS["max_redirects"], 0, 10,
                         integer=True)
    ttl = _num(cfg.get("cache_ttl_s"), FETCH_DEFAULTS["cache_ttl_s"], 0, 7 * 24 * 3600)
    max_per_turn = _num(cfg.get("max_per_turn"), FETCH_DEFAULTS["max_per_turn"], 0, 100,
                        integer=True)
    prompt = str(prompt or "").strip()

    cached = _cache_get(url, mode, ttl)
    from_cache = cached is not None
    final_url = url
    ctype = ""
    net_truncated = False
    if cached is not None:
        final_url = cached["final_url"]
        ctype = str(cached.get("content_type") or "")
        text = cached["text"]
        net_truncated = bool(cached.get("truncated"))
    else:
        allowed, limit = _check_budget("fetch", max_per_turn)
        if not allowed:
            return (f"Fetch error: per-turn fetch budget reached ({limit} fetches); reuse "
                    "information you already have or ask the user before fetching more.")
        try:
            final_url, ctype, body, net_truncated = _guarded_get(
                url, timeout=timeout, max_bytes=max_bytes, max_redirects=max_redirects)
            text = _extract_content(final_url, ctype, body, mode)
            _cache_put(url, mode, final_url, ctype, text, net_truncated, cfg)
        except WebError as e:
            return f"Fetch error: {e}"
        except Exception as e:
            return f"Fetch error: {type(e).__name__}: {e}"

    display = _focus_text(text, prompt, chars) if prompt else text
    spill_path = None
    if len(text) > chars or len(display) > chars:
        try:
            spill_path = _spill_text(text, cfg)
        except WebError:
            spill_path = None
        if len(display) > chars:
            display = display[:chars].rstrip() + f"\n[...truncated to {chars} chars]"
    if net_truncated:
        display += f"\n[network response capped at {max_bytes} bytes]"
    out = f"URL: {final_url}\n\n{display}"
    if spill_path is not None:
        out += f"\n\n[full text saved: {spill_path}]"
    return out
