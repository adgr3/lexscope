import importlib.util
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import qwen, qwen_blocks

MODEL = "qwen3-embedding:0.6b"


def fake_request(endpoint, payload=None):
    import numpy as np

    if endpoint == "tags":
        return {"models": [{"name": MODEL, "digest": "d1"}]}
    out = []
    for text in payload["input"]:
        rng = np.random.default_rng(abs(hash(text)) % (2**32))
        out.append(rng.normal(size=8).tolist())
    return {"embeddings": out}


@unittest.skipUnless(importlib.util.find_spec("numpy"), "semantic extra")
class QwenBlocksTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        db = sqlite3.connect(self.root / "units.sqlite")
        db.execute("CREATE TABLE units(eli,label,body,flags)")
        rows = [
            ("DU/1/1", "Art. 1", "pierwszy " * 300, "[]"),
            ("DU/1/1", "Art. 2", "drugi przepis", "[]"),
            ("DU/2/2", "Art. 1", "trzeci   tekst\n\nz odstepami", "[]"),
        ]
        db.executemany("INSERT INTO units VALUES (?,?,?,?)", rows)
        db.commit()
        db.close()
        self.index = self.root / "full.sqlite"
        with patch.object(qwen, "request", side_effect=fake_request):
            qwen.build(self.root, self.index, MODEL, None, 2, workers=2)

    def tearDown(self):
        self.tmp.cleanup()

    def test_export_verify_and_same_results_as_sqlite(self):
        out = self.root / "small"
        meta = qwen_blocks.export(self.index, self.root, out, "g" * 64, "Q8_0")
        self.assertEqual(meta["count"], qwen_blocks.expected_keys(self.root)[0])
        self.assertEqual(meta["model"]["dim"], 8)
        self.assertEqual(qwen_blocks.verify(out, self.root), [])
        with patch.object(qwen, "request", side_effect=fake_request):
            blocks = qwen_blocks.BlockIndex(self.root, out)
            old = qwen.QwenIndex(self.root, self.index)
            for q in ("drugi", "trzeci tekst", "pierwszy"):
                a, b = blocks.search(q, 3), old.search(q, 3)
                self.assertEqual(a.keys(), b.keys())
                for rid in a:
                    self.assertAlmostEqual(a[rid][0], b[rid][0], places=5)
                    self.assertEqual(a[rid][1], b[rid][1])

    def test_refuses_new_path_sample_and_foreign_units(self):
        out = self.root / "small"
        qwen_blocks.export(self.index, self.root, out)
        with self.assertRaises(ValueError):
            qwen_blocks.export(self.index, self.root, out)  # existing path
        sample = self.root / "sample.sqlite"
        with patch.object(qwen, "request", side_effect=fake_request):
            qwen.build(self.root, sample, MODEL, "DU/2/2", 2)
        with self.assertRaises(ValueError):
            qwen_blocks.export(sample, self.root, self.root / "s2")
        other = self.root / "other"
        other.mkdir()
        (other / "units.sqlite").write_bytes(b"x")
        self.assertTrue(qwen_blocks.verify(out, other))
        with self.assertRaises(ValueError):
            qwen_blocks.BlockIndex(other, out)

    def test_tampering_is_detected(self):
        out = self.root / "small"
        qwen_blocks.export(self.index, self.root, out)
        data = bytearray((out / "vectors.f16").read_bytes())
        data[3] ^= 1
        (out / "vectors.f16").write_bytes(bytes(data))
        self.assertIn(
            "vectors.f16: SHA-256 differs", qwen_blocks.verify(out, self.root)
        )
        (out / "keys.i32").write_bytes(b"")
        self.assertTrue(qwen_blocks.verify(out, self.root))
        meta = json.loads((out / "index.json").read_text())
        meta["format"] = "other"
        (out / "index.json").write_text(json.dumps(meta))
        self.assertTrue(qwen_blocks.verify(out))

    def test_model_digest_change_refuses_search(self):
        out = self.root / "small"
        qwen_blocks.export(self.index, self.root, out)
        blocks = qwen_blocks.BlockIndex(self.root, out)
        with (
            patch.object(qwen, "digest", return_value="other"),
            self.assertRaises(ValueError),
        ):
            blocks.search("x", 1)


if __name__ == "__main__":
    unittest.main()
