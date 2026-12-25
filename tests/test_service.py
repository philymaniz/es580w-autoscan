# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 philymaniz
"""Settings, the lock, one stack end to end (fake scanner in, PDF out), delivery without
overwriting, recovery, the feeder watch with its holds, the service, the command line.

No Pillow needed: the sides are tiny JPEG files with only a header (fakeusb.tiny_jpeg), which is
all the default settings (BLANK=keep, TRIM=no) ever read. tests/test_blank.py decodes real pages."""
import errno
import fcntl
import io
import json
import os
import re
import shutil
import shlex
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from adf_autoscan import __version__, cli, config, daemon, esci2, jobs, journal, lock, stack
from tests import fakeusb

J = fakeusb.tiny_jpeg
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def sheets(count, duplex=True):
    return [(J(), J()) if duplex else (J(),) for _ in range(count)]


class Settings(unittest.TestCase):
    def load(self, text):
        with tempfile.NamedTemporaryFile("w", suffix=".conf") as f:
            f.write(text)
            f.flush()
            return config.load(f.name)

    def test_file_overrides_defaults(self):
        conf = self.load('# comment\nDPI=300\nOUTPUT_CMD="/usr/local/bin/deliver --flag"\nUNKNOWN=1\n'
                         'MODE = gray\nOUTPUT_DIR=\n\nno equals sign\n')
        self.assertEqual(conf["DPI"], "300")
        self.assertEqual(conf["OUTPUT_CMD"], "/usr/local/bin/deliver --flag")
        self.assertEqual(conf["MODE"], "gray")
        self.assertEqual(conf["OUTPUT_DIR"], "")
        self.assertNotIn("UNKNOWN", conf)
        self.assertEqual(conf["QUALITY"], "100")                 # not in the file: default

    def test_trailing_comments_are_not_part_of_the_value(self):
        conf = self.load('LOCK_FILE=/var/local/scan-doc/.lock   # shared with scan-doc: one scan\n'
                         'DPI=300 # dots per inch\n'
                         'MODE=color\t# tab before the comment\n'
                         'OUTPUT_CMD=/usr/local/bin/deliver --to "a # b" --tag=x#1  # the command\n'
                         'WORKDIR="/var/local/with # hash"  # quoted\n'
                         "OUTPUT_DIR='/srv/it''s#here' # single quotes\n"
                         'QUALITY= # empty, comment only\n')
        self.assertEqual(conf["LOCK_FILE"], "/var/local/scan-doc/.lock")
        self.assertEqual(conf["DPI"], "300")
        self.assertEqual(conf["MODE"], "color")
        self.assertEqual(conf["OUTPUT_CMD"], '/usr/local/bin/deliver --to "a # b" --tag=x#1')
        self.assertEqual(shlex.split(conf["OUTPUT_CMD"]),
                         ["/usr/local/bin/deliver", "--to", "a # b", "--tag=x#1"])
        self.assertEqual(conf["WORKDIR"], "/var/local/with # hash")
        self.assertEqual(conf["OUTPUT_DIR"], "/srv/its#here")
        self.assertEqual(conf["QUALITY"], "")

    def test_a_hash_inside_a_word_is_kept(self):
        self.assertEqual(config.strip_comment("/a#b"), "/a#b")
        self.assertEqual(config.strip_comment("#1"), "#1")
        self.assertEqual(config.strip_comment("x \\# y"), "x \\# y")

    def test_no_file(self):
        self.assertEqual(config.load("/nonexistent/adf-autoscan"), config.DEFAULTS)

    def test_safe_defaults(self):
        d = config.DEFAULTS
        self.assertEqual((d["BLANK"], d["TRIM"], d["KEEP_ORIGINALS_DAYS"]), ("keep", "no", "0"))
        from adf_autoscan import pages
        self.assertEqual(int(d["BLANK_CONTRAST"]), pages.CONTRAST)
        self.assertEqual(float(d["BLANK_MARGIN_MM"]), pages.MARGIN_MM)
        config.validate(d)

    def test_an_older_settings_file_keeps_its_choices(self):
        # a file written for an earlier version: BLANK=drop, TRIM=yes, none of the new keys
        conf = self.load("BLANK=drop\nTRIM=yes\nOUTPUT_DIR=/srv/scans\n")
        self.assertEqual((conf["BLANK"], conf["TRIM"], conf["MAX_PENDING"]), ("drop", "yes", "2"))
        config.validate(conf)

    def test_unquoted_command_line_is_kept_whole(self):
        self.assertEqual(self.load("OUTPUT_CMD=/usr/local/bin/x --flag\n")["OUTPUT_CMD"], "/usr/local/bin/x --flag")

    def test_bad_quoting_is_a_clear_error(self):
        with self.assertRaises(config.ConfigError):
            self.load('OUTPUT_DIR="/srv/scans\n')

    def test_validate_names_every_bad_value(self):
        bad = dict(config.DEFAULTS, DPI="1200", BLANK="maybe", MAX_PENDING="0", OUTPUT_CMD_TIMEOUT="-1",
                   BLANK_CONTRAST="x", USB_ID="epson")
        with self.assertRaises(config.ConfigError) as caught:
            config.validate(bad)
        for key in ("DPI", "BLANK", "MAX_PENDING", "OUTPUT_CMD_TIMEOUT", "BLANK_CONTRAST", "USB_ID"):
            self.assertIn(key + "=", str(caught.exception))

    def test_nan_and_infinity_are_not_numbers(self):
        for key in ("BLANK_MARGIN_MM", "OUTPUT_CMD_TIMEOUT", "POLL", "SETTLE", "KEEP_FAILED_DAYS",
                    "KEEP_ORIGINALS_DAYS", "HEARTBEAT"):
            for value in ("nan", "-nan", "inf", "Infinity", "1e999"):
                with self.assertRaises(config.ConfigError, msg="%s=%s" % (key, value)) as caught:
                    config.validate(dict(config.DEFAULTS, **{key: value}))
                self.assertIn("%s=%s is not a number" % (key, value), str(caught.exception))

    def test_cli_reports_bad_settings(self):
        with mock.patch.object(config, "load", side_effect=config.ConfigError("bad line")), \
                mock.patch("sys.stderr", io.StringIO()) as err:
            self.assertEqual(cli.main(["probe"]), 2)
        self.assertIn("bad line", err.getvalue())

    def test_documented_keys_are_the_real_ones(self):
        # every key in the example settings file is a real one and the reverse; README.md names each
        with open(os.path.join(ROOT, "adf-autoscan.conf.example")) as f:
            example = set(re.findall(r"^#?\s*([A-Z_]+)=", f.read(), re.M))
        with open(os.path.join(ROOT, "README.md")) as f:
            readme = f.read()
        self.assertEqual(example, set(config.DEFAULTS))
        for key in config.DEFAULTS:
            self.assertTrue("`%s`" % key in readme, key)

    def test_documented_commands_exist(self):
        with open(os.path.join(ROOT, "README.md")) as f:
            readme = f.read()
        for text in ("adf-autoscan probe", "adf-autoscan scan", "adf-autoscan finish", "adf-autoscan jobs",
                     "adf-autoscan --version", "--redeliver", "--drop-blank", "--keep-blank", "--no-output"):
            self.assertTrue(text in readme, text)
        for option in re.findall(r"adf-autoscan \w+ (--[a-z-]+)", readme):
            self.assertIn(option, cli.parser().format_help() + "".join(
                a.format_help() for a in cli.parser()._subparsers._group_actions[0].choices.values()), option)


class OutputCheck(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)

    def test_writable_folder_passes(self):
        config.check_output(dict(config.DEFAULTS, OUTPUT_DIR=self.dir))

    def test_missing_folder_or_nothing_set_fails(self):
        for conf in (dict(config.DEFAULTS, OUTPUT_DIR=os.path.join(self.dir, "nope")), dict(config.DEFAULTS)):
            with self.assertRaises(config.ConfigError):
                config.check_output(conf)

    def test_command_must_exist(self):
        config.check_output(dict(config.DEFAULTS, OUTPUT_CMD="true --x"))
        with self.assertRaises(config.ConfigError):
            config.check_output(dict(config.DEFAULTS, OUTPUT_CMD="/nonexistent/deliver"))


class Lock(unittest.TestCase):
    def test_second_user_is_refused(self):
        with tempfile.NamedTemporaryFile() as f:
            with lock.scan_lock(f.name):
                with self.assertRaises(lock.Busy):
                    with lock.scan_lock(f.name):
                        pass
            with lock.scan_lock(f.name):                          # free again
                pass


class Quiet(unittest.TestCase):
    """Collects the log lines instead of sending them to syslog; a WORKDIR and an OUTPUT_DIR."""

    def setUp(self):
        self.lines = []
        for module in (journal, stack, daemon, jobs):
            p = mock.patch.object(module, "log", lambda level, text: self.lines.append((level, text)))
            p.start()
            self.addCleanup(p.stop)
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.work = os.path.join(self.dir, "work")
        self.out = os.path.join(self.dir, "out")
        self.conf = dict(config.DEFAULTS, WORKDIR=self.work, LOCK_FILE=os.path.join(self.dir, "lock"),
                         OUTPUT_DIR=self.out, SETTLE="0", MIN_FREE_MB="0")
        os.mkdir(self.out)

    def scan(self, sheet_list, conf=None, opts=None, **fake):
        fakeusb.install(fakeusb.FakeScanner(sheets=sheet_list, **fake))
        return stack.scan_stack(conf or self.conf, opts or {})

    def failed_scan(self, fail_at=(1, b"ADF PJ  ")):
        """A jam on the second sheet: returns the work folder it leaves (first sheet's sides in it)."""
        before = set(self.folders())
        with self.assertRaises(esci2.ScanError):
            self.scan(sheets(2), fail_at=fail_at)
        folder, = set(self.folders()) - before
        return os.path.join(self.work, folder)

    def scanned_job(self, count=1):
        """A stack scanned but not finished: the work folder of a job in state 'scanned'."""
        fakeusb.install(fakeusb.FakeScanner(sheets=sheets(count)))
        job = stack.scan_sheets(self.conf, {})
        job.release()
        return job.folder

    def age(self, folder, days):
        """Make a work folder one of `days` ago, from before the last boot."""
        path = os.path.join(folder, "job.json")
        with open(path) as f:
            data = json.load(f)
        with open(path, "w") as f:
            json.dump(dict(data, boot={"id": "an earlier boot", "up": 100}), f)
        then = time.time() - days * 86400
        os.utime(path, (then, then))

    def prune_after(self, conf, days, clock=0, boot=None):
        """The clean-up `days` from now, with the clock set forward by `clock` days in between, and in
        the same boot or the one named `boot`."""
        this_boot, up = jobs.boot_clock()
        with mock.patch.object(jobs, "boot_clock", return_value=(boot or this_boot, up + int(days * 86400))):
            return jobs.prune(conf, now=time.time() + (days + clock) * 86400)

    def folders(self):
        """The names of the work folders."""
        names = os.listdir(self.work) if os.path.isdir(self.work) else []
        return sorted(name for name in names if name.startswith("scan-"))

    def only_folder(self):
        folder, = self.folders()
        return os.path.join(self.work, folder)

    def delivered(self):
        return sorted(os.listdir(self.out))

    def pdf_pages(self, name):
        with open(os.path.join(self.out, name), "rb") as f:
            return int(re.search(rb"/Count (\d+) ", f.read()).group(1))


