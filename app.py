import logging
import os
import time
from collections import defaultdict, deque

from flask import Flask, jsonify, render_template, request

from services import features, llm, news
from services.demo_data import DEMO_ARTICLES
from services.mood import score_article, summarize_mood

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:  # python-dotenv is a local-dev convenience only
    pass

try:
    from newsapi import NewsApiClient
except ImportError:  # pragma: no cover
    NewsApiClient = None

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("newsflash")

app = Flask(__name__)

NEWSAPI_KEY = os.environ.get("NEWSAPI_KEY")
newsapi = NewsApiClient(api_key=NEWSAPI_KEY) if (NEWSAPI_KEY and NewsApiClient) else None
PAGE_SIZE = 20

# Browsers re-check after 2 min; Vercel's CDN serves one shared copy for 15 min
# and keeps serving it for up to an hour while it refreshes in the background.
FEED_CACHE = "public, max-age=120, s-maxage=900, stale-while-revalidate=3600"

# ---------------------------------------------------------------------------
# Per-IP rate limit on the AI endpoints (protects the free quota).
# Per serverless instance, so it's a speed bump rather than a wall.
# ---------------------------------------------------------------------------
AI_LIMIT = int(os.environ.get("AI_RATE_LIMIT_PER_MIN", "20"))
_hits = defaultdict(deque)


def _rate_limited():
    ip = (request.headers.get("X-Forwarded-For") or request.remote_addr or "?").split(",")[0].strip()
    now = time.time()
    if len(_hits) > 5000:
        _hits.clear()
    q = _hits[ip]
    while q and now - q[0] > 60:
        q.popleft()
    if len(q) >= AI_LIMIT:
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
    }


def _bad(msg, code=400):
    return jsonify({"error": msg}), code


def _too_many():
    return _bad("You're going fast! Give it a minute so we stay inside the free AI quota.", 429)


# ---------------------------------------------------------------------------
# News sourcing: RSS first, NewsAPI as an optional backup, demo as last resort
# ---------------------------------------------------------------------------
def _with_mood(articles):
    for a in articles:
        a.setdefault("mood", score_article(a.get("title"), a.get("description")))
    return articles


def _newsapi_section(section):
    if not newsapi:
        return []
    cat = {"top": "general", "culture": "entertainment"}.get(section, section)
    if cat not in ("general", "business", "technology", "science", "health", "entertainment", "sports"):
        return []
    try:
        res = newsapi.get_top_headlines(category=cat, language="en", page_size=60)
        return [a for a in res.get("articles", []) if a.get("title") and a["title"] != "[Removed]"]
    except Exception as exc:
        log.info("NewsAPI unavailable: %s", exc)
        return []


def load_section(section):
    data = news.get_section(section)
    if data["articles"]:
        return data["articles"], data["label"], False
    backup = _with_mood(_newsapi_section(data["section"]))
    if backup:
        return backup, data["label"], False
    return _with_mood([dict(a) for a in DEMO_ARTICLES]), "Top Stories (Demo Mode)", True


def load_search(keyword):
    results = news.search(keyword)
    if not results and newsapi:
        try:
            res = newsapi.get_everything(q=keyword, language="en", page_size=40)
            results = _with_mood([a for a in res.get("articles", []) if a.get("title")])
        except Exception as exc:
            log.info("NewsAPI search unavailable: %s", exc)
    return results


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
        "topics": [(k, news.SECTIONS[k][0]) for k in news.TOPICS],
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

    section = news.resolve(request.args.get('category', 'top'))
    articles, heading, demo = load_section(section)
    items, has_more = _page(articles, page)
    payload = {"articles": items, "heading": heading, "has_more": has_more,
               "mood": summarize_mood(articles), "section": section, "demo": demo}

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
    results = load_search(keyword)
    items, has_more = _page(results, page)
    payload = {"articles": items, "heading": f"Results for “{keyword}”", "has_more": has_more,
               "mood": summarize_mood(results), "section": None, "demo": False}
    if is_ajax:
        resp = jsonify(payload)
    else:
        resp = app.make_response(render_template('home.html', title=payload["heading"], heading=payload["heading"],
                                                 initial=payload, **_nav_context(None)))
    resp.headers["Cache-Control"] = FEED_CACHE
    return resp


@app.route('/bookmarks')
def bookmarks():
    payload = {"articles": [], "heading": "Your Saved Stories", "has_more": False,
               "mood": summarize_mood([]), "section": None, "demo": False}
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


@app.route('/api/status')
def status():
    return {"ai": llm.is_configured(), "providers": llm.providers(), "model": llm.model_name(),
            "newsapi": newsapi is not None, "sections": list(news.SECTIONS)}


if __name__ == '__main__':
    app.run(debug=True)
