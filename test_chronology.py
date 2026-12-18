import json
import os
import random
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from tools.chronology import (
    DATE_KINDS,
    count_dates,
    fetched_at,
    iso_date,
    notice_dates,
    select_notice,
)
from tools.relations import NOTICE


def pick(ids, published=None):
    return select_notice(ids, published)


class TestSelection(unittest.TestCase):
    def test_reversed_and_shuffled_order(self):
        ids = ["DU/2019/7", "DU/2021/3", "DU/2020/1500", "DU/2021/12"]
        dates = {
            "DU/2019/7": "2019-01-04",
            "DU/2020/1500": "2020-08-30",
            "DU/2021/3": "2021-01-02",
            "DU/2021/12": "2021-01-05",
        }
        expected = pick(ids, dates)
        self.assertEqual(expected.notice, "DU/2021/12")
        self.assertEqual(expected.flags, ())
        self.assertEqual(pick(list(reversed(ids)), dates), expected)
        rng = random.Random(7)
        for _ in range(20):
            rng.shuffle(ids)
            self.assertEqual(pick(ids, dates), expected)
            self.assertEqual(pick(ids).notice, expected.notice)

    def test_several_in_one_year_compare_positions_numerically(self):
        ids = ["DU/2024/95", "DU/2024/900", "DU/2024/10"]
        self.assertEqual(pick(ids).notice, "DU/2024/900")
        same_day = dict.fromkeys(ids, "2024-07-01")
        result = pick(ids, same_day)
        self.assertEqual(result.notice, "DU/2024/900")
        self.assertEqual(result.flags, ())

    def test_unknown_dates(self):
        ids = ["DU/2025/5", "DU/2026/1677"]
        # Newer position without a publication date still wins over a dated one.
        result = pick(ids, {"DU/2025/5": "2025-01-03"})
        self.assertEqual(result.notice, "DU/2026/1677")
        self.assertEqual(result.flags, ("undated_selection",))
        result = pick(ids, {"DU/2025/5": "2025-01-03", "DU/2026/1677": "15.01.2026"})
        self.assertEqual(result.notice, "DU/2026/1677")
        self.assertEqual(result.flags, ("malformed_date", "undated_selection"))
        self.assertEqual(pick(ids, {}).flags, ("undated_selection",))
        self.assertEqual(pick(ids, None).flags, ())  # dates not consulted
        self.assertIsNone(pick([]))

    def test_conflicting_id_and_date(self):
        ids = ["DU/2024/900", "DU/2024/10"]
        result = pick(ids, {"DU/2024/900": "2024-01-05", "DU/2024/10": "2024-06-01"})
        self.assertEqual(result.notice, "DU/2024/900")
        self.assertEqual(result.flags, ("date_order_conflict",))
        result = pick(["DU/2024/5", "DU/2023/9"], {"DU/2024/5": "2023-12-30"})
        self.assertEqual(result.notice, "DU/2024/5")
        self.assertEqual(result.flags, ("year_mismatch",))

    def test_unparsed_ids_rank_last(self):
        result = pick(["MP/2026/1", "DU/2001/2", "DU/2001/2"])
        self.assertEqual(result.notice, "DU/2001/2")
        self.assertEqual(result.flags, ("unparsed_id",))
        self.assertEqual(pick(["x", "y"]).notice, "y")