class Stack(Quiet):
    def test_duplex_stack_becomes_one_pdf_with_every_side(self):
        name, dest, sides, kept = self.scan(sheets(2))
        self.assertEqual((sides, kept, dest), (4, 4, self.out))
        self.assertEqual(self.delivered(), [name])
        self.assertRegex(name, r"^scan_\d{8}-\d{6}-[0-9a-f]{6}\.pdf$")
        self.assertEqual(self.pdf_pages(name), 4)
        self.assertEqual(os.listdir(self.work), [])                      # the work folder is gone
        level, line = self.lines[-1]
        self.assertEqual(level, "ok")
        self.assertRegex(line, r"^kind=scan result=ok id=\d{8}-\d{6}-[0-9a-f]{6} file=scan_\S+\.pdf sides=4 "
                               r"blank_dropped=0 trimmed=0 pages=4 bytes=\d+ dpi=600 quality=100 mode=color color_tables=scanner "
                               r"secs_scan=\d+ secs_total=\d+ to=\S+$")

    def test_trim_no_keeps_full_page_size(self):
        name, _, _, _ = self.scan([(J(5100, 6600), J(5100, 6600))])
        with open(os.path.join(self.out, name), "rb") as f:
            self.assertEqual(f.read().count(b"/MediaBox [0 0 612.00 792.00]"), 2)   # US letter, both sides

    def test_name_and_no_output(self):
        name, dest, sides, kept = self.scan(sheets(1), opts={"name": "receipts", "output": False})
        self.assertTrue(name.endswith("_receipts.pdf"))
        self.assertTrue(os.path.exists(os.path.join(dest, name)))         # left in its work folder
        self.assertEqual(jobs.read_manifest(dest)["state"], "kept-pdf")
        self.assertEqual(self.delivered(), [])

    def test_jam_leaves_the_whole_sides_and_says_where(self):
        folder = self.failed_scan()
        self.assertEqual(sorted(os.listdir(folder)), ["job.json", "job.lock", "s0001A.jpg", "s0001B.jpg"])
        manifest = jobs.read_manifest(folder)
        self.assertEqual((manifest["state"], manifest["sides"]), ("scan-failed", ["s0001A.jpg", "s0001B.jpg"]))
        self.assertEqual(self.lines[-1][0], "warn")
        self.assertIn("kind=scan result=failed reason=jam text='paper jam' sides_kept=2 workdir=" + folder,
                      self.lines[-1][1])
        self.assertEqual(self.delivered(), [])

    def test_side_cut_off_by_an_error_is_set_aside(self):
        class Cut(Exception):
            pass

        real = esci2.Scanner.scan

        def scan(scanner, workdir, *args):
            real(scanner, workdir, *args)                  # two whole sides
            with open(os.path.join(workdir, "s0002A.jpg"), "wb") as f:
                f.write(b"\xff\xd8 half a side")
            raise Cut("usb gone")
        with mock.patch.object(esci2.Scanner, "scan", scan), self.assertRaises(Cut):
            self.scan(sheets(1))
        folder = self.only_folder()
        self.assertIn("s0002A.jpg.partial", os.listdir(folder))
        self.assertEqual(jobs.read_manifest(folder)["sides"], ["s0001A.jpg", "s0001B.jpg"])

    def test_scanner_gone_after_the_last_side_loses_nothing(self):
        """Switched off or unplugged right after the last sheet: the goodbye fails, but every side
        is on disk and the stack is as good as any other."""
        for gone_at in ((b"FIN ", 1), ("release", 1)):
            self.lines.clear()
            name, _, sides, kept = self.scan(sheets(2), gone_at=gone_at)
            self.assertEqual((sides, kept, self.pdf_pages(name)), (4, 4, 4), gone_at)
            self.assertEqual(os.listdir(self.work), [], gone_at)
            self.assertEqual([line.split(" text=")[0] for _, line in self.lines][0],
                             "kind=release result=failed", gone_at)
            self.assertIn("kind=scan result=ok", self.lines[-1][1])

    def test_failure_before_the_first_side_leaves_nothing(self):
        with self.assertRaises(esci2.ScanError):
            self.scan(sheets(1), fail_at=(0, b"ADF PJ  "))
        self.assertEqual(self.folders(), [])
        self.assertIn("sides_kept=0", self.lines[-1][1])

    def test_feeder_empty_in_the_middle_of_a_sheet_is_a_failure(self):
        """The sheet went through and is not stored: that must not pass for an empty feeder, which
        is neither logged nor waited for."""
        for count, kept in ((1, 0), (2, 2)):
            with self.assertRaises(esci2.ScanError) as caught:
                self.scan(sheets(count), cut_at=(count - 1, b"ADF PE  "))
            self.assertEqual(caught.exception.kind, "protocol")
            self.assertIn("kind=scan result=failed reason=protocol text='feeder empty in the middle of a side' "
                          "sides_kept=%d" % kept, self.lines[-1][1])

    def test_a_side_that_cannot_be_looked_at_is_kept(self):
        """Pillow is missing, or cannot decode a side (these have only a header): the blank test and the
        trim are extras, and no reason to keep a whole stack from being delivered."""
        for conf in ({"BLANK": "drop"}, {"TRIM": "yes"}, {"BLANK": "drop", "TRIM": "yes"}):
            self.lines.clear()
            name, _, sides, kept = self.scan(sheets(2), conf=dict(self.conf, **conf))
            self.assertEqual((sides, kept, self.pdf_pages(name)), (4, 4, 4))
            self.assertEqual([level for level, _ in self.lines], ["warn", "ok"])      # one warning, not four
            self.assertRegex(self.lines[0][1], r"^kind=look result=failed id=\S+ sides=4 text=.*s0001A\.jpg: ")

    def test_empty_feeder_leaves_nothing(self):
        with self.assertRaises(esci2.ScanError) as caught:
            self.scan([])
        self.assertEqual(caught.exception.kind, "empty")
        self.assertEqual(os.listdir(self.work), [])
        self.assertEqual(self.lines, [])

    def test_bad_settings(self):
        for opts in ({"dpi": 1200}, {"quality": 0}, {"mode": "bw"}, {"sides": "both"}, {"blank": "maybe"},
                     {"color_tables": "factory"}, {"name": "../x"}):
            with self.assertRaises(esci2.ScanError) as caught:
                stack.scan_stack(self.conf, opts)
            self.assertEqual(caught.exception.kind, "usage")

    def test_manifest_records_the_settings(self):
        folder = self.scanned_job()
        m = jobs.read_manifest(folder)
        self.assertEqual((m["schema"], m["version"], m["state"], m["dpi"], m["quality"], m["mode"],
                          m["scan_sides"], m["blank"], m["trim"], m["sides"]),
                         (1, __version__, "scanned", 600, 100, "color", "duplex", "keep", "no",
                          ["s0001A.jpg", "s0001B.jpg"]))
        self.assertEqual(m["color_tables"], "scanner")
        with open(os.path.join(folder, "job.json")) as f:
            text = f.read()
        for absent in ("OUTPUT", self.out, self.dir):                    # no command, no paths
            self.assertNotIn(absent, text)


class SameSecond(Quiet):
    """Two stacks in the same second, the same name, a name already taken: nothing is overwritten."""

    def side(self, width=100):
        path = os.path.join(self.dir, "side-%d.jpg" % width)
        with open(path, "wb") as f:
            f.write(J(width, width))
        return path

    def test_same_second_and_same_name_give_two_files(self):
        with mock.patch.object(jobs.time, "strftime", return_value="20260101-120000"):
            first, _, _, _ = self.scan(sheets(1), opts={"name": "tax"})
            second, _, _, _ = self.scan(sheets(2), opts={"name": "tax"})
        self.assertNotEqual(first, second)
        self.assertTrue(first.startswith("scan_20260101-120000-") and second.startswith("scan_20260101-120000-"))
        self.assertEqual(self.delivered(), sorted([first, second]))
        self.assertEqual((self.pdf_pages(first), self.pdf_pages(second)), (2, 4))

    def test_existing_file_is_never_replaced(self):
        folder = self.scanned_job()
        name = "scan_%s.pdf" % os.path.basename(folder)[len("scan-"):]
        with open(os.path.join(self.out, name), "wb") as f:
            f.write(b"somebody else's file")
        with self.assertRaises(esci2.ScanError):
            stack.finish_folder(self.conf, folder)
        with open(os.path.join(self.out, name), "rb") as f:
            self.assertEqual(f.read(), b"somebody else's file")
        self.assertEqual(jobs.read_manifest(folder)["state"], "deliver-failed")
        self.assertTrue(os.path.exists(os.path.join(folder, "s0001A.jpg")))
        self.assertEqual(self.delivered(), [name])                         # and no temporary file left

    def test_retry_after_an_unrecorded_delivery_is_not_a_second_copy(self):
        folder = self.scanned_job()

        def power_cut(conf, job, *args):
            job.release()                     # the process ends here: its lock goes with it
            raise SystemExit("power cut")
        with mock.patch.object(stack, "_after_delivery", power_cut), self.assertRaises(SystemExit):
            stack.finish_folder(self.conf, folder)
        first = self.delivered()                                           # delivered, not recorded
        self.assertEqual(len(first), 1)
        stack.finish_folder(self.conf, folder)
        self.assertEqual(self.delivered(), first)                          # recognised, not doubled
        self.assertIn("duplicate=already-delivered", self.lines[-1][1])
        self.assertFalse(os.path.exists(folder))

    def test_concurrent_deliveries_of_the_same_name(self):
        files = [self.side(100), self.side(200)]
        results, gate = [], threading.Barrier(2)

        def deliver(path):
            gate.wait()
            try:
                results.append(stack._publish(self.out, "scan_same.pdf", [path], 600))
            except esci2.ScanError as e:
                results.append(e.kind)
        threads = [threading.Thread(target=deliver, args=(p,)) for p in files]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sorted(map(str, results)), ["False", "deliver"])  # one delivered, one refused
        self.assertEqual(self.delivered(), ["scan_same.pdf"])

    def test_interrupted_write_leaves_no_file_and_keeps_the_sides(self):
        folder = self.scanned_job()

        def broken(f, files, dpi):
            f.write(b"%PDF-1.4 half")
            raise OSError(errno.EIO, "I/O error")
        with mock.patch.object(stack, "write_pdf", broken), self.assertRaises(OSError):
            stack.finish_folder(self.conf, folder)
        self.assertEqual(self.delivered(), [])                             # no half PDF, no .part
        self.assertEqual(jobs.read_manifest(folder)["state"], "finish-failed")
        self.assertTrue(os.path.exists(os.path.join(folder, "s0001B.jpg")))
        stack.finish_folder(self.conf, folder)                             # and it can be finished later
        self.assertEqual(len(self.delivered()), 1)

    def test_a_half_pdf_left_by_a_kill_goes_with_the_next_delivery(self):
        folder = self.scanned_job()
        others = [".scan_20260101-120000-abcdef.pdf.0a1b2c3d.part",             # of another stack
                  ".scan_%s.pdf.mine.part" % os.path.basename(folder)[len("scan-"):], "x.part"]
        for name in others:
            open(os.path.join(self.out, name), "w").close()
        # a process of its own, killed when it has written a part of the PDF
        code = ("import os, signal, sys; from adf_autoscan import config, stack\n"
                "def half(f, files, dpi):\n"
                "    f.write(b'%PDF-1.4 half'); f.flush(); os.kill(os.getpid(), signal.SIGKILL)\n"
                "stack.write_pdf = half\n"
                "conf = dict(config.DEFAULTS, WORKDIR=sys.argv[1], OUTPUT_DIR=sys.argv[2])\n"
                "stack.finish_folder(conf, sys.argv[3], name='tax')\n")
        killed = subprocess.run([sys.executable, "-c", code, self.work, self.out, folder], cwd=ROOT)
        self.assertEqual(killed.returncode, -signal.SIGKILL)
        self.assertEqual(len(self.delivered()), len(others) + 1)
        name, _, _, _, _ = stack.finish_folder(self.conf, folder)
        self.assertEqual(self.delivered(), sorted(others + [name]))
        self.assertIn("kind=cleanup result=ok", " ".join(t for _, t in self.lines))

    def test_an_output_folder_that_cannot_be_listed_is_no_failure(self):
        real = os.listdir

        def listdir(path):
            if path == self.out:
                raise PermissionError(errno.EACCES, "Permission denied")
            return real(path)
        with mock.patch.object(stack.os, "listdir", listdir):
            self.scan(sheets(1))
        self.assertEqual((len(self.delivered()), os.listdir(self.work)), (1, []))
        self.assertEqual([level for level, _ in self.lines], ["ok"])

    def test_temporary_name_of_another_job_is_left_alone(self):
        other = os.path.join(self.out, ".scan_x.pdf.aaaaaaaa.part")
        with open(other, "wb") as f:
            f.write(b"another job writing")
        with mock.patch.object(stack.secrets, "token_hex", side_effect=["aaaaaaaa", "bbbbbbbb"]):
            stack._publish(self.out, "scan_x.pdf", [self.side()], 600)
        with open(other, "rb") as f:
            self.assertEqual(f.read(), b"another job writing")
        self.assertEqual(self.delivered(), [".scan_x.pdf.aaaaaaaa.part", "scan_x.pdf"])

    def test_file_system_without_hard_links(self):
        with mock.patch.object(stack.os, "link", side_effect=OSError(errno.EPERM, "not permitted")):
            self.assertFalse(stack._publish(self.out, "scan_y.pdf", [self.side()], 600))
            self.assertEqual(self.delivered(), ["scan_y.pdf"])
            self.assertTrue(stack._publish(self.out, "scan_y.pdf", [self.side()], 600))     # same: a retry
            with self.assertRaises(esci2.ScanError):          # other content under that name: refused
                stack._publish(self.out, "scan_y.pdf", [self.side(300)], 600)
        self.assertEqual(self.delivered(), ["scan_y.pdf"])

    def test_completed_pdf_appears_in_one_step(self):
        seen = []
        real = os.link

        def link(src, dst):
            seen.append(sorted(os.listdir(self.out)))           # just before the final name exists
            with open(src, "rb") as f:
                seen.append(f.read().endswith(b"%%EOF\n"))      # the file is whole when it is named
            return real(src, dst)
        with mock.patch.object(stack.os, "link", link):
            stack._publish(self.out, "scan_z.pdf", [self.side()], 600)
        self.assertEqual(len(seen[0]), 1)
        self.assertTrue(seen[0][0].startswith(".scan_z.pdf.") and seen[0][0].endswith(".part"))
        self.assertTrue(seen[1])
        self.assertEqual(self.delivered(), ["scan_z.pdf"])


