"""Coverage of a lite-1 release: acts.sqlite without the versions table (S02, S06)."""

import json
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from tools.coverage_report import report, summarize

ACTS = ("DU/2001/1", "DU/2002/2", "DU/2003/3")


def lite_release(work):
    root = Path(work)
    (root / "sync.json").write_text(
        json.dumps({"as_of": "2026-12-15", "selected": 3, "by_kind": {"Ustawa": 3}})
    )
    with closing(sqlite3.connect(root / "acts.sqlite")) as db:
        db.execute("CREATE TABLE acts(eli TEXT,kind TEXT,flags TEXT)")
        db.executemany("INSERT INTO acts VALUES(?,'Ustawa','[]')", [(e,) for e in ACTS])
        db.commit()
    with closing(sqlite3.connect(root / "units.sqlite")) as db:
        db.execute(
            "CREATE TABLE units(id TEXT PRIMARY KEY,eli TEXT NOT NULL,flags TEXT NOT NULL)"
        )
        db.executemany(
            "INSERT INTO units VALUES(?,?,'[]')",
            [("u1", "DU/2001/1"), ("u2", "DU/2001/1"), ("u3", "DU/2002/2")],
        )
        db.commit()
    return root


class TestLiteCoverage(unittest.TestCase):
    def test_without_versions_table(self):
        with TemporaryDirectory() as work:
            full = report(lite_release(work))
            self.assertEqual(full["with_indexed_pages"], 2)
            self.assertEqual(full["without_pages"], ["DU/2003/3"])
            self.assertIsNone(full["pages"])
            self.assertIsNone(full["tokens"])
            acts = summarize(full)["acts"]
            self.assertEqual((acts["pages"], acts["tokens"]), (None, None))


if __name__ == "__main__":
    unittest.main()
