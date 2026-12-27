# Changelog

All notable changes to this project are written down here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/). The version itself is written in one place only:
`adf_autoscan/__init__.py` (`adf-autoscan --version`).

## [0.2.3] - 2026-12-27

### Fixed

- Every scan failed with "image block without a side" in 0.2.0 to 0.2.2: while the paper is on its way, and between
  sides, the ES-580W answers a request for image data with an empty reply, and that was taken for an error. The scan
  asks again now, for up to a minute.

## [0.2.2] - 2026-12-25

### Fixed

- Ctrl-C in a `scan` or `finish` by hand while `OUTPUT_CMD` was running was recorded as
  `finish-failed`, although the command may have delivered the PDF already, so the next `finish`
  delivered it a second time. It is now `deliver-uncertain`, as after a timeout: look whether the PDF
  arrived, and use `--redeliver` if it did not.
- With `KEEP_ORIGINALS_DAYS`, every file in the work folder that ended in `.pdf`, `.trim.jpg` or
  `.partial` was deleted after the delivery, also one you had put there. Without it, a PDF of yours
  was deleted when its name looked like one of this program (`scan_<date>-<time>-<random>_signed.pdf`,
  for example). Only files the program made itself are deleted now. A folder that holds anything else
  stays, with a warning in the log.
- A failed scan could be removed long before `KEEP_FAILED_DAYS` when the system clock was set forward,
  as on a Raspberry Pi that was off for some weeks and got the right time only after the scan. The age
  now goes by the uptime (`boot` in `job.json`), and the date of the folder's manifest is corrected
  when the clock was set. The same goes for `KEEP_ORIGINALS_DAYS`.
- `nan` and `inf` passed for numbers in the settings file; with `KEEP_FAILED_DAYS=nan` every failed
  scan was removed at once. They are refused at start now, like any other bad value (for ever is `0`).
- `--config FILE` with a file that does not exist went on with the built-in defaults, and so with
  another `WORKDIR` and output than you meant. It is an error now (exit 2). A missing
  `/etc/default/adf-autoscan` still means the defaults.
- `--config FILE` without a command ended in a Python traceback; it prints the help.
- A name with letters outside a-z (`reçu`) was accepted: `scan` then failed with an unclear message,
  and `finish` wrote it into `job.json`, which made that file invalid. It is refused with the other bad
  names.
- A service that was told to stop still started to scan a stack that had just been put in, and went on
  with the next one as long as there was paper. It now finishes the stack it is scanning and leaves the
  rest in the feeder for the next start.
- A power cut (or a kill) while the PDF was written left a hidden `.scan_....part` in `OUTPUT_DIR` for
  good, up to the size of the whole stack. The next `finish` of that stack removes it.
- `systemctl stop` or `restart` also stopped an `OUTPUT_CMD` that was running, in the middle of its work,
  and the stack became `deliver-failed`. The unit has `KillMode=mixed` now: only the service gets the
  signal, and it waits for the command as it always did for the scan.
- An `OUTPUT_CMD` killed by a signal (no memory left, for example) may have delivered the PDF before
  that, but a plain `finish` ran it again. It is `deliver-uncertain` now, like one that timed out.
- `install.sh` overwrote a udev rule that was edited for another scanner, which could then not be opened
  after an upgrade. An edited rule is kept, with a note.

## [0.2.1] - 2026-12-25

### Fixed

- A scanner switched off or unplugged right after the last sheet failed the whole stack: every side
  was stored, but the goodbye to the scanner ended in a USB error, so no PDF was made and the sides
  were removed as a failed scan after `KEEP_FAILED_DAYS`. The PDF is now made
  (`kind=release result=failed` in the log). An error in the goodbye also no longer hides the error
  that ended a scan, such as a jam.
- "Feeder empty" from the scanner in the middle of a side passed for "nothing to scan": the sheet had
  gone through, but nothing was logged and the service did not wait for an empty feeder. It is now a
  failed scan like any other.
- A power cut in the minutes after a scan could take the whole stack, because nothing made the system
  write the sides to the disk: they came back empty or cut short, `finish` failed on an empty one for
  good, and it put a cut one into the PDF without a word. The sides are now synced before the PDF is
  made (in the background, the next stack does not wait for it), their sizes are in the manifest
  (`side_bytes`), and `finish` leaves out and names a side that is not whole.
- After a power cut the manifest could be older than what had been done, so a PDF already handed to
  `OUTPUT_CMD` could be delivered a second time, and a PDF in `OUTPUT_DIR` could lose its name after
  the sides were removed. Both are now synced in that order.
- When the disk refused the manifest (full, or gone read-only) at the end of a scan, a stack that was
  scanned completely got no PDF, or a failed one no log line with its folder, and `finish` said the
  folder was in use until the service was restarted. The PDF is now made all the same, the folder is
  always named, and the lock is let go. A disk that is full before a scan leaves no empty work
  folder behind and is reported as `reason=space`.
- A scan that failed before the first sheet moved (the cover opened, the scanner switched off, or
  another program using it for a moment, right after the paper went in) made the service wait for an
  empty feeder: the stack lay there, untouched, until somebody took it out and put it back. It is
  now tried again at the next poll (`kind=retry`), at most three times in a row.
- After a scan stopped for lack of space, taking the stack out did not count while the disk was still
  low, so the stack put back in was not scanned when there was room again.
