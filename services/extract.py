"""Full-text article extraction.

NewsAPI's free tier truncates `content` to ~200 characters, which is too thin
to ground an analysis or a Q&A. This module fetches the original page and pulls
out the article body with trafilatura.

Because the URL comes from the client, every hop (including redirects) is
checked so the server can't be pointed at private or internal addresses.
"""
import ipaddress
import logging
import socket
from collections import OrderedDict
from urllib.parse import urljoin, urlparse

import requests

try:
    import trafilatura
except ImportError:  # pragma: no cover - optional at dev time
    trafilatura = None

log = logging.getLogger(__name__)

FETCH_TIMEOUT = 6
MAX_BYTES = 2_500_000
MAX_REDIRECTS = 3
MAX_CHARS = 12_000
USER_AGENT = "Mozilla/5.0 (compatible; NewsFlashX/2.0; +https://github.com/Hrituparno/Flask_News_App)"

_cache = OrderedDict()
_CACHE_SIZE = 128


def _is_public_url(url):
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    try:
        infos = socket.getaddrinfo(parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80))
    except socket.gaierror:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global:
            return False
    return True


def _download(url):
    for _ in range(MAX_REDIRECTS + 1):
        if not _is_public_url(url):
            log.info("Refusing to fetch non-public URL: %s", url)
            return None
        resp = requests.get(
            url,
            headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml"},
            timeout=FETCH_TIMEOUT,
            allow_redirects=False,
            stream=True,
        )
        if resp.is_redirect or resp.status_code in (301, 302, 303, 307, 308):
            url = urljoin(url, resp.headers.get("Location", ""))
            resp.close()
            continue
        if resp.status_code != 200 or "html" not in resp.headers.get("Content-Type", "html"):
            resp.close()
            return None
        chunks, size = [], 0
        for chunk in resp.iter_content(65536):
            chunks.append(chunk)
            size += len(chunk)
            if size > MAX_BYTES:
                break
        resp.close()
        return b"".join(chunks).decode(resp.encoding or "utf-8", errors="replace")
    return None


def fetch_full_text(url):
    """Return the article body as plain text, or None if it can't be extracted."""
    if not url or trafilatura is None:
        return None
    if url in _cache:
        _cache.move_to_end(url)
        return _cache[url]
    text = None
    try:
        html = _download(url)
        if html:
            text = trafilatura.extract(html, include_comments=False, include_tables=False, favor_precision=True)
            if text:
                text = text.strip()[:MAX_CHARS]
                if len(text) < 300:  # paywall stub, cookie wall, category page...
                    text = None
    except Exception as exc:  # network errors, parser errors: degrade quietly
        log.info("Extraction failed for %s: %s", url, exc)
        text = None
    _cache[url] = text
    if len(_cache) > _CACHE_SIZE:
        _cache.popitem(last=False)
    return text


def build_context(article):
    """Combine what we know about an article into one grounding text.

    Returns (context_text, has_full_text).
    """
    title = (article.get("title") or "").strip()
    source = ((article.get("source") or {}).get("name") or "").strip()
    description = (article.get("description") or "").strip()
    snippet = (article.get("content") or "").split("[+")[0].strip()

    full = None if article.get("demo") else fetch_full_text(article.get("url"))

    lines = [f"Headline: {title}"]
    if source:
        lines.append(f"Source: {source}")
    if description:
        lines.append(f"Standfirst: {description}")
    if full:
        lines.append(f"Article text:\n{full}")
    elif snippet and snippet not in description:
        lines.append(f"Snippet: {snippet}")
    return "\n".join(lines), bool(full)
