import json
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from tools.audit_acts import audit, lines


class AuditActsTest(unittest.TestCase):
    def test_partial_sources(self):
        with TemporaryDirectory() as work:
            root = Path(work)
            years = root / "cache/eli/list/DU"
            years.mkdir(parents=True)
            data = [
                {
                    "ELI": "DU/1997/483",
                    "title": "Konstytucja",
                    "type": "Ustawa",
                    "status": "obowiązujący",
                },
                {
                    "ELI": "DU/1997/1",
                    "title": "Test",
                    "type": "Rozporządzenie",
                    "status": "akt posiada tekst jednolity",
                },
                {
                    "ELI": "DU/1997/2",
                    "title": "Test",
                    "type": "Ustawa",
                    "status": "uchylony",
                },
            ]
            annual = years / "1997.json"
            annual.write_text(json.dumps({"count": 3, "items": data}))
            pdf = root / "cache/pdf/DU-1997-1-O.pdf"
            pdf.parent.mkdir()
            pdf.write_bytes(b"%PDF-1.6\n%%EOF")
            row = {"eli": "DU/1997/483", "addr": "art:38a", "text": "foo"}
            (root / "units.jsonl").write_text((json.dumps(row) + "\n") * 2)
            (root / "units_pdf.jsonl").write_text("")
            dest = root / "out"
            totals = audit(root, dest, date(2000, 1, 1))["counts"]["total"]
            self.assertEqual(totals["acts"], 2)
            self.assertEqual(totals["unknown_entry"], 2)
            self.assertEqual(totals["duplicate_unit_address"], 1)
            rows = {r["eli"]: r for r in lines(dest / "acts.jsonl")}
            self.assertIn("missing_or_invalid_pdf", rows["DU/1997/483"]["flags"])
            self.assertEqual(rows["DU/1997/483"]["kind"], "constitution")
            self.assertIn("missing_units_text", rows["DU/1997/1"]["flags"])
            self.assertEqual(rows["DU/1997/1"]["pdf"], pdf.name)
            annual.write_text(json.dumps({"count": 4, "items": data}))
            with self.assertRaises(ValueError):
                audit(root, dest, date.today())
