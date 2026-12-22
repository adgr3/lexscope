"""Text layer of one PDF for user-side sync (beta.3, docs/BETA3.md U02).

Interface used by tools/overlay.py: extract(path) -> PdfText. Pages are joined with "\\f" and the
text ends with "\\f", like `pdftotext` output, because tools/units.split_text counts form feeds
for page numbers.

Engines:
- "pypdfium2" (default): PDFium from a locked pip wheel (Apache-2.0/BSD-3-Clause), no system
  binaries, same build on Windows, macOS and Linux, so every installation gets the same text.
  Its raw output is normalised towards pdftotext (see normalise_pdfium) so that split_text
  segments it like the developer release (measure with tools/pdftext_parity.py).
- "pdftotext" (Poppler): only on explicit request, e.g. to compare with the developer release.
  Its output depends on the Poppler version installed on the machine.

No OCR here: a document without a usable text layer comes back with needs_ocr=True.
"""

import ctypes
import hashlib
import math
import re
import shutil
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path

from tools import superscripts
from tools.superscripts import SUPERSCRIPTS

DEFAULT_ENGINE = "pypdfium2"
# PDFium is not thread-safe; pypdfium2 asks callers to serialise all calls in a process.
_PDFIUM_LOCK = threading.Lock()


@dataclass
class PdfText:
    text: str  # pages joined with "\f", trailing "\f" kept as pdftotext does
    pages: int
    engine: str  # "pypdfium2" or "pdftotext"
    pdf_sha256: str
    # empty, short, sparse_page, encoding, no_unit_marker (same rules for both engines)
    flags: list = field(default_factory=list)
    needs_ocr: bool = False  # "empty", or fewer than 80 characters per page on average
    # e.g. "pypdfium2 5.15.2 / pdfium 159.0.8149.0..." or "pdftotext version 26.01.0"
    engine_version: str = ""


def _pdfium_available():
    try:
        import pypdfium2  # noqa: F401
    except ImportError:
        return False
    return True


def engines():
    """Engines available on this machine, preferred first (pypdfium2 is a base dependency)."""
    found = []
    if _pdfium_available():
        found.append("pypdfium2")
    if shutil.which("pdftotext"):
        found.append("pdftotext")
    return found


def engine_version(engine):
    if engine == "pypdfium2":
        import pypdfium2

        return f"pypdfium2 {pypdfium2.PYPDFIUM_INFO.version} / pdfium {pypdfium2.PDFIUM_INFO.version}"
    if engine == "pdftotext":
        proc = subprocess.run(["pdftotext", "-v"], capture_output=True, check=False)
        lines = (proc.stderr or proc.stdout).decode(errors="replace").splitlines()
        return lines[0].strip() if lines else "pdftotext"
    raise ValueError(f"Unknown PDF text engine: {engine!r}")


def _flags(text, pages):
    flags = []
    if not text.strip():
        flags.append("empty")
        return flags
    if len(text.strip()) < 200:
        flags.append("short")
    if any(len(s.strip()) < 80 for s in pages):
        flags.append("sparse_page")
    if "\ufffd" in text or "\x00" in text:
        flags.append("encoding")
    if not re.search(r"(?i)\bart\.\s*\d|§\s*\d", text):
        flags.append("no_unit_marker")
    return flags


# PDFium page text -> pdftotext-like page text. Each rule mirrors one systematic difference
# found by tools/pdftext_parity.py on the developer release; none adds or reorders words.
_PDFIUM_RULES = (
    # line breaks are "\r\n"; pdftotext uses "\n"
    (re.compile(r"\r\n?"), "\n"),
    # "\x02" marks a hyphen PDFium removed when it joined a word broken across lines
    # ("rozporządze\x02nia"); pdftotext prints the joined word
    (re.compile("[\x02\ufffe]"), ""),
    # a form feed inside a page (broken fonts map glyphs to control codes) must not
    # become a page break for split_text
    (re.compile("\f"), " "),
    # no-break and narrow spaces ("Art.\u202f20zh."): Poppler prints a plain space
    (re.compile("[\xa0\u2000-\u200a\u202f\u205f\u3000]"), " "),
    # trailing blanks before a line break; pdftotext never ends a line with a space
    (re.compile(r"[ \t]+(?=\n)"), ""),
    # a raised number sits on its own line in PDFium ("Art. 3\n[1]\n. § 1.", "§ 2\n[1]\n. P",
    # "Art. 4\n1\n. § 1."); pdftotext keeps it on the line: "Art. 3[1].", "Art. 41."
    (re.compile(r"(?<=\S)\n(\[[0-9a-z]{1,4}\])\n(?=[.,;:)])"), r"\1"),
    (
        re.compile(
            r"((?:Art\.|§) [0-9]{1,4}[a-z]{0,3})\n([0-9]{1,2}[a-z]{0,3})\n(?=\.)"
        ),
        r"\1\2",
    ),
    # the same with a raised digit already marked: "Art. 21¹\n. § 1.", "art. 21²\n–21⁴\n, art"
    (
        re.compile(rf"(?<=[0-9a-z])\n([{SUPERSCRIPTS}]{{1,3}})\n(?=[.,;:)]|–[0-9])"),
        r"\1",
    ),
    (re.compile(rf"(?<=[{SUPERSCRIPTS}⁾])\n(?=[.,;:)]|–[0-9])"), ""),
    # Poppler drops a line-final "-" and joins the next line of the same text block
    # ("mięśniowo-\n-szkieletowy" -> "mięśniowo-szkieletowy"), but never into a heading
    (re.compile(r"(?<=\S)-\n(?=\S)(?!(?:Art\.|§)[ \t]*[0-9])"), ""),
)


