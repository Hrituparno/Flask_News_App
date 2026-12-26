"""News archive: 30 days of story groups in a free Neon Postgres database.

Written by scripts/snapshot.py (GitHub Actions, every 30 minutes); read by the
app for story pages that left the feeds, "How this developed" timelines,
30-day search and Follow across days.

Two promises:
  * The site never waits on the archive. Every read runs under a 1.5 s budget
    and returns None on any problem (no DATABASE_URL, a sleeping database, a
    network error); callers fall back to the live feeds. After a failure the
    archive is skipped for a minute, so a down database costs one slow request,
    not every request.
  * A story keeps one identity. Each article belongs to one group; a snapshot
    reuses the group its articles already belong to, so a story's history
    collects under one id even as outlets join and its lead headline changes.
"""
import concurrent.futures
import hashlib
import json
import logging
import os
import threading
import time
from datetime import datetime, timezone

log = logging.getLogger(__name__)

READ_BUDGET = 1.5          # seconds a page may wait for the archive
RETENTION_DAYS = 30
COOLDOWN = 60              # seconds to skip the archive after a failure
SLOW_COOLDOWN = 10         # after a timeout: Neon was waking up, and is awake a moment later
STATUS_BUDGET = 6.0        # /api/status is for monitoring, so it may wait out a wake-up
MAX_SEARCH = 20

_pool = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="archive")
_lock = threading.Lock()
_conn = None
_down_until = 0.0


def enabled():
    return bool(os.environ.get("DATABASE_URL"))


def story_id(url):
    return hashlib.sha1((url or "").encode()).hexdigest()[:10]


def connect(url=None, timeout=5):
    import psycopg   # loaded only when the archive is used
    return psycopg.connect(url or os.environ["DATABASE_URL"], connect_timeout=max(2, int(timeout)),
                           autocommit=True, prepare_threshold=None)   # no prepared statements: Neon's pooler


def _connection():
    """One connection per warm function instance, reopened when it drops."""
    global _conn
    with _lock:
        if _conn is None or _conn.closed or _conn.broken:
            _conn = connect(timeout=2)
            _conn.execute(f"SET statement_timeout = {int(READ_BUDGET * 1000)}")
        return _conn


def _read(fn, *args, budget=READ_BUDGET):
    """Run fn(conn, *args) within `budget` seconds; None on any failure or timeout.

    Neon's free tier sleeps after 5 idle minutes and takes about half a second to
    wake, so the first read after a quiet spell can time out. A timeout only pauses
    the archive briefly (the connection carries on opening in the background); a
    real error pauses it for a minute."""
    global _down_until
    if not enabled() or time.time() < _down_until:
        return None

    def job():
        conn = _connection()
        with _lock:                       # one query at a time on the shared connection
            return fn(conn, *args)

    try:
        return _pool.submit(job).result(timeout=budget)
    except concurrent.futures.TimeoutError:
        _down_until = time.time() + SLOW_COOLDOWN
        log.warning("archive read skipped (slower than %.1fs; database probably waking up)", budget)
        return None
    except Exception as e:   # noqa: BLE001 - the archive must never break a page
        _down_until = time.time() + COOLDOWN
        log.warning("archive read skipped (%s: %s)", type(e).__name__, str(e)[:120])
        return None


def _iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if dt else None


