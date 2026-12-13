"""Current Affairs quiz: multiple-choice questions built from today's headlines,
by rules, with no AI.

Three kinds of question, each a headline with one piece blanked out:
  figure  a number with a unit: "India, Canada sign $____-billion trade pact"
  rate    a figure tied to a named measure: "RBI raises repo rate to ____%"
  name    a place, organisation or person: "____ asks airlines to report IT outages"

Rules that keep it honest:
  * The answer is cut from the headline itself, and every question is checked
    again at the end (verify): the answer must appear word for word in the source,
    and no wrong option may appear in it. A question that fails is dropped.
  * A person's name counts only if two or more reports that day use the exact
    same name, so a random capitalised phrase never becomes an answer.
  * Wrong options are plausible, never absurd: figures sit 25-100% away and are
    rounded like the real one; rates sit 0.25-1 point away; names are the same
    kind (a state for a state, an agency for an agency) from that day's news.
  * The same quiz for everyone on a given Indian date: choices are seeded by it.
"""
import hashlib
import random
import re
from datetime import datetime, timedelta, timezone

from . import lens

IST = timezone(timedelta(hours=5, minutes=30))
QUESTIONS = 10
MAX_AGE_SECONDS = 36 * 3600
BLANK = "____"

# ------------------------------------------------------------------ vocabulary
COUNTRIES = """Afghanistan Argentina Australia Austria Bangladesh Belgium Bhutan Brazil Canada Chile China
Colombia Denmark Egypt Ethiopia Finland France Germany Ghana Greece Indonesia Iran Iraq Ireland Israel Italy
Japan Jordan Kenya Kuwait Lebanon Malaysia Maldives Mexico Morocco Myanmar Nepal Netherlands Nigeria Norway
Oman Pakistan Peru Philippines Poland Portugal Qatar Romania Russia Serbia Singapore Somalia Spain Sudan Sweden
Switzerland Syria Taiwan Tanzania Thailand Turkey Uganda Ukraine Venezuela Vietnam Yemen Zimbabwe""".split()
COUNTRIES += ["Hong Kong", "Sri Lanka", "South Africa", "South Korea", "North Korea", "New Zealand", "Saudi Arabia",
              "United States", "United Kingdom", "UAE", "US", "UK"]
STATES = ["Andhra Pradesh", "Arunachal Pradesh", "Assam", "Bihar", "Chhattisgarh", "Goa", "Gujarat", "Haryana",
          "Himachal Pradesh", "Jharkhand", "Karnataka", "Kerala", "Madhya Pradesh", "Maharashtra", "Manipur",
          "Meghalaya", "Mizoram", "Nagaland", "Odisha", "Punjab", "Rajasthan", "Sikkim", "Tamil Nadu", "Telangana",
          "Tripura", "Uttar Pradesh", "Uttarakhand", "West Bengal", "Ladakh", "Puducherry", "Chandigarh"]
CITIES = ["Mumbai", "Kolkata", "Chennai", "Bengaluru", "Hyderabad", "Pune", "Ahmedabad", "Jaipur", "Lucknow",
          "Patna", "Bhopal", "Indore", "Surat", "Kochi", "Thiruvananthapuram", "Guwahati", "Bhubaneswar", "Nagpur",
          "Srinagar", "Shimla", "Dehradun", "Ranchi", "Raipur", "Varanasi", "Amritsar", "Visakhapatnam", "Coimbatore",
          "Madurai", "Mysuru", "Noida", "Gurugram", "Ghaziabad", "Kanpur", "Agra", "Jammu", "Leh"]
PLACE_KIND = {**{c: "country" for c in COUNTRIES}, **{s: "state" for s in STATES}, **{c: "city" for c in CITIES}}

# Acronyms that are words, not answers ("IT outages", "GDP grew"): too generic to ask about.
GENERIC_ACRONYMS = {"IT", "AI", "GDP", "CEO", "PM", "CM", "MP", "MLA", "MLAs", "MPs", "US", "UK", "UN", "EU", "TV",
                    "LIVE", "FAQ", "FAQs", "ID", "OK", "PTI", "ANI", "IPL", "ODI", "T20", "BJP", "VIDEO", "WATCH"}
