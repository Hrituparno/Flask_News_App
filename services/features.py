"""AI features, designed around free-tier quotas.

- analyze(): ONE model call returns everything the 360° panel needs
  (summary bullets, clickbait rating, tone, other side, missing context).
- ask(): one call per question for the "Ask the Article" drawer.
Commute audio needs no AI at all (it reads summaries already on the page).

Each feature falls back to an offline heuristic when no key is configured
or the providers fail. Responses carry `mode` ("ai" | "demo" | "fallback")
so the UI labels results honestly.
"""
import logging
import re
from collections import OrderedDict

from . import llm
from .extract import build_context
from .http import Deadline

log = logging.getLogger(__name__)

TONES = ["Objective", "Opinionated", "Sensationalist", "Mixed"]
LEVELS = ["Low", "Medium", "High"]

_cache = OrderedDict()
_CACHE_SIZE = 300


def _remember(key, value):
    _cache[key] = value
    _cache.move_to_end(key)
    if len(_cache) > _CACHE_SIZE:
        _cache.popitem(last=False)


def _mode_for_failure():
    return "fallback" if llm.is_configured() else "demo"


def _sentences(text):
    text = re.sub(r"\s+", " ", text or "").strip()
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'“])", text) if len(s.strip()) > 20]


# --------------------------------------------------------------------------
# Analyze: one call, everything at once
# --------------------------------------------------------------------------
ANALYZE_SYSTEM = """You are a concise news editor and media-literacy analyst. Read the article and return ONE JSON object, nothing else, with exactly these keys:

{
  "summary": ["3 bullets, each one sentence, max 25 words, facts from the text only"],
  "clickbait": "Low" | "Medium" | "High",
  "clickbait_reason": "one sentence on why, referring to the headline and framing",
  "signals": ["up to 4 short phrases quoted from the headline/text that drove the clickbait or tone call"],
  "tone": "Objective" | "Opinionated" | "Sensationalist" | "Mixed",
  "framing": "one or two sentences on how the story is framed",
  "other_side": ["2-3 bullets: what credible people who see this differently would argue, or which stakeholders are missing"],
  "missing_context": ["1-3 bullets: background a reader needs to judge the story"],
  "confidence": 0-100
}

Rules:
- Clickbait = how much the headline exaggerates, withholds or emotionally baits compared with what the text supports. Low means the headline states the news plainly.
- Be even-handed across political perspectives. Describe other views fairly; never invent quotes, names, numbers or events.
- If the text is too short to judge, say so in "framing" and lower "confidence"."""

ANALYZE_SCHEMA = {  # used by Gemini; Groq relies on the JSON shape in the prompt
    "type": "OBJECT",
    "properties": {
        "summary": {"type": "ARRAY", "items": {"type": "STRING"}},
        "clickbait": {"type": "STRING", "enum": LEVELS},
        "clickbait_reason": {"type": "STRING"},
        "signals": {"type": "ARRAY", "items": {"type": "STRING"}},
        "tone": {"type": "STRING", "enum": TONES},
        "framing": {"type": "STRING"},
        "other_side": {"type": "ARRAY", "items": {"type": "STRING"}},
        "missing_context": {"type": "ARRAY", "items": {"type": "STRING"}},
        "confidence": {"type": "INTEGER"},
    },
    "required": ["summary", "clickbait", "clickbait_reason", "signals", "tone", "framing",
                 "other_side", "missing_context", "confidence"],
}

BAIT_PATTERNS = [
    r"you won'?t believe", r"\bshocking\b", r"\bstunning\b", r"\bjaw[- ]dropping\b", r"\bmind[- ]blowing\b",
    r"\bthis is why\b", r"\bhere'?s why\b", r"\bwhat happened next\b", r"\bthe truth about\b",
    r"\bsecret\b", r"\bslams?\b", r"\bdestroys?\b", r"\bbombshell\b", r"\bexplosive\b", r"\bchaos\b",
    r"\boutrage\b", r"\binsane\b", r"\bunbelievable\b", r"^\d+\s+(things|ways|reasons|signs)\b",
]
OPINION = [r"\bshould\b", r"\bmust\b", r"\bclearly\b", r"\bobviously\b", r"\bdisgrace", r"\bshameful\b",
           r"\bridiculous\b", r"\babsurd\b", r"\bin my view\b", r"\bit'?s time\b", r"\bopinion\b", r"\bcomment\b"]


def heuristic_analysis(article):
    title = article.get("title") or ""
    desc = article.get("description") or ""
    body = f"{desc} {(article.get('content') or '').split('[+')[0]}"
    low_title, low_all = title.lower(), f"{title} {body}".lower()

    bait_hits = [m.group(0) for m in (re.search(p, low_title) for p in BAIT_PATTERNS) if m]
    bait = len(bait_hits) * 2 + title.count("!") + (title.strip().endswith("?")) \
        + len(re.findall(r"\b[A-Z]{4,}\b", title))
    opinion_hits = [p for p in OPINION if re.search(p, low_all)]
    clickbait = "High" if bait >= 4 else "Medium" if bait >= 2 else "Low"
    if bait >= 3 and opinion_hits:
        tone = "Mixed"
    elif bait >= 3:
        tone = "Sensationalist"
    elif len(opinion_hits) >= 2:
        tone = "Opinionated"
    else:
        tone = "Objective"

    sents = _sentences(body) or ([desc] if desc else [title])
    signals = bait_hits[:4]
    return {
        "summary": sents[:3],
        "clickbait": clickbait,
        "clickbait_reason": (
            "Headline-only keyword check (AI is offline): "
            + ("no bait patterns found." if not bait else f"{bait} bait signal(s) such as questions, caps or hype words.")
        ),
        "signals": signals,
        "tone": tone,
        "framing": "Quick offline scan of the headline and summary; connect an AI key for a full reading of the article.",
        "other_side": [
            f"Who benefits from the outcome described in “{' '.join(title.split()[:12])}”, and who bears the cost?",
            "Would people directly affected, or those holding the opposite view, describe the same facts differently?",
        ],
        "missing_context": [
            "How big is this compared with previous years or similar events?",
            "Which claims are attributed to named, checkable sources?",
        ],
        "confidence": 30,
    }


