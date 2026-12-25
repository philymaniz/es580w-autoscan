# Test on a real scanner

The automated tests use a fake scanner and drawn pages. Before a release, work through this list on
a real Epson ES-580W attached to a Raspberry Pi Zero W (or the board you use) and write down the
result of each step. Watch the log in a second terminal: `journalctl -t adf-autoscan -f`.

Prepare: a fresh install (`sudo sh install.sh`) with the default settings, `OUTPUT_DIR` left at
`/var/local/adf-autoscan/out`. Check `adf-autoscan --version` and the `version=` in `kind=start`.

## Scanning

1. **Duplex stack**: 5 sheets printed on both sides, numbered. One PDF with 10 pages in order, at
   letter size (8.5 x 11 in in the PDF viewer's document properties).
2. **Simplex sheets with the defaults** (`BLANK=keep`): 3 sheets printed on one side. 6 pages,
   the empty backs included.
3. **Sparse pages**: one sheet with only a signature, one with only "PAID" stamped, one with a short
   pencil note, one with only a page number near a corner. All kept with `BLANK=keep`. Then set
   `BLANK=drop`, restart, scan them again: note which ones were taken for blank (`blank_dropped=`)
   and keep that note with the release.
4. **Blank sheets**: 3 empty sheets with `BLANK=drop`. One page in the PDF (an all-blank stack keeps
   its first side).
5. **Short pages** with `TRIM=yes`: a receipt and a half-page note. The PDF pages are shorter and
   nothing printed is cut off; a sheet with a mark at its bottom edge is not trimmed.
6. **Grey and lower resolution**: `adf-autoscan scan --gray --dpi 300 --no-output` (as `adfscan`,
   with the service stopped). The PDF stays in the work folder (`kept-pdf`) and looks right.

## Faults

7. **Jam**: make a sheet jam (a folded corner). `kind=scan result=failed` names the work folder;
   the service waits for an empty feeder (`kind=wait`), also after a restart
   (`reason=interrupted`). Take the paper out: `result=cleared`. Then `adf-autoscan finish <folder>`
   gives a PDF of the sides scanned before the jam.
8. **Double feed**: two sheets stuck together. Same as above, with `reason=double-feed`.
9. **Cover open** during polling: `kind=state state=cover-open`, no scan; closing it returns to
   `empty`.
10. **Scanner unplugged** during a scan: the scan fails with its folder kept; `kind=state
    state=absent` until it is plugged in again; the next stack scans normally.
11. **Service restart during a scan** (`sudo systemctl restart adf-autoscan` while sheets go
    through): the restart waits for the stack, its PDF is delivered, then the service starts again.
12. **Power off during a scan** (pull the Pi's power): after start, `kind=recover` lists the folder
    as `scanning`; `finish` makes a PDF of its complete sides. The sheets still in the feeder are not
    scanned (`kind=wait reason=interrupted`) until all of them have been taken out once.

## Delivery

13. **Output folder not writable** (`sudo chmod 0500 /var/local/adf-autoscan/out` for a moment):
    `deliver-failed`, the folder is kept, nothing half-written in `out/`. Undo the chmod, then
    `finish` delivers it once.
14. **OUTPUT_CMD fails**: a script that exits 1. `deliver-failed`, the stack is kept.
15. **OUTPUT_CMD hangs**: a script that sleeps, with `OUTPUT_CMD_TIMEOUT=30`. After 30 s the script
    and its children are gone (`ps`), the state is `deliver-uncertain`, and `finish` without
    `--redeliver` refuses.
16. **Two stacks in a row**, the second put in while the first PDF is made: both PDFs, different
    names. With `MAX_PENDING=1` the third stack waits (`kind=hold reason=queue-full`) and scans by
    itself once the queue drains.

## Space and size

17. **Low space**: set `MIN_FREE_MB` a little above the free space (`df -m /var/local/adf-autoscan`)
    and restart. A stack in the feeder is not scanned (`reason=low-space`); lowering it again and
    restarting scans it.
18. **Long stack**: 50 sheets duplex. Note the time per sheet, the time to the PDF, the peak memory
    (`systemctl status adf-autoscan`, "Memory:") and the space used while it runs. On a Pi Zero W the
    memory should stay well below 100 MB.
19. **Retention**: `KEEP_ORIGINALS_DAYS=1`; after delivery the sides are in `WORKDIR/kept/`; a day
    later (or after a restart the next day) they are gone.

## Upgrade

20. Install the previous release with its settings file (`BLANK=drop`, `TRIM=yes`), then this one:
    the installer prints its note, the settings file is unchanged, and an old work folder can still
    be finished (it is read and left in place).
