# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 philymaniz
"""Settings: built-in defaults, overridden by KEY=value lines in /etc/default/adf-autoscan."""
import math
import os
import shlex
import shutil

CONF = "/etc/default/adf-autoscan"

# All values are strings, as they come from the file; the code that uses one converts it.
DEFAULTS = {
    "USB_ID": "04b8:017f",          # vendor:product (Epson ES-580W)
    "DPI": "600",                   # the ES-580W maximum
    "QUALITY": "100",               # JPEG quality asked of the scanner, 1-100
    "MODE": "color",                # color | gray
    "SIDES": "duplex",              # duplex | simplex
    "COLOR_TABLES": "scanner",      # scanner | own (tone tables and colour matrix: README.md "Colour")
    # Blank removal and trimming are guesses from a small preview and can remove real content (a
    # faint signature, a stamp near the edge), so both are off unless a site turns them on.
    "BLANK": "keep",                # keep | drop (leave sides that look blank out of the PDF)
    "BLANK_CONTRAST": "30",         # how much darker than the paper a mark must be to count (grey levels)
    "BLANK_MARGIN_MM": "3",         # edge strip the blank test ignores (feeder shadows), mm
    "TRIM": "no",                   # no | yes (cut white space below the content; lossless, needs jpegtran)
    "WORKDIR": "/var/local/adf-autoscan",
    "LOCK_FILE": "/var/local/adf-autoscan/scan.lock",
    "OUTPUT_CMD": "",               # run with the PDF path as last argument (it copies or moves it away)
    "OUTPUT_CMD_TIMEOUT": "900",    # seconds OUTPUT_CMD may take; 0 = no limit
    "OUTPUT_DIR": "",               # else: write the PDF into this folder
    "POLL": "5",                    # seconds between feeder checks
    "SETTLE": "4",                  # seconds to wait after paper appears (finish loading the stack)
    "MIN_FREE_MB": "500",           # no new scan with less free space in WORKDIR; a scan stops below half
    "MAX_PENDING": "2",             # scanned stacks waiting for their PDF; more: the next scan waits
    "KEEP_FAILED_DAYS": "7",        # remove work folders of failed scans after this many days; 0 = keep
    "KEEP_ORIGINALS_DAYS": "0",     # keep the scanner's JPEGs this many days after delivery; 0 = do not
    "HEARTBEAT": "1800",            # seconds between kind=alive lines
}


class ConfigError(Exception):
    """A settings file line that cannot be read, or an output that cannot be used."""


def strip_comment(value):
    """Return value without a trailing comment, read the way a shell reads it: an unquoted '#' at
    the start of a word (after a space or tab) starts a comment that runs to the end of the line. A
    '#' inside a word (a#b, KEY=#1) or inside quotes is kept."""
    quote = None
    i = 0
    while i < len(value):
        ch = value[i]
        if quote == "'":
            if ch == "'":
                quote = None
        elif quote == '"':
            if ch == "\\":
                i += 1
            elif ch == '"':
                quote = None
        elif ch == "\\":
            i += 1
        elif ch in "'\"":
            quote = ch
        elif ch == "#" and i > 0 and value[i - 1] in " \t":
            return value[:i]
        i += 1
    return value


def load(path=CONF):
    """Return the settings as a dict. Unknown keys, comment lines, trailing comments (' # ...', as
    in a shell file) and lines without '=' are ignored; a value may be quoted as in a shell file (one
    quoted word), and a value of several unquoted words (OUTPUT_CMD=/usr/local/bin/x --flag) is kept
    whole. A missing file means: all defaults."""
    conf = dict(DEFAULTS)
    if not os.path.exists(path):
        return conf
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            if key in conf:
                value = strip_comment(value)
                try:
                    words = shlex.split(value)
                except ValueError as e:
                    raise ConfigError("%s: %s=%s: %s" % (path, key, value.strip(), e))
                conf[key] = words[0] if len(words) == 1 else value.strip()
    return conf


def check_output(conf):
    """Raise ConfigError unless a finished PDF has somewhere to go: OUTPUT_CMD's program exists and
    can be run, or OUTPUT_DIR is a folder this process can write to."""
    if conf["OUTPUT_CMD"]:
        try:
            program = shlex.split(conf["OUTPUT_CMD"])[0]
        except (ValueError, IndexError):
            raise ConfigError("OUTPUT_CMD cannot be read: %r" % conf["OUTPUT_CMD"])
        found = program if os.sep in program else shutil.which(program)
        if not found or not os.access(found, os.X_OK):
            raise ConfigError("OUTPUT_CMD program not found or not executable: %s" % program)
        return
    if not conf["OUTPUT_DIR"]:
        raise ConfigError("neither OUTPUT_CMD nor OUTPUT_DIR is set in %s" % CONF)
    if not os.path.isdir(conf["OUTPUT_DIR"]) or not os.access(conf["OUTPUT_DIR"], os.W_OK | os.X_OK):
        raise ConfigError("OUTPUT_DIR %s is not a folder this service can write to (see README.md "
                          "\"Where the PDFs go\")" % conf["OUTPUT_DIR"])


def _number(conf, key, low, high=None, integer=True):
    try:
        value = int(conf[key]) if integer else float(conf[key])
        if not math.isfinite(value):            # float() takes "nan" and "inf", and no comparison stops nan
            raise ValueError
    except ValueError:
        return "%s=%s is not a number" % (key, conf[key])
    if value < low or (high is not None and value > high):
        return "%s=%s is outside %s..%s" % (key, conf[key], low, "" if high is None else high)
    return None


def validate(conf):
    """Raise ConfigError naming every setting that cannot be used."""
    problems = [_number(conf, "DPI", 50, 600), _number(conf, "QUALITY", 1, 100),
                _number(conf, "BLANK_CONTRAST", 1, 254), _number(conf, "BLANK_MARGIN_MM", 0, 50, False),
                _number(conf, "OUTPUT_CMD_TIMEOUT", 0, integer=False), _number(conf, "POLL", 0.5, integer=False),
                _number(conf, "SETTLE", 0, integer=False), _number(conf, "MIN_FREE_MB", 0),
                _number(conf, "MAX_PENDING", 1, 100), _number(conf, "KEEP_FAILED_DAYS", 0, integer=False),
                _number(conf, "KEEP_ORIGINALS_DAYS", 0, integer=False), _number(conf, "HEARTBEAT", 1, integer=False)]
    for key, allowed in (("MODE", ("color", "gray")), ("SIDES", ("duplex", "simplex")),
                         ("BLANK", ("keep", "drop")), ("TRIM", ("no", "yes")),
                         ("COLOR_TABLES", ("scanner", "own"))):
        if conf[key] not in allowed:
            problems.append("%s=%s is not one of %s" % (key, conf[key], " ".join(allowed)))
    try:
        vendor, product = conf["USB_ID"].split(":")
        int(vendor, 16), int(product, 16)
    except ValueError:
        problems.append("USB_ID=%s is not vendor:product in hex" % conf["USB_ID"])
    problems = [p for p in problems if p]
    if problems:
        raise ConfigError("%s: %s" % (CONF, "; ".join(problems)))
