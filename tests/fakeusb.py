# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 philymaniz
"""A scanner made of Python, so the protocol code can be tested with no scanner and no pyusb.

`install(device)` puts stand-ins for the modules usb.core and usb.util into sys.modules; the code
under test then finds `device` when it looks for the scanner. FakeScanner answers ESC/I-2 requests
the way the ES-580W does, from a list of sheets to "scan".
"""
import sys
import types


class USBError(Exception):
    pass


def install(device):
    """Make `import usb.core` / `import usb.util` give fakes; usb.core.find returns `device`."""
    usb = types.ModuleType("usb")
    usb.core = types.ModuleType("usb.core")
    usb.util = types.ModuleType("usb.util")
    usb.core.USBError = USBError
    usb.core.find = lambda **ids: device
    usb.util.claim_interface = lambda dev, n: dev.claim()
    usb.util.release_interface = lambda dev, n: None
    usb.util.dispose_resources = lambda dev: None
    sys.modules["usb"], sys.modules["usb.core"], sys.modules["usb.util"] = usb, usb.core, usb.util


def tiny_jpeg(width=850, height=1100, components=3):
    """The smallest file the code under test takes for a scanned side: start of image, a frame
    header with the size, end of image. Enough for the header reader, the PDF writer and the
    "whole file" check; not decodable (tests that decode use Pillow images)."""
    sof = b"\x08" + height.to_bytes(2, "big") + width.to_bytes(2, "big") + bytes([components])
    sof += b"".join(bytes([i + 1, 0x11, 0]) for i in range(components))
    return b"\xff\xd8\xff\xc0" + (len(sof) + 2).to_bytes(2, "big") + sof + b"\xff\xd9"


def header(name, tokens=b"", data_length=0):
    """A 64-byte reply header."""
    return (name + b"x%07x" % data_length + tokens + b"#---").ljust(64, b" ")


class FakeScanner:
    """sheets: one entry per sheet, each a tuple of the JPEG bytes of its sides (front,) or
    (front, back). status: the STAT data when asked (default: feeder empty unless sheets are left).
    fail_at: (sheet index, err token value) to report an error instead of that sheet.
    Image data is sent in blocks of `block` bytes, front and back interleaved as the scanner does."""

    def __init__(self, sheets=(), status=None, lock_reply=b"\x06", claimable=True,
                 para_reply=b"#parOK  ", fail_at=None, block=1000):
        self.sheets = list(sheets)
        self.status = status
        self.lock_reply = lock_reply
        self.claimable = claimable
        self.para_reply = para_reply
        self.fail_at = fail_at
        self.block = block
        self.written = []           # every write to the device
        self.requests = []          # the request names, in order
        self.para = None            # the parameter block received
        self._replies = []          # queued reads
        self._expect_payload = None
        self._images = None

    # -- what pyusb calls --
    def is_kernel_driver_active(self, interface):
        return False

    def claim(self):
        if not self.claimable:
            raise USBError("Resource busy")

    def write(self, endpoint, data, timeout=None):
        data = bytes(data)
        self.written.append(data)
        if self._expect_payload:
            name, self._expect_payload = self._expect_payload, None
            assert name == b"PARA"
            self.para = data
            self._replies.append(header(b"PARA", self.para_reply))
            return
        if data == b"\x1cX":
            self._replies.append(self.lock_reply)
            return
        name, length = data[:4], int(data[5:12], 16)
        assert len(data) == 12 and data[4:5] == b"x", data
        self.requests.append(name)
        if length:
            self._expect_payload = name
        elif name == b"STAT":
            status = self.status
            if status is None:
                status = b"" if self.sheets else b"#ERRADF PE  "
            body = (status + b"#---").ljust(64, b" ")
            self._replies += [header(b"STAT", data_length=len(body)), body]
        elif name == b"TRDT":
            self._images = self._image_replies()
            self._replies.append(header(b"TRDT"))
        elif name == b"IMG ":
            self._replies += next(self._images)
        elif name == b"FIN ":
            self._replies.append(header(b"FIN "))
        else:
            raise AssertionError("unexpected request %r" % data)

    def read(self, endpoint, size, timeout=None):
        reply = self._replies.pop(0)
        assert len(reply) <= size, (len(reply), size)
        return reply

    # -- the scan --
    def _image_replies(self):
        """Yield the reply (header and data) to each IMG request."""
        for index, sides in enumerate(self.sheets):
            if self.fail_at and self.fail_at[0] == index:
                yield [header(b"IMG ", b"#err" + self.fail_at[1])]
                return
            chunks = {side: [jpeg[i:i + self.block] for i in range(0, len(jpeg), self.block)]
                      for side, jpeg in zip("AB", sides)}
            last_sheet = index == len(self.sheets) - 1
            while any(chunks.values()):
                for side in "AB":
                    if not chunks.get(side):
                        continue
                    chunk = chunks[side].pop(0)
                    tokens = b"#typIMG" + side.encode()
                    if not chunks[side]:
                        tokens += b"#pen" + (b"i0000100i0000200" if side == "A" else b"d100d200")
                        if last_sheet and not any(chunks.values()):
                            tokens += b"#lftd000"
                    yield [header(b"IMG ", tokens, len(chunk)), chunk]
        while True:
            yield [header(b"IMG ", b"#errADF PE  ")]
