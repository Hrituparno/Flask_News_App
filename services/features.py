"""AI features, designed around free-tier quotas.

- analyze(): ONE model call returns everything the 360° panel needs
  (summary bullets, clickbait rating, tone, other side, missing context).
- ask(): one call per question for the "Ask the Article" drawer.
Commute audio needs no AI at all (it reads summaries already on the page).

With no key configured, both features run on services/smart.py: extractive,
counted analysis of the full article (no AI, nothing generated). The same
engine is the fallback when a provider fails. Responses carry `mode`
("ai" | "smart" | "fallback") so the UI labels results honestly.
"""
import logging
import re
from collections import OrderedDict

from . import llm, smart
from .extract import build_context, fetch_full_text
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
    # "smart": no AI key, so the no-AI analysis is the intended experience.
    # "fallback": a key is set but the provider failed; same engine, labelled as such.
    return "fallback" if llm.is_configured() else "smart"


SMART_FETCH_CAP = 4.0  # without an AI call we can give the article fetch more of the 8 s budget


def _smart_inputs(article, deadline, full=None):
    """Full article text (or the feed summary) for the no-AI engine."""
    if full is None and not article.get("demo"):
        full = fetch_full_text(article.get("url"), deadline, cap=SMART_FETCH_CAP)
    text = full or " ".join(filter(None, [article.get("description"), (article.get("content") or "").split("[+")[0]]))
    return text, bool(full)


def smart_analysis(article, deadline=None, full=None):
    text, has_full = _smart_inputs(article, deadline or Deadline(), full)
    result = smart.analyze(article, text, has_full, article.get("coverage") or [])
    return {**result, "full_text": has_full}


def _sentences(text):
    text = re.sub(r"\s+", " ", text or "").strip()
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'“])", text) if len(s.strip()) > 20]


# --------------------------------------------------------------------------
# Analyze: one call, everything at once
# --------------------------------------------------------------------------
ANALYZE_SYSTEM = """You are a concise news editor and media-literacy analyst. Read the article and return ONE JSON object, nothing else, with exactly these keys:

{
  "summary": ["up to 5 bullets (3 if the text is short), each one sentence, max 35 words, facts from the text only"],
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
        "summary": lst("summary", 5),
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
    key = ("analyze", article.get("url"), llm.is_configured())
    if key in _cache:
        return {**_cache[key], "cached": True}
    deadline = Deadline()
    if not llm.is_configured():
        result = {**smart_analysis(article, deadline), "mode": "smart"}
        _remember(key, result)
        return result
    context, full = build_context(article, deadline, max_chars=CONTEXT_CHARS)
    try:
        data, provider, model = llm.generate_json(ANALYZE_SYSTEM, context, ANALYZE_SCHEMA, deadline)
        result = {**_clean_analysis(data), "mode": "ai", "provider": provider, "model": model, "full_text": full}
        if not result["summary"]:
            # Keep the AI's analysis; borrow the summary from the article itself.
            result["summary"] = smart_analysis(article, deadline)["summary"]
        _remember(key, result)
        return result
    except llm.LLMError as exc:
        log.info("analyze fallback: %s", exc)
        full_text = fetch_full_text(article.get("url"), deadline) if full else None
        return {**smart_analysis(article, deadline, full=full_text), "mode": "fallback"}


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


def ask(article, question, history):
    deadline = Deadline()
    if not llm.is_configured():
        text, has_full = _smart_inputs(article, deadline)
        return {"answer": smart.answer(article, text, question, has_full), "mode": "smart", "full_text": has_full}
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
        text, has_full = _smart_inputs(article, deadline, fetch_full_text(article.get("url"), deadline) if full else None)
        return {"answer": smart.answer(article, text, question, has_full), "mode": "fallback", "full_text": has_full}
