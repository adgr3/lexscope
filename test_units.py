import hashlib
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from tools.quality import (
    font_mojibake,
    readable,
    superscript_suspects,
    unsplit_reason,
)
from tools.units import (
    SEGMENTER,
    build,
    get_unit,
    list_units,
    quality_summary,
    segmenter,
    split_text,
)

CASES = json.loads(
    (Path(__file__).parent / "test_units_cases.json").read_text(encoding="utf-8")
)


class ExtractionQualityCases(unittest.TestCase):
    """Regression excerpts for B04 (QUALITY.md): real public legal text, expected labels."""

    def test_cases(self):
        for case in CASES:
            with self.subTest(case["name"]):
                text = case["text"]
                rows = list(
                    split_text(
                        text,
                        case["type"] == "Rozporządzenie",
                        ocr=case.get("ocr", False),
                        eli=case.get("eli"),
                    )
                )
                self.assertEqual([r[0] for r in rows], case["labels"])
                self.assertEqual("".join(r[-1] for r in rows), text)
                self.assertEqual([r[1] for r in rows], list(range(1, len(rows) + 1)))
                first = {}
                for r in rows:
                    first.setdefault(r[0], r[4])
                for label, flags in case["flags"].items():
                    for flag in flags:
                        self.assertIn(flag, first[label], label)
                for label, flags in case["absent"].items():
                    for flag in flags:
                        self.assertNotIn(flag, first[label], label)
                for index, flags in case.get("flags_at", {}).items():
                    for flag in flags:
                        self.assertIn(flag, rows[int(index)][4], index)
                for index, flags in case.get("absent_at", {}).items():
                    for flag in flags:
                        self.assertNotIn(flag, rows[int(index)][4], index)

    def test_mojibake_view_does_not_touch_text(self):
        text = "zarzàdza si´, co nast´puje: Rozdzia∏ 1 ˝ycie"
        self.assertTrue(font_mojibake(text))
        self.assertFalse(font_mojibake("zarządza się, co następuje à la carte"))
        self.assertEqual(readable(text), "zarządza się, co następuje: Rozdział 1 życie")
        self.assertEqual(len(readable(text)), len(text))

    def test_superscript_guards(self):
        # quoted art. 13 in an amending act, not 1³: run must start at ¹
        self.assertEqual(superscript_suspects(["Art. 1", "Art. 13", "Art. 2"]), set())
        # 2² without a return to 2/3 is not evidence
        self.assertEqual(
            superscript_suspects(["Art. 2", "Art. 22", "Art. 24", "Art. 25"]), set()
        )
        self.assertEqual(
            superscript_suspects(["Art. 730", "Art. 7301", "Art. 731"]), {1}
        )

    def test_unsplit_reasons(self):
        self.assertEqual(unsplit_reason("\f\f\fDziennik Ustaw\f", []), "image_only")
        self.assertEqual(
            unsplit_reason("x" * 300, ["ocr_unverified"]), "ocr_without_markers"
        )
        noise = "Dliennllt U§taW P6 l: 477. flfh 4. Ze1C1artit:!tn Pafl§tW@W@~~ " * 20
        self.assertEqual(unsplit_reason(noise, []), "garbled_text_layer")


