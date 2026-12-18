"""Privacy scan layer 1 (S04): synthetic positive and negative controls only."""

import json
import random
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from tools import privacy_scan as ps


def pesel():
    rnd = random.Random(7)
    while True:
        d = f"{rnd.randint(50, 99):02d}{rnd.randint(1, 12):02d}{rnd.randint(1, 28):02d}{rnd.randint(0, 9999):04d}"
        w = (1, 3, 7, 9, 1, 3, 7, 9, 1, 3)
        c = (10 - sum(int(a) * b for a, b in zip(d, w, strict=True)) % 10) % 10
        return d + str(c)


def nip():
    rnd = random.Random(3)
    while True:
        d = "".join(str(rnd.randint(0, 9)) for _ in range(9))
        c = (
            sum(int(a) * b for a, b in zip(d, (6, 5, 7, 2, 3, 4, 5, 6, 7), strict=True))
            % 11
        )
        if c != 10 and len(set(d)) > 2:
            s = d + str(c)
            return f"{s[:3]}-{s[3:6]}-{s[6:8]}-{s[8:]}"


def iban():
    bban = "1090101400000712198128" + "7400"  # 26 - 2 digits, synthetic
    bban = bban[:24]
    check = 98 - int(bban + "252100") % 97
    return f"PL{check:02d}{bban}"


def rec(**fields):
    base = {
        "id": "fd-0000000000000001",
        "title": "Odesłanie do uchylonego przepisu",
        "claim": "Przepis odsyła do jednostki, której brak w obecnym brzmieniu ustawy.",
        "quotes": [
            {
                "text": "pokrzywdzony może złożyć wniosek",
                "match": "exact",
                "unit_ids": [],
            }
        ],
        "dates": {"analysed": "2026-12-15"},
    }
    base.update(fields)
    return base


class Positive(unittest.TestCase):
    def codes(self, text, prose=True):
        return ps.scan_text(text, prose)

    def test_identifiers_with_checksums(self):
        self.assertIn("pesel", self.codes(f"numer {pesel()} w aktach"))
        self.assertIn("nip", self.codes(f"NIP {nip()}"))
        self.assertIn("iban", self.codes(f"rachunek {iban()}"))
        self.assertIn("krs", self.codes("KRS 0000123456"))

    def test_contact_data(self):
        self.assertIn("phone", self.codes("kontakt +48 600 700 800"))
        self.assertIn("street_address", self.codes("mieszka przy ul. Kwiatowa 5/3"))
        self.assertIn("postal_address", self.codes("adres 00-950 Warszawa"))

    def test_hidden_encodings_are_decoded(self):
        self.assertIn("hidden_encoding", self.codes("sprawa\u200b opisana"))
        r = ps.scan_record(rec(detail="Zob. akta I\u200b C 123/24 w aktach."))
        self.assertEqual(r["decision"], "block")
        r = ps.scan_record(rec(detail="Kontakt: jan%40example.com"))
        self.assertEqual(r["decision"], "block")
        r = ps.scan_record(rec(detail="Kontakt: jan&#64;example.com"))
        self.assertEqual(r["decision"], "block")

    def test_combination_of_day_place_and_event(self):
        r = ps.scan_record(
            rec(
                detail="Dnia 5 maja 2019 r. w Kozienicach doszło do wypadku pracownika."
            )
        )
        self.assertIn("combination", {h["code"] for h in r["hits"]})

    def test_role_and_sensitive_topic_in_prose(self):
        r = ps.scan_record(
            rec(claim="Wnioskodawca miał stan zdrowia uniemożliwiający pracę.")
        )
        codes = {h["code"] for h in r["hits"]}
        self.assertTrue({"role_in_prose", "sensitive_in_prose"} <= codes)
        self.assertEqual(r["decision"], "review")

    def test_nested_json_and_keys_are_read(self):
        r = ps.scan_record(rec(evidence=[{"type": "x", "detail": "tel. 22 123 45 67"}]))
        self.assertEqual(r["hits"][0]["fields"], ["evidence[].detail"])

    def test_traces_of_private_work_block(self):
        for text in (
            "Brzmienia art. 9 nie ma w pakiecie, więc wniosek jest ostrożny.",
            "Według materiału roboczego akt uchylono.",
            "Pozycja D1 A5 dotyczy tego samego przepisu.",
            "Raport M1 klasyfikuje różnicę.",
            "Jednostka ma flagę font_mojibake.",
            "Uruchom LEXSCOPE_RELEASE=x python -m tools.find.",
            "Nie cytuję go, bo tekst jest uszkodzony.",
            "Sprawdziłem brzmienie w wydaniu.",
            "Plik leży w data/candidates/run/units.sqlite.",
        ):
            self.assertIn("provenance", self.codes(text), text)
            self.assertEqual(
                ps.scan_record(rec(detail=text))["decision"], "block", text
            )

    def test_process_hint_needs_review(self):
        for text in (
            "Sprawdzono w lokalnym wydaniu; bez recenzji prawnika.",
            "Według dostępnych informacji akt uchylono.",
            "Wynik testu daty formalnej nie przesądza o wadzie.",
            "Tekst jednostki może zawierać błędy odczytu.",
        ):
            self.assertIn("process_hint", self.codes(text), text)
            self.assertEqual(
                ps.scan_record(rec(detail=text))["decision"], "review", text
            )

    def test_court_hint_needs_review(self):
        self.assertIn(
            "court_hint",
            self.codes("Opis da się podać bez sięgania do sprawy sądowej."),
        )
        self.assertEqual(
            ps.scan_record(
                rec(detail="Opis da się podać bez sięgania do sprawy sądowej.")
            )["decision"],
            "review",
        )


