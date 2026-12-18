"""S03: findings move to a newer acts release only when what they rest on is unchanged."""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from test_interfaces import ACTS2, make_release
from tools import findings_rebind as fr


def record(rid, eli, units=(), law_as_of="2026-12-15"):
    return {
        "id": rid,
        "series": "D6",
        "eli": eli,
        "unit_id": units[0] if units else None,
        "fragment_id": None,
        "unit_candidates": [],
        "provisions": [{"eli": eli, "unit_ids": list(units)}],
        "quotes": [],
        "acts_checked": [{"eli": eli, "wording": "x", "version_category": None}],
        "dates": {
            "reported": [],
            "analysed": "2026-12-14",
            "law_as_of": law_as_of,
            "about": [],
        },
    }


class Rebind(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        base = Path(cls.tmp.name)
        cls.old, cls.new = base / "old", base / "new"
        with contextlib.redirect_stdout(io.StringIO()):
            make_release(cls.old)
            make_release(cls.new, ACTS2, previous=cls.old)
        (cls.old / "sync.json").write_text(json.dumps({"as_of": "2026-12-15"}))
        (cls.new / "sync.json").write_text(json.dumps({"as_of": "2026-12-16"}))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_records(self, *records):
        return fr.rebind(list(records), self.old, self.new)

    def test_unchanged_unit_is_carried_with_new_law_date_and_old_analysis(self):
        carried, withdrawn, report = self.run_records(
            record("a", "DU/1974/141", ["DU/1974/141:art-52"])
        )
        self.assertEqual(withdrawn, [])
        self.assertEqual(carried[0]["dates"]["law_as_of"], "2026-12-16")
        self.assertEqual(carried[0]["dates"]["analysed"], "2026-12-14")
        self.assertTrue(carried[0]["fragment_id"])
        self.assertEqual(report["compared"], {"units": 1, "acts": 1})

    def test_removed_unit_and_changed_act_withdraw(self):
        carried, withdrawn, _ = self.run_records(
            record("b", "DU/2010/857", ["DU/2010/857:art-39"]),
            record("c", "DU/2010/857", ["DU/2010/857:art-38a"]),
        )
        self.assertEqual(carried, [])
        reasons = {w["id"]: {r.split(":")[0] for r in w["reasons"]} for w in withdrawn}
        self.assertIn("unit_missing", reasons["b"])
        self.assertIn("act_text_changed", reasons["b"])
        self.assertEqual(
            reasons["c"], {"act_text_changed"}
        )  # same unit text, act changed

    def test_record_not_checked_against_old_release_is_withdrawn(self):
        _, withdrawn, _ = self.run_records(
            record("d", "DU/1974/141", ["DU/1974/141:art-52"], "2026-12-01")
        )
        self.assertEqual(withdrawn[0]["reasons"], ["law_as_of_not_old_release"])

    def test_act_level_record_is_noted_and_checked_by_act(self):
        carried, _, report = self.run_records(record("e", "DU/1974/141"))
        self.assertEqual(len(carried), 1)
        self.assertEqual(report["notes"], {"no_unit_link": 1})

    def test_cli_refuses_existing_output(self):
        with tempfile.TemporaryDirectory() as t:
            src = Path(t) / "r.jsonl"
            src.write_text(
                json.dumps(record("a", "DU/1974/141", ["DU/1974/141:art-52"])) + "\n"
            )
            out = Path(t) / "out"
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    fr.main(
                        [
                            str(src),
                            "--old",
                            str(self.old),
                            "--new",
                            str(self.new),
                            "--out",
                            str(out),
                        ]
                    ),
                    0,
                )
                self.assertEqual(
                    fr.main(
                        [
                            str(src),
                            "--old",
                            str(self.old),
                            "--new",
                            str(self.new),
                            "--out",
                            str(out),
                        ]
                    ),
                    1,
                )
            self.assertEqual(len((out / "carried.jsonl").read_text().splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
