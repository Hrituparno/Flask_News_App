"""Edge cases from the real feeds and AI providers.

The DW and NPR fixtures follow each publisher's documented feed structure:
DW serves RDF/RSS 1.0 with <dc:date> and <dc:subject>; NPR puts its photo and
a tracking pixel inside <content:encoded> using single-quoted attributes.
"""
import json
import time

import pytest

import app as app_module
from services import extract, features, llm, news
from services.http import Deadline

DW_RDF = """<?xml version="1.0" encoding="UTF-8"?>
<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" xmlns="http://purl.org/rss/1.0/"
         xmlns:dc="http://purl.org/dc/elements/1.1/">
  <channel rdf:about="https://www.dw.com/en/">
    <title>Deutsche Welle: DW.com - All content</title>
    <link>https://www.dw.com/en/</link>
    <description>News from Germany and the world</description>
    <dc:date>2026-12-11T09:00:00Z</dc:date>
    <items><rdf:Seq>
      <rdf:li rdf:resource="https://www.dw.com/en/a-1"/><rdf:li rdf:resource="https://www.dw.com/en/a-2"/>
    </rdf:Seq></items>
  </channel>
  <item rdf:about="https://www.dw.com/en/a-1">
    <title>EU leaders agree new climate targets</title>
    <link>https://www.dw.com/en/a-1</link>
    <description>Talks in Brussels ran late into the night.</description>
    <dc:date>{date}</dc:date>
    <dc:language>en</dc:language>
    <dc:subject>Politics</dc:subject>
  </item>
  <item rdf:about="https://www.dw.com/en/a-2">
    <title>Undated DW explainer</title>
    <link>https://www.dw.com/en/a-2</link>
    <description>No item-level date on this one.</description>
    <dc:subject>Science</dc:subject>
  </item>
</rdf:RDF>"""

NPR_RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss xmlns:content="http://purl.org/rss/1.0/modules/content/" xmlns:dc="http://purl.org/dc/elements/1.1/"
     xmlns:media="http://search.yahoo.com/mrss/" version="2.0">
<channel><title>NPR Topics: World</title><link>https://www.npr.org/sections/world/</link>
<item>
  <title>Greetings from a Nairobi market</title>
  <description>Donated clothes begin a second life in Gikomba.</description>
  <pubDate>Thu, 10 Dec 2026 05:00:41 -0500</pubDate>
  <link>https://www.npr.org/2026/12/10/nairobi-market</link>
  <content:encoded><![CDATA[<img src='https://media.npr.org/assets/img/2026/12/10/gikomba_wide-7f3a.jpg?s=1400&c=100&f=jpeg' alt='Traders at Gikomba market'/><p>Donated clothes begin a second life.</p><p><a href='https://www.npr.org/2026/12/10/nairobi-market'>Continue reading</a></p><img src='https://media.npr.org/include/images/tracking/npr-rss-pixel.png?story=nx-s1-5555' />]]></content:encoded>
  <dc:creator>Emmanuel Igunza</dc:creator>
</item>
<item>
  <title>Story with only a tracking pixel</title>
  <description>No photo for this one.</description>
  <pubDate>Thu, 10 Dec 2026 04:00:00 -0500</pubDate>
  <link>https://www.npr.org/2026/12/10/no-photo</link>
  <content:encoded><![CDATA[<p>Text only.</p><img src='https://media.npr.org/include/images/tracking/npr-rss-pixel.png?story=nx-s1-6666' />]]></content:encoded>
</item>
<item>
  <title>Story with a 1x1 media tag and a real photo</title>
  <description>Media tags can carry beacons too.</description>
  <pubDate>Thu, 10 Dec 2026 03:00:00 -0500</pubDate>
  <link>https://www.npr.org/2026/12/10/media-beacon</link>
  <media:content url="https://ads.example.com/b.gif" medium="image" width="1" height="1"/>
  <content:encoded><![CDATA[<img src="https://media.npr.org/assets/img/2026/12/10/photo.jpg" width="1400" height="788">]]></content:encoded>
