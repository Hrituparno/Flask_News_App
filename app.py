import json
from datetime import datetime
import logging
import os
import re
import time
from collections import defaultdict, deque

from flask import Flask, jsonify, make_response, redirect, render_template, request, url_for
from werkzeug.middleware.proxy_fix import ProxyFix

from services import archive, extract, features, follow, glossary, lens, llm, news, og, quiz, story
from services.demo_data import DEMO_ARTICLES
from services.mood import score_article, summarize_mood

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:  # python-dotenv is a local-dev convenience only
    pass


logging.basicConfig(level=logging.INFO)
log = logging.getLogger("newsflash")

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1)

PAGE_SIZE = 20

# Browsers re-check after 2 min; Vercel's CDN serves one shared copy for 15 min
# and keeps serving it for up to an hour while it refreshes in the background.
FEED_CACHE = "public, max-age=120, s-maxage=900, stale-while-revalidate=3600"
SEARCH_PARTIAL_CACHE = "public, max-age=30, s-maxage=60"

# ---------------------------------------------------------------------------
# Per-IP rate limit on the AI endpoints (protects the free quota).
# Per serverless instance, so it's a speed bump rather than a wall.
# ---------------------------------------------------------------------------
AI_LIMIT = int(os.environ.get("AI_RATE_LIMIT_PER_MIN", "20"))
IMAGE_LIMIT = 120  # image lookups are cheap and CDN-cached; keep them off the AI budget
_hits = defaultdict(deque)


def _rate_limited(bucket="ai", limit=None):
    limit = AI_LIMIT if limit is None else limit
    ip = (request.headers.get("X-Forwarded-For") or request.remote_addr or "?").split(",")[0].strip()
    now = time.time()
    if len(_hits) > 5000:
        _hits.clear()
    q = _hits[(bucket, ip)]
    while q and now - q[0] > 60:
        q.popleft()
    if len(q) >= limit:
        return True
    q.append(now)
    return False


def _clean_article(raw):
    """Keep only the fields the AI features use, with size caps."""
    if not isinstance(raw, dict):
        return None
    title = str(raw.get("title") or "")[:500]
    if not title:
        return None
    source = raw.get("source") if isinstance(raw.get("source"), dict) else {}
    return {
        "title": title,
        "url": str(raw.get("url") or "")[:2000],
        "source": {"name": str(source.get("name") or "")[:100]},
        "description": str(raw.get("description") or "")[:2000],
        "content": str(raw.get("content") or "")[:4000],
        "demo": bool(raw.get("demo")),
        # Other outlets' versions (Compare Coverage) feed the no-AI "other side".
        "coverage": [
            {"source": {"name": str((c.get("source") or {}).get("name") or "")[:100]},
             "title": str(c.get("title") or "")[:300], "description": str(c.get("description") or "")[:600]}
            for c in (raw.get("coverage") if isinstance(raw.get("coverage"), list) else [])[:5]
            if isinstance(c, dict) and c.get("title")
        ],
    }


def _bad(msg, code=400):
    return jsonify({"error": msg}), code


def _too_many():
    return _bad("You're going fast! Give it a minute so we stay inside the free AI quota.", 429)


# ---------------------------------------------------------------------------
# News sourcing: publisher RSS (keyless, real-time) for sections; RSS + GDELT
# for search. If every feed is down, the last cached copy is served, and the
# built-in demo stories are the final fallback.
# ---------------------------------------------------------------------------
def _with_mood(articles):
    for a in articles:
        a.setdefault("mood", score_article(a.get("title"), a.get("description")))
    return articles


def load_section(section):
    data = news.get_section(section)
    if data["articles"] or section == news.BLINDSPOTS:   # no blindspots today is an answer, not an outage
        return data["articles"], data["label"], False
    return _with_mood([dict(a) for a in DEMO_ARTICLES]), "Top Stories (Demo Mode)", True


def load_search(keyword):
    return news.search_with_meta(keyword)


def _page(articles, page):
    start = (page - 1) * PAGE_SIZE
    return articles[start:start + PAGE_SIZE], start + PAGE_SIZE < len(articles)


