"""Compare Coverage clustering and the offline reading list."""
import json
import time

import pytest

import app as app_module
from services import cluster, extract, news
from services.cluster import signature, similar

NOW = 1_765_440_000


def art(source, title, desc="", ts=NOW, url=None, image=None):
    return {
        "source": {"name": source}, "title": title, "description": desc,
        "url": url or f"https://{source.replace(' ', '').lower()}.example/{abs(hash(title))}",
        "urlToImage": image, "publishedAt": "2026-12-11T09:00:00Z", "_ts": ts,
        "_sig": signature(title, desc), "mood": {"label": "neutral", "score": 0},
    }


PAIRS = [
    # same event, different wording
    ("BBC News", "Israel and Hamas agree Gaza ceasefire deal", "The truce in Gaza begins on Sunday, Qatar says.",
     "Al Jazeera", "Gaza ceasefire: What we know about the Israel-Hamas deal", "Qatar and Egypt mediated the truce.", True),
    ("BBC News", "Earthquake of magnitude 7.1 strikes Japan's Noto peninsula", "Tsunami warnings issued for Ishikawa.",
     "The Guardian", "Japan earthquake: tsunami warning after 7.1 quake hits Noto", "Residents of Ishikawa told to evacuate.", True),
    ("DW", "German parliament votes to approve 2027 budget", "Bundestag passes Merz government spending plan.",
     "NPR", "Bundestag approves Germany's budget after weeks of wrangling", "Chancellor Merz's coalition won the vote.", True),
    ("BBC News", "Putin boasts of Ukraine gains at year-end news conference", "Russian president claims nuclear edge over NATO.",
     "NPR", "Putin boasts about Russia's position in Ukraine, nuclear arsenal in year-end news conference",
     "Putin claimed Russia has more battlefield nuclear weapons than NATO.", True),
    ("Al Jazeera", "Sudan's RSF accused of massacre in El Fasher", "Witnesses describe killings in North Darfur.",
     "The Guardian", "El Fasher: UN says hundreds killed as RSF seizes Darfur city", "The fall of El Fasher marks a turning point.", True),
    ("BBC News", "Apple unveils cheaper iPhone with satellite messaging", "The iPhone 18e goes on sale next month.",
     "The Guardian", "Apple launches budget iPhone 18e", "Satellite texting comes to the cheaper model.", True),
    # look-alikes that are different events
    ("BBC News", "UK inflation falls to 2.1% in November", "Bank of England expected to cut rates.",
     "NPR", "US inflation rises to 3.4% in November", "Federal Reserve weighs next move.", False),
    ("BBC News", "Trump meets Putin in Alaska for Ukraine talks", "", "Al Jazeera", "Trump says new tariffs on China start next week", "", False),
    ("The Guardian", "Climate summit opens in Brazil as leaders arrive", "", "DW", "Brazil floods: death toll climbs in Rio Grande do Sul", "", False),
    ("BBC News", "Scientists discover new species of deep-sea octopus", "", "NPR", "Scientists discover new species of frog in Ecuador", "", False),
    ("BBC News", "Floods kill 12 in Spain's Valencia region", "", "Al Jazeera", "Floods kill dozens in Nigeria's Borno state", "", False),
    ("DW", "EU fines Google over adtech practices", "", "The Guardian", "EU fines Meta over data transfers", "", False),
    ("NPR", "Police arrest suspect in Minneapolis shooting", "", "BBC News", "Police arrest suspect after Sydney stabbing", "", False),
    ("BBC News", "India election: Modi's BJP wins third term", "", "Al Jazeera", "Pakistan election: Sharif's party claims victory", "", False),
    # live India feed, 13 Dec 2026: same famous names, different events
    ("Times of India", "Rahul Gandhi arrives in Jaipur for Congress camp, holds roadshow from airport to Jawahar Circle",
     "Rahul Gandhi held a roadshow in Jaipur before attending the Congress camp for party secretaries.",
     "Hindustan Times", "'Typical of Congress mind': Nirmala Sitharaman hits back at Rahul Gandhi over Tata Sons listing",
     "She said the Tata Sons succession dispute should be resolved internally.", False),
    ("Times of India", "Rahul Gandhi arrives in Jaipur for Congress camp, holds roadshow from airport to Jawahar Circle",
     "Rahul Gandhi held a roadshow in Jaipur before attending the Congress camp for party secretaries.",
     "The Indian Express", "Congress's Jinnah faux pas gives Amit Shah ammo to target Rahul: 'Your leaders still thank him'", "", False),
    # live India feed: same event, different wording
    ("The Hindu", "Modi, Carney announce India-Canada trade deal and a new era in ties",
     "Commerce Minister Piyush Goyal said the agreement will be operational within four to five months.",
     "The Indian Express", "$48-Billion trade, jobs, task force on terrorism: India-Canada seal mega deal as Modi meets Carney", "", True),
]