GENERIC_NAMES = {"India", "Indian", "Indians", "Modi", "Narendra Modi", "PM Modi", "Centre", "Bharat"}
# Acronyms for ideas, not organisations: "Which organisation?" must not have CEPA as an answer.
CONCEPT_ACRONYMS = {"GDP", "GVA", "GNP", "CPI", "WPI", "IIP", "PMI", "CRR", "SLR", "MSF", "SDF", "LAF", "OMO", "VRR",
                    "QE", "NPA", "GNPA", "NNPA", "CAR", "CRAR", "NIM", "CASA", "PSL", "MCLR", "EBLR", "KYC", "PCA",
                    "IBC", "UPI", "NEFT", "RTGS", "IMPS", "CBDC", "IPO", "SIP", "FPI", "FDI", "REER", "FTA", "CEPA",
                    "CECA", "SEZ", "PLI", "MSME", "MSP", "KCC", "PDS", "DBT", "NPS", "GST", "CAD", "FRBM", "PSB",
                    "RRB", "SFB", "NBFC", "ARC", "SHG", "ODI", "EV", "EVs", "LPG", "LNG", "CNG", "FIR", "PIL", "OTT",
                    "SUV", "ATM", "PAN", "OTP", "SOP", "NOC", "GPS", "AQI", "MoU", "LoC", "LAC", "IED", "UAV", "VIP"}
# Families of organisations: wrong options come from the answer's own family.
ORG_FAMILIES = [
    ["RBI", "SEBI", "NABARD", "SIDBI", "NPCI", "IRDAI", "PFRDA", "TRAI", "CCI", "FSSAI", "DGCA", "EXIM", "NHB"],
    ["BSF", "CRPF", "CISF", "ITBP", "SSB", "NSG", "NIA", "CBI", "ED", "NCB", "DRI", "IAF"],
    ["ISRO", "DRDO", "BARC", "CSIR", "ICMR", "ICAR", "IMD", "NTPC", "ONGC", "BHEL", "HAL", "BEL", "SAIL", "GAIL"],
    ["IMF", "WTO", "WHO", "NATO", "OPEC", "ASEAN", "BRICS", "SCO", "SAARC", "IAEA", "UNSC", "UNESCO", "UNICEF"],
    ["UPSC", "SSC", "NTA", "CBSE", "UGC", "AICTE", "NCERT", "IBPS"],
    ["NHAI", "IRCTC", "AAI", "DMRC", "NDMA", "CAG", "NITI"],
    ["CII", "FICCI", "ASSOCHAM", "GTRI", "NASSCOM", "SIAM", "FIEO", "PHDCCI", "CTI", "ICRIER"],
]
ORG_FAMILY = {a: i for i, fam in enumerate(ORG_FAMILIES) for a in fam}

# Words that make a capitalised run an organisation or a place, never a person.
NOT_PERSON = {"Bank", "Court", "Committee", "Ministry", "Party", "Council", "Commission", "Federation", "Board",
              "Association", "University", "Day", "Republic", "National", "Executive", "High", "Supreme", "Union",
              "Cabinet", "Parliament", "House", "Lok", "Sabha", "Rajya", "Force", "Army", "Police", "Express",
              "Times", "Group", "Ltd", "Limited", "Corporation", "Fund", "Agency", "Authority", "Airport", "Airlines",
              "Ocean", "Sea", "River", "Zoo", "Station", "Stadium", "League", "Cup", "Trophy", "Games", "Olympics",
              "Government", "Assembly", "State", "Ministers", "Minister", "Secretary", "President", "Governor",
              "Chief", "General", "Congress", "Live", "Updates", "News", "Budget", "Bill", "Act", "Mission",
              "Northern", "Southern", "Eastern", "Western", "North", "South", "East", "West", "Central", "Federal",
              "Exchange", "Market", "Index", "Policy", "Report", "Survey", "Summit", "Forum", "Week", "Year",
              "January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
              "November", "December", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday",
              "Utd", "United", "City", "FC", "Club", "Rovers", "Wanderers", "Athletic", "Real", "Interview",
              # places that look like names: Zoji La (a pass), Rohtang Pass, Marine Drive
              "La", "Pass", "Valley", "Lake", "Hills", "Ghat", "Ghats", "Fort", "Temple", "Bridge", "Highway",
              "Expressway", "Port", "Island", "Islands", "Bay", "Peak", "Tunnel", "Dam", "Park", "Reserve",
              "Sanctuary", "Nagar", "Road", "Marg", "Drive", "Beach", "Falls", "Glacier"}

