"""Small shared helpers: text cleaning, URL canonicalisation, similarity."""

from __future__ import annotations

import re
import urllib.parse
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher

TRACKING_PARAMS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "fbclid", "gclid", "dclid", "msclkid", "mc_cid", "mc_eid", "igshid",
}

STOPWORDS = {
    "the", "and", "for", "that", "this", "with", "from", "into", "your", "their",
    "have", "has", "are", "was", "were", "will", "would", "can", "could", "should",
    "about", "more", "than", "then", "them", "they", "there", "here", "when", "what",
    "which", "who", "why", "how", "not", "but", "all", "any", "our", "out", "you",
    "its", "it's", "using", "used", "use", "new", "one", "two", "via", "per",
    "to", "of", "in", "is", "it", "on", "or", "an", "as", "at", "by", "be", "we",
    "us", "my", "no", "so", "do", "if", "up", "me", "he", "she", "am", "vs", "etc",
}


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def today_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def clean_text(value: object, max_len: int = 600) -> str:
    if value is None:
        return ""
    text = str(value)
    text = text.replace("\x00", " ")
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > max_len:
        text = text[: max_len - 1].rstrip() + "…"
    return text


def slugify(value: str, max_len: int = 48) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", value.lower()).strip("-")
    return (slug or "industry")[:max_len].strip("-") or "industry"


def domain_of(url: str) -> str:
    try:
        host = urllib.parse.urlparse(url).hostname or ""
        return host.lower().removeprefix("www.")
    except ValueError:
        return ""


def canonical_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        return ""
    if url.startswith("//"):
        url = "https:" + url
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return ""
    query = urllib.parse.parse_qsl(parts.query, keep_blank_values=False)
    query = sorted((k, v) for k, v in query if k.lower() not in TRACKING_PARAMS)
    path = parts.path or "/"
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")
    netloc = parts.netloc.lower()
    if netloc.startswith("www."):
        netloc = netloc[4:]
    return urllib.parse.urlunsplit((parts.scheme.lower(), netloc, path, urllib.parse.urlencode(query), ""))


def safe_http_url(url: str) -> str:
    url = (url or "").strip()
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return ""
    if parts.scheme in ("http", "https") and parts.netloc:
        return url
    return ""


def tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9][a-z0-9\-]+", (text or "").lower())
    out: set[str] = set()
    for word in words:
        if len(word) < 2 or word in STOPWORDS:
            continue
        if word.isdigit():
            continue
        out.add(word)
    return out


def stemmed_tokens(text: str) -> set[str]:
    """Loose tokens for search relevance (tooling/tools/tool match, developers/developer)."""
    out: set[str] = set()
    for word in tokens(text):
        base = word
        if base.endswith("ies") and len(base) > 4:
            base = base[:-3] + "y"
        elif base.endswith("ing") and len(base) > 5:
            base = base[:-3]
        elif base.endswith("s") and len(base) > 3 and not base.endswith("ss"):
            base = base[:-1]
        out.add(base)
    return out


def jaccard(a: str, b: str) -> float:
    ta, tb = tokens(a), tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def text_similarity(a: str, b: str) -> float:
    """Blend character ratio and word overlap for short idea titles."""
    na = re.sub(r"[^a-z0-9 ]+", " ", (a or "").lower())
    nb = re.sub(r"[^a-z0-9 ]+", " ", (b or "").lower())
    na = re.sub(r"\s+", " ", na).strip()
    nb = re.sub(r"\s+", " ", nb).strip()
    if not na or not nb:
        return 0.0
    ratio = SequenceMatcher(None, na, nb).ratio()
    return max(ratio, jaccard(na, nb))


def is_duplicate(a: str, b: str, title_threshold: float = 0.82, body_threshold: float = 0.62) -> bool:
    if text_similarity(a, b) >= title_threshold:
        return True
    return jaccard(a, b) >= body_threshold


def parse_date(value: object) -> str | None:
    """Best-effort YYYY-MM-DD parsing; returns None if not a plausible date."""
    if not value:
        return None
    text = str(value).strip()
    match = re.search(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", text)
    if not match:
        return None
    try:
        year, month, day = (int(x) for x in match.groups())
        return datetime(year, month, day).strftime("%Y-%m-%d")
    except ValueError:
        return None


def default_check_back(horizon: str | None = None, days: int = 180) -> str:
    """Fallback check-back date: roughly six months out (or parsed horizon years)."""
    base = datetime.now(timezone.utc)
    if horizon:
        years = re.search(r"(\d+(?:\.\d+)?)\s*(?:year|yr)", str(horizon), re.I)
        months = re.search(r"(\d+(?:\.\d+)?)\s*(?:month|mo)", str(horizon), re.I)
        if years:
            return (base + timedelta(days=int(float(years.group(1)) * 365))).strftime("%Y-%m-%d")
        if months:
            return (base + timedelta(days=int(float(months.group(1)) * 30))).strftime("%Y-%m-%d")
    return (base + timedelta(days=days)).strftime("%Y-%m-%d")


def clamp_number(value: object, low: float = 0.0, high: float = 10.0, default: float = 0.0) -> float:
    if isinstance(value, bool) or value is None:
        return default
    if isinstance(value, str):
        match = re.search(r"-?\d+(?:\.\d+)?", value)
        if not match:
            return default
        value = match.group(0)
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if number != number:  # NaN
        return default
    return max(low, min(high, number))


def parse_confidence(value: object) -> float:
    """Accept 0-1 floats, 0-100 percentages, or words like low/medium/high."""
    if isinstance(value, str):
        lowered = value.strip().lower()
        words = {
            "low": 0.3, "medium": 0.55, "med": 0.55, "high": 0.8,
            "very high": 0.9, "very low": 0.15, "unknown": 0.5,
        }
        if lowered in words:
            return words[lowered]
        match = re.search(r"-?\d+(?:\.\d+)?", lowered)
        if not match:
            return 0.5
        number = float(match.group(0))
        if "%" in lowered:
            number /= 100.0
        elif number > 1.0:
            number /= 100.0
    elif isinstance(value, bool) or value is None:
        return 0.5
    else:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return 0.5
        if number != number:
            return 0.5
        if number > 1.0:
            number /= 100.0
    return round(max(0.0, min(1.0, number)), 2)
