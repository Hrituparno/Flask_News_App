"""Thin Gemini REST client.

Uses plain `requests` instead of an SDK so the Vercel bundle stays small and
there is nothing extra to pin. The model is configurable via GEMINI_MODEL;
the default alias always points at Google's current Flash model.
"""
import json
import logging
import os
import re

import requests

log = logging.getLogger(__name__)

API_BASE = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_MODEL = "gemini-flash-latest"
TIMEOUT = float(os.environ.get("LLM_TIMEOUT", "25"))


class LLMError(Exception):
    """Raised when the model can't be reached or returns something unusable."""


def _api_key():
    return os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")


def is_configured():
    return bool(_api_key())


def model_name():
    return os.environ.get("GEMINI_MODEL", DEFAULT_MODEL)


def _post(body):
    key = _api_key()
    if not key:
        raise LLMError("GEMINI_API_KEY is not set")
    url = f"{API_BASE}/models/{model_name()}:generateContent"
    try:
        resp = requests.post(
            url,
            headers={"x-goog-api-key": key, "Content-Type": "application/json"},
            json=body,
            timeout=TIMEOUT,
        )
    except requests.RequestException as exc:
        raise LLMError(f"network error: {exc}") from exc
    return resp


def _extract_text(data):
    try:
        parts = data["candidates"][0]["content"]["parts"]
    except (KeyError, IndexError, TypeError):
        reason = (data.get("promptFeedback") or {}).get("blockReason") if isinstance(data, dict) else None
        raise LLMError(f"empty response{f' (blocked: {reason})' if reason else ''}")
    # Skip any "thought" parts that thinking models may return.
    text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
    if not text.strip():
        raise LLMError("model returned no text")
    return text


def _contents(turns):
    """turns: list of (role, text) with role in {'user', 'model'}."""
    return [{"role": r, "parts": [{"text": t}]} for r, t in turns]


def generate_text(system, turns):
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": _contents(turns),
    }
    resp = _post(body)
    if resp.status_code != 200:
        raise LLMError(f"HTTP {resp.status_code}: {resp.text[:300]}")
    return _extract_text(resp.json()).strip()


def _parse_json(text):
    text = text.strip()
    fenced = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.S)
    if fenced:
        text = fenced.group(1)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        # Last resort: grab the outermost object.
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except json.JSONDecodeError:
                pass
    raise LLMError("model did not return valid JSON")


def generate_json(system, prompt, schema=None):
    """Ask for a JSON object. If the API rejects the schema, retry without it."""
    config = {"responseMimeType": "application/json"}
    if schema:
        config["responseSchema"] = schema
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": _contents([("user", prompt)]),
        "generationConfig": config,
    }
    resp = _post(body)
    if resp.status_code == 400 and schema:
        log.warning("Schema rejected, retrying without it: %s", resp.text[:200])
        config.pop("responseSchema", None)
        resp = _post(body)
    if resp.status_code != 200:
        raise LLMError(f"HTTP {resp.status_code}: {resp.text[:300]}")
    return _parse_json(_extract_text(resp.json()))
