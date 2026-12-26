"""News archive against a real Postgres (set TEST_DATABASE_URL; CI runs a postgres service)."""
import os
import time
from datetime import datetime, timedelta, timezone

import pytest

from services import archive, news
from tests.test_lens import art

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="set TEST_DATABASE_URL to test the archive")
SCHEMA = open(os.path.join(os.path.dirname(__file__), "..", "db", "schema.sql")).read()
T0 = datetime(2026, 12, 13, 6, 0, tzinfo=timezone.utc)


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", URL)
    archive.reset_for_tests()
    conn = archive.connect(URL)
    conn.execute("DROP TABLE IF EXISTS figures, group_members, articles, story_groups, snapshots CASCADE")
    conn.execute(SCHEMA)
    yield conn
    conn.close()
    archive.reset_for_tests()


def bbc(text="Serbia factory blast kills 11, injures 25", t="2026-12-13T06:00:00Z"):
    a = art("BBC News", text, "The blast hit a factory near Belgrade in Serbia.", t)
    a["url"] = "https://bbc.example/serbia-blast"      # the same report, updated in place
    return a


def aj(t="2026-12-13T08:00:00Z"):
    return art("Al Jazeera", "Serbia factory blast kills 14 as rescuers search rubble",
               "A factory near Belgrade in Serbia exploded.", t)


def dw(t="2026-12-13T10:00:00Z"):
    return art("DW", "Serbian factory blast: death toll rises to 14 near Belgrade",
               "Rescuers in Serbia found more victims at the factory.", t)


def stories(*items):
    return news._finalize([dict(a) for a in items], interleave=False, limit=5000)


def snap(conn, items, now):
    return archive.snapshot(conn, stories(*items), now=now)


# ------------------------------------------------------------------ writing
def test_snapshot_saves_groups_and_is_safe_to_run_twice(db):
    first = snap(db, [bbc(), aj()], T0)
    again = snap(db, [bbc(), aj()], T0 + timedelta(minutes=30))
    assert first["groups"] == 1 and first["articles"] == 2 and first["new_articles"] == 2
    assert again["new_articles"] == 0
    assert db.execute("SELECT count(*) FROM group_members").fetchone()[0] == 2
    assert db.execute("SELECT count(*) FROM snapshots").fetchone()[0] == 2


def test_a_story_keeps_its_id_as_outlets_join_and_the_lead_changes(db):
    snap(db, [bbc(), aj()], T0)
    gid = db.execute("SELECT id FROM story_groups").fetchone()[0]
    snap(db, [bbc(), aj(), dw()], T0 + timedelta(hours=4))     # DW joins; the lead may change
    assert [r[0] for r in db.execute("SELECT id FROM story_groups")] == [gid]
    assert db.execute("SELECT count(*) FROM group_members WHERE group_id = %s", (gid,)).fetchone()[0] == 3


def test_figures_are_recorded_only_when_they_change(db):
    snap(db, [bbc(), aj()], T0)
    snap(db, [bbc(), aj()], T0 + timedelta(minutes=30))                     # nothing changed
    assert db.execute("SELECT count(*) FROM figures").fetchone()[0] == 2    # BBC 11, Al Jazeera 14
    update = bbc("Serbia factory blast: death toll rises to 14, BBC says")  # BBC updates its report
    result = snap(db, [update, aj()], T0 + timedelta(hours=2))
    assert result["figure_changes"] == 1
    rows = db.execute("SELECT source, figure FROM figures WHERE source = 'BBC News' ORDER BY id").fetchall()
    assert rows == [("BBC News", "11"), ("BBC News", "14")]


def test_old_stories_are_deleted_after_30_days(db):
    snap(db, [bbc(), aj()], T0)
    snap(db, [art("Mint", "Sensex closes higher on IT stocks", "Markets rose.", "2026-12-13T06:00:00Z")],
         T0 + timedelta(days=31))
    assert db.execute("SELECT count(*) FROM story_groups").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM articles WHERE source = 'BBC News'").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM figures").fetchone()[0] == 0     # cascades with the group


# ------------------------------------------------------------------ reading
def test_find_story_by_any_member_with_a_timeline(db):
    snap(db, [bbc(), aj()], T0)
    snap(db, [bbc("Serbia factory blast: death toll rises to 14, BBC says"), aj(), dw()], T0 + timedelta(hours=4))
    found = archive.find_story(archive.story_id(dw()["url"]))
    assert found["archived"] and found["sources_count"] == 3
    assert {found["source"]["name"], *(c["source"]["name"] for c in found["coverage"])} == {"BBC News", "Al Jazeera", "DW"}
    kinds = [(e["kind"], e["source"]) for e in found["timeline"]]
    assert kinds[0] == ("report", "BBC News") and ("report", "DW") in kinds
    change = next(e for e in found["timeline"] if e["kind"] == "figure")
    assert (change["source"], change["from"], change["to"]) == ("BBC News", "11", "14")


