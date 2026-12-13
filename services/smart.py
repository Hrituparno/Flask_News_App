"""Smart analysis: the 360° panel and "Ask the Article" with no AI at all.

Everything here is extractive or counted, never generated, so it can't invent
facts. It runs on the article's full text (fetched by extract.py) and on the
other outlets' versions of the same story found by Compare Coverage.

- summary:          the 3 most central sentences (term-frequency + headline
                    overlap + lead position), kept in article order
- clickbait:        headline bait patterns + "does the body back up the headline?"
- tone:             opinion markers, loaded words, attribution and quotes per
                    1,000 words, plus opinion/comment URLs
- voices:           who is quoted or cited (named people / organisations)
- numbers:          the sentences carrying the key figures
- other_side:       how the other outlets in the cluster framed the same event
- missing_context:  concrete gaps (unattributed claims, figures without a
                    baseline, open allegations, live pages, short excerpts)
"""
import math
import re
from collections import Counter

from .cluster import STOPWORDS, _stem

# ----------------------------------------------------------------- text basics
_SENT_END = re.compile(r"[.!?…][\"”’)]*\s+(?=[\"“‘(]?[A-Z0-9])")
_ABBREV = re.compile(r"\b(Mr|Mrs|Ms|Dr|Prof|Gen|Col|Lt|Sgt|St|Jr|Sr|U\.S|U\.K|U\.N|E\.U|No|Inc|Ltd|Co|vs|approx)\.$")
_WORD = re.compile(r"[A-Za-z][A-Za-z'’\-]+|\d[\d,.]*%?")


def split_sentences(text):
    out = []
    for para in re.split(r"\n+", text or ""):
        para = re.sub(r"\s+", " ", para).strip()
        if not para:
            continue
        start = 0
        for m in _SENT_END.finditer(para):
            candidate = para[start:m.end()].strip()
            if _ABBREV.search(candidate.rstrip("\"”’) ")):   # "Mr." / "U.S." aren't sentence ends
                continue
            out.append(candidate)
            start = m.end()
        tail = para[start:].strip()
        if tail:
            out.append(tail)
    return out


def _terms(text):
    return [s for s in (_stem(w) for w in _WORD.findall(text or "")) if len(s) > 2 and s not in STOPWORDS]


def _words(text):
    return len((text or "").split())


# ------------------------------------------------------------------- summary
SUMMARY_POINTS = 5          # key points for a full article
LONG_ARTICLE_WORDS = 250    # below this, the page is a caption or stub: 3 points at most


def summarize(title, sentences, n=3):
    """The n most central sentences, in their original order."""
    cands = [(i, s) for i, s in enumerate(sentences) if 8 <= _words(s) <= 60 and not s.endswith("?")]
    # Drop sub-headings and the headline repeated as the first line.
    title_terms = set(_terms(title))
    cands = [(i, s) for i, s in cands if not (set(_terms(s)) == title_terms and title_terms)]
    if not cands:
        return [s for s in sentences[:n] if s]
    tf = Counter(t for _, s in cands for t in set(_terms(s)))
    total = len(cands)

    def score(i, s):
        terms = set(_terms(s))
        if not terms:
            return 0.0
        centrality = sum(math.log(1 + tf[t]) for t in terms) / math.sqrt(len(terms))
        headline = 1.5 * len(terms & title_terms)
        lead = 2.0 if i == cands[0][0] else 1.0 / (1 + i / max(4, total / 5))
        return centrality + headline + lead

    ranked = sorted(cands, key=lambda c: score(*c), reverse=True)
    picked = []
    for i, s in ranked:
        terms = set(_terms(s))
        # Skip near-duplicates of a sentence we already picked.
        if any(len(terms & set(_terms(p))) / max(1, min(len(terms), len(set(_terms(p))))) > 0.4 for _, p in picked):
            continue
        picked.append((i, s))
        if len(picked) == n:
            break
    return [s for _, s in sorted(picked)]


# ------------------------------------------------------------------ voices
_SAY = (r"(?:said|says|told|added|warned|argued|argues|claimed|stated|wrote|according to|insisted|explained|noted|"
        r"denounced|rejected|acknowledged|declared|announced|urged|vowed|denied|insists)")
_TITLE = (r"(?:President|Prime Minister|Chancellor|Minister|Secretary|Senator|Governor|Mayor|King|Queen|Pope|"
          r"spokesperson|spokesman|spokeswoman|CEO|chief executive|Dr\.?|Professor|journalist|leader)")
