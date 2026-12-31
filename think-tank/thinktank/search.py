"""Web search and page fetching.

No telemetry: requests go only to the chosen search engine, Tavily (if
configured) and the pages selected for research.
"""

from __future__ import annotations

import base64
import re
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Any

import httpx
from bs4 import BeautifulSoup

from .config import get_secret, redact
from .guard import open_page
from .utils import canonical_url, clean_text, domain_of, safe_http_url, stemmed_tokens, tokens

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)

SKIP_FETCH_DOMAINS = {
    "youtube.com", "youtu.be", "twitter.com", "x.com", "facebook.com",
    "instagram.com", "tiktok.com", "linkedin.com", "pinterest.com",
    "reddit.com", "discord.com", "apps.apple.com", "play.google.com",
    "news.google.com", "bing.com",
}


class SearchError(Exception):
    pass


def _decode_bing_url(href: str) -> str:
    if "bing.com/ck/a" not in href:
        return href
    try:
        query = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
        encoded = (query.get("u") or [""])[0]
        if encoded.startswith("a1"):
            encoded = encoded[2:]
        if encoded:
            padded = encoded + "=" * (-len(encoded) % 4)
            decoded = base64.urlsafe_b64decode(padded).decode("utf-8", "ignore")
            if decoded.startswith("http"):
                return decoded
    except Exception:
        pass
    return href


def _decode_ddg_url(href: str) -> str:
    if href.startswith("//"):
        href = "https:" + href
    if "duckduckgo.com/l/" in href or href.startswith("/l/"):
        try:
            full = href if href.startswith("http") else "https://duckduckgo.com" + href
            query = urllib.parse.parse_qs(urllib.parse.urlparse(full).query)
            target = (query.get("uddg") or [""])[0]
            if target:
                return urllib.parse.unquote(target)
        except Exception:
            pass
    return href


