# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 philymaniz
"""One stack in the feeder -> one PDF, delivered without overwriting anything.

The life of a stack (its work folder and manifest: see jobs.py):

    scan_sheets   the scanner pulls the stack through; each side is stored as the scanner sent it
    finish        blank test and trim (when turned on), the PDF, delivery; then the work folder is
                  removed (or, with KEEP_ORIGINALS_DAYS, moved to WORKDIR/kept)

Whatever fails, the scanned sides stay in the work folder with the reason in its manifest and in
the log line, and `adf-autoscan finish` can make and deliver the PDF later.
"""
import errno
import filecmp
import os
import re
import secrets
import shlex
import signal
import stat
import subprocess
import time

from . import esci2, jobs, pages
from .esci2 import ScanError
from .journal import log
from .pdf import write_pdf

# errors of os.link on a file system without hard links (FAT/exFAT, some network shares)
NO_HARD_LINKS = {errno.EPERM, errno.EOPNOTSUPP, errno.ENOTSUP, errno.EXDEV, errno.EMLINK, errno.ENOSYS}
STOP_WAIT = 10              # seconds a timed-out OUTPUT_CMD gets after SIGTERM before SIGKILL


def settings(conf, opts):
    """The settings one stack is scanned and finished with: the settings file, overridden by `opts`
    (dpi, quality, mode, sides, blank, color_tables, name). They go into the job's manifest."""
    def pick(key, conf_key):        # an option given as 0 or "" is an error, not "use the default"
        return opts[key] if opts.get(key) is not None else conf[conf_key]
    try:
        s = {"dpi": int(pick("dpi", "DPI")), "quality": int(pick("quality", "QUALITY")),
             "mode": pick("mode", "MODE"), "scan_sides": pick("sides", "SIDES"),
             "blank": pick("blank", "BLANK"), "trim": conf["TRIM"],
             "color_tables": pick("color_tables", "COLOR_TABLES"),
             "blank_contrast": int(conf["BLANK_CONTRAST"]), "blank_margin_mm": float(conf["BLANK_MARGIN_MM"]),
             "name": opts.get("name") or ""}
    except ValueError as e:
        raise ScanError("usage", "bad settings: %s" % e)
    if not (50 <= s["dpi"] <= 600 and 1 <= s["quality"] <= 100 and s["mode"] in ("color", "gray")
            and s["scan_sides"] in ("duplex", "simplex") and s["blank"] in ("drop", "keep")
            and s["trim"] in ("yes", "no") and s["color_tables"] in ("scanner", "own")
            and 1 <= s["blank_contrast"] <= 254
            and 0 <= s["blank_margin_mm"] <= 50 and (not s["name"] or jobs.NAME.match(s["name"]))):
        raise ScanError("usage", "bad settings: dpi %(dpi)s quality %(quality)s mode %(mode)s sides "
                        "%(scan_sides)s blank %(blank)s trim %(trim)s color_tables %(color_tables)s" % s)
    return s


def scan_stack(conf, opts):
    """Scan what is in the feeder and deliver one PDF: `scan_sheets`, then `finish`.

    Returns (PDF file name, where it went, sides scanned, pages kept). Raises ScanError; kind
    "empty" means there was nothing to scan. The caller holds the scan lock."""
    return finish(conf, scan_sheets(conf, opts), output=opts.get("output", True))


