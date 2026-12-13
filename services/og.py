"""Lead image for stories whose feed has none (Al Jazeera, some DW items).

Reads just the <head> of the publisher's page (up to 160 KB, 3 s) and returns
its og:image / twitter:image. The /api/image route caches the answer on
Vercel's CDN for a day, so each story costs one fetch for everyone.
"""
import html
import logging
import re
from collections import OrderedDict
from urllib.parse import urljoin

from .extract import _is_public_url
from .http import Deadline, session
from .news import _is_pixel

log = logging.getLogger(__name__)

HEAD_BYTES = 160_000
FETCH_CAP = 3.0

_META = re.compile(r"<meta\b[^>]*>", re.I)
_ATTR = re.compile(r"""\b(property|name|content|itemprop)\s*=\s*(?:"([^"]*)"|'([^']*)')""", re.I)
_LINK_IMAGE = re.compile(r"""<link\b[^>]*rel\s*=\s*["']image_src["'][^>]*href\s*=\s*["']([^"']+)["']""", re.I)
_PREFERENCE = ("og:image:secure_url", "og:image", "og:image:url", "twitter:image", "twitter:image:src", "image")
# Site-wide fallbacks: a logo is worse than our tinted placeholder.
_GENERIC = re.compile(r"(logo|default[-_]?(share|og|image)|placeholder|favicon|/static/images/social)", re.I)

_cache = OrderedDict()
_CACHE_SIZE = 500


def find_og_image(head_html, base_url):
    found = {}
    for tag in _META.findall(head_html or ""):
        attrs = {m.group(1).lower(): html.unescape(m.group(2) or m.group(3) or "") for m in _ATTR.finditer(tag)}
        key = (attrs.get("property") or attrs.get("name") or attrs.get("itemprop") or "").lower()
        if key in _PREFERENCE and attrs.get("content") and key not in found:
            found[key] = attrs["content"].strip()
    m = _LINK_IMAGE.search(head_html or "")
    if m:
        found.setdefault("image", html.unescape(m.group(1)))
    for key in _PREFERENCE:
        url = found.get(key)
        if not url:
            continue
        url = urljoin(base_url, url)
        if url.startswith("http://"):
            url = "https://" + url[7:]  # avoid mixed-content warnings on our https site
        if not _is_pixel(url) and not _GENERIC.search(url):
            return url
    return None


def _read_head(url, deadline):
    for _ in range(4):  # follow up to 3 redirects, re-checking each hop
        if deadline.left() < 0.3 or not _is_public_url(url):
            return None, url
        t = deadline.timeout(FETCH_CAP)
        resp = session.get(url, timeout=(min(1.5, t), t), allow_redirects=False, stream=True,
                           headers={"Accept": "text/html"})
        if resp.status_code in (301, 302, 303, 307, 308):
            url = urljoin(url, resp.headers.get("Location", ""))
            resp.close()
            continue
        if resp.status_code != 200:
            resp.close()
            return None, url
        chunks, size = [], 0
        for chunk in resp.iter_content(16384):
            chunks.append(chunk)
            size += len(chunk)
            if size >= HEAD_BYTES or b"</head>" in chunk.lower() or deadline.left() < 0.2:
                break
        resp.close()
        return b"".join(chunks).decode(resp.encoding or "utf-8", errors="replace"), url
    return None, url


def lead_image(url):
    if url in _cache:
        _cache.move_to_end(url)
        return _cache[url]
    image, definitive = None, False
    try:
        head, final_url = _read_head(url, Deadline(FETCH_CAP))
        if head is not None:
            definitive = True
            image = find_og_image(head, final_url)
    except Exception as exc:  # network trouble: just no image
        log.info("og:image lookup failed for %s: %s", url, exc)
    if image or definitive:
        _cache[url] = image
        if len(_cache) > _CACHE_SIZE:
            _cache.popitem(last=False)
    return image
