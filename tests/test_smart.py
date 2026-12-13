"""The no-AI analysis engine (services/smart.py) and its wiring."""
import pytest

import app as app_module
from services import extract, features, llm, smart

# A made-up news story, written for these tests.
STORY = """Harbour City council approves 12 km of protected bike lanes
Harbour City council voted 7-2 on Tuesday to build 12 km of protected bike lanes downtown, the largest cycling project in the city's history.
Mayor Lina Okafor said the lanes would "make the centre safer for everyone" and cut traffic injuries.
The project will cost $18 million, up from an earlier estimate of $11 million, according to the city's transport department.
Shop owners on Market Street are split. "We will lose 40 parking spaces outside my door," said bakery owner Tomas Reyes.
Councillor Priya Natarajan, who voted against the plan, argued the money should go to buses instead.
Construction is expected to start in March and will take about 18 months, officials said.
Cycling groups welcomed the vote, while a residents' association said it is considering a legal challenge.
Last year, 214 cyclists were injured in the city centre, compared with 180 the year before.
"""
TITLE = "Harbour City council approves 12 km of protected bike lanes"
ARTICLE = {"title": TITLE, "url": "https://news.example/bike-lanes", "source": {"name": "Example Times"},
           "description": "The council voted 7-2 for the project."}


def sentences():
    return smart.split_sentences(STORY)


def test_sentence_split_keeps_quotes_and_abbreviations():
    s = smart.split_sentences('He said "it is done." Then Mr. Smith left the U.S. office. Next one.')
    assert s == ['He said "it is done."', "Then Mr. Smith left the U.S. office.", "Next one."]


def test_summary_is_extractive_ordered_and_distinct():
    summary = smart.summarize(TITLE, sentences())
    assert len(summary) == 3
    assert all(s in STORY for s in summary)                       # quoted, never rewritten
    assert summary[0].startswith("Harbour City council voted 7-2")  # the lead
    order = [STORY.index(s) for s in summary]
    assert order == sorted(order)                                  # article order
    assert TITLE not in summary                                    # repeated headline skipped


def test_voices_finds_people_not_generic_words():
    v = smart.voices(sentences())
    assert {"Lina Okafor", "Tomas Reyes", "Priya Natarajan"} <= set(v)
    assert not {"Officials", "The", "Shop"} & set(v)


def test_voices_prefer_people_over_capital_cities():
    v = smart.voices(["Moscow said the talks failed.", "President Anna Berg said she would respond."])
    assert v == ["Anna Berg"]


def test_key_numbers():
    nums = smart.key_numbers(sentences())
    assert any("$18 million" in s for s in nums)
    assert all(s in STORY for s in nums)


@pytest.mark.parametrize("title, level", [
    ("Harbour City council approves 12 km of protected bike lanes", "Low"),
    ("Is this the end of cars downtown?", "Low"),
    ("SHOCKING: You won't believe what the council did next!", "High"),
    ("Mayor SLAMS critics in explosive row", "High"),
    ("Here's why everyone is talking about bike lanes", "Medium"),
])
def test_clickbait_levels(title, level):
    assert smart.clickbait(title, set())[0] == level


def test_headline_not_backed_by_body_raises_clickbait():
    body_terms = set(smart._terms(STORY))
    plain, _, _ = smart.clickbait(TITLE, body_terms)
    unsupported, why, _ = smart.clickbait("Celebrity chef opens floating restaurant on volcano", body_terms)
    assert plain == "Low" and unsupported in ("Medium", "High") and "appear in the article" in why


def test_tone_objective_for_attributed_reporting():
    label, framing = smart.tone(STORY, ARTICLE["url"], TITLE)
    assert label == "Objective" and "attributions" in framing


def test_tone_opinion_page_and_language():
    op = "We must act now. Clearly this plan is a disgrace and the council should be ashamed. I think it is reckless."
    assert smart.tone(op, "https://news.example/opinion/x", "Why the plan is a failure")[0] in ("Opinionated", "Mixed")


def test_other_side_uses_compare_coverage():
    cov = [{"source": {"name": "City Radio"}, "title": "Bike lanes will cost shops dearly, traders warn",
            "description": "Market Street traders fear lost trade."}]
    out = smart.other_side(ARTICLE, cov, ["Lina Okafor"])
    assert out[0].startswith("City Radio frames it as: “Bike lanes will cost shops dearly")


