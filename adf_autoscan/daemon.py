# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 philymaniz
"""The service: watch the feeder, scan each stack that is put in."""
import os
import queue
import shlex
import signal
import threading
import time

from . import __version__, config, esci2, jobs
from .esci2 import ScanError
from .journal import log
from .lock import Busy, scan_lock
from . import stack

HOLD_POLL = 1.0         # seconds between looks at the feeder while holding after a failed scan
# a scan that failed for one of these reasons before a sheet moved is tried again, up to TRIES times
# in a row with "paper" in between; a scanner that refuses more often than that needs somebody
PASSING, TRIES = ("busy", "absent", "cover", "space"), 3

STATE_NAMES = {esci2.PAPER: "paper", esci2.EMPTY: "empty", esci2.COVER_OPEN: "cover-open",
               esci2.ABSENT: "absent", esci2.ERROR: "error"}


class Finisher:
    """Turns scanned stacks into delivered PDFs on a thread of its own, one after the other, so the
    scanner is free for the next stack as soon as the last sheet is through (on a small machine
    the PDF of a long stack takes longer than the scan).

    `backlog()` says how many stacks are waiting or being finished and how many bytes of scanned
    sides they hold; the Watcher scans no new stack while there are MAX_PENDING of them (nothing is
    ever dropped: the queue itself has no limit, the scanning stops)."""

    def __init__(self, conf, finish=None):
        self.conf = conf
        self.finish = finish or (lambda job: finish_logged(conf, job))
        self.jobs = queue.Queue()
        self.mutex = threading.Lock()
        self.pending = {}                   # job id -> bytes of its sides, until it is finished
        self.thread = threading.Thread(target=self._work, name="finisher")
        self.thread.start()

    def put(self, job):
        size = 0
        for path, _side, _sheet in job.side_paths():
            try:
                size += os.path.getsize(path)
            except OSError:
                pass
        with self.mutex:
            self.pending[job.id] = size
        self.jobs.put(job)

    def backlog(self):
        with self.mutex:
            return len(self.pending), sum(self.pending.values())

    def _work(self):
        while True:
            job = self.jobs.get()
            if job is None:
                return
            try:
                self.finish(job)
            finally:
                with self.mutex:
                    self.pending.pop(job.id, None)

    def close(self):
        """Finish what is queued, then end the thread."""
        self.jobs.put(None)
        self.thread.join()


def finish_logged(conf, job):
    """stack.finish that cannot raise. A failure was logged by stack.finish with the folder its
    sides are in, and recorded in the job's manifest; nothing more to do here."""
    try:
        stack.finish(conf, job)
    except Exception:
        pass


