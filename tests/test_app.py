import time

import pytest

import app as app_module
from services import extract, features, llm, mood, news
from services.http import Deadline

ARTICLE = {
    "title": "City council approves new bike lanes downtown",
    "url": "https://example.com/bike-lanes",
    "source": {"name": "Example Times"},
    "description": "The council voted 7-2 to add 12 km of protected lanes. Businesses are split on the plan.",
    "content": "Supporters said the lanes will cut crashes. Some shop owners said parking losses will hurt sales.",
}

BBC_RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss xmlns:media="http://search.yahoo.com/mrss/" version="2.0"><channel><title>BBC News</title>
<item><title><![CDATA[Scientists discover breakthrough battery that charges in minutes]]></title>
<description><![CDATA[Researchers say the <b>solid-state</b> design could cut costs &amp; help renewable storage.]]></description>
<link>https://www.bbc.com/news/articles/a1</link><pubDate>Fri, 11 Dec 2026 09:00:00 GMT</pubDate>
<media:thumbnail width="240" height="135" url="https://ichef.bbci.co.uk/ace/standard/240/cpsprodpb/abc/live/x.jpg"/></item>
<item><title>Missile attack kills 12 as war escalates</title>
<description>The death toll is expected to rise.</description>
<link>https://www.bbc.com/news/articles/a2</link><pubDate>Fri, 11 Dec 2026 10:00:00 GMT</pubDate></item>
<item><title>Council publishes annual budget</title><description>Spending plans for next year.</description>
<link>https://www.bbc.com/news/articles/a3</link><pubDate>Fri, 11 Dec 2026 08:00:00 GMT</pubDate></item>
<item><title>Bad link item</title><link>javascript:alert(1)</link></item>
</channel></rss>"""

GUARDIAN_RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss xmlns:media="http://search.yahoo.com/mrss/" version="2.0"><channel><title>The Guardian</title>
<item><title>Missile attack kills 12 as war escalates</title><description>Same story, other outlet.</description>
<link>https://www.theguardian.com/world/1</link><pubDate>Fri, 11 Dec 2026 10:05:00 GMT</pubDate></item>
<item><title>Volunteers restore coral reef in record time</title><description>A community project celebrates progress.</description>
<link>https://www.theguardian.com/world/2</link><pubDate>Fri, 11 Dec 2026 09:30:00 GMT</pubDate>
<media:content width="140" url="https://i.guim.co.uk/small.jpg"/><media:content width="460" url="https://i.guim.co.uk/big.jpg"/></item>
</channel></rss>"""

DW_RDF = b"""<?xml version="1.0" encoding="UTF-8"?>
<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" xmlns="http://purl.org/rss/1.0/" xmlns:dc="http://purl.org/dc/elements/1.1/">
<channel rdf:about="https://www.dw.com"><title>DW</title></channel>
<item rdf:about="https://www.dw.com/en/a-1"><title>EU leaders agree climate deal</title>
<link>https://www.dw.com/en/a-1</link><description>Talks in Brussels ended late.</description><dc:date>2026-12-11T07:00:00Z</dc:date></item>
</rdf:RDF>"""

FIXTURES = {"BBC News": BBC_RSS, "The Guardian": GUARDIAN_RSS, "DW": DW_RDF}


