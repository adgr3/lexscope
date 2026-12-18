"""B02: actual-version assessment of amended originals. Synthetic data only."""

import json
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from tools.versions import (
    CATEGORIES,
    VOCABULARY,
    assess,
    build,
    parse_notice,
    repeal_status,
    summary,
    version,
)

AS_OF = "2026-12-15"
ACT = "DU/2015/100"
NOTICE = "DU/2024/900"
PREVIOUS = "DU/2020/50"


def notice_pages(items, base="(Dz. U. z 2020 r. poz. 50)", excluded=True):
    """A modern notice: preamble, numbered list, exclusions, then the annex."""
    body = (
        "DZIENNIK USTAW\nPoz. 900\nOBWIESZCZENIE\nMINISTRA TESTÓW 1)\nz dnia 10 czerwca 2024 r.\n"
        "w sprawie ogłoszenia jednolitego tekstu rozporządzenia Ministra Testów w sprawie prób\n"
        "1. Na podstawie art. 16 ust. 3 ustawy z dnia 20 lipca 2000 r. o ogłaszaniu aktów normatywnych "
        "i niektórych innych aktów prawnych (Dz. U. z 2019 r. poz. 1461) ogłasza się w załączniku do niniejszego "
        "obwieszczenia jednolity tekst rozporządzenia Ministra Testów z dnia 5 marca 2015 r. w sprawie prób "
        f"{base}, z uwzględnieniem zmian wprowa\u00ad\ndzonych:\n{items}\n"
    )
    if excluded:
        body += (
            "2. Podany w załączniku do niniejszego obwieszczenia tekst jednolity rozporządzenia nie obejmuje:\n"
            "1) § 2 rozporządzenia Ministra Testów z dnia 1 lutego 2022 r. zmieniającego rozporządzenie "
            "w sprawie prób (Dz. U. poz. 300), który stanowi:\n„§ 2. Rozporządzenie wchodzi w życie po upływie 14 dni.”;\n"
            "2) § 3 rozporządzenia Ministra Testów z dnia 9 grudnia 2023 r. (Dz. U. z 2024 r. poz. 5), "
            "które stanowią:\n„§ 3. 1) pierwszy 2) drugi”.\n"
        )
    body += (
        "Minister Testów: J. Kowalski\n"
        "1)\nMinister Testów kieruje działem administracji rządowej – próby, na podstawie § 1 ust. 2 "
        "rozporządzenia Prezesa Rady Ministrów z dnia 18 grudnia 2023 r. w sprawie szczegółowego zakresu "
        "działania Ministra Testów (Dz. U. poz. 2704).\n"
    )
    annex = "Dziennik Ustaw –2– Poz. 900\nZałącznik do obwieszczenia Ministra Testów\nz dnia 10 czerwca 2024 r.\n§ 1. Tekst."
    return [body, annex]


ITEMS = (
    "1) rozporządzeniem Ministra Testów z dnia 1 lutego 2022 r. zmieniającym rozporządzenie w sprawie prób "
    "na podstawie ustawy z dnia 27 sierpnia 2004 r. o próbach (Dz. U. poz. 300);\n"
    "2) rozporządzeniem Ministra Testów z dnia 9 grudnia 2023 r. zmieniającym rozporządzenie w sprawie prób "
    "(Dz. U. z 2024 r. poz. 5)."
)
NODES = {
    ACT: {"published": "2015-03-10", "title": "Rozporządzenie w sprawie prób"},
    PREVIOUS: {"published": "2020-01-20", "signed": "2020-01-02"},
    NOTICE: {"published": "2024-06-20", "signed": "2024-06-10"},
    "DU/2018/40": {"published": "2018-01-15", "title": "zmieniające"},
    "DU/2022/300": {"published": "2022-02-03", "title": "zmieniające"},
    "DU/2024/5": {"published": "2024-01-02", "title": "zmieniające"},
    "DU/2024/7": {"published": "2024-01-03", "title": "zmieniające"},
    "DU/2025/11": {"published": "2025-01-05", "title": "zmieniające"},
    "DU/2023/77": {"published": "2023-05-05", "title": "o sprostowaniu błędu"},
}
NOTICE_ROW = {
    "notice": NOTICE,
    "published": "2024-06-20",
    "signed": "2024-06-10",
    "selection": None,
    "status": "text",
    "pages": 2,
}