def scan_sheets(conf, opts):
    """The part that needs the scanner: pull the stack through and store each side as a JPEG file.

    Returns the job (locked) for `finish`. Raises ScanError; kind "empty" means there was nothing
    to scan, "space" that WORKDIR is (nearly) full; `fed` is False when no sheet has moved. The
    caller holds the scan lock.

    Each stack gets its own folder under WORKDIR. After a failure it stays, with the sides that
    were complete before it, and its path is in the log line; a side cut off by the failure is
    renamed *.jpg.partial and not used. A failure before the first complete side leaves no folder.

    The file WORKDIR/.feeding is there from before the first sheet moves until the last one is
    through. After a scan that failed or was cut off (power cut, killed) it stays: the feeder may
    hold the rest of the stack, and the service scans nothing until it has seen it empty."""
    s = settings(conf, opts)
    root = conf["WORKDIR"]
    os.makedirs(root, exist_ok=True)
    reserve = int(conf["MIN_FREE_MB"])
    if reserve and jobs.free_mb(root) < reserve:
        raise ScanError("space", "only %d MB free in %s (MIN_FREE_MB=%d): no scan started"
                        % (jobs.free_mb(root), root, reserve), fed=False)

    def before_side():
        # one statvfs call per side and nothing written: stop while there is still room to finish
        # the sides already scanned (their PDF needs about as much space again)
        if reserve and jobs.free_mb(root) < reserve // 2:
            raise ScanError("space", "less than %d MB free in %s: scan stopped" % (reserve // 2, root))

    scanner, marked = esci2.Scanner(conf["USB_ID"], s["color_tables"]), False
    try:
        marked = jobs.mark_feeding(root)
        job = _scan_into(jobs.create(root, s), root, scanner, s, before_side)
    except BaseException as e:
        if (marked and not scanner.feeding) or (isinstance(e, ScanError) and e.kind == "empty"):
            jobs.clear_feeding(root)            # nothing went in, or nothing is left
        if jobs.is_no_space(e):
            raise _disk_full(root, e, fed=False) from e
        raise
    jobs.clear_feeding(root)
    return job


def _scan_into(job, root, scanner, s, before_side):
    """Scan the stack into the new job's folder; the job, or ScanError (see `scan_sheets`)."""
    job.started = time.monotonic()
    scanned = None
    try:
        with scanner:
            scanned = scanner.scan(job.folder, s["scan_sides"], s["mode"], s["dpi"], s["quality"], before_side)
    except BaseException as e:
        if scanned and isinstance(e, Exception):
            # every side is on disk; only letting go of the scanner failed (switched off, unplugged)
            log("warn", "kind=release result=failed text=%s" % shlex.quote(str(e)))
        else:
            error = e
            if jobs.is_no_space(e):
                error = _disk_full(root, e, scanner.feeding)
            elif not scanner.feeding:
                if isinstance(e, OSError):                  # nothing but USB is in use up to here
                    error = ScanError("absent", "scanner not reachable: %s" % e, fed=False)
                elif isinstance(e, ScanError):
                    e.fed = False
            _scan_failed(job, scanner.completed, error)
            if error is e:
                raise
            raise error from e
    if not scanned:
        jobs.remove_folder(job.folder, root, job)
        raise ScanError("empty", "no pages scanned")
    job.secs_scan = time.monotonic() - job.started
    names = [os.path.basename(p[0]) for p in scanned]
    try:
        job.save(state="scanned", sides=names, side_bytes=job.side_sizes(names))
    except OSError as e:
        _no_manifest(job, e)                # every side is there: go on, the PDF may still have room
    return job


def _disk_full(root, error, fed):
    return ScanError("space", "disk full in %s: %s" % (root, error.strerror), fed)


def _no_manifest(job, error):
    """The manifest could not be written. The one before it still says "scanning", which is enough
    for `finish` to find the whole sides."""
    log("warn", "kind=manifest result=failed text=%s workdir=%s" % (shlex.quote(str(error)), job.folder))


def _scan_failed(job, completed, error):
    """Keep what is whole of a failed scan and say where it is; or, with nothing whole, remove the
    folder (it holds only files this program wrote). The disk may be what failed, so nothing here
    stops the log line, and the job's lock is let go in every case."""
    names = sorted(os.path.basename(p[0]) for p in completed)
    kind = error.kind if isinstance(error, ScanError) else "exception"
    text = str(error) if isinstance(error, ScanError) else repr(error)
    job.data["sides"] = names
    try:
        for name in os.listdir(job.folder):
            if jobs.SIDE_FILE.match(name) and name not in names:
                os.rename(os.path.join(job.folder, name), os.path.join(job.folder, name + ".partial"))
        if names:
            _sync_sides(job)
            job.save(state="scan-failed", side_bytes=job.side_sizes(names), error=text[:300])
        else:
            try:
                jobs.remove_folder(job.folder, os.path.dirname(job.folder), job)
            except (jobs.JobError, OSError):
                job.save(state="scan-failed", error=text[:300])
    except OSError as e:
        _no_manifest(job, e)
    finally:
        job.release()
    if names:
        log("warn", "kind=scan result=failed reason=%s text=%s sides_kept=%d workdir=%s todo=%s"
            % (kind, shlex.quote(text), len(names), job.folder,
               shlex.quote("adf-autoscan finish %s makes a PDF of the kept sides" % job.folder)))
    elif kind != "empty":
        log("warn", "kind=scan result=failed reason=%s text=%s sides_kept=0" % (kind, shlex.quote(text)))


def _sync_sides(job):
    """The sides are the only copy of the stack: on the disk with them before anything else. A disk
    that cannot do it is no reason to stop, the sides can still be read."""
    try:
        job.sync_sides()
    except OSError as e:
        log("warn", "kind=sync result=failed text=%s workdir=%s" % (shlex.quote(str(e)), job.folder))


def finish(conf, job, output=True):
    """The part that needs no scanner: blank test and trim (when turned on), the PDF, delivery,
    the log line. Returns (PDF file name, where it went, sides scanned, pages kept).

    On failure the sides stay, the manifest says what failed (finish-failed, deliver-failed,
    deliver-uncertain), one log line says where they are, and the exception is raised again.
    The job's lock is released in every case."""
    started = getattr(job, "started", time.monotonic())
    handed_over = False                 # OUTPUT_CMD may have the PDF
    d = job.data
    sides = job.side_paths()
    try:
        if job.source == job.folder:
            _sync_sides(job)            # here and not after the scan: the next stack does not wait for it
        keep, dropped, trimmed = _pages(job, sides)
        size = sum(os.path.getsize(p) for p in keep)
        pdf_name = job.pdf_name()
        duplicate = False
        if not output:
            _write_in_folder(os.path.join(job.folder, pdf_name), keep, d["dpi"])
            job.save(state="kept-pdf")
            dest = job.folder
        elif conf["OUTPUT_CMD"]:
            pdf = os.path.join(job.folder, pdf_name)
            _check_room(conf["WORKDIR"], keep, "WORKDIR")
            _write_in_folder(pdf, keep, d["dpi"])
            job.save(state="delivering")            # from here on, a crash means: maybe delivered
            # exit status 0 means taken; from here on nothing may turn this into a failure (a retry
            # would deliver it twice). The PDF, if the command left it, goes with the work folder.
            handed_over = True
            dest = _run_output_cmd(conf, pdf)
        elif conf["OUTPUT_DIR"]:
            dest = conf["OUTPUT_DIR"]
            duplicate = _publish(dest, pdf_name, keep, d["dpi"])
        else:
            raise ScanError("usage", "neither OUTPUT_CMD nor OUTPUT_DIR is set")
    except BaseException as e:
        _finish_failed(conf, job, e, handed_over)
        raise
    if output:
        if not conf["OUTPUT_CMD"]:
            _remove_old_parts(dest, job)
        _after_delivery(conf, job, pdf_name, len(keep))
    else:
        job.release()
    log("ok", "kind=scan result=ok id=%s file=%s sides=%d blank_dropped=%d trimmed=%d pages=%d bytes=%d "
        "dpi=%d quality=%d mode=%s color_tables=%s secs_scan=%d secs_total=%d to=%s%s"
        % (job.id, pdf_name, len(sides), dropped, trimmed, len(keep), size, d["dpi"], d["quality"],
           d["mode"], d.get("color_tables", "-"), getattr(job, "secs_scan", 0), time.monotonic() - started, shlex.quote(dest),
           " duplicate=already-delivered" if duplicate else ""))
    return pdf_name, dest, len(sides), len(keep)


def _pages(job, sides):
    """The JPEG files that go into the PDF: blank sides left out and sides trimmed, when turned on.
    A trimmed side is a new file (s0001A.trim.jpg): the scanner's file is never changed. With
    BLANK=keep and TRIM=no nothing is decoded at all. A side that cannot be looked at (damaged, no
    Pillow, no memory) goes in as it is: both are extras, and no reason to hold up the stack."""
    if job.data["blank"] != "drop" and job.data["trim"] != "yes":
        return [path for path, _side, _sheet in sides], 0, 0
    keep, dropped, trimmed, not_seen = [], 0, 0, []
    for path, _side, _sheet in sides:
        try:
            page = _look(job, path)
        except Exception as e:
            page = path
            not_seen.append("%s: %r" % (os.path.basename(path), e))
        if page is None:
            dropped += 1
        else:
            keep.append(page)
            trimmed += page != path
    if not_seen:
        log("warn", "kind=look result=failed id=%s sides=%d text=%s"
            % (job.id, len(not_seen), shlex.quote(not_seen[0][:300])))
    if not keep:                      # all blank: keep the first side, so nothing is lost silently
        keep = [sides[0][0]]
    return keep, dropped, trimmed


def _look(job, path):
    """The file to use for one side: None when it is blank, its trimmed copy, or `path` itself."""
    d = job.data
    width, height, _ = pages.jpeg_info(path)
    grey = pages.preview(path)
    if d["blank"] == "drop" and pages.is_blank(grey, width, d["dpi"], d["blank_contrast"], d["blank_margin_mm"]):
        return None
    if d["trim"] == "yes":
        bottom = pages.content_bottom(grey, width, height, d["dpi"], d["blank_contrast"], d["blank_margin_mm"])
        target = os.path.join(job.folder, os.path.basename(path)[:-len(".jpg")] + ".trim.jpg")
        if bottom <= height * (1 - pages.TRIM_MIN_SAVING) and pages.trim(path, target, width, bottom):
            return target
    return path


def _check_room(folder, files, label):
    """ScanError("space") when the file system of `folder` clearly has no room for a PDF made of
    `files` (about their size). A file system that cannot tell is not held up here; a write that
    then fails with ENOSPC is handled where it happens."""
    need = sum(os.path.getsize(p) for p in files) // 1000000 + 1
    try:
        free = jobs.free_mb(folder)
    except OSError:
        return
    if free < need:
        raise ScanError("space", "%s has %d MB free, the PDF needs about %d MB" % (label, free, need))


def _write_in_folder(pdf, files, dpi):
    """Write the PDF into the work folder; no half file stays when that fails (disk full)."""
    try:
        write_pdf(pdf, files, dpi)
    except BaseException as e:
        try:
            os.unlink(pdf)
        except OSError:
            pass                                    # not even begun; the first error is the one to report
        if jobs.is_no_space(e):
            raise ScanError("space", "WORKDIR is full: %s" % e.strerror) from e
        raise


def _publish(out_dir, pdf_name, files, dpi):
    """Write the PDF into OUTPUT_DIR under a unique hidden name, then give it its final name in one
    step that never replaces a file: os.link fails when the name exists. A program watching the
    folder (Paperless-ngx) never sees half a PDF, and no existing file is overwritten.

    If a file of that name is already there with the same content (a retry of a delivery whose end
    was not recorded), it counts as delivered (returns True); with other content the delivery fails
    and the sides stay. On a file system without hard links the name is given by a rename after a
    check that it is free; check and rename are two steps there, which matters only for two writers
    of the same name (the random part of the job id makes that practically impossible)."""
    _check_room(out_dir, files, "OUTPUT_DIR")
    final = os.path.join(out_dir, pdf_name)
    try:
        part, fd = _new_part(out_dir, pdf_name)
        try:
            with os.fdopen(fd, "wb") as f:
                write_pdf(f, files, dpi)
                f.flush()
                os.fsync(f.fileno())                # on disk before it gets a name anybody acts on
            try:
                os.link(part, final)
                return False
            except FileExistsError:
                return _same_file(part, final)
            except OSError as e:
                if e.errno not in NO_HARD_LINKS:
                    raise
            if os.path.lexists(final):
                return _same_file(part, final)
            os.rename(part, final)
            return False
        finally:
            jobs.sync_folder(out_dir)               # the name too, before the sides are removed
            try:
                os.unlink(part)
            except FileNotFoundError:
                pass
    except OSError as e:
        if jobs.is_no_space(e):
            raise ScanError("space", "OUTPUT_DIR is full: %s" % e.strerror) from e
        raise


def _new_part(out_dir, pdf_name):
    """A new hidden temporary file in `out_dir`, opened with O_EXCL: a name that exists (another
    job's temporary file, however unlikely) is never opened, it is skipped."""
    for _ in range(5):
        part = os.path.join(out_dir, ".%s.%s.part" % (pdf_name, secrets.token_hex(4)))
        try:
            return part, os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o640)
        except FileExistsError:
            continue
    raise ScanError("deliver", "no free temporary file name in OUTPUT_DIR")


def _remove_old_parts(out_dir, job):
    """The temporary files that earlier attempts at this very stack left in OUTPUT_DIR because they were
    killed (power cut). The id in the name is the job's own and its lock is held, so nobody is writing
    them. Only called once the PDF is delivered, and never a reason to fail."""
    ours = re.compile(r"\.scan_%s(_[A-Za-z0-9_-]{1,40})?\.pdf\.[0-9a-f]{8}\.part" % re.escape(job.id))
    try:
        for name in os.listdir(out_dir):
            path = os.path.join(out_dir, name)
            if ours.fullmatch(name) and stat.S_ISREG(os.lstat(path).st_mode):
                os.unlink(path)
                log("info", "kind=cleanup result=ok text=%s" % shlex.quote("half PDF of an earlier attempt removed: " + name))
    except OSError:
        pass                        # a folder that may be written to but not listed, for example


def _same_file(part, final):
    if filecmp.cmp(part, final, shallow=False):
        return True
    raise ScanError("deliver", "%s is already in OUTPUT_DIR with other content; nothing overwritten"
                    % os.path.basename(final))


def _run_output_cmd(conf, pdf):
    """Run OUTPUT_CMD with the PDF's path as last argument, without a shell, for at most
    OUTPUT_CMD_TIMEOUT seconds (0: no limit). Exit status 0 means the PDF was taken (copied or
    moved away). The log names the program only, never its arguments (they may hold a password).
    A command that runs too long is stopped with everything it started (its own process group):
    SIGTERM, then SIGKILL; whether it delivered is then unknown (ScanError "deliver-uncertain"), as it
    is when somebody else killed it."""
    argv = shlex.split(conf["OUTPUT_CMD"]) + [pdf]
    program = os.path.basename(argv[0])
    limit = float(conf["OUTPUT_CMD_TIMEOUT"]) or None
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, start_new_session=True)
    except OSError as e:
        raise ScanError("deliver", "OUTPUT_CMD %s cannot be started: %s" % (program, e.strerror))
    try:
        code = proc.wait(timeout=limit)
    except subprocess.TimeoutExpired:
        _stop(proc)
        raise ScanError("deliver-uncertain", "OUTPUT_CMD %s took longer than %d s and was stopped; it may "
                        "have delivered the PDF" % (program, limit))
    except BaseException:
        _stop(proc)
        raise
    if code < 0:
        raise ScanError("deliver-uncertain", "OUTPUT_CMD %s was killed by signal %d; it may have delivered "
                        "the PDF" % (program, -code))
    if code != 0:
        raise ScanError("deliver", "OUTPUT_CMD %s exited with %d" % (program, code))
    return program