_NAME = r"(?:[A-Z][a-z]+|[A-Z]{2,})(?:[\s-](?:[A-Z][a-z]+|[A-Z]{2,}|al|bin|de|van|von|der))*"
_VOICE_PATTERNS = [
    re.compile(rf"\b{_TITLE}\s+((?:[A-Z][a-z]+\s){{0,2}}[A-Z][a-z]+)"),             # President Emmanuel Macron
    re.compile(rf"\b({_NAME})(?:,[^,]{{3,60}},)?\s+{_SAY}\b"),          # Putin said / Putin, the president, said
    re.compile(rf"\b{_SAY}\s+(?:the\s+)?({_NAME})"),                        # said Putin / according to the UN
    re.compile(rf"\b{_SAY}\s+(?:[a-z]+\s){{1,3}}({_NAME})"),                   # said bakery owner Tomas Reyes
    re.compile(rf"[\"”]\s*,?\s*({_NAME})\s+{_SAY}"),                     # ..." Putin said
]
_NOT_VOICES = set("""The A An He She They It We I This That These Those In On At But And Or So After Before
When While As If However Meanwhile Officials Authorities Experts Police Critics Analysts Residents Some Many Others
Monday Tuesday Wednesday Thursday Friday Saturday Sunday Asked Despite Unlike Ahead""".split())
# Capital cities and countries used as stand-ins for governments ("Moscow said")
# are kept only if nobody else is quoted.
_PLACES = set("""Moscow Kyiv Kiev Washington Beijing London Paris Berlin Brussels Tehran Jerusalem Gaza Delhi Tokyo
Russia Ukraine China Iran Israel India Britain France Germany Europe America Kremlin""".split())


_TITLE_WORDS = set("""President Prime Minister Chancellor Secretary Senator Governor Mayor King Queen Pope Councillor
Councilor Dr Professor Prof Judge General Gen Sir Dame Lord Lady Mr Mrs Ms Chief Leader CEO Rep""".split())


def _bare_name(name):
    parts = [p for p in name.replace(".", "").split() if p]
    while parts and parts[0] in _TITLE_WORDS:   # "Mayor Lina Okafor" -> "Lina Okafor"
        parts.pop(0)
    return " ".join(parts)


def voices(sentences, limit=6):
    counts = Counter()
    for s in sentences:
        for pat in _VOICE_PATTERNS:
            for m in pat.finditer(s):
                name = _bare_name(m.group(1).strip(" -"))
                if not name or name.split()[0] in _NOT_VOICES or len(name) < 2:
                    continue
                counts[name] += 1
    # Merge "Vladimir Putin" and "Putin" into the longest form.
    merged = Counter()
    for name, n in counts.most_common():
        tokens = set(name.split())
        key = next((m for m in merged if tokens <= set(m.split()) or set(m.split()) <= tokens), None)
        if key and len(name) > len(key):
            merged[name] = merged.pop(key) + n
        elif key:
            merged[key] += n
        else:
            merged[name] += n
    names = [name for name, _ in merged.most_common()]
    people = [n for n in names if n not in _PLACES]
    return (people or names)[:limit]


def quote_count(text):
    return len(re.findall(r"[\"“][^\"”]{12,}[\"”]", text or ""))


# ------------------------------------------------------------------ numbers
_NUMBER = re.compile(r"(?:[$£€₹]\s?\d|\d[\d,.]*\s?(?:%|percent|per cent|million|billion|trillion|bn|m\b|km|kilometers?|miles?|people|years?|deaths?|troops|homes)|\b\d{2,}[\d,.]*\b)", re.I)
_YEAR_ONLY = re.compile(r"^\D*(19|20)\d\d\D*$")


def key_numbers(sentences, limit=3):
    hits = []
    for s in sentences:
        nums = [m.group(0) for m in _NUMBER.finditer(s) if not _YEAR_ONLY.match(m.group(0))]
        if nums and 8 <= _words(s) <= 55:
            hits.append((len(nums), s))
    seen, out = set(), []
    for _, s in sorted(hits, key=lambda h: -h[0]):
        if s not in seen:
            seen.add(s)
            out.append(s)
        if len(out) == limit:
            break
    order = {s: i for i, s in enumerate(sentences)}
    return sorted(out, key=lambda s: order.get(s, 0))