class Space(Quiet):
    def test_no_scan_below_the_reserve(self):
        conf = dict(self.conf, MIN_FREE_MB="500")
        with mock.patch.object(jobs, "free_mb", return_value=100), self.assertRaises(esci2.ScanError) as caught:
            self.scan(sheets(1), conf=conf)
        self.assertEqual(caught.exception.kind, "space")
        self.assertEqual(os.listdir(self.work), [])

    def test_scan_stops_below_half_the_reserve_and_keeps_what_it_has(self):
        conf = dict(self.conf, MIN_FREE_MB="500")
        free = iter([600, 600, 600, 100])                 # start; sides 1 and 2 fine; side 3: low
        with mock.patch.object(jobs, "free_mb", lambda path: next(free)), \
                self.assertRaises(esci2.ScanError) as caught:
            self.scan(sheets(3), conf=conf)
        self.assertEqual(caught.exception.kind, "space")
        folder = self.only_folder()
        self.assertEqual(jobs.read_manifest(folder)["sides"], ["s0001A.jpg", "s0001B.jpg"])
        self.assertEqual(jobs.read_manifest(folder)["state"], "scan-failed")

    def test_disk_full_while_writing_a_side(self):
        real = esci2.Scanner.scan

        def scan(scanner, workdir, *args):
            real(scanner, workdir, *args)
            raise OSError(errno.ENOSPC, "No space left on device")
        with mock.patch.object(esci2.Scanner, "scan", scan), self.assertRaises(esci2.ScanError) as caught:
            self.scan(sheets(1))
        self.assertEqual(caught.exception.kind, "space")
        self.assertEqual(jobs.read_manifest(self.only_folder())["state"], "scan-failed")

    def test_full_output_dir_keeps_the_sides(self):
        folder = self.scanned_job()
        with mock.patch.object(stack, "write_pdf", side_effect=OSError(errno.ENOSPC, "No space left on device")):
            with self.assertRaises(esci2.ScanError) as caught:
                stack.finish_folder(self.conf, folder)
        self.assertEqual(caught.exception.kind, "space")
        self.assertEqual(self.delivered(), [])
        self.assertEqual(jobs.read_manifest(folder)["state"], "finish-failed")
        self.assertEqual(self.lines[-1][0], "crit")
        self.assertTrue(os.path.exists(os.path.join(folder, "s0001A.jpg")))

    def test_work_folder_full_leaves_no_half_pdf(self):
        """The half file would keep the last of the space, for as long as the stack waits."""
        def write_pdf(path, files, dpi):
            with open(path, "wb") as f:
                f.write(b"%PDF-1.4 as far as it got")
            raise OSError(errno.ENOSPC, "No space left on device")
        for conf, opts in ((dict(self.conf, OUTPUT_CMD="true"), {}), (self.conf, {"output": False})):
            shutil.rmtree(self.work, ignore_errors=True)
            with mock.patch.object(stack, "write_pdf", write_pdf), self.assertRaises(Exception) as caught:
                self.scan(sheets(1), conf=conf, opts=opts)
            folder = self.only_folder()
            self.assertEqual(sorted(os.listdir(folder)), ["job.json", "job.lock", "s0001A.jpg", "s0001B.jpg"])
            self.assertEqual(jobs.read_manifest(folder)["state"], "finish-failed")
            self.assertEqual(getattr(caught.exception, "kind", None), "space")

    def test_output_dir_too_small_is_seen_before_writing(self):
        folder = self.scanned_job()
        with mock.patch.object(jobs, "free_mb", return_value=0), self.assertRaises(esci2.ScanError):
            stack.finish_folder(self.conf, folder)
        self.assertEqual(self.delivered(), [])


class NoManifest(Quiet):
    """The disk refuses the manifest (full, or gone read-only) at the worst moments. What was
    scanned is still delivered or named, and nobody is locked out of the folder."""

    def refuse(self, state, code=errno.ENOSPC):
        """Job.save fails for this state, as it does on a full disk."""
        real = jobs.Job.save

        def save(job, **changes):
            job.data.update(changes)
            if job.data["state"] == state:
                raise OSError(code, os.strerror(code))
            real(job)
        p = mock.patch.object(jobs.Job, "save", save)
        p.start()
        self.addCleanup(p.stop)

    def test_after_a_complete_scan_the_stack_is_delivered(self):
        self.refuse("scanned", errno.EROFS)
        name, _, sides, kept = self.scan(sheets(2))
        self.assertEqual((sides, kept, self.pdf_pages(name)), (4, 4, 4))
        self.assertEqual(os.listdir(self.work), [])
        self.assertIn("kind=manifest result=failed text='[Errno 30] Read-only file system' workdir=", self.lines[0][1])

    def test_after_a_failed_scan_the_folder_is_named_and_usable(self):
        self.refuse("scan-failed")
        with self.assertRaises(esci2.ScanError) as caught:
            self.scan(sheets(2), fail_at=(1, b"ADF PJ  "))
        self.assertEqual(caught.exception.kind, "jam")             # the reason of the scan, not of the disk
        folder = self.only_folder()
        self.assertIn("reason=jam text='paper jam' sides_kept=2 workdir=" + folder, self.lines[-1][1])
        self.assertFalse(jobs.in_use(folder))
        _, _, sides, _, _ = stack.finish_folder(self.conf, folder)
        self.assertEqual(sides, 2)

    def test_before_a_scan_nothing_is_left_behind(self):
        self.refuse("scanning")
        os.mkdir(self.work)
        before = len(os.listdir("/proc/self/fd"))
        with self.assertRaises(esci2.ScanError) as caught:
            self.scan(sheets(1))
        self.assertEqual(caught.exception.kind, "space")
        self.assertEqual(os.listdir(self.work), [])
        self.assertEqual(len(os.listdir("/proc/self/fd")), before)      # its lock is let go


class OutputCommand(Quiet):
    def command(self, body):
        script = os.path.join(self.dir, "deliver")
        with open(script, "w") as f:
            f.write("#!/bin/sh\n" + body)
        os.chmod(script, 0o755)
        return dict(self.conf, OUTPUT_DIR="", OUTPUT_CMD="%s --token SECRET-123" % script)

    def logged(self):
        return " ".join(text for _, text in self.lines)

    def test_success_moves_the_pdf_away(self):
        name, dest, _, _ = self.scan(sheets(1), conf=self.command('mv "$3" %s/\n' % self.out))
        self.assertEqual((self.delivered(), dest), ([name], "deliver"))
        self.assertEqual(os.listdir(self.work), [])
        self.assertNotIn("SECRET", self.logged())

    def test_success_with_a_copy_removes_the_local_pdf(self):
        self.scan(sheets(1), conf=self.command('cp "$3" %s/\n' % self.out))
        self.assertEqual(len(self.delivered()), 1)
        self.assertEqual(os.listdir(self.work), [])

    def test_failure_keeps_everything_and_finish_retries(self):
        with self.assertRaises(esci2.ScanError) as caught:
            self.scan(sheets(1), conf=self.command("exit 3\n"))
        self.assertIn("exited with 3", str(caught.exception))
        folder = self.only_folder()
        self.assertEqual(jobs.read_manifest(folder)["state"], "deliver-failed")
        self.assertNotIn("SECRET", self.logged())
        stack.finish_folder(self.command('mv "$3" %s/\n' % self.out), folder)       # fixed: deliver now
        self.assertEqual(len(self.delivered()), 1)
        self.assertFalse(os.path.exists(folder))

    def test_missing_program(self):
        conf = dict(self.conf, OUTPUT_DIR="", OUTPUT_CMD="/nonexistent/deliver --x")
        with self.assertRaises(esci2.ScanError) as caught:
            self.scan(sheets(1), conf=conf)
        self.assertIn("cannot be started", str(caught.exception))
        self.assertEqual(jobs.read_manifest(self.only_folder())["state"], "deliver-failed")

    def test_a_command_that_was_killed_is_not_run_again_by_accident(self):
        conf = self.command('cp "$3" %s/\nkill -KILL $$\n' % self.out)       # after it delivered
        with self.assertRaises(esci2.ScanError) as caught:
            self.scan(sheets(1), conf=conf)
        self.assertIn("killed by signal 9", str(caught.exception))
        folder = self.only_folder()
        self.assertEqual(jobs.read_manifest(folder)["state"], "deliver-uncertain")
        with self.assertRaises(esci2.ScanError):
            stack.finish_folder(conf, folder)
        self.assertEqual(len(self.delivered()), 1)

    def test_timeout_stops_the_command_and_its_children(self):
        pidfile = os.path.join(self.dir, "child.pid")
        conf = dict(self.command("sleep 60 &\necho $! > %s\nwait\n" % pidfile), OUTPUT_CMD_TIMEOUT="1")
        with mock.patch.object(stack, "STOP_WAIT", 1), self.assertRaises(esci2.ScanError) as caught:
            self.scan(sheets(1), conf=conf)
        self.assertEqual(caught.exception.kind, "deliver-uncertain")
        with open(pidfile) as f:
            child = int(f.read())
        for _ in range(50):
            try:
                os.kill(child, 0)
            except ProcessLookupError:
                break
            time.sleep(0.1)
        else:
            self.fail("the command's child is still running")
        folder = self.only_folder()
        self.assertEqual(jobs.read_manifest(folder)["state"], "deliver-uncertain")
        self.assertIn("--redeliver", self.lines[-1][1])
        self.assertNotIn("SECRET", self.logged())
        # not delivered again by accident; on purpose with --redeliver
        with self.assertRaises(esci2.ScanError):
            stack.finish_folder(self.command('mv "$3" %s/\n' % self.out), folder)
        stack.finish_folder(self.command('mv "$3" %s/\n' % self.out), folder, redeliver=True)
        self.assertEqual(len(self.delivered()), 1)

    def test_ctrl_c_while_the_command_runs_is_not_delivered_again_by_accident(self):
        # the command has taken the PDF and is not done yet when somebody presses Ctrl-C
        taken = os.path.join(self.dir, "taken")
        conf = self.command('cp "$3" %s/ && : > %s\nsleep 60\n' % (self.out, taken))

        class Interrupted(subprocess.Popen):
            def wait(self, timeout=None):
                if not self.interrupted:
                    type(self).interrupted = True
                    while not os.path.exists(taken):
                        time.sleep(0.02)
                    raise KeyboardInterrupt
                return super().wait(timeout)
            interrupted = False
        with mock.patch.object(stack.subprocess, "Popen", Interrupted), self.assertRaises(KeyboardInterrupt):
            self.scan(sheets(1), conf=conf)
        folder = self.only_folder()
        self.assertEqual(jobs.read_manifest(folder)["state"], "deliver-uncertain")
        self.assertIn("--redeliver", self.lines[-1][1])
        again = self.command('cp "$3" %s/second.pdf\n' % self.out)
        with self.assertRaises(esci2.ScanError):
            stack.finish_folder(again, folder)
        self.assertNotIn("second.pdf", self.delivered())
        stack.finish_folder(again, folder, redeliver=True)
        self.assertIn("second.pdf", self.delivered())

    def test_ctrl_c_before_the_command_starts_can_simply_be_finished(self):
        conf = self.command('mv "$3" %s/\n' % self.out)
        with mock.patch.object(stack, "write_pdf", side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):
            self.scan(sheets(1), conf=conf)
        folder = self.only_folder()
        self.assertEqual(jobs.read_manifest(folder)["state"], "finish-failed")
        stack.finish_folder(conf, folder)
        self.assertEqual(len(self.delivered()), 1)

    def test_a_later_job_is_not_held_up_by_a_failed_one(self):
        with self.assertRaises(esci2.ScanError):
            self.scan(sheets(1), conf=self.command("exit 1\n"))
        self.scan(sheets(1))
        self.assertEqual(len(self.delivered()), 1)


