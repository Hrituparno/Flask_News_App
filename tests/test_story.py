"""Shareable story pages: /story/<id>/<slug> and their preview images."""
import io
import re

import pytest
from PIL import Image

import app as webapp
from services import news, story, story_image
from tests.test_lens import art

SERBIA = [
    art("BBC News", "Serbia factory blast kills 11, injures 25", "The blast hit a factory near Belgrade.",
        "2026-12-13T06:00:00Z"),
    art("Al Jazeera", "Serbia factory blast kills 14 as rescuers search rubble", "A factory near Belgrade exploded.",
        "2026-12-13T08:00:00Z"),
]
DGCA = [
    art("Times of India", "DGCA asks airlines to strengthen IT backup systems, report outages within 2 hours",
        "The DGCA directed airlines to keep backup systems.", "2026-12-13T09:30:00Z"),
    art("Hindustan Times", "DGCA asks airlines to put backup plans in place for IT outages",
        "The DGCA asked scheduled airlines to keep backups.", "2026-12-13T06:14:00Z"),
]
EVIL = art("The Hindu", "<script>alert(1)</script> Kerala floods: 5,000 evacuated", "Floods in Kerala.",
           "2026-12-13T07:00:00Z")
EVIL["url"] = "javascript:alert(1)"


@pytest.fixture
def feeds(monkeypatch):
    items = SERBIA + DGCA + [EVIL]
    monkeypatch.setattr(news, "fetch_all_feeds", lambda: [dict(a) for a in items])
    story._pool.update(at=0.0, stories=[], index={})
    yield webapp.app.test_client()
    story._pool.update(at=0.0, stories=[], index={})


def _story(client, word):
    stories, _ = story.pool()
    return next(s for s in stories if word in s["title"] or any(word in c["title"] for c in s.get("coverage", [])))


# ------------------------------------------------------------------ ids and slugs
def test_ids_and_slugs():
    sid = story.story_id("https://example.com/a")
    assert re.fullmatch(r"[0-9a-f]{10}", sid) and sid == story.story_id("https://example.com/a")
    assert story.slug("India, Canada sign $48-billion trade pact, PM Modi calls it 'historic'") == \
        "india-canada-sign-48-billion-trade-pact-pm"
    assert story.slug("") == "story"
    assert not story.is_id("../etc") and not story.is_id("ABCDEF1234")


def test_every_feed_story_carries_its_share_id():
    final = news._finalize([dict(a) for a in SERBIA + DGCA])
    assert final and all(a["sid"] == story.story_id(a["url"]) and a["slug"] for a in final)
    assert {"sid", "slug"} <= set(news.CORPUS_FIELDS)


def test_any_article_in_the_group_finds_the_story(feeds):
    s = _story(feeds, "Serbia")
    member = s["coverage"][0]["url"]
    assert story.find(story.story_id(s["url"])) is s
    assert story.find(story.story_id(member)) is s      # the lead article may change; old links still open


# ------------------------------------------------------------------ the page
def test_story_page_server_rendered(feeds):
    s = _story(feeds, "Serbia")
    r = feeds.get(story.path(s))
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and "s-maxage=900" in r.headers["Cache-Control"]
    assert f'<h1 id="storyTitle" class="story-title">{s["title"]}</h1>' in html
    assert 'property="og:type" content="article"' in html
    assert re.search(rf'og:image" content="http://localhost/story/{s["sid"]}/image\.png\?v=2"', html)
    assert f'rel="canonical" href="http://localhost{story.path(s)}"' in html
    # Readable without JavaScript: every outlet's report, the numbers check table
    assert html.count('class="story-report-title"') == 2
    assert "Deaths" in html and "don't match" in html and "<strong>11</strong>" in html and "<strong>14</strong>" in html
    assert 'data-share hidden' in html                   # the share button appears only once JS can work it


def test_story_page_preview_text(feeds):
    s = _story(feeds, "Serbia")
    html = feeds.get(story.path(s)).get_data(as_text=True)
    assert "Covered by 2 outlets: Al Jazeera, BBC News. Their figures don&#39;t match" in html
    assert html.count('name="description"') == 1          # one description, the story's own