# ---------------------------------------------------------------- clickbait
BAIT_PATTERNS = [
    (r"you won'?t believe", "teases instead of telling"), (r"\bshocking\b", "hype word “shocking”"),
    (r"\bstunning\b", "hype word “stunning”"), (r"\bjaw[- ]dropping\b", "hype word “jaw-dropping”"),
    (r"\bmind[- ]blowing\b", "hype word “mind-blowing”"), (r"\bthis is why\b", "withholds the answer (“this is why”)"),
    (r"\bhere'?s why\b", "withholds the answer (“here’s why”)"), (r"\bwhat happened next\b", "cliffhanger phrasing"),
    (r"\bthe truth about\b", "“the truth about” framing"), (r"\bsecret\b", "“secret” framing"),
    (r"\bslams?\b", "combative verb “slams”"), (r"\bdestroys?\b", "combative verb “destroys”"),
    (r"\bblasts?\b", "combative verb “blasts”"), (r"\bbombshell\b", "hype word “bombshell”"),
    (r"\bexplosive\b", "hype word “explosive”"), (r"\bchaos\b", "alarm word “chaos”"),
    (r"\boutrage\b", "alarm word “outrage”"), (r"\binsane\b", "hype word “insane”"),
    (r"^\d+\s+(things|ways|reasons|signs)\b", "listicle headline"), (r"\byou need to\b", "speaks to “you”"),
]


def clickbait(title, body_terms):
    title = title or ""
    low = title.lower()
    reasons = [label for pat, label in BAIT_PATTERNS if re.search(pat, low)]
    score = 2 * len(reasons)
    if title.strip().endswith("?"):
        score += 1
        reasons.append("question headline")
    caps = re.findall(r"\b[A-Z]{4,}\b", title)
    caps = [c for c in caps if c not in {"NATO", "NASA", "UEFA", "FIFA", "OPEC", "AIDS", "COVID"}]
    if caps:
        score += 1
        reasons.append("ALL-CAPS words")
    if "!" in title:
        score += 1
        reasons.append("exclamation mark")
    support = None
    head_terms = set(_terms(title))
    if body_terms and len(head_terms) >= 3:
        support = len(head_terms & body_terms) / len(head_terms)
        if support < 0.4:
            score += 2
            reasons.append(f"only {round(support * 100)}% of the headline’s key words appear in the article")
    level = "High" if score >= 4 else "Medium" if score >= 2 else "Low"
    flags = [r for r in reasons if not r.startswith("only ")]
    checks = {"support": round(support, 2) if support is not None else None, "flags": flags[:4]}
    if not reasons:
        why = "The headline states the news plainly" + (
            f", and {round(support * 100)}% of its key words are backed up in the article." if support is not None else ".")
    else:
        why = "Flags: " + "; ".join(reasons[:4]) + "."
    signals = [re.search(pat, low).group(0) for pat, _ in BAIT_PATTERNS if re.search(pat, low)][:4]
    return level, why, signals, checks


# ---------------------------------------------------------------------- tone
_OPINION = re.compile(r"\b(should|must|ought to|clearly|obviously|undoubtedly|i think|i believe|in my view|we need|"
                      r"it'?s time|disgrace\w*|shameful|ridiculous|absurd|outrageous|brilliant|terrible|failure|"
                      r"unacceptable|scandalous|reckless|naive)\b", re.I)
_LOADED = re.compile(r"\b(shocking|stunning|chaos|chaotic|outrage\w*|furious|slams?|blasts?|bombshell|explosive|"
                     r"catastroph\w+|horrif\w+|devastat\w+|terrif\w+|meltdown|panic|frenzy|carnage|nightmare)\b", re.I)
_ATTRIB = re.compile(rf"\b{_SAY}\b", re.I)
_OPINION_URL = re.compile(r"/(opinion|opinions|commentisfree|comment|editorial|op-ed|columns?|analysis)/", re.I)