class SearchClient:
    def __init__(self, config: dict[str, Any], secrets: dict[str, str] | None = None, gate: Any = None) -> None:
        """``gate`` (privacy.SearchGate): only searches the owner approved go out, and only pages they returned are opened."""
        self.gate = gate
        self.cfg = config.get("search", {})
        self.secrets = secrets or {}
        self.provider = (self.cfg.get("provider") or "auto").strip().lower()
        self.max_results_default = int(self.cfg.get("results_per_query") or 4)
        self._http = httpx.Client(
            timeout=httpx.Timeout(20.0, connect=8.0),
            follow_redirects=True,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
            },
        )

    def close(self) -> None:
        try:
            self._http.close()
        except Exception:
            pass

    # ---------- search providers ----------

    def _bing(self, query: str, limit: int) -> list[dict[str, str]]:
        resp = self._http.get(
            "https://www.bing.com/search",
            params={"q": query, "count": max(limit, 5), "setlang": "en"},
        )
        if resp.status_code >= 400:
            raise SearchError(f"Bing returned {resp.status_code}")
        soup = BeautifulSoup(resp.text, "html.parser")
        results = []
        for item in soup.select("li.b_algo"):
            link = item.select_one("h2 a")
            if not link:
                continue
            title = clean_text(link.get_text(" ", strip=True), 240)
            url = safe_http_url(_decode_bing_url(link.get("href", "")))
            if not title or not url or "bing.com" in domain_of(url):
                continue
            snippet_el = item.select_one(".b_caption p") or item.select_one("p")
            snippet = clean_text(snippet_el.get_text(" ", strip=True), 320) if snippet_el else ""
            results.append({"title": title, "url": url, "snippet": snippet, "source": "bing"})
            if len(results) >= limit:
                break
        return results

    def _duckduckgo(self, query: str, limit: int) -> list[dict[str, str]]:
        resp = self._http.post("https://html.duckduckgo.com/html/", data={"q": query})
        if resp.status_code >= 400:
            raise SearchError(f"DuckDuckGo returned {resp.status_code}")
        soup = BeautifulSoup(resp.text, "html.parser")
        results = []
        for item in soup.select(".result"):
            link = item.select_one("a.result__a")
            if not link:
                continue
            title = clean_text(link.get_text(" ", strip=True), 240)
            url = safe_http_url(_decode_ddg_url(link.get("href", "")))
            if not title or not url:
                continue
            snippet_el = item.select_one(".result__snippet")
            snippet = clean_text(snippet_el.get_text(" ", strip=True), 320) if snippet_el else ""
            results.append({"title": title, "url": url, "snippet": snippet, "source": "duckduckgo"})
            if len(results) >= limit:
                break
        return results

    def _google_news(self, query: str, limit: int) -> list[dict[str, str]]:
        resp = self._http.get(
            "https://news.google.com/rss/search",
            params={"q": query, "hl": "en-US", "gl": "US", "ceid": "US:en"},
        )
        if resp.status_code >= 400:
            raise SearchError(f"Google News RSS returned {resp.status_code}")
        try:
            root = ET.fromstring(resp.text)
        except ET.ParseError as exc:
            raise SearchError(f"Google News RSS parse error: {exc}") from exc
        results = []
        for item in root.findall(".//item"):
            title = clean_text(item.findtext("title"), 240)
            link = safe_http_url(item.findtext("link") or "")
            if not title or not link:
                continue
            description = item.findtext("description") or ""
            snippet = clean_text(BeautifulSoup(description, "html.parser").get_text(" ", strip=True), 320)
            results.append({"title": title, "url": link, "snippet": snippet, "source": "google_news"})
            if len(results) >= limit:
                break
        return results

    def _bing_news(self, query: str, limit: int) -> list[dict[str, str]]:
        resp = self._http.get(
            "https://www.bing.com/news/search",
            params={"q": query, "format": "rss"},
        )
        if resp.status_code >= 400:
            raise SearchError(f"Bing News RSS returned {resp.status_code}")
        try:
            root = ET.fromstring(resp.text)
        except ET.ParseError as exc:
            raise SearchError(f"Bing News RSS parse error: {exc}") from exc
        results = []
        for item in root.findall(".//item"):
            title = clean_text(item.findtext("title"), 240)
            raw_link = item.findtext("link") or ""
            url = ""
            try:
                query_params = urllib.parse.parse_qs(urllib.parse.urlparse(raw_link).query)
                if query_params.get("url"):
                    url = safe_http_url(query_params["url"][0])
            except Exception:
                url = ""
            if not url:
                url = safe_http_url(raw_link)
            if not title or not url:
                continue
            description = item.findtext("description") or ""
            snippet = clean_text(BeautifulSoup(description, "html.parser").get_text(" ", strip=True), 320)
            results.append({"title": title, "url": url, "snippet": snippet, "source": "bing_news"})
            if len(results) >= limit:
                break
        return results

    def _tavily(self, query: str, limit: int) -> list[dict[str, str]]:
        key = get_secret("tavily_api_key", self.secrets)
        if not key:
            raise SearchError("Tavily selected but no Tavily API key is set.")
        resp = self._http.post(
            "https://api.tavily.com/search",
            json={"api_key": key, "query": query, "max_results": limit, "search_depth": "basic"},
        )
        if resp.status_code >= 400:
            raise SearchError(f"Tavily returned {resp.status_code}: {redact(resp.text[:150], self.secrets)}")
        data = resp.json()
        results = []
        for item in data.get("results", []):
            title = clean_text(item.get("title"), 240)
            url = safe_http_url(item.get("url", ""))
            if not title or not url:
                continue
            results.append({
                "title": title,
                "url": url,
                "snippet": clean_text(item.get("content"), 320),
                "source": "tavily",
            })
            if len(results) >= limit:
                break
        return results

    def _run_provider(self, provider: str, query: str, limit: int) -> list[dict[str, str]]:
        if provider == "bing":
            return self._bing(query, limit)
        if provider == "bing_news":
            return self._bing_news(query, limit)
        if provider == "duckduckgo":
            return self._duckduckgo(query, limit)
        if provider == "google_news":
            return self._google_news(query, limit)
        if provider == "tavily":
            return self._tavily(query, limit)
        raise SearchError(f"Unknown search provider: {provider}")

    @staticmethod
    def _relevance_score(query: str, item: dict[str, str]) -> float | None:
        """Drop unrelated results and rank by overlap with the query terms."""
        qterms = stemmed_tokens(query)
        text = " ".join([item.get("title", ""), item.get("snippet", ""),
                         urllib.parse.unquote(item.get("url", ""))])
        tterms = stemmed_tokens(text)
        if qterms:
            overlap = qterms & tterms
            required = 1 if len(qterms) <= 2 else min(2, len(qterms))
            if len(overlap) < required:
                return None
            frac = len(overlap) / len(qterms)
            title_overlap = len(qterms & stemmed_tokens(item.get("title", ""))) / len(qterms)
        else:
            frac, title_overlap = 0.5, 0.0
        path = urllib.parse.urlparse(item.get("url", "")).path or "/"
        homepage_penalty = -0.18 if path in ("", "/") else 0.0
        return frac + 0.35 * title_overlap + homepage_penalty

    def _scored_provider(self, provider: str, query: str, limit: int) -> list[tuple[float, dict[str, str]]]:
        if provider == "tavily" and not get_secret("tavily_api_key", self.secrets):
            return []
        results = self._run_provider(provider, query, max(limit * 2, 6))
        scored: list[tuple[float, dict[str, str]]] = []
        for rank, item in enumerate(results):
            base = self._relevance_score(query, item)
            if base is None:
                continue
            bonus = 0.06 if provider == "bing_news" else 0.0
            scored.append((base + bonus + max(0.0, 0.12 - rank * 0.03), item))
        scored.sort(key=lambda pair: -pair[0])
        return scored

    def _search_auto(self, query: str, limit: int, skip: set[str] | None = None) -> list[dict[str, str]]:
        skip = skip or set()
        seen: set[str] = set()
        scored: list[tuple[float, dict[str, str]]] = []

        def collect(provider: str) -> None:
            if provider in skip:
                return
            try:
                pairs = self._scored_provider(provider, query, limit)
            except Exception:
                return
            for score, item in pairs:
                key = canonical_url(item["url"]) or item["url"]
                if key in seen:
                    continue
                seen.add(key)
                scored.append((score, item))

        if get_secret("tavily_api_key", self.secrets) and "tavily" not in skip:
            collect("tavily")
        if len(scored) < limit:
            for provider in ("bing_news", "bing"):
                collect(provider)
        if len(scored) < limit:
            for provider in ("google_news", "duckduckgo"):
                if len(scored) >= limit:
                    break
                collect(provider)
        scored.sort(key=lambda pair: -pair[0])
        return [item for _, item in scored[:limit]]

    def search(self, query: str, max_results: int | None = None) -> list[dict[str, str]]:
        """Return a de-duplicated list of {title, url, snippet, source}."""
        query = clean_text(query, 400)
        if not query:
            return []
        if self.gate is None:
            return self._search(query, max_results)
        self.gate.check(query)
        results = self._search(query, max_results)
        self.gate.found(safe_http_url(r.get("url", "")) for r in results)
        return results

    def _search(self, query: str, max_results: int | None = None) -> list[dict[str, str]]:
        limit = max_results or self.max_results_default
        provider = self.provider
        if provider == "auto":
            return self._search_auto(query, limit)
        try:
            scored = self._scored_provider(provider, query, limit)
        except Exception:
            scored = []
        if scored:
            seen: set[str] = set()
            out: list[dict[str, str]] = []
            for _, item in scored:
                key = canonical_url(item["url"]) or item["url"]
                if key in seen:
                    continue
                seen.add(key)
                out.append(item)
                if len(out) >= limit:
                    break
            return out
        # Explicit provider failed or returned nothing relevant: fall back to the auto chain.
        return self._search_auto(query, limit, skip={provider})

    # ---------- page fetching ----------

    def fetch(self, url: str, max_chars: int = 9000) -> dict[str, Any]:
        """Fetch a page and return cleaned text. Never raises."""
        clean_url = safe_http_url(url)
        if not clean_url:
            return {"ok": False, "url": url, "title": "", "text": "", "error": "invalid URL"}
        if self.gate is not None:
            self.gate.check_page(clean_url)
        try:
            with open_page(self._http, clean_url) as resp:
                if resp.status_code >= 400:
                    return {"ok": False, "url": clean_url, "title": "", "text": "",
                            "error": f"HTTP {resp.status_code}"}
                ctype = (resp.headers.get("content-type") or "").lower()
                if ctype and not any(t in ctype for t in ("text/html", "text/plain", "application/xhtml", "xml")):
                    return {"ok": False, "url": clean_url, "title": "", "text": "",
                            "error": f"unsupported content-type: {ctype.split(';')[0]}"}
                chunks: list[bytes] = []
                size = 0
                for chunk in resp.iter_bytes():
                    chunks.append(chunk)
                    size += len(chunk)
                    if size >= 1_500_000:
                        break
                raw = b"".join(chunks)
                encoding = resp.encoding or "utf-8"
                try:
                    html = raw.decode(encoding, errors="replace")
                except LookupError:
                    html = raw.decode("utf-8", errors="replace")
        except Exception as exc:
            return {"ok": False, "url": clean_url, "title": "", "text": "",
                    "error": redact(f"{type(exc).__name__}: {str(exc)[:160]}", getattr(self, "secrets", None))}

        soup = BeautifulSoup(html, "html.parser")
        title = ""
        if soup.title and soup.title.string:
            title = clean_text(soup.title.string, 240)
        elif soup.find("h1"):
            title = clean_text(soup.find("h1").get_text(" ", strip=True), 240)
        for tag in soup(["script", "style", "noscript", "svg", "iframe", "form", "nav",
                         "header", "footer", "aside", "button", "select"]):
            tag.decompose()
        main = soup.find("article") or soup.find("main") or soup.body or soup
        text = main.get_text("\n", strip=True)
        lines = [clean_text(line, 500) for line in text.splitlines()]
        lines = [line for line in lines if len(line) >= 2]
        text = "\n".join(lines)
        text = re.sub(r"\n{2,}", "\n", text).strip()
        if len(text) > max_chars:
            text = text[:max_chars].rsplit(" ", 1)[0] + "…"
        if not text:
            return {"ok": False, "url": clean_url, "title": title, "text": "",
                    "error": "no readable text"}
        return {"ok": True, "url": clean_url, "title": title, "text": text, "error": ""}

    def is_fetchable(self, url: str) -> bool:
        domain = domain_of(url)
        if not domain:
            return False
        for skip in SKIP_FETCH_DOMAINS:
            if domain == skip or domain.endswith("." + skip):
                return False
        lowered = url.lower()
        if lowered.endswith((".pdf", ".zip", ".gz", ".mp4", ".mp3", ".png", ".jpg", ".jpeg", ".webp")):
            return False
        return True