def _int(value, default=1):
    try:
        return max(1, int(value))
    except (TypeError, ValueError):
        return default


def _nav_context(current):
    return {
        "topics": [(k, news.SECTIONS[k][0]) for k in news.TOPICS[:1]]
        + [(news.BLINDSPOTS, news.BLINDSPOTS_LABEL)]
        + [(k, news.SECTIONS[k][0]) for k in news.TOPICS[1:]],
        "regions": [(k, news.SECTIONS[k][0]) for k in news.REGIONS],
        "current_category": current,
        "ai_enabled": llm.is_configured(),
    }


# ---------------------------------------------------------------------------
# Pages & feed JSON
# ---------------------------------------------------------------------------
@app.route('/', methods=['GET', 'POST'])
def home():
    is_ajax = request.args.get('ajax') == '1'
    page = _int(request.args.get('page'))

    if request.method == 'POST':  # legacy search form
        keyword = (request.form.get('keyword') or '').strip()[:200]
        return search_view(keyword, page, is_ajax)
    if (request.args.get('q') or '').strip():      # a shareable search link (/?q=repo+rate)
        return search_view(request.args['q'].strip()[:200], page, is_ajax)

    section = news.resolve(request.args.get('category', 'top'))
    articles, heading, demo = load_section(section)
    items, has_more = _page(articles, page)
    payload = {"articles": items, "heading": heading, "has_more": has_more,
               "mood": summarize_mood(articles), "section": section, "demo": demo}
    if section == news.BLINDSPOTS:
        payload["note"] = news.BLINDSPOTS_NOTE

    if is_ajax:
        resp = jsonify(payload)
    else:
        resp = app.make_response(render_template('home.html', title=heading, heading=heading,
                                                 initial=payload, **_nav_context(section)))
    if not demo:
        resp.headers["Cache-Control"] = FEED_CACHE
    return resp


@app.route('/api/search')
def api_search():
    keyword = (request.args.get('q') or '').strip()[:200]
    return search_view(keyword, _int(request.args.get('page')), True)


def search_view(keyword, page, is_ajax):
    if not keyword:
        return _bad("Missing search term")
    results, world = load_search(keyword)
    live_urls = {a["url"] for a in results} | {c["url"] for a in results for c in a.get("coverage") or []}
    past = archive.search(keyword, exclude_urls=live_urls) or []   # None (no archive) -> nothing extra
    for a in past:
        a.setdefault("mood", score_article(a.get("title"), a.get("description")))
        a["slug"] = story.slug(a["title"])
    results = results + past
    items, has_more = _page(results, page)
    outlets = {a["source"]["name"] for a in results} | {
        c["source"]["name"] for a in results for c in a.get("coverage") or []}
    from_world = sum(1 for a in results if a.get("via") == "gdelt") + sum(
        1 for a in results for c in a.get("coverage") or [] if c.get("via") == "gdelt")
    stories = f"{len(results)} {'story' if len(results) == 1 else 'stories'}"
    sources = f"{len(outlets)} {'outlet' if len(outlets) == 1 else 'outlets'}"
    note = (f"{stories} from {sources}"
            + (f" · {len(past)} from the past {archive.RETENTION_DAYS} days" if past else "")
            + (f" · {from_world} found worldwide via GDELT" if from_world else "")
            ) if results else ""
    payload = {"articles": items, "heading": f"Results for “{keyword}”", "has_more": has_more,
               "mood": summarize_mood(results), "section": None, "demo": False, "note": note, "world": world}
    if is_ajax:
        resp = jsonify(payload)
    else:
        resp = app.make_response(render_template('home.html', title=payload["heading"], heading=payload["heading"],
                                                 initial=payload, **_nav_context(None)))
    # Partial results (GDELT still running) get a short CDN life so the
    # enriched answer replaces them within a minute instead of 15.
    resp.headers["Cache-Control"] = SEARCH_PARTIAL_CACHE if world == "pending" else FEED_CACHE
    return resp