# ====================================================================== writing
def snapshot(conn, stories, now=None):
    """Save one snapshot of clustered stories (news._finalize output). Safe to run twice."""
    started = time.time()
    now = now or datetime.now(timezone.utc)
    groups = []
    for s in stories:
        members = [s] + list(s.get("coverage") or [])
        rows, seen = [], set()
        for m in members:
            if m.get("url") and m.get("title") and m["url"] not in seen:
                seen.add(m["url"])
                rows.append(m)
        if rows:
            groups.append((s, rows))
    all_ids = [story_id(m["url"]) for _, rows in groups for m in rows]

    with conn.transaction():
        cur = conn.cursor()
        cur.execute("SELECT id FROM articles WHERE id = ANY(%s)", (all_ids,))
        known = {r[0] for r in cur.fetchall()}
        cur.executemany(
            """INSERT INTO articles (id, url, source, title, description, image, published_at, first_seen, last_seen)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (id) DO UPDATE SET last_seen = EXCLUDED.last_seen, title = EXCLUDED.title,
                 description = EXCLUDED.description, image = COALESCE(EXCLUDED.image, articles.image)""",
            [(story_id(m["url"]), m["url"], m["source"]["name"], m["title"], m.get("description") or "",
              m.get("urlToImage"), m.get("publishedAt"), now, now) for _, rows in groups for m in rows])

        # Which group does each article already belong to?
        cur.execute("""SELECT gm.article_id, gm.group_id, g.first_seen FROM group_members gm
                       JOIN story_groups g ON g.id = gm.group_id WHERE gm.article_id = ANY(%s)""", (all_ids,))
        membership = {a: (g, fs) for a, g, fs in cur.fetchall()}

        group_rows, member_rows, chosen = [], [], []
        for s, rows in groups:
            ids = [story_id(m["url"]) for m in rows]
            votes = {}
            for i in ids:
                if i in membership:
                    g, fs = membership[i]
                    n, _ = votes.get(g, (0, fs))
                    votes[g] = (n + 1, fs)
            # The group most of its articles already belong to; ties go to the older group.
            gid = min(votes, key=lambda g: (-votes[g][0], votes[g][1])) if votes else story_id(s["url"])
            chosen.append((gid, s))
            group_rows.append((gid, s["title"], s["url"], now, now, len({m["source"]["name"] for m in rows}),
                               json.dumps(s.get("lens")) if s.get("lens") else None,
                               json.dumps(s.get("compare")) if s.get("compare") else None,
                               json.dumps(s.get("first")) if s.get("first") else None))
            member_rows += [(i, gid, now) for i in ids if i not in membership]
            for i in ids:
                membership.setdefault(i, (gid, now))

        cur.executemany(
            """INSERT INTO story_groups (id, title, lead_url, first_seen, last_seen, sources, lens, compare, first_report)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (id) DO UPDATE SET title = EXCLUDED.title, lead_url = EXCLUDED.lead_url,
                 last_seen = EXCLUDED.last_seen, sources = GREATEST(story_groups.sources, EXCLUDED.sources),
                 lens = EXCLUDED.lens, compare = COALESCE(EXCLUDED.compare, story_groups.compare),
                 first_report = COALESCE(EXCLUDED.first_report, story_groups.first_report)""",
            list({r[0]: r for r in group_rows}.values()))      # one row per group, the last story wins
        cur.executemany("INSERT INTO group_members (article_id, group_id, joined_at) VALUES (%s, %s, %s) "
                        "ON CONFLICT (article_id) DO NOTHING", member_rows)

        # Figures: a new row only when an outlet's figure for a metric changed.
        gids = list({g for g, _ in chosen})
        cur.execute("""SELECT DISTINCT ON (group_id, metric, source) group_id, metric, source, value
                       FROM figures WHERE group_id = ANY(%s)
                       ORDER BY group_id, metric, source, observed_at DESC""", (gids,))
        latest = {(g, m, src): v for g, m, src, v in cur.fetchall()}
        figure_rows = []
        for gid, s in chosen:
            numbers = ((s.get("compare") or {}).get("numbers") or {})
            for metric in numbers.get("metrics", []):
                for r in metric["reports"]:
                    key = (gid, metric["metric"], r["source"])
                    if key not in latest or abs(latest[key] - float(r["value"])) > 1e-9:
                        latest[key] = float(r["value"])
                        figure_rows.append((gid, metric["metric"], r["source"], float(r["value"]), r["figure"], now))
        cur.executemany("INSERT INTO figures (group_id, metric, source, value, figure, observed_at) "
                        "VALUES (%s, %s, %s, %s, %s, %s)", figure_rows)

        # 30 days, then gone: the free tier holds 0.5 GB.
        cur.execute("DELETE FROM articles WHERE last_seen < %s - make_interval(days => %s)", (now, RETENTION_DAYS))
        cur.execute("DELETE FROM story_groups WHERE last_seen < %s - make_interval(days => %s)", (now, RETENTION_DAYS))
        new_articles = len(set(all_ids) - known)
        cur.execute("INSERT INTO snapshots (taken_at, groups, articles, new_articles, seconds) "
                    "VALUES (%s, %s, %s, %s, %s)",
                    (now, len(gids), len(set(all_ids)), new_articles, round(time.time() - started, 2)))
    return {"groups": len(gids), "articles": len(set(all_ids)), "new_articles": new_articles,
            "figure_changes": len(figure_rows), "seconds": round(time.time() - started, 2)}


# ====================================================================== triggering
# The snapshot runs on Vercel, not on GitHub's servers: The Guardian and The
# Indian Express answer GitHub's (Azure) addresses with 403. GitHub Actions only
# rings the bell, with a signature both sides can make from DATABASE_URL:
#   key = HMAC(DATABASE_URL, "newsflash-snapshot-v1")   (a key for this one purpose)
#   signature = HMAC(key, timestamp)
# The database address is never sent, and a signature is good for 5 minutes.
SIGNATURE_MAX_AGE = 300


def _signing_key():
    import hmac
    return hmac.new(os.environ["DATABASE_URL"].encode(), b"newsflash-snapshot-v1", hashlib.sha256).digest()


def sign(timestamp):
    import hmac
    return hmac.new(_signing_key(), str(int(timestamp)).encode(), hashlib.sha256).hexdigest()