- The rest of a half-fed stack could still be scanned as a new document, delivered without its first
  pages: after a restart of the service or a power cut, and after a jam in an `adf-autoscan scan` by
  hand. The empty file `WORKDIR/.feeding` now marks a stack that did not get to its end, and the
  service waits for an empty feeder in all of these cases. **A restart no longer ends that wait**:
  take the paper out, or scan the rest on purpose with `adf-autoscan scan`.
- With `OUTPUT_CMD` (or `--no-output`), a disk that filled up while the PDF was written kept the half
  PDF in the work folder, and with it the last of the space. It is removed, and the reason is
  `space`, as with `OUTPUT_DIR`.
- With `BLANK=drop` or `TRIM=yes`, one side that Pillow could not decode kept the whole stack from
  being delivered, and `finish` failed on it again each time; so did a missing Pillow. Such a side
  now goes into the PDF as it is (`kind=look result=failed` in the log).

## [0.2.0] - 2026-12-20

### Changed

- Licence: GNU GPL version 3 or (at your option) any later version (`GPL-3.0-or-later`); up to
  0.1.0 the program was GPL version 2 only. `LICENSE` holds the version 3 text.
- The scanner protocol code (`adf_autoscan/esci2.py`) is rewritten from the scanner's own replies
  (INFO, CAPA, RESA and the replies during a scan); it no longer derives from SANE's `epsonds`
  backend. The parameter block now follows the order of the scanner's own RESA reply.
- Colour: by default the program sends no tone tables and no colour matrix, so the scanner uses its
  own defaults (setting `COLOR_TABLES=scanner`). The tables and matrix taken from SANE are gone.

### Added

- `COLOR_TABLES=own` and `adf-autoscan scan --color-tables scanner|own`: tone tables (a levels
  stretch) and a colour matrix (a slight saturation lift) computed by the program
  (`adf_autoscan/color.py`). The job manifest and the `kind=start` and `kind=scan` log lines
  record the choice (`color_tables`).
- `adf-autoscan --config FILE`: read the settings from FILE instead of `/etc/default/adf-autoscan`
  (for a second, test installation next to the service).

### Removed

- `adf_autoscan/sane_tables.py`.

### Fixed

- A comment after a value in the settings file (`LOCK_FILE=/path/.lock   # shared`) was kept as
  part of the value, so the service used a file of that literal name. A ` #` after a value now
  starts a comment, as in a shell file; a `#` inside a word or inside quotes is kept.

## [0.1.0] - 2026-12-20

First public version; 0.2.0 replaced it the same day.

### Added

- Paper-triggered scanning for the Epson ES-580W over USB (ESC/I-2, no SANE): the service polls the
  feeder sensor, scans each stack put in (duplex, 600 dpi, colour, JPEG quality 100) and makes one
  PDF per stack, with the scanner's JPEG data stored unchanged.
- Delivery to a folder (`OUTPUT_DIR`) or a command (`OUTPUT_CMD`), with `OUTPUT_CMD_TIMEOUT`
  (default 900 s; the command and everything it started are stopped).
- Commands `probe`, `scan`, `finish`, `jobs`, `run` and `--version`; the version is in the
  `kind=start` log line.
- A `job.json` in every work folder: the stack's settings, its complete sides, the program version
  and its state. `finish` makes a PDF with the settings the stack was scanned with.
- `adf-autoscan jobs`: lists the stacks that wait for someone, read-only.
- Free-space protection (`MIN_FREE_MB`, default 500): no scan starts below it, a running scan stops
  below half of it and keeps its sides, and the output file system is checked before a PDF is
  written.
- A bounded queue (`MAX_PENDING`, default 2): when that many stacks wait for their PDF, the next one
  waits in the feeder and is scanned by itself when there is room. `kind=alive` shows `pending=`,
  `hold=` and `free_mb=`.
- Optional `KEEP_ORIGINALS_DAYS` (default 0 = off): keeps the scanner's sides of delivered stacks
  for a number of days in `WORKDIR/kept/`.
- Blank-test settings `BLANK_CONTRAST` (30) and `BLANK_MARGIN_MM` (3).
- Tests with drawn 600 dpi pages (stamps, signatures, pencil, shadows, dust, show-through), and a
  checklist for tests on a real scanner (`docs/hardware-test.md`).

### Changed

- New installs keep every side at full size: `BLANK=keep` and `TRIM=no` are the defaults. A
  settings file from an earlier version keeps its values; the installer points out `BLANK=drop` and
  `TRIM=yes`.
- The blank test looks for small areas of ink (cells of about 2.5 mm) against the paper's own
  brightness instead of counting dark pixels over the whole page. The old test took a page with only
  "PAID" or "APPROVED" on it, a signature or a short line of text for blank. The trim line uses the
  same test and no longer ignores the bottom of the page.
- PDF names carry a random part chosen when the scan starts:
  `scan_<date>-<time>-<6 hex digits>[_name].pdf`.

### Fixed

- A PDF never replaces an existing file: it is published with a hard link, which fails when the
  name exists. Two stacks in the same second used to overwrite each other.
- `finish` on a folder that the program did not make (or a work folder of an earlier version) only
  reads it; it used to delete the whole folder after delivery, including files of other programs.
  Work folders are removed file by file, and only when every file in them is one the program wrote.
- A delivery that may have worked (stopped during delivery, or `OUTPUT_CMD` timed out) is not
  delivered again by itself; `finish --redeliver` does it after a check.
- Temporary PDF files have unique names and are removed when a delivery fails, also when the disk
  is full.
