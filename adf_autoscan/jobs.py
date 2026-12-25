# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 philymaniz
"""Work folders: one per stack, under WORKDIR, named scan-<job id>, with a manifest (job.json) and
a lock (job.lock).

The manifest records the settings the stack was scanned with, the sides it has and how far it got
(`state`), so that a stack can be finished later exactly as it was scanned, and so that a folder
can be recognised as one this program made before anything in it is deleted.

Safety rules, because a wrong folder given to `adf-autoscan finish` must never cost data:
- Nothing here deletes a folder recursively. `remove_folder` deletes only file names this program
  writes, refuses a folder that holds anything else (another file, a sub-folder, a symlink), and
  then removes the folder only when it is empty. A PDF is only its own under a name that the
  manifest accounts for (`own_pdfs`): somebody may have put another one there.
- Only a folder directly in WORKDIR (or WORKDIR/kept), named like a job, with a valid manifest whose
  id is the folder's own name, is ever removed. Paths are never taken from a manifest.
- Whoever works on a job holds its flock (the service from scan to delivery, `finish`, the pruning);
  a job whose lock is taken is left alone.
"""
import errno
import fcntl
import json
import os
import re
import secrets
import shlex
import stat
import time

from . import __version__
from .journal import log

SCHEMA = 1
MANIFEST = "job.json"
LOCK = "job.lock"
FAILED_MARK = ".failed-scan"    # written by versions before 0.1.0 into the folder of a failed scan
KEPT = "kept"                   # WORKDIR/kept: originals kept after delivery (KEEP_ORIGINALS_DAYS)
BOOT_ID = "/proc/sys/kernel/random/boot_id"
CLOCK_STEP = 60                 # seconds: a smaller difference between clock and uptime is no step
FEEDING = ".feeding"            # in WORKDIR: a scan has pulled in part of a stack, not (yet) all of it

JOB_ID = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{6}$")
JOB_DIR = re.compile(r"^scan-(\d{8}-\d{6}-[0-9a-f]{6})$")
SIDE_FILE = re.compile(r"^s(\d{4})([AB])\.jpg$")
NAME = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
# every file name this program writes into a work folder; `is_own_file` has the last word
OWN_FILE = re.compile(r"^(job\.json|job\.json\.tmp|job\.lock|\.failed-scan"
                      r"|s\d{4}[AB]\.jpg|s\d{4}[AB]\.jpg\.partial|s\d{4}[AB]\.trim\.jpg"
                      r"|scan_\d{8}-\d{6}(-[0-9a-f]{6})?(_[A-Za-z0-9_-]{1,40})?\.pdf)$")

# scanning: sides arriving; scan-failed: stopped part way (jam, double feed, no space), has the sides
# before the stop; scanned: all sides in, PDF not made yet; finish-failed: the PDF could not be made;
# deliver-failed: the output refused it (nothing delivered); deliver-uncertain: OUTPUT_CMD was
# stopped (timeout, Ctrl-C) or the process died while delivering (it may have been delivered); delivered: done (only
# seen in kept/); kept-pdf: `scan --no-output`, the PDF is in the folder.
STATES = ("scanning", "scan-failed", "scanned", "finish-failed", "delivering", "deliver-failed",
          "deliver-uncertain", "delivered", "kept-pdf")


class JobError(Exception):
    """A folder that is not a job this program may use (or remove)."""


class JobBusy(JobError):
    """Somebody holds the job's lock."""


def new_id():
    return "%s-%s" % (time.strftime("%Y%m%d-%H%M%S"), secrets.token_hex(3))