def normalise_pdfium(page):
    """One page of raw PDFium text made comparable with pdftotext output (no "\\f" inside)."""
    for regex, repl in _PDFIUM_RULES:
        page = regex.sub(repl, page)
    page = page.rstrip(" \t\n")
    return page + "\n" if page else ""


def _rotated(textpage, n):
    """True when a sample of the page's characters is mostly set at an angle (landscape tables)."""
    import pypdfium2.raw as c

    step = max(1, n // 64)
    angles = [c.FPDFText_GetCharAngle(textpage, k) for k in range(0, n, step)]
    turned = sum(1 for a in angles if a > 0 and abs(math.sin(a)) > 0.5)
    return turned * 5 >= len(angles)


def _rotated_text(textpage, n):
    """Page text char by char with line breaks where rotated text starts a new line.

    PDFium detects lines only for upright text and returns a rotated table as one line, so
    headings after it are not at a line start. The order of characters is PDFium's."""
    import pypdfium2.raw as c

    x, y = ctypes.c_double(), ctypes.c_double()
    box = [ctypes.c_double() for _ in range(4)]  # left, right, bottom, top
    out, prev = [], None
    for k in range(n):
        code = c.FPDFText_GetUnicode(textpage, k)
        ch = "\ufffd" if 0xD800 <= code <= 0xDFFF or code > 0x10FFFF else chr(code)
        if ch in "\r\n":
            out.append(ch)
            prev = None
            continue
        if ch.isspace() or c.FPDFText_IsGenerated(textpage, k):
            out.append(ch)
            continue
        a = c.FPDFText_GetCharAngle(textpage, k)
        c.FPDFText_GetCharOrigin(textpage, k, x, y)
        c.FPDFText_GetCharBox(textpage, k, *box)
        sin, cos = math.sin(a), math.cos(a)
        # PDFium angles turn clockwise: the line runs along (cos, -sin)
        u = x.value * cos - y.value * sin
        v = x.value * sin + y.value * cos
        width, height = box[1].value - box[0].value, box[3].value - box[2].value
        # glyph extent across the line (font size is unreliable: often 1 with a scaled matrix)
        size = max(abs(sin) * width + abs(cos) * height, 1.0)
        if prev is not None:
            pa, pu, pv, psize = prev
            limit = max(size, psize)
            if abs(a - pa) > 0.1 or abs(v - pv) > 0.6 * limit or u < pu - limit:
                while out and out[-1] in " \t":
                    out.pop()
                out.append("\r\n")
        out.append(ch)
        prev = (a, u, v, size)
    return "".join(out)


def _page_text(textpage):
    text = textpage.get_text_bounded(errors="replace")
    n = textpage.count_chars()
    if n and _rotated(textpage, n):
        return _rotated_text(textpage, n)
    # "art. 21¹" comes back as "art. 211" (tools/superscripts.py): marked from the geometry
    chars = superscripts.page_chars(textpage)
    return superscripts.mark_foreign(
        text, chars, superscripts.raised_runs(textpage, chars)
    )[0]


def _pdfium_pages(path):
    import pypdfium2 as pdfium

    with _PDFIUM_LOCK:
        doc = pdfium.PdfDocument(str(path))
        try:
            pages = []
            for i in range(len(doc)):
                page = doc[i]
                textpage = page.get_textpage()
                try:
                    pages.append(_page_text(textpage))
                finally:
                    textpage.close()
                    page.close()
            return pages
        finally:
            doc.close()


def raised(path):
    """[(characters, raised runs)] of every page (tools/superscripts.py), for a text of the
    same PDF that another engine extracted."""
    import pypdfium2 as pdfium

    out = []
    with _PDFIUM_LOCK:
        doc = pdfium.PdfDocument(str(path))
        try:
            for i in range(len(doc)):
                page = doc[i]
                textpage = page.get_textpage()
                try:
                    chars = superscripts.page_chars(textpage)
                    out.append((chars, superscripts.raised_runs(textpage, chars)))
                finally:
                    textpage.close()
                    page.close()
        finally:
            doc.close()
    return out


def _pdftotext(path, timeout):
    proc = subprocess.run(
        ["pdftotext", "-enc", "UTF-8", str(Path(path).resolve()), "-"],
        capture_output=True,
        check=False,
        timeout=timeout,
    )
    if proc.returncode:
        raise RuntimeError(f"pdftotext failed with code {proc.returncode}")
    return proc.stdout.decode("utf-8", errors="replace")


def extract(path, engine=None, timeout=120):
    """Text layer of one PDF. engine=None means DEFAULT_ENGINE ("pypdfium2").

    timeout applies to the pdftotext process only. Raises RuntimeError when the engine is not
    available or the PDF cannot be opened (overlay should record the document for retry)."""
    path = Path(path)
    with path.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    engine = engine or DEFAULT_ENGINE
    available = engines()
    if engine not in available:
        raise RuntimeError(
            f"PDF text engine not available: {engine!r} (found {available})"
        )
    if engine == "pypdfium2":
        import pypdfium2

        try:
            raw = _pdfium_pages(path)
        except pypdfium2.PdfiumError as e:
            raise RuntimeError(f"PDFium cannot read {path.name}: {e}") from e
        pages = [normalise_pdfium(p) for p in raw]
        text = "".join(p + "\f" for p in pages)
    else:
        text = _pdftotext(path, timeout)
        pages = text.split("\f")
        if pages and pages[-1] == "":
            pages.pop()
    flags = _flags(text, pages)
    needs_ocr = "empty" in flags or (
        bool(pages) and sum(len(p.strip()) for p in pages) / len(pages) < 80
    )
    return PdfText(
        text, len(pages), engine, digest, flags, needs_ocr, engine_version(engine)
    )
