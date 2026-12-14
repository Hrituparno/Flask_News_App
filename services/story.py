"""Shareable story pages: /story/<id>/<slug>.

A story here is one story group: the same event across outlets. Its id is a
short hash of an article URL, and **any** article in the group answers to its
own id. That matters because a group's lead article can change as more outlets
report (a link shared at 9 am must still open at 6 pm).

There is no database until the archive (Phase 4), so a story lives as long as it
is in the feeds. When an id is no longer there, the readable slug in the link
("india-canada-sign-48-billion-trade-pact") is matched against today's stories:
a strong match opens the same event's current page; otherwise the reader gets a
search for those words, never a dead end.
"""
import hashlib
import re
import threading
import time

from . import news
from .cluster import STOPWORDS, _stem

ID_LEN = 10
SLUG_WORDS = 8
_ID = re.compile(rf"^[0-9a-f]{{{ID_LEN}}}$")
MATCH_THRESHOLD = 0.6     # share of the slug's words a current headline must contain
POOL_TTL = 120            # seconds: page and image requests share one clustered pool

_lock = threading.Lock()
_pool = {"at": 0.0, "stories": [], "index": {}}


def story_id(url):
    return hashlib.sha1((url or "").encode()).hexdigest()[:ID_LEN]


def slug(title):
    words = re.findall(r"[a-z0-9]+", (title or "").lower().replace("'", "").replace("’", ""))
    return "-".join(words[:SLUG_WORDS]) or "story"


def is_id(value):
    return bool(_ID.match(value or ""))


def path(article):
    return f"/story/{story_id(article['url'])}/{slug(article['title'])}"


def tag(stories):
    """Add `sid` and `slug` to each story so the browser can build share links."""
    for s in stories:
        if s.get("url") and s.get("title"):
            s["sid"] = story_id(s["url"])
            s["slug"] = slug(s["title"])
    return stories


def _build_pool():
    stories = news._finalize(news.fetch_all_feeds(), interleave=False, limit=news.CORPUS_LIMIT)
    index = {}
    for i, s in enumerate(stories):
        for url in [s["url"]] + [c.get("url") for c in s.get("coverage", [])]:
            if url:
                index.setdefault(story_id(url), i)
    return stories, index


def pool():
    with _lock:
        if time.time() - _pool["at"] > POOL_TTL or not _pool["stories"]:
            stories, index = _build_pool()
            _pool.update(at=time.time(), stories=tag(stories), index=index)
        return _pool["stories"], _pool["index"]


def find(sid):
    """The story group holding an article with this id, or None."""
    if not is_id(sid):
        return None
    stories, index = pool()
    i = index.get(sid)
    return stories[i] if i is not None else None


def _words(text):
    return {_stem(w) for w in re.findall(r"[a-z0-9]+", (text or "").lower())
            if len(w) > 2 and w not in STOPWORDS}


def best_match(slug_text):
    """Today's story whose headline holds most of the slug's words (for a story that left the feeds)."""
    want = _words(slug_text.replace("-", " "))
    if len(want) < 3:
        return None
    stories, _ = pool()
    best, best_score = None, 0.0
    for s in stories:
        titles = [s["title"]] + [c.get("title") or "" for c in s.get("coverage", [])]
        score = max(len(want & _words(t)) / len(want) for t in titles)
        if score > best_score:
            best, best_score = s, score
    return best if best_score >= MATCH_THRESHOLD else None


def search_words(slug_text):
    words = [w for w in (slug_text or "").split("-") if len(w) > 2 and w not in STOPWORDS]
    return " ".join(words[:5])


# ------------------------------------------------------------------ page data
def view(story):
    """Everything the server-rendered page shows: no JavaScript needed to read it."""
    members = [{"source": story["source"]["name"], "title": story["title"], "url": story["url"],
                "description": story.get("description") or "", "publishedAt": story.get("publishedAt")}]
    members += [{"source": c["source"]["name"], "title": c.get("title") or "", "url": c.get("url") or "#",
                 "description": c.get("description") or "", "publishedAt": c.get("publishedAt")}
                for c in story.get("coverage", [])]
    members.sort(key=lambda m: m["publishedAt"] or "")             # oldest first: how the story unfolded
    outlets = sorted({m["source"] for m in members})
    compare = story.get("compare") or {}
    return {
        "story": story,
        "members": members,
        "outlets": outlets,
        "lens": story.get("lens"),
        "first": story.get("first"),
        "numbers": compare.get("numbers"),
        "word_choice": compare.get("word_choice") or [],
        "summary": story.get("description") or "",
        "description": share_description(story, outlets),
    }


def share_description(story, outlets=None):
    """The line under the headline in a WhatsApp or X preview."""
    outlets = outlets or sorted({story["source"]["name"], *(c["source"]["name"] for c in story.get("coverage", []))})
    n = len(outlets)
    parts = [f"Covered by {n} outlets: {', '.join(outlets[:4])}{' and more' if n > 4 else ''}." if n > 1
             else f"Reported by {outlets[0]}."]
    status = ((story.get("compare") or {}).get("numbers") or {}).get("status")
    if status == "conflict":
        parts.append("Their figures don't match: see the numbers check.")
    spot = (story.get("lens") or {}).get("blindspot")
    if spot == "india":
        parts.append("Only Indian outlets covered it.")
    elif spot == "world":
        parts.append("Only international outlets covered this India story.")
    parts.append("Compare how each outlet reported it on NewsFlash X.")
    return " ".join(parts)


def worth_a_timeline(events):
    """Show "How this developed" when there's a development: a changed figure,
    or reports spread over 3+ hours (a story that kept being reported)."""
    if any(e["kind"] == "figure" for e in events):
        return True
    times = sorted(e["at"] for e in events if e.get("at"))
    if len(times) < 3:
        return False
    from datetime import datetime
    first, last = (datetime.fromisoformat(t.replace("Z", "+00:00")) for t in (times[0], times[-1]))
    return (last - first).total_seconds() >= 3 * 3600
