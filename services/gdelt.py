"""Worldwide news search via the GDELT DOC 2.0 API (free, no key).

GDELT monitors news from almost every country in 65+ languages and updates
every 15 minutes. NewsFlash uses it to widen search beyond the publishers in
its RSS feeds: "Search the world" really searches the world.

Constraints handled here:
- GDELT asks for at most ~1 request every 5 seconds, so calls are throttled
  per server instance (a skipped call just means RSS-only results), every
  query is cached for 15 minutes, and /api/search is CDN-cached on top.
- Errors (bad queries, throttling) come back as plain text with HTTP 200,
  so the body is parsed defensively.
- It returns metadata only (title, URL, domain, image, date), no summaries.
"""
import logging
import re
import threading
import time
from collections import OrderedDict
from datetime import datetime, timezone
from urllib.parse import urlparse

from .http import session

log = logging.getLogger(__name__)

API = "https://api.gdeltproject.org/api/v2/doc/doc"
MIN_INTERVAL = 5.0
CACHE_TTL = 15 * 60
MAX_RECORDS = 50
TIMESPAN = "3d"

_lock = threading.Lock()
_last_call = 0.0
_cache = OrderedDict()   # query -> (time, articles)

# Last outcome, exposed on /api/status so problems are visible in production.
health = {"last_ok": None, "last_error": None, "last_ms": None, "last_count": None}