def act(amendments, detail=None, **other):
    return {
        "eli": ACT,
        "title": "Rozporządzenie w sprawie prób",
        "amendments": [{"id": i, "effective": e} for i, e in amendments],
        "other": {"Inf. o tekście jednolitym": [PREVIOUS, NOTICE], **other},
        "detail": detail,
    }


BASE_AMENDMENTS = [
    ("DU/2018/40", "2018-02-01"),
    ("DU/2022/300", "2022-02-17"),
    ("DU/2024/5", "2024-01-16"),
]


def run(amendments=BASE_AMENDMENTS, pages=None, notice=NOTICE_ROW, **kw):
    parsed = parse_notice(pages or notice_pages(ITEMS)) if notice else None
    return assess(act(amendments, **kw), notice, parsed, NODES, AS_OF)


class TestParse(unittest.TestCase):
    def test_list_and_exclusions(self):
        p = parse_notice(notice_pages(ITEMS))
        self.assertTrue(p["found"])
        self.assertEqual(p["base"], [PREVIOUS])
        # The year comes from the amending act's own date, not from a date in its title,
        # and an explicit "z 2024 r." overrides it. The footnote is not an item.
        self.assertEqual(
            [i["ids"] for i in p["items"]], [["DU/2022/300"], ["DU/2024/5"]]
        )
        self.assertEqual(p["annex_page"], 2)
        self.assertEqual(p["exclusions"]["count"], 2)
        self.assertIn("nie obejmuje", p["exclusions"]["text"])

    def test_single_change_and_original_base(self):
        pages = notice_pages(
            "rozporządzeniem Ministra Testów z dnia 1 lutego 2022 r. zmieniającym rozporządzenie (Dz. U. poz. 300).",
            base="(Dz. U. poz. 100)",
            excluded=False,
        )
        pages[0] = pages[0].replace(
            "zmian wprowa\u00ad\ndzonych:", "zmiany wprowadzonej"
        )
        p = parse_notice(pages)
        self.assertEqual(p["base"], [ACT])
        self.assertEqual([i["ids"] for i in p["items"]], [["DU/2022/300"]])
        self.assertIsNone(p["exclusions"])

    def test_old_issue_layout_and_no_list(self):
        p = parse_notice(
            ["Dziennik Ustaw Nr 11 poz. 62 i 63\nOBWIESZCZENIE ... tekstu"]
        )
        self.assertFalse(p["found"])
        self.assertEqual(p["items"], [])
        self.assertIsNone(p["annex_page"])


