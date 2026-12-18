import hashlib
import json
import tempfile
import unittest
from pathlib import Path

import lexscope
from tools.build_snapshot import build


class SnapshotTests(unittest.TestCase):
    def test_extract_and_failed_rebuild(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "texts").mkdir()
            (root / "audit/acts").mkdir(parents=True)
            out = root / "test.sqlite"
            eli = "DU/2001/1"
            raw = "Własność\f\fWolność\f".encode()
            sha = hashlib.sha256(raw).hexdigest()
            (root / "texts/doc.txt").write_bytes(raw)
            (root / "audit/acts/acts.jsonl").write_text(
                json.dumps(
                    {
                        "eli": eli,
                        "flags": [],
                        "kind": "statute",
                        "title": "Test",
                        "entry": None,
                        "amending_acts": 1,
                    }
                )
            )
            (root / "texts/manifest.jsonl").write_text(
                json.dumps(
                    {
                        "eli": eli,
                        "flags": [],
                        "kind": "O",
                        "src": "doc.pdf",
                        "pdf_sha256": "a",
                        "sha256": sha,
                        "pages": 3,
                        "file": "doc.txt",
                    }
                )
            )
            (root / "tokens.jsonl").write_text(
                json.dumps(
                    {
                        "eli": eli,
                        "tokens": 4,
                        "sha256": sha,
                        "page_tokens": [2, 0, 2, 0],
                    }
                )
            )
            build(root, out)
            hit = lexscope.search(out, "wolnosc")[0]
            self.assertIn("s. 3", hit["label"])
            self.assertIn("original_with_amendments", hit["label"])
            with self.assertRaises(ValueError):
                lexscope.ingest(out, lexscope.SAMPLE)
            (root / "texts/doc.txt").write_text("changed")
            with self.assertRaises(ValueError):
                build(root, out)
            self.assertEqual(lexscope.fetch(out, hit["id"])["body"], "Wolność")
