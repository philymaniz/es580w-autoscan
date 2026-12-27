# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 philymaniz
"""The scanner's protocol (Epson ESC/I-2) over USB, as the ES-580W answers it.

Written from what the scanner itself says: its INFO, CAPA and RESA replies (the paper sizes, the
options it accepts and the form of its own parameter block) and the replies it sends during a scan
(the fake scanner in tests/fakeusb.py answers the same way).

One conversation:

    FS X                  take the scanner (one byte back: ACK, or NAK when it is in use)
    request  -> reply     12 bytes: 4-letter name, "x", 7 hex digits = length of the data that
                          follows the request; the reply is a 64-byte header of the same form plus
                          tokens, ending in "#---", then as many data bytes as its length says
    STAT                  feeder state (an ERR token when it is empty, open or jammed)
    PARA + block          the scan parameters
    TRDT                  start
    IMG (repeated)        one block of one side's JPEG data per reply; the tokens say which side
                          (typ IMGA front, IMGB back), when that side ends (pen, with its size in
                          pixels), how many sheets are left (lft) or what went wrong (err)
    FIN                   let the scanner go again

A token is "#", a 3-letter name and a value up to the next "#". Numbers in values are written as
d + 3 decimal digits, i + 7 decimal digits (may carry a minus sign), x or h + 3 hex digits.
"""
import os
import time

EP_OUT, EP_IN = 0x01, 0x82          # bulk endpoints of interface 0 (lsusb -v)
INTERFACE = 0
ACK, NAK = b"\x06", b"\x15"
HEADER = 64
BUFFER = 1048576                     # the largest image block we ask for (BSZ); a reply announcing
                                     # more than this is refused
TIMEOUT = 5000                       # ms for a request and its reply
IMG_TIMEOUT = 60000                  # ms for an image block (the paper is moving)

IDLE_WAIT = 0.05                     # s between two requests while the scanner has nothing to send yet
IDLE_LIMIT = 60                      # s it may go on like that

# probe() states; the numbers are the exit codes of `adf-autoscan probe`
PAPER, EMPTY, COVER_OPEN, ABSENT, ERROR = 0, 1, 2, 3, 4

# what the scanner reports in an ERR/err token -> (kind, text)
ERRORS = {"ADF PE": ("empty", "feeder empty"), "ADF PJ": ("jam", "paper jam"),
          "ADF OPN": ("cover", "feeder cover open"), "ADF DFED": ("double-feed", "double feed")}

# the paper area of the feeder (INFO: ADFAREA d850 i0001550, in 1/100 inch): 8.5 x 15.5 inches
AREA_WIDTH, AREA_HEIGHT = 850, 1550


class ScanError(Exception):
    """kind: empty, jam, cover, double-feed, scanner, busy, absent, protocol (and, from the code
    around a scan: usage, space, deliver, deliver-uncertain).
    fed: False when it is certain that no sheet has moved: the stack is still as it was put in."""

    def __init__(self, kind, text, fed=True):
        super().__init__(text)
        self.kind = kind
        self.fed = fed


def tokens(data):
    """The tokens of a header or a status block, up to the end mark "#---": [(name, value), ...]."""
    found = []
    for part in bytes(data).split(b"#")[1:]:
        if part.startswith(b"---"):
            break
        text = part.decode("latin-1")
        found.append((text[:3], text[3:]))
    return found


def number(text):
    """One number in the scanner's notation, or None when it is not one."""
    forms = {"d": 10, "i": 10, "x": 16, "h": 16}
    if len(text) < 2 or text[0] not in forms:
        return None
    try:
        return int(text[1:], forms[text[0]])
    except ValueError:
        return None


def numbers(text):
    """All numbers in a value written one after the other ("d100i0000200" -> [100, 200])."""
    widths = {"d": 3, "x": 3, "h": 3, "i": 7}
    text = text.strip()
    found = []
    while text:
        width = widths.get(text[0])
        value = number(text[:1 + width]) if width else None
        if value is None:
            raise ScanError("protocol", "cannot read the number in %r" % text)
        found.append(value)
        text = text[1 + width:]
    return found


def page_size(value):
    """(width, height) in pixels from the value of a pen token."""
    values = numbers(value)
    if len(values) != 2:
        raise ScanError("protocol", "page size %r is not two numbers" % value)
    return values[0], values[1]


def error_from(value):
    """The ScanError for what an ERR/err token reports."""
    kind, text = ERRORS.get(value.strip(), ("scanner", "scanner reports %s" % value.strip()))
    return ScanError(kind, text)


