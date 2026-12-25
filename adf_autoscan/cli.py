# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 philymaniz
"""The command line: adf-autoscan probe | scan | finish | jobs | run."""
import argparse
import os
import sys

from . import TAG, __version__, config, daemon, esci2, jobs, journal
from .esci2 import ScanError
from .lock import Busy, scan_lock
from .stack import finish_folder, scan_stack

DESCRIPTION = """\
Scan a stack as soon as it is put into the feeder of an Epson ESC/I-2 sheet-fed scanner on USB
(tested: ES-580W), at full resolution, keeping the scanner's own JPEG data unchanged, into one PDF."""

EPILOG = """\
exit codes of probe: 0 paper in the feeder, 1 empty, 2 cover open, 3 scanner busy or not found,
4 protocol error.  scan, finish: 0 done, 1 nothing scanned or failed, 2 bad arguments or settings.

Defaults come from %s (README.md "Settings").
Examples: adf-autoscan probe -v; adf-autoscan scan --keep-blank receipts; adf-autoscan jobs""" % config.CONF


def _name(text):
    """A word for the PDF's file name: letters, digits, '-' and '_', at most 40 characters."""
    if (text.startswith("-") or not text.isascii() or not text.replace("-", "").replace("_", "").isalnum()
            or len(text) > 40):
        raise argparse.ArgumentTypeError("bad name %r (letters, digits, - and _, at most 40)" % text)
    return text


def parser():
    p = argparse.ArgumentParser(prog=TAG, description=DESCRIPTION, epilog=EPILOG, allow_abbrev=False,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version="%s %s" % (TAG, __version__))
    p.add_argument("--config", metavar="FILE", help="settings file, which must exist (default %s)" % config.CONF)
    commands = p.add_subparsers(dest="command", metavar="probe | scan | finish | jobs | run")
    verbose = argparse.ArgumentParser(add_help=False)
    verbose.add_argument("-v", action="store_true", dest="verbose", help="print the log lines too")

    commands.add_parser("probe", parents=[verbose], allow_abbrev=False,
                        help="paper in the feeder? (see the exit codes below)")
    scan = commands.add_parser("scan", parents=[verbose], allow_abbrev=False, help="scan the feeder now")
    scan.add_argument("--simplex", action="store_const", const="simplex", dest="sides", help="fronts only")
    scan.add_argument("--gray", action="store_const", const="gray", dest="mode", help="8-bit grey")
    scan.add_argument("--dpi", type=int, metavar="N", help="50-600")
    scan.add_argument("--quality", type=int, metavar="Q", help="JPEG quality asked of the scanner, 1-100")
    scan.add_argument("--keep-blank", action="store_const", const="keep", dest="blank",
                      help="keep sides that look blank (when BLANK=drop)")
    scan.add_argument("--drop-blank", action="store_const", const="drop", dest="blank",
                      help="leave out sides that look blank (a guess: see README.md)")
    scan.add_argument("--color-tables", choices=("scanner", "own"), dest="color_tables",
                      help="colour correction: the scanner's own (scanner) or computed here (own)")
    scan.add_argument("--no-output", action="store_false", dest="output",
                      help="leave the PDF in its work folder, do not deliver it")
    scan.add_argument("name", nargs="?", type=_name, help="a word added to the PDF's file name")
    fin = commands.add_parser("finish", parents=[verbose], allow_abbrev=False,
                              help="make and deliver the PDF of a work folder that was scanned but not delivered")
    fin.add_argument("folder", help="the work folder (its path is in the log line; `adf-autoscan jobs` lists them)")
    fin.add_argument("--dpi", type=int, metavar="N",
                     help="the resolution it was scanned at (default: from its manifest, else DPI)")
    fin.add_argument("--keep-blank", action="store_const", const="keep", dest="blank", help="keep blank sides")
    fin.add_argument("--drop-blank", action="store_const", const="drop", dest="blank",
                     help="leave out sides that look blank")
    fin.add_argument("--redeliver", action="store_true",
                     help="deliver a stack whose earlier delivery may have worked (state deliver-uncertain)")
    fin.add_argument("name", nargs="?", type=_name, help="a word added to the PDF's file name")
    commands.add_parser("jobs", parents=[verbose], allow_abbrev=False,
                        help="list the work folders in WORKDIR: stacks not delivered, failed scans, kept originals")
    commands.add_parser("run", parents=[verbose], allow_abbrev=False,
                        help="the service: poll the feeder, scan each stack put in")
    return p


def main(argv):
    p = parser()
    args = p.parse_args(argv)
    if not args.command:
        p.print_help()
        return 2
    journal.verbose = args.verbose
    try:
        if args.config is not None:
            config.CONF = args.config
            os.stat(args.config)            # no settings file means the defaults, but not when one was named
        conf = config.load(config.CONF)
        config.validate(conf)
    except (config.ConfigError, OSError) as e:
        print("%s: %s" % (TAG, e), file=sys.stderr)
        return 2

    if args.command == "probe":
        state, text = esci2.probe(conf)
        print("%s: %s" % (TAG, text))
        return state

    if args.command == "scan":
        # only what was given on the command line overrides the settings
        opts = {key: value for key, value in vars(args).items()
                if key in ("sides", "mode", "dpi", "quality", "blank", "color_tables", "name") and value is not None}
        opts["output"] = args.output
        try:
            with scan_lock(conf["LOCK_FILE"]):
                pdf, dest, sides, kept = scan_stack(conf, opts)
        except Busy:
            print("%s: another scan is running" % TAG, file=sys.stderr)
            return 1
        except (ScanError, OSError) as e:          # OSError: also pyusb's USBError, a permission problem
            print("%s: %s" % (TAG, e), file=sys.stderr)
            return 1
        print("%s: %d sides scanned, %d pages in %s (%s)" % (TAG, sides, kept, pdf, dest))
        return 0

    if args.command == "finish":
        if args.dpi is not None and not 50 <= args.dpi <= 600:
            print("%s: --dpi must be 50-600" % TAG, file=sys.stderr)
            return 2
        try:
            # the job's own lock keeps this away from a stack being scanned, finished or pruned;
            # the scanner lock is not taken, so the service can scan while this makes a PDF
            pdf, dest, sides, kept, note = finish_folder(conf, args.folder, args.dpi, args.blank,
                                                         args.name, args.redeliver)
        except (ScanError, OSError, ValueError) as e:
            print("%s: %s" % (TAG, e), file=sys.stderr)
            return 1
        print("%s: %d sides found, %d pages in %s (%s)%s" % (TAG, sides, kept, pdf, dest,
                                                            "\n%s: %s" % (TAG, note) if note else ""))
        return 0

    if args.command == "jobs":
        found = jobs.list_jobs(conf["WORKDIR"])
        for folder, data, problem in found:
            if data is None:
                print("%s  unknown  %s" % (folder, problem))
                continue
            busy = " (in use)" if jobs.in_use(folder) else ""
            print("%s  %s%s  sides=%d dpi=%d created=%s%s" % (
                folder, data["state"], busy, len(data["sides"]), data["dpi"], data.get("created", "?"),
                ("  error=" + data["error"]) if data.get("error") else ""))
        if not found:
            print("%s: no work folders in %s" % (TAG, conf["WORKDIR"]))
        return 0

    return daemon.run(conf)
