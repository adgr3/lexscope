"""C05: derived judgment index (filters, phrases, BM25, duplicates) on synthetic shards.

Opt-in real-data checks: LEXSCOPE_JUDGMENTS (catalogue directory), LEXSCOPE_JUDGMENTS_INDEX
(side index built by python -m tools.judgments_index build), LEXSCOPE_SOURCES and
LEXSCOPE_SIGNATURE (a case number present in those judgments).
"""

import hashlib
import importlib.util
import json
import os
import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path

HAS_ARROW = importlib.util.find_spec("pyarrow") is not None
AS_OF = date(2026, 12, 15)
BODY = "Sąd Apelacyjny w Zmyślonowie po rozpoznaniu sprawy karnej " + " ".join(
    f"zdanie{i}" for i in range(200)
)
BODY += " Podstawa: art. 52 § 1 pkt 1 k.p. oraz art. 7 w zw. z art. 77 § 1 k.p.a."
OTHER = "Postanowienie o kosztach " + " ".join(f"inne{i}" for i in range(200))
PHRASE = "Organ dopuścił się rażące naruszenie prawa materialnego w decyzji."
LOOSE = "Naruszenie przepisów nie było rażące, a prawa strony zachowano."
MANY = "Zachowek " * 30 + "oraz inne roszczenia o zachowek z art. 991 k.c."
ONE = "Sprawa o zachowek. " + " ".join(f"slowo{i}" for i in range(300))