def _stop(proc):
    """End a command and everything it started (its process group): SIGTERM, then SIGKILL."""
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(timeout=STOP_WAIT)
    except (ProcessLookupError, subprocess.TimeoutExpired):
        pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)         # the command, if still there, and its children
    except ProcessLookupError:
        pass
    proc.wait()


def _finish_failed(conf, job, error, handed_over):
    kind = error.kind if isinstance(error, ScanError) else "exception"
    # once OUTPUT_CMD runs, only its own exit status says that it did not deliver; anything else that
    # ends it (Ctrl-C) leaves that open
    state = {"deliver": "deliver-failed", "deliver-uncertain": "deliver-uncertain"}.get(
        kind, "deliver-uncertain" if handed_over else "finish-failed")
    text = str(error) if isinstance(error, ScanError) else repr(error)
    try:
        if job.source != job.folder:
            # recovery of a folder this program does not own: its temporary job holds nothing that
            # is needed again (the sides are in the source folder, which is left as it was)
            jobs.remove_folder(job.folder, conf["WORKDIR"], job)
            where = job.source
        else:
            job.save(state=state, error=text[:300])
            where = job.folder
    except (jobs.JobError, OSError):
        where = job.folder
    finally:
        job.release()
    todo = "fix the cause, then: adf-autoscan finish %s" % where
    if state == "deliver-uncertain":
        todo = "check whether the PDF arrived; if not: adf-autoscan finish --redeliver %s" % where
    log("crit", "kind=scan result=failed reason=%s state=%s text=%s workdir=%s todo=%s"
        % (kind, state, shlex.quote(text), where, shlex.quote(todo)))


