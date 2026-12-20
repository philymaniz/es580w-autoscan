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
import secrets
import shlex
import signal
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
    to scan, "space" that WORKDIR is (nearly) full. The caller holds the scan lock.

    Each stack gets its own folder under WORKDIR. After a failure it stays, with the sides that
    were complete before it, and its path is in the log line; a side cut off by the failure is
    renamed *.jpg.partial and not used. A failure before the first complete side leaves nothing."""
    s = settings(conf, opts)
    root = conf["WORKDIR"]
    os.makedirs(root, exist_ok=True)
    reserve = int(conf["MIN_FREE_MB"])
    if reserve and jobs.free_mb(root) < reserve:
        raise ScanError("space", "only %d MB free in %s (MIN_FREE_MB=%d): no scan started"
                        % (jobs.free_mb(root), root, reserve))

    def before_side():
        # one statvfs call per side and nothing written: stop while there is still room to finish
        # the sides already scanned (their PDF needs about as much space again)
        if reserve and jobs.free_mb(root) < reserve // 2:
            raise ScanError("space", "less than %d MB free in %s: scan stopped" % (reserve // 2, root))

    job = jobs.create(root, s)
    job.started = time.monotonic()
    scanner = None
    try:
        scanner = esci2.Scanner(conf["USB_ID"], s["color_tables"])
        with scanner:
            scanned = scanner.scan(job.folder, s["scan_sides"], s["mode"], s["dpi"], s["quality"], before_side)
    except BaseException as e:
        error = ScanError("space", "disk full in %s: %s" % (root, e.strerror)) if jobs.is_no_space(e) else e
        _scan_failed(job, scanner.completed if scanner else [], error)
        if error is e:
            raise
        raise error from e
    if not scanned:
        jobs.remove_folder(job.folder, root, job)
        raise ScanError("empty", "no pages scanned")
    job.secs_scan = time.monotonic() - job.started
    job.save(state="scanned", sides=[os.path.basename(p[0]) for p in scanned])
    return job


def _scan_failed(job, completed, error):
    """Keep what is whole of a failed scan and say where it is; or, with nothing whole, remove the
    folder (it holds only files this program wrote)."""
    whole = {os.path.basename(p[0]) for p in completed}
    for name in os.listdir(job.folder):
        if jobs.SIDE_FILE.match(name) and name not in whole:
            os.rename(os.path.join(job.folder, name), os.path.join(job.folder, name + ".partial"))
    kind = error.kind if isinstance(error, ScanError) else "exception"
    text = str(error) if isinstance(error, ScanError) else repr(error)
    if not whole:
        try:
            jobs.remove_folder(job.folder, os.path.dirname(job.folder), job)
        except (jobs.JobError, OSError):
            job.save(state="scan-failed", error=text[:300])
            job.release()
        if kind != "empty":
            log("warn", "kind=scan result=failed reason=%s text=%s sides_kept=0" % (kind, shlex.quote(text)))
        return
    job.save(state="scan-failed", sides=sorted(whole), error=text[:300])
    job.release()
    log("warn", "kind=scan result=failed reason=%s text=%s sides_kept=%d workdir=%s todo=%s"
        % (kind, shlex.quote(text), len(whole), job.folder,
           shlex.quote("adf-autoscan finish %s makes a PDF of the kept sides" % job.folder)))


def finish(conf, job, output=True):
    """The part that needs no scanner: blank test and trim (when turned on), the PDF, delivery,
    the log line. Returns (PDF file name, where it went, sides scanned, pages kept).

    On failure the sides stay, the manifest says what failed (finish-failed, deliver-failed,
    deliver-uncertain), one log line says where they are, and the exception is raised again.
    The job's lock is released in every case."""
    started = getattr(job, "started", time.monotonic())
    d = job.data
    sides = job.side_paths()
    try:
        keep, dropped, trimmed = _pages(job, sides)
        size = sum(os.path.getsize(p) for p in keep)
        pdf_name = job.pdf_name()
        duplicate = False
        if not output:
            write_pdf(os.path.join(job.folder, pdf_name), keep, d["dpi"])
            job.save(state="kept-pdf")
            dest = job.folder
        elif conf["OUTPUT_CMD"]:
            pdf = os.path.join(job.folder, pdf_name)
            _check_room(conf["WORKDIR"], keep, "WORKDIR")
            write_pdf(pdf, keep, d["dpi"])
            job.save(state="delivering")            # from here on, a crash means: maybe delivered
            # exit status 0 means taken; from here on nothing may turn this into a failure (a retry
            # would deliver it twice). The PDF, if the command left it, goes with the work folder.
            dest = _run_output_cmd(conf, pdf)
        elif conf["OUTPUT_DIR"]:
            dest = conf["OUTPUT_DIR"]
            duplicate = _publish(dest, pdf_name, keep, d["dpi"])
        else:
            raise ScanError("usage", "neither OUTPUT_CMD nor OUTPUT_DIR is set")
    except BaseException as e:
        _finish_failed(conf, job, e)
        raise
    if output:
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
    BLANK=keep and TRIM=no nothing is decoded at all."""
    d = job.data
    keep, dropped, trimmed = [], 0, 0
    for path, _side, _sheet in sides:
        if d["blank"] != "drop" and d["trim"] != "yes":
            keep.append(path)
            continue
        width, height, _ = pages.jpeg_info(path)
        grey = pages.preview(path)
        if d["blank"] == "drop" and pages.is_blank(grey, width, d["dpi"], d["blank_contrast"], d["blank_margin_mm"]):
            dropped += 1
            continue
        if d["trim"] == "yes":
            bottom = pages.content_bottom(grey, width, height, d["dpi"], d["blank_contrast"], d["blank_margin_mm"])
            target = os.path.join(job.folder, os.path.basename(path)[:-len(".jpg")] + ".trim.jpg")
            if bottom <= height * (1 - pages.TRIM_MIN_SAVING) and pages.trim(path, target, width, bottom):
                path = target
                trimmed += 1
        keep.append(path)
    if not keep:                      # all blank: keep the first side, so nothing is lost silently
        keep = [sides[0][0]]
    return keep, dropped, trimmed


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
    SIGTERM, then SIGKILL; whether it delivered is then unknown (ScanError "deliver-uncertain")."""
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
    if code != 0:
        how = "was killed by signal %d" % -code if code < 0 else "exited with %d" % code
        raise ScanError("deliver", "OUTPUT_CMD %s %s" % (program, how))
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


