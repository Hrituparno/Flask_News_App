"""The 1200 x 630 link-preview image for a story page (WhatsApp, X, LinkedIn).

Drawn with Pillow in about 50 ms: the headline, who covered it, and what
NewsFlash found (figures that don't match, a one-sided story, who was first).
It uses the site's look: ink background, the coverage bar (saffron for Indian
outlets, sea blue for international) and plain coloured notes instead of pills.
Images are cached here and at Vercel's CDN.
"""
import io
import os
from collections import OrderedDict
from datetime import datetime

from PIL import Image, ImageDraw, ImageFont

W, H = 1200, 630
PAD = 72
FONT_DIR = os.path.join(os.path.dirname(__file__), "..", "assets", "fonts")
BOLD = os.path.join(FONT_DIR, "Inter-Bold.otf")
REGULAR = os.path.join(FONT_DIR, "Inter-Regular.otf")
INK = (18, 32, 58)             # the site's ink, #12203a
SAFFRON, SEA = (235, 154, 69), (108, 176, 230)   # dark-theme tones: bright on ink
ROSE, GREY = (242, 120, 142), (154, 166, 184)
WHITE, SOFT = (255, 255, 255), (195, 205, 220)
BADGE = {"conflict": ROSE, "lens": WHITE, "first": SOFT, "plain": WHITE}   # the dot and text colour of each note

_fonts = {}
_background = None
_cache = OrderedDict()
CACHE_SIZE = 64


def font(path, size):
    key = (path, size)
    if key not in _fonts:
        _fonts[key] = ImageFont.truetype(path, size)
    return _fonts[key]


def background():
    global _background
    if _background is None:
        _background = Image.new("RGB", (W, H), INK)
    return _background.copy()


def logo(d, x, y, scale=1.0):
    """The bar mark: two saffron bars, the notch, a sea-blue bar (as in the site header; the notch is lighter on ink)."""
    bars = ((0, 10, 7, 30, SAFFRON), (10, 4, 17, 36, SAFFRON), (20, 12, 22, 28, GREY), (25, 8, 32, 32, SEA))
    for x0, y0, x1, y1, c in bars:
        d.rounded_rectangle((x + x0 * scale, y + y0 * scale, x + x1 * scale, y + y1 * scale), radius=2 * scale, fill=c)


def coverage_bar(d, x, y, story):
    """Indian outlets left of the notch, international right; returns where it ends."""
    lens = story.get("lens") or {}
    india, world = len(lens.get("india") or []), len(lens.get("world") or [])
    if not india and not world:
        india, world = 0, 0
        other = max(1, story.get("sources_count") or 1)
    else:
        other = 0
    seg_w, seg_h, gap = 30, 16, 5
    for _ in range(min(india, 8)):
        d.rounded_rectangle((x, y, x + seg_w, y + seg_h), radius=3, fill=SAFFRON)
        x += seg_w + gap
    if india or world:
        d.rounded_rectangle((x + 2, y - 7, x + 7, y + seg_h + 7), radius=2, fill=SOFT)
        x += 14
    for _ in range(min(world, 8)):
        d.rounded_rectangle((x, y, x + seg_w, y + seg_h), radius=3, fill=SEA)
        x += seg_w + gap
    for _ in range(min(other, 8)):
        d.rounded_rectangle((x, y, x + seg_w, y + seg_h), radius=3, fill=GREY)
        x += seg_w + gap
    return x


def wrap(draw, text, fnt, width, max_lines):
    """Greedy word wrap; the last line ends with an ellipsis if the text runs over."""
    words, lines, line = text.split(), [], ""
    for w in words:
        trial = f"{line} {w}".strip()
        if draw.textlength(trial, font=fnt) <= width:
            line = trial
            continue
        if line:
            lines.append(line)
        line = w
        if len(lines) == max_lines:
            break
    if len(lines) < max_lines and line:
        lines.append(line)
    used = sum(len(x.split()) for x in lines)
    if used < len(words):
        last = lines[-1]
        while last and draw.textlength(last + "…", font=fnt) > width:
            last = last.rsplit(" ", 1)[0] if " " in last else last[:-1]
        lines[-1] = last.rstrip(",;:–-") + "…"
    return lines


def fit_headline(draw, title, width, max_lines=4):
    """The largest size (64 down to 42 px) at which the headline fits in max_lines."""
    for size in (64, 58, 52, 47, 42):
        fnt = font(BOLD, size)
        lines = wrap(draw, title, fnt, width, max_lines)
        if not lines[-1].endswith("…"):
            return fnt, lines
    return fnt, lines


def badges(story):
    out = []
    numbers = ((story.get("compare") or {}).get("numbers") or {})
    if numbers.get("status") == "conflict":
        m = numbers["metrics"][0]
        figs = " vs ".join(dict.fromkeys(r["figure"] for r in m["reports"]))
        out.append(("conflict", f"{m['label']}: {figs}"))
    spot = (story.get("lens") or {}).get("blindspot")
    if spot:
        out.append(("lens", "Only Indian outlets" if spot == "india" else "Only international outlets"))
    elif (story.get("lens") or {}).get("kind") == "both":
        out.append(("lens", "India + world coverage"))
    first = story.get("first")
    if first:
        out.append(("first", f"First: {first['source']}"))
    return out[:3]


def outlets_line(story):
    names = list(dict.fromkeys([story["source"]["name"]] + [c["source"]["name"] for c in story.get("coverage", [])]))
    n = len(names)
    if n == 1:
        return f"Reported by {names[0]}"
    shown = ", ".join(names[:3])
    return f"{n} outlets: {shown}" + (f" +{n - 3}" if n > 3 else "")


def render(story):
    key = (story.get("sid"), story.get("sources_count"), story.get("title"))
    if key in _cache:
        _cache.move_to_end(key)
        return _cache[key]
    img = background()
    d = ImageDraw.Draw(img)

    # Brand row
    logo(d, PAD, 58, scale=1.45)
    d.text((PAD + 64, 60), "NewsFlash", font=font(BOLD, 36), fill=WHITE)
    when = _date(story.get("publishedAt"))
    if when:
        f = font(REGULAR, 26)
        d.text((W - PAD - d.textlength(when, font=f), 68), when, font=f, fill=SOFT)

    # Headline
    hfont, lines = fit_headline(d, story["title"], W - 2 * PAD)
    line_h = int(hfont.size * 1.16)
    y = 150
    for line in lines:
        d.text((PAD, y), line, font=hfont, fill=WHITE)
        y += line_h

    # What NewsFlash found: coloured notes, then the coverage bar and who covered it
    bfont = font(BOLD, 26)
    x, by = PAD, H - 152
    for kind, text in badges(story):
        colour = BADGE[kind]
        tw = d.textlength(text, font=bfont)
        if x + tw + 24 > W - PAD:
            break
        d.ellipse((x, by + 10, x + 14, by + 24), fill=colour)
        d.text((x + 24, by), text, font=bfont, fill=colour)
        x += tw + 64
    bx = coverage_bar(d, PAD, H - 78, story)
    d.text((bx + 14, H - 88), outlets_line(story), font=font(REGULAR, 28), fill=SOFT)

    buf = io.BytesIO()
    img.save(buf, "PNG")
    data = buf.getvalue()
    _cache[key] = data
    if len(_cache) > CACHE_SIZE:
        _cache.popitem(last=False)
    return data


def _date(iso):
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).strftime("%-d %b %Y")
    except (AttributeError, ValueError):
        return ""