def tone(text, url="", title=""):
    words = max(1, _words(text))
    per_k = lambda n: n * 1000 / words
    op = len(_OPINION.findall(text)) + len(_OPINION.findall(title)) * 2
    loaded = len(_LOADED.findall(text)) + len(_LOADED.findall(title)) * 2
    attrib = len(_ATTRIB.findall(text))
    quotes = quote_count(text)
    is_opinion_page = bool(_OPINION_URL.search(url or ""))
    opr, ldr, atr = per_k(op), per_k(loaded), per_k(attrib + quotes)

    # A single "should" in a short, well-sourced report isn't opinion: require
    # several markers, and more opinion than attribution.
    opinionated = is_opinion_page or (op >= 3 and opr >= 6 and opr > atr / 2)
    if opinionated:
        label = "Mixed" if ldr >= 4 else "Opinionated"
    elif loaded >= 2 and ldr >= 4:
        label = "Sensationalist" if atr < 6 else "Mixed"
    elif atr >= 3 or (words < 120 and opr < 2 and ldr < 2):
        label = "Objective"
    else:
        label = "Mixed" if opr >= 3 else "Objective"

    times = lambda n: "once" if n == 1 else "twice" if n == 2 else f"{n} times"
    bits = []
    if is_opinion_page:
        bits.append("Published as opinion or analysis")
    if attrib + quotes == 0:
        bits.append("No sources are cited or quoted")
    else:
        cited = f"cites sources {times(attrib)}" if attrib else "cites no sources by name"
        quoted = f"quotes people directly {times(quotes)}" if quotes else "has no direct quotes"
        bits.append(f"It {cited} and {quoted}")
    if op + loaded == 0:
        bits.append("uses no opinion or emotionally loaded words")
    else:
        parts = [f"{op} opinion word{'s' if op != 1 else ''}" if op else "",
                 f"{loaded} loaded word{'s' if loaded != 1 else ''}" if loaded else ""]
        bits.append("uses " + " and ".join(p for p in parts if p))
    framing = "; ".join(bits) + f" (about {words:,} words read)."
    return label, framing[0].upper() + framing[1:]


# ---------------------------------------------------------- other side / gaps
def other_side(article, coverage, speakers):
    out = []
    for c in (coverage or [])[:3]:
        src = (c.get("source") or {}).get("name") or "Another outlet"
        lead = (c.get("description") or "").strip()
        lead = split_sentences(lead)[0] if lead else ""
        line = f"{src} frames it as: “{c.get('title', '').strip()}”"
        if lead and len(lead) < 220:
            line += f" ({lead})"
        out.append(line)
    if out:
        return out
    if speakers:
        out.append("Voices in this report: " + ", ".join(speakers[:5]) + ". Ask whose view is missing.")
    out.append("No other outlet in today’s feeds covered this story. Compare with a second source before drawing conclusions.")
    return out


_UNATTRIBUTED = re.compile(r"\b(reportedly|it is (believed|understood)|sources say|it was claimed|allegedly|is said to)\b", re.I)
_ALLEGATION = re.compile(r"\b(alleg\w+|accus\w+|claims?|suspected|denie[sd]|disputed)\b", re.I)
_BASELINE = re.compile(r"\b(compared|than|up from|down from|since|last year|previous|average|record|rose|fell|increase|decrease)\b", re.I)
_FUTURE = re.compile(r"\b(will|is expected to|are expected to|plans? to|is set to|could|may|next week|next month|upcoming)\b", re.I)


def missing_context(article, text, sentences, full_text, numbers):
    gaps = []
    if not full_text:
        gaps.append("Only the headline and summary were available, so this check is based on a short excerpt.")
    if re.search(r"/live/|live-|\blive\b", (article.get("url") or "") + " " + (article.get("title") or ""), re.I):
        gaps.append("This is a live page: facts are still being updated.")
    unattributed = len(_UNATTRIBUTED.findall(text))
    if unattributed:
        gaps.append(f"{unattributed} claim{'s' if unattributed != 1 else ''} rest on unnamed or indirect sourcing "
                    "(“reportedly”, “sources say”, “allegedly”).")
    if numbers and not any(_BASELINE.search(s) for s in numbers):
        gaps.append("The key figures come without a comparison (previous years, averages), so their scale is hard to judge.")
    if _ALLEGATION.search(text) and len(gaps) < 3:
        gaps.append("Some central claims are allegations or disputed; check whether the other side has responded.")
    if sum(1 for s in sentences if _FUTURE.search(s)) >= 3 and len(gaps) < 3:
        gaps.append("Much of the story is about what may happen next; outcomes aren’t known yet.")
    if not gaps:
        gaps.append("No obvious gaps found by the automatic checks; the original report may still omit wider background.")
    return gaps[:3]


