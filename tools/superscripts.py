"""Raised digits of a PDF text layer written as Unicode superscripts.

Both pdftotext and PDFium return the digit of "art. 21¹" as a plain "1", so the text says
"art. 211", which is another article. The PDF knows better: a raised digit is set in a
smaller font on a higher baseline than its neighbour. This module finds those digits
(PDFium geometry) and replaces each one with its Unicode superscript, and the bracket of a
footnote mark "²⁾" with "⁾". One character becomes one character, so offsets, page breaks
and lengths of the text stay the same and nothing is ever added, moved or removed.

Left alone: digits in raised brackets ("art. 18[3a]", the notation the Sejm uses in some
codes), invisible text layers of scans (their sizes and baselines are OCR noise), rotated text.

    raised_runs(textpage)       runs of raised characters of one page
    mark(text, runs)            PDFium's own page text, marked by character index
    mark_foreign(text, page)    the same page as extracted by another engine (pdftotext)
"""

import ctypes
import re
from collections import namedtuple
from difflib import SequenceMatcher

SUPERSCRIPTS = "⁰¹²³⁴⁵⁶⁷⁸⁹"
TO_SUPER = str.maketrans("0123456789)", SUPERSCRIPTS + "⁾")
TO_PLAIN = str.maketrans(SUPERSCRIPTS + "⁾", "0123456789)")
SIZE = (0.35, 0.82)  # font size of a raised digit relative to its neighbour
RAISE = (0.12, 0.75)  # baseline shift relative to the neighbour's font size
GAP = 1.2  # largest horizontal distance to the neighbour, in its font sizes
INVISIBLE = 3  # PDF text render mode of an OCR layer behind a scan
CONTEXTS = (24, 14, 8, 5)

Run = namedtuple("Run", "start end")  # character indexes in the PDFium text page
Glyph = namedtuple("Glyph", "x0 x1 y size")


def _glyph(c, tp, k, buf):
    x, y, box, m = buf
    if not c.FPDFText_GetMatrix(tp, k, m):
        return None
    if abs(m.b) > 0.02 * abs(m.a) or m.a <= 0 or m.d <= 0:
        return None  # rotated, mirrored
    if not c.FPDFText_GetCharOrigin(tp, k, x, y):
        return None
    if not c.FPDFText_GetCharBox(tp, k, *box):
        return None
    size = c.FPDFText_GetFontSize(tp, k) * m.d
    return Glyph(box[0].value, box[1].value, y.value, size) if size > 0 else None


def _visible(c, tp, k):
    obj = c.FPDFText_GetTextObject(tp, k)
    return not obj or c.FPDFTextObj_GetTextRenderMode(obj) != INVISIBLE


def page_chars(textpage):
    """The characters of a page, one per PDFium index (get_text_range drops none)."""
    import pypdfium2.raw as c

    out = []
    for k in range(textpage.count_chars()):
        u = c.FPDFText_GetUnicode(textpage, k)
        out.append(
            "\ufffd" if 0xD800 <= u <= 0xDFFF or u > 0x10FFFF or not u else chr(u)
        )
    return "".join(out)