class TestAssess(unittest.TestCase):
    def test_no_notice(self):
        r = assess(act(BASE_AMENDMENTS), None, None, NODES, AS_OF)
        self.assertEqual(r["category"], "no_notice")
        self.assertEqual(r["amendments"], 3)
        self.assertIsNone(r["notice"])
        self.assertIn("nie wskazuje obwieszczenia", r["explanation"])
        self.assertEqual(r["links"][0]["url"], f"https://eli.gov.pl/eli/{ACT}/ogl")

    def test_matches_eli(self):
        r = run()
        self.assertEqual(r["category"], "notice_matches_eli")
        self.assertEqual(r["reasons"], [])
        classes = {a["id"]: a["class"] for a in r["evidence"]["amendments"]}
        self.assertEqual(
            classes,
            {
                "DU/2018/40": "before_base",
                "DU/2022/300": "listed",
                "DU/2024/5": "listed",
            },
        )
        self.assertEqual((r["incorporated"], r["before_base"], r["later"]), (2, 1, 0))
        self.assertEqual((r["annex_page"], r["listed"], r["exclusions"]), (2, 2, 2))
        self.assertIn("exclusions", r["notes"])
        self.assertIn("Nie jest to gwarancja aktualności", r["explanation"])
        self.assertNotIn(
            "aktualny", r["explanation"].lower().replace("aktualności", "")
        )
        self.assertEqual(
            [link["url"] for link in r["links"]],
            [
                f"https://eli.gov.pl/eli/{ACT}/ogl",
                f"https://eli.gov.pl/eli/{NOTICE}/ogl",
            ],
        )

    def test_later_amendment(self):
        r = run([*BASE_AMENDMENTS, ("DU/2025/11", "2025-02-01")])
        self.assertEqual(r["category"], "later_amendments")
        self.assertEqual(r["later"], 1)
        self.assertIn("Dz.U. 2025 poz. 11", r["explanation"])

    def test_effective_after_notice_but_listed_is_not_later(self):
        # Published before the notice, in force only later: incorporated, not a later change.
        r = run([("DU/2022/300", "2022-02-17"), ("DU/2024/5", "2024-09-01")])
        self.assertEqual(r["category"], "notice_matches_eli")
        self.assertIn("deferred_effect", r["notes"])

    def test_unlisted_amendment_not_later(self):
        r = run([*BASE_AMENDMENTS, ("DU/2024/7", "2024-01-20")])
        self.assertEqual(r["category"], "notice_unverified")
        self.assertIn("unlisted_amendments", r["reasons"])
        self.assertEqual(r["unlisted"], 1)

    def test_listed_but_missing_in_eli(self):
        r = run(BASE_AMENDMENTS[:2])
        self.assertEqual(r["category"], "notice_unverified")
        self.assertEqual(r["evidence"]["listed_not_in_eli"], ["DU/2024/5"])

    def test_errata_in_list_is_a_note(self):
        items = ITEMS.replace("(Dz. U. z 2024 r. poz. 5).", "(Dz. U. z 2024 r. poz. 5);\n3) obwieszczeniem z dnia 1 maja 2023 r. o sprostowaniu błędu (Dz. U. poz. 77).")  # fmt: skip
        r = run(pages=notice_pages(items))
        self.assertEqual(r["category"], "notice_matches_eli")
        self.assertIn("listed_indirect", r["notes"])

    def test_no_parsable_list(self):
        pages = [
            "OBWIESZCZENIE w sprawie jednolitego tekstu bez wykazu",
            "Załącznik do obwieszczenia",
        ]
        r = run(pages=pages)
        self.assertEqual(r["category"], "notice_unverified")
        self.assertIn("notice_not_found", r["reasons"])
        self.assertIn("list_not_parsed", r["reasons"])

    def test_empty_pdf(self):
        r = assess(
            act(BASE_AMENDMENTS),
            {**NOTICE_ROW, "status": "empty", "pages": 0},
            None,
            NODES,
            AS_OF,
        )
        self.assertEqual(r["category"], "notice_unverified")
        self.assertEqual(r["reasons"], ["pdf_empty"])
        self.assertFalse(r["list_parsed"])

    def test_empty_pdf_with_later_amendment(self):
        notice = {**NOTICE_ROW, "status": "empty", "pages": 0}
        r = assess(
            act([*BASE_AMENDMENTS, ("DU/2025/11", None)]), notice, None, NODES, AS_OF
        )
        self.assertEqual(r["category"], "later_amendments")
        self.assertIn("pdf_empty", r["reasons"])

    def test_undated_amendment_ordered_by_position(self):
        nodes = {k: v for k, v in NODES.items() if k != "DU/2025/11"}
        r = assess(act([*BASE_AMENDMENTS, ("DU/2025/11", None)]), NOTICE_ROW, parse_notice(notice_pages(ITEMS)), nodes, AS_OF)  # fmt: skip
        self.assertEqual(r["category"], "later_amendments")

    def test_legacy_notice(self):
        notice = {
            **NOTICE_ROW,
            "notice": "DU/1989/63",
            "published": "1989-03-06",
            "signed": "1989-02-11",
        }
        r = assess(
            act(BASE_AMENDMENTS),
            notice,
            parse_notice(["Dziennik Ustaw Nr 11"]),
            NODES,
            AS_OF,
        )
        self.assertEqual(
            r["category"], "later_amendments"
        )  # all three published after 1989
        self.assertIn("legacy_format", r["reasons"])

    def test_incomplete_notice_dates(self):
        r = run(notice={**NOTICE_ROW, "published": None, "signed": None})
        self.assertEqual(r["category"], "notice_unverified")
        self.assertIn("notice_dates_incomplete", r["reasons"])

    def test_repealed_act(self):
        detail = {"inForce": "IN_FORCE", "repealDate": "2027-01-01", "references": {"Akty uchylające": [{"id": "DU/2026/1", "date": "2027-01-01"}]}}  # fmt: skip
        r = run(detail=detail)
        self.assertEqual(r["repeal"], "scheduled")
        self.assertIn("repeal_scheduled", r["notes"])
        self.assertEqual(r["evidence"]["repeal"]["repealed_by"][0]["id"], "DU/2026/1")
        self.assertIn("2027-01-01", r["explanation"])
        self.assertEqual(
            repeal_status({"inForce": "NOT_IN_FORCE"}, AS_OF)["state"], "not_in_force"
        )
        self.assertEqual(repeal_status({"inForce": "IN_FORCE", "expirationDate": "2020-01-01"}, AS_OF)["state"], "date_passed")  # fmt: skip
        self.assertIsNone(repeal_status(None, AS_OF)["state"])

    def test_vocabulary_never_claims_currency(self):
        self.assertEqual(set(CATEGORIES), set(VOCABULARY))
        for text in VOCABULARY.values():
            self.assertNotRegex(text.lower(), r"(jest|są)\s+aktualn|aktualny tekst")