def _error_token(found):
    for name, value in found:
        if name.lower() == "err":
            return value
    return None


def scan_area(dpi):
    """(width, height) in pixels of the whole feeder area; the width a multiple of 8."""
    return AREA_WIDTH * dpi // 100 // 8 * 8, AREA_HEIGHT * dpi // 100


def parameter_block(sides, mode, dpi, quality, color_tables="scanner"):
    """The PARA data: source and options, colour, JPEG at `quality`, gamma 1.8, resolution, block
    size, area; with color_tables "own" also the tone tables and colour matrix of color.py. The
    order is the one the scanner uses in its own RESA reply."""
    from . import color
    if color_tables not in color.CHOICES:
        raise ScanError("usage", "COLOR_TABLES must be one of %s" % " ".join(color.CHOICES))
    width, height = scan_area(dpi)
    adf = b"DPLX" if sides == "duplex" else b""
    block = [b"#ADF" + adf + b"SKEWCRP ",
             b"#COL" + (b"C024" if mode == "color" else b"M008"),
             b"#FMTJPG ",
             b"#JPGd%03d" % quality,
             b"#GMMUG18"]
    if color_tables == "own":
        table = color.tone_table()
        if mode == "color":
            for channel in (b"RED ", b"GRN ", b"BLU "):
                block.append(b"#GMT" + channel + b"h%03x" % len(table) + table)
            rows = color.scaled_rows(color.saturation_matrix())
            matrix = color.matrix_bytes(rows)
            block.append(b"#CMXUM08h%03x" % len(matrix) + matrix)
        else:
            block.append(b"#GMTMONOh%03x" % len(table) + table)
    block += [b"#RSMd%03d" % dpi, b"#RSSd%03d" % dpi,
              b"#BSZi%07d" % BUFFER,
              b"#ACQi%07di%07di%07di%07d" % (0, 0, width, height)]
    return b"".join(block)


def _usb():
    import usb.core
    import usb.util
    return usb.core, usb.util


def _ids(usb_id):
    vendor, product = usb_id.split(":")
    return int(vendor, 16), int(product, 16)


