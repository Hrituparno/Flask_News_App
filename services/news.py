"""Free, keyless international news from publisher RSS feeds.

- All feeds for a section are fetched in parallel; each feed gets 3 s and the
  whole fetch is capped at 6 s, so one slow publisher can never stall a page.
- Each feed URL is cached in memory for 15 minutes (shared by every section
  that uses it). On Vercel the HTTP responses are *also* CDN-cached via
  Cache-Control headers set in app.py, which is what really saves work,
  because serverless instances don't share memory.
- Stories are de-duplicated, interleaved across sources so no outlet
  dominates, and scored for the Constructive filter.

We show the headline, the publisher's own short summary and a link back,
which is what RSS is published for.
"""
import calendar
import html
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import feedparser

from . import gdelt
import math
import os

from .cluster import STOPWORDS, _stem, cluster, signature
from .http import Deadline, session
from .mood import score_article, summarize_mood

log = logging.getLogger(__name__)

FEED_TTL = 15 * 60
PER_FEED_TIMEOUT = 3.0
FETCH_BUDGET = 6.0
MAX_FEED_BYTES = 1_500_000
MAX_PER_SECTION = 60

BBC = "https://feeds.bbci.co.uk/news"
GUARDIAN = "https://www.theguardian.com"

# (source name, feed URL). DW and Al Jazeera feeds carry no photos; cards fetch
# the article's og:image on demand via /api/image instead.
SECTIONS = {
    "top": ("Top Stories", [
        ("BBC News", f"{BBC}/world/rss.xml"),
        ("Al Jazeera", "https://www.aljazeera.com/xml/rss/all.xml"),
        ("DW", "https://rss.dw.com/rdf/rss-en-top"),
        ("NPR", "https://feeds.npr.org/1004/rss.xml"),
        ("The Guardian", f"{GUARDIAN}/world/rss"),
    ]),
    "business": ("Business", [
        ("BBC News", f"{BBC}/business/rss.xml"),
        ("DW", "https://rss.dw.com/rdf/rss-en-bus"),
        ("The Guardian", f"{GUARDIAN}/business/rss"),
        # Indian economy and banking (RBI, markets, budget)
        ("Mint", "https://www.livemint.com/rss/economy"),
        ("The Economic Times", "https://economictimes.indiatimes.com/news/economy/rssfeeds/1373380680.cms"),
        ("BusinessLine", "https://www.thehindubusinessline.com/economy/feeder/default.rss"),
    ]),
    "technology": ("Technology", [
        ("BBC News", f"{BBC}/technology/rss.xml"),
        ("NPR", "https://feeds.npr.org/1019/rss.xml"),
        ("The Guardian", f"{GUARDIAN}/technology/rss"),
    ]),
    "science": ("Science", [
        ("BBC News", f"{BBC}/science_and_environment/rss.xml"),
        ("NPR", "https://feeds.npr.org/1007/rss.xml"),
        ("The Guardian", f"{GUARDIAN}/science/rss"),
    ]),
    "health": ("Health", [
        ("BBC News", f"{BBC}/health/rss.xml"),
        ("The Guardian", f"{GUARDIAN}/society/health/rss"),
    ]),
    "culture": ("Culture", [
        ("BBC News", f"{BBC}/entertainment_and_arts/rss.xml"),
        ("The Guardian", f"{GUARDIAN}/culture/rss"),
    ]),
    "sports": ("Sport", [
        ("BBC Sport", "https://feeds.bbci.co.uk/sport/rss.xml"),
        ("DW", "https://rss.dw.com/rdf/rss-en-sports"),
        ("The Guardian", f"{GUARDIAN}/sport/rss"),
    ]),
    # Regions: the international angle
    "india": ("India", [
        ("The Hindu", "https://www.thehindu.com/news/national/feeder/default.rss"),
        ("The Indian Express", "https://indianexpress.com/section/india/feed/"),
        ("Hindustan Times", "https://www.hindustantimes.com/feeds/rss/india-news/rssfeed.xml"),
        ("Times of India", "https://timesofindia.indiatimes.com/rssfeeds/-2128936835.cms"),
        ("BBC News", f"{BBC}/world/asia/india/rss.xml"),
    ]),
    "asia": ("Asia", [
        ("BBC News", f"{BBC}/world/asia/rss.xml"),
        ("The Guardian", f"{GUARDIAN}/world/asia-pacific/rss"),
    ]),
    "europe": ("Europe", [
        ("BBC News", f"{BBC}/world/europe/rss.xml"),
        ("DW", "https://rss.dw.com/rdf/rss-en-all"),
        ("The Guardian", f"{GUARDIAN}/world/europe-news/rss"),
    ]),
    "americas": ("Americas", [
        ("BBC News", f"{BBC}/world/us_and_canada/rss.xml"),
        ("BBC News", f"{BBC}/world/latin_america/rss.xml"),
        ("NPR", "https://feeds.npr.org/1003/rss.xml"),
        ("The Guardian", f"{GUARDIAN}/world/americas/rss"),
    ]),
    "africa": ("Africa", [
        ("BBC News", f"{BBC}/world/africa/rss.xml"),
        ("The Guardian", f"{GUARDIAN}/world/africa/rss"),
    ]),
    "middle-east": ("Middle East", [
        ("BBC News", f"{BBC}/world/middle_east/rss.xml"),
        ("Al Jazeera", "https://www.aljazeera.com/xml/rss/all.xml"),
        ("The Guardian", f"{GUARDIAN}/world/middleeast/rss"),
    ]),
}
TOPICS = ["top", "business", "technology", "science", "health", "culture", "sports"]
REGIONS = ["india", "asia", "europe", "americas", "africa", "middle-east"]
# Old NewsAPI-era category names still in bookmarks/links.
ALIASES = {"general": "top", "world": "top", "entertainment": "culture", "sport": "sports"}