def release(root):
    """Tiny release with relations.sqlite, notices.sqlite and ELI detail records."""
    (root / "sync.json").write_text(json.dumps({"as_of": AS_OF}))
    with closing(sqlite3.connect(root / "relations.sqlite")) as db:
        db.executescript(
            "CREATE TABLE nodes(eli TEXT PRIMARY KEY,title TEXT,status TEXT,kind TEXT,published TEXT,signed TEXT);"
            "CREATE TABLE coverage(eli TEXT PRIMARY KEY,original_with_amendments INTEGER,latest_notice TEXT,"
            "notice_published TEXT,notice_signed TEXT,notice_selection TEXT);"
            "CREATE TABLE edges(src TEXT,rel TEXT,dst TEXT,art TEXT,event_date TEXT,ordinal INTEGER);"
        )
        for eli, n in NODES.items():
            db.execute("INSERT INTO nodes VALUES(?,?,NULL,NULL,?,?)", (eli, n.get("title"), n.get("published"), n.get("signed")))  # fmt: skip
        db.execute(
            "INSERT OR REPLACE INTO nodes(eli,title) VALUES('DU/2016/1','Bez obwieszczenia')"
        )
        db.execute(
            "INSERT INTO coverage VALUES(?,1,?,?,?,NULL)",
            (ACT, NOTICE, "2024-06-20", "2024-06-10"),
        )
        db.execute("INSERT INTO coverage VALUES('DU/2016/1',1,NULL,NULL,NULL,NULL)")
        db.execute("INSERT INTO coverage VALUES('DU/2017/2',0,NULL,NULL,NULL,NULL)")
        for i, (dst, day) in enumerate(BASE_AMENDMENTS):
            db.execute(
                "INSERT INTO edges VALUES(?,?,?,NULL,?,?)",
                (ACT, "Akty zmieniające", dst, day, i),
            )
        for i, dst in enumerate((NOTICE, PREVIOUS)):
            db.execute(
                "INSERT INTO edges VALUES(?,?,?,NULL,NULL,?)",
                (ACT, "Inf. o tekście jednolitym", dst, i),
            )
        db.execute(
            "INSERT INTO edges VALUES('DU/2016/1','Akty zmieniające','DU/2025/11',NULL,'2025-02-01',0)"
        )
        db.commit()
    with closing(sqlite3.connect(root / "notices.sqlite")) as db:
        db.executescript(
            "CREATE TABLE notices(eli TEXT PRIMARY KEY,notice TEXT,status TEXT,pages INTEGER);"
            "CREATE TABLE pages(eli TEXT,page INTEGER,body TEXT);"
        )
        db.execute("INSERT INTO notices VALUES(?,?,'text',2)", (ACT, NOTICE))
        for i, body in enumerate(notice_pages(ITEMS), 1):
            db.execute("INSERT INTO pages VALUES(?,?,?)", (ACT, i, body))
        db.commit()
    detail = root / "cache/eli/act" / (ACT + ".json")
    detail.parent.mkdir(parents=True)
    detail.write_text(json.dumps({"ELI": ACT, "inForce": "IN_FORCE"}))