def write_sources(root):
    """Four source families, two common-court files (two shards), SAOS HTML and a KIO
    record without a catalogue date. Returns the catalogue path."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    from tools.audit_judgments import run

    court = root / "juddges/pl-court-enriched/data"
    court.mkdir(parents=True)
    pq.write_table(
        pa.table(
            {
                "_id": ["C1", "C2", "C3", "C4", "C5", "C6"],
                "signature": [
                    "II AKa 777/23",
                    "II AKa 777/23",
                    "II  AKA 777 / 23",
                    "II AKa 777/23",
                    "II AKa 555/12",
                    "I C 5/20",
                ],
                "date": ["2023-05-10"] * 4 + ["2012-06-15", "3013-12-04"],
                "court_name": [
                    "Sąd Apelacyjnyw Zmyślonowie",
                    "Sąd Apelacyjny w Bajkowie",
                    "Sąd Apelacyjny w Zmyślonowie",
                    "Sąd Apelacyjny w Zmyślonowie",
                    "Sąd Apelacyjnyw Kraińcu",
                    "Sąd Rejonowy w Przykładowie",
                ],
                "type": ["SENTENCE, REASON"] * 4 + ["SENTENCE", "DECISION, REASON"],
                "text": [BODY, BODY, BODY, OTHER, OTHER + " Kraniec", ONE],
            }
        ),
        court / "a.parquet",
    )
    pq.write_table(
        pa.table(
            {
                "_id": ["C7", "C8", "C9"],
                "signature": ["II AKa 555/12", "I C 9/21", "I C 10/21"],
                "date": ["2012-06-15", "2021-03-01", "2022-04-02"],
                "court_name": [
                    "Sąd Apelacyjny w Bajkowie",
                    "Sąd Okręgowy w Testowie",
                    "Sąd Okręgowy w Testowie",
                ],
                "type": ["SENTENCE, REASON", "SENTENCE", "REGULATION"],
                "text": [OTHER + " Bajków", MANY, LOOSE],
            }
        ),
        court / "b.parquet",
    )
    nsa = root / "juddges/pl-nsa-enriched/data"
    nsa.mkdir(parents=True)
    pq.write_table(
        pa.table(
            {
                "judgment_id": ["N1", "N2", "N3"],
                "docket_number": ["II FSK 1/20", "I SA/Wa 2/21", "II OSK 3/22"],
                "judgment_date": pa.array(
                    [date(2020, 5, 1), date(2021, 6, 2), date(2022, 7, 3)]
                ),
                "court_name": [
                    "Naczelny Sąd Administracyjny",
                    "Wojewódzki Sąd Administracyjny w Zmyślonowie",
                    "Naczelny Sąd Administracyjny",
                ],
                "judgment_type": [
                    "Wyrok NSA",
                    "Postanowienie WSA w Zmyślonowie",
                    "Uchwała NSA",
                ],
                "full_text": [PHRASE, LOOSE, "Uchwała w sprawie zachowek podatek"],
            }
        ),
        nsa / "n.parquet",
    )
    kio = root / "juddges/uzp-kio/data"
    kio.mkdir(parents=True)
    pq.write_table(
        pa.table(
            {
                "id": ["K1", "K2"],
                "created": ["2023-02-01", None],
                "text": [
                    (
                        "WYROK z dnia 1 lutego 2023 r. Sygn. akt: KIO 100/23 Krajowa Izba "
                        "Odwoławcza oddala odwołanie, art. 226 ust. 1 pkt 5 p.z.p."
                    ),
                    "POSTANOWIENIE z dnia 3 marca 2023 r. KIO 200/23 umarza postępowanie",
                ],
                "author": ["Krajowa Izba Odwoławcza", "Krajowa Izba Odwoławcza"],
            }
        ),
        kio / "k.parquet",
    )
    saos = root / "cache/saos/j"
    saos.mkdir(parents=True)
    records = [
        (
            1,
            "II AKa 777/23",
            "2023-05-10",
            "Sąd Apelacyjny w Zmyślonowie",
            "<p>" + BODY + "</p>",
            "C1",
        ),
        (
            2,
            "III K 7/22",
            "2022-01-02",
            "Sąd Okręgowy w Bajkowie",
            '<p><span class="x">Powództwo o zapłatę</span> oddalono.</p><div>koniec</div>',
            "S2",
        ),
    ]
    for uid, sig, day, court_name, html, orig in records:
        (saos / f"{uid}.json").write_text(
            json.dumps(
                {
                    "id": uid,
                    "judgmentType": "SENTENCE",
                    "judgmentDate": day,
                    "courtCases": [{"caseNumber": sig}],
                    "division": {"court": {"name": court_name}},
                    "textContent": html,
                    "source": {"code": "COMMON_COURT", "judgmentId": orig},
                }
            )
        )
    run(root, root / "out")
    return root / "out"


def write_segment(root, catalog_id_of_saos2):
    """A C04 segment with one new record and one already present in the catalogue."""
    from tools.judgments_update import Segment

    out = root / "segment"
    seg = Segment(out)
    base = {
        "source": "saos",
        "kind": "SENTENCE",
        "sentence_flag": 1,
        "original_source": "COMMON_COURT",
        "format": "html",
        "raw_bytes": 10,
    }
    seg.upsert(
        dict(
            base,
            source_id="900",
            signature="I C 900/24",
            decision_date="2024-05-05",
            court="Sąd Rejonowy w Kraińcu",
            original_id="X900",
            checksum="a",
            text="Nowe orzeczenie o zachowek z segmentu.",
        ),
        "raw/1.json",
        0,
        "2026-12-01T00:00:00Z",
    )
    seg.upsert(
        dict(
            base,
            source_id="2",
            signature="III K 7/22",
            decision_date="2022-01-02",
            court="Sąd Okręgowy w Bajkowie",
            original_id="S2",
            checksum="b",
            text="Powództwo o zapłatę oddalono.",
        ),
        "raw/1.json",
        1,
        "2026-12-01T00:00:00Z",
        ("present_same_id", catalog_id_of_saos2),
    )
    seg.db.commit()
    seg.close()
    return out


def files(root):
    return {
        str(p): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(Path(root).rglob("*"))
        if p.is_file()
    }


FIX = {}


def setUpModule():
    if not HAS_ARROW:
        return
    import contextlib
    import io

    from tools.judgments_dedup import run as dedup
    from tools.judgments_index import build
    from tools.search_judgments import build as legacy

    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name)
    with contextlib.redirect_stdout(io.StringIO()):
        judgments = write_sources(root)
        legacy(root, judgments / "judgments.sqlite", judgments / "fts", 1)
        with sqlite3.connect(judgments / "judgments.sqlite") as db:
            ids = dict(db.execute("SELECT source_id,rowid FROM documents"))
        dedup(root, judgments / "judgments.sqlite", root / "dedup", workers=1)
        segment = write_segment(root, ids["2"])
        before = files(judgments)
        manifest = build(
            judgments, root, root / "index", root / "dedup", [segment], 1, AS_OF
        )
        after = files(judgments)
    FIX.update(
        tmp=tmp,
        root=root,
        judgments=judgments,
        ids=ids,
        segment=segment,
        manifest=manifest,
        unchanged=before == after,
    )


def tearDownModule():
    if FIX:
        FIX["tmp"].cleanup()


@unittest.skipUnless(HAS_ARROW, "install the audit extra")
class BuildTests(unittest.TestCase):
    def test_manifest_and_catalogue_untouched(self):
        m = FIX["manifest"]
        self.assertTrue(FIX["unchanged"])
        self.assertTrue(m["complete"])
        self.assertEqual(m["shards_built"], m["shards_expected"])
        self.assertEqual(m["records"], 16 + 2)  # catalogue + segment
        self.assertEqual(m["by_origin"]["segment:segment"], 2)

    def test_resume_and_changed_inputs_refused(self):
        from tools.judgments_index import build

        out = FIX["root"] / "index"
        shard = min((out / "fts").glob("*.sqlite"))
        stamp = shard.stat().st_mtime_ns
        again = build(
            FIX["judgments"],
            FIX["root"],
            out,
            FIX["root"] / "dedup",
            [FIX["segment"]],
            1,
            AS_OF,
        )
        self.assertEqual(again["built_now"], 0)
        self.assertEqual(shard.stat().st_mtime_ns, stamp)
        with self.assertRaises(ValueError):
            build(FIX["judgments"], FIX["root"], out, None, [], 1, AS_OF)

    def test_normalised_metadata(self):
        from tools.judgments_index import Index

        idx = Index(FIX["root"] / "index")
        self.addCleanup(idx.close)
        ids = FIX["ids"]
        row = idx.get(ids["K2"])
        self.assertEqual(
            (row["court_type"], row["kind_norm"]), ("KIO", "postanowienie")
        )
        self.assertEqual((row["date"], row["date_from_header"]), ("2023-03-03", 1))
        self.assertEqual(row["signature"], "KIO 200/23")
        self.assertEqual(idx.get(ids["C6"])["date_status"], "future")
        self.assertEqual(idx.get(ids["C9"])["kind_norm"], "zarządzenie")
        self.assertEqual(idx.get(ids["N3"])["kind_norm"], "uchwała")
        self.assertEqual(idx.get(ids["N2"])["court_key"], "wsa:zmyslonowie")
        self.assertEqual(idx.get(ids["C5"])["court_key"], "sa:kraincu")


class NormaliseTests(unittest.TestCase):
    def test_kind_norm(self):
        from tools.judgments_index import kind_norm

        self.assertEqual(
            kind_norm("pl-court-enriched", "REGULATION, SENTENCE, REASON"), "wyrok"
        )
        self.assertEqual(kind_norm("pl-court-enriched", "REASON"), "uzasadnienie")
        self.assertEqual(
            kind_norm("pl-court-enriched", "DECISION, REASON"), "postanowienie"
        )
        self.assertEqual(kind_norm("saos", "RESOLUTION"), "uchwała")
        self.assertEqual(kind_norm("saos", "REASONS"), "uzasadnienie")
        self.assertEqual(
            kind_norm("pl-nsa-enriched", "Postanowienie WSA w Gliwicach"),
            "postanowienie",
        )
        self.assertEqual(
            kind_norm("pl-nsa-enriched", "Orzeczenie Trybunału Konstytucyjnego"),
            "orzeczenie",
        )
        self.assertEqual(kind_norm("pl-nsa-enriched", "NSA oz. w Lublinie"), "unknown")
        self.assertEqual(kind_norm("uzp-kio", "UNKNOWN"), "unknown")
        self.assertEqual(kind_norm("uzp-kio", None), "unknown")

    def test_court_filters_accept_types_groups_keys_and_names(self):
        from tools.judgments_index import parse_filters

        f = parse_filters(court="nsa, powszechne")
        self.assertEqual(f["court_type"], ["NSA", "SA", "SO", "SR"])
        f = parse_filters(court="Sąd Apelacyjny w Kraińcu")
        self.assertEqual(f["court_key"], ["sa:kraincu"])
        self.assertEqual(
            parse_filters(court="sa:bajkowie")["court_key"], ["sa:bajkowie"]
        )
        self.assertEqual(parse_filters(court="unknown")["court_type"], ["unknown"])
        self.assertEqual(parse_filters(court="Sąd Najwyższy")["court_type"], ["SN"])
        self.assertEqual(
            parse_filters(kind="SENTENCE,uchwala")["kind"], ["uchwała", "wyrok"]
        )
        with self.assertRaises(ValueError):
            parse_filters(court="Sąd Ostateczny")
        with self.assertRaises(ValueError):
            parse_filters(kind="wyrokk")
        with self.assertRaises(ValueError):
            parse_filters(source="cbosa")

    def test_date_bounds(self):
        from tools.judgments_index import parse_filters

        f = parse_filters(date_from="2023", date_to="2024-02")
        self.assertEqual((f["date_from"], f["date_to"]), ("2023-01-01", "2024-02-29"))
        for bad in ("2023-13", "23", "2023-02-30", "x"):
            with self.assertRaises(ValueError):
                parse_filters(date_from=bad)
        with self.assertRaises(ValueError):
            parse_filters(date_from="2024", date_to="2023")


class QueryTests(unittest.TestCase):
    def test_parse_and_render(self):
        from tools.judgments_index import parse_query, to_match

        p = parse_query('"rażące naruszenie prawa" decyzja')
        self.assertEqual(to_match(p), '"rażące naruszenie prawa" AND "decyzja"')
        self.assertEqual(
            to_match(p, phrases=False),
            '("rażące" AND "naruszenie" AND "prawa") AND "decyzja"',
        )
        p = parse_query('zachowek OR spadek -darowizna NOT "umowa dożywocia" podat*')
        self.assertEqual(
            to_match(p),
            '((("zachowek" OR "spadek") AND "podat"*) NOT "darowizna") NOT "umowa dożywocia"',
        )
        self.assertEqual(to_match(parse_query("Łódź")), '"lódź"')
        self.assertEqual(
            to_match(parse_query("art. 991 k.c.")), '"art" AND "991" AND "k c"'
        )
        self.assertEqual(to_match(parse_query("ab*")), '"ab"')  # short prefix is a word

    def test_hostile_input_never_reaches_fts_raw(self):
        from tools.judgments_index import parse_query, to_match

        for text in ['"', '"""', "a\"b'c", "NEAR(a b)", "a:b", "col:term", "x OR", "OR x",
                     "^a", "a + b", "(a", "a)", "*", "-", "a AND AND b", "'; DROP TABLE x; --",
                     "{a b}: c", '"unterminated phrase']:  # fmt: skip
            try:
                expr = to_match(parse_query(text))
            except ValueError:
                continue
            con = sqlite3.connect(":memory:")
            con.execute("CREATE VIRTUAL TABLE t USING fts5(x)")
            con.execute("SELECT * FROM t WHERE t MATCH ?", (expr,)).fetchall()
            con.close()
        for text in ["", "   ", "-x", "NOT x", '""', "x" * 501, " ".join(["a"] * 17)]:
            with self.assertRaises(ValueError):
                parse_query(text)

    def test_signature_detection(self):
        from tools.judgments_index import looks_like_signature

        for s in (
            "II AKa 555/12",
            "I SA/Wa 2/21",
            "KIO 100/23",
            "KIO/UZP 777/08",
            "II FSK 1/2020",
        ):
            self.assertTrue(looks_like_signature(s), s)
        for s in ("zachowek", "art. 52 k.p.", "1/2"):
            self.assertFalse(looks_like_signature(s), s)


