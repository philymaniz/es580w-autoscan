# es580w-autoscan

Put paper in the feeder, get one PDF: a small Linux service for an Epson sheet-fed scanner on USB
(tested: **ES-580W**). It watches the feeder sensor. When a stack goes in it scans the whole stack,
both sides, at the scanner's full quality, and hands one PDF per stack to a folder or a command (for
example a Paperless-ngx consume folder).

The repository is named after the scanner it is tested with; the program, its service and its
settings are called `adf-autoscan`. Version: `adf-autoscan --version` (changes: `CHANGELOG.md`).

    git clone https://github.com/philymaniz/es580w-autoscan.git
    cd es580w-autoscan && sudo sh install.sh

Why it exists: the ES-580W's own "Scan to Computer" and button presses need Epson's desktop software,
which does not run on a small ARM board, and SANE reports no button events for this model. Polling
the feeder's paper sensor over USB needs neither.

## Quality

The scanner compresses on the device: it only sends JPEG (CAPA `#FMTLISTJPG`). There is no raw or
lossless mode. So the best possible result is the scanner's JPEG at quality 100, stored unchanged.
That is what this tool does:

- asks for 600 dpi (the maximum), 24-bit colour, JPEG quality 100 (the scanner's own default is 90);
- writes each side's JPEG data byte for byte into the PDF (`/DCTDecode`), never decoding and
  re-encoding it (scanimage would re-encode at quality 75);
- if you turn trimming on, cuts white space off the bottom of short pages with `jpegtran -crop`,
  which drops whole coded blocks and does not re-compress anything.

## Colour

The scanner applies its colour correction before it compresses a side, so it has to be chosen
before the scan (setting `COLOR_TABLES`, or `adf-autoscan scan --color-tables ...` for one stack):

- `scanner` (default): the program sends no tone tables and no colour matrix. The scanner keeps its
  own defaults (straight tone tables, no colour mixing) on top of its built-in gamma 1.8.
- `own`: tone tables and a colour matrix computed by this program (`adf_autoscan/color.py`): a levels
  stretch (input 8 and below is black, 240 and above is white, straight in between), so paper that
  the sensor sees slightly grey comes out white; and a slight saturation lift (15 %, grey stays
  grey). Whiter paper usually means smaller files and a clearer blank test.

To compare the two on your own paper, scan the same sheets once with each:
`adf-autoscan scan --no-output --color-tables scanner` and `... --color-tables own`.

## Safe defaults, and what the two guesses do

Out of the box **every side the scanner sends is in the PDF, at its full size** (`BLANK=keep`,
`TRIM=no`). Two optional features change the content of the PDF, and both are guesses made by
looking at a small preview of each side:

- `BLANK=drop` leaves out sides that look blank (the empty backs of single-sided sheets);
- `TRIM=yes` cuts the white space below the last content of a page (short receipts).

Both look for marks that are at least `BLANK_CONTRAST` grey levels darker than the paper and that
fill part of a square of about 2.5 mm. On test pages at 600 dpi this catches a single short word, a
"PAID" stamp, a thin signature and faint pencil, and ignores paper texture, dust, feeder shadows
and print showing through from the other side (`tests/test_blank.py`). It is still a guess:

- a mark fainter than `BLANK_CONTRAST` (very light pencil, a pale highlighter, a faint watermark)
  is not seen;
- the blank test ignores a strip of `BLANK_MARGIN_MM` along all four edges, where feeder shadows are,
  so a mark only inside that strip is not seen (a tiny page number right at the edge);
- trimming keeps about 10 mm of white below the last content it finds (at least 7.5 mm below the
  last ink); content it does not see (as above) below that line is cut off. A mark at the very bottom edge stops the trim.

When every side of a stack looks blank, the first one is kept, so a stack never vanishes without a
trace. No setting can promise that a blank test never drops a page with something on it.

**For an archive** (legal, medical, tax papers, anything signed or stamped): keep the defaults.

    BLANK=keep
    TRIM=no

**For convenience** (letters and receipts, where an empty back now and then is the bigger nuisance):

    BLANK=drop
    TRIM=yes
    # optional: keep the scanner's original sides for 14 days after delivery, to check the PDFs
    KEEP_ORIGINALS_DAYS=14

`adf-autoscan scan --keep-blank` / `--drop-blank` choose for one stack.

## Small machines

Made for a Raspberry Pi Zero W (512 MB). The full 600 dpi page is never decoded: the blank test and
the trim line use a 1/4 scale grey decode (about 2 MB for a letter page), which the JPEG decoder makes
without building the full image. With the defaults (`BLANK=keep`, `TRIM=no`) the sides are not
decoded at all. The PDF is written one page at a time, so a 100-sheet stack needs no more memory
than one. Making the PDF can take a Pi Zero longer than the scan itself, so the service does it on
a second thread and the scanner moves on to the next stack.

## Using it

Put the whole stack in the feeder, face down, top edge first: one stack becomes one PDF, however
many sheets it has. Scanning starts a few seconds after the paper goes in (`SETTLE`), so there is
time to straighten the stack. For two documents, wait until the last sheet of the first stack is
out, then put in the second: the PDF of the first is made in the background while the second is
scanned. (Paper added while a stack is still running becomes part of that stack.)

Which way round: as the scanner's manual says, printed side **away from you** (towards the tray),
top edge down, page 1 at the back against the tray. The scanner takes the sheet lying against the
tray first. A stack put in facing you comes out in reverse order, with each back before its front.

After a jam or a double feed the service scans nothing until it has seen the feeder **empty** once,
so the rest of a half-fed stack is not scanned as a new document. Take all the paper out, wait a
second or two, and put the whole stack back in (while it waits, the service looks at the feeder every
second and logs `kind=wait result=cleared` when it has seen it empty). The sides scanned before the
failure are kept (below).

A restart of the service does not end this wait. The service also waits after a power cut in the
middle of a scan, and after a scan started by hand that failed part way (`kind=wait
reason=interrupted`); the empty file `WORKDIR/.feeding` is what tells it. If you do want just the
rest that is still in the feeder, run `adf-autoscan scan`.

When a scan failed before the first sheet moved (the cover was open, the scanner was switched off or
in use at that moment), leave the stack where it is: the service tries again by itself
(`kind=retry`).

## Commands

    adf-autoscan probe [-v]      paper in the feeder? exit 0 paper, 1 empty, 2 cover open, 3 busy/absent, 4 error
    adf-autoscan scan [options]  scan the stack now (--simplex --gray --dpi N --quality Q --keep-blank
                                 --drop-blank --color-tables scanner|own --no-output [name])
    adf-autoscan finish FOLDER   make and deliver the PDF of a work folder that was not delivered
                                 (--dpi N --keep-blank --drop-blank --redeliver [name])
    adf-autoscan jobs            list the work folders: stacks not delivered, failed scans, kept originals
    adf-autoscan run             the service: poll every POLL seconds, wait SETTLE seconds, scan, repeat
    adf-autoscan --version
    adf-autoscan --config FILE ...   use FILE instead of /etc/default/adf-autoscan (an error if it is not there)

`adf-autoscan -h` and `adf-autoscan scan -h` list everything. Run them as the service user, so the
files they make belong to it: `sudo -u adfscan adf-autoscan jobs`.

## Settings

`/etc/default/adf-autoscan` (example with every key: `adf-autoscan.conf.example`). A missing key
keeps its default. A value is one word, or quoted like a shell variable; `OUTPUT_CMD` may be a whole
command line (`OUTPUT_CMD=/usr/local/bin/upload --to archive`), split like a shell would split it.
A ` #` after a value starts a comment, as in a shell file (`DPI=300   # dots per inch`); a `#` inside
a word or inside quotes is part of the value.
The service checks every value at start; a bad one stops it with `kind=start result=failed` naming
the key, and systemd tries again every 10 seconds.

| Key | Default | Meaning |
|---|---|---|
| `USB_ID` | `04b8:017f` | the scanner's vendor:product id (`lsusb`) |
| `DPI` | `600` | 50-600 |
| `QUALITY` | `100` | JPEG quality asked of the scanner, 1-100 |
| `MODE` | `color` | `color` or `gray` |
| `SIDES` | `duplex` | `duplex` or `simplex` |
| `COLOR_TABLES` | `scanner` | colour correction: `scanner` (the scanner's own defaults) or `own` (tone tables and colour matrix computed by this program); see "Colour" |
| `BLANK` | `keep` | `keep` every side, or `drop` sides that look blank (a guess, see above) |
| `BLANK_CONTRAST` | `30` | grey levels darker than the paper a mark must be to count (1-254); lower sees fainter marks, and more noise |
| `BLANK_MARGIN_MM` | `3` | edge strip the blank test ignores (feeder shadows), 0-50 |
| `TRIM` | `no` | `yes` cuts white space below the content of short pages (a guess, see above) |
| `WORKDIR` | `/var/local/adf-autoscan` | where the sides are kept until the stack's PDF is delivered |
| `LOCK_FILE` | `WORKDIR/scan.lock` | the scanner lock (below) |
| `OUTPUT_DIR` | `/var/local/adf-autoscan/out` after install | folder the PDFs go to |
| `OUTPUT_CMD` | empty | instead of `OUTPUT_DIR`: a command that gets the PDF's path as its last argument |
| `OUTPUT_CMD_TIMEOUT` | `900` | seconds `OUTPUT_CMD` may run before it is stopped; 0 = no limit |
| `MIN_FREE_MB` | `500` | free space to keep in `WORKDIR` (see "Storage") |
| `MAX_PENDING` | `2` | stacks waiting for their PDF before the next scan waits (see "Storage") |
| `KEEP_FAILED_DAYS` | `7` | days to keep the sides of a failed scan; 0 = for ever |
| `KEEP_ORIGINALS_DAYS` | `0` | days to keep the scanner's sides after delivery; 0 = not kept |
| `POLL` | `5` | seconds between looks at the feeder |
| `SETTLE` | `4` | seconds the paper must stay in before the scan starts |
| `HEARTBEAT` | `1800` | seconds between `kind=alive` log lines |

`LOCK_FILE` is a plain `flock`: point other scripts that use the scanner at the same file and they
will never collide with the service. The service takes it for every look at the feeder (every
`POLL` seconds) and claims the scanner on USB for that moment, so another program that drives the
scanner without the lock can find it busy now and then.

## Install

    sudo sh install.sh

For Debian and Raspberry Pi OS. Installs python3-usb, python3-pil and libjpeg-turbo-progs, a udev rule
(group `scanner`), a system user `adfscan`, the program (`/usr/local/bin/adf-autoscan` and its package in
`/usr/local/lib/adf-autoscan/`), the settings (kept if present) and the systemd unit, then starts the
service. The udev rule is written for the ES-580W (USB id 04b8:017f): for another model change the id
there and `USB_ID` in the settings (an upgrade keeps both).

## Upgrade

    cd es580w-autoscan && git pull && sudo sh install.sh

The installer replaces the program and the unit and keeps `/etc/default/adf-autoscan` as it is: a
new key is at its default until you add it. It also keeps a udev rule that you edited, and says so.
Your own changes to the unit belong in a drop-in (`sudo systemctl edit adf-autoscan`). The package it replaces is kept beside the new one as
`/usr/local/lib/adf-autoscan/adf_autoscan.old`. A settings file made before version 0.1.0 has
`BLANK=drop` and `TRIM=yes` in it and keeps them (the installer points this out); change them to
`keep` and `no` if you want every side kept as it is. On restart the service first finishes the
stack it is scanning and the PDFs it has queued; a stack that is still in the feeder untouched is
scanned after the start.

Work folders of earlier versions (without a `job.json`) can still be made into a PDF with
`adf-autoscan finish`; it only reads them and leaves them in place (see "Work folders and recovery").

## Where the PDFs go

Out of the box the PDFs land in `/var/local/adf-autoscan/out` (group `scanner`, mode 2770). The
service runs with `ProtectSystem=strict` and `ProtectHome=yes`, so it can write only where its unit
allows. To deliver somewhere else, for example straight into a Paperless-ngx consume folder:

    sudo systemctl edit adf-autoscan

    [Service]
    ReadWritePaths=/srv/paperless/consume
    # the folder's group, so the service may write there
    SupplementaryGroups=paperless
    # files the service makes are group-readable (UMask=0027); with the right group Paperless can
    # read and remove them

then set `OUTPUT_DIR=/srv/paperless/consume` in `/etc/default/adf-autoscan` and
`sudo systemctl restart adf-autoscan`. A folder under `/home` also needs `ProtectHome=no` (or
`read-only` plus the `ReadWritePaths=` line).

**File names** are `scan_<date>-<time>-<6 random hex digits>[_name].pdf`, for example
`scan_20260101-120000-3fa9c2_receipts.pdf`. The random part is chosen when the scan starts and stays
with the stack, so two stacks in the same second, two scanners writing to one folder, or two stacks
with the same name do not get the same file name.

**A PDF appears in one step and never replaces a file.** It is written under a hidden temporary
name (`.scan_....pdf.<random>.part`) in `OUTPUT_DIR`, flushed to disk, and then given its final name
with a hard link, which fails if that name exists. A program watching the folder never sees half a
PDF, and an existing file is never overwritten. A power cut in the middle can leave such a hidden file
behind. It is only a part of a copy, the sides are still in the work folder: when `finish` has
delivered that stack, it removes the file. (With no room on the disk for both, delete it yourself
first.) If a file of that name is already there with the
same content (a delivery that worked, but the service stopped before it could note it), it counts
as delivered and no second copy is made; a different file of that name stops the delivery and the
stack is kept. On a file system without hard links (FAT/exFAT, some network shares) the last step
is a rename after a check that the name is free; another program that creates the same name between
that check and the rename would be overwritten, which the random part in every name makes unlikely.

**`OUTPUT_CMD`** gets the PDF's path as its last argument and must copy or move it away. It runs as
the service user under the same rules, without a shell. Exit status 0 means "accepted": the stack's
work folder is removed afterwards. Any other exit status, or a command that cannot be started, keeps
the stack for a retry. A command still running after `OUTPUT_CMD_TIMEOUT` seconds is stopped,
together with everything it started (it runs in its own process group: TERM, then KILL 10 seconds
later). A command that timed out may have delivered the PDF already, so such a stack is not
delivered again by itself (state `deliver-uncertain`, below); the same goes for one that something
else killed, or that was stopped by Ctrl-C in a `scan` or `finish` by hand. Make the command safe to run twice for
the same file if you can, and do not let it overwrite files at the other end. The log shows the
command's exit status but never its arguments, so a token in them does not end up in the log.

Logs go to syslog / the journal with tag `adf-autoscan`, one `key=value` line per event: `kind=start`
(with `version=` and `color_tables=`), `kind=scan` (one per stack: `result=ok` with `file=`, `sides=`, `blank_dropped=`,
`trimmed=`, `pages=`, `bytes=`; or `result=failed` with the reason and the work folder), `kind=state`,
`kind=wait`, `kind=retry`, `kind=hold`, `kind=recover`, `kind=prune`, `kind=cleanup`, and
`kind=alive` every `HEARTBEAT` seconds. Four warnings name a problem that did not stop a stack:
`kind=release` (the scanner was gone right after the last sheet), `kind=sync` and `kind=manifest`
(the disk refused a write; look at the disk), and `kind=look` (the blank test and the trim could not
read some sides, because they are damaged or Pillow is missing; they are in the PDF as they are).

## Storage

Each side the scanner sends is a JPEG in `WORKDIR` until the stack's PDF is delivered. At 600 dpi,
quality 100, in colour a letter side is about 5 MB when it is mostly white and about 15 MB when it is
printed all over (measured on a real ES-580W); grey or 300 dpi is far less. While the PDF is made a
second copy of the same size exists for a moment (in `WORKDIR` for `OUTPUT_CMD`, in `OUTPUT_DIR`
otherwise). So a 50-sheet duplex stack of printed pages needs about 1.5 GB in `WORKDIR` and as much
again in the output folder. Nobody can say in advance how big an unknown stack will be, so the
service checks as it goes.

**Free space** (`MIN_FREE_MB`, default 500 MB):

- a scan does not start when `WORKDIR` has less than `MIN_FREE_MB` free, after counting the stacks
  still waiting for their PDF (`kind=hold reason=low-space`, a warning). It starts by itself when
  there is room again;
- during a scan the service looks before each side; below half of `MIN_FREE_MB` it stops the scan
  (`reason=space`). The sides already scanned are kept, as after a jam;
- before a PDF is written the target file system must have room for it (about the size of its
  sides). A disk that fills up anyway (`No space left on device`) ends that delivery cleanly: the
  half file is removed and the stack is kept;
- nothing waiting for delivery is ever deleted to make room. Make room by moving the PDFs on, or by
  deleting old failed scans yourself.

Each check is one `statvfs` call: nothing is written to the SD card for it.

**The queue** (`MAX_PENDING`, default 2): scanning is faster than making PDFs on a Pi Zero. When
`MAX_PENDING` stacks are scanned and waiting for their PDF, the next stack waits in the feeder
(`kind=hold reason=queue-full`) and is scanned by itself as soon as a PDF is done (`kind=hold
result=cleared`). The scanner is free while it waits. No scanned stack is ever dropped. `kind=alive`
shows `pending=` (stacks waiting), `hold=` and `free_mb=`.

## Work folders and recovery

Every stack gets a work folder `WORKDIR/scan-<date>-<time>-<random>/` with its sides (`s0001A.jpg`,
`s0001B.jpg`, ...), a lock file and `job.json`: the stack's settings (resolution, quality, colour,
duplex, blank and trim settings, name), the sides that were scanned completely and their sizes, the
program version, the state, and when it was written (date, boot and uptime). It holds no paths, and nothing about the output or its command.

| State | Meaning | What happens |
|---|---|---|
| `scanning` | being scanned (or the power went off during it) | `finish` uses the complete sides |
| `scan-failed` | jam, double feed, no space, scanner gone | sides kept `KEEP_FAILED_DAYS`, then removed |
| `scanned` | waiting for its PDF | kept until delivered |
| `finish-failed` | the PDF could not be made | kept |
| `deliver-failed` | the PDF was not delivered | kept |
| `delivering`, `deliver-uncertain` | stopped while delivering, or `OUTPUT_CMD` timed out, was killed or was stopped by Ctrl-C: maybe delivered | kept; `finish` asks for `--redeliver` |
| `delivered` | delivered, sides kept (`KEEP_ORIGINALS_DAYS`) | in `WORKDIR/kept/`, removed after that many days |
| `kept-pdf` | `scan --no-output`: the PDF is in the folder | kept |

At start the service lists every folder that is waiting for someone (`kind=recover`, a warning), and
`adf-autoscan jobs` lists them at any time. It does not finish them by itself, not even a stack that
a crash or a power cut left complete (`scanned`): what ended the service while it worked on a stack
could end it again at every start, and you may have put the paper in a second time. A failed scan or delivery names its folder in the
`kind=scan result=failed` line, with what to do next. Fix the cause, then:

    sudo -u adfscan adf-autoscan finish /var/local/adf-autoscan/scan-20260101-120000-3fa9c2

`finish` makes the PDF with the settings the stack was **scanned** with (from `job.json`), so a
changed `DPI` does not give the pages a wrong size; `--dpi`, `--keep-blank`, `--drop-blank` and a
name override them. It only uses sides that are complete. It refuses a stack that is delivered, one
that is being worked on right now (the service is finishing it), and one whose delivery may have
worked (`delivering`, `deliver-uncertain`): check the output first, then use `--redeliver` if the PDF
is not there.

**A power cut** can only take what was still in memory: the stack being scanned at that moment, and
stacks waiting in the queue. Before the PDF of a stack is made, its sides are written through to the
disk (`fsync`), and so are the PDF and its name before the sides are removed. `finish` leaves out a
side that came back empty or cut short, and names it.

**What gets deleted, and when.** The service and `finish` delete a work folder only when all of
this holds: it is a folder (not a symlink) directly in `WORKDIR` or `WORKDIR/kept`, its name is a
work folder name, its `job.json` is valid and names that same folder, nobody holds its lock, and
every file in it is one the program writes. Then only those files are removed, one by one, and the
empty folder last. A file you put there (also a PDF under a name that is not the stack's own), a
symlink or a subfolder stops the removal (`kind=cleanup result=failed`, a warning): the folder stays
as it is, and its state says it was delivered, so it is not delivered twice. Remove it yourself once
you have looked at it.

**Any other folder** given to `finish` (a work folder of an earlier version, a copy, a folder of
your own with `s0001A.jpg` files in it) is only read: the PDF is made and delivered, and the folder
is left exactly as it was. A side that is a symlink is refused. Remove such a folder yourself
afterwards.

**Originals after delivery** (`KEEP_ORIGINALS_DAYS`, default 0 = off). With a number of days, the
scanner's sides of a delivered stack (as scanned, before any trim) are moved to `WORKDIR/kept/`
instead of being removed, and removed after that many days. This lets you check, for a while, that
`BLANK=drop` and `TRIM=yes` did not lose anything. It takes the full size of every stack (above) on
the Pi's card for those days, and it is a second copy of personal papers outside your archive.
Folders in `kept/` are never delivered again by the service; `finish` only reads them. A file of your
own in the work folder moves along to `kept/`, and that folder is then never removed by the program
(`kind=prune result=failed`, a warning once a day).

The clean-up of old folders runs at start, once a day, and when the system clock was set (`kind=prune
removed=N`). It never touches a stack that is waiting for delivery. The days are counted by the uptime
as long as the machine stays on: a Raspberry Pi has no battery for its clock, starts with an old time
and gets the right one from the network, and such a jump must not make a scan of today look old.

## Troubleshooting

- **Nothing happens when paper goes in.** `journalctl -t adf-autoscan -n 20`. `kind=state
  state=absent`: the scanner is off, not on USB, or the udev rule does not match (`lsusb`, `USB_ID`).
  `kind=wait`: it waits for an empty feeder after a jam. `kind=hold`: the queue is full or the disk
  is low (see "Storage").
- **The service stops at start.** `kind=start result=failed` names the setting or the output folder
  that is wrong.
- **A stack failed.** The `kind=scan result=failed` line names its work folder and what to do;
  `sudo -u adfscan adf-autoscan jobs` lists every folder that waits.
- **A page is missing from a PDF.** With `BLANK=drop` it may have been taken for blank: the
  `kind=scan` line shows `blank_dropped=`. Scan it again with `adf-autoscan scan --keep-blank`, use
  `BLANK=keep`, or lower `BLANK_CONTRAST` and `BLANK_MARGIN_MM`. `KEEP_ORIGINALS_DAYS` keeps the
  sides so you can check.
- **Permission denied on the output folder.** See the drop-in (`ReadWritePaths=`,
  `SupplementaryGroups=`) in "Where the PDFs go".

## Uninstall

Each step is separate; stop after the ones you want.

1. The service and the program:

       sudo systemctl disable --now adf-autoscan
       sudo rm /etc/systemd/system/adf-autoscan.service
       sudo rm -r /etc/systemd/system/adf-autoscan.service.d    # only if you made a drop-in
       sudo systemctl daemon-reload
       sudo rm /usr/local/bin/adf-autoscan
       sudo rm -r /usr/local/lib/adf-autoscan

2. The settings: `sudo rm /etc/default/adf-autoscan`

3. The udev rule, the service user and the group:

       sudo rm /etc/udev/rules.d/65-adf-autoscan.rules && sudo udevadm control --reload
       sudo userdel adfscan
       sudo groupdel scanner    # only if nothing else uses the group

   The packages python3-usb, python3-pil and libjpeg-turbo-progs stay; other programs may use them.

4. Stored documents: optional, and not part of a normal uninstall. `/var/local/adf-autoscan` holds
   the PDFs in `out/` and every stack not yet delivered. Look first (`ls -R /var/local/adf-autoscan`),
   copy what you need, and only then remove it yourself. PDFs delivered elsewhere are not touched by
   any of this.

## Protocol

Epson's ESC/I-2 over the USB bulk endpoints of interface 0: take the scanner with `FS X`, `STAT`
(feeder state), `PARA` (scan parameters), `TRDT` (start), then `IMG` until the stack is done, `FIN`.
`adf_autoscan/esci2.py` describes the request and reply format. It was written from what the
ES-580W itself reports (its `INFO`, `CAPA` and `RESA` replies: paper area, accepted options, the form
of its parameter block) and from the replies it sends during a scan; no other program's code was used.

## Other scanners

Only the Epson ES-580W (USB id `04b8:017f`) has been tested. Other Epson sheet-fed scanners that speak
ESC/I-2 may work: set `USB_ID` to the scanner's vendor:product id (`lsusb`) and change the id in the
udev rule that `install.sh` writes. The paper area (8.5 x 15.5 inches) is the ES-580W's; with
`COLOR_TABLES=scanner` each model uses its own colour defaults. If you try another model, please open an issue with the model, its USB id and what
worked or did not (`adf-autoscan probe -v` and `adf-autoscan scan -v --no-output` are a good start).

## The code

Python 3.11 or later (Raspberry Pi OS bookworm and later), standard library plus pyusb and Pillow, and
`jpegtran` for the trim.

| File | What it does |
|---|---|
| `adf-autoscan` | the command: finds the package and calls `cli.main` |
| `adf_autoscan/__init__.py` | the version (the only place it is written) |
| `adf_autoscan/cli.py` | the command line: `probe`, `scan`, `finish`, `jobs`, `run` |
| `adf_autoscan/daemon.py` | the service: watches the feeder, scans each stack, the queue and its holds |
| `adf_autoscan/stack.py` | one stack from the feeder to a delivered PDF, and `finish` |
| `adf_autoscan/jobs.py` | work folders: `job.json`, their lock, safe removal, the clean-up, free space |
| `adf_autoscan/esci2.py` | the scanner protocol: replies, the parameter block, the scan loop, the feeder probe |
| `adf_autoscan/color.py` | the `own` tone tables and colour matrix, and the form the scanner takes them in |
| `adf_autoscan/pages.py` | per side: JPEG size, blank test, trim line, lossless trim |
| `adf_autoscan/pdf.py` | the PDF writer (each JPEG stored as it is) |
| `adf_autoscan/config.py`, `journal.py`, `lock.py` | settings file and its check, log lines, the scan lock |

## Tests

    python3 -m unittest discover -s tests -t .

No scanner is needed: `tests/fakeusb.py` stands in for pyusb and answers like the scanner (status,
parameters, interleaved image blocks of both sides, a jam, a double feed, a locked device).
`tests/synthetic.py` draws test pages at 600 dpi (stamps, signatures, pencil, feeder shadows, dust)
for the blank test. The tests also pin the parameter block byte for byte, because that is what
decides the picture. Tests that need Pillow or `jpegtran` are skipped where those are missing.
The blank tests draw full-size pages and need about 300 MB of temporary space; where `/tmp` is a
small RAM disk (Raspberry Pi OS: 64 MB or so), point them at the SD card:
`TMPDIR=/var/tmp python3 -m unittest discover -s tests -t .` (a Pi Zero takes about 8 minutes).

A change is only proven when real stacks have gone through as well: `docs/hardware-test.md` is the
list to work through on a real scanner.

## Related Projects

- [epson2paperless](https://github.com/mtheuma/epson2paperless) - Network-based scanning for Epson devices with optional Paperless-ngx integration. Worth checking out if you'd prefer to scan over Wi-Fi or Ethernet instead of USB.

## License

Copyright (C) 2026 philymaniz.

This program is free software: you can redistribute it and/or modify it under the terms of the GNU
General Public License as published by the Free Software Foundation, either version 3 of the
License, or (at your option) any later version (`GPL-3.0-or-later`; the text is in `LICENSE`). It is
distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the implied
warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.

Versions up to 0.1.0 were GPL version 2 only, because they carried tables and code derived from
SANE's `epsonds` backend. Version 0.2.0 replaced those parts with code written from the scanner's own
replies (see "Protocol" and "Colour") and moved the whole program to version 3 or later.

## How it was made

Most of the code and documentation was written by Claude, Anthropic's AI assistant, at the author's
direction; the author reviewed it and uses it day to day with a real ES-580W on a Raspberry Pi. The
tests (with a fake scanner) and that real use are what it is checked against.

Security problems: see `SECURITY.md`. Contributions: `CONTRIBUTING.md`.

## Disclaimer

This is an independent project. It is not made, endorsed or supported by Seiko Epson Corporation.
Epson and ES-580W are trademarks of Seiko Epson Corporation, used here only to say which hardware
the tool works with. It talks to the scanner over USB in Epson's ESC/I-2 protocol; use it at your own
risk.
