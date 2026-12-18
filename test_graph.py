"""D03 act graph (tools/graph.py): direction, relation filter, counts, cap.

Offline by default. With LEXSCOPE_RELEASE the real-data check runs on stable facts.
"""

import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from tools.graph import graph

RELEASE = os.environ.get("LEXSCOPE_RELEASE")
CENTRE = "DU/2010/1"


class GraphTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.path = Path(cls.tmp.name) / "relations.sqlite"
        db = sqlite3.connect(cls.path)
        db.executescript(
            """CREATE TABLE nodes(eli TEXT PRIMARY KEY,title TEXT,status TEXT,kind TEXT,published TEXT,signed TEXT);
            CREATE TABLE edges(src TEXT,rel TEXT,dst TEXT,art TEXT,event_date TEXT,ordinal INTEGER);"""
        )
        nodes = [(CENTRE, "Ustawa <b>o czymś</b>", None, "Ustawa", "2010-01-05", None)]
        nodes += [
            (
                f"DU/{2011 + i}/{i}",
                f"Zmiana {i}",
                None,
                "Ustawa",
                f"{2011 + i}-01-01",
                None,
            )
            for i in range(6)
        ]
        nodes += [("DU/2020/9", "Samotny", None, "Ustawa", None, None)]
        db.executemany("INSERT INTO nodes VALUES (?,?,?,?,?,?)", nodes)
        edges = [(CENTRE, "Akty zmieniające", f"DU/{2011 + i}/{i}", None, None, i) for i in range(6)]  # fmt: skip
        edges += [
            # Same relation twice with another article note: one edge.
            (CENTRE, "Akty zmieniające", "DU/2011/0", "art. 2", None, 9),
            (CENTRE, "Inf. o tekście jednolitym", "DU/2013/2", None, "2013-02-02", 0),
            ("DU/2014/3", "Podstawa prawna", CENTRE, None, None, 0),
            # A neighbour missing from nodes is still shown, without a title.
            (CENTRE, "Odesłania", "DU/1999/77", None, None, 0),
        ]
        db.executemany("INSERT INTO edges VALUES (?,?,?,?,?,?)", edges)
        db.commit()
        db.close()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_counts_direction_and_edges(self):
        g = graph(self.path, CENTRE, local={CENTRE, "DU/2011/0"})
        self.assertEqual(
            g["counts"],
            {
                "Akty zmieniające": {"in": 0, "out": 6},
                "Inf. o tekście jednolitym": {"in": 0, "out": 1},
                "Odesłania": {"in": 0, "out": 1},
                "Podstawa prawna": {"in": 1, "out": 0},
            },
        )
        self.assertEqual((g["total"], g["shown"], g["truncated"]), (9, 9, False))
        [inbound] = [x for x in g["edges"] if x["direction"] == "in"]
        self.assertEqual((inbound["source"], inbound["target"]), ("DU/2014/3", CENTRE))
        notice = next(x for x in g["edges"] if x["relation"].startswith("Inf."))
        self.assertEqual((notice["source"], notice["target"]), (CENTRE, "DU/2013/2"))
        self.assertEqual(notice["date"], "2013-02-02")
        nodes = {n["eli"]: n for n in g["nodes"]}
        self.assertEqual(g["centre"]["title"], "Ustawa <b>o czymś</b>")
        self.assertTrue(nodes["DU/2011/0"]["local"])
        self.assertFalse(nodes["DU/2012/1"]["local"])
        self.assertEqual(nodes["DU/2012/1"]["year"], 2012)
        self.assertIsNone(nodes["DU/1999/77"]["title"])
        self.assertEqual(nodes["DU/1999/77"]["year"], 1999)
        only_in = graph(self.path, CENTRE, direction="in")
        self.assertEqual([x["source"] for x in only_in["edges"]], ["DU/2014/3"])
        self.assertEqual(only_in["counts"], g["counts"])

    def test_relation_filter(self):
        g = graph(self.path, CENTRE, relation="Akty zmieniające")
        self.assertEqual({x["relation"] for x in g["edges"]}, {"Akty zmieniające"})
        self.assertEqual(g["total"], 6)
        # Newest first inside a group.
        self.assertEqual(g["edges"][0]["target"], "DU/2016/5")
        empty = graph(self.path, CENTRE, relation="Akty zmieniające", direction="in")
        self.assertEqual((empty["total"], empty["edges"]), (0, []))

    def test_cap_keeps_every_relation(self):
        g = graph(self.path, CENTRE, limit=4)
        self.assertEqual((g["total"], g["shown"], g["truncated"]), (9, 4, True))
        self.assertEqual(len({x["relation"] for x in g["edges"]}), 4)
        self.assertEqual(len(g["nodes"]), 5)

    def test_errors_and_isolated_act(self):
        with self.assertRaises(ValueError):
            graph(self.path, "DU/1900/1")
        for bad in ({"direction": "up"}, {"limit": 0}, {"limit": 201}):
            with self.subTest(**bad), self.assertRaises(ValueError):
                graph(self.path, CENTRE, **bad)
        alone = graph(self.path, "DU/2020/9")
        self.assertEqual((alone["total"], alone["edges"], alone["counts"]), (0, [], {}))
        self.assertEqual([n["eli"] for n in alone["nodes"]], ["DU/2020/9"])


@unittest.skipUnless(RELEASE, "set LEXSCOPE_RELEASE to a full release")
class RealGraphTests(unittest.TestCase):
    def test_sport_act(self):
        from tools.explorer import Explorer

        g = Explorer(Path(RELEASE)).graph("DU/2010/857")
        self.assertGreaterEqual(len(g["counts"]), 3)
        self.assertIn("Inf. o tekście jednolitym", g["counts"])
        self.assertGreater(g["counts"]["Akty zmieniające"]["in"], 0)
        self.assertTrue(g["truncated"])
        self.assertEqual(g["shown"], 40)
        notices = Explorer(Path(RELEASE)).graph(
            "DU/2010/857", relation="Inf. o tekście jednolitym"
        )
        self.assertTrue(notices["edges"])
        self.assertTrue(all(x["source"] == "DU/2010/857" for x in notices["edges"]))


if __name__ == "__main__":
    unittest.main()