# Keep the prompt small: Groq's free plan allows 8K tokens/minute and 200K/day
# per model, and reasoning tokens count too. ~6,000 chars is about 1,500 tokens.
CONTEXT_CHARS = 6000


def _as_list(value):
    """Models sometimes return a bulleted string instead of an array."""
    if isinstance(value, str):
        parts = re.split(r"\n+|(?:^|\s)[-•*]\s+|(?:^|\s)\d+[.)]\s+", value)
        return [p for p in (x.strip(" -•*") for x in parts) if p]
    if isinstance(value, dict):
        return [str(v) for v in value.values()]
    return list(value or [])


def _clean_analysis(data):
    def lst(key, n, max_len=320):
        items = _as_list(data.get(key))
        return [str(i).strip()[:max_len] for i in items if str(i).strip()][:n]

    try:
        conf = max(0, min(100, int(data.get("confidence", 60))))
    except (TypeError, ValueError):
        conf = 60
    bait = str(data.get("clickbait") or "").strip().capitalize()
    bait = {"Med": "Medium", "Moderate": "Medium", "None": "Low", "Minimal": "Low"}.get(bait, bait)
    return {
        "summary": lst("summary", 3),
        "clickbait": bait if bait in LEVELS else "Medium",
        "clickbait_reason": str(data.get("clickbait_reason") or "").strip()[:400],
        "signals": lst("signals", 4, 80),
        "tone": data.get("tone") if data.get("tone") in TONES else "Mixed",
        "framing": str(data.get("framing") or "").strip()[:500],
        "other_side": lst("other_side", 3),
        "missing_context": lst("missing_context", 3),
        "confidence": conf,
    }


def analyze(article):
    key = ("analyze", article.get("url"))
    if key in _cache:
        return {**_cache[key], "cached": True}
    deadline = Deadline()
    context, full = build_context(article, deadline, max_chars=CONTEXT_CHARS)
    try:
        data, provider, model = llm.generate_json(ANALYZE_SYSTEM, context, ANALYZE_SCHEMA, deadline)
        result = {**_clean_analysis(data), "mode": "ai", "provider": provider, "model": model, "full_text": full}
        if not result["summary"]:
            # Keep the AI's analysis; borrow the summary from the article itself.
            result["summary"] = heuristic_analysis(article)["summary"]
        _remember(key, result)
        return result
    except llm.LLMError as exc:
        log.info("analyze fallback: %s", exc)
        return {**heuristic_analysis(article), "mode": _mode_for_failure(), "full_text": full}


# --------------------------------------------------------------------------
# Ask the Article
# --------------------------------------------------------------------------
ASK_SYSTEM = """You answer a reader's follow-up questions about ONE news article, provided below.

Rules:
- Ground every factual statement in the article text. If the article doesn't cover something, say "The article doesn't say", then, if helpful, give clearly labelled general background ("General context: ...").
- Never invent quotes, numbers, names or events.
- "Explain like I'm 12" means simple words and an everyday analogy; impact questions mean concrete, cautious reasoning.
- Keep answers under 150 words unless asked for more. Plain text; simple "-" bullets are fine.

ARTICLE
=======
{context}"""


def heuristic_answer(article, question):
    text = f"{article.get('description') or ''} {(article.get('content') or '').split('[+')[0]}"
    sents = _sentences(text)
    q_words = set(re.findall(r"[a-z]{4,}", question.lower()))
    ranked = sorted(sents, key=lambda s: -len(q_words & set(re.findall(r"[a-z]{4,}", s.lower()))))
    best = ranked[:2] or [article.get("title", "")]
    return "AI chat is offline, so here are the most relevant lines from the article:\n- " + "\n- ".join(best)


def ask(article, question, history):
    deadline = Deadline()
    context, full = build_context(article, deadline, max_chars=CONTEXT_CHARS)
    turns = []
    for msg in history[-6:]:
        role = "model" if msg.get("role") == "assistant" else "user"
        content = str(msg.get("content") or "")[:1500]
        if content:
            turns.append((role, content))
    while turns and turns[0][0] != "user":  # conversations must open with a user turn
        turns.pop(0)
    turns.append(("user", question))
    try:
        answer, provider, model = llm.generate_text(ASK_SYSTEM.format(context=context), turns, deadline)
        return {"answer": answer, "mode": "ai", "provider": provider, "model": model, "full_text": full}
    except llm.LLMError as exc:
        log.info("ask fallback: %s", exc)
        return {"answer": heuristic_answer(article, question), "mode": _mode_for_failure(), "full_text": full}
