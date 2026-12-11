"""AI features: summary, 360° perspective analysis, audio briefings, article Q&A.

Every feature tries Gemini first. If no key is configured, or the call fails,
it falls back to a lightweight offline heuristic so the app keeps working in
demo mode. Responses carry `mode`: "ai", "demo" (no key) or "fallback"
(key set but the call failed) so the UI can label them honestly.
"""
import logging
import re
from collections import OrderedDict

from . import llm
from .extract import build_context

log = logging.getLogger(__name__)

TONES = ["Objective", "Opinionated", "Sensationalist", "Mixed"]

_result_cache = OrderedDict()
_CACHE_SIZE = 256


def _cached(key, fn):
    if key in _result_cache:
        _result_cache.move_to_end(key)
        return _result_cache[key]
    value = fn()
    if value.get("mode") == "ai":  # only cache real model output
        _result_cache[key] = value
        if len(_result_cache) > _CACHE_SIZE:
            _result_cache.popitem(last=False)
    return value


def _mode_for_failure():
    return "fallback" if llm.is_configured() else "demo"


def _sentences(text):
    text = re.sub(r"\s+", " ", text or "").strip()
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'“])", text) if len(s.strip()) > 20]


def _words(text, limit):
    words = (text or "").split()
    out = " ".join(words[:limit])
    return out if len(words) <= limit else out.rstrip(",;:") + "…"


# --------------------------------------------------------------------------
# Summary
# --------------------------------------------------------------------------
SUMMARY_SYSTEM = (
    "You are a precise news editor. Summarise the article in 3 to 4 short sentences "
    "using only facts present in the provided text. No preamble, no opinions, no invented details."
)


def summarize(article):
    def run():
        context, full = build_context(article)
        try:
            text = llm.generate_text(SUMMARY_SYSTEM, [("user", context)])
            return {"summary": text, "mode": "ai", "full_text": full}
        except llm.LLMError as exc:
            log.info("summary fallback: %s", exc)
            base = " ".join(_sentences(f"{article.get('description') or ''} {article.get('content') or ''}")[:3])
            return {
                "summary": base or article.get("title", ""),
                "mode": _mode_for_failure(),
                "full_text": full,
            }

    return _cached(("summary", article.get("url")), run)


# --------------------------------------------------------------------------
# 360° View
# --------------------------------------------------------------------------
ANALYZE_SYSTEM = """You are a media-literacy analyst. Assess HOW a news article frames its story, not whether you agree with it.

Classify tone as exactly one of:
- Objective: neutral verbs, attributed claims, multiple sources, little loaded language.
- Opinionated: argues a position, evaluative adjectives, prescriptive language ("should", "must").
- Sensationalist: exaggeration, alarm or outrage words, clickbait framing, emotional hooks.
- Mixed: clear elements of more than one of the above.

Then give balance:
- other_side: 2-3 bullets on what credible people who see this story differently would argue, or which stakeholders' views are absent. Describe positions fairly; do not invent specific quotes, names or statistics.
- missing_context: 1-3 bullets on background a reader would need to judge the story (history, scale, base rates, what is still unknown).

Be even-handed across political perspectives. If the text is too short to judge, say so in `framing` and lower confidence."""

ANALYZE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "tone": {"type": "STRING", "enum": TONES},
        "confidence": {"type": "INTEGER", "description": "0-100"},
        "framing": {"type": "STRING", "description": "One or two sentences on how the story is framed."},
        "signals": {"type": "ARRAY", "items": {"type": "STRING"}, "description": "Up to 4 short phrases from the text that drove the tone call."},
        "other_side": {"type": "ARRAY", "items": {"type": "STRING"}},
        "missing_context": {"type": "ARRAY", "items": {"type": "STRING"}},
    },
    "required": ["tone", "confidence", "framing", "signals", "other_side", "missing_context"],
}