</item>
</channel></rss>"""


# ------------------------------------------------------------------ DW / RDF
@pytest.mark.parametrize("raw, expected", [
    ("2026-12-11T07:00:00Z", "2026-12-11T07:00:00Z"),
    ("2026-12-11T08:30:00+01:00", "2026-12-11T07:30:00Z"),   # offset normalised to UTC
    ("2026-12-11T08:30+01:00", "2026-12-11T07:30:00Z"),      # W3CDTF without seconds
    ("2026-12-11T02:15:00-05:00", "2026-12-11T07:15:00Z"),
])
def test_dw_rdf_dc_date_parses_to_utc(raw, expected):
    items = news.parse_feed(DW_RDF.format(date=raw).encode(), "DW")
    first = items[0]
    assert first["title"] == "EU leaders agree new climate targets"
    assert first["publishedAt"] == expected
    assert first["description"] == "Talks in Brussels ran late into the night."


def test_dw_undated_item_borrows_channel_date():
    items = news.parse_feed(DW_RDF.format(date="2026-12-11T07:00:00Z").encode(), "DW")
    undated = next(a for a in items if a["title"] == "Undated DW explainer")
    assert undated["publishedAt"] == "2026-12-11T09:00:00Z"  # channel <dc:date>, never empty


def test_dw_dates_sort_and_age_correctly(monkeypatch):
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 2 * 3600))
    items = news.parse_feed(DW_RDF.format(date=now).encode(), "DW")
    age_hours = (time.time() - news._published({"updated_parsed": time.strptime(now, "%Y-%m-%dT%H:%M:%SZ")})[1]) / 3600
    assert items[0]["publishedAt"] == now and 1.9 < age_hours < 2.1  # renders as "2h ago"


def test_raw_date_string_fallback():
    iso, ts = news._published({"published": "2026-12-11T08:30:00+01:00"})
    assert iso == "2026-12-11T07:30:00Z" and ts > 0
    iso, _ = news._published({"published": "Thu, 10 Dec 2026 05:00:41 -0500"})
    assert iso == "2026-12-10T10:00:41Z"
    assert news._published({}) == (None, 0)


# ------------------------------------------------------------------ NPR / pixels
def test_npr_photo_from_content_encoded_and_pixel_skipped():
    items = {a["title"]: a for a in news.parse_feed(NPR_RSS, "NPR")}
    photo = items["Greetings from a Nairobi market"]["urlToImage"]
    assert photo.startswith("https://media.npr.org/assets/img/2026/12/10/gikomba_wide")
    assert "&amp;" not in photo and "npr-rss-pixel" not in photo
    assert items["Greetings from a Nairobi market"]["publishedAt"] == "2026-12-10T10:00:41Z"


def test_pixel_only_item_gets_no_image():
    items = {a["title"]: a for a in news.parse_feed(NPR_RSS, "NPR")}
    assert items["Story with only a tracking pixel"]["urlToImage"] is None  # -> gradient placeholder


def test_1x1_media_tag_is_ignored_in_favour_of_real_photo():
    items = {a["title"]: a for a in news.parse_feed(NPR_RSS, "NPR")}
    assert items["Story with a 1x1 media tag and a real photo"]["urlToImage"] == \
        "https://media.npr.org/assets/img/2026/12/10/photo.jpg"


@pytest.mark.parametrize("url, w, h, pixel", [
    ("https://media.npr.org/include/images/tracking/npr-rss-pixel.png?story=1", 0, 0, True),
    ("https://feeds.feedburner.com/~r/example/~4/abc", 0, 0, True),
    ("https://cdn.example.com/img/1x1.gif", 0, 0, True),
    ("https://cdn.example.com/spacer.gif", 0, 0, True),
    ("https://cdn.example.com/photo.jpg", 1, 1, True),
    ("javascript:alert(1)", 0, 0, True),
    ("https://cdn.example.com/google-pixel-9-review.jpg", 0, 0, False),   # real photo, not a beacon
    ("https://cdn.example.com/tracking-the-storm.jpg", 800, 450, False),
    ("https://media.npr.org/assets/img/2026/12/10/photo.jpg", 1400, 788, False),
])
def test_is_pixel(url, w, h, pixel):
    assert news._is_pixel(url, w, h) is pixel


# ------------------------------------------------------------------ JSON parsing
VALID = {"summary": ["a"], "clickbait": "Low"}


@pytest.mark.parametrize("reply", [
    json.dumps(VALID),
    "```json\n" + json.dumps(VALID) + "\n```",
    "```JSON\n" + json.dumps(VALID) + "```",
    "```" + json.dumps(VALID) + "```",
    "Here is the analysis:\n```json\n" + json.dumps(VALID, indent=2) + "\n```\nLet me know if you need more!",
    "Sure! " + json.dumps(VALID) + " Hope this helps {not json}.",
    "﻿" + json.dumps(VALID) + "<|return|>",
    "[" + json.dumps(VALID) + "]",
])
def test_parse_json_variants(reply):
    assert llm._parse_json(reply) == VALID


def test_parse_json_rejects_garbage():
    with pytest.raises(llm.LLMError):
        llm._parse_json("I cannot help with that.")


# ------------------------------------------------------------------ Groq wire format
class FakeResp:
    def __init__(self, status, payload):
        self.status_code = status
        self._payload = payload
        self.text = json.dumps(payload)

    def json(self):
        return self._payload


def ok(content):
    return FakeResp(200, {"choices": [{"message": {"role": "assistant", "content": content}}]})


@pytest.fixture
def groq_only(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test")
    for v in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GROQ_MODEL", "GROQ_MODELS"):
        monkeypatch.delenv(v, raising=False)
    sent = []
    return sent


def test_default_models_are_current():
    assert llm.DEFAULT_GROQ_MODELS[0] == "openai/gpt-oss-120b"
    assert "llama-3.3-70b-versatile" not in llm.DEFAULT_GROQ_MODELS
    assert llm.DEFAULT_GEMINI_MODEL == "gemini-flash-latest"


def test_groq_request_shape(groq_only, monkeypatch):
    def fake_post(url, timeout, json=None, headers=None):
        groq_only.append(json)
        return ok('{"x": 1}')
    monkeypatch.setattr(llm, "_post", fake_post)
    data, provider, model = llm.generate_json("Return JSON.", "hi")
    body = groq_only[0]
    assert (data, provider, model) == ({"x": 1}, "groq", "openai/gpt-oss-120b")
    assert body["model"] == "openai/gpt-oss-120b"
    assert body["response_format"] == {"type": "json_object"}
    assert body["reasoning_effort"] == "low" and body["include_reasoning"] is False
    assert "max_completion_tokens" in body and "max_tokens" not in body


def test_retired_groq_model_falls_through_to_next(groq_only, monkeypatch):
    def fake_post(url, timeout, json=None, headers=None):
        groq_only.append(json["model"])
        if json["model"] == "openai/gpt-oss-120b":
            return FakeResp(400, {"error": {"code": "model_decommissioned",
                                            "message": "The model has been decommissioned"}})
        return ok('{"x": 2}')
    monkeypatch.setattr(llm, "_post", fake_post)
    assert llm.generate_json("s", "p") == ({"x": 2}, "groq", "openai/gpt-oss-20b")
    assert groq_only == ["openai/gpt-oss-120b", "openai/gpt-oss-20b"]


def test_groq_json_validate_failed_is_salvaged(groq_only, monkeypatch):
    payload = {"error": {"code": "json_validate_failed", "message": "Failed to validate JSON",
                         "failed_generation": "```json\n{\"x\": 3}\n```"}}
    monkeypatch.setattr(llm, "_post", lambda *a, **k: FakeResp(400, payload))
    assert llm.generate_json("s", "p")[0] == {"x": 3}


def test_groq_rate_limit_is_not_treated_as_retired(groq_only, monkeypatch):
    calls = []
    def fake_post(url, timeout, json=None, headers=None):
        calls.append(json["model"])
        return FakeResp(429, {"error": {"message": "Rate limit reached for model openai/gpt-oss-120b"}})
    monkeypatch.setattr(llm, "_post", fake_post)
    with pytest.raises(llm.LLMError):
        llm.generate_json("s", "p")
    assert calls == ["openai/gpt-oss-120b"]  # don't burn the second model's quota on a 429


def test_groq_model_env_override(monkeypatch):
    monkeypatch.setenv("GROQ_MODEL", "qwen/qwen3.8-27b, openai/gpt-oss-20b")
    assert llm.groq_models() == ["qwen/qwen3.8-27b", "openai/gpt-oss-20b"]


# ------------------------------------------------------------------ end to end
@pytest.fixture
def client(monkeypatch):
    features._cache.clear()
    app_module._hits.clear()
    monkeypatch.setattr(extract, "fetch_full_text", lambda url, deadline=None: "Full text. " * 2000)
    app_module.app.config["TESTING"] = True
    return app_module.app.test_client()


ARTICLE = {"title": "Council approves bike lanes", "url": "https://example.com/x",
           "source": {"name": "Example"}, "description": "The vote was 7-2."}


def test_fenced_reply_from_real_http_path_stays_ai(groq_only, client, monkeypatch):
    """A valid key + a fenced/prose-wrapped reply must never fall back to the offline estimate."""
    reply = "Here you go:\n```json\n" + json.dumps({
        "summary": "- Council voted 7-2\n- Lanes run 12 km\n- Shops are split",
        "clickbait": "low", "clickbait_reason": "Plain headline.", "signals": [],
        "tone": "Objective", "framing": "Straight news.", "other_side": ["Shop owners worry about parking."],
        "missing_context": ["Crash data before and after."], "confidence": "85",
    }) + "\n```"
    prompts = []
    def fake_post(url, timeout, json=None, headers=None):
        prompts.append(json["messages"][-1]["content"])
        return ok(reply)
    monkeypatch.setattr(llm, "_post", fake_post)
    data = client.post("/api/analyze", json={"article": ARTICLE}).get_json()
    assert data["mode"] == "ai" and data["model"] == "openai/gpt-oss-120b"
    assert data["summary"] == ["Council voted 7-2", "Lanes run 12 km", "Shops are split"]
    assert data["clickbait"] == "Low" and data["confidence"] == 85
    assert len(prompts[0]) < features.CONTEXT_CHARS + 500  # article trimmed to fit Groq's 8K TPM


def test_missing_summary_keeps_ai_analysis(groq_only, client, monkeypatch):
    monkeypatch.setattr(llm, "_post", lambda *a, **k: ok(json.dumps({"clickbait": "High", "tone": "Mixed"})))
    data = client.post("/api/analyze", json={"article": ARTICLE}).get_json()
    assert data["mode"] == "ai" and data["clickbait"] == "High" and data["summary"]


def test_summary_falls_back_to_content_encoded():
    from services import news
    raw = b"""<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>
<item><title>RBI keeps repo rate unchanged at 5.5%</title><link>https://www.livemint.com/economy/rbi</link>
<description><![CDATA[<img src="https://img.example/rbi.jpg" />]]></description>
<content:encoded><![CDATA[<p>The Reserve Bank of India held its key lending rate steady on Friday.</p>]]></content:encoded>
</item></channel></rss>"""
    item = news.parse_feed(raw, "Mint")[0]
    assert item["description"] == "The Reserve Bank of India held its key lending rate steady on Friday."


def test_summary_uses_media_description():
    from services import news
    raw = b"""<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/"><channel>
<item><title>Sensex climbs 600 points</title><link>https://economictimes.indiatimes.com/markets/x.cms</link>
<description></description>
<media:description>Benchmark indices rallied as banking stocks gained on rate-cut hopes.</media:description>
</item></channel></rss>"""
    item = news.parse_feed(raw, "The Economic Times")[0]
    assert item["description"].startswith("Benchmark indices rallied")