def signature_ok(timestamp, signature, now=None):
    import hmac
    try:
        ts = int(timestamp)
    except (TypeError, ValueError):
        return False
    if not enabled() or abs((now or time.time()) - ts) > SIGNATURE_MAX_AGE:
        return False
    return hmac.compare_digest(sign(ts), str(signature or ""))


def run_snapshot(budget=30.0, limit=5000):
    """Fetch every feed, group, save. Shared by the Vercel endpoint and scripts/snapshot.py."""
    from . import news
    stories = news._finalize(news.fetch_all_feeds(budget=budget), interleave=False, limit=limit)
    feeds = news.feeds_report()
    if not stories:
        return {"ok": False, "error": "no stories from the feeds", "feeds_ok": f"{feeds['ok']}/{feeds['checked']}"}
    sources = {m["source"]["name"] for st in stories for m in [st] + list(st.get("coverage") or [])}
    with connect(timeout=10) as conn:
        result = snapshot(conn, stories)
    return {"ok": True, **result, "outlets": len(sources), "feeds_ok": f"{feeds['ok']}/{feeds['checked']}",
            "failing": [f"{f['source']}: {f['error']}"[:160] for f in feeds["failing"]]}


# Visitors top up the archive. GitHub's free scheduler runs the snapshot Action
# every 3 to 20 hours rather than every 30 minutes, so after the page loads, the
# browser asks for a snapshot (/api/archive/refresh). Nobody waits on it, and it
# does work at most once an hour however many people ask: stale data is checked
# first, then a Postgres advisory lock lets one request through.
REFRESH_AFTER_MIN = 60
_REFRESH_LOCK_KEY = 0x6E66_7871        # any fixed number; "nfxq"
_fresh_until = 0.0                      # in-process: no database query while we know it's fresh


def refresh_if_stale(max_age_min=REFRESH_AFTER_MIN, budget=20.0, now=None):
    global _fresh_until
    now = now or time.time()
    if not enabled():
        return {"ran": False, "reason": "disabled"}
    if now < _fresh_until:
        return {"ran": False, "reason": "fresh"}
    try:
        with connect(timeout=5) as conn:
            if not conn.execute("SELECT pg_try_advisory_lock(%s)", (_REFRESH_LOCK_KEY,)).fetchone()[0]:
                _fresh_until = now + 120          # someone else is taking it right now
                return {"ran": False, "reason": "busy"}
            try:
                last = conn.execute("SELECT max(taken_at) FROM snapshots").fetchone()[0]
                age_min = (datetime.now(timezone.utc) - last).total_seconds() / 60 if last else None
                if age_min is not None and age_min < max_age_min:
                    _fresh_until = now + (max_age_min - age_min) * 60
                    return {"ran": False, "reason": "fresh", "minutes_since_snapshot": round(age_min)}
                result = run_snapshot(budget=budget)
                if result.get("ok"):
                    _fresh_until = now + max_age_min * 60
                return {"ran": True, **result}
            finally:
                conn.execute("SELECT pg_advisory_unlock(%s)", (_REFRESH_LOCK_KEY,))
    except Exception as exc:                  # the archive must never break the site
        _fresh_until = now + 300
        return {"ran": False, "reason": "error", "error": type(exc).__name__}


# ====================================================================== reading
_GROUP_SQL = """
SELECT g.id, g.title, g.lead_url, g.first_seen, g.last_seen, g.sources, g.lens, g.compare, g.first_report
FROM group_members gm JOIN story_groups g ON g.id = gm.group_id WHERE gm.article_id = %s"""
_MEMBERS_SQL = """
SELECT a.id, a.url, a.source, a.title, a.description, a.image, a.published_at, gm.joined_at
FROM group_members gm JOIN articles a ON a.id = gm.article_id
WHERE gm.group_id = %s ORDER BY COALESCE(a.published_at, gm.joined_at)"""
_FIGURES_SQL = """
SELECT metric, source, value, figure, observed_at FROM figures WHERE group_id = %s ORDER BY observed_at, id"""


def _article(row):
    _id, url, source, title, desc, image, published, joined = row
    return {"title": title, "description": desc or "", "url": url, "source": {"name": source},
            "publishedAt": _iso(published) or _iso(joined), "urlToImage": image, "joinedAt": _iso(joined)}