# Named measures: a percentage near one of these becomes a "rate" question.
MEASURES = [
    ("repo rate", r"\brepo rate\b"), ("reverse repo rate", r"\breverse repo\b"), ("CRR", r"\bCRR\b|cash reserve ratio"),
    ("SLR", r"\bSLR\b|statutory liquidity"), ("retail inflation", r"retail inflation|\bCPI\b"),
    ("WPI inflation", r"\bWPI\b|wholesale (?:price )?inflation"), ("inflation", r"\binflation\b"),
    ("GDP growth", r"\bGDP\b"), ("unemployment rate", r"unemploy"), ("fiscal deficit", r"fiscal deficit"),
    ("current account deficit", r"current account deficit|\bCAD\b"), ("IIP growth", r"\bIIP\b|industrial output"),
    ("bond yield", r"\byields?\b"), ("growth", r"\bgrowth\b|\bgrew\b|\bexpand"),
]
_MEASURES = [(label, re.compile(rx, re.I)) for label, rx in MEASURES]

_NUM = re.compile(r"(?<![\w.,])(\d+(?:,\d{2,3})*(?:\.\d+)?)(?![\d,]*\w)")
_CURRENCY_BEFORE = re.compile(r"(?:\$|₹|€|£|\bRs\.?|\bINR|\bUSD|\bUS\$|\bC\$|\bA\$)\s?$", re.I)
_SCALE_AFTER = re.compile(r"^[\s-]?(?:lakh crore|lakh|crore|cr|million|mn|billion|bn|trillion|tn)\b", re.I)
_PERCENT_AFTER = re.compile(r"^\s?(?:%|per cent\b|percent\b|pc\b)", re.I)
_BPS_AFTER = re.compile(r"^[\s-]?(?:basis points?|bps)\b", re.I)
COUNT_NOUNS = ("people", "persons", "pilgrims", "workers", "passengers", "students", "villages", "houses", "homes",
               "flights", "vehicles", "jobs", "tonnes", "farmers", "soldiers", "civilians", "children", "patients",
               "families", "member", "members", "seats", "votes", "medals", "runs", "wickets", "goals", "companies",
               "projects", "agreements", "deals", "outcomes", "drones", "trains", "buses", "acres", "hectares",
               "redundancies", "layoffs", "employees", "staff", "troops", "migrants", "refugees", "cases")
_COUNT_AFTER = re.compile(r"^[\s-](?:\w+[\s-])?(?:" + "|".join(COUNT_NOUNS) + r")\b", re.I)
_METRIC_AFTER = re.compile(r"^[\s-](?:\w+\s)?(?:killed|dead|died|injured|hurt|missing|arrested|detained|"
                           r"evacuated|displaced|rescued|deaths|stranded|feared dead)\b", re.I)


def today_ist(now=None):
    return (now or datetime.now(IST)).astimezone(IST).date().isoformat()


def _seed(*parts):
    return int(hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()[:12], 16)


# ------------------------------------------------------------------ figures
def _figure_context(text, start, end):
    """What a number in `text[start:end]` measures, or None if it's no good for a question."""
    before, after = text[max(0, start - 6):start], text[end:end + 40]
    if re.match(r"^(?:st|nd|rd|th)\b|^:\d|^\s?(?:am|pm)\b|^-year|^\s?years?\b", after, re.I):
        return None                                      # 78th, 10:30, 16-year-old
    if _PERCENT_AFTER.match(after) or _BPS_AFTER.match(after):
        return "percent" if _PERCENT_AFTER.match(after) else "bps"
    if _CURRENCY_BEFORE.search(before) or _SCALE_AFTER.match(after):
        return "money"
    if _COUNT_AFTER.match(after) or _METRIC_AFTER.match(after):
        return "count"
    if re.search(r"(?:killed|kills|injures|injured|dead|toll\b.{0,12})\s?$", text[max(0, start - 20):start], re.I):
        return "count"
    return None


def _is_year(token, value, context):
    return context in ("count", None) and "," not in token and "." not in token and 1900 <= value <= 2100


def _measure(text):
    for label, rx in _MEASURES:
        if rx.search(text):
            return label
    return None