class Job:
    """One work folder and its manifest, with the lock held while the object is open."""

    def __init__(self, folder, data, lock_fd, source=None):
        self.folder = folder
        self.data = data
        self.lock_fd = lock_fd
        self.source = source or folder      # where the sides are read from (another folder: a legacy job)

    @property
    def id(self):
        return self.data["id"]

    def side_paths(self):
        """[(path, side, sheet)] in reading order."""
        found = []
        for name in self.data["sides"]:
            m = SIDE_FILE.match(name)
            found.append((os.path.join(self.source, name), m.group(2), int(m.group(1))))
        return sorted(found, key=lambda s: (s[2], s[1]))

    def pdf_name(self):
        return _pdf_name(self.data)

    def side_sizes(self, names):
        """{name: bytes} of these sides, for the manifest: a side cut short later is known by it."""
        return {name: os.path.getsize(os.path.join(self.folder, name)) for name in names}

    def sync_sides(self):
        """Put the sides on the disk itself, with the names they have in the work folder. The kernel
        writes a file when it sees fit, up to half a minute later or more: with a power cut before
        that the sides would be empty or cut short."""
        for name in self.data["sides"]:
            try:
                fd = os.open(os.path.join(self.folder, name), os.O_RDONLY)
            except FileNotFoundError:
                continue                    # whoever reads it next says so
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        sync_folder(self.folder)
        sync_folder(os.path.dirname(self.folder))

    def save(self, **changes):
        """Write the manifest: temporary file, fsync, rename, fsync of the folder. A power cut leaves
        the old or the new one, and once this returns, the new one."""
        self.data.update(changes)
        self.data["updated"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        self.data["boot"] = dict(zip(("id", "up"), boot_clock()))
        tmp = os.path.join(self.folder, MANIFEST + ".tmp")
        with open(tmp, "w") as f:
            json.dump(self.data, f, indent=1, sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, os.path.join(self.folder, MANIFEST))
        sync_folder(self.folder)

    def release(self):
        if self.lock_fd is not None:
            os.close(self.lock_fd)
            self.lock_fd = None


def _pdf_name(data):
    return "scan_%s%s.pdf" % (data["id"], "_" + data["name"] if data["name"] else "")


def own_pdfs(data):
    """The names under which this program may have put a PDF into the job's folder: the job's name, and
    the ones it had before `finish` was given another (`pdfs`)."""
    return {_pdf_name(data)}.union(data.get("pdfs", []))


def is_own_file(folder, name, data):
    """True for a file that this program wrote into the work folder. `data`: its manifest, or None (a
    folder from before 0.1.0: a failed scan has no PDF of ours in it)."""
    return bool(OWN_FILE.match(name) and stat.S_ISREG(os.lstat(os.path.join(folder, name)).st_mode)
                and (not name.endswith(".pdf") or (data is not None and name in own_pdfs(data))))


def sync_folder(path):
    """Put the names in a folder on the disk itself: a file that is new or renamed can have its old
    name, or none, after a power cut. Best effort, not every network file system can do it."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _lock(folder):
    """Open and flock the folder's job.lock without waiting; JobError when somebody holds it."""
    path = os.path.join(folder, LOCK)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o640)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise JobBusy("%s is in use (being scanned, finished or pruned)" % folder)
    return fd


def create(root, settings, state="scanning", source=None, sides=()):
    """A new job folder in `root` (WORKDIR), locked, with its manifest. `settings`: dpi, quality, mode,
    sides, blank, trim, blank_contrast, blank_margin_mm, name. When that fails (disk full), no folder
    and no lock stay behind. The names in `root` are on the disk itself afterwards."""
    os.makedirs(root, exist_ok=True)
    while True:
        job_id = new_id()
        folder = os.path.join(root, "scan-" + job_id)
        try:
            os.mkdir(folder)        # fails if it exists: two jobs never share a folder or an id
            break
        except FileExistsError:
            continue
    data = dict(settings, schema=SCHEMA, version=__version__, id=job_id, state=state, sides=list(sides),
                created=time.strftime("%Y-%m-%dT%H:%M:%S%z"), error="")
    job = Job(folder, data, None, source)
    try:
        job.lock_fd = _lock(folder)
        job.save()
        sync_folder(root)
    except BaseException:
        try:
            remove_folder(folder, root, job)
        except (JobError, OSError):
            pass                    # the first error is the one to report
        job.release()
        raise
    return job


def mark_feeding(root):
    """Before the first sheet moves: note in `root` that the feeder is about to hold only the rest of
    a stack. An empty file, so it outlasts a restart, and a power cut once `create` has synced
    `root`. True when it was not there already."""
    try:
        os.close(os.open(os.path.join(root, FEEDING), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o640))
    except FileExistsError:
        return False
    return True


def is_feeding(root):
    return os.path.lexists(os.path.join(root, FEEDING))


def clear_feeding(root):
    """The whole stack went through, or the feeder is empty. False (and a log line) when the mark
    cannot be removed. The removal is on the disk itself afterwards: a power cut does not bring the
    mark back."""
    try:
        os.unlink(os.path.join(root, FEEDING))
    except FileNotFoundError:
        pass
    except OSError as e:
        log("warn", "kind=wait result=failed text=%s" % shlex.quote(str(e)))
        return False
    else:
        sync_folder(root)
    return True


