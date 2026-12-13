"""GDELT world search, the India section, and the NewsAPI removal."""
import json
import time

import pytest

import app as app_module
from services import gdelt, news

# Shape of a real GDELT DOC 2.0 ArtList response (values made up).
GDELT_PAYLOAD = {"articles": [
    {"url": "https://www.reuters.com/world/asia-pacific/japan-quake-1", "url_mobile": "",
     "title": "Japan lifts tsunami warning after strong quake hits Noto - Reuters", "seendate": "20261213T031500Z",
     "socialimage": "https://www.reuters.com/resizer/quake.jpg", "domain": "reuters.com", "language": "English",
     "sourcecountry": "United States"},
    {"url": "https://www.japantimes.co.jp/news/2026/12/13/japan/noto-quake/", "title": "Noto quake: residents return home",
     "seendate": "20261213T024500Z", "socialimage": "", "domain": "japantimes.co.jp", "language": "English",
     "sourcecountry": "Japan"},
    {"url": "https://syndicated.example/copy", "title": "Japan lifts tsunami warning after strong quake hits Noto",
     "seendate": "20261213T031000Z", "socialimage": "http://insecure.example/x.jpg", "domain": "syndicated.example"},
    {"url": "javascript:alert(1)", "title": "Bad link but long enough title", "seendate": "20261213T031000Z"},
    {"url": "https://tiny.example/a", "title": "Short", "seendate": "20261213T031000Z"},
]}


def test_parse_cleans_dedupes_and_validates():
    items = gdelt.parse(GDELT_PAYLOAD)
    assert [a["title"] for a in items] == [
        "Japan lifts tsunami warning after strong quake hits Noto",   # " - Reuters" suffix trimmed
        "Noto quake: residents return home",
    ]                                                                  # syndicated copy, bad URL, short title dropped
    first = items[0]
    assert first["source"]["name"] == "Reuters" and first["via"] == "gdelt"
    assert first["publishedAt"] == "2026-12-13T03:15:00Z" and first["_ts"] > 0
    assert first["urlToImage"] == "https://www.reuters.com/resizer/quake.jpg"
    assert items[1]["source"]["name"] == "The Japan Times" and items[1]["urlToImage"] is None


@pytest.mark.parametrize("keyword, query", [
    ("Noto earthquake", '"Noto earthquake" sourcelang:english'),
    ("climate", "climate sourcelang:english"),
    ("EU AI act fines", '"act fines" sourcelang:english'),    # GDELT rejects terms under 3 letters
    ("a b", None),
])
def test_build_query(keyword, query):
    assert gdelt.build_query(keyword) == query


@pytest.mark.parametrize("domain, name", [
    ("www.reuters.com", "Reuters"), ("edition.cnn.com", "CNN"), ("timesofindia.indiatimes.com", "Times of India"),
    ("smalltownnews.example", "smalltownnews.example"), ("", "Web"),
])
def test_source_names(domain, name):
    assert gdelt.source_name(domain) == name


class FakeResp:
    def __init__(self, status=200, payload=None, text=""):
        self.status_code, self._payload = status, payload
        self.text = text or json.dumps(payload)

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


@pytest.fixture
def real_gdelt(monkeypatch):
    """Undo the global stub so the module's own logic runs (HTTP is still faked)."""
    import importlib
    fresh = importlib.reload(gdelt)
    monkeypatch.setattr(news, "gdelt", fresh)
    fresh._cache.clear()
    fresh._last_call = 0.0
    yield fresh
    importlib.reload(gdelt)


def test_search_throttles_and_caches(real_gdelt, monkeypatch):
    calls = []
    monkeypatch.setattr(real_gdelt.session, "get", lambda *a, **k: calls.append(k["params"]) or FakeResp(payload=GDELT_PAYLOAD))
    assert len(real_gdelt.search("Noto earthquake")) == 2
    assert calls[0]["mode"] == "ArtList" and calls[0]["format"] == "json" and calls[0]["timespan"] == "3d"
    real_gdelt.search("Noto earthquake")                  # cached: no second request
    assert real_gdelt.search("something else") == []      # within 5 s of the last call: skipped
    assert len(calls) == 1