@app.route('/bookmarks')
def bookmarks():
    payload = {"articles": [], "heading": "Your Saved Stories", "has_more": False,
               "mood": summarize_mood([]), "section": None, "demo": False, "view": "bookmarks"}
    return render_template('home.html', title="Saved Stories", heading=payload["heading"],
                           initial=payload, **_nav_context(None))


# ---------------------------------------------------------------------------
# AI endpoints
# ---------------------------------------------------------------------------
@app.route('/api/analyze', methods=['POST'])
def analyze():
    if _rate_limited():
        return _too_many()
    data = request.get_json(silent=True) or {}
    article = _clean_article(data.get('article'))
    if not article:
        return _bad("Missing article")
    return jsonify(features.analyze(article))


@app.route('/summarize', methods=['POST'])
@app.route('/api/summarize', methods=['POST'])
def summarize():
    """Backwards-compatible: the summary now comes from the single analyze call."""
    if _rate_limited():
        return _too_many()
    data = request.get_json(silent=True) or {}
    article = _clean_article(data.get('article') or data)
    if not article:
        return _bad("Missing article")
    result = features.analyze(article)
    return jsonify({"summary": " ".join(result["summary"]), "mode": result["mode"]})


@app.route('/api/ask', methods=['POST'])
def ask():
    if _rate_limited():
        return _too_many()
    data = request.get_json(silent=True) or {}
    article = _clean_article(data.get('article'))
    question = str(data.get('question') or '').strip()[:500]
    history = data.get('history') if isinstance(data.get('history'), list) else []
    if not article or not question:
        return _bad("Missing article or question")
    return jsonify(features.ask(article, question, history))


# ---------------------------------------------------------------------------
# Offline reading list support
# ---------------------------------------------------------------------------
READER_CACHE_HIT = "public, max-age=3600, s-maxage=86400, stale-while-revalidate=604800"
READER_CACHE_MISS = "public, max-age=60, s-maxage=600"


@app.route('/api/article')
def api_article():
    """Clean full text of one story for the reading list. No AI involved.

    GET so Vercel's CDN can share one extraction between every reader who
    saves the same story. Only fetches publisher pages we list or have served.
    """
    url = (request.args.get('url') or '').strip()[:2000]
    if not url.startswith(('https://', 'http://')):
        return _bad("Missing or invalid url")
    if not news.is_known_article(url):
        return _bad("Only stories from NewsFlash feeds can be saved for offline reading.", 403)
    text = extract.fetch_full_text(url, cap=6.0)  # well inside the 8 s budget
    paragraphs = [p.strip() for p in (text or "").split("\n") if len(p.strip()) > 1]
    resp = jsonify({"url": url, "text": text, "paragraphs": paragraphs, "chars": len(text or "")})
    resp.headers["Cache-Control"] = READER_CACHE_HIT if text else READER_CACHE_MISS
    return resp


IMAGE_CACHE_HIT = "public, max-age=86400, s-maxage=86400, stale-while-revalidate=604800"
IMAGE_CACHE_MISS = "public, max-age=3600, s-maxage=21600"


@app.route('/api/image')
def api_image():
    """Lead photo for a story whose feed had none (og:image). No AI.

    Cards ask for this only when they scroll into view; Vercel's CDN shares
    each answer with every reader for a day.
    """
    url = (request.args.get('url') or '').strip()[:2000]
    if not url.startswith(('https://', 'http://')):
        return _bad("Missing or invalid url")
    if not news.is_known_article(url):
        return _bad("Unknown story", 403)
    if _rate_limited("image", IMAGE_LIMIT):
        return _bad("Too many image lookups", 429)
    image = og.lead_image(url)
    resp = jsonify({"url": url, "image": image})
    resp.headers["Cache-Control"] = IMAGE_CACHE_HIT if image else IMAGE_CACHE_MISS
    return resp


