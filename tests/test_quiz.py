"""Current Affairs quiz and glossary: built from real 13 Dec 2026 headlines."""
import re
from datetime import datetime

import pytest

import app as webapp
from services import glossary, news, quiz

NOW = datetime.fromisoformat("2026-12-13T18:00:00+05:30")


def S(src, title, desc="", t="2026-12-13T06:00:00Z", n=1, cov=()):
    return {"source": {"name": src}, "title": title, "description": desc, "publishedAt": t,
            "url": f"https://example.com/{abs(hash(title))}", "sources_count": n,
            "coverage": [{"source": {"name": s}, "title": tt, "description": d} for s, tt, d in cov]}


TRADE = S("The Indian Express", "India, Canada sign $48-billion landmark trade pact, PM Modi calls it 'historic milestone'",
          t="2026-12-13T01:46:46Z", n=5)
APPAREL = S("BusinessLine", "India-Canada CEPA may lift apparel exports by 25%, open up $13-billion Canadian market",
            t="2026-12-13T10:40:25Z", n=3)
DGCA = S("Times of India", "DGCA asks airlines to strengthen IT backup systems, report major outages within 2 hours",
         t="2026-12-13T09:30:52Z", n=3)
ZOJI = S("Hindustan Times", "Over 1,000 people stranded at Zoji La due to heavy snowfall rescued", n=2)
BSF = S("Hindustan Times", "BSF busts trans-border terror tunnel dug 150 meters into Indian territory in J&K's Samba", n=3)
PHOGAT = S("The Hindu", "Delhi High Court allows Vinesh Phogat to participate in Haryana wrestling trials amid WFI suspension",
           n=2, cov=[("Hindustan Times", "Delhi high court allows Vinesh Phogat to take part in Haryana wrestling trials", "")])
RBI = S("Mint", "RBI hikes repo rate by 25 basis points to 6.25% as inflation stays high", n=4)
MSME = S("The Economic Times", "India-Canada CEPA to open Rs 4.65 lakh crore market for Indian MSMEs: CTI", n=3)
GURDWARA = S("The Hindu", "Gujarat gurdwara row: Mann meets Punjab Guv, seeks punishment in 'sacrilege' incident", n=3)
SERBIA = S("BBC News", "Serbia factory blast kills 11, injures 25", n=2)
BJP = S("Times of India", "BJP reconstitutes National Executive Committee, brings in Raghav Chadha, Jakhar and others", n=3,
        cov=[("The Hindu", "BJP reconstitutes National Executive Committee; brings in Nadda, Raghav Chadha", "")])
UDIT = S("Hindustan Times", "Congress leader Udit Raj appeals to Mamata Banerjee to rejoin party after Abhishek convoy attack",
         "Udit Raj said Mamata Banerjee should retain her political influence", n=1)
DAY = [TRADE, APPAREL, DGCA, ZOJI, BSF, PHOGAT, RBI, MSME, GURDWARA, SERBIA, BJP, UDIT]


# ------------------------------------------------------------------ figures
@pytest.mark.parametrize("title, expected", [
    ("India, Canada sign $48-billion landmark trade pact", [("48", "money")]),
    ("CEPA may lift apparel exports by 25%, open up $13-billion market", [("25", "percent"), ("13", "money")]),
    ("RBI hikes repo rate by 25 basis points to 6.25%", [("25", "bps"), ("6.25", "percent")]),
    ("Over 1,000 people stranded at Zoji La", [("1,000", "count")]),
    ("Serbia factory blast kills 11, injures 25", [("11", "count"), ("25", "count")]),
    ("BJP names 95-member national executive", [("95", "count")]),
    ("Rs 4.65 lakh crore market for MSMEs", [("4.65", "money")]),
])
def test_figures_found_with_their_unit(title, expected):
    got = [(m.group(1), quiz._figure_context(title, m.start(), m.end())) for m in quiz._NUM.finditer(title)]
    assert [g for g in got if g[1]] == expected