def read_manifest(folder):
    """The folder's manifest, checked; JobError when it is missing, unreadable or not valid."""
    path = os.path.join(folder, MANIFEST)
    try:
        if os.path.islink(path):
            raise JobError("%s is a symlink" % path)
        with open(path) as f:
            data = json.load(f)
    except FileNotFoundError:
        raise JobError("no %s in %s" % (MANIFEST, folder))
    except (OSError, ValueError) as e:
        raise JobError("cannot read %s: %s" % (path, e))
    problem = _invalid(data, os.path.basename(os.path.normpath(folder)))
    if problem:
        raise JobError("%s is not valid: %s" % (path, problem))
    return data


def _invalid(d, folder_name):
    """What is wrong with a manifest, or None."""
    if not isinstance(d, dict):
        return "not an object"
    if d.get("schema") != SCHEMA:
        return "schema %r, this version reads %d" % (d.get("schema"), SCHEMA)
    checks = (("id", lambda v: isinstance(v, str) and JOB_ID.match(v) and folder_name == "scan-" + v),
              ("dpi", lambda v: isinstance(v, int) and 50 <= v <= 600),
              ("quality", lambda v: isinstance(v, int) and 1 <= v <= 100),
              ("mode", lambda v: v in ("color", "gray")),
              ("sides", lambda v: isinstance(v, list) and all(isinstance(s, str) and SIDE_FILE.match(s) for s in v)),
              ("blank", lambda v: v in ("drop", "keep")),
              ("trim", lambda v: v in ("yes", "no")),
              ("blank_contrast", lambda v: isinstance(v, int) and 1 <= v <= 254),
              ("blank_margin_mm", lambda v: isinstance(v, (int, float)) and 0 <= v <= 50),
              ("name", lambda v: v == "" or (isinstance(v, str) and NAME.match(v))),
              ("state", lambda v: v in STATES))
    for key, ok in checks:
        if key not in d or not ok(d[key]):
            return "bad or missing %s" % key
    if d.get("scan_sides") not in ("duplex", "simplex"):
        return "bad or missing scan_sides"
    if not isinstance(d.get("side_bytes", {}), dict):       # not in manifests up to 0.2.0
        return "bad side_bytes"
    if not isinstance(d.get("pdfs", []), list) or not all(isinstance(p, str) for p in d.get("pdfs", [])):
        return "bad pdfs"
    return None


def is_job_folder(folder, root):
    """True when `folder` is a directory (not a symlink) directly in `root`, named like a job."""
    return (not os.path.islink(folder) and os.path.isdir(folder) and JOB_DIR.match(os.path.basename(folder))
            and os.path.realpath(os.path.dirname(os.path.abspath(folder))) == os.path.realpath(root))


def open_job(folder, root):
    """A job folder in `root` with a valid manifest, locked; JobError otherwise."""
    if not is_job_folder(folder, root):
        raise JobError("%s is not a job folder in %s" % (folder, root))
    data = read_manifest(folder)
    fd = _lock(folder)
    try:
        data = read_manifest(folder)        # again, under the lock
    except JobError:
        os.close(fd)
        raise
    return Job(folder, data, fd)


def remove_folder(folder, root, job=None):
    """Remove a work folder this program made: the files it writes, then the empty folder. Raises
    JobError, and deletes nothing, when the folder is not a job folder in `root` or holds anything
    else. `job`: the open Job whose lock is held (its lock file goes last)."""
    if not is_job_folder(folder, root):
        raise JobError("%s is not a job folder in %s; nothing removed" % (folder, root))
    _remove_own(folder, job or _Held(None, read_manifest(folder)))


def _remove_own(folder, job):
    names = os.listdir(folder)
    for name in names:
        if not is_own_file(folder, name, job.data):
            raise JobError("%s holds %s, which this program did not write; nothing removed"
                           % (folder, shlex.quote(name)))
    for name in sorted(names, key=lambda n: n == LOCK):
        os.unlink(os.path.join(folder, name))
    job.release()
    os.rmdir(folder)            # fails (and says so) if a file appeared meanwhile


def list_jobs(root):
    """[(folder, manifest or None, problem text or "")] for every job-like folder in `root` and in
    root/kept, oldest first. Reads only."""
    found = []
    for base in (root, os.path.join(root, KEPT)):
        if not os.path.isdir(base):
            continue
        for name in sorted(os.listdir(base)):
            folder = os.path.join(base, name)
            if not name.startswith("scan-") or os.path.islink(folder) or not os.path.isdir(folder):
                continue
            try:
                found.append((folder, read_manifest(folder), ""))
            except JobError as e:
                found.append((folder, None, str(e)))
    return found


