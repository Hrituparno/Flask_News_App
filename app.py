import logging
import os
import time
from collections import defaultdict, deque

from flask import Flask, jsonify, render_template, request

from services import features, llm
from services.demo_data import DEMO_ARTICLES

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:  # python-dotenv is a dev convenience only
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

CATEGORIES = ['general', 'business', 'technology', 'entertainment', 'health', 'science', 'sports']

# ---------------------------------------------------------------------------
# Basic per-IP rate limit for the AI endpoints (protects your Gemini quota).
# It's per serverless instance, so it's a speed bump rather than a wall.
# ---------------------------------------------------------------------------
AI_LIMIT = int(os.environ.get("AI_RATE_LIMIT_PER_MIN", "30"))
_hits = defaultdict(deque)


def _rate_limited():
    ip = (request.headers.get("X-Forwarded-For") or request.remote_addr or "?").split(",")[0].strip()
    now = time.time()
    if len(_hits) > 5000:  # keep memory bounded on long-lived instances
        _hits.clear()
    q = _hits[ip]
    while q and now - q[0] > 60:
        q.popleft()
    if len(q) >= AI_LIMIT:
        return True
    q.append(now)
    return False


def _clean_article(raw):
    """Keep only the fields the AI features use, with sane size caps."""
    if not isinstance(raw, dict):
        return None
    url = str(raw.get("url") or "")[:2000]
    title = str(raw.get("title") or "")[:500]
    if not title:
        return None
    source = raw.get("source") if isinstance(raw.get("source"), dict) else {}
    return {
        "title": title,
        "url": url,
        "source": {"name": str(source.get("name") or "")[:100]},
        "description": str(raw.get("description") or "")[:2000],
        "content": str(raw.get("content") or "")[:4000],
        "demo": bool(raw.get("demo")),
    }


def _bad(msg, code=400):
    return jsonify({"error": msg}), code


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------
@app.route('/', methods=['GET', 'POST'])
def home():
    cat = request.args.get('category', 'general')
    if cat not in CATEGORIES:
        cat = 'general'
    try:
        page = max(1, int(request.args.get('page', 1)))
    except ValueError:
        page = 1
    is_ajax = request.args.get('ajax') == '1'

    try:
        if newsapi is None:
            raise RuntimeError("NEWSAPI_KEY not configured")
        if request.method == 'POST':
            kw = request.form.get('keyword', '').strip()[:200]
            res = newsapi.get_everything(q=kw, language='en', page_size=20, page=page)
            heading = f"Results for “{kw}”"
        else:
            res = newsapi.get_top_headlines(category=cat, language='en', country='us', page_size=20, page=page)
            heading = cat.capitalize()
        arts = [a for a in res.get('articles', []) if a.get('title') and a.get('title') != '[Removed]']
    except Exception as e:
        # NewsAPI's free tier blocks cloud IPs, so deployed builds land here.
        log.info("News API unavailable, using demo data: %s", e)
        arts = DEMO_ARTICLES if page == 1 else []
        heading = "Top Stories (Demo Mode)" if request.method == 'GET' else "Results (Demo Mode)"

    if is_ajax:
        return {"articles": arts, "heading": heading}

    return render_template('home.html',
                           title=heading,
                           heading=heading,
                           articles=arts,
                           categories=CATEGORIES,
                           ai_enabled=llm.is_configured(),
                           current_category=cat if request.method == 'GET' else None)


@app.route('/bookmarks')
def bookmarks():
    return render_template('home.html',
                           title="Bookmarked Stories",
                           heading="Your Saved Stories",
                           articles=[],
                           categories=CATEGORIES,
                           ai_enabled=llm.is_configured(),
                           current_category=None)


# ---------------------------------------------------------------------------
# AI endpoints
# ---------------------------------------------------------------------------
@app.route('/summarize', methods=['POST'])
@app.route('/api/summarize', methods=['POST'])
def summarize():
    if _rate_limited():
        return _bad("Too many requests. Take a breath and try again in a minute.", 429)
    data = request.get_json(silent=True) or {}
    article = _clean_article(data.get('article') or data)
    if not article:
        return _bad("Missing article")
    return jsonify(features.summarize(article))


@app.route('/api/analyze', methods=['POST'])
def analyze():
    if _rate_limited():
        return _bad("Too many requests. Take a breath and try again in a minute.", 429)
    data = request.get_json(silent=True) or {}
    article = _clean_article(data.get('article'))
    if not article:
        return _bad("Missing article")
    return jsonify(features.analyze(article))


@app.route('/api/briefing', methods=['POST'])
def briefing():
    if _rate_limited():
        return _bad("Too many requests. Take a breath and try again in a minute.", 429)
    data = request.get_json(silent=True) or {}
    raw = data.get('articles') or []
    if not isinstance(raw, list):
        return _bad("articles must be a list")
    articles = [a for a in (_clean_article(r) for r in raw[:8]) if a]
    if not articles:
        return _bad("No articles to brief")
    return jsonify(features.briefing(articles))


@app.route('/api/ask', methods=['POST'])
def ask():
    if _rate_limited():
        return _bad("Too many requests. Take a breath and try again in a minute.", 429)
    data = request.get_json(silent=True) or {}
    article = _clean_article(data.get('article'))
    question = str(data.get('question') or '').strip()[:500]
    history = data.get('history') if isinstance(data.get('history'), list) else []
    if not article or not question:
        return _bad("Missing article or question")
    return jsonify(features.ask(article, question, history))


@app.route('/api/status')
def status():
    return {"ai": llm.is_configured(), "model": llm.model_name(), "news": newsapi is not None}


if __name__ == '__main__':
    app.run(debug=True)
