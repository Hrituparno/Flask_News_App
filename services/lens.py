"""Coverage lens: who covered a story, Indian or international outlets, and
who reported it first. Computed per story group from the feeds alone, no AI.

  lens   {"india": [...outlets], "world": [...outlets], "kind": "india"|"world"|"both",
          "blindspot": "india"|"world" (only for one-sided stories, see below)}
  first  {"source", "origin", "publishedAt", "next", "lead_minutes"}

A *blindspot* is a story only one side covered, and it is only claimed where
the other side had a real chance to report it:

  india  2+ Indian outlets and no international one. International feeds
         include BBC's India section, so they could have picked it up.
  world  2+ international outlets, the story is about India, and no Indian
         outlet has it. Only India stories count: our Indian feeds are
         national-news feeds, so a Gaza story missing from them says nothing.

Blindspots are checked against the *event*, not the group. One big story
splits into several groups (the India-Canada trade deal became separate
groups for Goyal's comments, potash, MSMEs...), and BBC's report landed in
only one of them. So before a group is called one-sided, every report from
the other side in the pool is checked: one that shares enough specific names
(not just "India") and event words (see _covers_event) means the wider story
was covered, and the lens lists who covered it instead.

"Reported first" uses each outlet's own feed timestamp. Items without one
(which borrow the feed's last-updated time) are left out, and a lead under
10 minutes is called a tie: feeds refresh on different clocks.
"""
import re

INDIAN = frozenset({
    "The Hindu", "The Indian Express", "Hindustan Times", "Times of India",
    "Mint", "The Economic Times", "BusinessLine",
})
INTERNATIONAL = frozenset({"BBC News", "BBC Sport", "Al Jazeera", "DW", "NPR", "The Guardian"})

MIN_LEAD_SECONDS = 10 * 60

# Words that make a story about India: the country, its big cities and states,
# and institutions that only appear in Indian news.
_INDIA_WORDS = r"""
India|Indian(?!\s+Ocean)|Indians|Delhi|Mumbai|Bengaluru|Bangalore|Kolkata|Chennai|Hyderabad|Pune|Ahmedabad
|Lucknow|Jaipur|Kashmir|Punjab|Kerala|Tamil Nadu|Karnataka|Maharashtra|Gujarat|Bihar|Uttar Pradesh
|West Bengal|Assam|Manipur|Odisha|Telangana|Andhra Pradesh|Rajasthan|Madhya Pradesh|Haryana|Goa
|Modi|BJP|Lok Sabha|Rajya Sabha|RBI|Sebi|ISRO|Sensex|Nifty|rupee
"""
_INDIA = re.compile(r"\b(?:" + "".join(_INDIA_WORDS.split("\n")).replace(" ", r"\s+") + r")\b", re.I)


def origin(source_name):
    if source_name in INDIAN:
        return "india"
    if source_name in INTERNATIONAL:
        return "world"
    return None   # e.g. a GDELT result from an outlet we don't tag


def about_india(members):
    return any(_INDIA.search(f"{m.get('title') or ''} {m.get('description') or ''}") for m in members)


# The other side's report may be days older: a running story (an 8-day tiger hunt)
# covered earlier still counts as covered.
COVERAGE_WINDOW_SECONDS = 7 * 86400
# Only fresh groups can be blindspots. Busy Indian feeds scroll past a story within
# a day or two, so an older group would be judged against feeds that no longer show it.
FRESH_SECONDS = 36 * 3600


# Names in almost every India story: sharing them says nothing about the event.
GENERIC_NAMES = frozenset({"india", "indian", "indians", "modi", "narendra", "pm", "bjp", "centre", "government",
                           "minister", "prime"})
# One event, many words: "trade deal" / "pact" / "CEPA" / "free trade agreement".
EVENT_SYNONYMS = {"pact": "deal", "agreement": "deal", "accord": "deal", "cepa": "deal", "fta": "deal",
                  "dutie": "tariff", "duty": "tariff", "levy": "tariff"}


def _event_words(article):
    """Stemmed non-name words of the headline *and* summary (cluster's own tokenizer). Cached."""
    if "_ev" in article:
        return article["_ev"]
    from .cluster import STOPWORDS, _WORD, _stem   # lazy: cluster imports this module
    text = f"{article.get('title') or ''} {article.get('description') or ''}"
    words = set()
    for w in _WORD.findall(text):
        for part in w.split("-"):
            st = _stem(part)
            if len(st) > 2 and st not in STOPWORDS and not st[0].isdigit():
                words.add(EVENT_SYNONYMS.get(st, st))
    article["_ev"] = frozenset(words - set(article["_sig"][2]))
    return article["_ev"]