def test_unknown_story_is_none(db):
    snap(db, [bbc()], T0)
    assert archive.find_story("0000000000") is None


def test_search_finds_past_stories_and_skips_live_ones(db):
    now = datetime.now(timezone.utc)
    snap(db, [bbc(), aj()], now - timedelta(days=3))
    hits = archive.search("Serbia factory blast")
    assert len(hits) == 1 and hits[0]["sid"] == archive.story_id(hits[0]["url"])
    assert archive.search("Serbia factory blast", exclude_urls=[aj()["url"]]) == []
    assert archive.search("cricket") == []


def test_follow_across_days_sees_reports_that_joined_later(db):
    snap(db, [bbc(), aj()], T0)
    snap(db, [bbc(), aj(), dw()], T0 + timedelta(days=2))
    found = archive.follow_members([bbc()["url"]])
    assert {a["source"]["name"] for a in found[bbc()["url"]]} == {"BBC News", "Al Jazeera", "DW"}


def test_status(db):
    snap(db, [bbc(), aj()], datetime.now(timezone.utc))
    db.execute("ANALYZE")                  # totals are Postgres's estimates, kept fresh by autovacuum
    st = archive.status()
    assert st["groups"] == 1 and st["articles"] == 2 and st["minutes_since_snapshot"] == 0


