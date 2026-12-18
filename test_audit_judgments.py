"""Small synthetic fixtures for the optional audit dependency."""

import importlib.util
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path


@unittest.skipUnless(importlib.util.find_spec("pyarrow"), "install the audit extra")
class JudgmentAuditTests(unittest.TestCase):
    def test_duplicates_labels_and_locators(self):
        import pyarrow as pa
        import pyarrow.parquet as pq

        from tools.audit_judgments import kio_header, run

        self.assertEqual(kio_header("KIO 777/24 W Y R O K"), ("KIO 777/24", "WYROK"))
        self.assertEqual(
            kio_header("POSTANOWIENIE dotyczące WYROKU")[1], "POSTANOWIENIE"
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "juddges/pl-court-enriched/data"
            data.mkdir(parents=True)
            pq.write_table(
                pa.table(
                    {
                        "_id": ["A", "A", None],
                        "signature": ["III A", None, None],
                        "date": ["2020-12-01"] * 3,
                        "court_name": ["court"] * 3,
                        "type": ["SENTENCE, REASON", "REASON", "DECISION"],
                        "text": ["ą", None, ""],
                    }
                ),
                data / "x.parquet",
            )
            saos = root / "cache/saos/j"
            saos.mkdir(parents=True)
            (saos / "j.json").write_text(
                json.dumps(
                    {
                        "id": 4,
                        "judgmentType": "SENTENCE",
                        "source": {"code": "COMMON_COURT", "judgmentId": "A"},
                    }
                )
            )
            run(root, root / "out")
            report = json.loads((root / "out/summary.json").read_text())
            common = report["pl-court-enriched"]
            self.assertEqual(common["missing_ids"], 1)
            self.assertEqual(common["duplicate_excess"], 1)
            self.assertEqual(common["sentence_flagged"], 1)
            self.assertEqual(common["text_bytes"], 2)
            self.assertEqual(
                report["saos"]["common_overlap_by_original_id"]["records"], 1
            )
            db = sqlite3.connect(root / "out/judgments.sqlite")
            try:
                self.assertEqual(
                    db.execute(
                        "SELECT row_index FROM documents WHERE kind='DECISION'"
                    ).fetchone()[0],
                    2,
                )
            finally:
                db.close()