class Watcher:
    """The feeder watch, one `check()` per poll.

    Paper in the feeder starts a scan after SETTLE seconds (the stack may still be going in).
    A scanned stack is handed to `finish` (in the service: the Finisher's queue) and the feeder
    is looked at again at once, so the next stack can follow without a pause.
    After a failed scan (a jam, a double feed) the watcher holds: it scans nothing until it has
    seen the feeder empty once, so the rest of a half-fed stack is not scanned as a new document.
    That also counts for a scan before the last start and for one by hand: jobs.FEEDING tells.
    A scan that failed before the first sheet moved (the cover was open, the scanner was switched
    off or in use for a moment) needs none of that: the same stack is tried again at the next poll.
    While holding, the feeder is looked at every HOLD_POLL seconds instead of every POLL: somebody
    who takes a jammed stack out and puts it straight back leaves the feeder empty only briefly.
    `stopping()` true means the service is asked to stop: no new stack is started."""

    def __init__(self, conf, sleep=time.sleep, finish=None, backlog=None, stopping=None):
        self.conf = conf
        self.sleep = sleep
        self.finish = finish or (lambda job: finish_logged(conf, job))
        self.backlog = backlog or (lambda: (0, 0))
        self.stopping = stopping or (lambda: False)
        self.settle = float(conf["SETTLE"])
        self.state = None               # the last state logged
        self.wait_empty = False         # holding after a failed scan
        self.stuck_mark = False         # jobs.FEEDING cannot be removed: no longer asked
        self.refused = 0                # scans in a row that failed before the first sheet moved
        self.held = None                # why no new stack is scanned now: queue-full, low-space, or None

    def hold_reason(self):
        """Why no new stack may be scanned now, or None. The scanned stacks still waiting for their
        PDF count twice against the free space: their sides are on disk already, their PDF is not."""
        count, size = self.backlog()
        if count >= int(self.conf["MAX_PENDING"]):
            return "queue-full"
        reserve = int(self.conf["MIN_FREE_MB"])
        if reserve:
            try:
                free = jobs.free_mb(self.conf["WORKDIR"])
            except OSError:
                return None                 # the scan itself will say what is wrong with WORKDIR
            if free - size // 1000000 < reserve:
                return "low-space"
        return None

    def _hold(self):
        """True (and a log line when it starts or ends) while no new stack may be scanned. The
        scanner lock is not taken meanwhile: `adf-autoscan probe` and other programs can use it."""
        reason = self.hold_reason()
        if reason != self.held:
            count, _ = self.backlog()
            if reason:
                log("warn" if reason == "low-space" else "info",
                    "kind=hold reason=%s pending=%d free_mb=%s min_free_mb=%s text=%s"
                    % (reason, count, _free(self.conf), self.conf["MIN_FREE_MB"],
                       shlex.quote("stacks put in now are scanned once this clears")))
            else:
                log("info", "kind=hold result=cleared pending=%d free_mb=%s" % (count, _free(self.conf)))
            self.held = reason
        return reason is not None

    def _half_fed(self):
        """True when the feeder may hold the rest of a stack whose scan did not get to its end. While
        another program is scanning, this is true as well: only the scanner lock tells the two apart."""
        return self.wait_empty or (not self.stuck_mark and jobs.is_feeding(self.conf["WORKDIR"]))

    def _seen_empty(self):
        """The feeder is empty: what goes in next is a new stack."""
        if self._half_fed():
            self.stuck_mark = not jobs.clear_feeding(self.conf["WORKDIR"])
        if self.wait_empty:
            self.wait_empty = False
            log("info", "kind=wait result=cleared text='feeder seen empty, scanning again'")

    def check(self):
        """Look at the feeder once; scan if there is a stack. Logs a line when the state changes."""
        if self._hold() and not self._half_fed():
            return                              # (waiting for an empty feeder, it has to be looked at)
        try:
            with scan_lock(self.conf["LOCK_FILE"]):
                state, text = esci2.probe(self.conf)
                if state == esci2.PAPER and not self.wait_empty and self._half_fed():
                    self.wait_empty = True
                    log("warn", "kind=wait reason=interrupted text='the last scan stopped part way, this may be the "
                        "rest of its stack' todo='take all paper out, then put the whole stack in'")
                while state == esci2.PAPER and not self.wait_empty and not self.stopping():
                    self.sleep(self.settle)
                    state, text = esci2.probe(self.conf)
                    if state != esci2.PAPER or self.stopping():
                        break                                   # taken out again, or for the next start
                    if not self._scan() or self._hold():
                        break                                   # the lock is let go meanwhile
                    state, text = esci2.probe(self.conf)        # the next stack may be in already
                if state == esci2.EMPTY:
                    self._seen_empty()
        except Busy:
            state, text = None, "busy"          # another program is scanning
        if state not in (esci2.PAPER, None):
            self.refused = 0
        if state is not None and state != self.state:
            log("info" if state in (esci2.PAPER, esci2.EMPTY) else "warn", "kind=state state=%s text=%s"
                % (STATE_NAMES[state], shlex.quote(text)))
            self.state = state

    def _scan(self):
        """Scan the stack in the feeder. False when it is still in there and is to be tried again."""
        try:
            self.finish(stack.scan_sheets(self.conf, {}))
            self.refused = 0
        except ScanError as e:
            if e.kind == "empty":               # the stack was taken out again
                return True
            if not e.fed and e.kind in PASSING and self.refused + 1 < TRIES:
                self.refused += 1
                log("info", "kind=retry reason=%s text='no sheet has moved, the stack is tried again'" % e.kind)
                return False
            self.wait_empty = True
            log("warn", "kind=wait reason=%s text=%s todo='take all paper out, then put the stack back in'"
                % (e.kind, shlex.quote(str(e))))
        except Exception as e:                  # the service must survive anything a scan throws
            self.wait_empty = True
            log("crit", "kind=scan result=failed reason=exception text=%s todo='take all paper out, then put the "
                "stack back in'" % shlex.quote(repr(e)))
        return True

    def poll_seconds(self, poll):
        """How long to wait before the next check."""
        return min(poll, HOLD_POLL) if self.wait_empty else poll

    def alive_line(self):
        count, _ = self.backlog()
        return "kind=alive state=%s waiting_for_empty=%s hold=%s pending=%d free_mb=%s" % (
            STATE_NAMES.get(self.state, "unknown"), "yes" if self.wait_empty else "no",
            self.held or "no", count, _free(self.conf))