# ------------------------------------------------------------------ the site never waits on it
def test_unreachable_database_fails_fast_then_cools_down(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@10.255.255.1:5432/x")   # blackholed address
    archive.reset_for_tests()
    t = time.time()
    assert archive.find_story("0123456789") is None
    assert time.time() - t < archive.READ_BUDGET + 0.5
    t = time.time()
    assert archive.search("anything") is None            # cooling down: no second wait
    assert time.time() - t < 0.05
    archive.reset_for_tests()


def test_no_database_url_means_no_archive(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert not archive.enabled() and archive.find_story("0123456789") is None


# ------------------------------------------------------------------ the app on top of the archive
@pytest.fixture
def client(db, monkeypatch):
    import app as webapp
    from services import story
    monkeypatch.setattr(news, "fetch_all_feeds", lambda: [])          # today's feeds: nothing
    story._pool.update(at=0.0, stories=[], index={})
    yield webapp.app.test_client()
    story._pool.update(at=0.0, stories=[], index={})


def test_story_that_left_the_feeds_opens_from_the_archive(db, client):
    snap(db, [bbc(), aj()], T0)
    snap(db, [bbc("Serbia factory blast: death toll rises to 14, BBC says"), aj(), dw()], T0 + timedelta(hours=4))
    r = client.get(f"/story/{archive.story_id(aj()['url'])}/serbia-factory-blast")
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and "From the archive" in html
    assert "How this developed" in html and "changed its deaths figure: 11 → <strong>14</strong>" in html
    assert client.get(f"/story/{archive.story_id(aj()['url'])}/image.png").headers["Content-Type"] == "image/png"


def test_search_adds_the_past_30_days(db, client, monkeypatch):
    monkeypatch.setattr(news, "search_with_meta", lambda kw, use_gdelt=None: ([], "off"))
    snap(db, [bbc(), aj()], datetime.now(timezone.utc) - timedelta(days=5))
    data = client.get("/api/search?q=serbia+factory+blast").get_json()
    assert len(data["articles"]) == 1 and data["articles"][0]["archived"]
    assert "1 from the past 30 days" in data["note"]


def test_follow_across_days(db, client):
    snap(db, [bbc(), aj()], T0)
    snap(db, [bbc(), aj(), dw()], T0 + timedelta(days=3))
    body = {"stories": [{"id": "s1", "title": bbc()["title"], "seen": [bbc()["url"], aj()["url"]]}]}
    [res] = client.post("/api/follow/check", json=body).get_json()["stories"]
    assert [a["source"]["name"] for a in res["new"]] == ["DW"]       # the report that joined later


def test_status_reports_the_archive(db, client):
    snap(db, [bbc()], datetime.now(timezone.utc))
    db.execute("ANALYZE")
    st = client.get("/api/status").get_json()["archive"]
    assert st["groups"] == 1 and st["minutes_since_snapshot"] == 0


def test_site_works_when_the_archive_is_down(client, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@10.255.255.1:5432/x")
    archive.reset_for_tests()
    r = client.get("/story/0123456789/serbia-factory-blast")
    assert r.status_code == 404                                       # the normal not-found page, quickly
    assert client.get("/api/status").get_json()["archive"] == {"error": "unreachable"}


# ------------------------------------------------------------------ snapshot runs on the site, signed
def test_signatures(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:secret@host/db")
    now = 1_800_000_000
    sig = archive.sign(now)
    assert archive.signature_ok(now, sig, now=now + 10)
    assert not archive.signature_ok(now, sig, now=now + archive.SIGNATURE_MAX_AGE + 1)   # expired
    assert not archive.signature_ok(now + 1, sig, now=now)                               # other timestamp
    assert not archive.signature_ok(now, "0" * 64, now=now) and not archive.signature_ok("x", sig, now=now)
    assert "secret" not in sig
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:other@host/db")
    assert not archive.signature_ok(now, sig, now=now)                                   # another database's key


def test_snapshot_endpoint_needs_a_signature_and_saves(db, client, monkeypatch):
    monkeypatch.setattr(news, "fetch_all_feeds", lambda budget=None: [dict(a) for a in (bbc(), aj())])
    assert client.post("/api/archive/snapshot").status_code == 403
    ts = int(time.time())
    r = client.post("/api/archive/snapshot", headers={"X-Snapshot-Time": str(ts), "X-Snapshot-Signature": archive.sign(ts)})
    data = r.get_json()
    assert r.status_code == 200 and data["ok"] and data["groups"] == 1 and data["outlets"] == 2
    assert r.headers["Cache-Control"] == "no-store"


def test_script_falls_back_to_running_here(db, monkeypatch, capsys):
    import json as _json
    import scripts.snapshot as script
    monkeypatch.setattr(news, "fetch_all_feeds", lambda budget=None: [dict(a) for a in (bbc(), aj())])
    assert script.main(["snapshot.py", "--via", "http://127.0.0.1:9"]) == 0      # nothing listens there
    out = _json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert out["ok"] and out["ran_on"] == "github"


# ------------------------------------------------------- visitors top it up
def test_refresh_runs_only_when_stale_and_only_once(db, client, monkeypatch):
    calls = []
    monkeypatch.setattr(news, "fetch_all_feeds", lambda budget=None: calls.append(1) or [dict(a) for a in (bbc(), aj())])
    first = client.post("/api/archive/refresh").get_json()        # empty archive: stale
    assert first["ran"] is True and first["ok"] is True and len(calls) == 1
    again = client.post("/api/archive/refresh").get_json()
    assert again == {"ran": False, "reason": "fresh"} and len(calls) == 1   # answered from memory
    archive.reset_for_tests()                                      # a new server instance
    fresh = archive.refresh_if_stale()
    assert fresh["ran"] is False and fresh["reason"] == "fresh" and len(calls) == 1


def test_refresh_after_an_hour(db, monkeypatch):
    monkeypatch.setattr(news, "fetch_all_feeds", lambda budget=None: [dict(a) for a in (bbc(), aj())])
    snap(db, [bbc()], datetime.now(timezone.utc) - timedelta(minutes=90))
    assert archive.refresh_if_stale()["ran"] is True
    assert db.execute("SELECT count(*) FROM snapshots").fetchone()[0] == 2


def test_refresh_backs_off_while_another_request_holds_the_lock(db, monkeypatch):
    monkeypatch.setattr(news, "fetch_all_feeds", lambda budget=None: pytest.fail("must not fetch"))
    other = archive.connect(URL)
    other.execute("SELECT pg_advisory_lock(%s)", (archive._REFRESH_LOCK_KEY,))
    try:
        assert archive.refresh_if_stale() == {"ran": False, "reason": "busy"}
    finally:
        other.close()


def test_refresh_never_breaks_the_site(monkeypatch, client):
    monkeypatch.setenv("DATABASE_URL", "postgresql://nobody@127.0.0.1:1/none")
    archive.reset_for_tests()
    body = client.post("/api/archive/refresh")
    assert body.status_code == 200 and body.get_json()["reason"] == "error"
    archive.reset_for_tests()


# ------------------------------------------------- the database waking up
def slow_connect(monkeypatch, seconds):
    real = archive.connect
    monkeypatch.setattr(archive, "connect", lambda url=None, timeout=5: time.sleep(seconds) or real(url, timeout))


def test_status_waits_out_a_waking_database(db, monkeypatch):
    snap(db, [bbc()], datetime.now(timezone.utc))
    archive.reset_for_tests()
    slow_connect(monkeypatch, 2.0)                    # longer than a reader may wait
    st = archive.status()
    assert st is not None and st["minutes_since_snapshot"] == 0


def test_a_slow_read_only_pauses_the_archive_briefly(db, monkeypatch):
    snap(db, [bbc()], T0)
    sid = archive.story_id(bbc()["url"])
    archive.reset_for_tests()
    slow_connect(monkeypatch, 2.0)
    t = time.time()
    assert archive.find_story(sid) is None            # the reader doesn't wait for the wake-up
    assert time.time() - t < archive.READ_BUDGET + 0.5
    assert archive._down_until - time.time() <= archive.SLOW_COOLDOWN
    time.sleep(1.0)                                    # the connection finishes opening meanwhile
    archive._down_until = 0.0                          # ...and the short pause has passed
    assert archive.find_story(sid) is not None