class TestDates(unittest.TestCase):
    def test_iso_date(self):
        self.assertEqual(iso_date("2026-08-04"), "2026-08-04")
        for bad in (
            None,
            "",
            "2026-02-30",
            "2026-8-4",
            "2026-08-04T10:00:00",
            20260804,
        ):
            self.assertIsNone(iso_date(bad))

    def test_kinds_are_not_mixed(self):
        record = {"announcementDate": "2026-06-25", "changeDate": "2026-10-26T10:02:14"}
        dates = notice_dates(record)
        self.assertEqual(
            dates, {"published": None, "signed": "2026-06-25", "in_force": None}
        )
        record["promulgation"] = "2026-08-04"
        detail = {"entryIntoForce": "2026-08-05", "validFrom": "2026-09-01"}
        self.assertEqual(
            notice_dates(record, detail),
            {
                "published": "2026-08-04",
                "signed": "2026-06-25",
                "in_force": "2026-08-05",
            },
        )
        self.assertEqual(notice_dates({"promulgation": "2026-08-04"})["signed"], None)

    def test_fetched(self):
        with TemporaryDirectory() as work:
            pdf = Path(work) / "DU-2026-1.pdf"
            self.assertEqual(fetched_at("DU/2026/1", pdf, {}), (None, None))
            pdf.write_bytes(b"%PDF-")
            os.utime(pdf, (0, 86400))
            self.assertEqual(
                fetched_at("DU/2026/1", pdf, {}),
                ("1970-01-02T00:00:00Z", "file_mtime"),
            )
            log = {"DU/2026/1": "2026-12-15T13:20:00Z"}
            self.assertEqual(
                fetched_at("DU/2026/1", pdf, log),
                ("2026-12-15T13:20:00Z", "recorded"),
            )

    def test_count(self):
        rows = [
            {
                "published": "2020-01-01",
                "signed": None,
                "in_force": None,
                "fetched": "x",
                "fetched_basis": "recorded",
            },
            {
                "published": None,
                "signed": "2019-12-01",
                "in_force": None,
                "fetched": None,
                "fetched_basis": None,
            },
        ]
        counts = count_dates(rows)
        self.assertEqual(list(counts), list(DATE_KINDS))
        self.assertEqual(counts["published"], {"known": 1, "unknown": 1})
        self.assertEqual(counts["signed"], {"known": 1, "unknown": 1})
        self.assertEqual(counts["in_force"], {"known": 0, "unknown": 2})
        self.assertEqual(
            counts["fetched"],
            {"known": 1, "unknown": 1, "recorded": 1, "file_mtime": 0},
        )


ACTS = {
    # act: notice references in ELI order (deliberately not sorted)
    "DU/2001/1": ["DU/2020/10", "DU/2024/95", "DU/2024/900"],
    "DU/2002/2": ["DU/2026/1677", "DU/2025/3"],
    "DU/2003/3": ["DU/2024/7", "DU/2024/40"],
}
LIST = {
    "DU/2020/10": {"promulgation": "2020-02-01", "announcementDate": "2020-01-10"},
    "DU/2024/95": {"promulgation": "2024-02-01", "announcementDate": "2024-01-10"},
    "DU/2024/900": {"promulgation": "2024-07-01", "announcementDate": "2024-06-01"},
    "DU/2025/3": {"promulgation": "2025-01-03", "announcementDate": "2024-12-20"},
    # DU/2026/1677 is not on the annual list (as in the real release)
    "DU/2024/7": {"promulgation": "2024-09-01", "announcementDate": "2024-08-01"},
    "DU/2024/40": {"promulgation": "2024-01-20"},
}


def mini_release(root):
    flags = ["original_with_amendments", "original_only_with_amendments"]
    lines = [json.dumps({"eli": e, "flags": flags}) for e in ACTS]
    (root / "audit/acts").mkdir(parents=True)
    (root / "audit/acts/acts.jsonl").write_text("\n".join(lines) + "\n")
    with closing(sqlite3.connect(root / "acts.sqlite")) as db:
        db.execute("CREATE TABLE acts(eli,source,pdf_sha256,text_sha256,flags)")
        db.executemany(
            "INSERT INTO acts VALUES(?,'doc','sha','txt',?)",
            [(e, json.dumps(flags)) for e in ACTS],
        )
        db.commit()
    years = {}
    for eli, notices in ACTS.items():
        detail = root / "cache/eli/act" / (eli + ".json")
        detail.parent.mkdir(parents=True, exist_ok=True)
        refs = {NOTICE: [{"id": n} for n in notices]}
        detail.write_text(json.dumps({"ELI": eli, "references": refs}))
        years.setdefault(eli.split("/")[1], []).append({"ELI": eli, "title": eli})
    for eli, rec in LIST.items():
        years.setdefault(eli.split("/")[1], []).append({"ELI": eli, **rec})
    # Notice detail cached for one notice only: entry into force known there.
    detail = root / "cache/eli/act/DU/2024/900.json"
    detail.parent.mkdir(parents=True, exist_ok=True)
    detail.write_text(
        json.dumps({"ELI": "DU/2024/900", "entryIntoForce": "2024-07-02"})
    )
    for year, items in years.items():
        path = root / f"cache/eli/list/DU/{year}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"items": items}))