class TestBuild(unittest.TestCase):
    def test_build_read_summary(self):
        with TemporaryDirectory() as work:
            root = Path(work)
            self.assertFalse(summary(root)["available"])
            release(root)
            self.assertEqual(build(root), {"notice_matches_eli": 1, "no_notice": 1})
            r = version(root / "versions.sqlite", ACT)
            self.assertEqual(r["category"], "notice_matches_eli")
            self.assertEqual(r["label"], VOCABULARY["notice_matches_eli"])
            self.assertTrue(r["local_notice"])
            self.assertEqual(
                version(root / "versions.sqlite", "DU/2016/1")["category"], "no_notice"
            )
            self.assertIsNone(version(root / "versions.sqlite", "DU/2017/2"))
            s = summary(root)
            self.assertEqual(s["total"], 2)
            self.assertEqual(s["categories"]["later_amendments"], 0)
            self.assertEqual(s["parse"]["list_parsed"], 1)
            self.assertEqual(sorted(p.name for p in root.iterdir() if p.suffix == ".sqlite"), ["notices.sqlite", "relations.sqlite", "versions.sqlite"])  # fmt: skip


if __name__ == "__main__":
    unittest.main()


class TestRealExcerpts(unittest.TestCase):
    """Regression cases from the B02 hand-check (short excerpts of official notices)."""

    def test_parse_cases(self):
        cases = json.loads(
            (Path(__file__).parent / "test_versions_cases.json").read_text()
        )
        self.assertGreaterEqual(len(cases["handcheck"]), 20)
        self.assertTrue({c["category"] for c in cases["handcheck"]} <= set(CATEGORIES))
        expected = {
            "DU/2020/1549": [["DU/2025/455"], ["DU/2025/1686"]],
            "DU/2025/1001": [["DU/2025/1142"]],
            "DU/2005/1373": [["DU/2008/1633"], ["DU/2011/204"], ["DU/2015/2233"]],
            "DU/2001/1732": [["DU/2004/2563"], ["DU/2005/376"], ["DU/2006/372"]],
        }
        for case in cases["parse"]:
            with self.subTest(case["eli"]):
                p = parse_notice([case["excerpt"], "Załącznik do obwieszczenia"])
                self.assertTrue(p["found"])
                self.assertEqual(p["base"], case["base"])
                self.assertEqual([i["ids"] for i in p["items"]], case["items"])
                if case["eli"] in expected:
                    self.assertEqual(case["items"], expected[case["eli"]])
