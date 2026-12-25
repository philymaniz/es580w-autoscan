# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 philymaniz
"""Blank detection and the trim line on synthetic US letter pages at 600 dpi (tests/synthetic.py),
decoded the way the service decodes them (1/4-scale preview). Needs Pillow; the trim cases through
a whole stack also need jpegtran.

These cases are the reason BLANK=drop and TRIM=yes are off by default: the detector of version 0.0
(0.2 % dark pixels over the whole page) called a page with only "PAID" or "APPROVED" on it blank. They
show what the current detector sees; they do not prove it can never miss content (a mark fainter than
BLANK_CONTRAST, or inside the BLANK_MARGIN_MM edge strip, is not seen)."""
import os
import re
import shutil
import tempfile
import unittest
from unittest import mock

from adf_autoscan import config, jobs, pages, stack

try:
    from tests import synthetic as s
except ImportError:              # no Pillow
    s = None


def build(case):
    """The page of one case: a grey (or colour) PIL image."""
    mode = "RGB" if case == "red-stamp" else "L"
    im = s.blank_page(mode=mode, seed=hash(case) % 1000)
    if case == "full-text":
        s.lines_of_text(im, 25, 38)
    elif case == "sparse-text":
        s.lines_of_text(im, 40, 2, chars=30)
    elif case == "paid":
        s.word(im, "PAID", 90, 120, 8)
    elif case == "approved":
        s.word(im, "APPROVED", 70, 200, 6, ink=70)
    elif case == "one-word-12pt":
        s.word(im, "Yes", 100, 140, 2.5)
    elif case == "red-stamp":
        from PIL import Image
        mark = Image.new("L", im.size, 0)
        s.word(mark, "RECEIVED", 60, 60, 7, ink=255)
        im.paste((200, 40, 40), (0, 0), mark)
    elif case == "signature":
        s.signature(im, 120, 230)
    elif case == "faint-pencil":
        s.pencil(im, 30, 100)
    elif case == "page-number-corner":
        s.word(im, "7", 200, 268, 2.5)                 # 8 mm from the right edge, 11 mm from the bottom
    elif case == "near-left-edge":
        s.word(im, "X", 5, 140, 3)                     # 5 mm from the left edge
    elif case == "near-bottom":
        s.word(im, "end", 100, 272, 2.5)               # ends about 4.5 mm above the bottom edge
    elif case == "shadow-and-dust":
        s.edge_shadow(im, "ltrb")
        s.dust(im)
    elif case == "show-through":
        s.show_through(im)
    elif case == "noisy":
        im = s.blank_page(noise=9, seed=11)
    elif case != "blank":
        raise ValueError(case)
    return im


BLANK = ("blank", "shadow-and-dust", "show-through", "noisy")
CONTENT = ("full-text", "sparse-text", "paid", "approved", "one-word-12pt", "red-stamp", "signature",
           "faint-pencil", "page-number-corner", "near-left-edge", "near-bottom")