def test_other_side_without_coverage_names_voices_honestly():
    out = smart.other_side(ARTICLE, [], ["Lina Okafor", "Tomas Reyes"])
    assert "Lina Okafor" in out[0] and "second source" in out[1]


def test_missing_context_flags():
    gaps = smart.missing_context({"url": "https://x/live/1", "title": "Live"},
                                 "Officials allegedly delayed it, sources say.",
                                 ["Officials allegedly delayed it, sources say."], False, ["It cost 40 million."])
    joined = " ".join(gaps)
    assert len(gaps) <= 3 and "short excerpt" in joined and "live page" in joined and "unnamed" in joined


def test_analyze_shape_matches_ai_panel():
    r = smart.analyze(ARTICLE, STORY, True, [])
    for key in ("summary", "clickbait", "clickbait_reason", "signals", "tone", "framing",
                "other_side", "missing_context", "voices", "numbers", "confidence"):
        assert key in r
    assert r["confidence"] >= 65


@pytest.mark.parametrize("question, expect", [
    ("Who is quoted?", "Lina Okafor"),
    ("What are the key numbers?", "$18 million"),
    ("Summarise this story.", "Harbour City council voted 7-2"),
    ("What should I watch for next?", "expected to start in March"),
    ("How many cyclists were injured last year?", "214 cyclists"),
    ("What did Natarajan want instead?", "buses"),
])
def test_answers_come_from_the_article(question, expect):
    assert expect in smart.answer(ARTICLE, STORY, question, True)


def test_answer_admits_when_article_is_silent():
    assert "doesn’t seem to mention" in smart.answer(ARTICLE, STORY, "Did they discuss football transfers?", True)


# ------------------------------------------------------------------ wiring
@pytest.fixture
def client(monkeypatch):
    features._cache.clear()
    app_module._hits.clear()
    for v in ("GROQ_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(extract, "fetch_full_text", lambda url, deadline=None, cap=2.5: STORY)
    monkeypatch.setattr(features, "fetch_full_text", lambda url, deadline=None, cap=2.5: STORY)
    app_module.app.config["TESTING"] = True
    return app_module.app.test_client()


def test_no_key_analyze_is_smart_and_uses_full_text(client):
    data = client.post("/api/analyze", json={"article": ARTICLE}).get_json()
    assert data["mode"] == "smart" and data["full_text"] is True
    assert data["summary"][0].startswith("Harbour City council voted 7-2")
    assert "Lina Okafor" in data["voices"]


def test_coverage_in_request_becomes_other_side(client):
    art = {**ARTICLE, "url": "https://news.example/other", "coverage": [
        {"source": {"name": "City Radio"}, "title": "Traders fear bike lane plan", "description": "Shops worry.",
         "url": "ignored", "extra": "dropped"}]}
    data = client.post("/api/analyze", json={"article": art}).get_json()
    assert data["other_side"][0].startswith("City Radio frames it as")


def test_no_key_ask_is_smart(client):
    data = client.post("/api/ask", json={"article": ARTICLE, "question": "Who is quoted?"}).get_json()
    assert data["mode"] == "smart" and "Lina Okafor" in data["answer"]


def test_provider_failure_falls_back_to_smart_engine(client, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "x")

    def boom(*a, **k):
        raise llm.LLMError("429")
    monkeypatch.setattr(llm, "generate_json", boom)
    monkeypatch.setattr(llm, "generate_text", boom)
    data = client.post("/api/analyze", json={"article": {**ARTICLE, "url": "https://news.example/f"}}).get_json()
    assert data["mode"] == "fallback" and data["summary"]
    ans = client.post("/api/ask", json={"article": ARTICLE, "question": "Who is quoted?"}).get_json()
    assert ans["mode"] == "fallback" and "Okafor" in ans["answer"]


def test_ai_still_wins_when_key_present(client, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "x")
    monkeypatch.setattr(llm, "generate_json", lambda *a, **k: ({"summary": ["AI one."], "clickbait": "Low",
                                                                "tone": "Objective"}, "groq", "openai/gpt-oss-120b"))
    data = client.post("/api/analyze", json={"article": {**ARTICLE, "url": "https://news.example/ai"}}).get_json()
    assert data["mode"] == "ai" and data["summary"] == ["AI one."]


def test_page_shows_no_ai_chips_without_key(client):
    body = client.get("/bookmarks").get_data(as_text=True)
    assert "Who's quoted?" in body and "Explain like I'm 12" not in body