def _load_group(conn, sid):
    row = conn.execute(_GROUP_SQL, (sid,)).fetchone()
    if not row:
        return None
    gid, title, lead_url, first_seen, last_seen, sources, lens, compare, first = row
    members = [_article(r) for r in conn.execute(_MEMBERS_SQL, (gid,)).fetchall()]
    figures = conn.execute(_FIGURES_SQL, (gid,)).fetchall()
    lead = next((m for m in members if m["url"] == lead_url), members[-1] if members else None)
    if lead is None:
        return None
    story = {**lead, "coverage": [m for m in members if m is not lead], "sources_count": sources,
             "compare": compare, "lens": lens, "first": first, "archived": True,
             "group_id": gid, "firstSeen": _iso(first_seen), "lastSeen": _iso(last_seen)}
    story["title"] = title
    return story, members, figures


def timeline(members, figures):
    """'How this developed': first reports by outlet and every change in a figure, oldest first."""
    events = []
    for m in members:
        events.append({"at": m["publishedAt"], "kind": "report", "source": m["source"]["name"],
                       "title": m["title"], "url": m["url"]})
    previous = {}
    for metric, source, value, figure, observed in figures:
        key = (metric, source)
        if key in previous and abs(previous[key][0] - value) > 1e-9:
            events.append({"at": _iso(observed), "kind": "figure", "source": source, "metric": metric,
                           "from": previous[key][1], "to": figure})
        previous[key] = (value, figure)
    events.sort(key=lambda e: e["at"] or "")
    return events


def find_story(sid):
    """The archived story group holding article `sid`, shaped like a live story, plus its timeline."""
    def q(conn):
        got = _load_group(conn, sid)
        if not got:
            return None
        story, members, figures = got
        story["timeline"] = timeline(members, figures)
        return story
    return _read(q)


def story_timeline(sid):
    """Just the timeline, for a story page that is still live."""
    def q(conn):
        got = _load_group(conn, sid)
        return timeline(got[1], got[2]) if got else None
    return _read(q)


def search(keyword, exclude_urls=(), days=RETENTION_DAYS, limit=MAX_SEARCH):
    """Story groups from the past `days` matching `keyword`, best match first, as story dicts."""
    def q(conn):
        rows = conn.execute("""
            SELECT DISTINCT ON (gm.group_id) gm.group_id, a.id, ts_rank(a.search, query) AS rank
            FROM articles a JOIN group_members gm ON gm.article_id = a.id,
                 websearch_to_tsquery('english', %s) query
            WHERE a.search @@ query AND a.last_seen > now() - make_interval(days => %s)
            ORDER BY gm.group_id, rank DESC""", (keyword, days)).fetchall()
        rows.sort(key=lambda r: -r[2])
        out = []
        for _gid, aid, _rank in rows[:limit * 2]:
            got = _load_group(conn, aid)
            if not got:
                continue
            story = got[0]
            urls = {story["url"]} | {c["url"] for c in story["coverage"]}
            if urls & set(exclude_urls):
                continue                                   # already in the live results
            story["sid"] = story_id(story["url"])
            out.append(story)
            if len(out) >= limit:
                break
        return out
    return _read(q)


def follow_members(urls):
    """{url: [every report in that url's story group]} for Follow across days."""
    ids = [story_id(u) for u in urls][:300]
    if not ids:
        return {}

    def q(conn):
        rows = conn.execute("""
            SELECT seen.article_id, a.url, a.source, a.title, a.description, a.image, a.published_at, gm.joined_at
            FROM group_members seen
            JOIN group_members gm ON gm.group_id = seen.group_id
            JOIN articles a ON a.id = gm.article_id
            WHERE seen.article_id = ANY(%s)""", (ids,)).fetchall()
        by_id = {}
        for seen_id, *rest in rows:
            by_id.setdefault(seen_id, []).append(_article((None, *rest)))
        return {u: by_id.get(story_id(u), []) for u in urls}
    return _read(q)


def status():
    """Cheap on purpose: it's what monitoring hits after the database has slept.
    Totals are Postgres's own estimates (no table scans), refreshed as it vacuums."""
    def q(conn):
        row = conn.execute("""
            SELECT (SELECT max(taken_at) FROM snapshots),
                   (SELECT min(taken_at) FROM snapshots WHERE taken_at > now() - %s * interval '1 day'),
                   (SELECT GREATEST(reltuples, 0)::bigint FROM pg_class WHERE oid = 'story_groups'::regclass),
                   (SELECT GREATEST(reltuples, 0)::bigint FROM pg_class WHERE oid = 'articles'::regclass)""",
                           (RETENTION_DAYS,)).fetchone()
        last, oldest, groups, articles = row
        return {"last_snapshot": _iso(last), "groups": groups, "articles": articles, "since": _iso(oldest),
                "minutes_since_snapshot": round((datetime.now(timezone.utc) - last).total_seconds() / 60) if last else None}
    return _read(q, budget=STATUS_BUDGET)


def reset_for_tests():
    global _conn, _down_until, _fresh_until
    _down_until = 0.0
    _fresh_until = 0.0
    if _conn is not None and not _conn.closed:
        _conn.close()
    _conn = None