@pytest.mark.parametrize("title", [
    "Sri Lankan President to be chief guest at Republic Day 2027",          # a year
    "Chief guest at 78th Republic Day celebrations",                          # ordinal
    "16-year-old wins chess title",                                           # age
    "India-Canada trade pact: 5 key takeaways from the landmark deal",        # no unit: a listicle count
    "Report major outages within 2 hours",                                    # a duration
])
def test_numbers_without_a_unit_are_not_asked(title):
    assert not quiz.figure_questions({"title": title})


def test_figure_question_blanks_only_the_number():
    [q] = quiz.figure_questions(TRADE)
    assert q["prompt"].startswith("India, Canada sign $____-billion landmark") and q["answer"] == "48"


def test_rates_tied_to_a_named_measure():
    qs = quiz.figure_questions(RBI)
    assert {q["kind"] for q in qs} == {"rate"} and all("repo rate" in q["stem"] for q in qs)


def test_rate_options_sit_a_quarter_point_apart():
    import random
    opts = quiz.figure_options("6.25", "percent", random.Random(1))
    assert all(re.fullmatch(r"\d+\.\d\d", o) for o in opts)
    assert all(0.25 <= abs(float(o) - 6.25) <= 1 for o in opts)


def test_whole_number_rates_sit_one_to_three_points_away():
    import random
    opts = quiz.figure_options("6", "percent", random.Random(2))
    assert all(o.isdigit() and 1 <= abs(int(o) - 6) <= 3 for o in opts)


@pytest.mark.parametrize("token, value, out", [("1,000", 1500, "1,500"), ("1,00,000", 150000, "1,50,000"),
                                               ("4.65", 9.3, "9.30"), ("48", 72.4, "72")])
def test_options_are_written_like_the_real_figure(token, value, out):
    assert quiz._format_like(token, value) == out


# ------------------------------------------------------------------ names
def test_place_acronym_and_person_spans():
    assert ("Haryana", "state") in quiz.name_spans(PHOGAT["title"])
    assert ("Vinesh Phogat", "person") in quiz.name_spans(PHOGAT["title"])
    assert ("DGCA", "acronym") in quiz.name_spans(DGCA["title"])
    assert ("Raghav Chadha", "person") in quiz.name_spans(BJP["title"])


def test_not_names():
    spans = dict(quiz.name_spans(BSF["title"]) + quiz.name_spans(MSME["title"]) + quiz.name_spans(DGCA["title"]))
    assert "K's Samba" not in spans                  # from "J&K's Samba"
    assert "MSMEs" not in spans and "CEPA" not in spans  # ideas, not organisations
    assert "IT" not in spans
    assert not any(k == "country" and n == "India" for n, k in quiz.name_spans(TRADE["title"]))


def test_a_person_needs_two_different_reports():
    _, confirmed = quiz.name_pool(DAY)
    assert {"Vinesh Phogat", "Raghav Chadha"} <= confirmed
    assert "Udit Raj" not in confirmed               # one report, even though its summary repeats the name


def test_organisation_options_come_from_the_same_family():
    import random
    by_kind, _ = quiz.name_pool(DAY)
    q = {"context": "acronym", "answer": "BSF", "prompt": BSF["title"].replace("BSF", quiz.BLANK)}
    opts = quiz.name_options(q, by_kind, random.Random(3))
    assert set(opts) <= set(quiz.ORG_FAMILIES[1]) and "RBI" not in opts


# ------------------------------------------------------------------ the answer check
def _q(**kw):
    q = {"prompt": "____ asks airlines to report outages", "answer": "DGCA", "source_text": "DGCA asks airlines to report outages",
         "options": ["DGCA", "TRAI", "SEBI", "RBI"]}
    q.update(kw)
    return q


def test_verify_accepts_a_sound_question():
    assert quiz.verify(_q())


def test_verify_drops_an_answer_missing_from_the_source():
    assert not quiz.verify(_q(answer="TRAI", options=["DGCA", "TRAI", "SEBI", "RBI"]))


