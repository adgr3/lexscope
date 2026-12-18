import json
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from tools.sync import fetch_one, save


class SyncTests(unittest.TestCase):
    def test_seed_resume_and_update(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            act = {"eli": "DU/2025/10"}
            meta = json.dumps(
                {"ELI": act["eli"], "texts": [{"type": "U", "fileName": "doc.pdf"}]}
            ).encode()
            original = b"%PDF-1.6 old %%EOF"
            modified = b"%PDF-1.6 new %%EOF"
            seed = root / "old"
            rel = "pdf/DU-2025-10-U.pdf"
            save(seed / rel, original)
            save(seed / "eli/act/DU/2025/10.json", meta)
            stats = Counter()
            with patch("tools.sync.download", side_effect=[meta, modified]) as request:
                fetch_one(root / "copy", seed, act, False, stats)
                self.assertEqual((root / "copy" / rel).read_bytes(), original)
                request.assert_not_called()
                fetch_one(root / "updated", seed, act, True, stats)
                fetch_one(root / "updated", seed, act, True, stats)
                self.assertEqual(request.call_count, 2)
                self.assertEqual((root / "updated" / rel).read_bytes(), modified)
                self.assertEqual((seed / rel).read_bytes(), original)
                self.assertEqual(stats["cached"], 1)
            with patch("tools.sync.download", side_effect=[meta, b"<html>not a PDF"]):
                with self.assertRaises(ValueError):
                    fetch_one(root / "bad", None, act, False, stats)
                self.assertFalse((root / "bad" / rel).exists())