# ------------------------------------------------------------------- analyze
def analyze(article, text, full_text, coverage=()):
    title = article.get("title") or ""
    body = text or f"{article.get('description') or ''}"
    sentences = split_sentences(body)
    body_terms = set(_terms(body)) if full_text else set()
    words_read = _words(body)
    points = SUMMARY_POINTS if full_text and words_read >= LONG_ARTICLE_WORDS else 3
    summary = summarize(title, sentences, n=points) or [article.get("description") or title]
    level, why, signals, checks = clickbait(title, body_terms)
    tone_label, framing = tone(body, article.get("url", ""), title)
    speakers = voices(sentences)
    numbers = key_numbers(sentences)
    words = _words(body)
    confidence = 85 if full_text and words > 300 else 65 if full_text else 35
    return {
        "summary": summary[:points],
        "clickbait": level,
        "clickbait_reason": why,
        "clickbait_checks": checks,
        "signals": signals,
        "tone": tone_label,
        "framing": framing,
        "other_side": other_side(article, coverage, speakers),
        "missing_context": missing_context(article, body, sentences, full_text, numbers),
        "voices": speakers,
        "numbers": numbers,
        "confidence": confidence,
        "words_read": words if full_text else 0,
    }


# ----------------------------------------------------------------------- ask
_Q_WHO = re.compile(r"\b(who|quoted|quote|said|says|sources?|voices?)\b", re.I)
_Q_NUM = re.compile(r"\b(how (many|much)|numbers?|figures?|statistics?|stats|cost|percent|data)\b", re.I)
_Q_NEXT = re.compile(r"\b(next|future|happen|going to|will|expect\w*|outlook|watch)\b", re.I)
_Q_SUM = re.compile(r"\b(summar\w+|tl;?dr|explain|like i'?m|eli5|what happened|in short|main point|gist|overview)\b", re.I)


def _bm25(question, sentences, k1=1.4, b=0.75):
    q = set(_terms(question))
    if not q or not sentences:
        return []
    docs = [_terms(s) for s in sentences]
    avg = sum(len(d) for d in docs) / len(docs) or 1
    df = Counter(t for d in docs for t in set(d))
    n = len(docs)
    scored = []
    for i, d in enumerate(docs):
        tf = Counter(d)
        s = 0.0
        for t in q:
            if tf[t]:
                idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
                s += idf * tf[t] * (k1 + 1) / (tf[t] + k1 * (1 - b + b * len(d) / avg))
        if s > 0:
            scored.append((s, i))
    if not scored:
        return []
    # Require that the question's *distinctive* words are covered: a passage
    # matching only "discuss" must not answer "did they discuss football?".
    weight = {t: math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5)) for t in q}
    best = set(docs[max(scored)[1]])
    covered = sum(w for t, w in weight.items() if t in best) / sum(weight.values())
    if covered < 0.5:
        return []
    return [i for _, i in sorted(scored, reverse=True)]


def answer(article, text, question, full_text):
    title = article.get("title") or ""
    sentences = split_sentences(text or article.get("description") or "")
    bullets = lambda items: "\n".join(f"- {s}" for s in items)
    if not sentences:
        return "There isn’t enough of the article available to answer that. Try “Read at source”."

    if _Q_WHO.search(question):
        speakers = voices(sentences)
        quoted = sorted((s for s in sentences if re.search(r"[\"“][^\"”]{8,}[\"”]", s)),
                        key=lambda s: -len(re.findall(r"[\"“]", s)))[:3]
        quoted = quoted or [s for s in sentences if _ATTRIB.search(s)][:3]
        if speakers or quoted:
            head = ("Quoted or cited: " + ", ".join(speakers) + ".") if speakers else "Attributed passages:"
            return head + ("\n" + bullets(quoted) if quoted else "")
    if _Q_NUM.search(question):
        nums = key_numbers(sentences, limit=4)
        if nums:
            return "Key figures in the article:\n" + bullets(nums)
    if _Q_SUM.search(question):
        return "In short, from the article itself:\n" + bullets(summarize(title, sentences))
    if _Q_NEXT.search(question):
        future = [s for s in sentences if _FUTURE.search(s) and 8 <= _words(s) <= 55][:3]
        if future:
            return "What the article says about what comes next:\n" + bullets(future)

    hits = _bm25(question, sentences)[:3]
    if hits:
        return "Most relevant passages:\n" + bullets(sentences[i] for i in sorted(hits))
    return ("The article doesn’t seem to mention that." +
            ("" if full_text else " (Only its summary was available.)"))