@pytest.mark.parametrize("sa, ta, da, sb, tb, db, expected", PAIRS, ids=[p[1][:30] for p in PAIRS])
def test_similarity_pairs(sa, ta, da, sb, tb, db, expected):
    assert similar(art(sa, ta, da), art(sb, tb, db)) is expected
    assert similar(art(sb, tb, db), art(sa, ta, da)) is expected  # symmetric


def test_hyphenated_names_match_their_parts():
    a = art("BBC News", "Israel and Hamas agree Gaza ceasefire deal", "Qatar says the truce begins Sunday.")
    b = art("The Guardian", "Gaza truce brokered by Qatar raises hopes of hostage releases",
            "Families wait as the Israel-Hamas ceasefire deal is finalised.")
    assert {"israel", "hama"} <= set(b["_sig"][1])
    assert similar(a, b)


def test_rare_shared_name_plus_event_word_clusters():
    """'Vandalur' is in few stories, so Vandalur + tiger is enough; a ubiquitous name isn't."""
    tiger_a = art("The Hindu", "Vandalur tiger captured alive after massive 8-day search | Timeline",
                  "A 12-year-old male tiger that escaped from Arignar Anna Zoological Park in Vandalur was recaptured.")
    tiger_b = art("The Indian Express", "Escaped Vandalur Zoo tiger safely recaptured, Tamil Nadu minister announces")
    assert not similar(tiger_a, tiger_b)                     # without corpus stats: not enough evidence
    assert similar(tiger_a, tiger_b, rare_names={"vandalur"})  # rare name + "tiger": same event
    out = cluster.cluster([tiger_a, tiger_b])
    assert len(out) == 1 and out[0]["sources_count"] == 2

    # The same shape with a name that's in many stories must not merge.
    topics = ["vaccine rollout", "stadium opening", "space launch", "border wall", "chip exports", "film festival"]
    noise = [art(f"Outlet {i}", f"In {t} remarks, Trump praises team", "Trump spoke briefly.") for i, t in enumerate(topics)]
    tariffs_a = art("BBC News", "Trump tariffs on China take effect", "Trump said the duties start today.")
    tariffs_b = art("NPR", "Trump threatens tariffs on Canada over dairy", "Trump said Canada must act.")
    out = cluster.cluster([tariffs_a, tariffs_b] + noise)
    tariff_cards = [a for a in out if "tariffs" in a["title"]]
    assert len(tariff_cards) == 2 and all(a["sources_count"] == 1 for a in tariff_cards)


def test_synonyms_bridge_headline_wording():
    a = art("BBC News", "Earthquake of magnitude 7.1 strikes Japan's Noto peninsula", "Tsunami warnings issued for Ishikawa.")
    b = art("Reuters", "Japan lifts tsunami warning after strong quake hits Noto")
    assert similar(a, b)


def test_same_source_never_clusters():
    a = art("BBC News", "Israel and Hamas agree Gaza ceasefire deal")
    b = art("BBC News", "Gaza ceasefire deal: what Israel and Hamas agreed")
    assert similar(a, b) is False


def test_stories_days_apart_do_not_cluster():
    a = art("BBC News", "Earthquake strikes Japan's Noto peninsula", ts=NOW)
    b = art("NPR", "Japan earthquake hits Noto peninsula again", ts=NOW - 4 * 86400)
    assert similar(a, b) is False


