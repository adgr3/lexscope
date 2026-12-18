"""Case-number and court normalisers, text fingerprints and the order of duplicate evidence."""

import unittest

from tools.judgment_identity import (
    classify,
    court_key,
    court_relation,
    header_date,
    header_signature,
    jaccard,
    minhash,
    minhash_similarity,
    normalize_signature,
    plain_text,
    shingles,
    split_signatures,
    text_hash,
    text_tokens,
)


def rec(**kw):
    base = {
        "source": "pl-court-enriched",
        "source_id": "x",
        "original_id": None,
        "date": "2023-05-10",
        "court": "sa:zmyslonowie",
        "hash": "h1",
        "similarity": None,
    }
    base.update(kw)
    return base


class SignatureTests(unittest.TestCase):
    def test_spacing_case_and_prefix(self):
        for raw in (
            "II AKa 777/23",
            "II  AKa  777 / 23",
            "II AKA 777/23",
            "Sygn. akt II AKa 777/23",
            "sygn. akt: II AKa 777/23.",
            "II\xa0AKa 777/23",
        ):
            self.assertEqual(normalize_signature(raw), "II AKA 777/23", raw)

    def test_roman_arabic_and_separators(self):
        self.assertEqual(normalize_signature("2 AKa 777/23"), "II AKA 777/23")
        self.assertEqual(normalize_signature("I1 C 2411/14"), "I 1 C 2411/14")
        self.assertEqual(normalize_signature("I ACa 000044/2013"), "I ACA 44/13")
        self.assertEqual(normalize_signature("III SA / Gd 340/19"), "III SA/GD 340/19")
        self.assertEqual(normalize_signature("V SA 2308–2309/93"), "V SA 2308-2309/93")
        self.assertEqual(normalize_signature("KIO/ 777/10"), "KIO 777/10")
        self.assertEqual(normalize_signature("KIO 777/2010"), "KIO 777/10")
        self.assertEqual(normalize_signature("KIO/UZP 0123/08"), "KIO/UZP 123/08")

    def test_year_digits_are_kept(self):
        self.assertEqual(normalize_signature("6/II SA 7777/03"), "6/II SA 7777/03")
        self.assertEqual(normalize_signature("I SA  7778/00"), "I SA 7778/00")

    def test_distinct_signatures_stay_distinct(self):
        self.assertNotEqual(
            normalize_signature("II AKa 777/23"), normalize_signature("II AKa 777/22")
        )
        self.assertNotEqual(
            normalize_signature("I C 777/23"), normalize_signature("II C 777/23")
        )
        self.assertIsNone(normalize_signature(""))
        self.assertIsNone(normalize_signature(None))

    def test_split_and_header(self):
        self.assertEqual(
            split_signatures("KIO 7001/10; KIO 7002/10"), ["KIO 7001/10", "KIO 7002/10"]
        )
        self.assertEqual(
            header_signature("Sygn. akt: KIO/UZP 777/08\nPOSTANOWIENIE"),
            "KIO/UZP 777/08",
        )
        self.assertIsNone(header_signature("POSTANOWIENIE\nPREZESA KIO"))
        self.assertEqual(header_date("WYROK z dnia 12 listopada 2008 r."), "2008-11-12")
        self.assertIsNone(header_date("dnia 31 lutego 2020 r."))


class CourtTests(unittest.TestCase):
    def test_names_across_sources(self):
        self.assertEqual(court_key("Sąd Apelacyjnyw Białymstoku"), "sa:bialymstoku")
        self.assertEqual(court_key("Sąd Apelacyjny w Białymstoku"), "sa:bialymstoku")
        self.assertEqual(court_key("Sąd Apelacyjnywe Wrocławiu"), "sa:wroclawiu")
        self.assertEqual(
            court_key("Wojewódzki Sąd Administracyjny w Gorzowie Wlkp."),
            "wsa:gorzowie-wielkopolskim",
        )
        self.assertEqual(court_key("Naczelny Sąd Administracyjny"), "nsa")
        self.assertEqual(court_key("NSA w Warszawie (przed reformą)"), "nsa")
        self.assertEqual(court_key("NSA oz. we Wrocławiu"), "nsa-oz:wroclawiu")
        self.assertEqual(court_key("SUPREME"), "sn")
        self.assertEqual(court_key("Sąd Najwyższy"), "sn")
        self.assertEqual(court_key("NATIONAL_APPEAL_CHAMBER"), "kio")
        self.assertEqual(court_key("Krajowa Izba Odwoławcza"), "kio")
        self.assertEqual(court_key(None, "KIO 12/20"), "kio")

    def test_unknown_bucket(self):
        self.assertEqual(court_key(None), "unknown")
        self.assertEqual(court_key("ADMINISTRATIVE"), "unknown")
        self.assertEqual(court_relation("unknown", "sa:zmyslonowie"), "unknown")
        self.assertEqual(court_relation("sa:zmyslonowie", "sa:zmyslonowie"), "same")
        self.assertEqual(court_relation("sa:zmyslonowie", "sa:testowie"), "conflict")