# ---------------------------------------------------------------------------
# Security headers
# ---------------------------------------------------------------------------
def _inline_script_hashes():
    """sha256 of each inline <script> in base.html (the dark-mode boot lines),
    so the Content Security Policy can allow exactly those and nothing else."""
    import base64
    import hashlib
    path = os.path.join(app.root_path, "templates", "base.html")
    with open(path, encoding="utf-8") as f:
        html = f.read()
    hashes = []
    for attrs, body in re.findall(r"<script([^>]*)>(.*?)</script>", html, flags=re.S):
        if "src=" in attrs or "application/json" in attrs:
            continue
        digest = base64.b64encode(hashlib.sha256(body.encode("utf-8")).digest()).decode()
        hashes.append(f"'sha256-{digest}'")
    return hashes


CDN = "https://cdn.jsdelivr.net"
CSP = "; ".join([
    "default-src 'self'",
    # Bootstrap and Transformers.js come from jsdelivr; WebAssembly runs the on-device model
    f"script-src 'self' {CDN} 'wasm-unsafe-eval' " + " ".join(_inline_script_hashes()),
    f"style-src 'self' 'unsafe-inline' {CDN} https://fonts.googleapis.com",
    "font-src 'self' data: https://fonts.gstatic.com",
    "img-src 'self' data: blob: https:",                       # news photos come from many publishers
    f"connect-src 'self' {CDN} https://huggingface.co https://*.huggingface.co https://*.hf.co",
    "worker-src 'self' blob:",
    "manifest-src 'self'",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
    "report-uri /api/csp-report",
])
# Report-only until real browsers confirm nothing legitimate is blocked; then CSP_MODE=enforce.
CSP_HEADER = ("Content-Security-Policy" if os.environ.get("CSP_MODE") == "enforce"
              else "Content-Security-Policy-Report-Only")


@app.after_request
def _security_headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    resp.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
    if resp.mimetype == "text/html":
        resp.headers.setdefault(CSP_HEADER, CSP)
        resp.headers.setdefault("X-Frame-Options", "DENY")
    return resp


@app.route('/api/csp-report', methods=['POST'])
def csp_report():
    """Browsers post policy violations here; they land in the runtime logs."""
    if _rate_limited("csp", 60):
        return "", 204
    report = (request.get_json(silent=True, force=True) or {}).get("csp-report") or {}
    log.warning("CSP %s blocked %s on %s", str(report.get("violated-directive", "?"))[:80],
                str(report.get("blocked-uri", "?"))[:160], str(report.get("document-uri", "?"))[:120])
    return "", 204


# Every deploy stamps its commit into asset URLs (/static/js/core.js?v=1a2b3c4d)
# and into the service worker's cache name. The CDN can then cache static files
# for a year, and returning readers never mix one release's HTML with another's JS.
ASSET_VERSION = re.sub(r"[^0-9a-zA-Z]", "", os.environ.get("VERCEL_GIT_COMMIT_SHA") or "dev")[:8] or "dev"


@app.context_processor
def _asset_helper():
    return {"asset": lambda filename: url_for('static', filename=filename, v=ASSET_VERSION)}