def test_verify_drops_a_prompt_that_does_not_rebuild_the_source():
    assert not quiz.verify(_q(prompt="____ orders airlines to report outages"))


def test_verify_drops_a_wrong_option_that_is_also_in_the_source():
    assert not quiz.verify(_q(source_text="DGCA and TRAI ask airlines to report outages",
                              prompt="____ and TRAI ask airlines to report outages"))


def test_verify_needs_four_different_options():
    assert not quiz.verify(_q(options=["DGCA", "TRAI", "TRAI", "RBI"]))


# ------------------------------------------------------------------ the day's quiz
def test_build_makes_checked_questions_one_per_story():
    data = quiz.build(DAY, now=NOW)
    # 12 stories: Udit Raj's has no confirmed name, and 5 offer only a figure (capped at 4).
    assert data["date"] == "2026-12-13" and data["count"] == 10 - 1
    heads = [q["headline"] for q in data["questions"]]
    assert len(set(heads)) == data["count"]
    for q in data["questions"]:
        assert q["options"][q["answer_index"]] == q["answer"]
        assert q["prompt"].replace("____", q["answer"], 1) == q["headline"]


def test_same_quiz_for_everyone_on_a_date():
    a, b = quiz.build(DAY, now=NOW), quiz.build(list(reversed(DAY)), now=NOW)
    assert a == b


def test_kinds_are_capped_so_it_is_a_mix():
    kinds = [q["kind"] for q in quiz.build(DAY, now=NOW)["questions"]]
    assert kinds.count("figure") <= 4 and kinds.count("rate") <= 3 and kinds.count("name") <= 5


def test_stale_stories_are_left_out():
    old = S("BBC News", "Tiger escapes zoo, 1,200 people evacuated in Chennai", t="2026-12-10T06:00:00Z")
    assert "Tiger" not in str(quiz.build(DAY + [old], now=NOW))


def test_india_date_rolls_over_at_ist_midnight():
    assert quiz.today_ist(datetime.fromisoformat("2026-12-13T19:00:00+00:00")) == "2026-12-14"


# ------------------------------------------------------------------ routes
@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(news, "corpus", lambda: DAY)
    monkeypatch.setattr(quiz, "today_ist", lambda now=None: "2026-12-13")
    real_build = quiz.build
    monkeypatch.setattr(quiz, "build", lambda stories, **kw: real_build(stories, now=NOW))
    return webapp.app.test_client()


def test_api_quiz(client):
    r = client.get("/api/quiz")
    assert r.status_code == 200 and r.get_json()["count"] == 9
    assert "s-maxage=1800" in r.headers["Cache-Control"]


def test_current_affairs_page(client):
    html = client.get("/current-affairs").get_data(as_text=True)
    assert 'id="quizBox"' in html and "js/quiz.js" in html and f">{len(glossary.GLOSSARY)}<" in html
    assert 'class="category-link ca-link active"' in " ".join(html.split())
    assert 'og:title" content="Current Affairs quiz' in html


def test_nav_links_to_current_affairs():
    html = webapp.app.test_client().get("/bookmarks").get_data(as_text=True)
    assert 'href="/current-affairs"' in html and ">Current Affairs</a>" in html


def test_api_glossary(client):
    r = client.get("/api/glossary?v=abc")
    data = r.get_json()
    assert data["count"] == len(glossary.GLOSSARY) >= 150 and "max-age=86400" in r.headers["Cache-Control"]
    assert {"term", "category", "meaning", "aliases"} <= set(data["terms"][0])


# ------------------------------------------------------------------ glossary content
def test_glossary_names_are_unique():
    names = [n.lower() for t, _, _, a in glossary.GLOSSARY for n in [t, *a]]
    assert len(names) == len(set(names))


