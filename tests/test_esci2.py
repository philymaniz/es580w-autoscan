# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 philymaniz
"""The scanner protocol, against a fake scanner (tests/fakeusb.py)."""
import hashlib
import os
import shutil
import tempfile
import unittest

from adf_autoscan import color, esci2
from tests import fakeusb

USB = {"USB_ID": "04b8:017f"}
OWN_COLOUR_SHA256 = "c4d22869d2d8a206b884a811b41da97b5987b100f0562508d4af3a933bb249a8"
FRONT1, BACK1, FRONT2, BACK2 = (bytes([n]) * 2500 for n in (1, 2, 3, 4))


WORKDIRS = []                   # work folders made by scan(), removed when the module is done


def tearDownModule():
    for folder in WORKDIRS:
        shutil.rmtree(folder, ignore_errors=True)


def scan(device, sides="duplex"):
    """Scan from the fake device; return (pages with file names instead of paths, work folder)."""
    fakeusb.install(device)
    workdir = tempfile.mkdtemp()
    WORKDIRS.append(workdir)
    with esci2.Scanner(USB["USB_ID"]) as scanner:
        pages = scanner.scan(workdir, sides, "color", 600, 100)
    return [(os.path.basename(page[0]),) + tuple(page[1:]) for page in pages], workdir


class Replies(unittest.TestCase):
    def test_tokens(self):
        self.assertEqual(esci2.tokens(b"#ERRADF PE #---"), [("ERR", "ADF PE ")])
        self.assertEqual(esci2.tokens(b"#typIMGA#pen d100d200#lftd000#---#xxxignored"),
                         [("typ", "IMGA"), ("pen", " d100d200"), ("lft", "d000")])
        self.assertEqual(esci2.tokens(b""), [])

    def test_numbers(self):
        self.assertEqual(esci2.number("d100"), 100)
        self.assertEqual(esci2.number("i0005052"), 5052)
        self.assertEqual(esci2.number("x0ff"), 255)
        self.assertEqual(esci2.number("h100"), 256)
        self.assertIsNone(esci2.number("?"))

    def test_page_size_forms(self):
        self.assertEqual(esci2.page_size("i0005052i0005780"), (5052, 5780))
        self.assertEqual(esci2.page_size("d100d200"), (100, 200))
        self.assertEqual(esci2.page_size("d100i0000200"), (100, 200))

    def test_errors(self):
        kinds = {"ADF PE  ": "empty", "ADF PJ  ": "jam", "ADF OPN ": "cover", "ADF DFED": "double-feed",
                 "LMP LO  ": "scanner"}
        for value, kind in kinds.items():
            self.assertEqual(esci2.error_from(value).kind, kind, value)


class ParameterBlock(unittest.TestCase):
    """The block decides the picture, so it is pinned here byte for byte. Its form follows the
    scanner's own RESA reply; the readable parts are written out, the tables are checked apart."""

    def test_scanner_tables(self):
        self.assertEqual(esci2.parameter_block("duplex", "color", 600, 100),
                         b"#ADFDPLXSKEWCRP #COLC024#FMTJPG #JPGd100#GMMUG18#RSMd600#RSSd600"
                         b"#BSZi1048576#ACQi0000000i0000000i0005096i0009300")
        self.assertEqual(esci2.parameter_block("simplex", "gray", 300, 90, "scanner"),
                         b"#ADFSKEWCRP #COLM008#FMTJPG #JPGd090#GMMUG18#RSMd300#RSSd300"
                         b"#BSZi1048576#ACQi0000000i0000000i0002544i0004650")

    def test_own_tables_colour(self):
        block = esci2.parameter_block("duplex", "color", 600, 100, "own")
        table = color.tone_table()
        matrix = color.matrix_bytes(color.scaled_rows(color.saturation_matrix()))
        self.assertEqual(block,
                         b"#ADFDPLXSKEWCRP #COLC024#FMTJPG #JPGd100#GMMUG18"
                         + b"".join(b"#GMT" + c + b"h100" + table for c in (b"RED ", b"GRN ", b"BLU "))
                         + b"#CMXUM08h009" + matrix
                         + b"#RSMd600#RSSd600#BSZi1048576#ACQi0000000i0000000i0005096i0009300")
        self.assertEqual(hashlib.sha256(block).hexdigest(), OWN_COLOUR_SHA256)   # tables included

    def test_own_tables_gray(self):
        block = esci2.parameter_block("simplex", "gray", 600, 100, "own")
        self.assertIn(b"#GMTMONOh100" + color.tone_table() + b"#RSM", block)
        self.assertNotIn(b"#CMX", block)

    def test_unknown_choice(self):
        with self.assertRaises(esci2.ScanError) as caught:
            esci2.parameter_block("duplex", "color", 600, 100, "factory")
        self.assertEqual(caught.exception.kind, "usage")

    def test_scan_area(self):
        self.assertEqual(esci2.scan_area(600), (5096, 9300))     # INFO ADFAREA: 8.5 x 15.5 inches
        self.assertEqual(esci2.scan_area(300)[0] % 8, 0)


