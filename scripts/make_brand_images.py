#!/usr/bin/env python3
"""Draw the app icons and the link-preview image (run once; outputs are committed).

    python scripts/make_brand_images.py [path/to/Inter-Bold.otf]

Indigo -> violet, matching the app's --primary / --secondary colours.
"""
import os
import sys

from PIL import Image, ImageDraw, ImageFont

OUT = os.path.join(os.path.dirname(__file__), "..", "static", "img")
INDIGO, VIOLET, WHITE = (99, 102, 241), (168, 85, 247), (255, 255, 255)
BOLD = sys.argv[1] if len(sys.argv) > 1 else "/usr/share/fonts/opentype/inter/Inter-Bold.otf"
REGULAR = BOLD.replace("Bold", "Medium")


def gradient(w, h):
    img = Image.new("RGB", (w, h))
    px = img.load()
    for y in range(h):
        for x in range(w):
            t = (x / w * 0.6 + y / h * 0.4)
            px[x, y] = tuple(round(a + (b - a) * t) for a, b in zip(INDIGO, VIOLET))
    return img


def icon(size, maskable=False):
    """A white 'N' on the gradient; maskable icons keep the mark in the safe 80% circle."""
    img = gradient(size, size)
    d = ImageDraw.Draw(img)
    font = ImageFont.truetype(BOLD, int(size * (0.46 if maskable else 0.58)))
    box = d.textbbox((0, 0), "N", font=font)
    w, h = box[2] - box[0], box[3] - box[1]
    d.text(((size - w) / 2 - box[0], (size - h) / 2 - box[1]), "N", font=font, fill=WHITE)
    if not maskable:  # rounded corners for the plain icon
        mask = Image.new("L", (size, size), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, size - 1, size - 1), radius=int(size * 0.22), fill=255)
        out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        out.paste(img, (0, 0), mask)
        return out
    return img


def preview():
    w, h = 1200, 630
    img = gradient(w, h).convert("RGBA")
    glow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse((820, -180, 1380, 380), fill=(255, 255, 255, 26))
    ImageDraw.Draw(glow).ellipse((-140, 470, 260, 870), fill=(255, 255, 255, 18))
    img = Image.alpha_composite(img, glow).convert("RGB")
    d = ImageDraw.Draw(img)
    big = ImageFont.truetype(BOLD, 92)
    mid = ImageFont.truetype(REGULAR, 40)
    small = ImageFont.truetype(REGULAR, 30)
    d.rounded_rectangle((80, 80, 176, 176), radius=24, fill=WHITE)
    nb = ImageFont.truetype(BOLD, 64)
    box = d.textbbox((0, 0), "N", font=nb)
    d.text((128 - (box[2] - box[0]) / 2 - box[0], 128 - (box[3] - box[1]) / 2 - box[1]), "N", font=nb, fill=INDIGO)
    d.text((80, 230), "NewsFlash X", font=big, fill=WHITE)
    d.text((80, 350), "Free world & India news, checked.", font=mid, fill=WHITE)
    lines = ["Compare coverage  ·  Numbers check  ·  Clickbait check",
             "Ask today's news with on-device AI  ·  No account, no ads"]
    for i, line in enumerate(lines):
        d.text((80, 450 + i * 46), line, font=small, fill=(237, 233, 254))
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