class TextTests(unittest.TestCase):
    def test_html_converted_before_hash(self):
        html = "<div><p>Wyrok</p><p>Sąd Okręgowy  oddala powództwo.</p></div>"
        plain = "WYROK\n\nSad Okregowy oddala powodztwo"
        self.assertEqual(
            plain_text("saos", html), "Wyrok\n\nSąd Okręgowy oddala powództwo."
        )
        self.assertNotIn("div", text_tokens(plain_text("saos", html)))
        self.assertEqual(
            text_hash(text_tokens(plain_text("saos", html))),
            text_hash(text_tokens(plain)),
        )

    def test_near_duplicate_measure(self):
        words = " ".join(f"slowo{i}" for i in range(300))
        a = shingles(text_tokens("Jan Kowalski " + words))
        b = shingles(text_tokens("J. K. " + words))
        c = shingles(text_tokens(" ".join(f"inne{i}" for i in range(300))))
        self.assertGreater(jaccard(a, b), 0.95)
        self.assertGreater(minhash_similarity(minhash(a), minhash(b)), 0.8)
        self.assertLess(minhash_similarity(minhash(a), minhash(c)), 0.2)
        self.assertIsNone(minhash(set()))


class ClassifyTests(unittest.TestCase):
    def test_source_id_comes_first(self):
        a = rec(source_id="A", date="2020-01-01", court="sa:zmyslonowie", hash="1")
        b = rec(source_id="A", date="2021-01-01", court="sa:testowie", hash="2")
        self.assertEqual(classify(a, b), ("same", "source_id"))

    def test_shared_original_id_across_sources(self):
        a = rec(source="saos", source_id="9", original_id="A", hash="1")
        b = rec(source_id="A", hash="2", date="1999-01-01")
        self.assertEqual(classify(a, b), ("same", "original_id"))

    def test_signature_date_court_then_text(self):
        a = rec(source="saos", source_id="9")
        b = rec(source_id="B")
        self.assertEqual(classify(a, b)[0], "same")
        near = classify(dict(a, hash="other", similarity=0.9), b)
        self.assertEqual(near, ("same", "signature_date_court_near_text"))

    def test_same_signature_in_different_courts_is_distinct(self):
        a = rec(source_id="A", court="sa:kraincu", hash="1", similarity=0.1)
        b = rec(source_id="B", court="sa:bajkowie", hash="2")
        self.assertEqual(classify(a, b), ("distinct", "court_differs"))

    def test_conflicting_metadata_with_same_text_is_uncertain(self):
        a = rec(source_id="A", court="sa:kraincu")
        b = rec(source_id="B", court="sa:bajkowie")
        self.assertEqual(classify(a, b), ("uncertain", "court_differs_text_same"))
        c = rec(source_id="C", date="2023-05-11")
        self.assertEqual(classify(a | {"court": "sa:zmyslonowie"}, c)[0], "uncertain")

    def test_uncertain_cases(self):
        a = rec(source_id="A", hash="1", similarity=0.5)
        b = rec(source_id="B", hash="2")
        self.assertEqual(classify(a, b), ("uncertain", "partial_text_overlap"))
        same_source = classify(dict(a, similarity=0.95), b)
        self.assertEqual(same_source, ("uncertain", "same_source_near_text"))
        self.assertEqual(
            classify(dict(a, similarity=None, hash=None), b),
            ("uncertain", "text_missing"),
        )
        self.assertEqual(
            classify(dict(a, court="unknown", similarity=0.5), b)[0], "uncertain"
        )

    def test_different_texts_same_case_and_missing_dates(self):
        a = rec(source_id="A", hash="1", similarity=0.05)
        b = rec(source_id="B", hash="2")
        self.assertEqual(classify(a, b), ("distinct", "different_text_same_case"))
        self.assertEqual(classify(dict(a, date=""), b)[0], "distinct")
        self.assertEqual(
            classify(dict(a, date="", hash="2", similarity=1.0), b)[0], "same"
        )
        self.assertEqual(
            classify(dict(a, date="", similarity=0.5), b), ("uncertain", "date_missing")
        )


if __name__ == "__main__":
    unittest.main()