class Negative(unittest.TestCase):
    def test_public_release_wording_passes(self):
        for text in (
            "Tekstu tego aktu nie ma w wydaniu LexScope z 2026-12-16.",
            "Tekst aktu w wydaniu ma zniekształcone polskie znaki.",
            "Otwórz art. 9 ustawy DU/2020/374 w ISAP i porównaj z § 4 rozporządzenia.",
            "Nie sprawdzono brzmienia przepisu przejściowego.",
            "Pakietowanie danych opisuje ustawa o statystyce publicznej.",
            "Przepis dodano w ramach pakietu CEPiK 2.0.",
            "Doręczanie pakietów wyborczych w głosowaniu korespondencyjnym.",
        ):
            self.assertNotIn("provenance", ps.scan_text(text), text)

    def test_statute_vocabulary_and_addresses_of_acts_pass(self):
        r = ps.scan_record(rec())  # role only inside a verified quote
        self.assertEqual(r["decision"], "pass", r)
        for text in (
            "Rozporządzenie z dnia 9 maja 2007 r. ogłoszone w Dzienniku Ustaw.",
            "Kwota 100 000 000 zł z Funduszu przekazana Ministrowi Zdrowia.",
            "Dz. U. z 2023 r. poz. 1234, art. 12 ust. 3 pkt 4.",
            "Na podstawie art. 9 ust. 5 ustawy świadczenia są finansowane.",
        ):
            r = ps.scan_record(rec(detail=text))
            self.assertEqual(r["decision"], "pass", (text, r))

    def test_report_never_contains_matched_text(self):
        secret = pesel()
        r = ps.scan_records([rec(detail=f"numer {secret}")])
        self.assertNotIn(secret, json.dumps(r))
        self.assertEqual(r["decisions"], {"block": 1})


class Database(unittest.TestCase):
    def test_every_table_and_json_column(self):
        with tempfile.TemporaryDirectory() as t:
            path = Path(t) / "p.sqlite"
            with closing(sqlite3.connect(path)) as db:
                db.execute("CREATE TABLE meta(key TEXT, value TEXT)")
                db.execute("CREATE TABLE findings(id TEXT, evidence TEXT)")
                db.execute("INSERT INTO meta VALUES ('note', 'tel. +48 600 700 800')")
                db.execute(
                    "INSERT INTO findings VALUES ('x', ?)",
                    (json.dumps([{"detail": f"NIP {nip()}"}]),),
                )
                db.commit()
            out = ps.scan_db(path)
            got = {(h["table"], h["code"]) for h in out["hits"]}
            self.assertEqual(got, {("meta", "phone"), ("findings", "nip")})


if __name__ == "__main__":
    unittest.main()