@app.route('/manifest.webmanifest')
def manifest():
    """Makes the app installable ('Add to Home screen'); icon URLs carry the release version."""
    asset = _asset_helper()["asset"]
    data = {
        "name": "NewsFlash X", "short_name": "NewsFlash",
        "description": "Free world and India news: compare coverage, check numbers, ask with on-device AI.",
        "start_url": "/", "scope": "/", "display": "standalone",
        "background_color": "#f5f7fa", "theme_color": "#12203a",
        "icons": [
            {"src": asset("img/icon-192.png"), "sizes": "192x192", "type": "image/png"},
            {"src": asset("img/icon-512.png"), "sizes": "512x512", "type": "image/png"},
            {"src": asset("img/icon-maskable-512.png"), "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ],
    }
    resp = app.response_class(json.dumps(data), mimetype="application/manifest+json")
    resp.headers["Cache-Control"] = "public, max-age=3600"
    return resp


@app.route('/sw.js')
def service_worker():
    """Served from the site root so it can control every page (offline Saved tab)."""
    with open(os.path.join(app.static_folder, 'sw.js'), encoding='utf-8') as f:
        code = f.read().replace('__ASSET_VERSION__', ASSET_VERSION)
    resp = app.response_class(code, mimetype='application/javascript')
    resp.headers["Cache-Control"] = "no-cache"
    resp.headers["Service-Worker-Allowed"] = "/"
    return resp


# ---------------------------------------------------------------------------
# Shareable story pages (services/story.py, services/story_image.py)
# ---------------------------------------------------------------------------
@app.template_filter('ist')
def _ist(iso):
    """'2026-12-13T01:46:46Z' -> '13 Dec, 7:16 am IST' (pages are read in India)."""
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(quiz.IST)
    except (AttributeError, ValueError):
        return ""
    return f"{dt.day} {dt:%b}, {dt.hour % 12 or 12}:{dt:%M} {'am' if dt.hour < 12 else 'pm'} IST"


@app.template_filter('safe_url')
def _safe_url(url):
    """Only web links in href/src: a feed can't slip in a javascript: URL."""
    return url if isinstance(url, str) and re.match(r"^https?://", url, re.I) else "#"


@app.template_filter('origin')
def _origin(source_name):
    """'india', 'world' or None: colours each report like the coverage bar."""
    return lens.origin(source_name)


STORY_CACHE = "public, max-age=300, s-maxage=900, stale-while-revalidate=3600"
STORY_IMAGE_CACHE = "public, max-age=3600, s-maxage=86400"


@app.route('/story/<sid>')
@app.route('/story/<sid>/<slug>')
def story_page(sid, slug=""):
    found = story.find(sid)
    if found is None and story.is_id(sid):
        found = archive.find_story(sid)        # left the feeds, but the archive keeps 30 days
    if found is None:
        # Not in the archive either: the slug's words may still find the same event today.
        match = story.best_match(slug) if slug else None
        if match is not None:
            return redirect(story.path(match), code=302)
        words = story.search_words(slug)
        resp = make_response(render_template('story_missing.html', title="Story not found", words=words,
                                             **_nav_context(None)), 404)
        resp.headers["Cache-Control"] = "public, max-age=60"
        resp.headers["X-Robots-Tag"] = "noindex"
        return resp
    data = story.view(found)
    events = found.get("timeline")
    if events is None and not found.get("archived"):
        events = archive.story_timeline(sid)
    data["timeline"] = events if events and story.worth_a_timeline(events) else None
    data["archived"] = bool(found.get("archived"))
    data["last_seen"] = found.get("lastSeen")
    data["canonical"] = story.path(found)
    data["image"] = f"{data['canonical'].rsplit('/', 1)[0]}/image.png?v={found.get('sources_count', 1)}"
    initial = {"view": "story", "article": found}
    resp = make_response(render_template('story.html', title=found["title"], initial=initial,
                                         **data, **_nav_context(None)))
    resp.headers["Cache-Control"] = STORY_CACHE
    return resp


@app.route('/story/<sid>/image.png')
def story_image_png(sid):
    found = story.find(sid) or (archive.find_story(sid) if story.is_id(sid) else None)
    if found is None:
        return redirect(url_for('static', filename='img/og-image.png', v=ASSET_VERSION), code=302)
    from services import story_image   # Pillow loads only for preview images
    resp = make_response(story_image.render(found))
    resp.headers["Content-Type"] = "image/png"
    resp.headers["Cache-Control"] = STORY_IMAGE_CACHE
    return resp


# ---------------------------------------------------------------------------
# Current Affairs: daily quiz + glossary (services/quiz.py, services/glossary.py)
# ---------------------------------------------------------------------------
# The quiz is rebuilt from the feeds at most every 30 minutes at the CDN; the
# questions are seeded by the Indian date, so everyone gets the same ones.
QUIZ_CACHE = "public, max-age=300, s-maxage=1800, stale-while-revalidate=600"


@app.route('/current-affairs')
def current_affairs():
    return render_template('current_affairs.html', title="Current Affairs",
                           today=quiz.today_ist(), terms=len(glossary.GLOSSARY),
                           **_nav_context("current-affairs"))


@app.route('/api/quiz')
def api_quiz():
    data = quiz.build(news.corpus())
    resp = jsonify(data)
    resp.headers["Cache-Control"] = QUIZ_CACHE if data["count"] else "public, max-age=60"
    return resp


@app.route('/api/glossary')
def api_glossary():
    resp = jsonify({"terms": glossary.as_json(), "count": len(glossary.GLOSSARY)})
    # Changes only with a deploy, and the page asks for it with ?v=<release>.
    resp.headers["Cache-Control"] = "public, max-age=86400" if request.args.get("v") else "public, max-age=3600"
    return resp


@app.route('/api/corpus')
def api_corpus():
    """Today's stories for on-device semantic search. The model runs in the
    reader's browser; the server only hands over the text (CDN-cached)."""
    stories = news.corpus()
    resp = jsonify({"stories": stories, "count": len(stories)})
    resp.headers["Cache-Control"] = FEED_CACHE
    return resp


@app.route('/api/follow/check', methods=['POST'])
def api_follow_check():
    """What's new for the reader's followed stories. The list lives in their
    browser; this endpoint is stateless and only reads cached feeds."""
    body = request.get_json(silent=True) or {}
    raw = body.get("stories") if isinstance(body.get("stories"), list) else []
    follows = []
    for s in raw[:follow.MAX_FOLLOWS]:
        if not isinstance(s, dict) or not s.get("title"):
            continue
        figures = s.get("figures") if isinstance(s.get("figures"), dict) else {}
        follows.append({
            "id": str(s.get("id") or "")[:64],
            "title": str(s["title"])[:300],
            "description": str(s.get("description") or "")[:600],
            "seen": [str(u)[:2000] for u in (s.get("seen") if isinstance(s.get("seen"), list) else [])[:300]],
            "figures": {str(k)[:20]: {"value": float(v.get("value", 0)), "figure": str(v.get("figure", ""))[:40]}
                        for k, v in list(figures.items())[:12] if isinstance(v, dict)
                        and isinstance(v.get("value"), (int, float))},
        })
    if not follows:
        return _bad("Nothing to check.")
    if _rate_limited("follow", 30):
        return _bad("Too many checks. Try again in a minute.", 429)
    seen = [u for f in follows for u in f["seen"]]
    by_url = archive.follow_members(seen) or {}             # None (no archive) -> live feeds only
    archived = {f["id"]: [a for u in f["seen"] for a in by_url.get(u, [])] for f in follows}
    return jsonify({"stories": follow.check(follows, news.fetch_all_feeds(), archived=archived)})


@app.route('/api/archive/snapshot', methods=['POST'])
def archive_snapshot():
    """Run a snapshot here on Vercel, where every feed answers. Called by the
    signed GitHub Action (scripts/snapshot.py --via); anyone else gets 403."""
    if not archive.signature_ok(request.headers.get("X-Snapshot-Time"), request.headers.get("X-Snapshot-Signature")):
        return jsonify({"ok": False, "error": "forbidden"}), 403
    result = archive.run_snapshot(budget=20.0)
    resp = jsonify(result)
    resp.headers["Cache-Control"] = "no-store"
    return resp, (200 if result.get("ok") else 502)


@app.route('/api/archive/refresh', methods=['POST'])
def archive_refresh():
    """Browsers call this after the page loads; it snapshots at most once an hour."""
    resp = jsonify(archive.refresh_if_stale())
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route('/api/status')
def status():
    # ?check=1 fetches every feed first (each is cached for 15 min), so the
    # report covers all of them rather than only those this instance has used.
    extra = {}
    if archive.enabled():
        extra["archive"] = archive.status() or {"error": "unreachable"}
    if request.args.get("check") == "1":
        news.fetch_all_feeds()
        corpus = news.corpus()   # what /api/corpus sends phones before the first on-device search
        extra["corpus"] = {"stories": len(corpus), "kb": round(len(json.dumps(corpus)) / 1024)}
    return {"ai": llm.is_configured(), "providers": llm.providers(), "model": llm.model_name(),
            "news": "rss+gdelt" if news.GDELT_ENABLED else "rss", "sections": list(news.SECTIONS),
            "gdelt": {**news.gdelt.health, "enabled": news.GDELT_ENABLED},
            "feeds": news.feeds_report(), **extra}


if __name__ == '__main__':
    app.run(debug=True)