@unittest.skipUnless(HAS_ARROW, "install the audit extra")
class SearchTests(unittest.TestCase):
    def setUp(self):
        from tools.judgments_index import Index

        self.idx = Index(FIX["root"] / "index")
        self.addCleanup(self.idx.close)
        self.ids = FIX["ids"]

    def search(self, *args, **kw):
        return self.idx.search(*args, **kw)

    def ids_of(self, result):
        return [r["id"] for r in result["results"]]

    def test_each_filter_alone_without_text(self):
        ids = self.ids
        kio = self.search(court="KIO")
        self.assertEqual(set(self.ids_of(kio)), {ids["K1"], ids["K2"]})
        self.assertEqual(kio["match"], "filters")
        self.assertEqual(set(self.ids_of(self.search(court="WSA"))), {ids["N2"]})
        self.assertEqual(set(self.ids_of(self.search(kind="uchwała"))), {ids["N3"]})
        self.assertEqual(
            set(self.ids_of(self.search(source="uzp-kio"))), {ids["K1"], ids["K2"]}
        )
        kraniec = self.search(court="Sąd Apelacyjny w Kraińcu")
        self.assertEqual(self.ids_of(kraniec), [ids["C5"]])
        dated = self.search(date_from="2021", date_to="2021")
        self.assertEqual(set(self.ids_of(dated)), {ids["C8"], ids["N2"]})

    def test_combined_filters_and_text(self):
        ids = self.ids
        r = self.search("zachowek", court="NSA", kind="uchwała")
        self.assertEqual(self.ids_of(r), [ids["N3"]])
        r = self.search(
            "zachowek", court="powszechne", date_from="2021-01-01", collapse=False
        )
        self.assertEqual(set(self.ids_of(r)), {ids["C8"], 1000000001})
        r = self.search(court="KIO", date_from="2023", date_to="2023", kind="wyrok")
        self.assertEqual(self.ids_of(r), [ids["K1"]])

    def test_date_filter_excludes_defective_dates_and_counts_them(self):
        ids = self.ids
        r = self.search("zachowek", date_from="1900")
        self.assertNotIn(ids["C6"], self.ids_of(r))  # date 3013 is defective
        self.assertEqual(r["excluded_defective_dates"], 1)
        r = self.search(court="SR", date_from="1900")
        self.assertEqual(r["excluded_defective_dates"], 1)
        self.assertEqual(r["total"], 1)  # only the segment record (SR w Kraińcu)
        undated = self.search(court="SR")
        self.assertIn(
            ids["C6"], self.ids_of(undated)
        )  # without a date filter it is listed
        self.assertNotIn("excluded_defective_dates", undated)

    def test_phrase_versus_loose(self):
        ids = self.ids
        loose = self.search("rażące naruszenie prawa", collapse=False)
        self.assertEqual(set(self.ids_of(loose)), {ids["N1"], ids["N2"], ids["C9"]})
        exact = self.search('"rażące naruszenie prawa"')
        self.assertEqual(self.ids_of(exact), [ids["N1"]])
        self.assertEqual(
            self.search('"razace naruszenie prawa"')["total"], 1
        )  # diacritics
        none = self.search('"prawa naruszenie rażące"')
        self.assertEqual(none["results"], [])
        excl = self.search("naruszenie -materialnego", collapse=False)
        self.assertEqual(set(self.ids_of(excl)), {ids["N2"], ids["C9"]})
        either = self.search("podatek OR kosztach", collapse=False)
        self.assertIn(ids["N3"], self.ids_of(either))
        self.assertIn(ids["C4"], self.ids_of(either))
        prefix = self.search("materialn*")
        self.assertEqual(self.ids_of(prefix), [ids["N1"]])

    def test_hostile_queries_raise_value_error_only(self):
        for text in [
            '"',
            "NEAR(a b)",
            "col:x",
            "'; DROP TABLE docs; --",
            "a" * 501,
            "-x",
        ]:
            try:
                self.search(text)
            except ValueError:
                pass
        with self.assertRaises(ValueError):
            self.search("x", sort="random")
        with self.assertRaises(ValueError):
            self.search("x", limit=0)
        with self.assertRaises(ValueError):
            self.search("")

    def test_bm25_beats_rowid_order(self):
        ids = self.ids
        self.assertLess(ids["C6"], ids["C8"])  # rowid order would put C6 first
        r = self.search("zachowek", court="powszechne", collapse=False)
        self.assertEqual(self.ids_of(r)[0], ids["C8"])  # thirty mentions beat one
        self.assertEqual(r["ranking"], "bm25-global-idf")
        scores = [x["score"] for x in r["results"]]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_sort_options(self):
        r = self.search("zachowek", sort="date_desc", collapse=False)
        dates = [x["decision_date"] for x in r["results"] if x["date_status"] == "ok"]
        self.assertEqual(dates, sorted(dates, reverse=True))
        self.assertEqual(r["results"][-1]["date_status"], "future")  # defective last
        r = self.search("zachowek", sort="date_asc", collapse=False)
        dates = [x["decision_date"] for x in r["results"] if x["date_status"] == "ok"]
        self.assertEqual(dates, sorted(dates))
        r = self.search(court="NSA", sort="date_asc")
        self.assertEqual(self.ids_of(r), [self.ids["N1"], self.ids["N3"]])

    def test_deterministic_pagination_across_shards(self):
        for sort in ("relevance", "date_desc", "date_asc"):
            for query in ("zachowek", "sad OR zachowek OR kosztach", ""):
                kw = {"court": "powszechne,NSA,WSA,KIO"} if not query else {}
                full = self.ids_of(self.search(query, sort=sort, limit=100, **kw))
                pages = []
                for off in range(0, len(full) + 2, 2):
                    pages += self.ids_of(
                        self.search(query, sort=sort, limit=2, offset=off, **kw)
                    )
                self.assertEqual(pages, full, (sort, query))
                self.assertEqual(len(set(full)), len(full))
                self.assertEqual(
                    self.ids_of(self.search(query, sort=sort, limit=100, **kw)), full
                )

    def test_signature_lookup_first_and_same_signature_in_two_courts(self):
        ids = self.ids
        r = self.search("II AKa 555/12")
        self.assertEqual(r["match"], "signature")
        hits = [x for x in r["results"] if x["match"] == "signature"]
        self.assertEqual({x["id"] for x in hits}, {ids["C5"], ids["C7"]})
        self.assertEqual(
            {x["court"] for x in hits},
            {"Sąd Apelacyjnyw Kraińcu", "Sąd Apelacyjny w Bajkowie"},
        )
        self.assertEqual({x["court_key"] for x in hits}, {"sa:kraincu", "sa:bajkowie"})
        # a record found by signature and by its words is counted once
        flat = self.search("II AKa 555/12", collapse=False, limit=100)
        self.assertEqual(flat["total"], len(flat["results"]))
        # normalised: spacing and case do not matter, court filter narrows
        r = self.search("ii  aka 555 / 2012", court="sa:bajkowie")
        self.assertEqual(
            [x["id"] for x in r["results"] if x["match"] == "signature"], [ids["C7"]]
        )

    def test_duplicates_collapsed_by_default_uncertain_untouched(self):
        ids = self.ids
        r = self.search("II AKa 777/23")
        sig = [x for x in r["results"] if x["match"] == "signature"]
        shown = {x["id"] for x in sig}
        # C1, C3 and SAOS 1 are one cluster; C2 (uncertain) and C4 (distinct) stay
        self.assertEqual(len(sig), 3)
        self.assertIn(ids["C2"], shown)
        self.assertIn(ids["C4"], shown)
        rep = next(x for x in sig if x.get("also_in"))
        members = {rep["id"]} | {m["id"] for m in rep["also_in"]}
        self.assertEqual(members, {ids["C1"], ids["C3"], ids["1"]})
        self.assertEqual(
            {m["source"] for m in rep["also_in"]} | {rep["source"]},
            {"pl-court-enriched", "saos"},
        )
        flat = self.search("II AKa 777/23", collapse=False)
        self.assertEqual(
            len([x for x in flat["results"] if x["match"] == "signature"]), 5
        )
        # members stay reachable by id
        for rid in members:
            self.assertIsNotNone(self.idx.get(rid))

    def test_segment_included_and_present_record_collapsed(self):
        r = self.search("zachowek", source="saos", collapse=False)
        self.assertIn(1000000001, self.ids_of(r))
        hits = self.search('"powództwo o zapłatę"')
        self.assertEqual(len(hits["results"]), 1)
        self.assertEqual(
            {hits["results"][0]["id"]}
            | {m["id"] for m in hits["results"][0]["also_in"]},
            {self.ids["2"], 1000000002},
        )

    def test_saos_html_tag_words_do_not_match(self):
        self.assertEqual(self.search("span")["results"], [])
        self.assertEqual(self.search("class")["results"], [])
        self.assertEqual(self.search("div")["results"], [])
        self.assertEqual(len(self.search("powództwo zapłatę")["results"]), 1)

    def test_common_words_fall_back_to_date(self):
        r = self.search("sad")  # court names in the head column of 16 of 18 records
        self.assertEqual(r["effective_sort"], "date_desc")
        self.assertTrue(r["notes"])


