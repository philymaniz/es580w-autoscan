# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 philymaniz
"""Work on one scanned side: its size, whether it looks blank, where its content ends, lossless trim.

A 600 dpi colour page is about 100 MB once decoded, too much for a small board. So nothing here
decodes a page in full: the size comes from the JPEG header, and the blank test and the trim line
use a 1/4-scale grey decode, which a JPEG decoder produces without decoding the full image
(`preview`; about 2 MB for a letter page at 600 dpi). A 1/8 scale was tried: it loses faint pencil
lines, which average away into the paper at that size.

The blank test and the trim line are guesses. They look for marks that stand out from the paper
(BLANK_CONTRAST grey levels darker than it) and that fill part of a small square (CELL_MM), so that
paper texture, JPEG noise and specks of dust do not count, but a short word, a stamp, a signature
or a faint pencil line does. A mark fainter than BLANK_CONTRAST, or one inside the edge strip the
blank test ignores (BLANK_MARGIN_MM, where feeder shadows are), is not seen. That is why blank
removal and trimming are off by default.
"""
import os
import shutil
import subprocess

PREVIEW_SCALE = 4            # preview: 1/4 of the side's width and height
CONTRAST = 30                # default BLANK_CONTRAST
MARGIN_MM = 3                # default BLANK_MARGIN_MM
CELL_MM = 2.5                # the side is looked at in squares of about 2.5 mm (15 preview pixels at 600 dpi)
# A square holds content when at least 6 % of it is ink. Measured on synthetic 600 dpi pages
# (tests/test_blank.py): paper noise, dust, edge shadows and show-through reach 2 % at most; the
# faintest content tried (pencil 35 levels below the paper, a 0.2 mm pen line) 11 % or more.
CELL_INK_SHARE = 0.06
DARK_PAPER = 96              # paper level below this (a dark or photo side): never blank, never trimmed
TRIM_MARGIN_MM = 10          # white kept below the last content found
TRIM_MIN_SAVING = 0.10       # trim only when it removes at least 10 % of the height


def jpeg_info(path):
    """(width, height, components) from the frame header (SOF marker), without decoding."""
    with open(path, "rb") as f:
        if f.read(2) != b"\xff\xd8":
            raise ValueError("not a JPEG: %s" % path)
        while True:
            b = f.read(1)
            while b and b != b"\xff":           # to the next marker
                b = f.read(1)
            while b == b"\xff":                 # skip fill bytes
                b = f.read(1)
            if not b:
                raise ValueError("no SOF in %s" % path)
            marker = b[0]
            if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:      # markers without a segment
                continue
            length = int.from_bytes(f.read(2), "big")
            if length < 2:                      # cut off, or a broken segment: stop instead of looping
                raise ValueError("bad JPEG segment in %s" % path)
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):   # a frame header
                segment = f.read(length - 2)
                return int.from_bytes(segment[3:5], "big"), int.from_bytes(segment[1:3], "big"), segment[5]
            f.seek(length - 2, 1)


def preview(path):
    """The side as a grey image of about 1/PREVIEW_SCALE its size (Pillow). `draft` makes the JPEG
    decoder scale while it decodes, so the full-size image never exists in memory."""
    from PIL import Image
    with Image.open(path) as im:
        im.draft("L", (im.size[0] // PREVIEW_SCALE, im.size[1] // PREVIEW_SCALE))
        return im.convert("L")


def paper_level(grey):
    """The grey level of the paper: the level that the brightest quarter of the pixels reach. On a
    page that is mostly paper this is the paper; on a page covered in print it is still the brightest
    quarter, so the marks are measured against something lighter than themselves."""
    histogram = grey.histogram()
    total, seen = sum(histogram), 0
    for level in range(255, -1, -1):
        seen += histogram[level]
        if seen >= total / 4:
            return level
    return 0


def content_cells(grey, width, dpi, contrast=CONTRAST, margin_mm=0, sides_only=False):
    """The side reduced to squares of about CELL_MM: a grey image with one pixel per square, whose
    value is 255 times the share of the square's pixels that are ink (BLANK_CONTRAST or more darker
    than the paper). `width` and `dpi` are the full-size side's, to turn mm into preview pixels.
    `margin_mm` is cut off all four edges first, or with `sides_only` the left and right edges only.
    Returns (cells image, preview rows per cell row, rows cut off the top)."""
    px_per_mm = grey.size[0] / (width * 25.4 / dpi)
    cut = int(round(margin_mm * px_per_mm))
    w, h = grey.size
    top = 0 if sides_only else cut
    if 2 * cut < w and 2 * top < h:
        grey = grey.crop((cut, top, w - cut, h - top))
    level = paper_level(grey)
    ink_below = max(0, level - int(contrast))
    ink = grey.point([255 if v < ink_below else 0 for v in range(256)])
    cell = max(2, int(round(CELL_MM * px_per_mm)))
    return ink.reduce(cell), cell, top


def _limit():
    return int(CELL_INK_SHARE * 255)


def is_blank(grey, width, dpi, contrast=CONTRAST, margin_mm=MARGIN_MM):
    """True when no square of the side (its edge strip of `margin_mm` left out) holds ink. A dark
    side is never blank. Measured on synthetic 600 dpi letter pages: a single 12 pt word, a stamp, a
    thin signature, a pencil line at 45 grey levels below the paper are all seen; paper noise, dust
    specks, edge shadows and print showing through faintly from the other side are not."""
    if paper_level(grey) < DARK_PAPER:
        return False
    cells, _, _ = content_cells(grey, width, dpi, contrast, margin_mm)
    return not any(cells.histogram()[_limit():])


def content_bottom(grey, width, height, dpi, contrast=CONTRAST, margin_mm=MARGIN_MM):
    """The row of the full-size side (`height` rows) below which there is no content, plus
    TRIM_MARGIN_MM of white; `height` itself when the content reaches the bottom or the side is dark.
    Only the left and right edge strips are ignored: a shadow or mark at the bottom edge counts as
    content, so it stops the trim instead of being cut off."""
    if paper_level(grey) < DARK_PAPER:
        return height
    cells, cell, top = content_cells(grey, width, dpi, contrast, margin_mm, sides_only=True)
    data = cells.tobytes()
    cw, ch = cells.size
    limit = _limit()
    last = -1
    for y in range(ch - 1, -1, -1):
        if max(data[y * cw:(y + 1) * cw] or b"\0") >= limit:
            last = y
            break
    rows = top + (last + 1) * cell                      # preview rows down to the end of that square
    # rounded up: the preview row maps to a band of full rows, and the line must be below all of them
    full = -(-rows * height // grey.size[1]) + int(dpi * TRIM_MARGIN_MM / 25.4 + 0.5)
    return min(height, full)


def trim(src, dst, width, height):
    """Write the first `height` rows of JPEG `src` to `dst` without re-compressing: jpegtran drops
    whole coded blocks and keeps the others as they are; `src` is not changed. Returns False (no
    `dst`) when jpegtran is not installed or fails."""
    jpegtran = shutil.which("jpegtran")
    if not jpegtran:
        return False
    try:
        subprocess.run([jpegtran, "-copy", "all", "-crop", "%dx%d+0+0" % (width, height),
                        "-outfile", dst, src], check=True, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.CalledProcessError):
        if os.path.exists(dst):
            os.remove(dst)
        return False
    return True


def is_complete(path):
    """True when the JPEG file ends with its end-of-image marker (a side cut off by a power loss or a
    jam does not)."""
    try:
        with open(path, "rb") as f:
            f.seek(-2, os.SEEK_END)
            return f.read(2) == b"\xff\xd9"
    except OSError:
        return False
