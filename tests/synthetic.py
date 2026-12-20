# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 philymaniz
"""Synthetic scanned sides for the blank test and the trim line: US letter at 600 dpi (5100 x 6600),
off-white paper with JPEG noise, written as a JPEG like the scanner's. Needs Pillow.

Sizes are in mm and grey levels are absolute (paper is PAPER), so a case reads like the page it
stands for: `word("PAID", x=90, y=120, height_mm=8)` is a stamp 8 mm high in the middle of the page."""
import io
import math
import random

from PIL import Image, ImageDraw, ImageFilter, ImageFont

DPI = 600
WIDTH, HEIGHT = 5100, 6600          # 8.5 x 11 in
PAPER = 242                         # a slightly grey white, as scanners see office paper


def mm(value):
    return int(round(value * DPI / 25.4))


def blank_page(paper=PAPER, noise=4, seed=1, mode="L"):
    """Paper with a little noise (sensor noise and paper texture)."""
    im = Image.new("L", (WIDTH, HEIGHT), paper)
    if noise:
        rng = random.Random(seed)
        # small noise tile repeated: realistic enough, and fast to make at full size
        tile = Image.new("L", (256, 256))
        tile.putdata([max(0, min(255, int(rng.gauss(paper, noise)))) for _ in range(256 * 256)])
        for x in range(0, WIDTH, 256):
            for y in range(0, HEIGHT, 256):
                im.paste(tile, (x, y))
    return im.convert(mode) if mode != "L" else im


def _font_text(text):
    """Text as a 1-bit image from Pillow's built-in bitmap font (11 px high), cropped."""
    font = ImageFont.load_default()
    small = Image.new("L", (8 * len(text) + 8, 20), 0)
    ImageDraw.Draw(small).text((2, 2), text, fill=255, font=font)
    return small.crop(small.getbbox())


def word(im, text, x, y, height_mm, ink=20):
    """`text` with its top left corner at (x, y) mm, letters about `height_mm` high."""
    glyphs = _font_text(text)
    scale = mm(height_mm) / glyphs.size[1]
    big = glyphs.resize((max(1, int(glyphs.size[0] * scale)), mm(height_mm)), Image.NEAREST)
    im.paste(ink, (mm(x), mm(y)), big)


def lines_of_text(im, top_mm, rows, size_mm=2.5, ink=25, left_mm=25, chars=60, gap_mm=6):
    """Rows of printed text (12 pt is about 2.5 mm for capitals)."""
    sample = "The quick brown fox jumps over the lazy dog 0123456789 "
    for row in range(rows):
        word(im, (sample * 3)[row % 7:row % 7 + chars], left_mm, top_mm + row * gap_mm, size_mm, ink)


def signature(im, x, y, width_mm=50, stroke_mm=0.3, ink=60, seed=3):
    """A pen scrawl: a wavy line with loops."""
    rng = random.Random(seed)
    points = []
    for i in range(240):
        t = i / 239
        points.append((mm(x + width_mm * t + 3 * math.sin(t * 40 + rng.random() * 0.3)),
                       mm(y + 6 * math.sin(t * 13) + 3 * math.cos(t * 31))))
    ImageDraw.Draw(im).line(points, fill=ink, width=max(1, mm(stroke_mm)), joint="curve")


def pencil(im, x, y, words=3, stroke_mm=0.25, ink=None, seed=5):
    """Faint handwriting: short loopy strokes, `ink` (default: 55 levels below the paper)."""
    ink = PAPER - 55 if ink is None else ink
    rng = random.Random(seed)
    for w in range(words):
        points = []
        x0 = x + w * 22
        for i in range(60):
            t = i / 59
            points.append((mm(x0 + 16 * t + 1.5 * math.sin(t * 25 + rng.random())),
                           mm(y + 2.5 * math.sin(t * 18) + rng.random() * 0.5)))
        ImageDraw.Draw(im).line(points, fill=ink, width=max(1, mm(stroke_mm)))


def edge_shadow(im, edges="ltr", width_mm=2.0, darkest=90):
    """The dark band a sheet-fed scanner leaves along the paper's edges."""
    draw = ImageDraw.Draw(im)
    steps = mm(width_mm)
    for i in range(steps):
        level = int(darkest + (PAPER - darkest) * i / steps)
        if "l" in edges:
            draw.line([(i, 0), (i, HEIGHT)], fill=level)
        if "r" in edges:
            draw.line([(WIDTH - 1 - i, 0), (WIDTH - 1 - i, HEIGHT)], fill=level)
        if "t" in edges:
            draw.line([(0, i), (WIDTH, i)], fill=level)
        if "b" in edges:
            draw.line([(0, HEIGHT - 1 - i), (WIDTH, HEIGHT - 1 - i)], fill=level)


def dust(im, count=25, size_mm=0.2, ink=80, seed=7):
    """Specks of dust or toner."""
    rng = random.Random(seed)
    draw = ImageDraw.Draw(im)
    r = max(1, mm(size_mm) // 2)
    for _ in range(count):
        cx, cy = rng.randrange(mm(10), WIDTH - mm(10)), rng.randrange(mm(10), HEIGHT - mm(10))
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=ink)


def show_through(im, contrast=14):
    """Print on the other side, seen faintly through the paper (mirrored, blurred)."""
    back = blank_page(noise=0)
    lines_of_text(back, 30, 30, ink=PAPER - contrast)
    back = back.transpose(Image.FLIP_LEFT_RIGHT).filter(ImageFilter.GaussianBlur(3))
    mask = back.point([255 if v < PAPER - 2 else 0 for v in range(256)])
    im.paste(back, (0, 0), mask)


def save(im, path, quality=95):
    im.save(path, "JPEG", quality=quality)
    return path


def jpeg_bytes(im, quality=95):
    data = io.BytesIO()
    im.save(data, "JPEG", quality=quality)
    return data.getvalue()
