"""Read-only duplicate analysis and quality checks on a small synthetic catalogue."""

import hashlib
import importlib.util
import json
import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path

BODY = "Sąd Apelacyjny w Zmyślonowie po rozpoznaniu sprawy karnej " + " ".join(
    f"zdanie{i}" for i in range(200)
)
OTHER = "Postanowienie o kosztach " + " ".join(f"inne{i}" for i in range(200))


def build(root):
    import pyarrow as pa
    import pyarrow.parquet as pq

    from tools.audit_judgments import run

    court = root / "juddges/pl-court-enriched/data"
    court.mkdir(parents=True)
    pq.write_table(
        pa.table(
            {
                "_id": ["C1", "C2", "C3", "C4", "C5"],
                "signature": [
                    "II AKa 777/23",  # same as SAOS by original id
                    "II AKa 777/23",  # other court, same text -> uncertain
                    "II  AKA 777 / 23",  # same court, same text, other record -> same
                    "II AKa 777/23",  # same court, different text -> distinct
                    "II AKa 555/12",
                ],
                "date": ["2023-05-10"] * 4 + ["2012-06-15"],
                "court_name": [
                    "Sąd Apelacyjnyw Zmyślonowie",
                    "Sąd Apelacyjny w Bajkowie",
                    "Sąd Apelacyjny w Zmyślonowie",
                    "Sąd Apelacyjny w Zmyślonowie",
                    "Sąd Apelacyjnyw Kraińcu",
                ],
                "type": ["SENTENCE, REASON"] * 5,
                "text": [BODY, BODY, BODY, OTHER, OTHER],
            }
        ),
        court / "x.parquet",
    )
    saos = root / "cache/saos/j"
    saos.mkdir(parents=True)
    (saos / "1.json").write_text(
        json.dumps(
            {
                "id": 1,
                "judgmentType": "SENTENCE",
                "judgmentDate": "2023-05-10",
                "courtCases": [{"caseNumber": "II AKa 777/23"}],
                "division": {"court": {"name": "Sąd Apelacyjny w Zmyślonowie"}},
                "textContent": "<p>" + BODY + "</p>",
                "source": {"code": "COMMON_COURT", "judgmentId": "C1"},
            }
        )
    )
    (saos / "2.json").write_text(
        json.dumps(
            {
                "id": 2,
                "judgmentType": "SENTENCE",
                "judgmentDate": "2012-06-15",
                "courtCases": [{"caseNumber": "II AKa 555/12"}],
                "division": {"court": {"name": "Sąd Apelacyjny w Bajkowie"}},
                "textContent": "",
                "source": {"code": "COMMON_COURT", "judgmentId": "P9"},
            }
        )
    )
    run(root, root / "out")
    return root / "out/judgments.sqlite"


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


@unittest.skipUnless(importlib.util.find_spec("pyarrow"), "install the audit extra")
class DedupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cat = build(self.root)

    def ids(self):
        with sqlite3.connect(self.cat) as db:
            return dict(db.execute("SELECT source_id,rowid FROM documents"))

    def test_pairs_clusters_and_uncertain_kept_separate(self):
        from tools.judgments_dedup import collapse, run

        before = digest(self.cat)
        out = self.root / "dedup"
        summary = run(self.root, self.cat, out, workers=1)
        self.assertEqual(digest(self.cat), before)  # catalogue untouched
        ids = self.ids()
        db = sqlite3.connect(out / "mapping.sqlite")
        self.addCleanup(db.close)

        def label(a, b):
            a, b = sorted((ids[a], ids[b]))
            return db.execute(
                "SELECT label,reason FROM pairs WHERE a=? AND b=?", (a, b)
            ).fetchone()

        self.assertEqual(label("1", "C1"), ("same", "original_id"))
        self.assertEqual(label("C1", "C3"), ("same", "signature_date_court_hash"))
        self.assertEqual(label("C1", "C2"), ("uncertain", "court_differs_text_same"))
        self.assertEqual(label("C1", "C4"), ("distinct", "different_text_same_case"))
        # identical signature in different courts on the same day stays distinct
        self.assertEqual(label("C5", "2"), ("distinct", "court_differs"))
        members = dict(db.execute("SELECT rid,canonical FROM members"))
        self.assertNotIn(ids["C2"], members)  # uncertain never merged
        self.assertNotIn(ids["C4"], members)
        self.assertEqual(
            {members[ids[k]] for k in ("1", "C1", "C3")}, {min(ids["C1"], ids["1"])}
        )
        self.assertEqual(
            db.execute("SELECT count(*) FROM uncertain").fetchone()[0],
            summary["pairs"]["uncertain"],
        )
        lines = (out / "uncertain.jsonl").read_text().splitlines()
        self.assertEqual(len(lines), summary["pairs"]["uncertain"])
        results = [{"id": ids[k]} for k in ("C1", "C2", "1", "C3")]
        grouped = collapse(results, out / "mapping.sqlite")
        self.assertEqual([r["id"] for r in grouped], [ids["C1"], ids["C2"]])
        self.assertEqual(
            sorted(grouped[0]["duplicates"]), sorted([ids["1"], ids["C3"]])
        )
        # resumable: a second run reuses fingerprints
        run(self.root, self.cat, out, workers=1)

    def test_quality_report(self):
        from tools.judgments_quality import catalogue_checks

        with sqlite3.connect(self.cat.resolve().as_uri() + "?mode=ro", uri=True) as c:
            report = catalogue_checks(c, date(2026, 12, 15))
        self.assertEqual(report["saos"]["empty_text"], 1)
        self.assertEqual(
            report["pl-court-enriched"]["latest_plausible_date"], "2023-05-10"
        )
        self.assertEqual(report["pl-court-enriched"]["records_after_gap_start"], 0)


class DateTests(unittest.TestCase):
    def test_defective_dates(self):
        from tools.judgments_quality import date_problem, signature_year

        today = date(2026, 12, 15)
        self.assertIsNone(date_problem("2023-05-10", "II AKa 777/23", today))
        self.assertEqual(date_problem("", "II AKa 777/23", today), "missing")
        self.assertEqual(date_problem(None, None, today), "missing")
        self.assertEqual(date_problem("3013-12-04", "I ACa 777/13", today), "future")
        self.assertEqual(
            date_problem("0208-03-14", "II K 777/17", today), "before_1900"
        )
        self.assertEqual(date_problem("2023-13-01", None, today), "malformed")
        self.assertEqual(
            date_problem("2018-05-10", "I C 777/19", today), "before_signature_year"
        )
        self.assertEqual(
            date_problem("2015-07-02", "II Ns 777/90", today),
            "long_after_signature_year",
        )
        self.assertEqual(signature_year("KIO 777/2015", today), 2015)
        self.assertEqual(signature_year("II Ns 777/90", today), 1990)
        self.assertIsNone(signature_year("bez sygnatury", today))


if __name__ == "__main__":
    unittest.main()
