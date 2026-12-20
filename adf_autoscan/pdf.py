# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 philymaniz
"""A PDF writer for exactly one job: JPEG files in, one page per JPEG, the JPEG data unchanged.

PDF can hold a JPEG as it is (filter DCTDecode), so no pixel is decoded or re-compressed. The file is
written front to back with one copy buffer, so the memory needed does not grow with the page count.

Object numbers: 1 catalog, 2 page list, then three per page: the page, its image, its content stream
(which draws the image over the whole page).
"""
import os
import shutil

from .pages import jpeg_info


def write_pdf(out, jpeg_paths, dpi):
    """Write a PDF 1.4 file with one page per JPEG; `dpi` sets the page size on paper. `out` is a path
    or a file opened for binary writing (at its start), which is left open."""
    if isinstance(out, (str, bytes, os.PathLike)):
        with open(out, "wb") as f:
            _write(f, jpeg_paths, dpi)
    else:
        _write(out, jpeg_paths, dpi)


def _write(f, jpeg_paths, dpi):
    offsets = []                  # offsets[n - 1] = file position of object n, for the xref table
    count = len(jpeg_paths)

    def obj(number, body, stream_from=None):
        while len(offsets) < number:
            offsets.append(0)
        offsets[number - 1] = f.tell()
        f.write(b"%d 0 obj\n" % number)
        f.write(body)
        if stream_from is not None:
            f.write(b"\nstream\n")
            with open(stream_from, "rb") as src:
                shutil.copyfileobj(src, f, 1 << 20)
            f.write(b"\nendstream")
        f.write(b"\nendobj\n")

    f.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    kids = b" ".join(b"%d 0 R" % (3 + 3 * i) for i in range(count))
    obj(1, b"<< /Type /Catalog /Pages 2 0 R >>")
    obj(2, b"<< /Type /Pages /Count %d /Kids [%s] >>" % (count, kids))
    for i, path in enumerate(jpeg_paths):
        width, height, components = jpeg_info(path)
        points_w, points_h = width * 72.0 / dpi, height * 72.0 / dpi
        page_no, image_no, content_no = 3 + 3 * i, 4 + 3 * i, 5 + 3 * i
        obj(page_no, b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %.2f %.2f] /Resources << /XObject << /Im0 %d 0 R >> >> /Contents %d 0 R >>"
            % (points_w, points_h, image_no, content_no))
        colour_space = b"/DeviceRGB" if components == 3 else b"/DeviceGray"
        obj(image_no, b"<< /Type /XObject /Subtype /Image /Width %d /Height %d /ColorSpace %s /BitsPerComponent 8 /Filter /DCTDecode /Length %d >>"
            % (width, height, colour_space, os.path.getsize(path)), stream_from=path)
        content = b"q %.2f 0 0 %.2f 0 0 cm /Im0 Do Q" % (points_w, points_h)
        obj(content_no, b"<< /Length %d >>\nstream\n%s\nendstream" % (len(content), content))
    xref = f.tell()
    f.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(offsets) + 1))
    for offset in offsets:
        f.write(b"%010d 00000 n \n" % offset)
    f.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(offsets) + 1, xref))