def raised_runs(textpage, chars=None):
    """[Run] of raised digits, with the raised ")" of a footnote mark after them."""
    import pypdfium2.raw as c

    chars = page_chars(textpage) if chars is None else chars
    buf = (
        ctypes.c_double(),
        ctypes.c_double(),
        [ctypes.c_double() for _ in range(4)],
        c.FS_MATRIX(),
    )
    cache = {}

    def glyph(k):
        if k not in cache:
            cache[k] = _glyph(c, textpage, k, buf)
        return cache[k]

    def neighbour(k, step):
        k += step
        seen = 0
        while 0 <= k < len(chars) and seen < 4:
            if not chars[k].isspace() and not c.FPDFText_IsGenerated(textpage, k):
                return k
            k, seen = k + step, seen + 1
        return None

    def above(g, k, side):
        """g is raised against the character k standing on that side of it."""
        r = glyph(k) if k is not None else None
        if r is None or not SIZE[0] <= g.size / r.size <= SIZE[1]:
            return False
        if not RAISE[0] <= (g.y - r.y) / r.size <= RAISE[1]:
            return False
        gap = g.x0 - r.x1 if side < 0 else r.x0 - g.x1
        return -0.3 * r.size <= gap <= GAP * r.size

    runs = []
    for m in re.finditer(r"[0-9]+", chars):
        # digits printed next to each other may belong to two levels: "300" + "97"
        k = m.start()
        while k < m.end():
            g = glyph(k)
            if g is None:
                k += 1
                continue
            end = k + 1
            while end < m.end():
                h = glyph(end)
                if (
                    h is None
                    or abs(h.y - g.y) > 0.05 * g.size
                    or abs(h.size - g.size) > 0.05 * g.size
                ):
                    break
                end += 1
            before = neighbour(k, -1)
            after = neighbour(end - 1, 1)
            close = end
            if after is not None and chars[after] == ")":
                h = glyph(after)
                if h and abs(h.y - g.y) <= 0.1 * g.size and h.size <= 1.05 * g.size:
                    close, after = after + 1, neighbour(after, 1)
            if (
                end - k <= 3
                and (before is None or chars[before] not in "[(")
                and (above(g, before, -1) or above(g, after, 1))
                and _visible(c, textpage, k)
            ):
                runs.append(Run(k, close))
            k = end
    return runs


def mark(chars, runs):
    out = list(chars)
    for r in runs:
        out[r.start : r.end] = "".join(chars[r.start : r.end]).translate(TO_SUPER)
    return "".join(out)


def _skeleton(text):
    """Text without whitespace, anything but ASCII as "?", and the index of each character."""
    keep = [(k, ch) for k, ch in enumerate(text) if not ch.isspace()]
    return "".join(ch if ch.isascii() else "?" for _, ch in keep), [k for k, _ in keep]


def _find_all(text, part):
    out, at = [], text.find(part)
    while at >= 0:
        out.append(at)
        at = text.find(part, at + 1)
    return out


def mark_foreign(text, chars, runs):
    """(marked text, unplaced runs): marks for the same page extracted by another engine.

    A run is located by the characters around it. It is marked only when the number of
    places with that context is the same in both texts and every one of them is raised in
    the PDF, so a plain "211" next to a raised "21¹" is never touched."""
    if not runs:
        return text, 0
    own, own_at = _skeleton(chars)
    other, other_at = _skeleton(text)
    index = {k: i for i, k in enumerate(own_at)}
    spans = {}
    for r in runs:
        a = index.get(r.start)
        b = index.get(r.end - 1)
        if a is not None and b is not None and b - a < 8:
            spans[a] = b + 1
    out, lost = list(text), 0
    used, left_over = set(), []
    for a, b in spans.items():
        done = False
        for left, right in [(n, n) for n in CONTEXTS] + [
            (24, 0),
            (0, 24),
            (12, 1),
            (1, 12),
        ]:
            lo, hi = max(0, a - left), min(len(own), b + right)
            part = own[lo:hi]
            if len(part) < b - a + 5:
                continue
            here, there = _find_all(own, part), _find_all(other, part)
            if not there or len(here) != len(there):
                continue
            if any(spans.get(p + a - lo) != p + b - lo for p in here):
                continue
            p = there[here.index(lo)]
            place = range(p + a - lo, p + b - lo)
            if any(i in used for i in place):
                continue
            for i in place:
                used.add(i)
                k = other_at[i]
                out[k] = text[k].translate(TO_SUPER)
            done = True
            break
        if not done:
            left_over.append((a, b))
    if left_over:
        # the other engine broke the line differently: align both pages character by
        # character and mark a digit that stands inside an equal stretch
        blocks = SequenceMatcher(None, own, other, autojunk=False).get_matching_blocks()
        for a, b in left_over:
            block = next((m for m in blocks if m.a <= a and b <= m.a + m.size), None)
            place = range(a - block.a + block.b, b - block.a + block.b) if block else ()
            if not place or block.size < b - a + 3 or any(i in used for i in place):
                lost += 1
                continue
            for i in place:
                used.add(i)
                k = other_at[i]
                out[k] = text[k].translate(TO_SUPER)
    return "".join(out), lost
