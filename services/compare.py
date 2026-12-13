"""Coverage intelligence: compare how outlets report the same event. No AI.

Two checks run over each story cluster (the same event from 2+ outlets):

numbers_check  Pulls human-impact figures (deaths, injured, missing,
               arrested, evacuated, displaced, rescued, hostages, quake
               magnitude) from each outlet's headline and summary, then
               flags where they disagree.

               "At least 1,300" and "1,770" are *consistent* (both can be
               true) but have different values, so they are shown as "figures
               vary", which usually means a count that rose as the story
               developed. "11 dead" and "14 dead" from two exact counts
               *conflict*. Each figure keeps its qualifier, so the check
               never claims more certainty than the reports do.

               Money and percentages are deliberately left out: "$48 billion",
               "C$70 billion" and "$50 billion" were all correct for the same
               India-Canada deal (different currencies and targets), so
               comparing them would raise false alarms.

word_choice    For contested vocabulary ("militants" / "fighters" / "terrorists",
               "killed" / "died", "protesters" / "rioters"), shows which word
               each outlet chose when they differ.

Why rules rather than a language model: this feature exists to catch numbers
that don't match, and language models are known to invent numbers. Every
figure shown here is copied from the publisher's own text.
"""
import re

WORD_NUMBERS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
    "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
    "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
    "hundred": 100, "dozen": 12,
}
SCALES = {"thousand": 1e3, "lakh": 1e5, "million": 1e6, "crore": 1e7, "billion": 1e9}

# Metric vocabulary: exact words, plus prefixes only where they're unambiguous
# ("kill" -> killed/killing; but not "die", which would match "diesel").
METRIC_WORDS = [
    ("deaths", {"dead", "died", "die", "dies", "death", "deaths", "fatalities", "fatality", "toll"}, ("kill",)),
    ("injured", {"hurt"}, ("injur", "wound")),
    ("missing", {"missing"}, ()),
    ("arrested", {"detention", "detained", "detains"}, ("arrest",)),
    ("evacuated", set(), ("evacuat",)),
    ("displaced", {"homeless"}, ("displac",)),
    ("rescued", {"rescued"}, ()),          # not "rescuers": "Rescuers recovered three bodies" is no rescue count
    ("hostages", set(), ("hostage",)),
    ("magnitude", {"magnitude"}, ()),
]
METRIC_LABELS = {
    "deaths": "Deaths", "injured": "Injured", "missing": "Missing", "arrested": "Arrested",
    "evacuated": "Evacuated", "displaced": "Displaced", "rescued": "Rescued", "hostages": "Hostages",
    "magnitude": "Magnitude",
}
# Qualifier words just before a number -> how to read the figure.
QUALIFIERS = {
    ("at", "least"): "at least", ("more", "than"): "more than", ("over",): "more than",
    ("upwards", "of"): "more than", ("nearly",): "nearly", ("almost",): "nearly", ("close", "to"): "nearly",
    ("about",): "about", ("around",): "about", ("some",): "about", ("roughly",): "about",
    ("approximately",): "about", ("up", "to"): "up to",
}
STOP_RIGHT = {"and", "while", "with", "as", "but", "after", "before", "including"}
NOT_A_COUNT_NEXT = {"years", "year", "am", "pm", "per", "percent", "km", "kilometres", "kilometers",
                    "miles", "metres", "meters", "hours", "minutes", "days", "weeks", "months", "%"}

# A comma belongs to a number only before 2-3 digits ("1,000", "1,00,000"), never in
# "kills 11, injures 25" (where swallowing it read 11 as an injury count).
TOKEN = re.compile(r"\d+(?:,\d{2,3})*(?:\.\d+)?|[A-Za-z]+(?:['’][a-z]+)?|[.;:!?(),]")


def _number(tok):
    t = tok.lower()
    if t in WORD_NUMBERS:
        return float(WORD_NUMBERS[t])
    if t[0].isdigit():
        try:
            return float(t.replace(",", ""))
        except ValueError:
            return None
    return None


