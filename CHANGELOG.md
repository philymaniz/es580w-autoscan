# Changelog

All notable changes to this project are written down here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/). The version itself is written in one place only:
`adf_autoscan/__init__.py` (`adf-autoscan --version`).

## [Unreleased]

## [0.2.0] - not yet released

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

## [0.1.0] - not yet released

First public release.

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
