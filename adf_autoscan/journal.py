# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 philymaniz
"""Logging: one `level=... key=value ...` line per event, to syslog / the journal with tag adf-autoscan.

The lines go out through logger(1).
"""
import subprocess
import sys

from . import TAG

SYSLOG_PRIORITY = {"ok": "user.notice", "info": "user.notice", "warn": "user.warning", "crit": "user.err"}

verbose = False     # set by the command line (-v): also print every line to stderr


def log(level, text):
    """level: ok | info | warn | crit. On a terminal (or with -v) the line is also printed."""
    if verbose or sys.stderr.isatty():
        print("%s: level=%s %s" % (TAG, level, text), file=sys.stderr)
    subprocess.run(["logger", "-t", TAG, "-p", SYSLOG_PRIORITY[level], "level=%s %s" % (level, text)],
                   check=False)