class Recovery(Quiet):
    """`adf-autoscan finish`: what it may and may not touch."""

    def test_job_folder_is_finished_with_its_own_settings(self):
        folder = self.scanned_job()
        changed = dict(self.conf, DPI="300")                               # changed since the scan
        name, _, sides, kept, note = stack.finish_folder(changed, folder)
        with open(os.path.join(self.out, name), "rb") as f:
            self.assertIn(b"/MediaBox [0 0 102.00 132.00]", f.read())     # 850 x 1100 px at 600 dpi
        self.assertEqual((sides, kept, note), (2, 2, ""))
        self.assertFalse(os.path.exists(folder))

    def test_command_line_overrides_the_manifest(self):
        folder = self.scanned_job()
        name, _, _, _, _ = stack.finish_folder(self.conf, folder, dpi=300, name="override")
        self.assertTrue(name.endswith("_override.pdf"))
        with open(os.path.join(self.out, name), "rb") as f:
            self.assertIn(b"/MediaBox [0 0 204.00 264.00]", f.read())

    def test_failed_scan_can_be_finished(self):
        folder = self.failed_scan()
        _, _, sides, kept, _ = stack.finish_folder(self.conf, folder)
        self.assertEqual((sides, kept), (2, 2))
        self.assertFalse(os.path.exists(folder))

    def test_unrelated_file_stops_the_removal_not_the_delivery(self):
        folder = self.scanned_job()
        with open(os.path.join(folder, "notes.txt"), "w") as f:
            f.write("mine")
        stack.finish_folder(self.conf, folder)
        self.assertEqual(len(self.delivered()), 1)
        with open(os.path.join(folder, "notes.txt")) as f:
            self.assertEqual(f.read(), "mine")
        self.assertIn("kind=cleanup result=failed", self.lines[-2][1])
        self.assertEqual(jobs.read_manifest(folder)["state"], "delivered")
        self.assertTrue(os.path.exists(os.path.join(folder, "s0001A.jpg")))   # nothing removed at all
        with self.assertRaises(esci2.ScanError):                       # and it is not delivered twice
            stack.finish_folder(self.conf, folder)

    def test_any_other_folder_is_only_read(self):
        # the case of the review: a folder of the user's with a side and an unrelated file in it
        mine = os.path.join(self.dir, "my-folder")
        os.mkdir(mine)
        for name, data in (("s0001A.jpg", J()), ("s0001B.jpg", b"\xff\xd8 cut off"), ("notes.txt", b"keep me")):
            with open(os.path.join(mine, name), "wb") as f:
                f.write(data)

        def contents():
            def read(n):
                with open(os.path.join(mine, n), "rb") as f:
                    return f.read()
            return {n: read(n) for n in os.listdir(mine)}
        before = contents()
        _, _, sides, kept, note = stack.finish_folder(self.conf, mine)
        self.assertEqual((sides, kept), (1, 1))
        self.assertIn("incomplete sides not used: s0001B.jpg", note)
        self.assertIn("left in place", note)
        self.assertEqual(contents(), before)
        self.assertEqual(os.listdir(self.work), [])                    # its temporary job is gone

    def test_failed_delivery_of_another_folder_leaves_it_too(self):
        mine = os.path.join(self.dir, "my-folder")
        os.mkdir(mine)
        with open(os.path.join(mine, "s0001A.jpg"), "wb") as f:
            f.write(J())
        with mock.patch.object(stack, "write_pdf", side_effect=OSError(errno.EIO, "I/O error")):
            with self.assertRaises(OSError):
                stack.finish_folder(self.conf, mine)
        self.assertEqual(os.listdir(mine), ["s0001A.jpg"])
        self.assertEqual(os.listdir(self.work), [])
        self.assertIn("workdir=" + mine, self.lines[-1][1])

    def test_folder_from_an_earlier_version(self):
        old = os.path.join(self.work, "scan-20251201-101010.ab12cd")
        os.makedirs(old)
        for name in ("s0001A.jpg", "s0001B.jpg"):
            with open(os.path.join(old, name), "wb") as f:
                f.write(J())
        open(os.path.join(old, jobs.FAILED_MARK), "w").close()
        _, _, _, _, note = stack.finish_folder(self.conf, old, dpi=300)
        self.assertEqual(len(self.delivered()), 1)
        self.assertIn("left in place", note)
        self.assertEqual(sorted(os.listdir(old)), [jobs.FAILED_MARK, "s0001A.jpg", "s0001B.jpg"])

    def test_bad_manifests_mean_read_only(self):
        for content in ("{", "[]", '{"schema": 1}', '{"schema": 99}'):
            folder = self.scanned_job()
            with open(os.path.join(folder, "job.json"), "w") as f:
                f.write(content)
            _, _, _, _, note = stack.finish_folder(self.conf, folder)
            self.assertIn("manifest not used", note)
            self.assertTrue(os.path.exists(os.path.join(folder, "s0001A.jpg")), content)
        missing = self.scanned_job()
        os.remove(os.path.join(missing, "job.json"))
        _, _, _, _, note = stack.finish_folder(self.conf, missing)
        self.assertIn("no job.json", note)
        self.assertTrue(os.path.exists(os.path.join(missing, "s0001A.jpg")))

    def test_manifest_of_another_folder_is_refused(self):
        folder = self.scanned_job()
        other = self.scanned_job()
        shutil.copy(os.path.join(other, "job.json"), os.path.join(folder, "job.json"))    # id is not its own
        with self.assertRaises(jobs.JobError):
            jobs.read_manifest(folder)
        with self.assertRaises(jobs.JobError):
            jobs.remove_folder(folder, self.work) or jobs.open_job(folder, self.work)

    def test_manifest_cannot_point_elsewhere(self):
        folder = self.scanned_job()
        victim = os.path.join(self.dir, "victim")
        os.mkdir(victim)
        with open(os.path.join(victim, "s0001A.jpg"), "wb") as f:
            f.write(J())
        m = jobs.read_manifest(folder)
        for sides in (["../victim/s0001A.jpg"], ["/etc/passwd"]):
            with open(os.path.join(folder, "job.json"), "w") as f:
                f.write(jobs.json.dumps(dict(m, sides=sides)))
            with self.assertRaises(jobs.JobError):
                jobs.read_manifest(folder)
        self.assertTrue(os.path.exists(os.path.join(victim, "s0001A.jpg")))

    def test_folder_outside_workdir_is_never_removed(self):
        folder = self.scanned_job()
        moved = os.path.join(self.dir, os.path.basename(folder))           # a job folder, elsewhere
        shutil.move(folder, moved)
        with self.assertRaises(jobs.JobError):
            jobs.remove_folder(moved, self.work)
        _, _, _, _, note = stack.finish_folder(self.conf, moved)
        self.assertIn("left in place", note)
        self.assertTrue(os.path.exists(os.path.join(moved, "s0001A.jpg")))
        with self.assertRaises(jobs.JobError):
            jobs.remove_folder(os.path.join(self.work, "..", "out"), self.work)

    def test_symlinks_are_refused(self):
        folder = self.scanned_job()
        link = os.path.join(self.dir, "link")
        os.symlink(folder, link)
        for target in (link, link + "/"):
            with self.assertRaises(esci2.ScanError):
                stack.finish_folder(self.conf, target)
        # a side that is a symlink is not read
        mine = os.path.join(self.dir, "mine")
        os.mkdir(mine)
        os.symlink(os.path.join(folder, "s0001A.jpg"), os.path.join(mine, "s0001A.jpg"))
        with self.assertRaises(esci2.ScanError):
            stack.finish_folder(self.conf, mine)
        # a symlink inside a job folder stops its removal
        os.symlink("/etc/hostname", os.path.join(folder, "s0009A.jpg"))
        with self.assertRaises(jobs.JobError):
            jobs.remove_folder(folder, self.work)
        self.assertTrue(os.path.exists(os.path.join(folder, "s0001A.jpg")))

    def test_symlinked_job_folder_is_not_a_job(self):
        folder = self.scanned_job()
        elsewhere = os.path.join(self.dir, "elsewhere")
        shutil.move(folder, elsewhere)
        os.symlink(elsewhere, folder)                                  # WORKDIR/scan-... -> elsewhere
        with self.assertRaises(jobs.JobError):
            jobs.remove_folder(folder, self.work)
        self.assertTrue(os.path.isdir(elsewhere))

    def test_job_in_use_is_refused(self):
        fakeusb.install(fakeusb.FakeScanner(sheets=sheets(1)))
        job = stack.scan_sheets(self.conf, {})                       # still locked, as while finishing
        with self.assertRaises(esci2.ScanError) as caught:
            stack.finish_folder(self.conf, job.folder)
        self.assertEqual(caught.exception.kind, "busy")
        self.assertEqual(self.prune_after(dict(self.conf, KEEP_FAILED_DAYS="1"), 100), 0)
        job.release()
        self.assertTrue(os.path.exists(os.path.join(job.folder, "s0001A.jpg")))

    def test_delivering_or_uncertain_jobs_are_not_redelivered_by_accident(self):
        folder = self.scanned_job()
        job = jobs.open_job(folder, self.work)
        job.save(state="delivering")                                 # the process died while delivering
        job.release()
        with self.assertRaises(esci2.ScanError) as caught:
            stack.finish_folder(self.conf, folder)
        self.assertIn("--redeliver", str(caught.exception))
        self.assertEqual(self.delivered(), [])
        stack.finish_folder(self.conf, folder, redeliver=True)
        self.assertEqual(len(self.delivered()), 1)

    def test_folder_without_sides_is_refused(self):
        with self.assertRaises(esci2.ScanError):
            stack.finish_folder(self.conf, self.dir)

    def test_crash_while_scanning(self):
        folder = self.scanned_job()
        job = jobs.open_job(folder, self.work)
        job.save(state="scanning", sides=[])
        job.release()
        with open(os.path.join(folder, "s0002A.jpg"), "wb") as f:
            f.write(b"\xff\xd8 cut off by the power cut")
        _, _, sides, _, note = stack.finish_folder(self.conf, folder)
        self.assertEqual(sides, 2)
        self.assertIn("s0002A.jpg", note)


