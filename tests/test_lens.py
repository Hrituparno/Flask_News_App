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
    assert 'data-category="blindspots"' in html and "gap-glyph" in html and "Blindspots</a>" in html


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


# ------------------------------------------- event-level check (real, 13 Dec 2026)
GOYAL_ANGLE = [
    art("The Economic Times", "India-Canada trade deal: 70 billion Canadian dollars only our first benchmark, says Piyush Goyal",
        "India and Canada concluded CEPA negotiations, with Piyush Goyal predicting bilateral trade would exceed "
        "70 billion Canadian dollars by 2030.", "2026-12-13T01:26:37Z"),
    art("Hindustan Times", "Jaishankar, Canadian FM Anita Anand sign defence security pact, discuss talent mobility",
        "Jaishankar and Canadian foreign minister Anita Anand signed the GSOIA security pact.", "2026-12-13T05:54:53Z"),
    art("BusinessLine", "Modi, Carney to push India-Canada trade pact in Ottawa",
        "PM's first bilateral Canada visit in 11 years; talks to also cover critical minerals.", "2026-12-11T14:34:32Z"),
]
BBC_TARIFFS = art("BBC News", "Canada and India will cut or eliminate most bilateral tariffs, Carney says",
                  "Leaders for the two countries say they have successfully concluded negotiations on a trade deal.",
                  "2026-12-13T03:36:30Z")
BBC_SPY = art("BBC News", "Canada has been quietly building its first ever foreign spy service, Carney says",
              "Canada is the only G7 nation without its own dedicated foreign spy service.", "2026-12-10T18:01:01Z")
BJP_EXEC = [
    art("Times of India", "BJP reconstitutes National Executive Committee, brings in Raghav Chadha, Jakhar and others",
        "New entrants include Manohar Lal Khattar and Sunil Jakhar.", "2026-12-13T08:59:30Z"),
    art("The Hindu", "BJP reconstitutes National Executive Committee; brings in Nadda, Raghav Chadha",
        "Raghav Chadda and Sunil Jakhar are among the entrants.", "2026-12-13T10:31:13Z"),
]


def test_an_angle_of_a_story_covered_abroad_is_not_a_blindspot():
    # BBC covered the trade deal; its report just landed in another group.
    spread = lens.lens(GOYAL_ANGLE, pool=GOYAL_ANGLE + [BBC_TARIFFS])
    assert "blindspot" not in spread
    assert spread["elsewhere"] == ["BBC News"]


def test_names_alone_do_not_make_it_the_same_event():
    # Canada + Carney, but a spy agency is not a trade deal.
    spread = lens.lens(GOYAL_ANGLE, pool=GOYAL_ANGLE + [BBC_SPY])
    assert spread["blindspot"] == "india" and "elsewhere" not in spread


def test_domestic_story_stays_a_blindspot_beside_unrelated_world_news():
    spread = lens.lens(BJP_EXEC, pool=BJP_EXEC + [BBC_TARIFFS, BBC_SPY])
    assert spread["blindspot"] == "india"


def test_old_reports_do_not_count_as_coverage():
    stale = dict(BBC_TARIFFS, _ts=BBC_TARIFFS["_ts"] - 9 * 86400)
    assert lens.lens(GOYAL_ANGLE, pool=GOYAL_ANGLE + [stale])["blindspot"] == "india"


def test_world_blindspot_also_checks_indian_coverage():
    kashmir = [
        art("BBC News", "Journalists detained by police in Kashmir", "Police in Kashmir's Srinagar held two reporters."),
        art("The Guardian", "Police detain journalists in Kashmir", "Two reporters were held in Srinagar, Kashmir."),
    ]
    hindu = art("The Hindu", "Two journalists detained in Srinagar, Kashmir Press Club protests",
                "The Kashmir Press Club condemned the detention of the journalists by Srinagar police.")
    assert lens.lens(kashmir, pool=kashmir)["blindspot"] == "world"
    spread = lens.lens(kashmir, pool=kashmir + [hindu])
    assert spread["elsewhere"] == ["The Hindu"] and "blindspot" not in spread


def test_cluster_passes_the_whole_pool_to_the_lens():
    stories = cluster(GOYAL_ANGLE + [BBC_TARIFFS])
    goyal = next(s for s in stories if "Goyal" in s["title"] or "Goyal" in str(s.get("coverage")))
    assert "blindspot" not in goyal["lens"]