def _finish_failed(conf, job, error):
    kind = error.kind if isinstance(error, ScanError) else "exception"
    state = {"deliver": "deliver-failed", "deliver-uncertain": "deliver-uncertain"}.get(kind, "finish-failed")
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
                if name.endswith((".trim.jpg", ".pdf", ".partial")):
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
    job = jobs.create(root, s, state="scanned", source=folder)
    job.save(sides=names)
    pdf_name, dest, sides, kept = finish(conf, job)
    note = (note + "; " if note else "") + "%s was only read and is left in place" % folder
    return pdf_name, dest, sides, kept, note


def _finish_job(conf, job, overrides, redeliver):
    state, note, refuse = job.data["state"], "", None
    if state == "delivered":
        refuse = "this job was delivered already"
    elif state in ("delivering", "deliver-uncertain") and not redeliver:
        refuse = ("the PDF of this job may have been delivered already (state %s): check where "
                  "OUTPUT_CMD puts it, then run finish again with --redeliver if it is not there" % state)
    elif state == "scanning":
        # the process that scanned it stopped without a word (power cut, kill): use what is whole
        job.data["sides"], skipped = _complete_sides(job.folder)
        if skipped:
            note = "incomplete sides not used: %s" % " ".join(skipped)
    if not refuse and not job.data["sides"]:
        refuse = "no complete scanned sides in %s" % job.folder
    if refuse:
        job.release()
        raise ScanError("usage", refuse)
    for key, value in overrides.items():
        if value:
            job.data[key] = value
    pdf_name, dest, sides, kept = finish(conf, job)
    return pdf_name, dest, sides, kept, note
