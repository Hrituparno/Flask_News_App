"""Follow a story: new reports and changed figures (services/follow.py)."""
import time

import pytest

import app as app_module
from services import follow, news
from services.cluster import signature


def art(src, title, desc="", minutes_ago=10, url=None):
    ts = int(time.time()) - minutes_ago * 60
    return {"source": {"name": src}, "title": title, "description": desc, "_ts": ts,
            "url": url or f"https://{src}.example/{abs(hash(title))}", "urlToImage": None,
            "publishedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts)), "_sig": signature(title, desc)}


POOL = [
    art("bbc", "Himachal bus crash: death toll rises to 14 near Shimla", "Rescuers recovered three more bodies from the gorge.", 5),
    art("hindu", "Himachal bus accident kills 11 pilgrims near Shimla", "The bus fell into a gorge; 25 injured.", 120,
        url="https://hindu.example/first"),
    art("dw", "EU agrees new climate target for 2040", "Ministers backed a 90% emissions cut.", 30),
]
FOLLOWED = {"id": "bus", "title": "Bus plunges into gorge in Himachal near Shimla, killing 11 pilgrims",
            "description": "The bus carrying 40 pilgrims fell near Shimla.",
            "seen": ["https://hindu.example/first"],
            "figures": {"deaths": {"value": 11, "figure": "11"}}}


def test_finds_new_reports_and_changed_figures():
    [result] = follow.check([FOLLOWED], [dict(a) for a in POOL])
    assert result["matches"] == 2                                 # both bus reports, not the climate story
    assert [a["source"]["name"] for a in result["new"]] == ["bbc"]   # the Hindu one was already seen
    deaths = next(c for c in result["changes"] if c["metric"] == "deaths")
    assert (deaths["from"], deaths["figure"], deaths["source"]) == ("11", "14", "bbc")


def test_no_change_when_figures_match():
    story = dict(FOLLOWED, figures={"deaths": {"value": 14, "figure": "14"}, "injured": {"value": 25, "figure": "25"}})
    [result] = follow.check([story], [dict(a) for a in POOL])
    assert result["changes"] == []


def test_first_check_reports_figures_without_calling_them_changes():
    story = {"id": "bus", "title": FOLLOWED["title"], "description": FOLLOWED["description"]}
    [result] = follow.check([story], [dict(a) for a in POOL])
    assert result["changes"] == []
    assert result["figures"]["deaths"]["value"] == 14             # newest report wins
    assert result["new_count"] == 2


def test_latest_figures_newest_report_first():
    figs = follow.latest_figures([POOL[0], POOL[1]])
    assert figs["deaths"]["figure"] == "14" and figs["deaths"]["source"] == "bbc"
    assert figs["injured"]["figure"] == "25"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(news, "fetch_all_feeds", lambda: [dict(a) for a in POOL])
    app_module.app.config["TESTING"] = True
    return app_module.app.test_client()


def test_endpoint(client):
    data = client.post("/api/follow/check", json={"stories": [FOLLOWED]}).get_json()
    assert data["stories"][0]["new_count"] == 1


@pytest.mark.parametrize("body", [{}, {"stories": "x"}, {"stories": [{"title": ""}]}, {"stories": [1, None]}])
def test_endpoint_rejects_bad_input(client, body):
    assert client.post("/api/follow/check", json=body).status_code == 400


def test_endpoint_caps_and_sanitises(client):
    big = [dict(FOLLOWED, id=str(i), seen=["u"] * 1000, figures={"deaths": {"value": "11"}}) for i in range(50)]
    data = client.post("/api/follow/check", json={"stories": big}).get_json()
    assert len(data["stories"]) == follow.MAX_FOLLOWS
