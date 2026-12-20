# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 philymaniz
"""adf-autoscan: paper-triggered, full-quality USB scanning for Epson ESC/I-2 sheet-fed scanners.

The parts, in the order a scan passes through them:

    config      settings file and defaults
    journal     one key=value log line per event
    lock        one user of the scanner at a time
    esci2       the scanner protocol over USB (feeder probe, scan)
    color       the 'own' tone tables and colour matrix (setting COLOR_TABLES)
    jobs        work folders: manifest, lock, safe removal, pruning
    pages       per-side work on the scanner's JPEG files (size, blank test, lossless trim)
    pdf         streaming PDF writer that stores the JPEG data unchanged
    stack       one stack in the feeder -> one PDF, delivered without overwriting anything
    daemon      the service loop: watch the feeder, scan each stack
    cli         the command line
"""

TAG = "adf-autoscan"

# The one place the version is written (semantic versioning). Everything else reads it from here:
# `adf-autoscan --version`, the service's start log line, the job manifests. CHANGELOG.md lists the
# changes of each version.
__version__ = "0.2.0"