def test_search_handles_plain_text_errors(real_gdelt, monkeypatch):
    monkeypatch.setattr(real_gdelt.session, "get", lambda *a, **k: FakeResp(
        text="Please limit requests to one every 5 seconds."))
    assert real_gdelt.search("Noto earthquake") == []


def test_search_network_failure_raises_unavailable(real_gdelt, monkeypatch):
    def boom(*a, **k):
        raise OSError("down")
    monkeypatch.setattr(real_gdelt.session, "get", boom)
    with pytest.raises(real_gdelt.Unavailable):
        real_gdelt.search("Noto earthquake")
    assert real_gdelt.health["last_error"]
    calls = []
    monkeypatch.setattr(real_gdelt.session, "get", lambda *a, **k: calls.append(1))
    monkeypatch.setattr(real_gdelt, "_last_call", 0.0)
    with pytest.raises(real_gdelt.Unavailable):          # circuit breaker: no new request
        real_gdelt.search("another topic")
    assert not calls


def test_unreachable_gdelt_still_serves_feeds(feeds, monkeypatch):
    def down(kw, timeout=12.0):
        raise news.gdelt.Unavailable("down")
    monkeypatch.setattr(news.gdelt, "search", down)
    results, world = news.search_with_meta("Noto")
    assert results and world == "off"


# ------------------------------------------------------------------ merged search
FEED = b"""<rss version="2.0"><channel><title>BBC</title>
<item><title>Earthquake of magnitude 7.1 strikes Japan's Noto peninsula</title>
<description>Tsunami warnings issued for Ishikawa.</description><link>https://www.bbc.com/news/quake</link>
<pubDate>Sun, 13 Dec 2026 02:00:00 GMT</pubDate></item></channel></rss>"""


@pytest.fixture
def feeds(monkeypatch):
    news._cache.clear()

    def fake_fetch(url, source):
        items = news.parse_feed(FEED if source == "BBC News" else b"<rss/>", source)
        with news._lock:
            news._cache[url] = (time.time(), items)
        return items
    monkeypatch.setattr(news, "_fetch", fake_fetch)


def test_search_merges_feed_and_world_results(feeds, monkeypatch):
    monkeypatch.setattr(news.gdelt, "search", lambda kw, timeout=12.0: gdelt.parse(GDELT_PAYLOAD) + [
        {**gdelt.parse(GDELT_PAYLOAD)[0], "url": "https://www.bbc.com/news/quake?at_medium=RSS", "source": {"name": "BBC News"}}])
    results = news.search("Noto")
    titles = [a["title"] for a in results]
    assert titles[0].startswith("Earthquake of magnitude 7.1")          # feed match first (has a summary)
    quake = results[0]
    assert "Reuters" in {c["source"]["name"] for c in quake["coverage"]}  # world result joins the cluster
    assert sum(1 for a in results if a["url"].startswith("https://www.bbc.com/news/quake")) == 1  # URL dedupe


def test_search_survives_slow_gdelt(feeds, monkeypatch):
    def slow(kw, timeout=12.0):
        time.sleep(3)
        return gdelt.parse(GDELT_PAYLOAD)
    monkeypatch.setattr(news.gdelt, "search", slow)
    monkeypatch.setattr(news, "SEARCH_BUDGET", 1.2)
    t = time.time()
    results = news.search("Noto")
    assert time.time() - t < 2.0 and results[0]["source"]["name"] == "BBC News"


def test_search_endpoint_reports_outlets(feeds, monkeypatch):
    monkeypatch.setattr(news.gdelt, "search", lambda kw, timeout=12.0: gdelt.parse(GDELT_PAYLOAD))
    app_module.app.config["TESTING"] = True
    data = app_module.app.test_client().get("/api/search?q=Noto").get_json()
    assert "outlets" in data["note"] and "via GDELT" in data["note"]