def _format_like(token, value):
    """Write `value` the way `token` was written: same decimals, same digit grouping."""
    decimals = len(token.split(".")[1]) if "." in token else 0
    if decimals:
        s = f"{value:.{decimals}f}"
    else:
        s = str(int(round(value)))
    if "," in token:
        whole, _, frac = s.partition(".")
        groups = token.split(".")[0].split(",")
        if len(groups) > 2 and len(groups[1]) == 2:       # Indian style: 1,00,000
            head, tail = whole[:-3], whole[-3:]
            parts = []
            while len(head) > 2:
                parts.insert(0, head[-2:])
                head = head[:-2]
            whole = ",".join(([head] if head else []) + parts + [tail]) if head or parts else tail
        else:
            whole = f"{int(whole):,}"
        s = whole + ("." + frac if frac else "")
    return s


def _nice(value, like):
    """Round a wrong option to the same precision as the real figure (2 significant digits for big ones)."""
    if "." in like:
        return value
    if value >= 100:
        digits = len(str(int(value))) - 2
        return round(value / 10 ** digits) * 10 ** digits
    return max(1, round(value))


def figure_options(token, context, rng):
    value = float(token.replace(",", ""))
    if context == "percent" and value <= 30:
        decimals = len(token.split(".")[1]) if "." in token else 0
        steps = {0: [-2, -1, 1, 2, 3], 1: [-1.5, -1, -0.5, -0.3, 0.3, 0.5, 1, 1.5]}.get(
            decimals, [-1, -0.75, -0.5, -0.25, 0.25, 0.5, 0.75, 1])
        pool = [value + s for s in steps if value + s > 0]
    elif context == "bps":
        pool = [v for v in (value - 50, value - 25, value + 25, value + 50, value * 2) if v > 0]
    else:
        pool = [_nice(value * f, token) for f in (0.5, 0.6, 0.75, 1.25, 1.4, 1.6, 2)]
    wrong = []
    for v in rng.sample(pool, len(pool)):
        text = _format_like(token, v)
        if text != token and text not in wrong and float(text.replace(",", "")) > 0:
            wrong.append(text)
        if len(wrong) == 3:
            break
    return wrong if len(wrong) == 3 else None


def figure_questions(story):
    title = story["title"]
    out = []
    for m in _NUM.finditer(title):
        token = m.group(1)
        context = _figure_context(title, m.start(), m.end())
        value = float(token.replace(",", ""))
        if not context or _is_year(token, value, context) or value == 0:
            continue
        if title.count(token) > 1:
            continue                                       # the answer would still be on screen
        measure = _measure(title) if context in ("percent", "bps") else None
        kind = "rate" if measure else "figure"
        stem = {"rate": f"Fill in the figure: {measure}", "figure": {
            "money": "Fill in the amount", "percent": "Fill in the percentage", "bps": "Fill in the basis points",
            "count": "Fill in the number"}[context]}[kind]
        out.append({"kind": kind, "context": context, "answer": token, "stem": stem,
                    "prompt": title[:m.start()] + BLANK + title[m.end():]})
    return out


# ------------------------------------------------------------------ names
_RUN = re.compile(r"\b[A-Z][a-zA-Z'’.-]*(?:\s+[A-Z][a-zA-Z'’.-]*){0,3}")
_ACRONYM = re.compile(r"\b[A-Z]{2,6}s?\b")


def _title_case(title):
    words = [w for w in re.findall(r"[A-Za-z][A-Za-z'’-]*", title) if len(w) > 3]
    return bool(words) and sum(w[0].isupper() for w in words) / len(words) > 0.85


def name_spans(title):
    """[(text, kind)] of places, acronyms and person-like names in a headline."""
    found = []
    for place, kind in PLACE_KIND.items():
        if re.search(rf"(?<![\w-]){re.escape(place)}(?![\w-])", title) and place not in GENERIC_NAMES:
            found.append((place, kind))
    for m in _ACRONYM.finditer(title):
        a = m.group(0)
        if a in GENERIC_ACRONYMS or a in PLACE_KIND or a in CONCEPT_ACRONYMS or a.endswith("s"):
            continue                                       # "MSMEs", "CEPA", "IT": not an organisation
        if title[m.end():m.end() + 1] in ("'", "’") or title[max(0, m.start() - 1):m.start()] == "&":
            continue                                       # "J&K's"
        found.append((a, "acronym"))
    if not _title_case(title):
        for m in _RUN.finditer(title):
            # A headline's first word is capitalised anyway ("Tiger dies…"), but it can start a
            # name ("Nitish Kumar meets…"): the two-report rule below filters the accidents.
            words = m.group(0).rstrip(".").split()
            while words and (words[-1] in NOT_PERSON or words[-1].isupper()):
                words.pop()
            while words and (words[0] in NOT_PERSON or words[0].isupper()):
                words.pop(0)
            name = " ".join(words)
            if 2 <= len(words) <= 3 and all(re.match(r"[A-Z][a-z]", w) for w in words) \
                    and not any(w in NOT_PERSON or w in PLACE_KIND for w in words) \
                    and name not in GENERIC_NAMES and not any(name in p or p in name for p, _ in found):
                found.append((name, "person"))
    return found


