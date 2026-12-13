"""Mood totals, Guardian summaries, and lead photos for image-less stories."""
import pytest

import app as app_module
from services import news, og


# ------------------------------------------------------------- summaries
@pytest.mark.parametrize("raw, expected", [
    ("<p>Sébastien Lecornu has made a concession to Marine Le Pen’s National Rally in a bid to win their support</p> "
     "<p>French prime minister Sébastien Lecornu is facing two no-confidence votes</p>",
     "Sébastien Lecornu has made a concession to Marine Le Pen’s National Rally in a bid to win their support. "
     "French prime minister Sébastien Lecornu is facing two no-confidence votes"),
    ("<p>Already ends with a full stop.</p><p>Second.</p>", "Already ends with a full stop. Second."),
    ("<p>Is this a question?</p><p>Next</p>", "Is this a question? Next"),
    ("Line one<br/>Line two", "Line one. Line two"),
    ("Plain text &amp; no tags", "Plain text & no tags"),
    ("<p>“Quoted ending”</p><p>Then</p>", "“Quoted ending” Then"),
])
def test_clean_keeps_paragraph_breaks_as_sentences(raw, expected):
    assert news._clean(raw) == expected


def test_guardian_feed_description_reads_naturally():
    xml = b"""<rss version="2.0"><channel><title>Guardian</title><item>
      <title>French PM faces no-confidence motions</title>
      <description>&lt;p&gt;Lecornu made a concession to win their support&lt;/p&gt; &lt;p&gt;French prime minister faces two votes&lt;/p&gt;</description>
      <link>https://www.theguardian.com/world/live/1</link><pubDate>Fri, 11 Dec 2026 08:39:06 GMT</pubDate></item></channel></rss>"""
    item = news.parse_feed(xml, "The Guardian")[0]
    assert item["description"] == "Lecornu made a concession to win their support. French prime minister faces two votes"


# ------------------------------------------------------------- DW images
def test_dw_keeps_verified_rdf_feeds():
    # The /xml/ edition was tried on a live preview: same stories, still no photos.
    dw = [url for _, feeds in news.SECTIONS.values() for src, url in feeds if src == "DW"]
    assert dw and all(u.startswith("https://rss.dw.com/rdf/") for u in dw)


def test_media_rss_item_gets_widest_photo():
    xml = b"""<?xml version="1.0"?><rss xmlns:media="http://search.yahoo.com/mrss/" version="2.0"><channel><title>DW</title>
      <item><title>Ursula von der Leyen rules out third term as EU chief</title>
      <link>https://www.dw.com/en/a-80196001</link><description>Von der Leyen did not say what she plans.</description>
      <pubDate>Fri, 11 Dec 2026 04:01:00 GMT</pubDate>
      <media:content url="https://static.dw.com/image/1234_6.jpg" medium="image" width="940" height="529"/>
      <media:thumbnail url="https://static.dw.com/image/1234_301.jpg" width="301" height="169"/></item>
    </channel></rss>"""
    item = news.parse_feed(xml, "DW")[0]
    assert item["urlToImage"] == "https://static.dw.com/image/1234_6.jpg"   # widest rendition
    assert item["publishedAt"] == "2026-12-11T04:01:00Z"


# ------------------------------------------------------------- og:image
BASE = "https://www.aljazeera.com/news/2026/12/11/story"


@pytest.mark.parametrize("head, expected", [
    ('<meta property="og:image" content="https://www.aljazeera.com/wp-content/uploads/2026/12/photo.jpg">',
     "https://www.aljazeera.com/wp-content/uploads/2026/12/photo.jpg"),
    ('<meta content="https://cdn.example.com/a.jpg" property="og:image" />', "https://cdn.example.com/a.jpg"),   # attribute order
    ("<meta name='twitter:image' content='https://cdn.example.com/t.jpg'>", "https://cdn.example.com/t.jpg"),
    ('<meta property="og:image" content="/wp-content/uploads/rel.jpg">', "https://www.aljazeera.com/wp-content/uploads/rel.jpg"),
    ('<meta property="og:image" content="http://cdn.example.com/insecure.jpg">', "https://cdn.example.com/insecure.jpg"),
    ('<meta property="og:image" content="https://cdn.example.com/a.jpg?w=1&amp;h=2">', "https://cdn.example.com/a.jpg?w=1&h=2"),
    ('<meta property="og:image" content="https://www.aljazeera.com/images/logo_aje.png">'
     '<meta name="twitter:image" content="https://cdn.example.com/real.jpg">', "https://cdn.example.com/real.jpg"),
    ('<meta property="og:image" content="https://www.example.com/default-share.png">', None),
    ('<meta property="og:image" content="https://px.example.com/tracking/pixel.gif">', None),
    ('<link rel="image_src" href="https://cdn.example.com/legacy.jpg">', "https://cdn.example.com/legacy.jpg"),
    ("<title>No images here</title>", None),
])
def test_find_og_image(head, expected):
    assert og.find_og_image(f"<html><head>{head}</head>", BASE) == expected


class FakeResp:
    def __init__(self, status=200, body=b"", headers=None):
        self.status_code = status
        self.headers = headers or {}
        self.encoding = "utf-8"
        self._body = body
        self.read = 0

    def iter_content(self, size):
        for i in range(0, len(self._body), size):
            self.read += size
            yield self._body[i:i + size]

    def close(self):
        pass