class Scanner:
    """`with Scanner("04b8:017f") as s: s.scan(...)`: takes the scanner on enter, lets it go on exit.

    `completed` lists the sides that are whole on disk, also after a failure. `feeding` is False
    until the scanner has been told to pull the paper in."""

    def __init__(self, usb_id, color_tables="scanner"):
        self.usb_id = usb_id
        self.color_tables = color_tables
        self.dev = None
        self.claimed = False
        self.locked = False
        self.feeding = False
        self.completed = []

    # -- taking and letting go --
    def __enter__(self):
        core, util = _usb()
        self.dev = core.find(idVendor=_ids(self.usb_id)[0], idProduct=_ids(self.usb_id)[1])
        if self.dev is None:
            raise ScanError("absent", "scanner %s not found on USB" % self.usb_id)
        try:
            if self.dev.is_kernel_driver_active(INTERFACE):
                self.dev.detach_kernel_driver(INTERFACE)
            util.claim_interface(self.dev, INTERFACE)
            self.claimed = True
            self.dev.write(EP_OUT, b"\x1cX", timeout=TIMEOUT)
            answer = bytes(self.dev.read(EP_IN, 1, timeout=TIMEOUT))
        except core.USBError as e:
            self._release()
            raise ScanError("busy", "scanner in use or not reachable: %s" % e)
        if answer != ACK:
            self._release()
            raise ScanError("busy", "scanner is in use by another program (answer %s)" % answer.hex())
        self.locked = True
        return self

    def __exit__(self, *exc):
        try:
            try:
                if self.locked:
                    self.locked = False
                    self._exchange(b"FIN ")
            finally:
                self._release()
        except Exception:
            if exc[0] is None:          # otherwise the error that ended the scan is the one to report
                raise
        return False

    def _release(self):
        if self.dev is None:
            return
        core, util = _usb()
        try:
            if self.claimed:
                self.claimed = False
                util.release_interface(self.dev, INTERFACE)
        finally:
            util.dispose_resources(self.dev)

    # -- one request and its reply --
    def _exchange(self, name, payload=b"", limit=BUFFER, timeout=TIMEOUT):
        """Send request `name` (with `payload` as its data); return (tokens, data) of the reply."""
        self.dev.write(EP_OUT, name + b"x%07X" % len(payload), timeout=TIMEOUT)
        if payload:
            self.dev.write(EP_OUT, payload, timeout=TIMEOUT)
        head = bytes(self.dev.read(EP_IN, HEADER, timeout=timeout))
        if len(head) < 12 or head[:4] != name or head[4:5] != b"x":
            raise ScanError("protocol", "unexpected reply to %s: %r" % (name.decode().strip(), head[:16]))
        try:
            length = int(head[5:12], 16)
        except ValueError:
            raise ScanError("protocol", "reply to %s has no readable length: %r" % (name.decode().strip(), head[:12]))
        if length > limit:
            raise ScanError("protocol", "reply to %s announces %d bytes, more than %d"
                            % (name.decode().strip(), length, limit))
        data = bytearray()
        while len(data) < length:
            part = bytes(self.dev.read(EP_IN, length - len(data), timeout=timeout))
            if not part:
                raise ScanError("protocol", "reply to %s ended early" % name.decode().strip())
            data += part
        return tokens(head[12:]), bytes(data)

    def status(self):
        """The ERR value of STAT, or None when the scanner reports no error (paper is in)."""
        found, data = self._exchange(b"STAT")
        return _error_token(tokens(data) + found)

    # -- the scan --
    def scan(self, workdir, sides, mode, dpi, quality, before_side=None):
        """Pull the stack through. Each side goes to workdir/sNNNN{A,B}.jpg exactly as sent.
        Returns [(path, side, sheet, width, height)] in sheet order; also kept in `completed`."""
        problem = self.status()
        if problem is not None:
            raise error_from(problem)
        found, _ = self._exchange(b"PARA", parameter_block(sides, mode, dpi, quality, self.color_tables))
        answer = dict(found).get("par", "").strip()
        if answer != "OK":
            raise ScanError("protocol", "scanner refused the scan parameters (par %s)" % (answer or "missing"))
        self.feeding = True         # before the request: when it fails, nobody knows how far it got
        found, _ = self._exchange(b"TRDT")
        problem = _error_token(found)
        if problem is not None:
            raise error_from(problem)

        open_sides = {}             # side letter -> (file, path, sheet)
        started = {"A": 0, "B": 0}  # sides begun so far, per letter: the sheet number
        idle_since = None
        try:
            while True:
                found, data = self._exchange(b"IMG ", timeout=IMG_TIMEOUT)
                values = dict((name.lower(), value) for name, value in found)
                if "err" in values:
                    error = error_from(values["err"])
                    if error.kind != "empty":
                        raise error
                    if open_sides:
                        raise ScanError("protocol", "feeder empty in the middle of a side")
                    break                               # the feeder ran out: the stack is done
                if not found and not data:
                    # nothing to send yet: before each side, until the paper is there
                    idle_since = idle_since or time.monotonic()
                    if time.monotonic() - idle_since > IDLE_LIMIT:
                        raise ScanError("protocol", "no image data for %d s" % IDLE_LIMIT)
                    time.sleep(IDLE_WAIT)
                    continue
                idle_since = None
                kind = values.get("typ", "")
                if kind not in ("IMGA", "IMGB"):
                    raise ScanError("protocol", "image block without a side (typ %r)" % kind)
                side = kind[3]
                if side not in open_sides:
                    if before_side:
                        before_side()
                    started[side] += 1
                    path = os.path.join(workdir, "s%04d%s.jpg" % (started[side], side))
                    open_sides[side] = (open(path, "wb"), path, started[side])
                handle, path, sheet = open_sides[side]
                handle.write(data)
                if "pen" in values:
                    width, height = page_size(values["pen"])
                    handle.close()
                    del open_sides[side]
                    self.completed.append((path, side, sheet, width, height))
                if "lft" in values and number(values["lft"].strip()) == 0 and not open_sides:
                    break                               # no sheets left
        finally:
            for handle, _, _ in open_sides.values():
                handle.close()
        return sorted(self.completed, key=lambda page: (page[2], page[1]))


def probe(conf):
    """Look at the feeder without moving anything: (state, text)."""
    try:
        with Scanner(conf["USB_ID"]) as scanner:
            problem = scanner.status()
    except ScanError as e:
        if e.kind in ("absent", "busy"):
            return ABSENT, str(e)
        return ERROR, str(e)
    except (OSError, ImportError) as e:            # pyusb missing, USB errors, permissions
        return ABSENT, "scanner not reachable: %s" % e
    if problem is None:
        return PAPER, "paper in the feeder"
    error = error_from(problem)
    if error.kind == "empty":
        return EMPTY, "feeder empty"
    if error.kind == "cover":
        return COVER_OPEN, "feeder cover open"
    return ERROR, str(error)