@unittest.skipUnless(HAS_ARROW, "install the audit extra")
class SharedFunctionTests(unittest.TestCase):
    """tools.search_judgments.find: same answers with the index, old behaviour without."""

    def test_with_and_without_index(self):
        from tools.search_judgments import find

        j = FIX["judgments"]
        legacy = find(j, "span")
        self.assertEqual(legacy["ranking"], "rowid")
        self.assertTrue(legacy["results"])  # old index matches HTML tag words
        self.assertIn("index", " ".join(legacy["notes"]))
        with self.assertRaises(ValueError):
            find(j, "zachowek", court="NSA")
        phrase = find(j, '"rażące naruszenie prawa"')
        self.assertEqual(phrase["ranking"], "rowid")  # phrase degraded to all words
        self.assertEqual(len(phrase["results"]), 3)
        sig = find(j, "II AKa 555/12")
        self.assertEqual(sig["match"], "signature")
        new = find(j, "span", index=FIX["root"] / "index")
        self.assertEqual(new["results"], [])
        r = find(j, "", index=FIX["root"] / "index", court="KIO")
        self.assertEqual(len(r["results"]), 2)

    def test_read_segment_record(self):
        from tools.search_judgments import read

        page = read(
            FIX["root"],
            FIX["judgments"] / "judgments.sqlite",
            1000000001,
            index=FIX["root"] / "index",
        )
        self.assertEqual(page["signature"], "I C 900/24")
        self.assertIn("segmentu", page["body"])
        with self.assertRaises(ValueError):
            read(FIX["root"], FIX["judgments"] / "judgments.sqlite", 1000000001)