_cache = {}           # url -> (fetched_at, [articles])
_seen_urls = set()    # article URLs we've served (lets /api/article fetch NewsAPI stories too)
_lock = threading.Lock()
_pool = ThreadPoolExecutor(max_workers=16, thread_name_prefix="feed")


BLINDSPOTS = "blindspots"


def resolve(section):
    section = ALIASES.get(section, section)
    return section if section in SECTIONS or section == BLINDSPOTS else "top"


# --------------------------------------------------------------------- parsing
_TAG = re.compile(r"<[^>]+>")
_BLOCK_END = re.compile(r"</(?:p|div|li|h[1-6]|blockquote)\s*>|<br\s*/?>", re.I)
_ENDS_SENTENCE = re.compile(r"[.!?…:;\"'”’)\]]$")


def _clean(text, limit=320):
    """Plain text from feed HTML. Paragraph breaks become sentence breaks, so a
    Guardian standfirst and its first paragraph don't run together
    ("...win their support French prime minister...")."""
    text = _BLOCK_END.sub("\n", text or "")
    text = html.unescape(_TAG.sub(" ", text))
    parts = [re.sub(r"\s+", " ", p).strip() for p in text.split("\n")]
    parts = [p for p in parts if p]
    text = " ".join(p if _ENDS_SENTENCE.search(p) or i == len(parts) - 1 else p + "." for i, p in enumerate(parts))
    if len(text) > limit:
        text = text[:limit].rsplit(" ", 1)[0].rstrip(",;:") + "…"
    return text