def _note(error=None, ms=None, count=None):
    if error:
        health["last_error"] = f"{time.strftime('%H:%M:%SZ', time.gmtime())} {error}"[:200]
    else:
        health["last_ok"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        health["last_count"] = count
    health["last_ms"] = ms

# Friendly names for common domains; anything else shows its domain.
SOURCE_NAMES = {
    "reuters.com": "Reuters", "apnews.com": "AP News", "bbc.com": "BBC News", "bbc.co.uk": "BBC News",
    "theguardian.com": "The Guardian", "aljazeera.com": "Al Jazeera", "npr.org": "NPR", "dw.com": "DW",
    "cnn.com": "CNN", "nytimes.com": "The New York Times", "washingtonpost.com": "The Washington Post",
    "bloomberg.com": "Bloomberg", "ft.com": "Financial Times", "economist.com": "The Economist",
    "france24.com": "France 24", "euronews.com": "Euronews", "abc.net.au": "ABC News (Australia)",
    "cbc.ca": "CBC News", "japantimes.co.jp": "The Japan Times", "scmp.com": "South China Morning Post",
    "thehindu.com": "The Hindu", "indianexpress.com": "The Indian Express", "hindustantimes.com": "Hindustan Times",
    "timesofindia.indiatimes.com": "Times of India", "ndtv.com": "NDTV", "scroll.in": "Scroll.in",
    "livemint.com": "Mint", "economictimes.indiatimes.com": "The Economic Times",
    "business-standard.com": "Business Standard", "thehindubusinessline.com": "BusinessLine", "thewire.in": "The Wire", "dawn.com": "Dawn", "straitstimes.com": "The Straits Times",
    "channelnewsasia.com": "CNA", "theconversation.com": "The Conversation", "politico.com": "Politico",
    "politico.eu": "Politico Europe", "independent.co.uk": "The Independent", "skynews.com": "Sky News",
    "news.sky.com": "Sky News", "cbsnews.com": "CBS News", "nbcnews.com": "NBC News", "abcnews.go.com": "ABC News",
}


def source_name(domain):
    domain = (domain or "").lower()
    domain = domain[4:] if domain.startswith("www.") else domain
    if domain in SOURCE_NAMES:
        return SOURCE_NAMES[domain]
    for known, name in SOURCE_NAMES.items():
        if domain.endswith("." + known):
            return name
    return domain or "Web"


class Unavailable(Exception):
    """GDELT could not be reached; callers show feed results only."""


def cached(keyword):
    """Fresh cached results for `keyword`, or None."""
    query = build_query(keyword)
    hit = _cache.get(query) if query else None
    return hit[1] if hit and time.time() - hit[0] < CACHE_TTL else None


def build_query(keyword):
    """GDELT rejects very short terms; quote multi-word phrases of 2-4 words."""
    words = [w for w in re.findall(r"[\w'’-]+", keyword or "") if len(w) >= 3]
    if not words:
        return None
    core = f'"{" ".join(words)}"' if 2 <= len(words) <= 4 and len(keyword) < 60 else " ".join(words)
    return f"{core} sourcelang:english"


_SUFFIX = re.compile(r"\s+[-|–—]\s+[^-|–—]{2,40}$")


def clean_title(title):
    title = re.sub(r"\s+", " ", title or "").strip()
    trimmed = _SUFFIX.sub("", title)
    return trimmed if len(trimmed) >= 20 else title


def _parse_date(seen):
    try:
        dt = datetime.strptime(seen, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ"), int(dt.timestamp())
    except (TypeError, ValueError):
        return None, 0


def parse(payload):
    out, seen = [], set()
    for item in (payload or {}).get("articles", []) or []:
        url = (item.get("url") or "").strip()
        title = clean_title(item.get("title"))
        if not url.startswith(("https://", "http://")) or len(title) < 12:
            continue
        key = re.sub(r"\W+", " ", title.lower()).strip()
        if key in seen:      # GDELT often lists syndicated copies of one wire story
            continue
        seen.add(key)
        published, ts = _parse_date(item.get("seendate"))
        image = (item.get("socialimage") or "").strip()
        out.append({
            "source": {"name": source_name(item.get("domain") or urlparse(url).hostname)},
            "title": title,
            "description": "",
            "url": url,
            "urlToImage": image if image.startswith("https://") else None,
            "publishedAt": published,
            "content": "",
            "_ts": ts,
            "via": "gdelt",
        })
    return out


COOLDOWN = 600.0          # after a network failure, stop trying for 10 minutes (circuit breaker)
_down_until = 0.0
CONNECT_TIMEOUT = 8.0     # GDELT's TLS handshake alone can exceed 3 s from some regions
BACKGROUND_TIMEOUT = 12.0  # GDELT is often slow; callers only wait as long as their own budget allows


def search(keyword, timeout=BACKGROUND_TIMEOUT):
    """Articles for `keyword`, or [] if skipped (throttled), failed or empty.

    Usually run on a worker thread: the request waits only within its own
    budget, and a late answer still lands in the cache for the next search.
    """
    global _last_call, _down_until
    query = build_query(keyword)
    if not query:
        return []
    hit = _cache.get(query)
    if hit and time.time() - hit[0] < CACHE_TTL:
        return hit[1]
    if time.monotonic() < _down_until:
        raise Unavailable("circuit open after a recent failure")
    with _lock:
        if time.monotonic() - _last_call < MIN_INTERVAL:
            log.info("GDELT throttled; serving feed results only for %r", keyword)
            return hit[1] if hit else []
        _last_call = time.monotonic()
    started = time.monotonic()
    elapsed = lambda: int((time.monotonic() - started) * 1000)
    try:
        resp = session.get(API, timeout=(CONNECT_TIMEOUT, timeout), params={
            "query": query, "mode": "ArtList", "format": "json", "maxrecords": MAX_RECORDS,
            "timespan": TIMESPAN, "sort": "HybridRel",
        })
        if resp.status_code != 200:
            log.info("GDELT HTTP %s", resp.status_code)
            _note(f"HTTP {resp.status_code}", elapsed())
            return hit[1] if hit else []
        try:
            payload = resp.json() if resp.text.strip() else {"articles": []}
        except ValueError:   # GDELT reports problems as plain text
            log.info("GDELT says: %s", resp.text[:160])
            _note(f"text: {resp.text[:120]}", elapsed())
            return hit[1] if hit else []
        articles = parse(payload)
        _note(ms=elapsed(), count=len(articles))
    except Exception as exc:  # network trouble: fall back to feed results
        log.info("GDELT unavailable: %s", exc)
        _note(f"{type(exc).__name__}: {exc}", elapsed())
        _down_until = time.monotonic() + COOLDOWN
        if hit:
            return hit[1]
        raise Unavailable(str(exc)) from exc
    _cache[query] = (time.time(), articles)
    _cache.move_to_end(query)
    while len(_cache) > 200:
        _cache.popitem(last=False)
    return articles