REAL_J = os.environ.get("LEXSCOPE_JUDGMENTS")
REAL_I = os.environ.get("LEXSCOPE_JUDGMENTS_INDEX")
REAL_S = os.environ.get("LEXSCOPE_SOURCES")
REAL_CASE = os.environ.get("LEXSCOPE_SIGNATURE")
# A signature that the local catalogue holds in two courts on one day (YYYY-MM-DD).
# Taken from the environment: no real case number is written into the repository.
REAL_TWO_COURTS = os.environ.get("LEXSCOPE_TWO_COURT_SIGNATURE")
REAL_TWO_COURTS_DATE = os.environ.get("LEXSCOPE_TWO_COURT_DATE")


@unittest.skipUnless(
    REAL_J and REAL_I, "set LEXSCOPE_JUDGMENTS and LEXSCOPE_JUDGMENTS_INDEX"
)
class RealIndexTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tools.judgments_index import Index

        cls.idx = Index(REAL_I)

    @classmethod
    def tearDownClass(cls):
        cls.idx.close()

    @unittest.skipUnless(
        REAL_TWO_COURTS and REAL_TWO_COURTS_DATE,
        "set LEXSCOPE_TWO_COURT_SIGNATURE and LEXSCOPE_TWO_COURT_DATE",
    )
    def test_same_signature_two_courts(self):
        r = self.idx.search(
            REAL_TWO_COURTS,
            date_from=REAL_TWO_COURTS_DATE,
            date_to=REAL_TWO_COURTS_DATE,
        )
        hits = [x for x in r["results"] if x["match"] == "signature"]
        self.assertGreaterEqual(len({x["court_key"] for x in hits}), 2)

    def test_saos_html_tag_words_gone(self):
        self.assertEqual(self.idx.search("span", source="saos")["total"], 0)

    def test_kio_2023_without_words(self):
        r = self.idx.search(court="KIO", date_from="2023", date_to="2023", limit=5)
        self.assertGreater(r["total"], 1000)
        self.assertTrue(all(x["court_type"] == "KIO" for x in r["results"]))

    @unittest.skipUnless(REAL_S and REAL_CASE, "set LEXSCOPE_SOURCES and _SIGNATURE")
    def test_case_still_readable(self):
        from tools.search_judgments import read

        r = self.idx.search(REAL_CASE)
        hit = next(x for x in r["results"] if x["match"] == "signature")
        page = read(
            Path(REAL_S), Path(REAL_J) / "judgments.sqlite", hit["id"], index=REAL_I
        )
        self.assertEqual(page["signature"].replace(" ", ""), REAL_CASE.replace(" ", ""))
        self.assertGreater(page["total"], 1000)


if __name__ == "__main__":
    unittest.main()
