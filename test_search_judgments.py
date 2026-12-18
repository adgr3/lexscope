import importlib.util
import json
import tempfile
import unittest
from pathlib import Path


@unittest.skipUnless(importlib.util.find_spec("pyarrow"), "install the audit extra")
class SearchTests(unittest.TestCase):
    def test_build_resume_search_get(self):
        import pyarrow as pa
        import pyarrow.parquet as pq

        from tools.audit_judgments import run
        from tools.search_judgments import build, check, get, progress, search

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "juddges/uzp-kio/data"
            data.mkdir(parents=True)
            pq.write_table(
                pa.table(
                    {
                        "id": ["A", "B", "C"],
                        "created": ["2000-01-01"] * 3,
                        "text": ["test", None, "Wyrok składu odwoławczego"],
                    }
                ),
                data / "kio.parquet",
                row_group_size=1,
            )
            saos = root / "cache/saos/j"
            saos.mkdir(parents=True)
            (saos / "j.json").write_text(
                json.dumps({"id": 4, "textContent": "Składu orzekającego"})
            )
            run(root, root / "out")
            cat = root / "out/judgments.sqlite"
            out = root / "fts"
            build(root, cat, out, 1)
            paths = list(out.glob("*.sqlite"))
            self.assertEqual(progress(paths)["indexed"], 3)
            self.assertEqual(len(search(cat, paths, "skladu", 10)), 2)
            result = search(cat, paths, "składu wyrok", 10)
            self.assertEqual(len(result), 1)
            self.assertEqual(
                get(root, cat, result[0]["id"])["body"], "Wyrok składu odwoławczego"
            )
            self.assertEqual(get(root, cat, 4)["body"], "Składu orzekającego")
            with self.assertRaises(ValueError):
                search(cat, paths, '""', 100)
            paths[0].unlink()
            build(root, cat, out, 1)
            self.assertEqual(progress(paths)["indexed"], 3)
            (out / "catalog.sha256").write_text("wrong")
            with self.assertRaises(ValueError):
                check(cat, out, False)