@pytest.fixture(autouse=True)
def isolate(monkeypatch):
    news._cache.clear()
    features._cache.clear()
    app_module._hits.clear()
    monkeypatch.setattr(extract, "fetch_full_text", lambda url, deadline=None: None)
    for var in ("GROQ_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(app_module, "newsapi", None)


@pytest.fixture
def feeds(monkeypatch):
    """Serve fixture XML instead of the network; count fetches per URL."""
    calls = {}

    def fake_fetch(url, source):
        calls[url] = calls.get(url, 0) + 1
        items = news.parse_feed(FIXTURES.get(source, b"<rss/>"), source)
        with news._lock:
            news._cache[url] = (time.time(), items)
        return items

    monkeypatch.setattr(news, "_fetch", fake_fetch)
    return calls


@pytest.fixture
def client():
    app_module.app.config["TESTING"] = True
    return app_module.app.test_client()


@pytest.fixture
def fake_llm(monkeypatch):
    calls = []
    monkeypatch.setenv("GROQ_API_KEY", "test")

    def gen_json(system, prompt, schema=None, deadline=None):
        calls.append(("json", system, prompt))
        return {
            "summary": ["One.", "Two.", "Three.", "Four."], "clickbait": "high", "clickbait_reason": "Teaser.",
            "signals": ["voted 7-2"], "tone": "Objective", "framing": "Straight.", "other_side": ["a", "b", "c", "d"],
            "missing_context": ["x"], "confidence": 140,
        }, "groq", "openai/gpt-oss-120b"

    def gen_text(system, turns, deadline=None):
        calls.append(("text", system, turns))
        return "Answer from the article.", "groq", "openai/gpt-oss-120b"

    monkeypatch.setattr(llm, "generate_json", gen_json)
    monkeypatch.setattr(llm, "generate_text", gen_text)
    return calls


# ------------------------------------------------------------------ RSS parsing
def test_parse_bbc_feed():
    items = news.parse_feed(BBC_RSS, "BBC News")
    assert len(items) == 3  # javascript: link dropped
    first = items[0]
    assert first["title"].startswith("Scientists discover")
    assert "<b>" not in first["description"] and "&amp;" not in first["description"]
    assert first["urlToImage"] == "https://ichef.bbci.co.uk/ace/standard/800/cpsprodpb/abc/live/x.jpg"
    assert first["publishedAt"] == "2026-12-11T09:00:00Z"
    assert first["mood"]["label"] == "constructive"
    assert items[1]["mood"]["label"] == "heavy"


def test_parse_guardian_picks_largest_image_and_dw_rdf():
    g = news.parse_feed(GUARDIAN_RSS, "The Guardian")
    assert g[1]["urlToImage"] == "https://i.guim.co.uk/big.jpg"
    d = news.parse_feed(DW_RDF, "DW")
    assert d[0]["title"] == "EU leaders agree climate deal" and d[0]["publishedAt"] == "2026-12-11T07:00:00Z"


def test_section_dedupes_interleaves_and_caches(feeds):
    data = news.get_section("top")
    titles = [a["title"] for a in data["articles"]]
    assert titles.count("Missile attack kills 12 as war escalates") == 1
    assert len({a["source"]["name"] for a in data["articles"][:3]}) >= 2  # sources rotate
    assert data["mood"]["total"] == len(data["articles"])
    before = sum(feeds.values())
    news.get_section("top")
    assert sum(feeds.values()) == before  # 15-minute per-feed cache hit


def test_slow_feed_does_not_block(monkeypatch):
    def slow(url, source):
        time.sleep(1.0)
        return []
    monkeypatch.setattr(news, "_fetch", slow)
    t = time.time()
    assert news.fetch_many([("X", "https://slow.example/rss")], budget=0.2) == []
    assert time.time() - t < 0.6


def test_aliases_and_unknown_sections():
    assert news.resolve("general") == "top"
    assert news.resolve("entertainment") == "culture"
    assert news.resolve("../../etc") == "top"


def test_search_ranks_title_matches(feeds):
    results = news.search("coral reef")
    assert results and results[0]["title"].startswith("Volunteers restore coral reef")


# ------------------------------------------------------------------ routes
def test_home_ajax_has_cache_headers(client, feeds):
    r = client.get("/?category=top&ajax=1")
    data = r.get_json()
    assert data["articles"] and data["section"] == "top" and not data["demo"]
    assert "s-maxage=900" in r.headers["Cache-Control"]
    assert set(data["mood"]) >= {"constructive", "neutral", "heavy", "index"}


def test_home_html_renders(client, feeds):
    body = client.get("/?category=asia").get_data(as_text=True)
    assert 'id="initial-data"' in body and "moodGauge" in body and "Middle East" in body


def test_demo_fallback_is_not_cdn_cached(client, monkeypatch):
    monkeypatch.setattr(news, "_fetch", lambda url, source: (_ for _ in ()).throw(OSError("offline")))
    r = client.get("/?ajax=1")
    assert r.get_json()["demo"] is True
    assert "Cache-Control" not in r.headers or "s-maxage" not in r.headers["Cache-Control"]


def test_search_endpoint(client, feeds):
    r = client.get("/api/search?q=climate")
    assert r.status_code == 200 and r.get_json()["articles"][0]["source"]["name"] == "DW"
    assert client.get("/api/search?q=").status_code == 400


def test_pagination(client, feeds, monkeypatch):
    monkeypatch.setattr(app_module, "PAGE_SIZE", 2)
    p1 = client.get("/?ajax=1").get_json()
    p2 = client.get("/?ajax=1&page=2").get_json()
    assert p1["has_more"] and len(p1["articles"]) == 2
    assert {a["url"] for a in p1["articles"]}.isdisjoint({a["url"] for a in p2["articles"]})


def test_briefing_endpoint_removed(client):
    assert client.post("/api/briefing", json={}).status_code in (404, 405)


# ------------------------------------------------------------------ AI
def test_analyze_is_one_call_and_cleaned(client, fake_llm):
    data = client.post("/api/analyze", json={"article": ARTICLE}).get_json()
    assert len(fake_llm) == 1
    assert data["mode"] == "ai" and data["provider"] == "groq" and data["model"] == "openai/gpt-oss-120b"
    assert len(data["summary"]) == 3 and data["clickbait"] == "High"
    assert data["confidence"] == 100 and len(data["other_side"]) == 3
    client.post("/api/analyze", json={"article": ARTICLE})
    assert len(fake_llm) == 1  # server cache: repeat clicks cost nothing


def test_analyze_offline_heuristic(client):
    bait = {**ARTICLE, "url": "https://example.com/bait", "title": "SHOCKING: You won't believe what the council did next!"}
    data = client.post("/api/analyze", json={"article": bait}).get_json()
    assert data["mode"] == "smart" and data["clickbait"] == "High"
    assert data["signals"] and len(data["summary"]) >= 1
    calm = client.post("/api/analyze", json={"article": ARTICLE}).get_json()
    assert calm["clickbait"] == "Low" and calm["tone"] == "Objective"


def test_summarize_alias_uses_analyze(client, fake_llm):
    assert client.post("/summarize", json=ARTICLE).get_json()["summary"] == "One. Two. Three."


def test_ask_grounded_with_history(client, fake_llm):
    history = [{"role": "assistant", "content": "orphan"}, {"role": "user", "content": "q1"}, {"role": "assistant", "content": "a1"}]
    data = client.post("/api/ask", json={"article": ARTICLE, "question": "Explain like I'm 12", "history": history}).get_json()
    assert data["answer"] == "Answer from the article."
    _, system, turns = fake_llm[-1]
    assert "City council approves" in system
    assert turns[0] == ("user", "q1") and turns[-1] == ("user", "Explain like I'm 12")


def test_validation_and_rate_limit(client, monkeypatch):
    assert client.post("/api/ask", json={"article": ARTICLE, "question": " "}).status_code == 400
    assert client.post("/api/analyze", json={}).status_code == 400
    monkeypatch.setattr(app_module, "AI_LIMIT", 2)
    app_module._hits.clear()
    codes = [client.post("/api/analyze", json={"article": ARTICLE}).status_code for _ in range(3)]
    assert codes == [200, 200, 429]


# ------------------------------------------------------------------ providers
def test_groq_failure_falls_back_to_gemini(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "g")
    monkeypatch.setenv("GEMINI_API_KEY", "m")

    def groq_429(*a, **k):
        raise llm.LLMError("groq HTTP 429")
    monkeypatch.setattr(llm, "_groq", groq_429)
    monkeypatch.setattr(llm, "_gemini", lambda *a, **k: ('{"ok": true}', "gemini-flash-latest"))
    assert llm.generate_json("s", "p") == ({"ok": True}, "gemini", "gemini-flash-latest")


def test_bad_json_from_groq_falls_back(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "g")
    monkeypatch.setenv("GEMINI_API_KEY", "m")
    monkeypatch.setattr(llm, "_groq", lambda *a, **k: ("not json at all", "openai/gpt-oss-120b"))
    monkeypatch.setattr(llm, "_gemini", lambda *a, **k: ('```json\n{"ok": 1}\n```', "gemini-flash-latest"))
    assert llm.generate_json("s", "p")[1] == "gemini"


def test_no_fallback_when_budget_is_spent(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "g")
    monkeypatch.setenv("GEMINI_API_KEY", "m")
    used = []

    def fail(*a, **k):
        used.append("groq")
        raise llm.LLMError("timed out")
    monkeypatch.setattr(llm, "_groq", fail)
    monkeypatch.setattr(llm, "_gemini", lambda *a, **k: used.append("gemini") or ("{}", "g"))
    with pytest.raises(llm.LLMError):
        llm.generate_json("s", "p", deadline=Deadline(1.0))
    assert used == ["groq"]


def test_provider_timeouts_respect_budget(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "g")
    seen = {}

    def capture(system, turns, want_json, timeout, deadline=None):
        seen["t"] = timeout
        return "{}", "openai/gpt-oss-120b"
    monkeypatch.setattr(llm, "_groq", capture)
    llm.generate_json("s", "p", deadline=Deadline(3.0))
    assert seen["t"] <= 3.0
    llm.generate_json("s", "p")
    assert seen["t"] <= llm.MAX_CALL_SECONDS


# ------------------------------------------------------------------ misc
def test_mood_lexicon_word_boundaries():
    assert mood.score_article("Warm weather lifts warehouse sales")["label"] == "neutral"
    assert mood.score_article("You won't believe what this billionaire did next")["label"] == "neutral"
    assert mood.score_article("Researchers celebrate vaccine breakthrough")["label"] == "constructive"
    summary = mood.summarize_mood([{"mood": {"label": "constructive"}}, {"mood": {"label": "heavy"}}])
    assert summary["index"] == 50


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/admin", "http://localhost:5000", "http://169.254.169.254/latest/meta-data",
    "http://10.0.0.5/", "file:///etc/passwd", "ftp://example.com/x",
])
def test_ssrf_guard(url):
    assert extract._is_public_url(url) is False


def test_parse_json_handles_fences():
    assert llm._parse_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert llm._parse_json('Sure! {"a": 2} hope that helps') == {"a": 2}