def test_glossary_meanings_are_one_line_and_hold_no_current_values():
    for term, _, meaning, _ in glossary.GLOSSARY:
        assert meaning.endswith(".") and len(meaning) <= 200 and "\n" not in meaning, term
        # Current rates go stale silently: "the repo rate is 6.5%" must never be here.
        # A figure anchored to a year ("adopted in 2016 with a target of 4%") is history, and fine.
        if re.search(r"\b(?:19|20)\d\d\b", meaning):
            continue
        assert not re.search(r"\b(?:rate|ratio|target|inflation|reserves|deficit)\s+(?:is|are|stands at|of)\s+\d"
                             r"|\bcurrently\b", meaning), term


def test_ambiguous_words_are_not_glossary_triggers():
    names = {n.lower() for t, _, _, a in glossary.GLOSSARY for n in [t, *a]}
    assert not {"yield", "yields", "transmission", "stance"} & names


# ------------------------------------------- live pass on the preview (13 Dec 2026, evening)
CANADA = [
    S("The Economic Times", "India, Canada target $70 billion trade by 2030, says PM Modi during Toronto address", n=2),
    S("The Economic Times", "India-Canada trade deal: 70 billion Canadian dollars only our first benchmark, says Piyush Goyal", n=3),
    S("BusinessLine", "Modi, Carney hail 'historic' free trade pact, set C$70 billion trade goal", n=3),
    S("The Economic Times", "India-Canada FTA may offer limited export gains; textiles, auto components to benefit: GTRI", n=2),
    S("Mint", "India-Canada CEPA may lift apparel exports by 25%, open up $13-billion Canadian market", n=3),
]


def test_one_big_story_cannot_fill_the_quiz():
    qs = quiz.build(CANADA + DAY, now=NOW)["questions"]
    canada = [q for q in qs if "Canada" in q["headline"]]
    assert len(canada) <= quiz.MAX_PER_TOPIC


def test_no_answer_twice():
    answers = [q["answer"] for q in quiz.build(CANADA + DAY, now=NOW)["questions"]]
    assert len(answers) == len(set(answers))


def test_topic_words_see_through_hyphens():
    assert "Canada" in quiz.topic_words("India-Canada trade pact to boost potash imports")
    assert "India" not in quiz.topic_words("India-Canada trade pact")


def test_unknown_acronyms_and_outlet_names_are_not_organisation_answers():
    ht = S("Hindustan Times", "HT Interview | Nitish Kumar remains the undisputed force: New JD(U) chief Sanjay Jha")
    assert not [q for q in quiz.name_questions(ht, set()) if q["context"] == "acronym"]
    gtri = S("The Economic Times", "India-Canada FTA may offer limited export gains: GTRI")
    assert [q["answer"] for q in quiz.name_questions(gtri, set())] == ["GTRI"]   # an industry think tank we know


def test_football_clubs_are_not_people():
    assert not [n for n, k in quiz.name_spans("Arsenal beat Man Utd as Arteta praises defence") if k == "person"]


@pytest.mark.parametrize("title", ["Over 1,000 people stranded at Zoji La rescued", "Snow shuts Rohtang Pass again",
                                   "Traffic curbs on Marine Drive for parade"])
def test_place_names_are_not_people(title):
    assert not [n for n, k in quiz.name_spans(title) if k == "person"]


def test_people_options_come_from_the_same_side_of_the_news():
    import random
    day = DAY + [
        S("BBC News", "Jacky Liang wins Hong Kong open as Liang Jie Cai retires",
          cov=[("The Guardian", "Jacky Liang takes Hong Kong title", "")]),
        S("Hindustan Times", "Nitish Kumar meets Piyush Goyal on Bihar projects",
          cov=[("Times of India", "Nitish Kumar, Piyush Goyal discuss Bihar", "")]),
    ]
    by_kind, confirmed = quiz.name_pool(day)
    [q] = [q for q in quiz.name_questions(PHOGAT, confirmed) if q["context"] == "person"]
    opts = quiz.name_options(q, by_kind, random.Random(5))
    assert "Jacky Liang" not in opts and {"Nitish Kumar", "Piyush Goyal", "Raghav Chadha"} <= set(opts)
