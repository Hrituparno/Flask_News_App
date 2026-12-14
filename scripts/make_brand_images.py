#!/usr/bin/env python3
"""Draw the app icons and the link-preview image (run once; outputs are committed).

    python scripts/make_brand_images.py

The mark is the coverage bar in miniature: two saffron bars (Indian outlets),
the notch, a sea-blue bar (international), on the site's ink colour.
"""
import os
import sys

from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, ROOT)
from services import story_image as si  # noqa: E402  (same colours and fonts as story previews)

OUT = os.path.join(ROOT, "static", "img")


def mark(d, cx, cy, height):
    """The bar mark centred on (cx, cy), `height` pixels tall."""
    s = height / 32
    si.logo(d, cx - 16 * s, cy - 20 * s, scale=s)


def icon(size, maskable=False):
    """Maskable icons keep the mark inside the safe 80% circle."""
    scale = 4  # draw big, shrink: smooth edges without a vector library
    big = size * scale
    img = Image.new("RGB", (big, big), si.INK)
    mark(ImageDraw.Draw(img), big / 2, big / 2, big * (0.42 if maskable else 0.56))
    img = img.resize((size, size), Image.LANCZOS)
    if maskable:
        return img
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size - 1, size - 1), radius=int(size * 0.22), fill=255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(img, (0, 0), mask)
    return out


def preview():
    img = Image.new("RGB", (1200, 630), si.INK)
    d = ImageDraw.Draw(img)
    si.logo(d, 80, 74, scale=2.6)
    d.text((180, 80), "NewsFlash X", font=si.font(si.BOLD, 84), fill=si.WHITE)
    d.text((80, 250), "See who covered each story:", font=si.font(si.BOLD, 52), fill=si.WHITE)
    d.text((80, 318), "Indian outlets, international, or both.", font=si.font(si.BOLD, 52), fill=si.WHITE)
    x = si.coverage_bar(d, 80, 446, {"lens": {"india": ["a", "b", "c"], "world": ["d", "e"]}})
    d.text((x + 14, 436), "3 Indian, 2 international", font=si.font(si.REGULAR, 30), fill=si.SOFT)
    d.text((80, 520), "Free, no account. Figures checked across outlets.", font=si.font(si.REGULAR, 30), fill=si.SOFT)
    return img


def main():
    os.makedirs(OUT, exist_ok=True)
    icon(192).save(os.path.join(OUT, "icon-192.png"))
    icon(512).save(os.path.join(OUT, "icon-512.png"))
    icon(512, maskable=True).save(os.path.join(OUT, "icon-maskable-512.png"))
    icon(180, maskable=True).save(os.path.join(OUT, "apple-touch-icon.png"))
    icon(48).save(os.path.join(OUT, "favicon-48.png"))
    preview().save(os.path.join(OUT, "og-image.png"), optimize=True)
    for f in sorted(os.listdir(OUT)):
        print(f, os.path.getsize(os.path.join(OUT, f)) // 1024, "KB")


if __name__ == "__main__":
    main()