class UnitTests(unittest.TestCase):
    def test_ranges_pages_markers_and_unstructured(self):
        text = "Tytuł\fArt. 1. Tekst\n§ 2. Cytat\fDalszy tekst.\n<Art. 2[3]. Zmiana\nArt. 4–7. (uchylone)\f"
        rows = list(split_text(text, False))
        self.assertEqual(
            [r[0] for r in rows], ["Początek", "Art. 1", "Art. 2[3]", "Art. 4–7"]
        )
        self.assertEqual(rows[1][2:4], (2, 3))
        self.assertEqual(rows[-1][2:4], (3, 3))
        self.assertIn("editorial_marker", rows[2][4])
        self.assertIn("range", rows[3][4])
        self.assertEqual("".join(r[-1] for r in rows), text)
        self.assertEqual(next(iter(split_text("Tekst", True)))[0], "Bez podziału")
        self.assertEqual(next(iter(split_text("§ 3. Test", True)))[0], "§ 3")

    def test_duplicate_labels_pagination_and_atomic_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "texts").mkdir()
            (root / "audit/acts").mkdir(parents=True)
            data = "Tytuł\nArt. 38a. Boisko\fArt. 38a. Sędzia\f".encode()
            name = "DU-2010-857.txt"
            path = root / "texts" / name
            path.write_bytes(data)
            eli = "DU/2010/857"
            doc = {
                "eli": eli,
                "src": "source.pdf",
                "file": name,
                "pdf_sha256": "a" * 64,
                "sha256": hashlib.sha256(data).hexdigest(),
                "flags": ["ocr_unverified"],
                "kind": "O",
                "type": "Ustawa",
            }
            (root / "texts/manifest.jsonl").write_text(json.dumps(doc))
            (root / "audit/acts/acts.jsonl").write_text(
                json.dumps({"eli": eli, "amending_acts": 1, "flags": []})
            )
            db = root / "units.sqlite"
            self.assertEqual(build(root, db)["duplicate_label_rows"], 2)
            records = list_units(db, eli, "Art. 38a")
            self.assertEqual(len(records), 2)
            self.assertNotEqual(records[0]["id"], records[1]["id"])
            self.assertEqual(list_units(db, eli, limit=1, offset=2), records[1:])
            self.assertIn("duplicate_label", records[0]["flags"])
            self.assertIn("original_with_amendments", records[0]["flags"])
            self.assertIn("ocr_unverified", records[0]["flags"])
            self.assertNotIn("body", records[1])
            self.assertIn("Sędzia", get_unit(db, records[1]["id"])["body"])
            path.write_bytes(b"Changed")
            with self.assertRaises(ValueError):
                build(root, db)
            self.assertEqual(list_units(db, eli, "Art. 38a"), records)
            with self.assertRaises(ValueError):
                get_unit(db, "unknown")

    def test_bundled_constitution_numbers(self):
        path = Path(__file__).parent / "sample/constitution.jsonl"
        units = [
            json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
        ]
        self.assertEqual(
            [r["label"] for r in units[1:]], [f"Art. {i}" for i in range(1, 244)]
        )

    def test_segmenter_version_is_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "texts").mkdir()
            (root / "audit/acts").mkdir(parents=True)
            data = b"Art. 1. Tekst\n"
            (root / "texts/DU-2000-1.txt").write_bytes(data)
            doc = {
                "eli": "DU/2000/1",
                "src": "s.pdf",
                "file": "DU-2000-1.txt",
                "pdf_sha256": "b" * 64,
                "sha256": hashlib.sha256(data).hexdigest(),
                "flags": [],
                "kind": "U",
                "type": "Ustawa",
            }
            (root / "texts/manifest.jsonl").write_text(json.dumps(doc))
            (root / "audit/acts/acts.jsonl").write_text(
                json.dumps({"eli": "DU/2000/1", "amending_acts": 0, "flags": []})
            )
            db = root / "out/units.sqlite"
            build(root, db)
            self.assertEqual(segmenter(db), SEGMENTER)
            self.assertEqual(quality_summary(db)["segments"], 1)
            self.assertNotEqual(SEGMENTER, "units-v1")
            with closing(sqlite3.connect(db)) as conn:
                conn.execute("DROP TABLE meta")
                conn.commit()
            self.assertEqual(segmenter(db), "units-v1")
            self.assertIsNone(quality_summary(db))

    @unittest.skipUnless(
        Path("data/releases/2026-12-15/units.sqlite").exists(),
        "needs the local release",
    )
    def test_real_constitution_and_sports(self):
        db = Path("data/releases/2026-12-15/units.sqlite")
        units = list_units(db, "DU/1997/483", limit=500)
        self.assertEqual(
            [r["label"] for r in units[1:]], [f"Art. {i}" for i in range(1, 244)]
        )
        sports = list_units(db, "DU/2010/857", "Art. 38a")
        self.assertEqual(len(sports), 2)
        self.assertIn("boiskach", get_unit(db, sports[0]["id"])["body"])
        self.assertIn("Sędzia sportowy", get_unit(db, sports[1]["id"])["body"])
