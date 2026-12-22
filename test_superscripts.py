"""Raised numbers (Art. 21¹), footnotes in the reading view and citation addresses. Offline."""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from test_pdftext import write_pdf
from tools import pdftext
from tools.quality import layout, view_offset
from tools.retrieval import address, missing_address, search_text
from tools.units import split_text


def show(x, y, size, text):
    return f"BT /F1 {size} Tf {x} {y} Td ({text}) Tj ET\n"


class Pdf(unittest.TestCase):
    def test_raised_digits_make_another_article(self):
        page = (
            show(72, 760, 12, "Art. 21")
            + show(107.4, 764.6, 8, "1")
            + show(112, 760, 12, ". Grupa kieruje sie interesem.")
            + show(72, 720, 12, "Art. 211. Zarzad nie konkuruje ze spolka.")
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.pdf"
            write_pdf(path, [page])
            text = pdftext.extract(path).text
        self.assertIn("Art. 21¹.", text)
        self.assertIn("Art. 211.", text)
        labels = [u[0] for u in split_text(text, False)]
        self.assertIn("Art. 21¹", labels)
        self.assertIn("Art. 211", labels)


class Layout(unittest.TestCase):
    VIEW = (
        "Art. 5. § 1. Spółka prowadzi\n\n²⁾ Zmiany tekstu jednolitego ogłoszono w Dz. U. z "
        "2024 r. poz. 1.\n\n2025-01-01\n\n\f©Kancelaria Sejmu\n\ns. 7/9\n\nrejestr wspólników.\n"
        "2) punkt przepisu zostaje."
    )

    def test_footnote_leaves_the_sentence(self):
        text, notes, cuts = layout(self.VIEW)
        self.assertRegex(text, r"Spółka prowadzi\s+rejestr wspólników\.")
        self.assertIn("2) punkt przepisu zostaje.", text)
        self.assertNotIn("Kancelaria", text)
        self.assertEqual([n["mark"] for n in notes], ["²⁾"])
        self.assertIn("Zmiany tekstu jednolitego", notes[0]["text"])
        at = self.VIEW.index("wspólników")
        self.assertEqual(text[view_offset(cuts, at) :][:10], "wspólników")

    def test_plain_text_is_unchanged(self):
        view = "Art. 1. Pracownik ma:\n1) prawo;\n2) obowiązek."
        self.assertEqual(layout(view), (view, [], []))


class Address(unittest.TestCase):
    def test_spellings_of_raised_articles(self):
        want = ("DU/2000/1037", ("Art. 21¹", "Art. 21[1]"))
        for q in (
            "art. 21¹ ksh",
            "art. 21(1) k.s.h.",
            "art. 21[1] § 2 Kodeksu spółek handlowych",
            "Art. 21^1 KSH",
            "ksh art. 21¹",
            "DU/2000/1037 art. 21¹",
        ):
            self.assertEqual(address(q), want, q)
        self.assertEqual(address("art. 211 ksh"), ("DU/2000/1037", ("Art. 211",)))
        self.assertEqual(address("art. 300¹²⁵ ksh")[1][0], "Art. 300¹²⁵")
        self.assertIn("Art. 18[3a]", address("art. 18[3a] kodeksu pracy")[1])

    def test_smaller_units_and_statutes(self):
        self.assertEqual(address("art. 13 ust. 1 pkt 2 lit. a ustawy o VAT"), ("DU/2004/535", ("Art. 13",)))  # fmt: skip
        self.assertEqual(address("DU/2015/1 § 5"), ("DU/2015/1", ("§ 5",)))

    def test_ordinary_queries_are_not_addresses(self):
        for q in ("czas pracy", "2020 kodeks", "urlop 26 dni kodeks pracy", "art. 38a", "§ 5 kp"):  # fmt: skip
            self.assertIsNone(address(q), q)

    def test_index_and_query_share_one_spelling(self):
        for q in ("94[3]", "94(3)", "94^3", "94³"):
            self.assertEqual(search_text(q), "94³")
        self.assertEqual(search_text("20 m²"), "20 m2")
        self.assertEqual(search_text("ustawy²⁾ z").split(), ["ustawy", "z"])
        self.assertEqual(search_text("poz. 1037 (12)"), "poz. 1037 (12)")

    def test_missing_article_names_the_raised_one(self):
        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE units(eli TEXT, label TEXT)")
        db.execute("INSERT INTO units VALUES('DU/2000/1037','Art. 21¹²')")
        got = missing_address(db, *address("art. 2112 ksh"))
        self.assertEqual(got["similar"], ["Art. 21¹²"])
        self.assertEqual(missing_address(db, *address("art. 999a ksh"))["similar"], [])


if __name__ == "__main__":
    unittest.main()
