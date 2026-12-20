# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 philymaniz
"""Colour correction the scanner applies before it compresses a side (setting COLOR_TABLES).

    scanner   send no tables: the scanner keeps its own defaults (straight tone tables and no
              colour mixing, as its RESA reply shows), on top of its built-in gamma 1.8 (GMM UG18)
    own       tone tables and a colour matrix computed here, from the formulas below

The scanner takes a tone table per channel (256 bytes: output level for each input level) and a
3x3 colour matrix in 1/32 steps (one byte per entry: bit 7 the sign, bits 0-6 the size), so the
numbers below are turned into those forms by `tone_table` and `matrix_bytes`.
"""

CHOICES = ("scanner", "own")

# "own": a levels stretch. Input at or below BLACK becomes 0, at or above WHITE becomes 255, and the
# part between is spread over the whole range with exponent 1/GAMMA. Paper that the sensor sees a
# little grey comes out white (cleaner backgrounds, smaller files, an easier blank test); text keeps
# its full black.
BLACK = 8
WHITE = 240
GAMMA = 1.0

# "own": a slight saturation lift. Each output channel is (1 + S) times its input minus S times the
# luminance (Rec. 601 weights), so a grey input stays grey and every row sums to 1.
SATURATION = 0.15
LUMA = (0.299, 0.587, 0.114)

MATRIX_SCALE = 32            # one matrix step is 1/32
MATRIX_ORDER = (1, 0, 2)     # the scanner's channel order for the matrix bytes: green, red, blue


def tone_table(black=BLACK, white=WHITE, gamma=GAMMA):
    """256 bytes: the output level for each input level 0-255."""
    if not 0 <= black < white <= 255 or gamma <= 0:
        raise ValueError("need 0 <= black < white <= 255 and gamma > 0")
    out = bytearray()
    for level in range(256):
        x = min(max((level - black) / (white - black), 0.0), 1.0)
        out.append(int(round(255 * x ** (1.0 / gamma))))
    return bytes(out)


def saturation_matrix(s=SATURATION, luma=LUMA):
    """Rows are output channels R, G, B; columns input channels R, G, B. Each row sums to 1."""
    return [[(1 + s if row == col else 0.0) - s * luma[col] for col in range(3)] for row in range(3)]


def scaled_rows(matrix, scale=MATRIX_SCALE):
    """Each row in whole steps of 1/scale, rounded so that the row still sums to exactly `scale`
    (white stays white): round every entry, then move the difference onto the row's largest entry."""
    rows = []
    for row in matrix:
        steps = [int(round(v * scale)) for v in row]
        biggest = max(range(3), key=lambda i: abs(row[i]))
        steps[biggest] += scale - sum(steps)
        rows.append(steps)
    return rows


def matrix_bytes(rows):
    """Nine bytes for the scanner, from rows already in 1/32 steps (`scaled_rows`). The scanner reads
    them column by column, channels in the order green, red, blue; each byte is sign and size."""
    out = bytearray()
    for col in MATRIX_ORDER:
        for row in MATRIX_ORDER:
            value = rows[row][col]
            if abs(value) > 127:
                raise ValueError("matrix entry %d does not fit in a byte" % value)
            out.append((0x80 if value < 0 else 0) | abs(value))
    return bytes(out)