def _free(conf):
    try:
        return str(jobs.free_mb(conf["WORKDIR"]))
    except OSError:
        return "unknown"


def log_recoverable(conf):
    """One line at start for each work folder that waits for somebody: a stack scanned but not
    delivered (the service was stopped, the power went), a failed scan, a delivery to check."""
    for folder, data, problem in jobs.list_jobs(conf["WORKDIR"]):
        if data is None:
            log("warn", "kind=recover folder=%s text=%s todo=%s" % (folder, shlex.quote(problem), shlex.quote(
                "adf-autoscan finish %s reads it and leaves it in place" % folder)))
        elif data["state"] in ("delivered",):
            continue
        else:
            state = data["state"]
            todo = "adf-autoscan finish %s" % folder
            if state in ("delivering", "deliver-uncertain"):
                state = "deliver-uncertain"
                todo = "check whether the PDF arrived; if not: adf-autoscan finish --redeliver %s" % folder
            log("warn", "kind=recover state=%s folder=%s sides=%d todo=%s"
                % (state, folder, len(data["sides"]), shlex.quote(todo)))


def run(conf):
    """Run until SIGTERM or SIGINT."""
    poll, heartbeat = float(conf["POLL"]), float(conf["HEARTBEAT"])
    stop = {"now": False}

    def on_signal(*_):
        stop["now"] = True
    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    try:
        config.validate(conf)
        config.check_output(conf)
    except config.ConfigError as e:
        # nothing would be delivered: say so and stop (systemd shows the unit failing and retries)
        log("crit", "kind=start result=failed text=%s" % shlex.quote(str(e)))
        return 1
    log("info", "kind=start version=%s poll=%s settle=%s dpi=%s quality=%s mode=%s sides=%s color_tables=%s "
        "blank=%s trim=%s max_pending=%s min_free_mb=%s free_mb=%s"
        % (__version__, conf["POLL"], conf["SETTLE"], conf["DPI"], conf["QUALITY"], conf["MODE"], conf["SIDES"],
           conf["COLOR_TABLES"], conf["BLANK"], conf["TRIM"], conf["MAX_PENDING"], conf["MIN_FREE_MB"], _free(conf)))
    try:
        log_recoverable(conf)
    except OSError as e:
        log("warn", "kind=recover result=failed text=%s" % shlex.quote(repr(e)))
    finisher = Finisher(conf)
    watcher = Watcher(conf, finish=finisher.put, backlog=finisher.backlog, stopping=lambda: stop["now"])
    last_alive = time.monotonic()
    last_prune, offset = None, 0
    try:
        while not stop["now"]:
            # at start, then daily; and when the clock was set, for the age of what failed before that
            if (last_prune is None or time.monotonic() - last_prune >= 86400
                    or abs(jobs.clock_offset() - offset) > jobs.CLOCK_STEP):
                last_prune, offset = time.monotonic(), jobs.clock_offset()
                try:
                    jobs.prune(conf)
                except Exception as e:
                    log("warn", "kind=prune result=failed text=%s" % shlex.quote(repr(e)))
            watcher.check()
            if time.monotonic() - last_alive >= heartbeat:
                log("info", watcher.alive_line())
                last_alive = time.monotonic()
            end = time.monotonic() + watcher.poll_seconds(poll)
            while not stop["now"] and time.monotonic() < end:      # short sleeps: stop within half a second
                time.sleep(0.5)
    except Exception as e:
        # An error that leaves the loop (the lock file cannot be opened, logger(1) is missing) must end
        # the process with a non-zero exit, so that systemd restarts it; otherwise the finisher thread
        # would keep the process alive and the unit would look active while nothing is scanned. If
        # this log line fails too, its error leaves instead; the finally and the exit are the same.
        log("crit", "kind=stop result=failed text=%s" % shlex.quote(repr(e)))
        raise
    finally:
        finisher.close()                # a stack that is scanned is also delivered
    log("info", "kind=stop")
    return 0