# ------------------------------- second live pass (13 Dec 2026): what still slipped through
SIGNING_GROUP = [
    art("Mint", "Done deal: India and Canada announce free trade agreement",
        "Much of India's industrial exports already enter Canada duty-free or at low tariffs.", "2026-12-12T22:19:49Z"),
    art("The Indian Express", "India, Canada sign $48-billion landmark trade pact, PM Modi calls it 'historic milestone'",
        "", "2026-12-13T01:46:46Z"),
    art("Hindustan Times", "India-Canada trade pact: 5 key takeaways from the landmark deal",
        "While the agreement offers tariff concessions across several sectors, India has kept sensitive "
        "agricultural products outside its commitments.", "2026-12-13T05:22:49Z"),
]
DW_DEAL = art("DW", "India, Canada end trade talks to cut tariffs, Carney says",
              "Prime ministers Mark Carney and Narendra Modi announced the conclusion of talks over a free trade "
              "agreement that will cut or eliminate tariffs on 95% of trade.", "2026-12-12T22:24:00Z")

TIGER_WORLD = [
    art("The Guardian", "Elephants deployed as part of massive hunt for man-eating tiger that escaped zoo in India",
        "The Bengal tiger known as T37 slipped out of his enclosure at a Tamil Nadu zoo.", "2026-12-09T06:37:56Z"),
    art("BBC News", "Elephants join search for Indian tiger on the loose for six days",
        "Hundreds of officials, commandos and wildlife trackers are looking for the tiger in southern India.",
        "2026-12-10T09:53:36Z"),
]
TIGER_INDIA = art("The Indian Express", "Man-eating tiger that escaped from zoo near Chennai caught after 8 days",
                  "The tiger escaped from the Vandalur rescue centre and was caught after a hunt.", "2026-12-10T20:44:23Z")


def test_one_shared_name_and_three_event_words_is_the_same_event():
    spread = lens.lens(SIGNING_GROUP, pool=SIGNING_GROUP + [DW_DEAL])
    assert spread.get("elsewhere") == ["DW"] and "blindspot" not in spread


def test_same_event_with_no_shared_names_via_rare_words():
    # "Tamil Nadu zoo" vs "zoo near Chennai": no shared names, but tiger/zoo/escaped/man-eating.
    spread = lens.lens(TIGER_WORLD, pool=TIGER_WORLD + [TIGER_INDIA])
    assert spread.get("elsewhere") == ["The Indian Express"] and "blindspot" not in spread


def test_rbi_is_never_merged_with_the_bank_of_england():
    rbi = [
        art("Mint", "RBI hikes repo rate by 25 basis points to fight inflation", "The RBI raised rates again."),
        art("The Economic Times", "RBI raises repo rate, signals more hikes as inflation bites", "Rates rise."),
    ]
    boe = art("BBC News", "Bank of England hikes interest rate to fight inflation", "Rates rise by 25 basis points.")
    # Same words, different central bank. On a real day other reports use them too.
    others = [art("BusinessLine", "Bond yields rise 5 basis points ahead of policy", "Rates and inflation in focus."),
              art("NPR", "Fed signals rate hike to fight sticky inflation", "Markets rise."),
              art("The Guardian", "ECB holds rates as inflation eases", "Analysts expect a hike of 25 basis points.")]
    pool = rbi + [boe] + others
    assert lens.lens(rbi, pool=pool)["blindspot"] == "india"


def test_indian_ocean_is_not_india():
    assert not lens.about_india([{"title": "Tropical cyclone in Indian Ocean makes meteorological history"}])
    assert lens.about_india([{"title": "Elephants join search for Indian tiger"}])


def test_a_running_story_covered_days_earlier_counts():
    # BBC covered the tiger hunt on 10 Dec; Indian outlets cover the recapture on 13 Dec.
    india = [
        art("The Indian Express", "Man-eating tiger that escaped from zoo near Chennai caught after 8 days",
            "The tiger escaped from the Vandalur centre.", "2026-12-13T00:44:23Z"),
        art("The Hindu", "Escaped man-eating tiger recaptured near Vandalur zoo in Chennai",
            "The tiger escaped on December 5.", "2026-12-13T08:19:03Z"),
    ]
    spread = lens.lens(india, pool=india + TIGER_WORLD)
    # The Guardian shares man-eating/escaped/zoo/tiger; BBC's "Indian tiger on the loose" only "tiger".
    assert spread.get("elsewhere") == ["The Guardian"] and "blindspot" not in spread


def test_stale_groups_are_not_judged():
    # Newest news in the pool is 13 Dec; a group last reported on 9-10 Dec is too old to call one-sided.
    newer = art("Mint", "Sensex closes higher", "", "2026-12-13T09:00:00Z")
    spread = lens.lens(TIGER_WORLD, pool=TIGER_WORLD + [newer])
    assert spread["kind"] == "world" and "blindspot" not in spread
