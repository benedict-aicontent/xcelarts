"""A very small pure-Python PDF writer (text, lines, filled rectangles) for receipts.

Written so the app needs no compiled packages: some Windows security policies block the DLLs that ReportLab/Pillow ship.
Only the standard Helvetica fonts are used, so characters are limited to Latin-1 (the peso sign is printed as 'PHP').
"""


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
        self.w, self.h, self.ops = width, height, []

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
        pg = add(("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %.2f %.2f] /Contents %d 0 R /Resources << /Font << /F1 %d 0 R /F2 %d 0 R >> >> >>"
                  % (p.w, p.h, c, f1, f2)).encode())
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