# Tracking beacons and spacers that feeds embed as <img> (e.g. NPR's
# npr-rss-pixel.png). Rendering them gives a blank 1x1 "photo", so they're
# dropped and the card falls back to its tinted gradient placeholder.
_PIXEL_URL = re.compile(
    r"(rss-pixel|tracking-pixel|[/_.-]pixel\.(gif|png)|/pixel[/?]|/tracking/|/track(er)?[/?]|"
    r"beacon|\b1x1\b|spacer\.gif|blank\.gif|transparent\.(gif|png)|feedburner\.com/~r|doubleclick\.net|/b/ss/)",
    re.I,
)
_IMG_TAG = re.compile(r"<img\b[^>]*>", re.I)
_ATTR = re.compile(r"""\b(src|width|height)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", re.I)


def _int_attr(value):
    m = re.match(r"\s*(\d+)", str(value or ""))
    return int(m.group(1)) if m else 0


def _is_pixel(url, width=0, height=0):
    if not url or not url.startswith(("https://", "http://")):
        return True
    if (width and width <= 2) or (height and height <= 2):
        return True
    return bool(_PIXEL_URL.search(url))


def _html_images(fragment):
    """(width, url) for every <img> in an HTML fragment; handles ' or " quoting."""
    out = []
    for tag in _IMG_TAG.findall(fragment or ""):
        attrs = {m.group(1).lower(): html.unescape(m.group(2) or m.group(3) or m.group(4) or "") for m in _ATTR.finditer(tag)}
        url, w, h = attrs.get("src", "").strip(), _int_attr(attrs.get("width")), _int_attr(attrs.get("height"))
        if not _is_pixel(url, w, h):
            out.append((w, url))
    return out


def _image(entry):
    candidates = []
    for m in entry.get("media_content", []) or []:
        if m.get("url") and (m.get("medium") in (None, "image") or "image" in (m.get("type") or "")):
            candidates.append((_int_attr(m.get("width")), m["url"], _int_attr(m.get("height"))))
    for m in entry.get("media_thumbnail", []) or []:
        if m.get("url"):
            candidates.append((_int_attr(m.get("width")), m["url"], _int_attr(m.get("height"))))
    for enc in entry.get("enclosures", []) or []:
        if "image" in (enc.get("type") or "") and enc.get("href"):
            candidates.append((0, enc["href"], 0))
    candidates = [(w, u) for w, u, h in candidates if not _is_pixel(u, w, h)]
    if not candidates:
        # Inline HTML: <description> and <content:encoded> (NPR puts its photo here,
        # followed by a tracking pixel).
        fragments = [entry.get("summary", "")] + [c.get("value", "") for c in entry.get("content", []) or []]
        for fragment in fragments:
            candidates.extend(_html_images(fragment))
    if not candidates:
        return None
    best = max(candidates, key=lambda c: c[0])[1]  # widest; ties keep feed order (first = lead image)
    # BBC thumbnails are 240px; the same path serves a sharper 800px rendition.
    return re.sub(r"(ichef\.bbci\.co\.uk/(?:ace/standard|news))/\d+/", r"\1/800/", best)


def _iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _published(entry, feed_ts=0):
    """(ISO-8601 UTC string, epoch). RSS 2.0 uses <pubDate> (published_parsed);
    RDF/RSS 1.0 feeds such as DW use <dc:date>, which feedparser exposes as
    updated_parsed (already normalised to UTC). Raw strings are a last resort."""
    for key in ("published_parsed", "updated_parsed", "created_parsed"):
        t = entry.get(key)
        if t:
            ts = calendar.timegm(t)
            return _iso(ts), ts
    for key in ("published", "updated", "dc_date", "date"):
        raw = (entry.get(key) or "").strip()
        if raw:
            try:
                dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                ts = int(dt.timestamp())
                return _iso(ts), ts
            except ValueError:
                try:
                    ts = int(parsedate_to_datetime(raw).timestamp())
                    return _iso(ts), ts
                except (TypeError, ValueError, IndexError):
                    pass
    if feed_ts:  # undated item: borrow the feed's own last-updated time
        return _iso(feed_ts), feed_ts
    return None, 0


def _description(entry):
    """The item's summary, from the first field that has real text.

    Some Indian publishers leave <description> empty or put only a photo in
    it, with the text in <content:encoded> or <media:description>.
    """
    candidates = [entry.get("summary"), entry.get("description")]
    candidates += [c.get("value") for c in entry.get("content") or [] if isinstance(c, dict)]
    candidates.append(entry.get("media_description"))
    for raw in candidates:
        text = _clean(raw)
        if len(text) >= 20:
            return text
    return _clean(next((c for c in candidates if c), ""))


def parse_feed(raw, source):
    parsed = feedparser.parse(raw)
    channel = parsed.get("feed", {})
    feed_t = channel.get("updated_parsed") or channel.get("published_parsed")
    feed_ts = calendar.timegm(feed_t) if feed_t else 0
    out = []
    for e in parsed.entries[:40]:
        title = _clean(e.get("title"), 300)
        link = e.get("link") or ""
        if not title or not link.startswith(("https://", "http://")):
            continue
        published, ts = _published(e, feed_ts)
        undated = bool(ts) and not _published(e)[1]   # its time is the feed's, not its own
        desc = _description(e)
        out.append({
            "source": {"name": source},
            "title": title,
            "description": desc if desc != title else "",
            "url": link,
            "urlToImage": _image(e),
            "publishedAt": published,
            "content": "",
            "_ts": ts,
            "_ts_feed": undated,   # borrowed the feed's time: not used for "reported first"
            "_sig": signature(title, desc),   # computed once per fetch, reused for clustering
            "mood": score_article(title, desc),
        })
    return out


# -------------------------------------------------------------------- fetching
def _fetch(url, source):
    resp = session.get(url, timeout=(2.0, PER_FEED_TIMEOUT), stream=True)
    resp.raise_for_status()
    chunks, size = [], 0
    for chunk in resp.iter_content(65536):
        chunks.append(chunk)
        size += len(chunk)
        if size > MAX_FEED_BYTES:
            break
    resp.close()
    items = parse_feed(b"".join(chunks), source)
    # Cache here rather than in the caller, so a feed that finishes after the
    # caller's deadline still warms the cache for the next visitor.
    with _lock:
        _cache[url] = (time.time(), items)
    return items


feed_health = {}   # url -> {"source", "ok", "items", "ms", "error", "at"}: last fetch per feed


def _fetch_tracked(url, source):
    """Fetch one feed and record how it went, so /api/status can name dead feeds."""
    started = time.monotonic()
    try:
        items = _fetch(url, source)
    except Exception as exc:
        feed_health[url] = {"source": source, "ok": False, "items": 0, "error": f"{type(exc).__name__}: {exc}"[:160],
                            "ms": int((time.monotonic() - started) * 1000), "at": int(time.time())}
        raise
    feed_health[url] = {"source": source, "ok": bool(items), "items": len(items),
                        "error": None if items else "no items parsed",
                        "ms": int((time.monotonic() - started) * 1000), "at": int(time.time())}
    return items


def fetch_all_feeds(budget=FETCH_BUDGET):
    feeds = {url: (src, url) for _, fl in SECTIONS.values() for src, url in fl}
    return fetch_many(list(feeds.values()), budget=budget)


def feeds_report():
    """Summary of the feeds this instance has fetched: counts plus the failing ones."""
    failing = [{"source": h["source"], "url": url, "error": h["error"]}
               for url, h in sorted(feed_health.items()) if not h["ok"]]
    return {"checked": len(feed_health), "ok": len(feed_health) - len(failing), "failing": failing}


def _fresh(url):
    hit = _cache.get(url)
    return hit and time.time() - hit[0] < FEED_TTL


def fetch_many(feeds, budget=FETCH_BUDGET):
    """Return articles for [(source, url)], using cached copies where fresh."""
    todo = {}
    for source, url in feeds:
        if not _fresh(url) and url not in todo:
            todo[url] = _pool.submit(_fetch_tracked, url, source)
    if todo:
        done, _ = wait(todo.values(), timeout=budget)
        for url, fut in todo.items():
            if fut not in done:
                log.info("Feed slow, skipped for this request: %s", url)
            elif fut.exception():
                log.info("Feed failed %s: %s", url, fut.exception())
    articles = []
    for _, url in feeds:
        hit = _cache.get(url)
        if hit:  # stale is better than nothing if a refresh failed
            articles.extend(hit[1])
    return articles


def _key(title):
    return " ".join(re.findall(r"[a-z0-9]+", title.lower())[:8])


def _interleave(articles):
    """Newest first, but rotate across sources so one outlet doesn't flood the page."""
    by_source = {}
    for a in sorted(articles, key=lambda a: a["_ts"], reverse=True):
        by_source.setdefault(a["source"]["name"], []).append(a)
    queues = sorted(by_source.values(), key=lambda q: q[0]["_ts"], reverse=True)
    out = []
    while queues:
        for q in list(queues):
            out.append(q.pop(0))
            if not q:
                queues.remove(q)
    return out


def _cached_pool():
    """Every article already in memory, across all sections. No network."""
    return [a for _, items in list(_cache.values()) for a in items]


# Publishers whose article pages /api/article may fetch. Keeps the reader
# endpoint from becoming an open proxy for arbitrary URLs.
PUBLISHER_DOMAINS = ("bbc.co.uk", "bbc.com", "aljazeera.com", "dw.com", "npr.org", "theguardian.com",
                     "thehindu.com", "indianexpress.com", "hindustantimes.com", "indiatimes.com",
                     "livemint.com", "thehindubusinessline.com")


def remember_urls(articles):
    if len(_seen_urls) > 20_000:
        _seen_urls.clear()
    for a in articles:
        _seen_urls.add(a.get("url"))
        for c in a.get("coverage") or []:
            _seen_urls.add(c.get("url"))


def is_known_article(url):
    from urllib.parse import urlparse
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    if any(host == d or host.endswith("." + d) for d in PUBLISHER_DOMAINS):
        return True
    return url in _seen_urls


def _public(a):
    return {k: v for k, v in a.items() if not k.startswith("_")}


def _finalize(articles, interleave=True, extra_pool=(), limit=MAX_PER_SECTION):
    seen_urls, seen_titles, unique = set(), set(), []
    for a in articles:
        k = (a["source"]["name"], _key(a["title"]))  # same outlet, same headline (e.g. BBC World + BBC Asia)
        if a["url"] in seen_urls or k in seen_titles:
            continue
        seen_urls.add(a["url"])
        seen_titles.add(k)
        unique.append(a)
    grouped = cluster(unique, extra_pool)          # same event, different outlets -> one card
    ordered = _interleave(grouped) if interleave else grouped
    final = [_public(a) for a in ordered][:limit]
    remember_urls(final)
    from .story import tag                       # lazy: story imports this module
    return tag(final)


CORPUS_LIMIT = 600
# What the browser needs to search and open a story; the rest stays on the server.
CORPUS_FIELDS = ("title", "description", "url", "source", "publishedAt", "urlToImage",
                 "sources_count", "coverage", "compare", "lens", "first", "sid", "slug")


def corpus():
    """Every story from every feed, grouped by event: what the browser's
    on-device model searches for "Ask today's news" and search by meaning."""
    stories = _finalize(fetch_all_feeds(), interleave=False, limit=CORPUS_LIMIT)
    stories.sort(key=lambda a: a.get("publishedAt") or "", reverse=True)
    return [{k: a[k] for k in CORPUS_FIELDS if k in a} for a in stories]


BLINDSPOTS_LABEL = "Blindspots"
BLINDSPOTS_NOTE = ("Stories only one side covered: several Indian outlets but no international one, "
                   "or India stories that only international outlets carried. Matched across all "
                   f"{len({u for _, fl in SECTIONS.values() for _, u in fl})} feeds, no AI.")


def get_blindspots():
    """One-sided stories from every feed, most-covered first."""
    stories = _finalize(fetch_all_feeds(), interleave=False, limit=CORPUS_LIMIT)
    picked = [a for a in stories if (a.get("lens") or {}).get("blindspot")]
    picked.sort(key=lambda a: a.get("publishedAt") or "", reverse=True)
    picked.sort(key=lambda a: a.get("sources_count", 1), reverse=True)   # stable: newest within a tie
    return {"section": BLINDSPOTS, "label": BLINDSPOTS_LABEL, "articles": picked,
            "note": BLINDSPOTS_NOTE, "mood": summarize_mood(picked)}


def get_section(section):
    section = resolve(section)
    if section == BLINDSPOTS:
        return get_blindspots()
    label, feeds = SECTIONS[section]
    own = fetch_many(feeds)
    own_urls = {a["url"] for a in own}
    extra = [a for a in _cached_pool() if a["url"] not in own_urls]
    articles = _finalize(own, extra_pool=extra)
    return {"section": section, "label": label, "articles": articles, "mood": summarize_mood(articles)}


SEARCH_BUDGET = 7.0   # seconds; leaves headroom inside the 8 s request budget


def _url_key(url):
    return re.sub(r"[?#].*$", "", (url or "").lower()).rstrip("/")


GDELT_WAIT = 1.5      # seconds to wait for GDELT once the feed scan is done
MIN_COVERAGE = 0.7    # share of the query's weight a story must match (rare words weigh more)


def _tokens(text):
    """Whole-word tokens, stemmed, so "Serbia" never matches "rbi" and "rates" matches "rate"."""
    return {_stem(w) for w in re.findall(r"\w+", (text or "").lower())}


# Words that make a query a question but say nothing about the topic:
# "What is happening with interest rates?" should search for "interest rates".
QUESTION_FILLER = {_stem(w) for w in """happening happen happened happens going tell know explain explained
whats anything something everything currently today right now""".split()}


def query_terms(keyword):
    terms = [_stem(w) for w in re.findall(r"\w+", (keyword or "").lower()) if len(w) > 1]
    content = [t for t in terms if t not in STOPWORDS and t not in QUESTION_FILLER]
    return list(dict.fromkeys(content or terms))   # keep order, drop repeats


def match_stories(pool, keyword):
    """Rank `pool` for `keyword` by whole-word matches, weighting rare words (IDF).

    A story qualifies when the words it contains carry at least MIN_COVERAGE
    of the query's total weight. So "RBI repo rate" needs RBI (rare, heavy)
    and won't return every story that merely mentions a rate.
    """
    terms = query_terms(keyword)
    if not terms:
        return []
    docs = [(a, _tokens(a["title"]), _tokens(a.get("description"))) for a in pool]
    n = len(docs) or 1
    idf = {t: math.log(1 + n / (1 + sum(t in tt or t in td for _, tt, td in docs))) for t in terms}
    total = sum(idf.values())
    scored = []
    for a, tt, td in docs:
        matched = [t for t in terms if t in tt or t in td]
        if sum(idf[t] for t in matched) < MIN_COVERAGE * total:
            continue
        score = sum(idf[t] * (3 if t in tt else 1) for t in matched)
        scored.append((score, a["_ts"], a))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return [a for _, _, a in scored]


# GDELT never answers from Vercel's servers (traced on /api/status: timeouts,
# then a 347 s hang), so it's off there unless GDELT_ENABLED=1; on by default
# elsewhere (local runs, other hosts).
GDELT_ENABLED = os.environ.get("GDELT_ENABLED", "0" if os.environ.get("VERCEL") else "1") == "1"


def search_with_meta(keyword, use_gdelt=None):
    """Search the RSS feeds (usually cached) and, in parallel, the wider world via GDELT.

    Feed matches come first: they carry summaries and power Compare Coverage.
    GDELT adds stories from thousands of other outlets. Everything is merged,
    de-duplicated and clustered, so one event shows as one card with all its
    outlets.

    Returns (results, world) where world is "ok", "pending" (GDELT still
    running; its answer will be cached for the next search) or "off".
    """
    if not query_terms(keyword):
        return [], "off"
    deadline = Deadline(SEARCH_BUDGET)
    world_state, world_items, future = "off", [], None
    if use_gdelt is None:
        use_gdelt = GDELT_ENABLED
    if use_gdelt:
        cached_world = gdelt.cached(keyword)
        if cached_world is not None:
            world_state, world_items = "ok", cached_world
        else:
            future = _pool.submit(gdelt.search, keyword)

    all_feeds = {url: (src, url) for _, feeds in SECTIONS.values() for src, url in feeds}
    pool = fetch_many(list(all_feeds.values()), budget=min(FETCH_BUDGET, max(0.5, deadline.left() - 1.0)))
    hits = match_stories(pool, keyword)

    if future is not None:
        # GDELT is a bonus: never hold the response for it beyond a short grace period.
        try:
            world_items = future.result(timeout=max(0.1, min(GDELT_WAIT, deadline.left() - 0.2)))
            world_state = "ok"
        except gdelt.Unavailable:
            world_state = "off"
        except Exception as exc:  # still running: its answer will fill the cache
            log.info("GDELT not ready for this request: %s", type(exc).__name__)
            world_state = "pending"
    seen = {_url_key(a["url"]) for a in hits} | {(a["source"]["name"], _key(a["title"])) for a in hits}
    for a in world_items:
        if _url_key(a["url"]) in seen or (a["source"]["name"], _key(a["title"])) in seen:
            continue
        a = dict(a)
        a.setdefault("mood", score_article(a["title"], ""))
        hits.append(a)

    hit_urls = {a["url"] for a in hits}
    return _finalize(hits, interleave=False, extra_pool=[a for a in pool if a["url"] not in hit_urls]), world_state


def search(keyword, use_gdelt=None):
    return search_with_meta(keyword, use_gdelt)[0]