def test_lead_image_reads_only_the_head_and_caches(monkeypatch):
    og._cache.clear()
    body = (b'<html><head><meta property="og:image" content="https://cdn.example.com/lead.jpg"></head>'
            + b"<body>" + b"x" * 2_000_000 + b"</body></html>")
    calls = []

    def fake_get(url, **kw):
        calls.append(url)
        resp = FakeResp(body=body)
        fake_get.last = resp
        return resp
    monkeypatch.setattr(og, "_is_public_url", lambda url: True)
    monkeypatch.setattr(og.session, "get", fake_get)
    assert og.lead_image(BASE) == "https://cdn.example.com/lead.jpg"
    assert fake_get.last.read < 100_000          # stopped at </head>, not 2 MB later
    assert og.lead_image(BASE) == "https://cdn.example.com/lead.jpg"
    assert len(calls) == 1                        # second ask served from memory


def test_lead_image_refuses_private_hosts(monkeypatch):
    og._cache.clear()
    monkeypatch.setattr(og.session, "get", lambda *a, **k: pytest.fail("must not fetch"))
    assert og.lead_image("http://127.0.0.1/admin") is None


def test_lead_image_network_errors_are_not_cached(monkeypatch):
    og._cache.clear()
    monkeypatch.setattr(og, "_is_public_url", lambda url: True)

    def boom(*a, **k):
        raise OSError("timeout")
    monkeypatch.setattr(og.session, "get", boom)
    assert og.lead_image(BASE) is None
    assert BASE not in og._cache                  # retry next time


# ------------------------------------------------------------- /api/image
@pytest.fixture
def client(monkeypatch):
    app_module.app.config["TESTING"] = True
    app_module._hits.clear()
    return app_module.app.test_client()


def test_api_image_hit_and_miss_cache_headers(client, monkeypatch):
    monkeypatch.setattr(og, "lead_image", lambda url: "https://cdn.example.com/lead.jpg" if "story" in url else None)
    hit = client.get(f"/api/image?url={BASE}")
    assert hit.get_json()["image"] == "https://cdn.example.com/lead.jpg"
    assert "s-maxage=86400" in hit.headers["Cache-Control"]
    miss = client.get("/api/image?url=https://www.aljazeera.com/news/other")
    assert miss.get_json()["image"] is None and "s-maxage=21600" in miss.headers["Cache-Control"]


def test_api_image_is_allowlisted(client, monkeypatch):
    monkeypatch.setattr(og, "lead_image", lambda url: pytest.fail("must not fetch"))
    assert client.get("/api/image?url=https://evil.example/x").status_code == 403
    assert client.get("/api/image?url=ftp://x").status_code == 400


def test_image_lookups_do_not_use_the_ai_budget(client, monkeypatch):
    monkeypatch.setattr(og, "lead_image", lambda url: None)
    monkeypatch.setattr(app_module, "AI_LIMIT", 1)
    for _ in range(5):
        assert client.get(f"/api/image?url={BASE}").status_code == 200
    art = {"title": "T", "url": "https://example.com/a", "source": {"name": "X"}}
    assert client.post("/api/analyze", json={"article": art}).status_code == 200   # AI budget untouched


# ------------------------------------------------------------- mood totals
def test_feed_payload_mood_covers_whole_section_not_just_page(client, monkeypatch):
    articles = [{"title": f"Story {i}", "url": f"https://x/{i}", "source": {"name": "BBC News"},
                 "mood": {"label": "heavy" if i >= 50 else "neutral", "score": 0}} for i in range(60)]
    monkeypatch.setattr(app_module, "load_section", lambda s: (articles, "Top Stories", False))
    data = client.get("/?ajax=1").get_json()
    assert len(data["articles"]) == 20
    assert data["mood"]["total"] == 60 and data["mood"]["heavy"] == 10   # the gauge reads these totals


def test_service_worker_caches_every_app_script():
    """A script missing from the SW shell list breaks offline use."""
    import os
    import re
    root = os.path.join(os.path.dirname(__file__), "..")
    sw = open(os.path.join(root, "static", "sw.js")).read()
    base = open(os.path.join(root, "templates", "base.html")).read()
    scripts = set(re.findall(r"asset\('(js/[\w.-]+\.js)'\)", base))
    assert scripts, "no scripts found in base.html"
    for path in scripts:
        assert f"`/static/{path}?v=${{V}}`" in sw, f"{path} is loaded by base.html but not cached by sw.js"


def test_every_release_versions_assets_and_the_service_worker(monkeypatch):
    """Static files are cached for a year at the CDN, so each deploy must change
    their URLs and the service worker's cache name, automatically."""
    import importlib
    import re
    monkeypatch.setenv("VERCEL_GIT_COMMIT_SHA", "1a2b3c4d5e6f")
    mod = importlib.reload(app_module)
    try:
        client = mod.app.test_client()
        html = client.get("/bookmarks").get_data(as_text=True)
        assets = re.findall(r'(?:src|href)="(/static/[^"]+)"', html)
        assert assets and all(a.endswith("?v=1a2b3c4d") for a in assets), assets
        sw = client.get("/sw.js")
        code = sw.get_data(as_text=True)
        assert "__ASSET_VERSION__" not in code and "const V = '1a2b3c4d'" in code
        assert sw.headers["Cache-Control"] == "no-cache"
    finally:
        monkeypatch.delenv("VERCEL_GIT_COMMIT_SHA")
        importlib.reload(app_module)