class PowerCut(Quiet):
    """What is on the disk itself when the power goes off. Until it is synced, a file that was
    written can come back empty or cut short, and a new or changed name can be gone."""

    def setUp(self):
        super().setUp()
        self.events = []            # the names synced, and what else a test adds
        real_pdf, real_link = stack.write_pdf, os.link

        def fsync(fd):
            self.events.append(os.path.basename(os.readlink("/proc/self/fd/%d" % fd)))

        def write_pdf(*args):
            self.events.append("(pdf)")
            real_pdf(*args)

        def link(src, dst):
            self.events.append("(link)")
            real_link(src, dst)
        for target, new in (("os.fsync", fsync), ("os.link", link), ("adf_autoscan.stack.write_pdf", write_pdf)):
            p = mock.patch(target, new)
            p.start()
            self.addCleanup(p.stop)

    def scan_only(self, side=J()):
        fakeusb.install(fakeusb.FakeScanner(sheets=[(side, side), (side, side)]))
        return stack.scan_sheets(self.conf, {})

    def test_sides_are_on_the_disk_before_the_pdf_is_made(self):
        job = self.scan_only()
        self.assertNotIn("s0001A.jpg", self.events)              # the next stack never waits for the disk
        stack.finish(self.conf, job)
        before = self.events[:self.events.index("(pdf)")]
        for name in ("s0001A.jpg", "s0001B.jpg", "s0002A.jpg", "s0002B.jpg", os.path.basename(job.folder), "work"):
            self.assertIn(name, before)

    def test_the_removal_of_the_feeding_mark_is_on_the_disk(self):
        """Otherwise a power cut brings it back, and the service holds a whole new stack."""
        os.makedirs(self.work)
        jobs.mark_feeding(self.work)
        self.assertTrue(jobs.clear_feeding(self.work))
        self.assertEqual(self.events, ["work"])

    def test_sides_of_a_failed_scan_are_on_the_disk_too(self):
        self.failed_scan()
        self.assertIn("s0001A.jpg", self.events)
        self.assertIn("s0001B.jpg", self.events)

    def test_an_unsynced_side_does_not_stop_the_pdf(self):
        job = self.scan_only()
        with mock.patch("os.fsync", side_effect=[OSError(errno.EIO, "I/O error")] + [None] * 50):
            stack.finish(self.conf, job)
        self.assertEqual(self.pdf_pages(self.delivered()[0]), 4)
        self.assertIn("kind=sync result=failed", self.lines[0][1])

    def test_a_command_starts_only_when_that_is_on_record(self):
        """The new state is a rename, and that needs a sync of its own. Without it the manifest says
        'scanned' after a power cut, and the PDF is delivered a second time."""
        def command(conf, pdf):
            self.assertEqual(jobs.read_manifest(job.folder)["state"], "delivering")
            self.assertEqual(self.events[-2:], ["job.json.tmp", os.path.basename(job.folder)])
            return "deliver"
        job = self.scan_only()
        with mock.patch.object(stack, "_run_output_cmd", command):
            stack.finish(dict(self.conf, OUTPUT_CMD="deliver"), job)

    def test_the_name_in_output_dir_is_on_the_disk_before_the_sides_go(self):
        job = self.scan_only()
        real = jobs.remove_folder

        def remove_folder(*args):
            self.assertEqual(self.events[-2:], ["(link)", "out"])
            real(*args)
        with mock.patch.object(jobs, "remove_folder", remove_folder):
            stack.finish(self.conf, job)
        self.assertEqual(os.listdir(self.work), [])

    def test_sides_cut_short_are_left_out_and_named(self):
        side = J()[:-2] + b"\0" * 500 + J()[-2:]                  # room for a cut after the header
        for size in (0, 300):
            job = self.scan_only(side)
            job.release()
            os.truncate(os.path.join(job.folder, "s0002A.jpg"), size)
            os.remove(os.path.join(job.folder, "s0002B.jpg"))
            name, _, sides, kept, note = stack.finish_folder(self.conf, job.folder)
            self.assertEqual((sides, kept, self.pdf_pages(name)), (2, 2, 2), size)
            self.assertEqual(note, "incomplete sides not used: s0002A.jpg s0002B.jpg", size)

    def test_a_stack_with_no_whole_side_left_is_refused_and_kept(self):
        job = self.scan_only()
        job.release()
        for name in job.data["sides"]:
            os.truncate(os.path.join(job.folder, name), 0)
        with self.assertRaises(esci2.ScanError) as caught:
            stack.finish_folder(self.conf, job.folder)
        self.assertIn("no complete scanned sides", str(caught.exception))
        self.assertEqual(jobs.read_manifest(job.folder)["state"], "scanned")


class Prune(Quiet):
    def make_failed(self, age_days):
        folder = self.failed_scan()
        self.age(folder, age_days)
        return folder

    def test_only_old_failed_scans_go(self):
        old = self.make_failed(10)
        new = self.make_failed(1)
        waiting = self.scanned_job()                                    # scanned, not delivered: never
        self.age(waiting, 30)
        self.assertEqual(jobs.prune(dict(self.conf, KEEP_FAILED_DAYS="0")), 0)
        self.assertEqual(jobs.prune(self.conf), 1)
        self.assertEqual(sorted(os.listdir(self.work)), sorted(os.path.basename(f) for f in (new, waiting)))
        self.assertFalse(os.path.exists(old))
        self.assertIn(("info", "kind=prune removed=1 keep_failed_days=7 keep_originals_days=0"), self.lines)

    def test_folders_from_an_earlier_version(self):
        os.makedirs(self.work)
        for name, mark, extra in (("scan-20250101-000000.aaaaaa", True, None),
                                  ("scan-20250101-000001.bbbbbb", False, None),
                                  ("scan-20250101-000002.cccccc", True, "notes.txt"),
                                  ("other-20250101-000003", True, None)):
            folder = os.path.join(self.work, name)
            os.mkdir(folder)
            with open(os.path.join(folder, "s0001A.jpg"), "wb") as f:
                f.write(J())
            if extra:
                open(os.path.join(folder, extra), "w").close()
            if mark:
                open(os.path.join(folder, jobs.FAILED_MARK), "w").close()
                os.utime(os.path.join(folder, jobs.FAILED_MARK), (0, 0))
        self.assertEqual(jobs.prune(self.conf), 1)
        self.assertEqual(sorted(os.listdir(self.work)), ["other-20250101-000003", "scan-20250101-000001.bbbbbb",
                                                         "scan-20250101-000002.cccccc"])
        self.assertTrue(any("kind=prune result=failed" in line and "notes.txt" in line for _, line in self.lines))
        self.assertEqual(sorted(os.listdir(os.path.join(self.work, "scan-20250101-000002.cccccc"))),
                         [jobs.FAILED_MARK, "job.lock", "notes.txt", "s0001A.jpg"])

    def test_setting_the_clock_does_not_age_a_failed_scan(self):
        """A Raspberry Pi that was off for a month starts with the time of a month ago; a scan fails, and
        then the clock is set."""
        folder = self.failed_scan()
        self.assertEqual(self.prune_after(self.conf, 0.01, clock=30), 0)
        self.assertTrue(os.path.exists(os.path.join(folder, "s0001A.jpg")))
        # the next day, after another boot: the time of the file was put right
        self.assertEqual(self.prune_after(self.conf, 1, clock=30, boot="the next"), 0)
        self.assertEqual(self.prune_after(self.conf, 6.9, clock=30, boot="the next"), 0)
        self.assertEqual(self.prune_after(self.conf, 7.1, clock=30, boot="the next"), 1)

    def test_a_number_of_days_that_is_none_removes_nothing(self):
        self.make_failed(1000)
        self.assertEqual(jobs.prune(dict(self.conf, KEEP_FAILED_DAYS="nan")), 0)

    def test_seven_days_in_one_boot(self):
        self.failed_scan()
        self.assertEqual(self.prune_after(self.conf, 6.9), 0)
        self.assertEqual(self.prune_after(self.conf, 7.1, clock=-30), 1)

    def test_a_manifest_without_the_uptime_goes_by_its_date(self):          # up to 0.2.1
        for boot in (None, {"id": jobs.boot_clock()[0]}, "x"):
            folder = self.failed_scan()
            with open(os.path.join(folder, "job.json")) as f:
                data = json.load(f)
            with open(os.path.join(folder, "job.json"), "w") as f:
                json.dump(dict(data, boot=boot), f)
            self.assertEqual((self.prune_after(self.conf, 6), self.prune_after(self.conf, 8)), (0, 1), boot)

    def test_untrusted_manifest_is_left_alone(self):
        folder = self.make_failed(10)
        with open(os.path.join(folder, "job.json"), "w") as f:
            f.write("{")
        os.utime(os.path.join(folder, "job.json"), (0, 0))
        self.assertEqual(jobs.prune(self.conf), 0)
        self.assertTrue(os.path.exists(os.path.join(folder, "s0001A.jpg")))