SENSATIONAL = {
    "shocking", "shock", "slams", "slammed", "destroys", "chaos", "bombshell", "explosive", "outrage",
    "horrifying", "insane", "unbelievable", "meltdown", "disaster", "catastrophic", "terrifying", "stunning",
    "brutal", "epic", "jaw-dropping", "furious", "panic", "crisis", "war on", "you won't believe",
}
OPINION = {
    "should", "must", "need to", "clearly", "obviously", "disgrace", "shameful", "unfortunately",
    "fortunately", "we believe", "i think", "in my view", "it's time", "ought", "failed", "brilliant",
    "best", "worst", "ridiculous", "absurd",
}
ATTRIBUTION = {"said", "according to", "reported", "told", "stated", "announced", "data", "study", "percent"}


def _count(text, lexicon):
    hits = []
    for term in lexicon:
        if re.search(rf"\b{re.escape(term)}\b", text):
            hits.append(term)
    return hits


def heuristic_analysis(article):
    raw = f"{article.get('title') or ''}. {article.get('description') or ''} {article.get('content') or ''}"
    text = raw.lower()
    sens = _count(text, SENSATIONAL)
    opin = _count(text, OPINION)
    attr = _count(text, ATTRIBUTION)
    sens_score = len(sens) * 2 + raw.count("!") + len(re.findall(r"\b[A-Z]{4,}\b", article.get("title") or ""))
    opin_score = len(opin) * 1.5
    if sens_score >= 3 and opin_score >= 3:
        tone = "Mixed"
    elif sens_score >= 3:
        tone = "Sensationalist"
    elif opin_score >= 3:
        tone = "Opinionated"
    else:
        tone = "Objective"
    title = article.get("title") or "this story"
    return {
        "tone": tone,
        "confidence": 35,
        "framing": (
            "Quick lexical scan of the headline and standfirst only (AI analysis is offline). "
            f"Found {len(sens)} alarm word(s), {len(opin)} opinion marker(s) and {len(attr)} attribution cue(s)."
        ),
        "signals": (sens + opin)[:4],
        "other_side": [
            f"Who benefits from the outcome described in “{_words(title, 12)}”, and who bears the cost?",
            "Would people directly affected, or those holding the opposite policy view, describe the same facts differently?",
        ],
        "missing_context": [
            "How big is this compared with previous years or similar events?",
            "Which claims are attributed to named, checkable sources?",
        ],
    }


def _clean_analysis(data):
    tone = data.get("tone") if data.get("tone") in TONES else "Mixed"
    try:
        conf = max(0, min(100, int(data.get("confidence", 50))))
    except (TypeError, ValueError):
        conf = 50

    def lst(key, n):
        items = data.get(key) or []
        return [str(i).strip() for i in items if str(i).strip()][:n]

    return {
        "tone": tone,
        "confidence": conf,
        "framing": str(data.get("framing") or "").strip(),
        "signals": lst("signals", 4),
        "other_side": lst("other_side", 3),
        "missing_context": lst("missing_context", 3),
    }


def analyze(article):
    def run():
        context, full = build_context(article)
        try:
            data = llm.generate_json(ANALYZE_SYSTEM, context, ANALYZE_SCHEMA)
            return {**_clean_analysis(data), "mode": "ai", "full_text": full}
        except llm.LLMError as exc:
            log.info("analyze fallback: %s", exc)
            return {**heuristic_analysis(article), "mode": _mode_for_failure(), "full_text": full}

    return _cached(("analyze", article.get("url")), run)


# --------------------------------------------------------------------------
# Commute Mode briefings
# --------------------------------------------------------------------------
BRIEFING_SYSTEM = """You write scripts for a spoken news briefing that will be read aloud by a text-to-speech voice.
For each story write ONE script of 60-80 words (about 30 seconds spoken):
- Start with the source name, e.g. "From Reuters:".
- Plain spoken English, short sentences, no lists, no URLs, no emoji, no markdown.
- Say what happened, why it matters, and what to watch next, only from the supplied text.
Return the scripts in the same order and with the same ids as the input."""

