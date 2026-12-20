# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 philymaniz
"""One user of the scanner at a time."""
import contextlib
import fcntl
import os


class Busy(Exception):
    """Somebody else holds the lock."""


@contextlib.contextmanager
def scan_lock(path):
    """A plain flock on `path` (the LOCK_FILE setting), so any other tool that locks the same file
    (a shell script with flock(1), for example) is kept out while a scan runs, and keeps this tool
    out while it scans. Never waits: raises Busy when the lock is taken."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o660)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Busy()
        yield
    finally:
        os.close(fd)