class KeepOriginals(Quiet):
    def test_originals_kept_then_pruned(self):
        conf = dict(self.conf, KEEP_ORIGINALS_DAYS="2")
        self.scan(sheets(1), conf=conf)
        kept_root = os.path.join(self.work, jobs.KEPT)
        kept, = os.listdir(kept_root)
        folder = os.path.join(kept_root, kept)
        self.assertEqual(sorted(os.listdir(folder)), ["job.json", "job.lock", "s0001A.jpg", "s0001B.jpg"])
        self.assertEqual(jobs.read_manifest(folder)["state"], "delivered")
        self.assertEqual(jobs.prune(conf), 0)                               # not old yet
        self.assertEqual(self.prune_after(conf, 3), 1)
        self.assertEqual(os.listdir(kept_root), [])

    def test_kept_originals_are_not_delivered_again(self):
        conf = dict(self.conf, KEEP_ORIGINALS_DAYS="2")
        self.scan(sheets(1), conf=conf)
        kept_root = os.path.join(self.work, jobs.KEPT)
        folder = os.path.join(kept_root, os.listdir(kept_root)[0])
        # not in WORKDIR itself, so `finish` only reads it: a new PDF, the kept folder unchanged
        before = sorted(os.listdir(folder))
        _, _, _, _, note = stack.finish_folder(conf, folder)
        self.assertIn("left in place", note)
        self.assertEqual(sorted(os.listdir(folder)), before)

    def test_only_files_of_this_program_are_deleted(self):
        conf = dict(self.conf, KEEP_ORIGINALS_DAYS="2")
        folder = self.scanned_job()
        own = os.path.basename(folder).replace("scan-", "scan_")
        others = ["my-notes.pdf", own + "_signed.pdf", "scan_20260101-120000-abcdef.pdf", "old.partial", "x.trim.jpg"]
        for name in others:
            open(os.path.join(folder, name), "w").close()
        for name in (own + ".pdf", "s0001A.trim.jpg", "s0002A.jpg.partial"):       # what it does leave
            open(os.path.join(folder, name), "w").close()
        stack.finish_folder(conf, folder)
        self.assertEqual(len(self.delivered()), 1)
        kept = os.path.join(self.work, jobs.KEPT, os.path.basename(folder))
        self.assertEqual(sorted(os.listdir(kept)), sorted(others + ["job.json", "job.lock", "s0001A.jpg", "s0001B.jpg"]))

    def test_a_folder_with_another_pdf_is_never_removed(self):
        for name in ("scan_20260101-120000-abcdef.pdf", "%s_signed.pdf"):
            folder = self.scanned_job()
            path = os.path.join(folder, name.replace("%s", os.path.basename(folder).replace("scan-", "scan_")))
            open(path, "w").close()
            stack.finish_folder(self.conf, folder)
            self.assertTrue(os.path.exists(path), name)
            self.assertIn("kind=cleanup result=failed", " ".join(t for _, t in self.lines))
            self.assertEqual(jobs.read_manifest(folder)["state"], "delivered")

    def test_the_pdf_of_no_output_goes_also_under_a_new_name(self):
        for conf in (self.conf, dict(self.conf, KEEP_ORIGINALS_DAYS="2")):
            self.scan(sheets(1), opts={"name": "tax", "output": False})
            folder = self.only_folder()
            stack.finish_folder(conf, folder, name="house")
            self.assertEqual(self.folders(), [])
        kept = os.path.join(self.work, jobs.KEPT, os.path.basename(folder))
        self.assertEqual(sorted(os.listdir(kept)), ["job.json", "job.lock", "s0001A.jpg", "s0001B.jpg"])

    def test_kept_folders_are_separate_from_failed_and_waiting_ones(self):
        conf = dict(self.conf, KEEP_ORIGINALS_DAYS="2", KEEP_FAILED_DAYS="1")
        failed = self.failed_scan()
        waiting = self.scanned_job()
        self.scan(sheets(1), conf=conf)
        # 3 days later the failed scan and the kept originals go; the stack never delivered stays
        self.assertEqual(self.prune_after(conf, 3), 2)
        self.assertFalse(os.path.exists(failed))
        self.assertTrue(os.path.exists(os.path.join(waiting, "s0001A.jpg")))

    def test_off_by_default(self):
        self.scan(sheets(1))
        self.assertEqual(os.listdir(self.work), [])


class Watch(Quiet):
    """The feeder watch with the probe and the scan replaced by a script of what the feeder shows."""

    PAPER, EMPTY = (esci2.PAPER, "paper in the feeder"), (esci2.EMPTY, "feeder empty")

    def watcher(self, probes, scan_result=None, backlog=None):
        self.scans = 0
        probes = iter(probes)
        self.finished = []

        def scan(conf, opts):
            self.scans += 1
            if scan_result:
                raise scan_result
            return "stack %d" % self.scans
        for target, name, replacement in ((daemon.esci2, "probe", lambda conf: next(probes)),
                                          (daemon.stack, "scan_sheets", scan)):
            p = mock.patch.object(target, name, replacement)
            p.start()
            self.addCleanup(p.stop)
        return daemon.Watcher(self.conf, sleep=lambda seconds: None, finish=self.finished.append, backlog=backlog)

    def test_stack_is_scanned_once(self):
        w = self.watcher([self.EMPTY, self.PAPER, self.PAPER, self.EMPTY, self.EMPTY])
        w.check()                    # empty
        w.check()                    # paper, still paper after settling: scan, then empty
        w.check()
        self.assertEqual(self.scans, 1)
        self.assertEqual(self.finished, ["stack 1"])
        self.assertEqual([text for _, text in self.lines], ["kind=state state=empty text='feeder empty'"])
        self.assertEqual(w.poll_seconds(5.0), 5.0)

    def test_next_stack_put_in_during_the_scan_follows_at_once(self):
        w = self.watcher([self.PAPER, self.PAPER, self.PAPER,        # scan 1; paper again right after
                          self.PAPER, self.EMPTY])                   # still there after settling: scan 2
        w.check()
        self.assertEqual(self.scans, 2)

    def test_paper_taken_out_while_settling(self):
        w = self.watcher([self.PAPER, self.EMPTY])
        w.check()
        self.assertEqual(self.scans, 0)

    def test_after_a_jam_nothing_is_scanned_until_the_feeder_was_empty(self):
        jam = esci2.ScanError("jam", "paper jam")
        w = self.watcher([self.PAPER, self.PAPER, (esci2.ERROR, "paper jam"),     # scan fails
                          self.PAPER, self.PAPER,                                 # the rest of the stack: hold
                          self.EMPTY,                                             # taken out
                          self.PAPER, self.PAPER, self.EMPTY], scan_result=jam)   # put in again: scan
        w.check()
        self.assertEqual((self.scans, w.wait_empty), (1, True))
        self.assertIn(("warn", "kind=wait reason=jam text='paper jam' "
                               "todo='take all paper out, then put the stack back in'"), self.lines)
        self.assertEqual(w.poll_seconds(5.0), 1.0)                 # looks more often while holding
        w.check()
        w.check()
        self.assertEqual(self.scans, 1)
        self.assertRegex(w.alive_line(), r"^kind=alive state=paper waiting_for_empty=yes hold=no pending=0 "
                                         r"free_mb=\S+$")
        w.check()
        self.assertFalse(w.wait_empty)
        self.assertIn("kind=wait result=cleared", [text.split(" text=")[0] for _, text in self.lines])
        w.check()
        self.assertEqual(self.scans, 2)

    def test_an_exception_in_a_scan_does_not_stop_the_service(self):
        w = self.watcher([self.PAPER, self.PAPER, self.PAPER], scan_result=RuntimeError("boom"))
        w.check()
        self.assertTrue(w.wait_empty)
        self.assertEqual(self.lines[0][0], "crit")

    def test_busy_lock_is_no_state(self):
        w = self.watcher([self.EMPTY])
        with lock.scan_lock(self.conf["LOCK_FILE"]):
            w.check()                # somebody else is scanning: no probe, no log line
        self.assertEqual(self.lines, [])

    def test_full_queue_holds_without_the_lock_and_resumes(self):
        backlog = [(2, 0)]
        w = self.watcher([self.PAPER, self.PAPER, self.EMPTY], backlog=lambda: backlog[0])
        w.check()
        self.assertEqual(self.scans, 0)
        self.assertIn("kind=hold reason=queue-full pending=2", self.lines[-1][1])
        self.assertIn("hold=queue-full pending=2", w.alive_line())
        with lock.scan_lock(self.conf["LOCK_FILE"]):          # the lock is free while holding
            pass
        w.check()
        self.assertEqual(len([1 for _, text in self.lines if "kind=hold" in text]), 1)   # logged once
        backlog[0] = (1, 0)
        w.check()
        self.assertEqual(self.scans, 1)
        self.assertTrue(any("kind=hold result=cleared" in text for _, text in self.lines))

    def test_queue_filling_up_stops_back_to_back_scans(self):
        backlog = [(1, 0)]
        w = self.watcher([self.PAPER, self.PAPER, self.PAPER, self.PAPER, self.EMPTY], backlog=lambda: backlog[0])

        def finish(job):
            self.finished.append(job)
            backlog[0] = (2, 0)
        w.finish = finish
        w.check()
        self.assertEqual(self.scans, 1)                       # the next stack waits for room

    def test_low_space_holds(self):
        w = self.watcher([self.PAPER, self.PAPER, self.EMPTY], backlog=lambda: (1, 300 * 1000000))
        w.conf = dict(self.conf, MIN_FREE_MB="500")
        with mock.patch.object(jobs, "free_mb", return_value=700):    # 700 - 300 waiting < 500
            w.check()
        self.assertEqual(self.scans, 0)
        self.assertEqual(self.lines[-1][0], "warn")
        self.assertIn("kind=hold reason=low-space", self.lines[-1][1])
        with mock.patch.object(jobs, "free_mb", return_value=900):
            w.check()
        self.assertEqual(self.scans, 1)


    def test_taking_the_paper_out_counts_while_the_disk_is_low(self):
        """A scan stopped for space holds for both reasons. Whoever takes the stack out, makes room
        and puts it back in has done what the log asks for."""
        feeder, free = [self.PAPER], [700]
        w = self.watcher(iter(lambda: feeder[0], None), scan_result=esci2.ScanError("space", "scan stopped"))
        w.conf = dict(self.conf, MIN_FREE_MB="500")
        with mock.patch.object(jobs, "free_mb", lambda path: free[0]):
            w.check()
            self.assertEqual((self.scans, w.wait_empty), (1, True))
            free[0], feeder[0] = 100, self.EMPTY
            w.check()
            free[0], feeder[0] = 900, self.PAPER
            w.check()
        self.assertEqual(self.scans, 2)


class NothingFed(Quiet):
    """The scan fails between the look at the feeder and the first sheet. The stack is as it was put
    in: it is scanned when the reason is gone, and nobody has to take it out first."""

    def watcher(self, device):
        fakeusb.install(device)
        return daemon.Watcher(self.conf, sleep=lambda seconds: None)

    def assert_scanned(self, watcher, pages=4):
        watcher.check()
        self.assertEqual([self.pdf_pages(name) for name in self.delivered()], [pages])
        self.assertEqual(os.listdir(self.work), [])
        self.assertNotIn("kind=wait", " ".join(text for _, text in self.lines))

    def test_another_program_had_the_scanner_for_a_moment(self):
        w = self.watcher(fakeusb.FakeScanner(sheets=sheets(2), claimable=[True, True, False]))
        w.check()                                               # two looks, then the scan is refused
        self.assertEqual(self.delivered(), [])
        self.assert_scanned(w)
        self.assertIn("kind=scan result=failed reason=busy", self.lines[0][1])
        self.assertIn("kind=retry reason=busy", self.lines[1][1])

    def test_the_cover_was_open_for_a_moment(self):
        w = self.watcher(fakeusb.FakeScanner(sheets=sheets(2), status=[b"", b"", b"#ERRADF OPN ", b"#ERRADF OPN "]))
        w.check()
        w.check()                                               # still open
        last = self.lines[-1][1]
        self.assert_scanned(w)
        self.assertIn("kind=state state=cover-open", last)

    def test_the_scanner_was_switched_off_and_on(self):
        for gone_at in (("claim", 3), (b"STAT", 3), (b"PARA", 1)):
            shutil.rmtree(self.out)
            os.mkdir(self.out)
            w = self.watcher(fakeusb.FakeScanner(sheets=sheets(2), gone_at=gone_at))
            w.check()
            w.check()
            last = self.lines[-1][1]
            fakeusb.install(fakeusb.FakeScanner(sheets=sheets(2)))
            self.assert_scanned(w)
            self.assertIn("kind=state state=absent", last, gone_at)

    def test_gone_once_a_sheet_may_have_moved_is_a_failed_scan(self):
        w = self.watcher(fakeusb.FakeScanner(sheets=sheets(2), gone_at=(b"TRDT", 1)))
        w.check()
        self.assertTrue(w.wait_empty)

    def test_not_for_ever(self):
        """A scanner that says 'paper' and then refuses every scan is not tried again and again."""
        w = self.watcher(fakeusb.FakeScanner(sheets=sheets(2), claimable=[True, True, False] * 3))
        for waiting in (False, False, True):
            w.check()
            self.assertEqual(w.wait_empty, waiting)
        self.assertIn("kind=wait reason=busy", self.lines[-1][1])


