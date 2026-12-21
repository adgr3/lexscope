"""Offline tests of tools/pdftext.py on tiny PDFs written by the test itself."""

import hashlib
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import pdftext
from tools.units import split_text


def write_pdf(path, pages):
    """Minimal PDF 1.4: one Helvetica font, one content stream per page (None = no content)."""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        None,  # page tree, filled in below
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
    ]
    kids = []
    for content in pages:
        stream = (content or "").encode("latin-1")
        objects.append(
            b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream)
        )
        objects.append(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
            b"/Resources << /Font << /F1 3 0 R >> >> /Contents %d 0 R >>"
            % (len(objects))
        )
        kids.append(b"%d 0 R" % len(objects))
    objects[1] = b"<< /Type /Pages /Kids [%s] /Count %d >>" % (
        b" ".join(kids),
        len(kids),
    )
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (i, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        xref,
    )
    Path(path).write_bytes(bytes(out))


def lines(*rows, x=72, top=760, step=16):
    """Content stream with one text line per row, upright, from the top of the page."""
    parts = []
    for i, row in enumerate(rows):
        row = row.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        parts.append(f"BT /F1 11 Tf 1 0 0 1 {x} {top - i * step} Tm ({row}) Tj ET")
    return "\n".join(parts)


ART1 = (
    "Art. 1. Ustawa okresla zasady prowadzenia rejestru i obowiazki",
    "organow prowadzacych rejestr oraz tryb skladania wnioskow o wpis.",
    "Art. 2. Rejestr prowadzi minister wlasciwy do spraw administracji",
    "publicznej w systemie teleinformatycznym.",
)
ART2 = (
    "Art. 3. Ustawa wchodzi w zycie po uplywie 14 dni od dnia ogloszenia,",
    "z wyjatkiem przepisow, ktore wchodza w zycie z dniem nastepujacym.",
)


class PdfTextTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def pdf(self, name, pages):
        path = self.root / name
        write_pdf(path, pages)
        return path

    def test_pages_joined_with_form_feed_like_pdftotext(self):
        path = self.pdf("act.pdf", [lines(*ART1), lines(*ART2)])
        got = pdftext.extract(path)
        self.assertEqual(got.engine, "pypdfium2")
        self.assertTrue(got.engine_version.startswith("pypdfium2 "))
        self.assertEqual(got.pages, 2)
        self.assertEqual(got.text.count("\f"), 2)
        self.assertTrue(got.text.endswith("\n\f"))
        self.assertNotIn("\r", got.text)
        self.assertEqual(got.pdf_sha256, hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertFalse(got.needs_ocr)
        self.assertEqual(got.flags, [])
        units = [
            (u[0], u[2], u[3]) for u in split_text(got.text, False, eli="DU/2026/1")
        ]
        self.assertEqual(units, [("Art. 1", 1, 1), ("Art. 2", 1, 1), ("Art. 3", 2, 2)])
        self.assertIn("obowiazki\norganow prowadzacych", got.text)

    def test_deterministic_output(self):
        path = self.pdf("act.pdf", [lines(*ART1), lines(*ART2)])
        first, second = pdftext.extract(path), pdftext.extract(path)
        self.assertEqual(first, second)
        copy = self.root / "copy.pdf"
        shutil.copyfile(path, copy)
        self.assertEqual(pdftext.extract(copy).text, first.text)

    def test_image_only_or_empty_pages_need_ocr(self):
        scan = "q 0.5 g 72 72 451 698 re f Q"  # a filled area, no text layer
        got = pdftext.extract(self.pdf("scan.pdf", [scan, None]))
        self.assertEqual(got.pages, 2)
        self.assertEqual(got.text, "\f\f")
        self.assertEqual(got.flags, ["empty"])
        self.assertTrue(got.needs_ocr)

    def test_flags_for_short_and_sparse_text(self):
        got = pdftext.extract(
            self.pdf("short.pdf", [lines("Obwieszczenie"), lines(*ART1)])
        )
        self.assertEqual(got.flags, ["sparse_page"])
        self.assertFalse(got.needs_ocr)  # 2 pages, enough text on average
        got = pdftext.extract(self.pdf("tiny.pdf", [lines("Obwieszczenie Marszalka")]))
        self.assertEqual(got.flags, ["short", "sparse_page", "no_unit_marker"])
        self.assertTrue(got.needs_ocr)

    def test_rotated_table_keeps_lines(self):
        rotated = "\n".join(
            f"BT /F1 9 Tf 0 1 -1 0 {100 + 14 * i} 100 Tm (wiersz tabeli numer {i} kwota 1 000,00) Tj ET"
            for i in range(6)
        )
        page = (
            rotated
            + "\n"
            + lines("§ 2. Rozporzadzenie wchodzi w zycie z dniem ogloszenia.", top=60)
        )
        got = pdftext.extract(self.pdf("rotated.pdf", [page]))
        rows = [r for r in got.text.split("\n") if r.startswith("wiersz")]
        self.assertEqual(len(rows), 6)
        self.assertIn("\n§ 2. Rozporzadzenie", got.text)

    def test_engine_selection(self):
        self.assertEqual(pdftext.DEFAULT_ENGINE, "pypdfium2")
        self.assertEqual(pdftext.engines()[0], "pypdfium2")
        path = self.pdf("act.pdf", [lines(*ART1)])
        with self.assertRaisesRegex(RuntimeError, "not available"):
            pdftext.extract(path, engine="tesseract")
        with patch("tools.pdftext.shutil.which", return_value=None):
            self.assertEqual(pdftext.engines(), ["pypdfium2"])
            with self.assertRaisesRegex(RuntimeError, "not available"):
                pdftext.extract(path, engine="pdftotext")
            self.assertEqual(pdftext.extract(path).engine, "pypdfium2")
        with (
            patch("tools.pdftext._pdfium_available", return_value=False),
            self.assertRaisesRegex(RuntimeError, "not available"),
        ):
            pdftext.extract(path)

    @unittest.skipUnless(shutil.which("pdftotext"), "Poppler not installed")
    def test_same_units_as_pdftotext(self):
        path = self.pdf("act.pdf", [lines(*ART1), lines(*ART2)])
        a = pdftext.extract(path, engine="pdftotext")
        b = pdftext.extract(path)
        self.assertEqual(a.engine, "pdftotext")
        self.assertEqual(
            (a.pages, a.flags, a.needs_ocr), (b.pages, b.flags, b.needs_ocr)
        )
        units = [split_text(t.text, False) for t in (a, b)]
        a_units, b_units = (
            [(u[0], u[2], u[3], u[5].split()) for u in x] for x in units
        )
        self.assertEqual(a_units, b_units)

    def test_unreadable_pdf(self):
        path = self.root / "broken.pdf"
        path.write_bytes(b"%PDF-1.4\nthis is not a pdf")
        with self.assertRaisesRegex(RuntimeError, "PDFium cannot read broken.pdf"):
            pdftext.extract(path)


class NormaliseTests(unittest.TestCase):
    def test_line_breaks_hyphens_and_spaces(self):
        raw = "Art.\u202f20zh. Przepis\xa0stosuje \r\nsię do rozporządze\x02nia i układu mięśniowo-\r\n-szkieletowego.  \r\n"
        self.assertEqual(
            pdftext.normalise_pdfium(raw),
            "Art. 20zh. Przepis stosuje\nsię do rozporządzenia i układu mięśniowo-szkieletowego.\n",
        )

    def test_superscripts_join_their_heading(self):
        raw = "Art. 3\r\n[1]\r\n. § 1. Treść.\r\n§ 2\r\n[1]\r\n. Dalej.\r\nArt. 4\r\n1\r\n. § 1. Inna.\r\n"
        text = pdftext.normalise_pdfium(raw)
        self.assertEqual(
            text, "Art. 3[1]. § 1. Treść.\n§ 2[1]. Dalej.\nArt. 41. § 1. Inna.\n"
        )
        self.assertEqual(
            [u[0] for u in split_text(text, False)], ["Art. 3[1]", "Art. 41"]
        )

    def test_no_page_break_inside_a_page(self):
        self.assertEqual(pdftext.normalise_pdfium("a\fb\r\n"), "a b\n")
        self.assertEqual(pdftext.normalise_pdfium(" \r\n\r\n"), "")

    def test_number_lists_are_not_glued(self):
        raw = "1\r\n2\r\n3\r\nArt. 5\r\nust. 2\r\n"
        self.assertEqual(pdftext.normalise_pdfium(raw), "1\n2\n3\nArt. 5\nust. 2\n")


if __name__ == "__main__":
    unittest.main()