@unittest.skipUnless(s, "Pillow (python3-pil) is not installed")
class Detector(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        cls.files = {}
        for case in BLANK + CONTENT:
            cls.files[case] = s.save(build(case), os.path.join(cls.dir, case + ".jpg"))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir)

    def blank(self, case, **kw):
        path = self.files[case]
        return pages.is_blank(pages.preview(path), pages.jpeg_info(path)[0], s.DPI, **kw)

    def test_blank_pages_are_blank(self):
        for case in BLANK:
            with self.subTest(case):
                self.assertTrue(self.blank(case))

    def test_pages_with_content_are_not(self):
        for case in CONTENT:
            with self.subTest(case):
                self.assertFalse(self.blank(case))

    def test_a_wider_margin_hides_edge_content(self):
        # the edge strip is a real limit: content inside it is not seen (documented)
        self.assertTrue(self.blank("near-left-edge", margin_mm=10))

    def test_content_bottom_keeps_content_near_the_bottom(self):
        path = self.files["near-bottom"]
        bottom = pages.content_bottom(pages.preview(path), s.WIDTH, s.HEIGHT, s.DPI)
        self.assertEqual(bottom, s.HEIGHT)                       # content + 10 mm reaches the bottom: no trim

    def test_content_bottom_of_a_half_page(self):
        im = s.blank_page(seed=21)
        s.lines_of_text(im, 25, 10)                              # rows down to about 82 mm
        # where the ink really ends (full size, away from the side shadows): measured, not estimated
        ink_end = im.crop((s.mm(20), 0, s.WIDTH - s.mm(20), s.HEIGHT)).point(
            lambda v: 255 if v < s.PAPER - 60 else 0).getbbox()[3]
        s.edge_shadow(im, "lr")
        path = s.save(im, os.path.join(self.dir, "half.jpg"))
        bottom = pages.content_bottom(pages.preview(path), s.WIDTH, s.HEIGHT, s.DPI)
        # a sliver of ink too small to count in its 2.5 mm square (glyph tails) can sit below the last
        # square with content: the white kept below the ink is then up to one square less than
        # TRIM_MARGIN_MM, never less than that
        self.assertGreaterEqual(bottom, ink_end + s.mm(pages.TRIM_MARGIN_MM - pages.CELL_MM))
        self.assertLess(bottom, ink_end + s.mm(pages.TRIM_MARGIN_MM + 5))       # and not much below

    def test_content_at_a_side_edge_is_inside_the_trim(self):
        im = s.blank_page(seed=22)
        s.lines_of_text(im, 25, 3)
        s.word(im, "note", 4, 200, 3)                             # handwriting-sized note in the left margin
        path = s.save(im, os.path.join(self.dir, "margin-note.jpg"))
        bottom = pages.content_bottom(pages.preview(path), s.WIDTH, s.HEIGHT, s.DPI)
        self.assertGreaterEqual(bottom, s.mm(203))

    def test_preview_is_small(self):
        # the memory promise: a letter page at 600 dpi is looked at as ~1275 x 1650 grey pixels
        self.assertEqual(pages.preview(self.files["blank"]).size, (s.WIDTH // 4, s.HEIGHT // 4))


@unittest.skipUnless(s, "Pillow (python3-pil) is not installed")
class Stacks(unittest.TestCase):
    """Whole duplex stacks through stack.finish_folder, as the service finishes them."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.work = os.path.join(self.dir, "work")
        self.out = os.path.join(self.dir, "out")
        os.mkdir(self.out)
        self.conf = dict(config.DEFAULTS, WORKDIR=self.work, OUTPUT_DIR=self.out, MIN_FREE_MB="0")
        for module in (stack, jobs):
            p = mock.patch.object(module, "log", lambda level, text: None)
            p.start()
            self.addCleanup(p.stop)

    def job(self, cases, **conf):
        """A scanned job whose sides are the given cases, in order (A, B of sheet 1, then sheet 2...)."""
        job = jobs.create(self.work, stack.settings(dict(self.conf, **conf), {}))
        names = []
        for i, case in enumerate(cases):
            name = "s%04d%s.jpg" % (i // 2 + 1, "AB"[i % 2])
            s.save(build(case), os.path.join(job.folder, name))
            names.append(name)
        job.save(state="scanned", sides=names)
        job.release()
        return job.folder

    def pdf(self):
        name, = os.listdir(self.out)
        with open(os.path.join(self.out, name), "rb") as f:
            data = f.read()
        return int(re.search(rb"/Count (\d+) ", data).group(1)), data

    def test_keep_keeps_every_side_at_full_size(self):
        folder = self.job(["full-text", "blank", "paid", "blank"])
        _, _, sides, kept, _ = stack.finish_folder(self.conf, folder)
        count, data = self.pdf()
        self.assertEqual((sides, kept, count), (4, 4, 4))
        self.assertEqual(data.count(b"/MediaBox [0 0 612.00 792.00]"), 4)   # TRIM=no: all letter size

    def test_drop_keeps_sparse_backs_and_drops_blank_ones(self):
        # front printed, back "APPROVED"; front printed, back blank with feeder shadow; signature, blank
        folder = self.job(["full-text", "approved", "sparse-text", "shadow-and-dust", "signature", "blank"],
                          BLANK="drop")
        _, _, sides, kept, _ = stack.finish_folder(self.conf, folder)
        self.assertEqual((sides, kept, self.pdf()[0]), (6, 4, 4))

    def test_all_blank_stack_keeps_one_side(self):
        folder = self.job(["blank", "noisy"], BLANK="drop")
        _, _, _, kept, _ = stack.finish_folder(self.conf, folder)
        self.assertEqual((kept, self.pdf()[0]), (1, 1))

    def test_a_damaged_side_is_kept_and_the_others_are_still_tested(self):
        folder = self.job(["paid", "blank", "sparse-text", "blank"], BLANK="drop")
        damaged = os.path.join(folder, "s0002A.jpg")
        os.truncate(damaged, os.path.getsize(damaged) // 2)
        with open(damaged, "rb") as f:
            as_it_is = f.read()
        _, _, sides, kept, _ = stack.finish_folder(self.conf, folder)
        count, data = self.pdf()
        self.assertEqual((sides, kept, count), (4, 2, 2))
        self.assertIn(as_it_is, data)

    @unittest.skipUnless(shutil.which("jpegtran"), "jpegtran is not installed")
    def test_trim_keeps_content_near_the_bottom(self):
        folder = self.job(["near-bottom", "sparse-text"], TRIM="yes")
        stack.finish_folder(self.conf, folder)
        _, data = self.pdf()
        boxes = re.findall(rb"/MediaBox \[0 0 ([\d.]+) ([\d.]+)\]", data)
        self.assertEqual(boxes[0], (b"612.00", b"792.00"))                   # not trimmed
        self.assertLess(float(boxes[1][1]), 792 * 0.9)                       # trimmed, text kept above
        self.assertGreater(float(boxes[1][1]), (46 + pages.TRIM_MARGIN_MM) / 25.4 * 72)


if __name__ == "__main__":
    unittest.main()
