"""Free-tier LLM access: Groq first, Gemini as backup.

Both providers are optional and both have free tiers that need no credit card:
- GROQ_API_KEY   -> llama-3.3-70b-versatile (fast, generous daily quota)
- GEMINI_API_KEY -> Google's current Flash model via the `gemini-flash-latest` alias

If the first provider is rate-limited or errors quickly, the second is tried,
but only when enough of the request's time budget remains. Plain `requests`
keeps the Vercel bundle small.
"""
import json
import logging
import os
import re

import requests

from .http import Deadline, session

log = logging.getLogger(__name__)

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"
MAX_CALL_SECONDS = 6.0
MIN_SECONDS_FOR_FALLBACK = 2.5


class LLMError(Exception):
    """The model couldn't be reached or returned something unusable."""


def _groq_key():
    return os.environ.get("GROQ_API_KEY")


def _gemini_key():
    return os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")


def providers():
    out = []
    if _groq_key():
        out.append("groq")
    if _gemini_key():
        out.append("gemini")
    return out


def is_configured():
    return bool(providers())


def model_name():
    names = {
        "groq": os.environ.get("GROQ_MODEL", "llama-3.3-70b-versatile"),
        "gemini": os.environ.get("GEMINI_MODEL", "gemini-flash-latest"),
    }
    return " → ".join(names[p] for p in providers()) or "none"


# ----------------------------------------------------------------- utilities
def _parse_json(text):
    text = (text or "").strip()
    fenced = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.S)
    if fenced:
        text = fenced.group(1)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except json.JSONDecodeError:
                pass
    raise LLMError("model did not return valid JSON")


def _post(url, timeout, **kwargs):
    try:
        return session.post(url, timeout=(2.0, timeout), **kwargs)
    except requests.Timeout as exc:
        raise LLMError("timed out") from exc
    except requests.RequestException as exc:
        raise LLMError(f"network error: {exc}") from exc


# ---------------------------------------------------------------------- Groq
def _groq(system, turns, want_json, timeout):
    messages = [{"role": "system", "content": system}]
    messages += [{"role": "assistant" if r == "model" else "user", "content": t} for r, t in turns]
    body = {
        "model": os.environ.get("GROQ_MODEL", "llama-3.3-70b-versatile"),
        "messages": messages,
        "temperature": 0.3,
        "max_tokens": 900,
    }
    if want_json:
        body["response_format"] = {"type": "json_object"}
    resp = _post(GROQ_URL, timeout, json=body, headers={"Authorization": f"Bearer {_groq_key()}"})
    if resp.status_code != 200:
        raise LLMError(f"groq HTTP {resp.status_code}: {resp.text[:200]}")
    try:
        return resp.json()["choices"][0]["message"]["content"]
    except (KeyError, IndexError, ValueError) as exc:
        raise LLMError("groq returned an unexpected payload") from exc


# -------------------------------------------------------------------- Gemini
def _gemini(system, turns, want_json, timeout, schema=None):
    model = os.environ.get("GEMINI_MODEL", "gemini-flash-latest")
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": r, "parts": [{"text": t}]} for r, t in turns],
    }
    if want_json:
        body["generationConfig"] = {"responseMimeType": "application/json"}
        if schema:
            body["generationConfig"]["responseSchema"] = schema
    url = f"{GEMINI_BASE}/models/{model}:generateContent"
    headers = {"x-goog-api-key": _gemini_key()}
    resp = _post(url, timeout, json=body, headers=headers)
    if resp.status_code == 400 and schema:  # schema dialect rejected: retry plain JSON mode
        body["generationConfig"].pop("responseSchema", None)
        resp = _post(url, timeout, json=body, headers=headers)
    if resp.status_code != 200:
        raise LLMError(f"gemini HTTP {resp.status_code}: {resp.text[:200]}")
    try:
        parts = resp.json()["candidates"][0]["content"]["parts"]
    except (KeyError, IndexError, ValueError) as exc:
        raise LLMError("gemini returned no candidates") from exc
    text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
    if not text.strip():
        raise LLMError("gemini returned no text")
    return text


# ------------------------------------------------------------------ public API
def _call(system, turns, want_json, deadline, schema=None, parse=lambda t: t):
    deadline = deadline or Deadline()
    errors = []
    for i, name in enumerate(providers()):
        if i > 0 and deadline.left() < MIN_SECONDS_FOR_FALLBACK:
            break
        timeout = deadline.timeout(MAX_CALL_SECONDS)
        try:
            if name == "groq":
                raw = _groq(system, turns, want_json, timeout)
            else:
                raw = _gemini(system, turns, want_json, timeout, schema)
            return parse(raw), name  # a bad payload also falls through to the next provider
        except LLMError as exc:
            log.warning("%s failed: %s", name, exc)
            errors.append(f"{name}: {exc}")
    raise LLMError("; ".join(errors) or "no AI provider configured")


def generate_text(system, turns, deadline=None):
    """turns: [(role, text)] with role 'user' or 'model'. Returns (text, provider)."""
    text, name = _call(system, turns, False, deadline)
    return text.strip(), name


def generate_json(system, prompt, schema=None, deadline=None):
    """Returns (dict, provider)."""
    return _call(system, [("user", prompt)], True, deadline, schema, parse=_parse_json)
