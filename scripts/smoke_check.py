#!/usr/bin/env python3
"""Live smoke check for a deployed NewsFlash X.

Unit tests prove the code works on fixture data; this proves the *deployed*
site works on today's real news. It checks what a user would notice:

  1. the home page and status endpoint answer, within the 8 s budget
  2. every section returns real articles (not the demo fallback)
  3. search finds a story we know exists (a word from today's top headline)
     and every result really contains that word: the relevance check that
     would have caught the "RBI" matching "Serbia" bug
  4. search for nonsense returns nothing
  5. today's Current Affairs quiz has questions whose answers are in their headlines
  6. a story page renders with its own preview image
  7. the news archive was updated within the last 24 hours (if configured)

Standard library only, so CI needs no install step.

    python scripts/smoke_check.py https://flask-news-app.vercel.app

Exit code 0 = healthy, 1 = at least one check failed. Set
VERCEL_BYPASS_SECRET if the target deployment is behind Vercel Authentication.
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BUDGET = 8.0          # seconds: the app's own per-request budget
MIN_QUIZ = 5          # a real news day gives 10; fewer means the quiz builder is starving
MIN_SECTIONS_OK = 0.8
# Visitors top the archive up hourly and GitHub's schedule runs every 3 to 20
# hours, so a day without any snapshot means it has really stopped.
ARCHIVE_MAX_AGE_MIN = 24 * 60
MIN_FEEDS_OK = 0.75    # one or two dead publisher feeds is a warning, not an outage  # share of sections that must serve live (non-demo) articles

STOP = set("""a an and are as at be but by for from has have how in into is it its
new news not of on or over says said than that the their this to up was were what
when who why will with after amid about live updates video watch more""".split())


def fetch(base, path, timeout=BUDGET + 4):
    """GET base+path -> (status, seconds, body text)."""
    req = urllib.request.Request(base.rstrip("/") + path, headers={"User-Agent": "NewsFlashX-smoke/1.0"})
    secret = os.environ.get("VERCEL_BYPASS_SECRET")
    if secret:
        req.add_header("x-vercel-protection-bypass", secret)
    started = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", "replace")
            return resp.status, time.monotonic() - started, body
    except urllib.error.HTTPError as exc:
        return exc.code, time.monotonic() - started, exc.read().decode("utf-8", "replace")
    except Exception as exc:  # timeouts, DNS, TLS
        return 0, time.monotonic() - started, f"{type(exc).__name__}: {exc}"


def words(text):
    return re.findall(r"[a-z0-9]+", (text or "").lower())


def probe_word(title):
    """A distinctive word from a headline to search for.

    Prefer proper nouns (capitalised, not the headline's first word): names
    like "Carney" are what people search for, and they rarely appear by
    chance in unrelated stories. Fall back to the longest content word.
    """
    raw = re.findall(r"[A-Za-z0-9]+", title or "")
    ok = lambda w: w.lower() not in STOP and len(w) >= 5 and not w.isdigit()
    names = [w.lower() for w in raw[1:] if w[0].isupper() and not w.isupper() and ok(w)]
    cands = names or [w.lower() for w in raw if ok(w)]
    return max(cands, key=len) if cands else None


def story_text(article):
    parts = [article.get("title"), article.get("description")]
    for c in article.get("coverage") or []:
        parts += [c.get("title"), c.get("description")]
    return " ".join(p or "" for p in parts)


# Endings the site's search ignores, so "affected" also finds "affects".
ENDINGS = {"", "e", "s", "d", "es", "ed", "ing", "y", "ies"}


def same_word(a, b):
    """The same word, or two forms of it that differ only in their ending."""
    if a == b:
        return True
    root = len(os.path.commonprefix([a, b]))
    return root >= 4 and a[root:] in ENDINGS and b[root:] in ENDINGS


def mentions(article, word):
    """Whole-word match, in any form of the word, anywhere in the story card."""
    return any(same_word(w, word) or (w.startswith(word) and len(w) - len(word) <= 3) or
               (word.startswith(w) and len(word) - len(w) <= 3 and len(w) >= 4)
               for w in words(story_text(article)))


class Report:
    def __init__(self):
        self.failures, self.lines = [], []
        self.network_error = ""

    def check(self, name, ok, detail=""):
        if not ok and self.network_error and "HTTP 0" in detail:
            detail += f": {self.network_error[:100]}"
        self.lines.append(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))
        if not ok:
            self.failures.append(name)
        return ok


def run(base):
    r = Report()

    status, secs, body = fetch(base, "/")
    if status == 0:
        r.network_error = body
    r.check("home page loads", status == 200 and secs < BUDGET, f"HTTP {status}, {secs:.1f}s")

    status, secs, body = fetch(base, "/api/status?check=1")
    try:
        info = json.loads(body)
    except ValueError:
        info = {}
    r.check("status endpoint", status == 200 and bool(info.get("sections")), f"HTTP {status}, {secs:.1f}s")
    feeds = info.get("feeds") or {}
    if feeds.get("checked"):
        for f in feeds.get("failing") or []:
            r.lines.append(f"INFO  feed down: {f.get('source')} {f.get('url')} ({f.get('error')})")
        r.check("feeds healthy", feeds["ok"] >= MIN_FEEDS_OK * feeds["checked"],
                f"{feeds['ok']}/{feeds['checked']} feeds OK")
    if info.get("gdelt", {}).get("last_error"):
        r.lines.append(f"INFO  GDELT last error: {info['gdelt']['last_error'][:120]}")

    sections = info.get("sections") or ["top"]
    live, top_articles, slow = 0, [], []
    for sec in sections:
        status, secs, body = fetch(base, f"/?category={urllib.parse.quote(sec)}&ajax=1")
        try:
            data = json.loads(body)
        except ValueError:
            data = {}
        ok = status == 200 and data.get("articles") and not data.get("demo")
        live += bool(ok)
        if secs >= BUDGET:
            slow.append(f"{sec} {secs:.1f}s")
        if sec == "top" and ok:
            top_articles = data["articles"]
        if not ok:
            r.lines.append(f"INFO  section '{sec}': HTTP {status}, demo={data.get('demo')}, "
                           f"{len(data.get('articles') or [])} articles")
    r.check("sections serve live news", live >= MIN_SECTIONS_OK * len(sections),
            f"{live}/{len(sections)} live")
    r.check("sections within time budget", not slow, ", ".join(slow))

    word = next((w for w in (probe_word(a.get("title")) for a in top_articles) if w), None)
    if r.check("found a probe word in today's headlines", bool(word), word or "no top articles"):
        status, secs, body = fetch(base, f"/api/search?q={urllib.parse.quote(word)}")
        try:
            data = json.loads(body)
        except ValueError:
            data = {}
        results = data.get("articles") or []
        r.check(f"search '{word}' finds today's story", status == 200 and bool(results),
                f"HTTP {status}, {len(results)} results, {secs:.1f}s")
        r.check("search within time budget", secs < BUDGET, f"{secs:.1f}s")
        # world (GDELT) results match on full text, so only feed results are judged here
        # (archive results match on stemmed full text, like GDELT: judged by their own tests)
        feed_results = [a for a in results if a.get("via") != "gdelt" and not a.get("archived")]
        off_topic = [a.get("title", "")[:70] for a in feed_results if not mentions(a, word)]
        r.check("search results are relevant", not off_topic,
                f"{len(off_topic)} of {len(feed_results)} off topic: {off_topic[:3]}" if off_topic else
                f"{len(feed_results)} of {len(feed_results)} mention '{word}'")

    status, secs, body = fetch(base, "/api/search?q=zqxjvkwplm")
    try:
        data = json.loads(body)
    except ValueError:
        data = {}
    r.check("nonsense search returns nothing", status == 200 and not data.get("articles"),
            f"HTTP {status}, {len(data.get('articles') or [])} results")

    status, secs, body = fetch(base, "/api/quiz")
    try:
        qs = json.loads(body).get("questions") or []
    except ValueError:
        qs = []
    sound = [q for q in qs if len(q.get("options") or []) == 4 and q.get("answer") in (q.get("headline") or "")]
    r.check("quiz has checked questions", status == 200 and len(qs) >= MIN_QUIZ and len(sound) == len(qs),
            f"HTTP {status}, {len(qs)} questions, {len(sound)} with the answer in the headline")

    lead = next((a for a in top_articles if a.get("sid")), None)
    if r.check("stories carry share ids", bool(lead), "top story has a sid" if lead else "no sid"):
        status, secs, body = fetch(base, f"/story/{lead['sid']}/{lead.get('slug') or 'story'}")
        image = re.search(r'property="og:image" content="https?://[^"/]+(/story/[^"]+/image\.png[^"]*)"', body)
        r.check("story page renders", status == 200 and bool(image), f"HTTP {status}, {secs:.1f}s")
        if image:
            status, secs, body = fetch(base, image.group(1).replace("&amp;", "&"))
            r.check("story preview image", status == 200 and body[1:4] == "PNG", f"HTTP {status}, {secs:.1f}s")

    arch = info.get("archive")
    if arch is not None:
        mins = arch.get("minutes_since_snapshot")
        r.check("archive updated in the last 24 hours", mins is not None and mins <= ARCHIVE_MAX_AGE_MIN,
                f"{mins} min ago, {arch.get('groups')} stories" if mins is not None else str(arch))
    return r


def main(argv):
    base = (argv[1] if len(argv) > 1 else os.environ.get("SMOKE_URL", "")).strip()
    if not base.startswith("http"):
        print("usage: smoke_check.py https://your-deployment.vercel.app", file=sys.stderr)
        return 2
    report = run(base)
    print(f"Smoke check: {base}")
    print("\n".join(report.lines))
    if report.failures:
        print(f"\n{len(report.failures)} check(s) failed: {', '.join(report.failures)}")
        return 1
    print("\nAll checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