def test_cluster_groups_and_picks_primary_with_image():
    stories = [
        art("BBC News", "Israel and Hamas agree Gaza ceasefire deal", "Qatar mediated the Gaza truce.", ts=NOW - 60),
        art("Al Jazeera", "Gaza ceasefire: What we know about the Israel-Hamas deal", "Qatar and Egypt mediated the truce.",
            image="https://img.example/aj.jpg", ts=NOW),
        art("DW", "EU leaders agree new climate targets", "Talks in Brussels."),
    ]
    out = cluster.cluster(stories)
    assert len(out) == 2
    gaza = next(a for a in out if a["sources_count"] == 2)
    assert gaza["source"]["name"] == "Al Jazeera"           # has the photo
    assert gaza["coverage"][0]["source"]["name"] == "BBC News"
    assert gaza["_ts"] == NOW                                # as fresh as the newest report
    climate = next(a for a in out if a["sources_count"] == 1)
    assert climate["coverage"] == []


def test_star_clustering_prevents_chaining():
    a = art("BBC News", "Earthquake hits Japan's Noto peninsula", "Ishikawa tsunami warning.")
    b = art("NPR", "Japan earthquake: Noto quake triggers tsunami warning in Ishikawa", "Ishikawa coast evacuated.")
    c = art("The Guardian", "Tsunami warning in Ishikawa lifted as evacuees return", "Ishikawa coast reopens.")
    assert similar(a, b) and not similar(a, c)
    out = cluster.cluster([a, b, c])
    assert sorted(x["sources_count"] for x in out) == [1, 2]


def test_one_version_per_source():
    out = cluster.cluster([
        art("BBC News", "Israel and Hamas agree Gaza ceasefire deal", "Qatar Gaza truce."),
        art("Al Jazeera", "Gaza ceasefire: Israel-Hamas deal explained", "Qatar Gaza truce."),
        art("Al Jazeera", "Israel Hamas Gaza ceasefire deal: live updates", "Qatar Gaza truce."),
    ])
    first = out[0]
    assert first["sources_count"] == 2
    assert len({c["source"]["name"] for c in first["coverage"]} | {first["source"]["name"]}) == 2


def test_extra_pool_only_joins_never_starts():
    own = [art("BBC News", "Earthquake of magnitude 7.1 strikes Japan's Noto peninsula", "Ishikawa warned.")]
    extra = [art("The Guardian", "Japan earthquake: tsunami warning after 7.1 quake hits Noto", "Ishikawa evacuated."),
             art("DW", "EU leaders agree new climate targets", "")]
    out = cluster.cluster(own, extra)
    assert len(out) == 1 and out[0]["sources_count"] == 2


# ------------------------------------------------------------------ via news.py
FEEDS = {
    "BBC News": """<rss version="2.0"><channel><title>BBC</title>
      <item><title>Israel and Hamas agree Gaza ceasefire deal</title><description>Qatar mediated the Gaza truce.</description>
      <link>https://www.bbc.com/news/gaza-1</link><pubDate>Fri, 11 Dec 2026 09:00:00 GMT</pubDate></item>
      <item><title>Council publishes annual budget</title><description>Spending plans.</description>
      <link>https://www.bbc.com/news/budget-1</link><pubDate>Fri, 11 Dec 2026 08:00:00 GMT</pubDate></item>
    </channel></rss>""",
    "The Guardian": """<rss xmlns:media="http://search.yahoo.com/mrss/" version="2.0"><channel><title>Guardian</title>
      <item><title>Gaza ceasefire: what we know about the Israel-Hamas deal</title><description>Qatar and Egypt brokered the Gaza truce.</description>
      <link>https://www.theguardian.com/world/gaza-1</link><pubDate>Fri, 11 Dec 2026 09:10:00 GMT</pubDate>
      <media:content width="460" url="https://i.guim.co.uk/gaza.jpg"/></item>
    </channel></rss>""",
    "Al Jazeera": """<rss version="2.0"><channel><title>AJ</title>
      <item><title>Israel-Hamas Gaza ceasefire deal takes effect as Qatar confirms truce</title><description>Gaza truce begins.</description>
      <link>https://www.aljazeera.com/news/gaza-1</link><pubDate>Fri, 11 Dec 2026 09:20:00 GMT</pubDate></item>
    </channel></rss>""",
}


@pytest.fixture
def feeds(monkeypatch):
    news._cache.clear()

    def fake_fetch(url, source):
        items = news.parse_feed(FEEDS.get(source, "<rss/>").encode(), source)
        with news._lock:
            news._cache[url] = (time.time(), items)
        return items
    monkeypatch.setattr(news, "_fetch", fake_fetch)