class Colour(unittest.TestCase):
    def test_tone_table(self):
        table = color.tone_table()
        self.assertEqual(len(table), 256)
        self.assertEqual(list(table), sorted(table))           # only rises
        self.assertEqual((table[0], table[color.BLACK], table[color.WHITE], table[255]), (0, 0, 255, 255))
        self.assertEqual(color.tone_table(0, 255, 1.0), bytes(range(256)))   # straight line
        with self.assertRaises(ValueError):
            color.tone_table(200, 100)

    def test_matrix_keeps_grey(self):
        rows = color.scaled_rows(color.saturation_matrix())
        self.assertEqual(rows, [[36, -3, -1], [-1, 34, -1], [-1, -3, 36]])
        for row in rows:
            self.assertEqual(sum(row), 32)                     # white stays white
        self.assertEqual(color.scaled_rows(color.saturation_matrix(0)), [[32, 0, 0], [0, 32, 0], [0, 0, 32]])

    def test_matrix_bytes(self):
        # column by column, channels green, red, blue; bit 7 = minus
        rows = [[31, 1, 0], [0, 32, 0], [0, -4, 36]]
        self.assertEqual(color.matrix_bytes(rows).hex(), "200184001f00000024")
        self.assertEqual(color.matrix_bytes([[32, 0, 0], [0, 32, 0], [0, 0, 32]]).hex(), "200000002000000020")
        with self.assertRaises(ValueError):
            color.matrix_bytes([[200, 0, 0], [0, 32, 0], [0, 0, 32]])


