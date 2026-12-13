"""Zero-cost story clustering for "Compare Coverage".

Groups headlines from different publishers that report the same event, using
only word overlap: no AI, no network, a few milliseconds per page.

How a match is decided
----------------------
Every article gets a signature when its feed is parsed:
  terms     informative headline words (stopwords dropped, light stemming)
  entities  capitalised names / acronyms / numbers from headline + summary
Two articles from *different* sources match when they share enough of both:
  - >= 3 headline terms covering >= 45% of the shorter headline, or
  - >= 2 headline terms and >= 2 entities, or
  - >= 1 headline term and >= 3 entities (rewritten headlines, same names)
and were published within 48 hours of each other.

Clusters are "star" shaped: candidates are compared with the cluster's seed
only, never with other members, so A~B and B~C can't drag unrelated story C
into A's cluster. Each cluster keeps at most one article per source.
"""
import re

MAX_GAP_SECONDS = 48 * 3600

STOPWORDS = set("""
a about above after again against all also am an and any are as at be been before being below between both but by
can could did do does doing down during each few for from further had has have having he her here hers him his how
i if in into is it its itself just me more most my no nor not now of off on once only or other our out over own
same she should so some such than that the their them then there these they this those through to too under until
up very was we were what when where which while who whom why will with would you your yours
says said say new news live latest update updates report reports amid after over year years day days week weeks
first last one two three people world time make makes made could may might back get gets got take takes
video watch analysis opinion explainer what's how why here's
scientists scientist researchers researcher study studies discover discovers discovered find finds found reveal reveals
experts expert officials official government police president leader leaders minister warns warn calls call plans plan
amid could top big major key latest report
""".split())

# Capitalised words that start sentences or headlines without naming anything.
NON_ENTITIES = set("""The A An In On At For From As How Why What When Where Who Which Is Are Was Were Will Can
This That These Those It Its But And Or After Before Over Under Amid With Without New Live Watch Video Analysis
Opinion Explainer Here Their There They We You He She His Her Our Your Says Said
Monday Tuesday Wednesday Thursday Friday Saturday Sunday January February March April May June July August
September October November December""".split())

_WORD = re.compile(r"[A-Za-z][A-Za-z'’\-]+|\d[\d,.]*")
_ENTITY = re.compile(
    r"\b(?:[A-Z][a-z]+(?:[-’'][A-Z]?[a-z]+)*|[A-Z]{2,}[a-z]?)\b"   # Gaza, Al, NATO, RSF
    r"|\b[a-z]{1,2}[A-Z][A-Za-z]+\b"                                # iPhone, eBay
    r"|\b\d[\w,.]*"                                                 # 7.1, 18e, 2,000
)


def _stem(word):
    """Tiny suffix stripper: enough to match approve/approves/approved."""
    w = word.lower().strip("'’-").replace("’", "'")
    if w.endswith("'s"):
        w = w[:-2]
    if len(w) <= 4 or w[0].isdigit():
        return w
    if w.endswith("ies") and len(w) > 5:
        return w[:-3] + "y"
    if w.endswith(("sses", "shes", "ches", "xes", "zes")):
        return w[:-2]
    if w.endswith("ing") and len(w) > 6:
        w = w[:-3]
    elif w.endswith("ed") and len(w) > 5:
        w = w[:-2]
    elif w.endswith("s") and not w.endswith("ss"):
        w = w[:-1]
    return w.rstrip("e") if len(w) > 4 else w  # approve/approv(ed) -> approv


STOPWORDS |= {_stem(w) for w in list(STOPWORDS)}