BRIEFING_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "items": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {"id": {"type": "INTEGER"}, "script": {"type": "STRING"}},
                "required": ["id", "script"],
            },
        }
    },
    "required": ["items"],
}


def heuristic_script(article):
    source = (article.get("source") or {}).get("name") or "Today's feed"
    body = " ".join(
        _sentences(f"{article.get('description') or ''} {(article.get('content') or '').split('[+')[0]}")[:3]
    )
    script = f"From {source}: {article.get('title') or ''}. {body}"
    return _words(script, 80)


def briefing(articles):
    """Return a list of {url, script} in the same order as the input."""
    out = [None] * len(articles)
    pending = []
    for i, art in enumerate(articles):
        hit = _result_cache.get(("brief", art.get("url")))
        if hit:
            out[i] = hit
        else:
            pending.append(i)

    mode = "ai"
    if pending:
        blocks = []
        for i in pending:
            art = articles[i]
            blocks.append(
                f"[id {i}] Source: {(art.get('source') or {}).get('name', '')}\n"
                f"Headline: {art.get('title', '')}\n"
                f"Details: {art.get('description') or ''} {(art.get('content') or '').split('[+')[0]}"
            )
        scripts = {}
        try:
            data = llm.generate_json(BRIEFING_SYSTEM, "\n\n".join(blocks), BRIEFING_SCHEMA)
            for item in data.get("items", []):
                try:
                    scripts[int(item["id"])] = str(item["script"]).strip()
                except (KeyError, TypeError, ValueError):
                    continue
        except llm.LLMError as exc:
            log.info("briefing fallback: %s", exc)
            mode = _mode_for_failure()

        for i in pending:
            art = articles[i]
            script = scripts.get(i)
            item_mode = "ai" if script else _mode_for_failure()
            entry = {"url": art.get("url"), "script": script or heuristic_script(art), "mode": item_mode}
            if item_mode == "ai":
                _result_cache[("brief", art.get("url"))] = entry
            elif mode == "ai":
                mode = item_mode
            out[i] = entry
    return {"items": out, "mode": mode}


# --------------------------------------------------------------------------
# Ask the Article
# --------------------------------------------------------------------------
ASK_SYSTEM = """You answer a reader's follow-up questions about ONE news article, provided below.

Rules:
- Ground every factual statement in the article text. If the article doesn't cover something, say "The article doesn't say" and then, if helpful, offer clearly labelled general background ("General context: ...").
- Never invent quotes, numbers, names or events.
- Adapt to the request: "explain like I'm 12" means simple words and an everyday analogy; impact questions mean concrete, cautious reasoning.
- Keep answers under 150 words unless the reader asks for more. Plain text, short paragraphs; simple "-" bullets are fine.

ARTICLE
=======
{context}"""


def heuristic_answer(article, question):
    text = f"{article.get('description') or ''} {(article.get('content') or '').split('[+')[0]}"
    sents = _sentences(text)
    q_words = {w for w in re.findall(r"[a-z]{4,}", question.lower())}
    ranked = sorted(sents, key=lambda s: -len(q_words & set(re.findall(r"[a-z]{4,}", s.lower()))))
    best = ranked[:2] or [article.get("title", "")]
    return (
        "AI chat is offline, so here are the most relevant lines from the article:\n- "
        + "\n- ".join(best)
    )


def ask(article, question, history):
    context, full = build_context(article)
    turns = []
    for msg in history[-6:]:
        role = "model" if msg.get("role") == "assistant" else "user"
        content = str(msg.get("content") or "")[:1500]
        if content:
            turns.append((role, content))
    # Gemini requires the conversation to start with a user turn.
    while turns and turns[0][0] != "user":
        turns.pop(0)
    turns.append(("user", question))
    try:
        answer = llm.generate_text(ASK_SYSTEM.format(context=context), turns)
        return {"answer": answer, "mode": "ai", "full_text": full}
    except llm.LLMError as exc:
        log.info("ask fallback: %s", exc)
        return {"answer": heuristic_answer(article, question), "mode": _mode_for_failure(), "full_text": full}