def _after_delivery(conf, job, pdf_name, page_count):
    """The PDF is delivered: remove the work folder, or move it to WORKDIR/kept with the scanner's
    original files when KEEP_ORIGINALS_DAYS is set. A failure here is logged as a warning; it
    never turns a delivered PDF into a failed job (that could deliver it twice)."""
    root = conf["WORKDIR"]
    try:
        if float(conf["KEEP_ORIGINALS_DAYS"]) > 0 and job.source == job.folder:
            for name in os.listdir(job.folder):
                if (name.endswith((".trim.jpg", ".pdf", ".partial"))
                        and jobs.is_own_file(job.folder, name, job.data)):
                    os.remove(os.path.join(job.folder, name))
            job.save(state="delivered", pdf=pdf_name, pages=page_count)
            kept = os.path.join(root, jobs.KEPT)
            os.makedirs(kept, exist_ok=True)
            os.rename(job.folder, os.path.join(kept, os.path.basename(job.folder)))
        else:
            jobs.remove_folder(job.folder, root, job)
    except (jobs.JobError, OSError) as e:
        try:
            job.save(state="delivered", pdf=pdf_name, pages=page_count)
        except OSError:
            pass
        log("warn", "kind=cleanup result=failed text=%s workdir=%s" % (shlex.quote(str(e)), job.folder))
    finally:
        job.release()