def name_questions(story, confirmed_people):
    title = story["title"]
    out = []
    for name, kind in name_spans(title):
        if kind == "person" and name not in confirmed_people:
            continue
        if kind == "acronym" and name not in ORG_FAMILY:
            continue                                   # "HT Interview", "XIV": no fair wrong options
        if len(re.findall(rf"(?<![\w-]){re.escape(name)}(?![\w-])", title)) != 1:
            continue
        i = re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", title).start()
        stem = {"country": "Which country?", "state": "Which state or UT?", "city": "Which city?",
                "acronym": "Which organisation?", "person": "Who?"}[kind]
        out.append({"kind": "name", "context": kind, "answer": name, "stem": f"Fill in the blank: {stem}",
                    "origin": lens.origin(story["source"]["name"]),
                    "prompt": title[:i] + BLANK + title[i + len(name):]})
    return out


def name_pool(stories):
    """Every name of each kind in today's headlines, and the people confirmed by 2+ reports."""
    by_kind, candidates = {}, set()
    reports = []                                           # (title, title + summary, outlet) of every report
    for st in stories:
        reports.append((st["title"], f"{st['title']} {st.get('description') or ''}", st["source"]["name"]))
        reports += [(c.get("title") or "", f"{c.get('title') or ''} {c.get('description') or ''}", c["source"]["name"])
                    for c in st.get("coverage", [])]
    origins = {}                                           # person -> {"india", "world"}: where they were reported
    for title, _, outlet in reports:
        for name, kind in name_spans(title):
            by_kind.setdefault(kind, set()).add(name)
            if kind == "person":
                candidates.add(name)
                origins.setdefault(name, set()).add(lens.origin(outlet))
    # A person is confirmed when 2+ *different* reports use the exact name
    # (a story repeating it in its own summary counts once).
    confirmed = {n for n in candidates if sum(n in text for _, text, _ in reports) >= 2}
    by_kind["person"] = by_kind.get("person", set()) & confirmed
    by_kind["person_origin"] = {n: origins.get(n, set()) for n in by_kind["person"]}
    return by_kind, confirmed


FALLBACK = {"country": COUNTRIES[:-5], "state": STATES, "city": CITIES}


def name_options(q, by_kind, rng):
    kind = q["context"]
    ok = lambda n: n != q["answer"] and n not in q["prompt"]   # noqa: E731
    if kind == "acronym" and q["answer"] in ORG_FAMILY:
        family = ORG_FAMILIES[ORG_FAMILY[q["answer"]]]
        today = sorted(n for n in by_kind.get(kind, ()) if ok(n) and n in family)
        rest = [n for n in family if ok(n) and n not in today]
        return (rng.sample(today, min(3, len(today))) + rng.sample(rest, len(rest)))[:3]
    pool = sorted(n for n in by_kind.get(kind, ()) if ok(n) and (kind != "acronym" or n in ORG_FAMILY))
    if kind == "person" and q.get("origin"):
        # An Indian politician among foreign footballers is too easy: same side of the news first.
        where = by_kind.get("person_origin", {})
        same = [n for n in pool if q["origin"] in where.get(n, ())]
        if len(same) >= 3:
            return rng.sample(same, 3)
        pool = same + rng.sample([n for n in pool if n not in same], len(pool) - len(same))
        return pool[:3] if len(pool) >= 3 else None
    if len(pool) < 3:
        pool += [n for n in FALLBACK.get(kind, []) if n != q["answer"] and n not in q["prompt"] and n not in pool]
    if len(pool) < 3:
        return None
    return rng.sample(pool, 3)


# ------------------------------------------------------------------ assembly
def verify(q):
    """Final answer check: drop any question its own source doesn't prove."""
    source = q["source_text"]
    if q["answer"] not in source or BLANK not in q["prompt"]:
        return False
    if q["prompt"].replace(BLANK, q["answer"], 1) != q["source_text"]:
        return False                                        # the blanked headline must rebuild the source exactly
    if len(q["options"]) != 4 or len(set(q["options"])) != 4 or q["answer"] not in q["options"]:
        return False
    return not any(o != q["answer"] and re.search(rf"(?<![\w.,]){re.escape(o)}(?![\w,])", source)
                   for o in q["options"])