def test_blindspot_on_the_page(feeds):
    s = _story(feeds, "DGCA")
    html = feeds.get(story.path(s)).get_data(as_text=True)
    assert "Only Indian outlets covered this" in html


def test_feed_text_is_escaped_and_links_are_web_links(feeds):
    s = _story(feeds, "Kerala")
    html = feeds.get(story.path(s)).get_data(as_text=True)
    assert "<script>alert(1)</script>" not in html and "&lt;script&gt;" in html
    assert 'href="javascript:' not in html


def test_wrong_slug_still_opens_the_story(feeds):
    s = _story(feeds, "Serbia")
    assert feeds.get(f"/story/{s['sid']}/anything-at-all").status_code == 200


# ------------------------------------------------------------------ stories that left the feeds
def test_gone_story_with_a_matching_slug_redirects_to_todays_page(feeds):
    s = _story(feeds, "DGCA")
    r = feeds.get("/story/0123456789/dgca-asks-airlines-to-strengthen-it-backup-systems")
    assert r.status_code == 302 and r.headers["Location"].endswith(story.path(s))


def test_gone_story_without_a_match_offers_a_search(feeds):
    r = feeds.get("/story/0123456789/rbi-cuts-repo-rate-surprise-move")
    html = r.get_data(as_text=True)
    assert r.status_code == 404 and r.headers["X-Robots-Tag"] == "noindex"
    assert 'href="/?q=rbi%20cuts%20repo%20rate%20surprise"' in html


def test_bad_ids_are_404_not_errors(feeds):
    assert feeds.get("/story/not-an-id").status_code == 404
    assert feeds.get("/story/zzzzzzzzzz/x").status_code == 404


def test_search_link_opens_results(feeds, monkeypatch):
    monkeypatch.setattr(news, "search_with_meta",
                        lambda kw, use_gdelt=None: (news._finalize([dict(a) for a in SERBIA]), "off"))
    html = feeds.get("/?q=serbia+blast").get_data(as_text=True)
    assert "Results for “serbia blast”" in html


# ------------------------------------------------------------------ preview image
def test_preview_image(feeds):
    s = _story(feeds, "Serbia")
    r = feeds.get(f"/story/{s['sid']}/image.png?v=2")
    assert r.status_code == 200 and r.headers["Content-Type"] == "image/png"
    assert "s-maxage=86400" in r.headers["Cache-Control"]
    assert Image.open(io.BytesIO(r.data)).size == (1200, 630)


def test_preview_image_for_a_gone_story_is_the_site_image(feeds):
    r = feeds.get("/story/0123456789/image.png")
    assert r.status_code == 302 and "og-image.png" in r.headers["Location"]


def test_preview_badges():
    s = {"compare": {"numbers": {"status": "conflict", "metrics": [
        {"label": "Deaths", "reports": [{"figure": "11"}, {"figure": "14"}, {"figure": "11"}]}]}},
         "lens": {"kind": "india", "blindspot": "india"}, "first": {"source": "Mint"}}
    assert story_image.badges(s) == [("conflict", "Deaths: 11 vs 14"), ("lens", "Only Indian outlets"),
                                     ("first", "First: Mint")]


def test_long_headlines_wrap_and_end_with_an_ellipsis():
    from PIL import ImageDraw
    d = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    _, lines = story_image.fit_headline(d, "word " * 80, 1056)
    assert len(lines) == 4 and lines[-1].endswith("…")
    fnt, lines = story_image.fit_headline(d, "Rajnath opens ₹500-crore drone hub at IIT Kanpur", 1056)
    assert fnt.size == 64 and len(lines) == 2          # short headlines keep the biggest size


def test_render_handles_rupee_and_curly_quotes():
    s = {"sid": "x", "title": "Modi, Carney hail ‘historic’ pact; ₹4.65 lakh crore market — CTI",
         "source": {"name": "Mint"}, "publishedAt": "2026-12-13T05:00:00Z", "coverage": []}
    assert Image.open(io.BytesIO(story_image.render(s))).size == (1200, 630)