def in_use(folder):
    """True when somebody holds the folder's lock. Opens nothing for writing."""
    try:
        fd = os.open(os.path.join(folder, LOCK), os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return False
    except BlockingIOError:
        return True
    finally:
        os.close(fd)


def boot_clock():
    """(id of this boot or "", seconds since then). Unlike the time of day, nothing sets this clock."""
    try:
        with open(BOOT_ID) as f:
            boot = f.read().strip()
    except OSError:
        boot = ""
    return boot, int(time.clock_gettime(time.CLOCK_BOOTTIME))


def clock_offset():
    """Time of day minus uptime: it changes only when the clock is set."""
    return time.time() - time.clock_gettime(time.CLOCK_BOOTTIME)


def _age(folder, data, now):
    """Seconds since the folder's manifest was written. Within one boot the uptime tells, not the time
    of day: a Raspberry Pi has no clock of its own while it is off, it starts with an old time and
    makes a step, of weeks perhaps, once it has a network. The file's time is then corrected, because
    after the next boot it is all there is."""
    path = os.path.join(folder, MANIFEST)
    age = now - os.path.getmtime(path)
    saved, (boot, up) = data.get("boot"), boot_clock()
    if not boot or not isinstance(saved, dict) or saved.get("id") != boot or not isinstance(saved.get("up"), int):
        return age
    real = up - saved["up"]
    if abs(age - real) > CLOCK_STEP:
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
            try:
                os.utime(fd, (now - real, now - real))
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError:
            pass                                    # not our file: no matter until the next boot
    return real


def prune(conf, now=None):
    """Remove, by the rules of `remove_folder`, work folders that are no longer needed:
    - failed scans (state scan-failed, or the FAILED_MARK of a folder from before 0.1.0) older than
      KEEP_FAILED_DAYS (0: never);
    - kept originals in WORKDIR/kept (state delivered) older than KEEP_ORIGINALS_DAYS.
    A stack that was scanned but not delivered is never removed. Returns the number removed."""
    now = time.time() if now is None else now
    root = conf["WORKDIR"]
    removed = 0
    rules = ((root, float(conf["KEEP_FAILED_DAYS"]), ("scan-failed",)),
             (os.path.join(root, KEPT), float(conf["KEEP_ORIGINALS_DAYS"]), ("delivered",)))
    for base, days, states in rules:
        if days <= 0 or not os.path.isdir(base):
            continue
        limit = days * 86400
        for name in sorted(os.listdir(base)):
            folder = os.path.join(base, name)
            if not name.startswith("scan-") or os.path.islink(folder) or not os.path.isdir(folder):
                continue
            legacy_mark = os.path.join(folder, FAILED_MARK)
            if os.path.isfile(os.path.join(folder, MANIFEST)):
                try:
                    data = read_manifest(folder)
                except JobError:
                    continue                            # not trusted: left alone (`jobs` lists it)
                if data["state"] not in states or not _age(folder, data, now) > limit:
                    continue
            elif base == root and os.path.isfile(legacy_mark) and not os.path.islink(legacy_mark):
                if not now - os.path.getmtime(legacy_mark) > limit:
                    continue
            else:
                continue
            try:
                held = _Held(_lock(folder))
            except (JobError, OSError):
                continue                                # in use, or not ours to lock
            try:
                _remove_legacy_or_job(folder, base, held)
                removed += 1
            except (JobError, OSError) as e:
                held.release()
                log("warn", "kind=prune result=failed folder=%s text=%s" % (folder, shlex.quote(str(e))))
    if removed:
        log("info", "kind=prune removed=%d keep_failed_days=%s keep_originals_days=%s"
            % (removed, conf["KEEP_FAILED_DAYS"], conf["KEEP_ORIGINALS_DAYS"]))
    return removed


class _Held:
    """The lock of a folder that is being removed, and its manifest (None: it has none)."""

    def __init__(self, fd, data=None):
        self.lock_fd = fd
        self.data = data

    def release(self):
        if self.lock_fd is not None:
            os.close(self.lock_fd)
            self.lock_fd = None


def _remove_legacy_or_job(folder, base, held):
    # a legacy folder (scan-YYYYMMDD-HHMMSS.random) is not named like a new job; it is accepted here
    # only through prune's own checks above, and only its own files are removed
    if JOB_DIR.match(os.path.basename(folder)):
        if os.path.isfile(os.path.join(folder, MANIFEST)):
            held.data = read_manifest(folder)
        remove_folder(folder, base, held)
    else:
        _remove_own(folder, held)


def free_mb(path):
    """Free space for this user on the file system of `path`, in MB (10^6 bytes)."""
    st = os.statvfs(path)
    return st.f_bavail * st.f_frsize // 1000000


def is_no_space(error):
    return isinstance(error, OSError) and error.errno in (errno.ENOSPC, errno.EDQUOT)