def _complete_sides(folder):
    """Side files in `folder` that are regular files (not symlinks) and whole JPEGs, and the names
    of the ones left out."""
    good, skipped = [], []
    for name in sorted(os.listdir(folder)):
        if not jobs.SIDE_FILE.match(name):
            continue
        path = os.path.join(folder, name)
        if os.path.islink(path) or not os.path.isfile(path) or not pages.is_complete(path):
            skipped.append(name)
        else:
            good.append(name)
    return good, skipped


def _whole_sides(job):
    """The same for the sides in the job's manifest: missing, empty, or not of the size they had
    after the scan (manifests up to 0.2.0 do not record it) means a power cut took a part."""
    sizes = job.data.get("side_bytes", {})
    good, skipped = [], []
    for name in job.data["sides"]:
        path = os.path.join(job.folder, name)
        size = os.path.getsize(path) if os.path.isfile(path) and not os.path.islink(path) else 0
        if size and size == sizes.get(name, size):
            good.append(name)
        else:
            skipped.append(name)
    return good, skipped


def finish_folder(conf, folder, dpi=None, blank=None, name=None, redeliver=False):
    """Make and deliver the PDF of a stack that was scanned but not delivered, or of the sides a
    failed scan left. Returns (PDF file name, where it went, sides found, pages kept, note).

    A job folder in WORKDIR with a valid manifest is finished with the settings it was scanned with
    (`dpi`, `blank`, `name` override them) and removed after delivery like any other job.
    Any other folder (one from before version 0.1.0, one moved elsewhere, one whose manifest cannot
    be trusted) is only read: its whole sides (s0001A.jpg ...) go into a PDF made in a new job
    folder, and the folder itself is left exactly as it was, for its owner to remove."""
    if os.path.islink(os.path.normpath(folder)):
        raise ScanError("usage", "%s is a symlink: give the folder itself" % folder)
    if not os.path.isdir(folder):
        raise ScanError("usage", "%s is not a folder" % folder)
    folder = os.path.abspath(folder)
    root = conf["WORKDIR"]
    overrides = {"dpi": dpi, "blank": blank, "name": name}
    note = ""
    if jobs.is_job_folder(folder, root):
        try:
            job = jobs.open_job(folder, root)
        except jobs.JobBusy as e:
            raise ScanError("busy", str(e))
        except jobs.JobError as e:
            job, note = None, "manifest not used (%s)" % e
        if job is not None:
            return _finish_job(conf, job, overrides, redeliver)
    names, skipped = _complete_sides(folder)
    if skipped:
        note = (note + "; " if note else "") + "incomplete sides not used: %s" % " ".join(skipped)
    if not names:
        raise ScanError("usage", "no complete scanned sides (s0001A.jpg ...) in %s" % folder)
    s = settings(conf, {k: v for k, v in overrides.items() if v})
    job = jobs.create(root, s, state="scanned", source=folder, sides=names)
    pdf_name, dest, sides, kept = finish(conf, job)
    note = (note + "; " if note else "") + "%s was only read and is left in place" % folder
    return pdf_name, dest, sides, kept, note


def _finish_job(conf, job, overrides, redeliver):
    state, skipped, refuse = job.data["state"], [], None
    if state == "delivered":
        refuse = "this job was delivered already"
    elif state in ("delivering", "deliver-uncertain") and not redeliver:
        refuse = ("the PDF of this job may have been delivered already (state %s): check where "
                  "OUTPUT_CMD puts it, then run finish again with --redeliver if it is not there" % state)
    elif state == "scanning":
        # the process that scanned it stopped without a word (power cut, kill): use what is whole
        job.data["sides"], skipped = _complete_sides(job.folder)
    else:
        job.data["sides"], skipped = _whole_sides(job)
    if not refuse and not job.data["sides"]:
        refuse = "no complete scanned sides in %s" % job.folder
    if refuse:
        job.release()
        raise ScanError("usage", refuse)
    job.data["pdfs"] = sorted(jobs.own_pdfs(job.data))      # `--no-output` left one under the old name
    for key, value in overrides.items():
        if value:
            job.data[key] = value
    pdf_name, dest, sides, kept = finish(conf, job)
    return pdf_name, dest, sides, kept, "incomplete sides not used: %s" % " ".join(skipped) if skipped else ""