MAX_PER_TOPIC = 2
_CAP_WORD = re.compile(r"[A-Z][A-Za-z]+|[A-Z]{2,}")
TOPIC_SKIP = GENERIC_NAMES | {"PM", "The", "A", "An", "In", "On", "As", "After", "How", "What", "Why", "Watch",
                              "Live", "Updates", "New", "Over", "Budget"}


def topic_words(title):
    """Names that identify what a headline is about ("India-Canada" -> Canada), for spreading topics."""
    return {w for w in _CAP_WORD.findall(title) if w not in TOPIC_SKIP and w not in NOT_PERSON}


def _score(story):
    """Exam relevance: Indian outlets, economy words and wide coverage first."""
    s = story.get("sources_count", 1) * 2
    if lens.origin(story["source"]["name"]) == "india":
        s += 3
    if re.search(r"\b(?:RBI|SEBI|GDP|inflation|repo|bank|budget|tax|GST|trade|export|import|deal|scheme|"
                 r"rupee|policy|crore|billion|growth|minister|government|summit)\b", story["title"], re.I):
        s += 3
    return s


def _stamp(story):
    try:
        return datetime.fromisoformat(story["publishedAt"].replace("Z", "+00:00")).timestamp()
    except (KeyError, ValueError, AttributeError):
        return 0


def build(stories, date=None, now=None, count=QUESTIONS):
    """Today's quiz from clustered stories (news.corpus())."""
    date = date or today_ist(now)
    now_ts = (now or datetime.now(IST)).timestamp()
    fresh = [s for s in stories if s.get("title") and now_ts - _stamp(s) <= MAX_AGE_SECONDS]
    by_kind, confirmed = name_pool(fresh)
    candidates = []
    for st in fresh:
        qs = figure_questions(st) + name_questions(st, confirmed)
        if not qs:
            continue
        rng = random.Random(_seed(date, st["url"]))
        for q in sorted(qs, key=lambda q: {"rate": 0, "figure": 1, "name": 2}[q["kind"]]):
            options = figure_options(q["answer"], q["context"], rng) if q["kind"] != "name" \
                else name_options(q, by_kind, rng)
            if not options:
                continue
            opts = options + [q["answer"]]
            rng.shuffle(opts)
            q.update(options=opts, answer_index=opts.index(q["answer"]), source_text=st["title"])
            if verify(q):
                candidates.append((st, q))
                break                                       # one question per story
    # Most exam-relevant first, then a date-seeded shuffle within bands so the
    # quiz mixes topics, and a cap per kind so it isn't all numbers.
    # Ties are broken by a key from the date and the story's link, never by input
    # order: every CDN server must build the identical quiz from the same news.
    candidates.sort(key=lambda c: (-_score(c[0]), _seed(date, "order", c[0]["url"])))
    caps = {"rate": 3, "figure": 4, "name": 5}
    picked, used, answers, topics = [], {}, set(), {}
    for st, q in candidates:
        if used.get(q["kind"], 0) >= caps[q["kind"]] or q["answer"] in answers:
            continue
        words = topic_words(st["title"])
        if any(topics.get(w, 0) >= MAX_PER_TOPIC for w in words):
            continue                                   # a big story (a trade deal) can't fill the quiz
        used[q["kind"]] = used.get(q["kind"], 0) + 1
        answers.add(q["answer"])
        for w in words:
            topics[w] = topics.get(w, 0) + 1
        picked.append((st, q))
        if len(picked) == count:
            break
    random.Random(_seed(date, "shuffle")).shuffle(picked)
    return {"date": date, "count": len(picked), "questions": [_public(i, st, q) for i, (st, q) in enumerate(picked)]}


def _public(i, st, q):
    others = sorted({c["source"]["name"] for c in st.get("coverage", [])} - {st["source"]["name"]})
    return {
        "id": i + 1, "kind": q["kind"], "stem": q["stem"], "prompt": q["prompt"], "options": q["options"],
        "answer_index": q["answer_index"], "answer": q["answer"],
        "source": {"name": st["source"]["name"], "url": st["url"], "publishedAt": st.get("publishedAt")},
        "headline": st["title"], "context": (st.get("description") or "")[:280], "also": others,
    }