def _metric(tok):
    t = tok.lower()
    for metric, exact, prefixes in METRIC_WORDS:
        if t in exact or any(t.startswith(p) for p in prefixes):
            return metric
    return None


def extract_figures(text):
    """[(metric, value, qualifier, snippet)] for human-impact figures in `text`."""
    text = (text or "").replace("-", " ")            # "7.1-magnitude", "16-year-old"
    toks = TOKEN.findall(text)
    found = []
    i = 0
    while i < len(toks):
        value = _number(toks[i])
        if value is None:
            i += 1
            continue
        start = i
        # Multi-word numbers: "1.7 million", "two hundred", "4.6 lakh crore"
        j = i + 1
        while j < len(toks) and toks[j].lower() in SCALES:
            value *= SCALES[toks[j].lower()]
            j += 1
        if j < len(toks) and toks[j].lower() in NOT_A_COUNT_NEXT:
            i = j
            continue
        is_year = toks[i].isdigit() and 1900 <= value <= 2100 and "," not in toks[i]
        # Look right (pattern "11 people killed"): up to 3 words, stop at a clause break.
        metric = None
        for k in range(j, min(j + 3, len(toks))):
            t = toks[k].lower()
            if not t[0].isalpha() or t in STOP_RIGHT or _number(t) is not None:
                break
            metric = _metric(t)
            if metric:
                break
        # "rose from 11 to 14": the second number shares the first one's metric.
        if not metric and start >= 2 and toks[start - 1].lower() == "to" and found \
                and found[-1][4] == start - 2:
            metric = found[-1][0]
        # Look left (pattern "killed at least 11", "death toll rose to 14"): up to 4 words.
        if not metric:
            for k in range(start - 1, max(start - 5, -1), -1):
                t = toks[k].lower()
                if not t[0].isalpha() or _number(t) is not None or t == "and":
                    break
                metric = _metric(t)
                if metric:
                    break
        if metric == "magnitude" and not (2 <= value <= 10):
            metric = None
        if metric and not is_year:
            qual = "exact"
            for words, q in QUALIFIERS.items():
                n = len(words)
                if start - n >= 0 and tuple(t.lower() for t in toks[start - n:start]) == words:
                    qual = q
                    break
            snippet = " ".join(toks[max(0, start - 4):min(len(toks), j + 3)])
            found.append((metric, value, qual, snippet, i))
        i = j
    return [f[:4] for f in found]


def _range(value, qual):
    if qual in ("at least", "more than"):
        return value, float("inf")
    if qual == "nearly":
        return value * 0.9, value
    if qual == "about":
        return value * 0.9, value * 1.1
    if qual == "up to":
        return 0.0, value
    return value, value


def display(value, qual, metric):
    if metric == "magnitude":
        num = f"{value:.1f}"
    elif value >= 1e7 and value % 1e6 == 0:
        num = f"{value / 1e6:g} million"
    else:
        num = f"{int(value):,}" if value == int(value) else f"{value:,.1f}"
    return num if qual == "exact" else f"{qual} {num}"


