import json
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tools.relations import CHANGE, NOTICE, build, chronology, related


class TestRelations(unittest.TestCase):
    def test_notice_dates(self):
        older, newer = "DU/2025/1", "DU/2026/2"
        refs = {
            NOTICE: [{"id": older}, {"id": newer}],
            CHANGE: [{"date": "2026-03-02"}],
        }
        nodes = {
            older: {"promulgation": "2025-01-01"},
            newer: {"announcementDate": "2026-03-01", "promulgation": "2026-03-05"},
        }
        result = chronology(refs, nodes, True)
        self.assertEqual(result[3:8], (newer, "2026-03-05", "2026-03-01", None, None))
        self.assertIn("changes_after_announcement", result)
        refs[CHANGE].append({"date": "2026-03-06"})
        self.assertIn("changes_after_publication", chronology(refs, nodes, True))
        refs[CHANGE] = [{}]
        self.assertIn("undated_changes", chronology(refs, nodes, True))
        nodes.pop(newer)
        self.assertIn("incomplete_notice_dates", chronology(refs, nodes, True))
        self.assertIn("no_notice", chronology({CHANGE: [{}]}, nodes, True))

    def test_read_graph(self):
        with TemporaryDirectory() as work:
            root = Path(work)
            detail = root / "cache/eli/act/DU/2025/1.json"
            annual = root / "cache/eli/list/DU/2025.json"
            detail.parent.mkdir(parents=True)
            annual.parent.mkdir(parents=True)
            source = "DU/2025/1"
            target = "MP/1920/1"
            entry = {
                "ELI": source,
                "references": {"Odesłania": [{"id": target}, {"id": target}]},
            }
            detail.write_text(json.dumps(entry))
            annual.write_text(json.dumps({"items": [{"ELI": source}]}))
            conn = sqlite3.connect(root / "acts.sqlite")
            conn.execute("CREATE TABLE acts(eli,source,pdf_sha256,text_sha256,flags)")
            conn.execute(
                "INSERT INTO acts VALUES(?,?,?,?,?)",
                (source, "doc", "sha", "txt", "[]"),
            )
            conn.commit()
            conn.close()
            self.assertEqual(build(root)["links"], 2)
            db = root / "relations.sqlite"
            answer = related(db, target, limit=1, offset=1, relation="Odesłania")
            self.assertEqual(answer["total"], 2)
            self.assertIsNone(answer["coverage"])
            self.assertEqual(answer["links"][0]["direction"], "in")
            self.assertEqual(answer["links"][0]["source_revision"], "sha")
            self.assertEqual(answer["links"][0]["ordinal"], 1)
            self.assertEqual(related(db, source)["links"][0]["direction"], "out")
            detail.write_text("{}")
            with self.assertRaises(KeyError):
                build(root)
            self.assertEqual(related(db, target)["total"], 2)