def signature(title, description=""):
    terms = frozenset(
        s for s in (_stem(w) for w in _WORD.findall(title or ""))
        if len(s) > 2 and s not in STOPWORDS
    )
    text = f"{title or ''}. {description or ''}"
    entities = set()
    for m in _ENTITY.finditer(text):
        tok = m.group(0)
        if tok in NON_ENTITIES:
            continue
        if tok[0].isdigit():
            digits = tok.replace(",", "").rstrip(".").lower()
            # Years and tiny numbers say little about *which* event it is.
            if len(digits) < 2 or re.fullmatch(r"(19|20)\d\d", digits):
                continue
            entities.add(digits)
        else:
            entities.add(_stem(tok))
            if "-" in tok:  # "Israel-Hamas" should also match "Israel" and "Hamas"
                entities.update(_stem(part) for part in tok.split("-") if len(part) > 1 and part[0].isupper())
    return terms, frozenset(entities)


def similar(a, b):
    """True if two signed articles report the same event."""
    if a["source"]["name"] == b["source"]["name"]:
        return False
    if a.get("_ts") and b.get("_ts") and abs(a["_ts"] - b["_ts"]) > MAX_GAP_SECONDS:
        return False
    ta, ea = a["_sig"]
    tb, eb = b["_sig"]
    shared_t = len(ta & tb)
    if not shared_t:
        return False
    shared_e = len(ea & eb)
    overlap = shared_t / max(1, min(len(ta), len(tb)))
    return (shared_t >= 3 and overlap >= 0.45) or (shared_t >= 2 and shared_e >= 2) or (shared_e >= 3)


def ensure_signature(article):
    if "_sig" not in article:
        article["_sig"] = signature(article.get("title"), article.get("description"))
    return article


def _summary(a):
    """The fields the Compare Coverage panel needs for a non-primary outlet."""
    return {
        "source": {"name": a["source"]["name"]},
        "title": a["title"],
        "description": a.get("description") or "",
        "url": a["url"],
        "urlToImage": a.get("urlToImage"),
        "publishedAt": a.get("publishedAt"),
    }


def _pick_primary(members):
    # Lead with a feed story (it has the summary Analyze and Commute rely on),
    # then one with a photo and the fullest summary, then the newest.
    return max(members, key=lambda a: (a.get("via") != "gdelt", bool(a.get("urlToImage")),
                                       len(a.get("description") or ""), a.get("_ts", 0)))


def cluster(articles, extra_pool=()):
    """Collapse same-event articles into one card each.

    `articles` are the section's own stories (in display order); `extra_pool`
    is any other already-fetched coverage (e.g. other sections' cached feeds)
    that may only *join* a cluster, never start one. Returns new article
    dicts: the primary story plus `coverage` (other outlets) and
    `sources_count`.
    """
    clusters = []  # each: {"seed": article, "members": [..], "sources": set()}
    for a in articles:
        ensure_signature(a)
        for c in clusters:
            if a["source"]["name"] not in c["sources"] and similar(c["seed"], a):
                c["members"].append(a)
                c["sources"].add(a["source"]["name"])
                break
        else:
            clusters.append({"seed": a, "members": [a], "sources": {a["source"]["name"]}})

    if extra_pool:
        seen_urls = {m["url"] for c in clusters for m in c["members"]}
        for b in extra_pool:
            if b["url"] in seen_urls:
                continue
            ensure_signature(b)
            for c in clusters:
                if b["source"]["name"] not in c["sources"] and similar(c["seed"], b):
                    c["members"].append(b)
                    c["sources"].add(b["source"]["name"])
                    seen_urls.add(b["url"])
                    break

    out = []
    for c in clusters:
        primary = _pick_primary(c["members"])
        others = sorted((m for m in c["members"] if m is not primary), key=lambda m: -m.get("_ts", 0))
        item = dict(primary)
        item["_ts"] = max(m.get("_ts", 0) for m in c["members"])  # a cluster is as fresh as its newest report
        if not item.get("urlToImage"):  # borrow a photo from another outlet's version of the same event
            item["urlToImage"] = next((m["urlToImage"] for m in c["members"] if m.get("urlToImage")), None)
        item["coverage"] = [_summary(m) for m in others]
        item["sources_count"] = len(c["sources"])
        out.append(item)
    return out