class HalfFed(Quiet):
    """A scan stopped part way leaves the rest of its stack in the feeder. Scanned like that, the rest
    is delivered as a document that looks complete and has its first pages missing."""

    JAM = (1, b"ADF PJ  ")
    # a scan by another process, dead at its third side: a power cut, or the kernel out of memory
    CUT_OFF = """if True:
        import os, signal, sys
        from adf_autoscan import config, jobs, stack
        from tests import fakeusb
        asked = []

        def free_mb(path):              # asked at the start, and then before each side
            asked.append(path)
            if len(asked) == 4:
                os.kill(os.getpid(), signal.SIGKILL)
            return 1000
        jobs.free_mb = free_mb
        side = fakeusb.tiny_jpeg()
        fakeusb.install(fakeusb.FakeScanner(sheets=[(side, side)] * 4))
        stack.scan_sheets(dict(config.DEFAULTS, WORKDIR=sys.argv[1], MIN_FREE_MB="1"), {})
        """

    def service(self, **conf):
        """The watcher of a service that has just been started."""
        return daemon.Watcher(dict(self.conf, **conf), sleep=lambda seconds: None)

    def jammed(self):
        """A scanner after a jam in sheet 2 of 4: two sheets are still in the feeder."""
        device = fakeusb.FakeScanner(sheets=sheets(4), fail_at=self.JAM)
        fakeusb.install(device)
        return device

    def assert_waits(self, service, device):
        """The service scans nothing of what is left in the feeder of `device`, and then the whole
        stack, once that has been taken out and put back in."""
        fakeusb.install(device)
        device.fail_at = None
        service.check()
        service.check()
        self.assertEqual((len(device.sheets), self.delivered()), (2, []))
        self.assertEqual([t for _, t in self.lines if t.startswith("kind=wait")][-1].split(" text=")[0],
                         "kind=wait reason=interrupted")
        self.assertIn("waiting_for_empty=yes", service.alive_line())
        fakeusb.install(fakeusb.FakeScanner())
        service.check()
        self.assert_scans_the_whole_stack(service)

    def assert_scans_the_whole_stack(self, service):
        fakeusb.install(fakeusb.FakeScanner(sheets=sheets(4)))
        service.check()
        self.assertEqual([self.pdf_pages(name) for name in self.delivered()], [8])

    def test_a_restart_after_a_jam(self):
        device = self.jammed()
        service = self.service()
        service.check()
        self.assertTrue(service.wait_empty)
        self.assert_waits(self.service(), device)

    def test_a_scan_cut_off_by_a_power_cut(self):
        done = subprocess.run([sys.executable, "-c", self.CUT_OFF, self.work], cwd=ROOT)
        self.assertEqual(done.returncode, -signal.SIGKILL)
        self.assertEqual(jobs.read_manifest(self.only_folder())["state"], "scanning")
        self.assert_waits(self.service(), fakeusb.FakeScanner(sheets=sheets(2)))

    def test_a_jam_in_a_scan_by_hand(self):
        service = self.service()
        fakeusb.install(fakeusb.FakeScanner())
        service.check()
        device = self.jammed()
        with self.assertRaises(esci2.ScanError):
            stack.scan_stack(self.conf, {})
        self.assert_waits(service, device)

    def test_taken_out_before_the_service_is_back(self):
        """Nothing to wait for, whatever else the service holds for when it starts."""
        for free in (1000, 100):
            shutil.rmtree(self.out)
            os.mkdir(self.out)
            self.jammed()
            self.service().check()
            service = self.service(MIN_FREE_MB="500")
            fakeusb.install(fakeusb.FakeScanner())
            self.lines.clear()
            with mock.patch.object(jobs, "free_mb", lambda path: free):
                service.check()
            self.assertNotIn("kind=wait", " ".join(text for _, text in self.lines))
            with mock.patch.object(jobs, "free_mb", lambda path: 1000):
                self.assert_scans_the_whole_stack(service)

    def test_the_rest_can_be_scanned_by_hand(self):
        device = self.jammed()
        service = self.service()
        service.check()
        device.fail_at = None
        stack.scan_stack(self.conf, {})                          # somebody wants just that
        service.check()
        self.assertFalse(service.wait_empty)
        self.assertEqual([self.pdf_pages(name) for name in self.delivered()], [4])

    def test_a_mark_that_cannot_be_removed_does_not_stop_the_service(self):
        os.makedirs(os.path.join(self.work, jobs.FEEDING))       # a folder, which unlink refuses
        service = self.service()
        fakeusb.install(fakeusb.FakeScanner())
        for _ in range(3):
            service.check()
        self.assertEqual([t.split(" text=")[0] for _, t in self.lines if "kind=wait" in t],
                         ["kind=wait result=failed"])            # said once, not at every look
        self.assert_scans_the_whole_stack(service)

    def test_a_refused_scan_by_hand_changes_nothing(self):
        device = self.jammed()
        self.service().check()
        device.claimable = False
        with self.assertRaises(esci2.ScanError):
            stack.scan_stack(self.conf, {})
        device.claimable = True
        self.assert_waits(self.service(), device)


class BrokenOff(Quiet):
    """A scan broken off somewhere: what is kept, whether the next stack is held, and that the lock
    shared with other programs is free again."""

    def service(self, **conf):
        return daemon.Watcher(dict(self.conf, **conf), sleep=lambda seconds: None)

    def marked(self):
        return os.path.lexists(os.path.join(self.work, jobs.FEEDING))

    def logged(self):
        return "\n".join(text for _, text in self.lines)

    def take_the_lock(self):
        """As another program does: refused at once while somebody else has it."""
        fd = os.open(self.conf["LOCK_FILE"], os.O_WRONLY | os.O_CREAT, 0o660)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(fd)

    def test_usb_lost_mid_stack_keeps_whole_sides_and_holds_across_a_restart(self):
        fakeusb.install(fakeusb.FakeScanner(sheets=sheets(4), gone_at=(b"IMG ", 8), block=10))
        service = self.service()
        service.check()
        self.assertTrue(service.wait_empty)
        self.assertTrue(self.marked())
        self.assertEqual(self.delivered(), [])
        folder = self.only_folder()
        data = jobs.read_manifest(folder)
        self.assertEqual(data["state"], "scan-failed")
        names = sorted(os.listdir(folder))
        for name in data["sides"]:                              # nothing that is not whole is listed
            self.assertEqual(os.path.getsize(os.path.join(folder, name)), data["side_bytes"][name])
        self.assertTrue(data["sides"] or any(name.endswith(".partial") for name in names), names)
        self.assertFalse(jobs.in_use(folder))
        # the scanner is back, the rest of the stack still in the feeder, the service restarted
        rest = fakeusb.FakeScanner(sheets=sheets(2))
        fakeusb.install(rest)
        service = self.service()
        service.check()
        service.check()
        self.assertEqual((len(rest.sheets), self.delivered()), (2, []))
        self.assertIn("kind=wait reason=interrupted", self.logged())

    def test_usb_lost_before_the_first_whole_side_leaves_no_folder_but_holds(self):
        fakeusb.install(fakeusb.FakeScanner(sheets=sheets(4), gone_at=(b"IMG ", 1), block=10))
        service = self.service()
        service.check()
        self.assertTrue(service.wait_empty)
        self.assertTrue(self.marked())
        self.assertEqual(self.folders(), [])

    def test_the_kept_sides_are_finished_while_the_service_waits(self):
        device = fakeusb.FakeScanner(sheets=sheets(4), fail_at=(2, b"ADF PJ  "))
        fakeusb.install(device)
        service = self.service()
        service.check()
        self.assertTrue(service.wait_empty)
        self.assertTrue(self.marked())
        stack.finish_folder(self.conf, self.only_folder())
        self.assertEqual([self.pdf_pages(name) for name in self.delivered()], [4])
        self.assertTrue(self.marked())                          # finishing does not end the wait
        device.fail_at = None
        service.check()
        self.assertEqual(len(device.sheets), 1)                 # what is left is not scanned

    def test_disk_full_in_the_middle_of_a_side(self):
        fakeusb.install(fakeusb.FakeScanner(sheets=sheets(3), block=10))
        written = []

        class Full:
            def __init__(self, f):
                self.f = f

            def write(self, data):
                written.append(len(data))
                if len(written) > 8:
                    raise OSError(errno.ENOSPC, "No space left on device")
                return self.f.write(data)

            def close(self):
                self.f.close()

        def full_disk(path, mode="r", *args, **kwargs):
            f = open(path, mode, *args, **kwargs)
            return Full(f) if mode == "wb" and str(path).endswith(".jpg") else f
        service = self.service()
        with mock.patch.object(esci2, "open", full_disk, create=True):
            service.check()
        self.assertTrue(service.wait_empty)
        self.assertTrue(self.marked())
        self.assertIn("reason=space", self.logged())
        folder = self.only_folder()
        data = jobs.read_manifest(folder)
        self.assertEqual(data["state"], "scan-failed")
        for name in data["sides"]:
            self.assertEqual(os.path.getsize(os.path.join(folder, name)), len(J()))
        self.assertTrue(any(name.endswith(".partial") for name in os.listdir(folder)))

    def test_a_mark_alone_holds_even_a_whole_stack(self):
        """A scan killed between the mark and the first sheet: nobody can tell, so it waits."""
        os.makedirs(self.work)
        jobs.mark_feeding(self.work)
        device = fakeusb.FakeScanner(sheets=sheets(2))
        fakeusb.install(device)
        service = self.service()
        service.check()
        self.assertEqual((len(device.sheets), service.wait_empty), (2, True))

    def test_another_program_has_the_lock_while_marked_and_low_on_space(self):
        os.makedirs(self.work)
        jobs.mark_feeding(self.work)
        device = fakeusb.FakeScanner(sheets=sheets(2))
        fakeusb.install(device)
        fd = os.open(self.conf["LOCK_FILE"], os.O_WRONLY | os.O_CREAT, 0o660)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            for free in (1000, 1):
                service = self.service(MIN_FREE_MB="500")
                with mock.patch.object(jobs, "free_mb", lambda path: free):
                    service.check()
                self.assertEqual(device.requests, [])           # the scanner is not touched
                self.assertTrue(self.marked())
        finally:
            os.close(fd)
        self.service().check()
        self.take_the_lock()                                    # not kept between two looks
        self.assertEqual(len(device.sheets), 2)

    def test_the_lock_is_free_after_every_kind_of_failed_scan(self):
        for fake in (dict(fail_at=(1, b"ADF PJ  ")), dict(gone_at=(b"IMG ", 2)), dict(gone_at=(b"TRDT", 1)),
                     dict(claimable=[True, True, False]), dict(gone_at=("release", 3))):
            shutil.rmtree(self.work, ignore_errors=True)
            fakeusb.install(fakeusb.FakeScanner(sheets=sheets(2), **fake))
            self.service().check()
            self.take_the_lock()
            for name in self.folders():
                self.assertFalse(jobs.in_use(os.path.join(self.work, name)), fake)

    def test_gone_at_the_goodbye_delivers_and_does_not_hold(self):
        fakeusb.install(fakeusb.FakeScanner(sheets=sheets(2), gone_at=(b"FIN ", 3)))
        service = self.service()
        service.check()
        self.assertEqual([self.pdf_pages(name) for name in self.delivered()], [4])
        self.assertFalse(self.marked())
        self.assertFalse(service.wait_empty)
        self.assertIn("kind=release result=failed", self.logged())