class TestCallersAgree(unittest.TestCase):
    def test_notices_relations_and_index(self):
        from tools import notice_index, relations
        from tools.notices import candidates

        with TemporaryDirectory() as work:
            root = Path(work)
            mini_release(root)
            links = candidates(root)
            self.assertEqual(
                links,
                {
                    "DU/2001/1": "DU/2024/900",
                    "DU/2002/2": "DU/2026/1677",
                    "DU/2003/3": "DU/2024/40",
                },
            )
            result = relations.build(root)
            self.assertEqual(
                result["selection"], {"undated_selection": 1, "date_order_conflict": 1}
            )
            with closing(sqlite3.connect(root / "relations.sqlite")) as db:
                db.row_factory = sqlite3.Row
                rows = {
                    r["eli"]: dict(r)
                    for r in db.execute(
                        "SELECT * FROM coverage WHERE latest_notice IS NOT NULL"
                    )
                }
            self.assertEqual({e: r["latest_notice"] for e, r in rows.items()}, links)
            first = rows["DU/2001/1"]
            self.assertEqual(
                (
                    first["notice_published"],
                    first["notice_signed"],
                    first["notice_in_force"],
                    first["notice_selection"],
                ),
                ("2024-07-01", "2024-06-01", "2024-07-02", None),
            )
            undated = rows["DU/2002/2"]
            self.assertEqual(
                (undated["notice_published"], undated["notice_signed"]), (None, None)
            )
            self.assertEqual(undated["notice_selection"], "undated_selection")
            self.assertEqual(undated["warning"], "incomplete_notice_dates")
            conflict = rows["DU/2003/3"]
            self.assertEqual(
                (conflict["notice_published"], conflict["notice_signed"]),
                ("2024-01-20", None),
            )
            self.assertEqual(conflict["notice_selection"], "date_order_conflict")
            self.assertEqual(conflict["warning"], "notice_order_conflict")

            # The index accepts the shared selection and keeps every date kind apart.
            (root / "notices").mkdir()
            (root / "notices/links.json").write_text(json.dumps(links))
            pdf = root / "notices/pdf/DU-2024-900.pdf"
            pdf.parent.mkdir()
            pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
            os.utime(pdf, (0, 86400))
            (root / "notices/fetched.json").write_text(
                json.dumps({"DU/2024/40": "2026-12-15T13:00:00Z"})
            )
            notice_index.build(root, partial=True)
            with closing(sqlite3.connect(root / "notices.sqlite")) as db:
                db.row_factory = sqlite3.Row
                got = {
                    r["eli"]: dict(r)
                    for r in db.execute(
                        "SELECT eli,notice,published,signed,in_force,fetched,fetched_basis,selection FROM notices"
                    )
                }
            self.assertEqual(
                got["DU/2001/1"],
                {
                    "eli": "DU/2001/1",
                    "notice": "DU/2024/900",
                    "published": "2024-07-01",
                    "signed": "2024-06-01",
                    "in_force": "2024-07-02",
                    "fetched": "1970-01-02T00:00:00Z",
                    "fetched_basis": "file_mtime",
                    "selection": None,
                },
            )
            self.assertEqual(
                (got["DU/2003/3"]["fetched"], got["DU/2003/3"]["fetched_basis"]),
                ("2026-12-15T13:00:00Z", "recorded"),
            )
            self.assertEqual(
                (got["DU/2002/2"]["fetched"], got["DU/2002/2"]["published"]),
                (None, None),
            )
            dates = notice_index.summary(root)["dates"]
            self.assertEqual(dates["published"], {"known": 2, "unknown": 1})
            self.assertEqual(dates["signed"], {"known": 1, "unknown": 2})
            self.assertEqual(dates["in_force"], {"known": 1, "unknown": 2})
            self.assertEqual(
                dates["fetched"],
                {"known": 2, "unknown": 1, "recorded": 1, "file_mtime": 1},
            )
            note = notice_index.read_notice(root, "DU/2003/3")
            self.assertIn("notice_order_conflict", note["warnings"])
            self.assertIn("date_order_conflict", note["warnings"])


if __name__ == "__main__":
    unittest.main()
