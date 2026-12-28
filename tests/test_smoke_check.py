"""The live smoke checker, run against the app itself (no network)."""
import json
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import smoke_check  # noqa: E402

import app as app_module  # noqa: E402
from services import news  # noqa: E402


def _feed(source):
    slug = "".join(c for c in source.lower() if c.isalnum())
    return f"""<rss version="2.0"><channel><title>{source}</title>
<item><title>Earthquake of magnitude 7.1 strikes Japan's Noto peninsula</title>
<description>Tsunami warnings issued for Ishikawa prefecture.</description>
<link>https://{slug}.example/quake</link><pubDate>Sun, 13 Dec 2026 02:00:00 GMT</pubDate></item>
<item><title>Parliament passes budget after marathon session</title>
<description>Lawmakers approved spending plans late on Friday.</description>
<link>https://{slug}.example/budget</link><pubDate>Sun, 13 Dec 2026 01:00:00 GMT</pubDate></item>
</channel></rss>""".encode()


@pytest.fixture
def site(monkeypatch):
    """Point the smoke checker at the Flask test client, with every feed live."""
    news._cache.clear()

    def fake_fetch(url, source):
        items = news.parse_feed(_feed(source), source)
        with news._lock:
            news._cache[url] = (time.time(), items)
        return items
    monkeypatch.setattr(news, "_fetch", fake_fetch)
    app_module.app.config["TESTING"] = True
    client = app_module.app.test_client()

    def fetch(base, path, timeout=None):
        resp = client.get(path)
        return resp.status_code, 0.05, resp.get_data().decode("utf-8", "replace")   # like the real fetch
    monkeypatch.setattr(smoke_check, "fetch", fetch)
    # Three sample stories make one quiz question, and their fixed dates must not age out of it.
    from services import quiz
    monkeypatch.setattr(smoke_check, "MIN_QUIZ", 1)
    monkeypatch.setattr(quiz, "MAX_AGE_SECONDS", 10 ** 9)
    return client


def test_healthy_site_passes(site):
    report = smoke_check.run("https://example.test")
    assert report.failures == [], "\n".join(report.lines)
    assert any("search results are relevant" in line and line.startswith("PASS") for line in report.lines)


def test_catches_irrelevant_search_results(site, monkeypatch):
    # Simulate the old substring bug: search returns everything, on topic or not.
    real_fetch = smoke_check.fetch

    def buggy(base, path, timeout=None):
        if path.startswith("/api/search") and "zqxj" not in path:
            status, secs, body = real_fetch(base, "/?category=top&ajax=1")
            data = json.loads(body)
            data["articles"].append({"title": "Blast at Serbian explosives factory", "description": "", "coverage": []})
            return status, secs, json.dumps(data)
        return real_fetch(base, path)
    monkeypatch.setattr(smoke_check, "fetch", buggy)
    report = smoke_check.run("https://example.test")
    assert "search results are relevant" in report.failures


def test_catches_slow_and_demo_sections(site, monkeypatch):
    real_fetch = smoke_check.fetch

    def degraded(base, path, timeout=None):
        status, secs, body = real_fetch(base, path)
        if path.startswith("/?category=india"):
            data = json.loads(body)
            data["demo"] = True
            return status, smoke_check.BUDGET + 1, json.dumps(data)
        return status, secs, body
    monkeypatch.setattr(smoke_check, "fetch", degraded)
    report = smoke_check.run("https://example.test")
    assert "sections within time budget" in report.failures
    assert any("section 'india'" in line for line in report.lines)


def test_down_site_fails_cleanly(monkeypatch):
    monkeypatch.setattr(smoke_check, "fetch", lambda base, path, timeout=None: (0, 12.0, "URLError: down"))
    report = smoke_check.run("https://example.test")
    assert {"home page loads", "status endpoint"} <= set(report.failures)


def test_probe_word_and_matching():
    assert smoke_check.probe_word("Modi, Carney announce India-Canada trade deal") == "carney"
    assert smoke_check.probe_word("What it is for you") is None
    card = {"title": "Elections in Bihar", "description": "", "coverage": []}
    assert smoke_check.mentions(card, "election")
    assert not smoke_check.mentions({"title": "Blast in Serbia", "coverage": []}, "rbi")


@pytest.mark.parametrize("word, title, same", [
    ("affected", "How loneliness affects us", True),        # two endings of one word, as the search matches them
    ("announces", "Carney announced a deal", True),
    ("policies", "A new policy on trade", True),
    ("affected", "Affection for old trains", False),
    ("minister", "Mining rules change", False),
])
def test_matching_accepts_other_forms_of_the_word(word, title, same):
    assert smoke_check.mentions({"title": title, "coverage": []}, word) is same


def test_main_exit_codes(monkeypatch):
    assert smoke_check.main(["smoke_check.py"]) == 2
    monkeypatch.setattr(smoke_check, "fetch", lambda base, path, timeout=None: (0, 1.0, "down"))
    assert smoke_check.main(["smoke_check.py", "https://example.test"]) == 1


def test_search_note_grammar(site):
    data = site.get("/api/search?q=Ishikawa").get_json()
    assert data["note"].startswith("1 story from ")


def test_status_reports_failing_feeds(monkeypatch):
    news._cache.clear()
    news.feed_health.clear()

    def flaky(url, source):
        if source == "BusinessLine":
            raise OSError("403 Forbidden")
        items = news.parse_feed(_feed(source), source)
        with news._lock:
            news._cache[url] = (time.time(), items)
        return items
    monkeypatch.setattr(news, "_fetch", flaky)
    app_module.app.config["TESTING"] = True
    data = app_module.app.test_client().get("/api/status?check=1").get_json()
    feeds = data["feeds"]
    assert feeds["checked"] == len({u for _, fl in news.SECTIONS.values() for _, u in fl})
    assert [f["source"] for f in feeds["failing"]] == ["BusinessLine"]
    assert "403" in feeds["failing"][0]["error"]
    assert data["corpus"]["stories"] > 0 and data["corpus"]["kb"] >= 0


def test_smoke_check_lists_dead_feeds_without_failing(site, monkeypatch):
    real_fetch = smoke_check.fetch

    def with_dead_feed(base, path, timeout=None):
        status, secs, body = real_fetch(base, path)
        if path.startswith("/api/status"):
            data = json.loads(body)
            data["feeds"]["failing"] = [{"source": "Business Standard", "url": "https://bs/x.rss", "error": "403"}]
            data["feeds"]["ok"] -= 1
            body = json.dumps(data)
        return status, secs, body
    monkeypatch.setattr(smoke_check, "fetch", with_dead_feed)
    report = smoke_check.run("https://example.test")
    assert "feeds healthy" not in report.failures
    assert any("feed down: Business Standard" in line for line in report.lines)


def test_corpus_endpoint_returns_every_section_grouped(site):
    data = site.get("/api/corpus").get_json()
    stories = data["stories"]
    assert data["count"] == len(stories) > 0
    # Every feed serves the same two events, so grouping must collapse them to two cards.
    assert sorted(s["title"].split()[0] for s in stories) == ["Earthquake", "Parliament"]
    assert all(s["sources_count"] > 1 for s in stories)
    assert all(not k.startswith("_") for s in stories for k in s)       # no internal fields leak
    resp = site.get("/api/corpus")
    assert "s-maxage" in resp.headers["Cache-Control"]
