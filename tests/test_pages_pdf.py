# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 philymaniz
"""JPEG header reader, blank test, trim line, lossless trim, PDF writer. Needs Pillow to make the
test images (the tests are skipped without it); the PDF and header code itself needs nothing."""
import io
import os
import re
import shutil
import tempfile
import unittest
from unittest import mock

from adf_autoscan import pages
from adf_autoscan.pdf import write_pdf

try:
    from PIL import Image, ImageDraw
except ImportError:
    Image = None


def jpeg(path, width, height, mode="RGB", text_rows=0):
    """A white page with `text_rows` black bars in its upper part."""
    im = Image.new(mode, (width, height), "white")
    draw = ImageDraw.Draw(im)
    for row in range(text_rows):
        top = height // 10 + row * 40
        draw.rectangle([width // 8, top, width - width // 8, top + 12], fill="black")
    im.save(path, "JPEG", quality=90)
    return path


class BrokenJpegTest(unittest.TestCase):
    """A cut-off file or a segment length below 2 must raise, not loop for ever (no Pillow needed)."""

    def test_broken_headers_raise(self):
        with tempfile.TemporaryDirectory() as d:
            for name, data in (("cut", b"\xff\xd8\xff\xe0"), ("zero", b"\xff\xd8\xff\xe0\x00\x00"),
                               ("one", b"\xff\xd8\xff\xe0\x00\x01rest")):
                path = os.path.join(d, name)
                with open(path, "wb") as f:
                    f.write(data)
                with self.assertRaises(ValueError):
                    pages.jpeg_info(path)


@unittest.skipUnless(Image, "Pillow (python3-pil) is not installed")
class Pages(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)

    def path(self, name):
        return os.path.join(self.dir, name)

    def test_jpeg_info(self):
        self.assertEqual(pages.jpeg_info(jpeg(self.path("c.jpg"), 800, 1000)), (800, 1000, 3))
        self.assertEqual(pages.jpeg_info(jpeg(self.path("g.jpg"), 640, 904, "L")), (640, 904, 1))

    def test_jpeg_info_rejects_other_files(self):
        with open(self.path("x"), "wb") as f:
            f.write(b"%PDF-1.4")
        with self.assertRaises(ValueError):
            pages.jpeg_info(self.path("x"))

    def test_blank_and_not_blank(self):
        # 800 x 1000 px "scanned" at 100 dpi: 8 x 10 in; bars are print
        self.assertTrue(pages.is_blank(pages.preview(jpeg(self.path("b.jpg"), 800, 1000)), 800, 100))
        self.assertFalse(pages.is_blank(pages.preview(jpeg(self.path("p.jpg"), 800, 1000, text_rows=5)),
                                        800, 100))

    def test_dark_side_is_never_blank_nor_trimmed(self):
        grey = Image.new("L", (300, 400), 60)
        self.assertFalse(pages.is_blank(grey, 1200, 600))
        self.assertEqual(pages.content_bottom(grey, 1200, 1600, 600), 1600)

    def test_content_bottom(self):
        # 1200 x 3000 px at 600 dpi; the last bar ends at row 300 + 3 * 40 + 12 = 432; 10 mm = 236 rows
        grey = pages.preview(jpeg(self.path("s.jpg"), 1200, 3000, text_rows=4))
        bottom = pages.content_bottom(grey, 1200, 3000, 600)
        cell_rows = 4 * max(2, round(pages.CELL_MM * 300 / (1200 * 25.4 / 600)))   # one square, full size
        self.assertTrue(432 + 236 <= bottom <= 432 + 236 + cell_rows, bottom)        # never above the content
        blank = pages.preview(jpeg(self.path("e.jpg"), 1200, 3000))
        self.assertEqual(pages.content_bottom(blank, 1200, 3000, 600), 236)          # nothing found: the top

    def test_content_at_the_bottom_edge_stops_the_trim(self):
        im = Image.new("L", (300, 400), 255)
        ImageDraw.Draw(im).rectangle([100, 390, 200, 399], fill=0)      # in the bottom edge strip
        self.assertEqual(pages.content_bottom(im, 1200, 1600, 600), 1600)

    def test_side_strips_are_ignored_by_both(self):
        im = Image.new("L", (300, 400), 255)
        ImageDraw.Draw(im).rectangle([0, 0, 3, 399], fill=0)            # feeder shadow, left edge
        self.assertTrue(pages.is_blank(im, 1200, 600))
        self.assertLess(pages.content_bottom(im, 1200, 1600, 600), 1600)

    def test_contrast_is_relative_to_the_paper(self):
        im = Image.new("L", (300, 400), 200)                             # greyish paper
        ImageDraw.Draw(im).rectangle([100, 100, 160, 110], fill=200 - 35)
        self.assertFalse(pages.is_blank(im, 1200, 600, contrast=30))
        self.assertTrue(pages.is_blank(im, 1200, 600, contrast=40))

    @unittest.skipUnless(shutil.which("jpegtran"), "jpegtran is not installed")
    def test_trim_is_lossless_and_leaves_the_original(self):
        path = jpeg(self.path("t.jpg"), 1200, 3000, text_rows=4)
        before = Image.open(path).crop((0, 0, 1200, 1504)).tobytes()
        with open(path, "rb") as f:
            original = f.read()
        self.assertTrue(pages.trim(path, self.path("t.trim.jpg"), 1200, 1504))
        self.assertEqual(pages.jpeg_info(self.path("t.trim.jpg")), (1200, 1504, 3))
        self.assertEqual(Image.open(self.path("t.trim.jpg")).tobytes(), before)    # nothing re-compressed
        with open(path, "rb") as f:
            self.assertEqual(f.read(), original)

    def test_trim_failure_leaves_nothing(self):
        path = jpeg(self.path("f.jpg"), 400, 400)
        fake = os.path.join(self.dir, "bin")
        os.mkdir(fake)
        with open(os.path.join(fake, "jpegtran"), "w") as f:
            f.write("#!/bin/sh\necho half > \"$6\"\nexit 1\n")
        os.chmod(os.path.join(fake, "jpegtran"), 0o755)
        with mock.patch.dict(os.environ, {"PATH": fake}):
            self.assertFalse(pages.trim(path, self.path("f.trim.jpg"), 400, 200))
        self.assertFalse(os.path.exists(self.path("f.trim.jpg")))
        with mock.patch.object(pages.shutil, "which", return_value=None):
            self.assertFalse(pages.trim(path, self.path("f.trim.jpg"), 400, 200))

    def test_complete_side(self):
        path = jpeg(self.path("c.jpg"), 100, 100)
        self.assertTrue(pages.is_complete(path))
        with open(path, "rb") as f:
            data = f.read()
        with open(path, "wb") as f:
            f.write(data[:-100])
        self.assertFalse(pages.is_complete(path))
        self.assertFalse(pages.is_complete(self.path("missing.jpg")))


@unittest.skipUnless(Image, "Pillow (python3-pil) is not installed")
class Pdf(unittest.TestCase):
    def test_structure_and_unchanged_jpegs(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder)
        files = [jpeg(os.path.join(folder, "a.jpg"), 800, 1000, text_rows=3),
                 jpeg(os.path.join(folder, "b.jpg"), 640, 904, "L", text_rows=2)]
        out = os.path.join(folder, "out.pdf")
        write_pdf(out, files, 600)
        with open(out, "rb") as f:
            pdf = f.read()
        self.assertTrue(pdf.startswith(b"%PDF-1.4\n"))
        self.assertTrue(pdf.endswith(b"%%EOF\n"))
        self.assertIn(b"/Type /Pages /Count 2 /Kids [3 0 R 6 0 R]", pdf)
        self.assertIn(b"/MediaBox [0 0 96.00 120.00]", pdf)           # 800 x 1000 px at 600 dpi, in points
        self.assertIn(b"/ColorSpace /DeviceRGB", pdf)
        self.assertIn(b"/ColorSpace /DeviceGray", pdf)
        for path in files:                                             # each JPEG is in the PDF as it is
            with open(path, "rb") as f:
                data = f.read()
            self.assertIn(b"/Filter /DCTDecode /Length %d >>\nstream\n" % len(data) + data + b"\nendstream", pdf)
        # the cross-reference table points at every object
        start = int(re.search(rb"startxref\n(\d+)\n%%EOF\n$", pdf).group(1))
        self.assertTrue(pdf[start:].startswith(b"xref\n0 9\n"))
        offsets = re.findall(rb"(\d{10}) 00000 n \n", pdf[start:])
        self.assertEqual(len(offsets), 8)
        for number, offset in enumerate(offsets, 1):
            self.assertTrue(pdf[int(offset):].startswith(b"%d 0 obj\n" % number), number)

    def test_readable_by_pillow_free_parser(self):
        # the image stream of page 1 decodes as the original picture
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder)
        src = jpeg(os.path.join(folder, "a.jpg"), 320, 400, text_rows=2)
        out = os.path.join(folder, "out.pdf")
        write_pdf(out, [src], 300)
        with open(out, "rb") as f:
            pdf = f.read()
        stream = pdf.split(b"stream\n", 1)[1].split(b"\nendstream", 1)[0]
        self.assertEqual(Image.open(io.BytesIO(stream)).size, (320, 400))


if __name__ == "__main__":
    unittest.main()
