"""Coverage lens: Indian vs international outlets, blindspots, reported first."""
import calendar
import time

import pytest

import app as webapp
from services import lens, news
from services.cluster import cluster, signature


def art(source, title, description="", published="2026-12-13T06:00:00Z", feed_time=False):
    ts = calendar.timegm(time.strptime(published, "%Y-%m-%dT%H:%M:%SZ"))
    return {"source": {"name": source}, "title": title, "description": description,
            "url": f"https://example.com/{source.replace(' ', '-')}/{abs(hash(title))}",
            "publishedAt": published, "_ts": ts, "_ts_feed": feed_time,
            "_sig": signature(title, description)}


# Real story groups from 13 December 2026.
TRADE_DEAL = [
    art("The Hindu", "India, Canada sign trade deal cutting tariffs on 95% of goods",
        "The India-Canada trade agreement was signed in New Delhi.", "2026-12-13T04:10:00Z"),
    art("Mint", "India-Canada trade deal: tariffs cut on 95% of goods",
        "Canada and India sign trade agreement.", "2026-12-13T05:00:00Z"),
    art("BBC News", "India and Canada sign trade deal after years of talks",
        "The India-Canada deal cuts tariffs.", "2026-12-13T07:30:00Z"),
]
VANDALUR = [
    art("The Hindu", "Tiger dies at Vandalur zoo in Chennai",
        "The Vandalur zoo tiger was 14 years old.", "2026-12-13T03:00:00Z"),
    art("Times of India", "Vandalur zoo tiger dies of old age",
        "A tiger at Vandalur zoo near Chennai died.", "2026-12-13T03:40:00Z"),
]


def test_publishers_are_all_tagged():
    feeds = {src for _, fl in news.SECTIONS.values() for src, _ in fl}
    assert feeds <= lens.INDIAN | lens.INTERNATIONAL, feeds - (lens.INDIAN | lens.INTERNATIONAL)
    assert not lens.INDIAN & lens.INTERNATIONAL


def test_story_covered_in_india_and_abroad():
    [story] = cluster(TRADE_DEAL)
    assert story["lens"] == {"india": ["Mint", "The Hindu"], "world": ["BBC News"], "kind": "both"}
    assert story["first"] == {"source": "The Hindu", "origin": "india", "publishedAt": "2026-12-13T04:10:00Z",
                              "next": "Mint", "lead_minutes": 50}


def test_indian_only_story_is_a_blindspot():
    [story] = cluster(VANDALUR)
    assert story["lens"]["kind"] == "india"
    assert story["lens"]["blindspot"] == "india"


def test_one_indian_outlet_alone_is_not_a_blindspot():
    [story] = cluster(VANDALUR[:1])
    assert story["lens"] == {"india": ["The Hindu"], "world": [], "kind": "india"}
    assert "first" not in story


def test_world_only_india_story_is_a_blindspot():
    group = [
        art("BBC News", "Kashmir journalists detained over reporting", "Police in Kashmir held two reporters."),
        art("The Guardian", "Kashmir police detain journalists over reporting", "Two reporters held in Kashmir."),
    ]
    [story] = cluster(group)
    assert story["lens"]["blindspot"] == "world"


def test_world_only_story_not_about_india_is_not_a_blindspot():
    # Our Indian feeds are national news: their silence on Serbia proves nothing.
    group = [
        art("BBC News", "Blast at Serbia explosives factory kills 11", "The blast hit a factory in Serbia."),
        art("The Guardian", "Serbian explosives factory blast kills 11", "A factory blast in Serbia."),
    ]
    [story] = cluster(group)
    assert story["lens"] == {"india": [], "world": ["BBC News", "The Guardian"], "kind": "world"}


def test_close_times_are_a_tie_not_a_scoop():
    a = art("The Hindu", "Vandalur zoo tiger dies", "Vandalur zoo in Chennai.", "2026-12-13T03:00:00Z")
    b = art("Times of India", "Vandalur zoo tiger dies of old age", "Vandalur zoo.", "2026-12-13T03:09:00Z")
    assert lens.first([a, b]) is None


def test_feed_time_never_wins_reported_first():
    # An undated item borrows its feed's refresh time, which says nothing about when it was written.
    a = art("The Hindu", "Vandalur zoo tiger dies", "", "2026-12-13T01:00:00Z", feed_time=True)
    b = art("Times of India", "Vandalur zoo tiger dies of old age", "", "2026-12-13T03:00:00Z")
    c = art("Mint", "Tiger at Vandalur zoo dies", "", "2026-12-13T04:00:00Z")
    assert lens.first([a, b, c])["source"] == "Times of India"


def test_each_outlets_earliest_report_counts():
    a1 = art("BBC News", "India Canada trade deal signed", "", "2026-12-13T08:00:00Z")
    a2 = art("BBC News", "India Canada trade deal: what it means", "", "2026-12-13T02:00:00Z")
    b = art("The Hindu", "India, Canada sign trade deal", "", "2026-12-13T04:00:00Z")
    assert lens.first([a1, a2, b]) == {"source": "BBC News", "origin": "world",
                                       "publishedAt": "2026-12-13T02:00:00Z", "next": "The Hindu",
                                       "lead_minutes": 120}


def test_untagged_outlets_are_ignored():
    assert lens.lens([art("Some Blog", "Story")]) is None


@pytest.mark.parametrize("text, expected", [
    ("RBI holds repo rate", True), ("Floods in Kerala", True), ("Rupee falls", True),
    ("Indiana Jones returns", False), ("Serbia blast", False),
])
def test_about_india(text, expected):
    assert lens.about_india([{"title": text}]) is expected


# ------------------------------------------------------------- the page
@pytest.fixture
def blindspot_feeds(monkeypatch):
    stories = TRADE_DEAL + VANDALUR + [art("BBC News", "Serbia blast kills 11", "Serbia.")]
    monkeypatch.setattr(news, "fetch_all_feeds", lambda: [dict(a) for a in stories])


def test_blindspots_page_shows_only_one_sided_stories(blindspot_feeds):
    data = webapp.app.test_client().get("/?category=blindspots&ajax=1").get_json()
    assert data["section"] == "blindspots" and data["heading"] == "Blindspots"
    assert [a["lens"]["blindspot"] for a in data["articles"]] == ["india"]
    assert "Vandalur" in data["articles"][0]["title"]
    assert "one side" in data["note"] and not data["demo"]


def test_empty_blindspots_is_not_demo_mode(monkeypatch):
    monkeypatch.setattr(news, "fetch_all_feeds", lambda: [])
    data = webapp.app.test_client().get("/?category=blindspots&ajax=1").get_json()
    assert data["articles"] == [] and data["demo"] is False


def test_blindspots_is_in_the_nav(blindspot_feeds):
    html = webapp.app.test_client().get("/?category=blindspots").get_data(as_text=True)
    assert 'data-category="blindspots"' in html and "🔦 Blindspots" in html


def test_corpus_carries_lens_fields():
    assert {"lens", "first"} <= set(news.CORPUS_FIELDS)


def test_undated_items_are_flagged():
    raw = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>x</title>
      <lastBuildDate>Sun, 13 Dec 2026 06:00:00 GMT</lastBuildDate>
      <item><title>Dated story here</title><link>https://example.com/a</link>
        <pubDate>Sun, 13 Dec 2026 04:00:00 GMT</pubDate></item>
      <item><title>Undated story here</title><link>https://example.com/b</link></item>
    </channel></rss>"""
    dated, undated = news.parse_feed(raw, "The Hindu")
    assert dated["_ts_feed"] is False and undated["_ts_feed"] is True and undated["_ts"]
