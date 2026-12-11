import json

import pytest

import app as app_module
from services import extract, features, llm

ARTICLE = {
    "title": "City council approves new bike lanes downtown",
    "url": "https://example.com/bike-lanes",
    "source": {"name": "Example Times"},
    "description": "The council voted 7-2 to add 12 km of protected lanes. Businesses are split on the plan.",
    "content": "Supporters said the lanes will cut crashes. Some shop owners said parking losses will hurt sales. [+1200 chars]",
}


@pytest.fixture(autouse=True)
def isolate(monkeypatch):
    features._result_cache.clear()
    app_module._hits.clear()
    monkeypatch.setattr(extract, "fetch_full_text", lambda url: None)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)


@pytest.fixture
def client():
    app_module.app.config["TESTING"] = True
    return app_module.app.test_client()


@pytest.fixture
def fake_llm(monkeypatch):
    calls = []
    monkeypatch.setenv("GEMINI_API_KEY", "test")

    def gen_json(system, prompt, schema=None):
        calls.append(("json", system, prompt))
        if schema is features.BRIEFING_SCHEMA:
            ids = [int(i) for i in __import__("re").findall(r"\[id (\d+)\]", prompt)]
            return {"items": [{"id": i, "script": f"From Example Times: script {i}."} for i in ids]}
        return {
            "tone": "Objective", "confidence": 140, "framing": "Straight news.",
            "signals": ["voted 7-2"], "other_side": ["a", "b", "c", "d"], "missing_context": ["x"],
        }

    def gen_text(system, turns):
        calls.append(("text", system, turns))
        return "Answer from the article."

    monkeypatch.setattr(llm, "generate_json", gen_json)
    monkeypatch.setattr(llm, "generate_text", gen_text)
    return calls


def test_home_renders_demo_without_keys(client, monkeypatch):
    monkeypatch.setattr(app_module, "newsapi", None)
    r = client.get("/")
    assert r.status_code == 200
    body = r.get_data(as_text=True)
    assert "Demo Mode" in body and 'id="initial-data"' in body
    assert "commutePlayer" in body and "chatDrawer" in body


def test_ajax_feed_json(client, monkeypatch):
    monkeypatch.setattr(app_module, "newsapi", None)
    data = client.get("/?category=science&ajax=1").get_json()
    assert data["articles"] and all(a["demo"] for a in data["articles"])
    assert client.get("/?category=science&ajax=1&page=2").get_json()["articles"] == []


def test_analyze_ai_is_clamped(client, fake_llm):
    data = client.post("/api/analyze", json={"article": ARTICLE}).get_json()
    assert data["mode"] == "ai"
    assert data["tone"] == "Objective"
    assert data["confidence"] == 100
    assert len(data["other_side"]) == 3


def test_analyze_demo_fallback(client):
    data = client.post("/api/analyze", json={"article": {**ARTICLE, "title": "SHOCKING chaos as council slams bikes!"}}).get_json()
    assert data["mode"] == "demo"
    assert data["tone"] in features.TONES
    assert data["tone"] == "Sensationalist"


def test_analyze_failure_is_fallback(client, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test")

    def boom(*a, **k):
        raise llm.LLMError("down")
    monkeypatch.setattr(llm, "generate_json", boom)
    assert client.post("/api/analyze", json={"article": ARTICLE}).get_json()["mode"] == "fallback"


def test_briefing_keeps_order_and_caches(client, fake_llm):
    arts = [{**ARTICLE, "url": f"https://example.com/{i}", "title": f"Story {i}"} for i in range(3)]
    data = client.post("/api/briefing", json={"articles": arts}).get_json()
    assert [i["url"] for i in data["items"]] == [a["url"] for a in arts]
    assert data["items"][2]["script"].endswith("script 2.")
    n = len(fake_llm)
    client.post("/api/briefing", json={"articles": arts})
    assert len(fake_llm) == n  # second call served from cache


def test_briefing_caps_at_eight(client, fake_llm):
    arts = [{**ARTICLE, "url": f"https://example.com/{i}"} for i in range(20)]
    assert len(client.post("/api/briefing", json={"articles": arts}).get_json()["items"]) == 8


def test_briefing_demo_script_length(client):
    item = client.post("/api/briefing", json={"articles": [ARTICLE]}).get_json()["items"][0]
    assert item["script"].startswith("From Example Times:")
    assert len(item["script"].split()) <= 81


def test_ask_grounded_with_history(client, fake_llm):
    history = [{"role": "assistant", "content": "orphan"}, {"role": "user", "content": "q1"}, {"role": "assistant", "content": "a1"}]
    data = client.post("/api/ask", json={"article": ARTICLE, "question": "Explain like I'm 12", "history": history}).get_json()
    assert data["answer"] == "Answer from the article."
    _, system, turns = fake_llm[-1]
    assert "City council approves" in system
    assert turns[0] == ("user", "q1")  # leading model turn dropped
    assert turns[-1] == ("user", "Explain like I'm 12")


def test_ask_validation(client):
    assert client.post("/api/ask", json={"article": ARTICLE, "question": "  "}).status_code == 400
    assert client.post("/api/analyze", json={}).status_code == 400
    assert client.post("/api/briefing", json={"articles": "nope"}).status_code == 400


def test_summarize_legacy_route(client, fake_llm):
    assert client.post("/summarize", json=ARTICLE).get_json()["summary"] == "Answer from the article."


def test_rate_limit(client, monkeypatch):
    monkeypatch.setattr(app_module, "AI_LIMIT", 2)
    codes = [client.post("/api/analyze", json={"article": ARTICLE}).status_code for _ in range(3)]
    assert codes == [200, 200, 429]


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/admin", "http://localhost:5000", "http://169.254.169.254/latest/meta-data",
    "http://10.0.0.5/", "file:///etc/passwd", "ftp://example.com/x",
])
def test_ssrf_guard(url):
    assert extract._is_public_url(url) is False


def test_parse_json_handles_fences():
    assert llm._parse_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert llm._parse_json('Sure! {"a": 2} hope that helps') == {"a": 2}