# ------------------------------------------------------------------ India + NewsAPI removal
def test_india_section_and_publishers():
    label, feeds = news.SECTIONS["india"]
    assert label == "India" and news.REGIONS[0] == "india"
    assert {"The Hindu", "The Indian Express", "Hindustan Times", "Times of India"} <= {s for s, _ in feeds}
    assert news.is_known_article("https://www.thehindu.com/news/national/x.ece")
    assert news.is_known_article("https://timesofindia.indiatimes.com/india/x.cms")


def test_newsapi_is_gone():
    import pathlib
    root = pathlib.Path(__file__).resolve().parents[1]
    for path in ["app.py", "requirements.txt", ".env.example"]:
        assert "newsapi" not in (root / path).read_text().lower(), path
    assert not hasattr(app_module, "newsapi")


def test_slow_gdelt_marks_partial_and_short_cache(feeds, monkeypatch):
    def slow(kw, timeout=12.0):
        time.sleep(2)
        return []
    monkeypatch.setattr(news.gdelt, "search", slow)
    monkeypatch.setattr(news, "SEARCH_BUDGET", 1.0)
    app_module.app.config["TESTING"] = True
    r = app_module.app.test_client().get("/api/search?q=Noto")
    data = r.get_json()
    assert data["world"] == "pending" and "still loading" not in data["note"]
    assert "s-maxage=60" in r.headers["Cache-Control"]


def test_cached_world_results_skip_the_wait(feeds, monkeypatch):
    calls = []
    monkeypatch.setattr(news.gdelt, "cached", lambda kw: gdelt.parse(GDELT_PAYLOAD))
    monkeypatch.setattr(news.gdelt, "search", lambda kw, timeout=12.0: calls.append(kw) or [])
    results, world = news.search_with_meta("Noto")
    assert world == "ok" and not calls
    assert "Reuters" in {c["source"]["name"] for a in results for c in a.get("coverage", [])} | {
        a["source"]["name"] for a in results}


def _story(title, desc="", ts=1):
    return {"title": title, "description": desc, "_ts": ts, "url": f"https://x/{abs(hash(title))}",
            "source": {"name": "X"}}


def test_search_matches_whole_words_not_substrings():
    pool = [
        _story("Blast at Serbian explosives factory", "Serbia reported 11 dead; rates of injury high"),
        _story("RBI holds repo rate at 5.5%", "The Reserve Bank of India kept rates unchanged"),
        _story("Fed raises interest rates", "The Federal Reserve voted to raise rates"),
    ]
    got = [a["title"] for a in news.match_stories(pool, "RBI repo rate")]
    assert got == ["RBI holds repo rate at 5.5%"]


def test_search_rare_word_carries_the_query():
    pool = [_story(f"Rates story {i}", "interest rates") for i in range(5)]
    # nothing mentions RBI: a common word alone must not flood the results
    assert news.match_stories(pool, "RBI rate") == []


def test_search_stems_and_ignores_stopwords():
    pool = [_story("Elections in Bihar", "Voters head to the polls"), _story("Bihar floods", "")]
    got = [a["title"] for a in news.match_stories(pool, "the Bihar election")]
    assert got == ["Elections in Bihar"]


def test_search_does_not_wait_long_for_gdelt(feeds, monkeypatch):
    def slow(kw, timeout=12.0):
        time.sleep(4)
        return []
    monkeypatch.setattr(news.gdelt, "search", slow)
    started = time.monotonic()
    news.search_with_meta("Noto")
    assert time.monotonic() - started < news.GDELT_WAIT + 1.5


def test_question_words_are_not_search_terms():
    assert news.query_terms("What is happening with interest rates?") == ["interest", news._stem("rates")]
    pool = [_story("RBI raises interest rates again", "Repo rate up 50 bps"), _story("Bihar floods", "")]
    got = [a["title"] for a in news.match_stories(pool, "What is happening with interest rates?")]
    assert got == ["RBI raises interest rates again"]
