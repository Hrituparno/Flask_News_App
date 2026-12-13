"""The 1200 x 630 link-preview image for a story page (WhatsApp, X, LinkedIn).

Drawn with Pillow in about 50 ms: the headline, who covered it, and what
NewsFlash found (figures that don't match, a one-sided story, who was first).
The gradient background is drawn once per process, small and scaled up, rather
than pixel by pixel. Images are cached here and at Vercel's CDN.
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
INK = (30, 27, 75)            # deep indigo
INDIGO, VIOLET = (79, 70, 229), (124, 58, 237)
WHITE, SOFT = (255, 255, 255), (224, 231, 255)
BADGE = {"conflict": ((254, 243, 199), (146, 64, 14)), "lens": ((204, 251, 241), (17, 94, 89)),
         "first": ((237, 233, 254), (76, 29, 149)), "plain": ((255, 255, 255), INK)}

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
        small = Image.new("RGB", (120, 63))
        px = small.load()
        for y in range(63):
            for x in range(120):
                t = x / 120 * 0.55 + y / 63 * 0.45
                px[x, y] = tuple(round(a + (b - a) * t) for a, b in zip(INK, INDIGO))
        img = small.resize((W, H), Image.BILINEAR).convert("RGBA")
        glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        g = ImageDraw.Draw(glow)
        g.ellipse((820, -220, 1420, 360), fill=(*VIOLET, 70))
        g.ellipse((-200, 480, 300, 900), fill=(255, 255, 255, 14))
        _background = Image.alpha_composite(img, glow).convert("RGB")
    return _background.copy()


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
    shown = " · ".join(names[:3])
    return f"{n} outlets: {shown}" + (f" +{n - 3}" if n > 3 else "")


def render(story):
    key = (story.get("sid"), story.get("sources_count"), story.get("title"))
    if key in _cache:
        _cache.move_to_end(key)
        return _cache[key]
    img = background()
    d = ImageDraw.Draw(img)

    # Brand row
    d.rounded_rectangle((PAD, 56, PAD + 52, 108), radius=14, fill=WHITE)
    nb = font(BOLD, 34)
    box = d.textbbox((0, 0), "N", font=nb)
    d.text((PAD + 26 - (box[2] - box[0]) / 2 - box[0], 82 - (box[3] - box[1]) / 2 - box[1]), "N", font=nb, fill=INDIGO)
    d.text((PAD + 68, 62), "NewsFlash X", font=font(BOLD, 34), fill=WHITE)
    when = _date(story.get("publishedAt"))
    if when:
        f = font(REGULAR, 26)
        d.text((W - PAD - d.textlength(when, font=f), 70), when, font=f, fill=SOFT)

    # Headline
    hfont, lines = fit_headline(d, story["title"], W - 2 * PAD)
    line_h = int(hfont.size * 1.18)
    y = 150
    for line in lines:
        d.text((PAD, y), line, font=hfont, fill=WHITE)
        y += line_h

    # Badges, then who covered it
    bfont = font(BOLD, 24)
    x, by = PAD, H - 150
    for kind, text in badges(story):
        bg, fg = BADGE[kind]
        tw = d.textlength(text, font=bfont)
        if x + tw + 36 > W - PAD:
            break
        d.rounded_rectangle((x, by, x + tw + 36, by + 46), radius=23, fill=bg)
        d.text((x + 18, by + 9), text, font=bfont, fill=fg)
        x += tw + 50
    d.text((PAD, H - 82), outlets_line(story), font=font(REGULAR, 28), fill=SOFT)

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