class Scan(unittest.TestCase):
    def test_duplex_two_sheets(self):
        device = fakeusb.FakeScanner(sheets=[(FRONT1, BACK1), (FRONT2, BACK2)])
        pages, workdir = scan(device)
        self.assertEqual(pages, [("s0001A.jpg", "A", 1, 100, 200), ("s0001B.jpg", "B", 1, 100, 200),
                                 ("s0002A.jpg", "A", 2, 100, 200), ("s0002B.jpg", "B", 2, 100, 200)])
        for name, data in zip(("s0001A.jpg", "s0001B.jpg", "s0002A.jpg", "s0002B.jpg"),
                              (FRONT1, BACK1, FRONT2, BACK2)):
            with open(os.path.join(workdir, name), "rb") as f:
                self.assertEqual(f.read(), data, name)          # interleaved blocks, files intact
        self.assertEqual(device.requests[:3], [b"STAT", b"PARA", b"TRDT"])
        self.assertEqual(device.requests[-1], b"FIN ")           # the scanner is unlocked again
        self.assertEqual(device.para, esci2.parameter_block("duplex", "color", 600, 100))

    def test_own_tables_are_sent(self):
        device = fakeusb.FakeScanner(sheets=[(FRONT1, BACK1)])
        fakeusb.install(device)
        workdir = tempfile.mkdtemp()
        WORKDIRS.append(workdir)
        with esci2.Scanner(USB["USB_ID"], "own") as scanner:
            scanner.scan(workdir, "duplex", "color", 600, 100)
        self.assertEqual(device.para, esci2.parameter_block("duplex", "color", 600, 100, "own"))

    def test_simplex(self):
        pages, _ = scan(fakeusb.FakeScanner(sheets=[(FRONT1,), (FRONT2,)]), sides="simplex")
        self.assertEqual([p[:3] for p in pages], [("s0001A.jpg", "A", 1), ("s0002A.jpg", "A", 2)])

    def expect_error(self, kind, **device):
        with self.assertRaises(esci2.ScanError) as caught:
            scan(fakeusb.FakeScanner(**device))
        self.assertEqual(caught.exception.kind, kind)

    def test_jam_on_second_sheet(self):
        self.expect_error("jam", sheets=[(FRONT1, BACK1), (FRONT2, BACK2)], fail_at=(1, b"ADF PJ  "))

    def test_double_feed(self):
        self.expect_error("double-feed", sheets=[(FRONT1,)], fail_at=(0, b"ADF DFED"))

    def test_empty_feeder(self):
        self.expect_error("empty", sheets=[])

    def test_feeder_empty_in_the_middle_of_a_side(self):
        """That is not the end of the stack: a sheet went in and did not arrive whole."""
        self.expect_error("protocol", sheets=[(FRONT1, BACK1)], cut_at=(0, b"ADF PE  "))

    def test_parameters_refused(self):
        self.expect_error("protocol", sheets=[(FRONT1,)], para_reply=b"#parFAIL")

    def test_scanner_locked_by_someone_else(self):
        self.expect_error("busy", sheets=[(FRONT1,)], lock_reply=b"\x15")

    def test_usb_device_in_use(self):
        self.expect_error("busy", sheets=[(FRONT1,)], claimable=False)

    def test_the_error_of_the_scan_is_the_one_reported(self):
        """Not the one of saying goodbye to a scanner that is gone by then."""
        for gone_at in ((b"FIN ", 1), ("release", 1)):
            self.expect_error("jam", sheets=[(FRONT1,)], fail_at=(0, b"ADF PJ  "), gone_at=gone_at)


class Probe(unittest.TestCase):
    def probe(self, device):
        fakeusb.install(device)
        return esci2.probe(USB)[0]

    def test_states(self):
        self.assertEqual(self.probe(fakeusb.FakeScanner(sheets=[(FRONT1,)])), esci2.PAPER)
        self.assertEqual(self.probe(fakeusb.FakeScanner()), esci2.EMPTY)
        self.assertEqual(self.probe(fakeusb.FakeScanner(status=b"#ERRADF OPN ")), esci2.COVER_OPEN)
        self.assertEqual(self.probe(fakeusb.FakeScanner(status=b"#ERRADF PJ  ")), esci2.ERROR)
        self.assertEqual(self.probe(fakeusb.FakeScanner(lock_reply=b"\x15")), esci2.ABSENT)
        self.assertEqual(self.probe(None), esci2.ABSENT)         # not on USB

    def test_probe_moves_nothing(self):
        device = fakeusb.FakeScanner(sheets=[(FRONT1,)])
        self.probe(device)
        self.assertEqual(device.requests, [b"STAT", b"FIN "])


if __name__ == "__main__":
    unittest.main()


class ReplyLimits(unittest.TestCase):
    """A device that announces a huge or unreadable data block makes the scan fail, nothing else."""

    def exchange(self, head):
        class Device:
            def write(self, *a, **k):
                pass

            def read(self, endpoint, size, timeout=None):
                return head
        scanner = esci2.Scanner.__new__(esci2.Scanner)
        scanner.dev = Device()
        return scanner._exchange(b"IMG ", b"", 1000)

    def test_too_long(self):
        with self.assertRaises(esci2.ScanError) as e:
            self.exchange(b"IMG x0fffffff" + b"#---" + b" " * 47)
        self.assertEqual(e.exception.kind, "protocol")

    def test_unreadable_length(self):
        with self.assertRaises(esci2.ScanError):
            self.exchange(b"IMG xzzzzzzz" + b" " * 52)