def numbers_check(versions):
    """Compare figures across outlets. `versions`: dicts with source/title/description/publishedAt.

    Returns {"status": "conflict"|"varies"|"agree", "metrics": [...]} or None
    when fewer than two outlets report the same kind of figure.
    """
    per_metric = {}   # metric -> {source: (value, qual, published)}
    for v in versions:
        src = (v.get("source") or {}).get("name") or "?"
        figures = extract_figures(v.get("title")) + extract_figures(v.get("description"))
        best = {}
        for metric, value, qual, _ in figures:
            # Several figures for one metric in one report ("rose from 11 to 14"): keep the largest.
            if metric not in best or value > best[metric][0]:
                best[metric] = (value, qual)
        for metric, (value, qual) in best.items():
            per_metric.setdefault(metric, {}).setdefault(src, (value, qual, v.get("publishedAt") or ""))

    metrics, worst = [], "agree"
    rank = {"agree": 0, "varies": 1, "conflict": 2}
    for metric, by_src in per_metric.items():
        if len(by_src) < 2:
            continue
        rows = sorted(by_src.items(), key=lambda kv: kv[1][2], reverse=True)   # newest report first
        ranges = [_range(v, q) for _, (v, q, _) in rows]
        lo, hi = max(r[0] for r in ranges), min(r[1] for r in ranges)
        values = [v for _, (v, _, _) in rows]
        if lo > hi + 1e-9:
            status = "conflict"
        elif metric == "magnitude":
            status = "varies" if max(values) - min(values) >= 0.2 else "agree"
        else:
            status = "varies" if max(values) > min(values) * 1.1 else "agree"
        metrics.append({
            "metric": metric,
            "label": METRIC_LABELS[metric],
            "status": status,
            "reports": [{"source": src, "figure": display(v, q, metric), "value": v, "qualifier": q,
                         "publishedAt": pub or None} for src, (v, q, pub) in rows],
        })
        if rank[status] > rank[worst]:
            worst = status
    if not metrics:
        return None
    metrics.sort(key=lambda m: (-rank[m["status"]], m["metric"]))
    return {"status": worst, "metrics": metrics}


# Contested vocabulary: (label, words, neutral words). A group is shown only
# when outlets chose differently AND at least one choice is outside the
# neutral set: "killed" vs "died" is just style, "killed" vs "massacred" is framing.
WORD_CHOICE = [
    ("Describing armed groups", ("militant", "militants", "terrorist", "terrorists", "fighter", "fighters",
                                 "rebel", "rebels", "insurgent", "insurgents", "gunman", "gunmen",
                                 "jihadist", "jihadists", "extremist", "extremists", "resistance"), set()),
    ("Describing deaths", ("killed", "died", "dead", "massacre", "massacred", "slaughtered", "murdered",
                           "slain", "perished"), {"killed", "died", "dead", "slain", "perished"}),
    ("Describing crowds", ("protesters", "protestors", "demonstrators", "rioters", "mob", "activists",
                           "agitators"), {"protesters", "protestors", "demonstrators"}),
    ("Describing the state", ("regime", "government", "administration", "junta"), {"government", "administration"}),
    ("Describing territory", ("occupied", "disputed", "annexed", "contested"), set()),
    ("Describing statements", ("claimed", "claims", "admitted", "admits", "insisted", "insists", "alleged",
                               "alleges", "denied", "denies"), set()),
    ("Describing the attack", ("attack", "strike", "strikes", "raid", "bombing", "assault", "operation",
                               "offensive"), {"attack", "strike", "strikes"}),
]
_WORD = re.compile(r"[a-z]+")


def word_choice(versions):
    """[{label, choices: [{source, words}]}] where outlets framed the event differently."""
    texts = {}
    for v in versions:
        src = (v.get("source") or {}).get("name") or "?"
        texts.setdefault(src, set()).update(_WORD.findall(f"{v.get('title') or ''} {v.get('description') or ''}".lower()))
    out = []
    for label, vocab, neutral in WORD_CHOICE:
        choices = []
        for src, words in texts.items():
            used = [w for w in vocab if w in words]
            if used:
                choices.append({"source": src, "words": used[:3]})
        distinct = {tuple(c["words"]) for c in choices}
        loaded = any(w not in neutral for c in choices for w in c["words"])
        if len(choices) >= 2 and len(distinct) >= 2 and loaded:
            out.append({"label": label, "choices": choices})
    return out


def compare(versions):
    """Both checks for one cluster, or None when there's nothing to show."""
    if len({(v.get("source") or {}).get("name") for v in versions}) < 2:
        return None
    nums, words = numbers_check(versions), word_choice(versions)
    if not nums and not words:
        return None
    return {"numbers": nums, "word_choice": words}