RARE_PER_REPORTS = 300   # "rare" = used by at most 1 other report per 300 today (2 in a 600-story pool)


def word_df(pool):
    """How many reports in the pool use each event word (like IDF in search ranking)."""
    df = {None: len(pool)}   # the pool size rides along under the None key
    for a in pool:
        if a.get("_sig"):
            for w in _event_words(a):
                df[w] = df.get(w, 0) + 1
    return df


def _specific(names):
    """Proper nouns (the signature's mid-sentence capitals), minus ones in every India story."""
    return {e for e in names if not e[0].isdigit() and e not in GENERIC_NAMES}


def _covers_event(members, other, union_entities, union_events, df):
    """Does `other` (from the other side) report the same wider event as the group?

    The more specific names two reports share, the fewer event words they need:
      2+ names (Canada, Carney)  + 2+ event words
      1 name   (Canada)          + 3+ event words (deal, tariff, negotiation)
      no names                   + 4+ event words that almost no other report uses today
                                   (tiger, zoo, escaped, man-eating)
    Without shared names the words must be rare, or "RBI hikes rates to fight
    inflation" would match "Bank of England hikes rates to fight inflation":
    on any day, many other reports say rate, hike and inflation. International
    outlets often name no local places ("a zoo in southern India" vs "Vandalur"),
    which is why the names-free rule exists at all.
    """
    if not other.get("_sig"):
        return False
    if other.get("_ts") and not any(abs(other["_ts"] - m.get("_ts", other["_ts"])) <= COVERAGE_WINDOW_SECONDS
                                    for m in members):
        return False
    names = len(_specific(other["_sig"][2]) & union_entities)
    words = (_event_words(other) - union_entities) & union_events
    if names >= 2:
        return len(words) >= 2
    if names == 1:
        return len(words) >= 3
    def used_elsewhere(w):   # reports using `w` other than this group and `other`
        return df.get(w, 0) - sum(w in _event_words(m) for m in members if m.get("_sig")) - 1
    limit = max(1, df.get(None, 0) // RARE_PER_REPORTS)
    return sum(used_elsewhere(w) <= limit for w in words) >= 4


def covered_elsewhere(members, pool, side, df=None):
    """Outlets from `side` ("india" or "world") anywhere in `pool` that reported the same wider event."""
    union_entities, union_events = set(), set()
    for m in members:
        if m.get("_sig"):
            union_entities |= _specific(m["_sig"][2])
            union_events |= _event_words(m)
    union_events -= union_entities
    df = word_df(pool) if df is None else df
    found = set()
    for other in pool:
        name = other["source"]["name"]
        if origin(name) == side and name not in found and _covers_event(members, other, union_entities,
                                                                        union_events, df):
            found.add(name)
    return sorted(found)


def lens(members, pool=(), df=None):
    india = sorted({m["source"]["name"] for m in members if origin(m["source"]["name"]) == "india"})
    world = sorted({m["source"]["name"] for m in members if origin(m["source"]["name"]) == "world"})
    if not india and not world:
        return None
    kind = "both" if india and world else ("india" if india else "world")
    out = {"india": india, "world": world, "kind": kind}
    newest_seen = max((a.get("_ts", 0) for a in pool), default=0)
    if newest_seen and max(m.get("_ts", 0) for m in members) < newest_seen - FRESH_SECONDS:
        return out   # too old to judge: the other side's feeds may have scrolled past it
    if kind == "india" and len(india) >= 2:
        side = "world"
    elif kind == "world" and len(world) >= 2 and about_india(members):
        side = "india"
    else:
        return out
    elsewhere = covered_elsewhere(members, pool, side, df)
    if elsewhere:
        out["elsewhere"] = elsewhere      # the other side covered the wider story, not this angle
    else:
        out["blindspot"] = kind
    return out


def first(members):
    earliest = {}   # outlet -> its earliest dated report in this group
    for m in members:
        if not m.get("_ts") or m.get("_ts_feed"):
            continue
        name = m["source"]["name"]
        if name not in earliest or m["_ts"] < earliest[name]["_ts"]:
            earliest[name] = m
    if len(earliest) < 2:
        return None
    a, b = sorted(earliest.values(), key=lambda m: m["_ts"])[:2]
    lead = b["_ts"] - a["_ts"]
    if lead < MIN_LEAD_SECONDS:
        return None
    return {
        "source": a["source"]["name"],
        "origin": origin(a["source"]["name"]),
        "publishedAt": a.get("publishedAt"),
        "next": b["source"]["name"],
        "lead_minutes": lead // 60,
    }