def test_section_returns_clustered_cards(feeds):
    data = news.get_section("top")
    gaza = [a for a in data["articles"] if "gaza" in a["title"].lower()]
    assert len(gaza) == 1
    card = gaza[0]
    assert card["sources_count"] == 3
    assert card["urlToImage"] == "https://i.guim.co.uk/gaza.jpg"   # Guardian version has the photo
    assert {c["source"]["name"] for c in card["coverage"]} == {"BBC News", "Al Jazeera"}
    json.dumps(data)                                                  # no sets/tuples leak out
    assert not any(k.startswith("_") for a in data["articles"] for k in a)


def test_other_sections_cached_coverage_is_used(feeds):
    news.get_section("top")                     # warms BBC/Guardian/AJ world feeds
    data = news.get_section("africa")           # BBC + Guardian Africa feeds (same fixtures) …
    assert any(a.get("sources_count", 1) >= 2 for a in data["articles"])


def test_search_results_are_clustered(feeds):
    results = news.search("gaza ceasefire")
    assert len(results) == 1 and results[0]["sources_count"] == 3


# ------------------------------------------------------------------ /api/article
@pytest.fixture
def client(monkeypatch):
    app_module.app.config["TESTING"] = True
    return app_module.app.test_client()


def test_article_text_for_publisher(client, monkeypatch):
    seen = {}

    def fake(url, deadline=None, cap=2.5):
        seen["cap"] = cap
        return "First paragraph.\nSecond paragraph.\n\nThird."
    monkeypatch.setattr(extract, "fetch_full_text", fake)
    r = client.get("/api/article?url=https://www.bbc.com/news/articles/abc")
    data = r.get_json()
    assert r.status_code == 200 and data["paragraphs"] == ["First paragraph.", "Second paragraph.", "Third."]
    assert "s-maxage=86400" in r.headers["Cache-Control"]    # one extraction shared by every reader
    assert seen["cap"] <= 6.0                                 # inside the 8 s budget


def test_article_endpoint_is_not_an_open_proxy(client, monkeypatch):
    monkeypatch.setattr(extract, "fetch_full_text", lambda *a, **k: pytest.fail("must not fetch"))
    assert client.get("/api/article?url=https://evil.example/page").status_code == 403
    assert client.get("/api/article?url=https://notbbc.com.evil.example/x").status_code == 403
    assert client.get("/api/article?url=javascript:alert(1)").status_code == 400
    assert client.get("/api/article").status_code == 400


def test_article_endpoint_allows_urls_we_served(client, monkeypatch):
    monkeypatch.setattr(extract, "fetch_full_text", lambda *a, **k: None)
    news.remember_urls([{"url": "https://www.reuters.example/story-1", "coverage": []}])
    r = client.get("/api/article?url=https://www.reuters.example/story-1")
    assert r.status_code == 200 and r.get_json()["text"] is None
    assert "s-maxage=600" in r.headers["Cache-Control"]      # short cache for misses


def test_service_worker_route(client):
    r = client.get("/sw.js")
    assert r.status_code == 200 and r.mimetype == "application/javascript"
    assert r.headers["Service-Worker-Allowed"] == "/" and r.headers["Cache-Control"] == "no-cache"
    body = r.get_data(as_text=True)
    assert "/bookmarks" in body and "saved.js" in body and "coverage.js" in body


def test_bookmarks_page_is_offline_shell(client):
    body = client.get("/bookmarks").get_data(as_text=True)
    assert '"view": "bookmarks"' in body and "readerSection" in body and "coverageSection" in body


def test_summary_less_story_does_not_lead_its_cluster():
    from services.cluster import cluster, signature
    def item(src, title, desc, img, ts):
        return {"source": {"name": src}, "title": title, "description": desc, "url": f"https://{src}.x/a",
                "urlToImage": img, "_ts": ts, "_sig": signature(title, desc), "publishedAt": None}
    toi = item("toi", "India and Canada sign landmark trade pact in Ottawa", "", "https://toi/img.jpg", 200)
    hindu = item("hindu", "India, Canada sign landmark trade pact after Ottawa talks",
                 "Prime Ministers Modi and Carney concluded talks in Ottawa.", None, 100)
    [card] = cluster([toi, hindu])
    assert card["source"]["name"] == "hindu"
    assert card["description"] and card["urlToImage"] == "https://toi/img.jpg"   # photo borrowed
