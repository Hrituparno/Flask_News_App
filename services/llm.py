"""Free-tier LLM access: Groq first, Gemini as backup.

Both providers are optional and both have free tiers that need no credit card:
- GROQ_API_KEY   -> openai/gpt-oss-120b (Groq retired llama-3.3-70b-versatile
                    on 16 Aug 2026). If Groq retires the configured model, the
                    next one in GROQ_MODELS is tried automatically.
- GEMINI_API_KEY -> Google's current Flash model via the `gemini-flash-latest`
                    alias, which Google moves to each new Flash release.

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

DEFAULT_GROQ_MODELS = ["openai/gpt-oss-120b", "openai/gpt-oss-20b"]
DEFAULT_GEMINI_MODEL = "gemini-flash-latest"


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


def groq_models():
    """GROQ_MODEL wins; otherwise the default chain. Comma-separated lists allowed."""
    raw = os.environ.get("GROQ_MODEL") or os.environ.get("GROQ_MODELS") or ""
    models = [m.strip() for m in raw.split(",") if m.strip()]
    return models or list(DEFAULT_GROQ_MODELS)


def gemini_model():
    return os.environ.get("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL


def model_name():
    names = {"groq": groq_models()[0], "gemini": gemini_model()}
    return " → ".join(names[p] for p in providers()) or "none"


# ----------------------------------------------------------------- utilities
_FENCE = re.compile(r"```[ \t]*(?:json|JSON)?[ \t]*\n?(.*?)```", re.S)
_CONTROL = re.compile(r"<\|[a-z_]+\|>")  # stray chat-template tokens, e.g. <|return|>


def _parse_json(text):
    """Pull the first JSON object out of a model reply.

    Handles bare JSON, ```json fences (anywhere in the reply, with or without a
    language tag or closing newline), prose before/after the object, a BOM,
    stray template tokens, and an object wrapped in a one-item list."""
    text = _CONTROL.sub("", (text or "").lstrip("\ufeff")).strip()
    candidates = [m.group(1).strip() for m in _FENCE.finditer(text)] + [text]
    decoder = json.JSONDecoder()
    for chunk in candidates:
        try:
            value = json.loads(chunk)
            if isinstance(value, list) and value and isinstance(value[0], dict):
                value = value[0]
            if isinstance(value, dict):
                return value
        except json.JSONDecodeError:
            pass
        # Scan for the first position where a complete object decodes.
        for i, ch in enumerate(chunk):
            if ch == "{":
                try:
                    value, _ = decoder.raw_decode(chunk, i)
                    if isinstance(value, dict):
                        return value
                except json.JSONDecodeError:
                    continue
    raise LLMError("model did not return valid JSON")


def _post(url, timeout, **kwargs):
    try:
        return session.post(url, timeout=(2.0, timeout), **kwargs)
    except requests.Timeout as exc:
        raise LLMError("timed out") from exc
    except requests.RequestException as exc:
        raise LLMError(f"network error: {exc}") from exc


# ---------------------------------------------------------------------- Groq
_RETIRED = re.compile(r"model_not_found|model_decommissioned|decommissioned|does not exist|not supported", re.I)


def _groq_once(model, messages, want_json, timeout):
    body = {
        "model": model,
        "messages": messages,
        "temperature": 0.3,
        # Reasoning tokens count against this budget, so leave room for them.
        "max_completion_tokens": 1400,
    }
    if model.startswith("openai/gpt-oss"):
        body["reasoning_effort"] = "low"     # faster and far fewer tokens (free plan: 8K TPM)
        body["include_reasoning"] = False    # we only want the final answer
    if want_json:
        body["response_format"] = {"type": "json_object"}
    return _post(GROQ_URL, timeout, json=body, headers={"Authorization": f"Bearer {_groq_key()}"})


def _groq(system, turns, want_json, timeout, deadline=None):
    messages = [{"role": "system", "content": system}]
    messages += [{"role": "assistant" if r == "model" else "user", "content": t} for r, t in turns]
    last_error = "no Groq model configured"
    for model in groq_models():
        if deadline is not None and deadline.left() < 1.0:
            break
        t = deadline.timeout(timeout) if deadline is not None else timeout
        resp = _groq_once(model, messages, want_json, t)
        if resp.status_code == 200:
            try:
                msg = resp.json()["choices"][0]["message"]
            except (KeyError, IndexError, ValueError) as exc:
                raise LLMError("groq returned an unexpected payload") from exc
            content = (msg.get("content") or "").strip()
            if not content:
                raise LLMError("groq returned an empty message")
            return content, model
        body = resp.text[:400]
        if resp.status_code == 400 and want_json and "json_validate_failed" in body:
            # Groq's JSON check rejected the output; the text is in failed_generation.
            try:
                failed = resp.json()["error"].get("failed_generation") or ""
                _parse_json(failed)
                return failed, model
            except (LLMError, KeyError, ValueError):
                pass
        if resp.status_code in (400, 404) and _RETIRED.search(body):
            log.warning("Groq model %s unavailable, trying next: %s", model, body[:160])
            last_error = f"{model} retired"
            continue
        raise LLMError(f"groq HTTP {resp.status_code}: {body[:200]}")
    raise LLMError(last_error)


# -------------------------------------------------------------------- Gemini
def _gemini(system, turns, want_json, timeout, schema=None):
    model = gemini_model()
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
    return text, model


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
                raw, model = _groq(system, turns, want_json, timeout, deadline)
            else:
                raw, model = _gemini(system, turns, want_json, timeout, schema)
            # A reply that can't be parsed also falls through to the next provider.
            return parse(raw), name, model
        except LLMError as exc:
            log.warning("%s failed: %s", name, exc)
            errors.append(f"{name}: {exc}")
    raise LLMError("; ".join(errors) or "no AI provider configured")


def generate_text(system, turns, deadline=None):
    """turns: [(role, text)] with role 'user' or 'model'. Returns (text, provider, model)."""
    text, name, model = _call(system, turns, False, deadline, parse=lambda t: _CONTROL.sub("", t).strip())
    return text, name, model


def generate_json(system, prompt, schema=None, deadline=None):
    """Returns (dict, provider, model)."""
    return _call(system, [("user", prompt)], True, deadline, schema, parse=_parse_json)
