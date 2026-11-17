"""A very small pure-Python PDF writer (text, lines, filled rectangles) for receipts.

Written so the app needs no compiled packages: some Windows security policies block the DLLs that ReportLab/Pillow ship.
Only the standard Helvetica fonts are used, so characters are limited to Latin-1 (the peso sign is printed as 'PHP').
"""


import os
import zlib

_PNG_CACHE = {}


def load_png_small(path, target=240):
    """Read a PNG with plain Python (no Pillow) and shrink it to about `target` pixels, flattened on white.
    Returns (width, height, rgb_bytes) or None if the file is missing or not a plain 8-bit PNG. Cached per file."""
    try:
        key = (path, os.path.getmtime(path), target)
    except OSError:
        return None
    if key in _PNG_CACHE:
        return _PNG_CACHE[key]
    try:
        out = _decode_png(open(path, "rb").read(), target)
    except Exception:
        out = None
    _PNG_CACHE[key] = out
    return out


def _decode_png(raw, target):
    import struct
    if raw[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    pos, idat, plte, ihdr = 8, [], b"", None
    while pos < len(raw):
        ln, typ = struct.unpack(">I4s", raw[pos:pos + 8])
        body = raw[pos + 8:pos + 8 + ln]
        pos += 12 + ln
        if typ == b"IHDR":
            ihdr = struct.unpack(">IIBBBBB", body)
        elif typ == b"PLTE":
            plte = body
        elif typ == b"IDAT":
            idat.append(body)
        elif typ == b"IEND":
            break
    if not ihdr:
        return None
    w, h, depth, ctype, _c, _f, interlace = ihdr
    chans = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(ctype)
    if depth != 8 or interlace or not chans:
        return None
    data = zlib.decompress(b"".join(idat))
    bpp, stride = chans, w * chans
    rows, prev = [], bytearray(stride)
    for y in range(h):
        f = data[y * (stride + 1)]
        cur = bytearray(data[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        if f == 1:
            for i in range(bpp, stride):
                cur[i] = (cur[i] + cur[i - bpp]) & 255
        elif f == 2:
            cur = bytearray((a + b) & 255 for a, b in zip(cur, prev))
        elif f == 3:
            for i in range(stride):
                left = cur[i - bpp] if i >= bpp else 0
                cur[i] = (cur[i] + ((left + prev[i]) >> 1)) & 255
        elif f == 4:
            for i in range(stride):
                a = cur[i - bpp] if i >= bpp else 0
                b, c = prev[i], (prev[i - bpp] if i >= bpp else 0)
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                cur[i] = (cur[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        rows.append(cur)
        prev = cur
    k = max(1, w // target)
    ow, oh = w // k, h // k
    out = bytearray()
    for oy in range(oh):
        block = rows[oy * k:(oy + 1) * k]
        for ox in range(ow):
            r = g = b = a = 0
            for row in block:
                for x in range(ox * k, ox * k + k):
                    px = row[x * chans:(x + 1) * chans]
                    if ctype == 6:
                        al = px[3]
                        r, g, b, a = r + px[0] * al, g + px[1] * al, b + px[2] * al, a + al
                    elif ctype == 4:
                        al = px[1]
                        r, g, b, a = r + px[0] * al, g + px[0] * al, b + px[0] * al, a + al
                    elif ctype == 3:
                        i = px[0] * 3
                        r, g, b, a = r + plte[i] * 255, g + plte[i + 1] * 255, b + plte[i + 2] * 255, a + 255
                    elif ctype == 0:
                        r, g, b, a = r + px[0] * 255, g + px[0] * 255, b + px[0] * 255, a + 255
                    else:
                        r, g, b, a = r + px[0] * 255, g + px[1] * 255, b + px[2] * 255, a + 255
            n = k * k
            # flatten on white: colour weighted by alpha, the rest white
            out += bytes(int(min(255, (c / 255.0 + 255 * n - a) / n)) for c in (r, g, b))
    return ow, oh, bytes(out)


def _esc(s):
    s = str(s).encode("latin-1", "replace").decode("latin-1")
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


# Helvetica character widths (1/1000 em) for ASCII 32..126, bold uses a slightly wider table scale
_W = [278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333, 278, 278, 556, 556, 556, 556, 556, 556, 556, 556, 556, 556,
      278, 278, 584, 584, 584, 556, 1015, 667, 667, 722, 722, 667, 611, 778, 722, 278, 500, 667, 556, 833, 722, 778, 667, 778, 722, 667,
      611, 722, 667, 944, 667, 667, 611, 278, 278, 278, 469, 556, 333, 556, 556, 500, 556, 556, 278, 556, 556, 222, 222, 500, 222, 833,
      556, 556, 556, 556, 333, 500, 278, 556, 500, 722, 500, 500, 500, 334, 260, 334, 584]


def text_width(s, size, bold=False):
    w = sum(_W[ord(c) - 32] if 32 <= ord(c) <= 126 else 556 for c in str(s))
    return w * size / 1000.0 * (1.06 if bold else 1)


class Page:
    def __init__(self, width, height):
        self.w, self.h, self.ops, self.images = width, height, [], []

    def image(self, x, y, w, h, img):
        """Draw a (width, height, rgb_bytes) image; y is the TOP edge measured from the top of the page."""
        self.images.append(img)
        self.ops.append("q %.2f 0 0 %.2f %.2f %.2f cm /Im%d Do Q" % (w, h, x, self.h - y - h, len(self.images)))

    def text(self, x, y, s, size=9, bold=False, align="left", color=(0, 0, 0)):
        """y is measured from the TOP of the page."""
        if align == "right":
            x -= text_width(s, size, bold)
        elif align == "center":
            x -= text_width(s, size, bold) / 2
        self.ops.append("%.3f %.3f %.3f rg BT /%s %.1f Tf %.2f %.2f Td (%s) Tj ET" %
                        (*color, "F2" if bold else "F1", size, x, self.h - y, _esc(s)))

    def line(self, x1, y1, x2, y2, width=0.5, color=(0, 0, 0)):
        self.ops.append("%.3f %.3f %.3f RG %.2f w %.2f %.2f m %.2f %.2f l S" % (*color, width, x1, self.h - y1, x2, self.h - y2))

    def rect(self, x, y, w, h, color):
        self.ops.append("%.3f %.3f %.3f rg %.2f %.2f %.2f %.2f re f" % (*color, x, self.h - y - h, w, h))


def wrap(s, width, size, bold=False):
    out, line = [], ""
    for word in str(s).split():
        t = (line + " " + word).strip()
        if text_width(t, size, bold) <= width or not line:
            line = t
        else:
            out.append(line)
            line = word
    return out + [line] if line else out or [""]


def build(pages, title="Document"):
    objs = []

    def add(b):
        objs.append(b)
        return len(objs)
    add(b"<< /Type /Catalog /Pages 2 0 R >>")
    add(b"")  # pages placeholder (object 2)
    f1 = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    f2 = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")
    kids = []
    for p in pages:
        content = "\n".join(p.ops).encode("latin-1", "replace")
        c = add(b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream")
        xo = ""
        for n, (iw, ih, rgb) in enumerate(p.images, start=1):
            data = zlib.compress(rgb, 9)
            im = add(b"<< /Type /XObject /Subtype /Image /Width %d /Height %d /ColorSpace /DeviceRGB /BitsPerComponent 8 "
                     b"/Filter /FlateDecode /Length %d >>\nstream\n" % (iw, ih, len(data)) + data + b"\nendstream")
            xo += "/Im%d %d 0 R " % (n, im)
        pg = add(("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %.2f %.2f] /Contents %d 0 R /Resources << /Font << /F1 %d 0 R /F2 %d 0 R >>"
                  " /XObject << %s>> >> >>" % (p.w, p.h, c, f1, f2, xo)).encode())
        kids.append(pg)
    objs[1] = ("<< /Type /Pages /Kids [%s] /Count %d >>" % (" ".join("%d 0 R" % k for k in kids), len(kids))).encode()
    info = add(("<< /Title (%s) /Producer (XcelArts) >>" % _esc(title)).encode())
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, o in enumerate(objs, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root 1 0 R /Info %d 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, info, xref)
    return bytes(out)