class Background(Quiet):
    def test_finisher_delivers_in_order_counts_and_survives_a_bad_stack(self):
        made = []
        for count in (1, 2, 3):
            fakeusb.install(fakeusb.FakeScanner(sheets=sheets(count)))
            made.append(stack.scan_sheets(self.conf, {}))
        os.remove(os.path.join(made[1].folder, "s0001A.jpg"))       # this one cannot be finished
        gate = threading.Event()

        def finish(job):
            gate.wait()
            daemon.finish_logged(self.conf, job)
        finisher = daemon.Finisher(self.conf, finish=finish)
        for job in made:
            finisher.put(job)
        count, size = finisher.backlog()
        self.assertEqual(count, 3)
        self.assertGreater(size, 0)
        gate.set()
        finisher.close()                                             # waits until all three are done
        self.assertEqual(finisher.backlog(), (0, 0))
        results = [re.search(r"result=(\w+)", text).group(1) for _, text in self.lines if "kind=scan" in text]
        self.assertEqual(results, ["ok", "failed", "ok"])
        self.assertEqual(len(self.delivered()), 2)
        self.assertEqual(os.listdir(self.work), [os.path.basename(made[1].folder)])   # kept for recovery
        self.assertEqual(jobs.read_manifest(made[1].folder)["state"], "finish-failed")


class Run(Quiet):
    def setUp(self):
        super().setUp()
        for sig in (signal.SIGTERM, signal.SIGINT):
            self.addCleanup(signal.signal, sig, signal.getsignal(sig))

    def test_an_error_outside_a_scan_ends_the_service(self):
        # the lock file cannot be opened: run() must raise (non-zero exit, systemd restarts it) and
        # not hang on the finisher thread
        conf = dict(self.conf, LOCK_FILE=os.path.join(self.dir, "missing", "lock"))
        finishers = []
        real = daemon.Finisher

        def finisher(c):
            finishers.append(real(c))
            return finishers[-1]
        with mock.patch.object(daemon, "Finisher", finisher), \
                mock.patch.object(daemon.esci2, "probe", lambda c: (esci2.EMPTY, "")):
            with self.assertRaises(OSError):
                daemon.run(conf)
        self.assertFalse(finishers[0].thread.is_alive())
        self.assertEqual(self.lines[-1][0], "crit")
        self.assertIn("kind=stop result=failed", self.lines[-1][1])
        start = [text for _, text in self.lines if text.startswith("kind=start")][0]
        self.assertIn("version=%s " % __version__, start)
        self.assertIn(" color_tables=%s " % conf["COLOR_TABLES"], start)

    def test_the_clean_up_also_runs_when_the_clock_was_set(self):
        offset, looks, pruned = [1000.0], [], []

        def probe(conf):
            looks.append(len(pruned))
            if len(looks) == 2:
                offset[0] += 30 * 86400
            if len(looks) == 4:
                os.kill(os.getpid(), signal.SIGTERM)
            return esci2.EMPTY, ""
        with mock.patch.object(daemon.esci2, "probe", probe), \
                mock.patch.object(jobs, "clock_offset", lambda: offset[0]), \
                mock.patch.object(jobs, "prune", pruned.append):
            self.assertEqual(daemon.run(dict(self.conf, POLL="0.5")), 0)
        self.assertEqual(looks, [1, 1, 2, 2])

    def test_service_stops_when_output_is_unusable(self):
        conf = dict(self.conf, OUTPUT_DIR=os.path.join(self.dir, "missing"))
        self.assertEqual(daemon.run(conf), 1)
        self.assertEqual(self.lines[-1][0], "crit")
        self.assertIn("kind=start result=failed", self.lines[-1][1])

    def test_service_stops_on_bad_settings(self):
        self.assertEqual(daemon.run(dict(self.conf, MAX_PENDING="none")), 1)
        self.assertIn("MAX_PENDING", self.lines[-1][1])

    def test_start_lists_what_waits_for_somebody(self):
        self.failed_scan()
        uncertain = self.scanned_job()
        job = jobs.open_job(uncertain, self.work)
        job.save(state="delivering")
        job.release()
        self.lines.clear()
        daemon.log_recoverable(self.conf)
        text = " ".join(t for _, t in self.lines)
        self.assertIn("state=scan-failed", text)
        self.assertIn("state=deliver-uncertain", text)
        self.assertIn("--redeliver", text)

    def test_the_unit_lets_a_running_command_finish(self):
        with open(os.path.join(ROOT, "adf-autoscan.service")) as f:
            unit = f.read().splitlines()
        self.assertIn("KillMode=mixed", unit)       # the default stops OUTPUT_CMD along with the service
        self.assertIn("TimeoutStopSec=30min", unit)

    def test_a_stack_left_by_a_crash_is_named_and_waits(self):
        folder = self.scanned_job()

        def probe(conf):
            os.kill(os.getpid(), signal.SIGTERM)
            return esci2.EMPTY, ""
        with mock.patch.object(daemon.esci2, "probe", probe):
            self.assertEqual(daemon.run(self.conf), 0)
        self.assertEqual((self.delivered(), jobs.read_manifest(folder)["state"]), ([], "scanned"))
        self.assertIn(("warn", "kind=recover state=scanned folder=%s sides=2 todo='adf-autoscan finish %s'"
                       % (folder, folder)), self.lines)

    def stopped_at(self, moment):
        """Run the service with a feeder that never gets empty; SIGTERM comes at the first `moment`.
        The number of stacks scanned."""
        ready = [jobs.open_job(self.scanned_job(), self.work) for _ in range(3)]
        done = []

        def happens(what):
            if what == moment and not any(d == "SIGTERM" for d in done):
                done.append("SIGTERM")
                os.kill(os.getpid(), signal.SIGTERM)

        def probe(conf):
            happens("probe")
            return esci2.PAPER, ""

        def scan(conf, opts):
            job = ready.pop()                       # the fourth is an error, and that ends the loop
            done.append("scan")
            happens("scan")
            return job
        with mock.patch.object(daemon.esci2, "probe", probe), mock.patch.object(daemon.stack, "scan_sheets", scan):
            self.assertEqual(daemon.run(dict(self.conf, SETTLE="0.1")), 0)
        for job in ready:
            job.release()
        self.assertEqual(len(self.delivered()), done.count("scan"))
        return done.count("scan")

    def test_no_stack_is_started_after_a_stop(self):
        self.assertEqual(self.stopped_at("probe"), 0)           # while the stack was settling

    def test_a_stop_during_a_scan_finishes_that_stack_only(self):
        self.assertEqual(self.stopped_at("scan"), 1)

    def test_stop_finishes_queued_stacks(self):
        folder = self.scanned_job()
        finisher = daemon.Finisher(self.conf)
        finisher.put(jobs.open_job(folder, self.work))
        finisher.close()
        self.assertEqual(len(self.delivered()), 1)


class CommandLine(Quiet):
    def parse(self, *argv):
        return cli.parser().parse_args(argv)

    def main(self, *argv):
        with mock.patch.object(cli.config, "load", return_value=self.conf), \
                mock.patch("sys.stdout", io.StringIO()) as out, mock.patch("sys.stderr", io.StringIO()) as err:
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_scan_options(self):
        args = self.parse("scan", "--simplex", "--gray", "--dpi", "300", "--quality", "90", "--keep-blank",
                          "--no-output", "-v", "tax-2026")
        self.assertEqual((args.sides, args.mode, args.dpi, args.quality, args.blank, args.output, args.verbose,
                          args.name), ("simplex", "gray", 300, 90, "keep", False, True, "tax-2026"))
        self.assertEqual(self.parse("scan", "--drop-blank").blank, "drop")
        self.assertEqual(self.parse("scan", "--color-tables", "own").color_tables, "own")

    def test_config_option_names_the_settings_file(self):
        path = os.path.join(self.dir, "test.conf")
        with open(path, "w") as f:
            f.write("COLOR_TABLES=own\nPOLL=1\n")
        self.addCleanup(setattr, config, "CONF", config.CONF)
        with mock.patch.object(cli.esci2, "probe", lambda conf: (esci2.EMPTY, conf["COLOR_TABLES"])), \
                mock.patch("sys.stdout", io.StringIO()) as out:
            self.assertEqual(cli.main(["--config", path, "probe"]), 1)
        self.assertEqual(out.getvalue(), "adf-autoscan: own\n")

    def test_a_settings_file_that_was_named_must_be_there(self):
        self.addCleanup(setattr, config, "CONF", config.CONF)
        for path in (os.path.join(self.dir, "typo.conf"), self.dir, ""):
            with mock.patch.object(cli.esci2, "probe") as probe, mock.patch("sys.stderr", io.StringIO()) as err:
                self.assertEqual(cli.main(["--config", path, "probe"]), 2)
            probe.assert_not_called()
            self.assertIn(path, err.getvalue())

    def test_no_settings_file_at_the_usual_place_means_the_defaults(self):
        with mock.patch.object(config, "CONF", os.path.join(self.dir, "none")), \
                mock.patch.object(cli.esci2, "probe", lambda conf: (esci2.EMPTY, conf["DPI"])), \
                mock.patch("sys.stdout", io.StringIO()) as out:
            self.assertEqual(cli.main(["probe"]), 1)
        self.assertEqual(out.getvalue(), "adf-autoscan: 600\n")

    def test_scan_defaults_override_nothing(self):
        args = self.parse("scan")
        self.assertEqual((args.sides, args.mode, args.dpi, args.quality, args.blank, args.output, args.name,
                          args.color_tables), (None, None, None, None, None, True, None, None))

    def test_bad_arguments_exit_2(self):
        for argv in (["scan", "--dpi"], ["scan", "--dpi", "many"], ["scan", "bad/name"], ["scan", "x" * 41],
                     ["scan", "re\u00e7u"], ["finish", "folder", "\u0663"], ["scan", "\u7a0e"],
                     ["scan", "--nope"], ["fly"], ["finish"],
                     ["scan", "--color-tables", "factory"]):
            with self.assertRaises(SystemExit) as caught, mock.patch("sys.stderr", io.StringIO()):
                self.parse(*argv)
            self.assertEqual(caught.exception.code, 2, argv)

    def test_no_command_prints_help_and_exits_2(self):
        for argv in ([], ["--config", "/nonexistent/x.conf"]):
            with mock.patch("sys.stdout", io.StringIO()) as out:
                self.assertEqual(cli.main(argv), 2)
            self.assertIn("probe | scan | finish | jobs | run", out.getvalue())

    def test_version(self):
        with self.assertRaises(SystemExit) as caught, mock.patch("sys.stdout", io.StringIO()) as out:
            cli.main(["--version"])
        self.assertEqual(caught.exception.code, 0)
        self.assertEqual(out.getvalue(), "adf-autoscan %s\n" % __version__)
        self.assertRegex(__version__, r"^\d+\.\d+\.\d+$")

    def test_probe_exit_code_is_the_feeder_state(self):
        with mock.patch.object(cli.esci2, "probe", lambda conf: (esci2.COVER_OPEN, "cover open")):
            code, out, _ = self.main("probe")
        self.assertEqual((code, out), (2, "adf-autoscan: cover open\n"))

    def test_finish_and_jobs(self):
        folder = self.failed_scan()
        code, out, _ = self.main("jobs")
        self.assertEqual(code, 0)
        self.assertIn(folder + "  scan-failed  sides=2", out)
        code, out, err = self.main("finish", folder)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("2 sides found, 2 pages", out)
        code, out, _ = self.main("jobs")
        self.assertIn("no work folders", out)

    def test_finish_refusal_is_exit_1_and_bad_dpi_exit_2(self):
        code, _, err = self.main("finish", self.dir)
        self.assertEqual(code, 1)
        self.assertIn("no complete scanned sides", err)
        self.assertEqual(self.main("finish", "--dpi", "5000", self.dir)[0], 2)


if __name__ == "__main__":
    unittest.main()
