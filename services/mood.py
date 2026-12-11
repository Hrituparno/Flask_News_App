"""Zero-cost "Global Mood" scoring: keyword lexicons, no AI calls.

Each article gets a score and one of three labels:
  constructive: breakthroughs, solutions, progress, discovery
  heavy:        violence, disaster, crisis: likely doomscroll material
  neutral:      everything else
The headline counts double because it sets the reader's first impression.
"""
import re

CONSTRUCTIVE = [
    "breakthrough", "breakthroughs", "discover*", "cure", "cured", "innovat*", "invent*",
    "solution", "solutions", "solve", "solved", "renewable", "clean energy", "solar", "restore", "restored",
    "recovery", "recovers", "rebound", "record high", "milestone", "first-ever",
    "rescue", "rescued", "saved", "protects", "conservation", "reforest*",
    "volunteer*", "donat*", "charity", "award", "awarded", "wins", "won", "celebrat*", "peace deal",
    "ceasefire", "reunite*", "hope", "hopes", "progress", "improve*", "affordable",
    "vaccine", "treatment", "therapy", "study finds", "scientists", "researchers", "astronom*",
    "fossil", "species", "telescope", "spacecraft", "robot*", "inspir*",
]

HEAVY = [
    "killed", "kills", "kill", "dead", "death", "deaths", "dies", "died", "murder*", "shooting", "shot",
    "stabbing", "attack", "attacks", "bomb*", "explosion", "war", "wars", "airstrike*", "missile*", "invasion",
    "massacre", "hostage*", "terror*", "crash", "crashes", "disaster", "earthquake", "flood", "floods", "wildfire*",
    "hurricane", "famine", "outbreak", "pandemic", "crisis", "collapse*", "recession", "layoffs",
    "fraud", "scandal", "corruption", "arrested", "jailed", "sentenced", "lawsuit", "abuse",
    "riot*", "clashes", "threat", "threats", "warns", "fears", "panic", "plunge*", "slump*", "toll",
]


def _compile(words):
    # A trailing * marks a deliberate prefix ("celebrat*" -> celebrate, celebration);
    # everything else must match as a whole word so "war" never hits "warm".
    parts = [rf"\b{re.escape(w[:-1])}\w*" if w.endswith("*") else rf"\b{re.escape(w)}\b" for w in words]
    return re.compile("|".join(parts), re.I)


_POS = _compile(CONSTRUCTIVE)
_NEG = _compile(HEAVY)


def score_article(title, description=""):
    # Contractions would otherwise feed false hits ("won't" contains "won").
    title, description = (re.sub(r"\b(won|can|don|isn|didn)['’]t\b", "not", t or "", flags=re.I) for t in (title, description))
    pos = 2 * len(_POS.findall(title)) + len(_POS.findall(description))
    neg = 2 * len(_NEG.findall(title)) + len(_NEG.findall(description))
    score = pos - 1.4 * neg
    if neg >= 2 and score < 0:
        label = "heavy"
    elif pos >= 2 and score >= 1.5:
        label = "constructive"
    else:
        label = "neutral"
    return {"score": round(score, 1), "label": label}


def summarize_mood(articles):
    """Feed-level gauge: 0 = all heavy, 100 = all constructive."""
    counts = {"constructive": 0, "neutral": 0, "heavy": 0}
    for a in articles:
        counts[(a.get("mood") or {}).get("label", "neutral")] += 1
    total = sum(counts.values()) or 1
    index = round(50 + 50 * (counts["constructive"] - counts["heavy"]) / total)
    return {**counts, "total": sum(counts.values()), "index": max(0, min(100, index))}
