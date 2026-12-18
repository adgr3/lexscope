"""Findings import (D01) on a tiny synthetic results directory and release.

The fixture files imitate the layout of the series reports (quote_check, D1, D3-D6, D8, D9,
M1, REPORT) with invented content. The real results directory is checked only when
LEXSCOPE_FINDINGS_SOURCE points at it (and LEXSCOPE_RELEASE at a release).
"""

import contextlib
import io
import json
import os
import sqlite3
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

from tools import findings

HOSTILE = "<img src=x onerror=alert(1)>"

QUOTE_CHECK = """# Kontrola cytatów

Stan 2026-12-13. Skrypt bez modelu.

## D3 #1 (praca): Ustawa z dnia 26 czerwca 1974 r. Kodeks pracy
- ELI DU/1974/141, obowiązujący, plik U, 2025-01-01
- cytat exact: „Pracodawca może rozwiązać umowę o pracę bez wypowiedzenia”
<details><summary>Art. 52</summary>
</details>

## D6 #1 (sędzia): Ustawa z dnia 25 czerwca 2010 r. o sporcie
- ELI DU/2010/857, obowiązujący, plik O, 2024-01-10
- cytat letters: „Sędzia sportowy korzysta z ochrony prawnej”
- „sędzia techniczny”: nie występuje (zgodnie z opisem)
- linia, której importer nie rozumie
"""

D1 = """# D1 triage

Stan 10.12.2026.

## A. Potwierdzone

### A1. DU/2023/920: rozporządzenie bez żywej podstawy od 1.01.2024

Podstawa uchylona 1.01.2024, przepisów przejściowych brak.

### A5. Rozporządzenia, którym upoważnienie wygasło

| Rozporządzenie | Od |
|---|---|
| DU/2020/7 (rozporządzenie o wzorach) | 2.02.2021 |
| rozporządzenie bez numeru | 3.03.2021 |
| DU/2020/8 | 4.04.2021 | nadmiarowa kolumna |

## B. Odrzucone zarzuty

- DU/2019/1: przepis przejściowy utrzymał rozporządzenie
"""

D3_ITEMS = {
    1: """### 1. Kodeks pracy (DU/1974/141), art. 52: odesłanie do uchylonego art. 99 od 1.01.2020

- **Przepis:** „Pracodawca może rozwiązać umowę o pracę  bez wypowiedzenia z winy pracownika”
- **Ocena:** odesłanie wisi od 1.01.2020.
""",
    2: """### 2. (duplikat #1) Kodeks pracy, art. 52: to samo odesłanie w drugim zestawieniu

- **Ocena:** ta sama pozycja.
""",
    3: """### 3. (słabszy) Ustawa o sporcie, art. 39: odesłanie do przepisu, którego nigdy nie było

- **Przepis:** „Tego zdania nie ma w żadnym tekście ustawy o sporcie”
""",
    4: f"""### 4. Ustawa o sporcie, art. 38a: {HOSTILE} w tytule

- **Ocena:** tekst ze źródła jest danymi.
""",
}


def d3(order=(1, 2, 3, 4), changed=False):
    items = dict(D3_ITEMS)
    if changed:
        del items[3]
    body = "\n".join(items[n] for n in order if n in items)
    return f"""# D3: odesłania do uchylonych przepisów

Stan 12.12.2026.

## Potwierdzone

{body}
## Odrzucone po weryfikacji

### 9. Ustawa o sporcie, art. 1: przepis przejściowy

- Odesłanie działa.
"""


D3_JSON = {
    "snapshot": "20261212",
    "refs": [
        {
            "id": "F01",
            "citing": "DU/1974/141 art:52/par:1",
            "target": "art. 99",
            "citing_since": "20150101",
            "target_gone": "20200101",
        },
        {"id": "bad", "citing": "nie wiadomo"},
    ],
}

D4 = """# D4: daty wejścia w życie

Stan 11.12.2026.

## D4-A. Data w ELI różni się od tekstu

| akt | ELI entryIntoForce | wg tekstu aktu | przepis o wejściu w życie | ogłoszenie (ELI) |
|---|---|---|---|---|
| Rozporządzenie w sprawie wniosku (DU/2023/920) | 2023-05-01 | 2023-05-15 | „Wchodzi w życie” | 2023-04-30 |

## D4-B. Status i relacje

- **DU/1974/141**: status „obowiązujący” mimo relacji „uznany za uchylony”.
- **Nierozstrzygnięte:** DU/2010/857 – relacja sprzeczna ze statusem.
- **66 rozporządzeń** ma status bez daty; przykład DU/2023/920.
- **Pominięte:** DU/2019/2 – brak danych.

## Obserwacje

- Nic do zgłoszenia.
"""

D5 = """# D5: upoważnienia bez rozporządzenia

Stan 12.12.2026.

## Potwierdzone

### 1. Ustawa o sporcie (DU/2010/857), art. 39: brak rozporządzenia od 1.01.2025

- **Przepis:** „Koniec”
- **Ocena:** luka od 1.01.2025.

## Błędy metadanych ISAP wykryte przy D5

| Rozporządzenie | ELI: podstawa | Preambuła |
|---|---|---|
| DU/2023/920 | art. 2 | art. 1 |
"""

D5_CHANGED = D5.replace(
    "brak rozporządzenia od 1.01.2025", "brak rozporządzenia od 1.02.2025"
)

D5_JSON = {
    "snapshot": "20261212",
    "delegations": [
        {
            "id": "D01",
            "finding": 1,
            "unit": "DU/2010/857 art:39",
            "since": "20200101",
            "impls": [{"id": "DU/2015/1", "lost_on": "20250101"}],
        },
        {"id": "D02", "unit": "bez numeru"},
    ],
}

D6 = """# D6: wady wskazane przez model

## Ustawa o sporcie (DU/2010/857), 2026-12-11

| werdykt | liczba |
|---|---|
| tak | 1 |

### D6 #1. (drobne) Ustawa o sporcie, art. 38a: dwa artykuły o tym samym numerze, sędzia sportowy bez jasnej podstawy

Model wskazał podwójny numer. „Sędzia sportowy korzysta z ochrony prawnej”.

### Wskazania odrzucone

- art. 2
"""

D8 = """# D8: odesłania do nieobowiązujących aktów UE

Stan 12.12.2026.

### D8 #1. Kodeks pracy, art. 52: „Pracodawca może rozwiązać umowę o pracę bez wypowiedzenia” odsyła do rozporządzenia (WE) nr 1/2003 utraconego 1.01.2020

- **Przepis:** „Pracodawca może rozwiązać umowę o pracę bez wypowiedzenia z winy pracownika”

## Zestawienie

| # | Ustawa, przepis | Akt UE (koniec mocy) | Sankcja | Korelacja |
|---|---|---|---|---|
| 1 | Kodeks pracy, art. 52 | 1/2003 (1.01.2020) | brak | tak |
| x | bez numeru | – | – | – |
"""

D9 = """# D9: wady opisane w orzeczeniach

Stan 13.12.2026.

### D9 #1. Ustawa o sporcie (DU/2010/857), art. 38a: sąd wskazał dwa artykuły o tym samym numerze; sędzia sportowy bez jasnej ochrony

Sąd Apelacyjny w Zmyślonowie, 2.01.2023, II AKa 777/23 (SAOS 999901): „Sędzia sportowy korzysta z ochrony prawnej”.

### D9 #2. Ustawa o sporcie, art. 39: opis bez sygnatury

Brak sygnatury.

## Potwierdzenia wcześniejszych pozycji

- **D6 #1 (sędzia)**: Sąd Najwyższy, 2.02.2013, II PK 444/12 (SAOS 1) – ten sam artykuł.
"""

M1 = """# M1: podstawa prawna w metadanych ISAP

| Regulation | Statute | ISAP metadata | Preamble (Dziennik Ustaw) | Class |
|---|---|---|---|---|
| [DU/2023/920](https://isap.sejm.gov.pl/isap.nsf/DocDetails.xsp?id=WDU20230000920) | DU/1997/483 | art.  2 | art. 1 | wrong_article |
| bez ELI | – | – | – | – |
"""

REPORT = """# Raport

Stan na 10.12.2026.

## Wstęp

Opis.

## Lista znalezisk

### D3/D2: odesłania

1. (słabszy) Kodeks pracy, art. 52: odesłanie do uchylonego art. 99.

### D4: daty

- Opis bez numerów.
"""


def write_results(root, order=(1, 2, 3, 4), changed=False):
    """Synthetic results directory; changed=True is the 'second edition' of the reports."""
    root.mkdir(parents=True, exist_ok=True)
    files = {
        "quote_check.md": QUOTE_CHECK,
        "d1_triage.md": D1,
        "d3_findings.md": d3(order, changed),
        "d3_findings.json": json.dumps(D3_JSON),
        "d4_findings.md": D4.replace(
            "**Nierozstrzygnięte:** DU/2010/857", "**DU/2010/857**:"
        )
        if changed
        else D4,
        "d5_findings.md": D5_CHANGED if changed else D5,
        "d5_findings.json": json.dumps(D5_JSON),
        "d6_findings.md": D6,
        "d8_findings.md": D8,
        "d9_findings.md": D9,
        "m1_isap_metadata.md": M1,
        "REPORT.md": REPORT,
        "d7_worklist.md": "# D7\n",
        "d9_claims.jsonl": "{}\n",
        "notatka.txt": "plik spoza listy\n",
    }
    for name, text in files.items():
        (root / name).write_text(text, encoding="utf-8")
    return root


def build(results, release, out, report=None, when="2026-12-15T10:00:00"):
    now = datetime.fromisoformat(when).replace(tzinfo=UTC)
    return findings.import_results(results, release, out, report, now=now)


FIXTURE = {}


def setUpModule():
    from test_interfaces import make_release

    tmp = tempfile.TemporaryDirectory()
    work = Path(tmp.name)
    FIXTURE.update(tmp=tmp, work=work, release=work / "release")
    with contextlib.redirect_stdout(io.StringIO()):
        make_release(FIXTURE["release"])
    FIXTURE["results"] = write_results(work / "results")
    FIXTURE["out"] = work / "findings.sqlite"
    FIXTURE["report"] = work / "report.json"
    FIXTURE["summary"] = build(
        FIXTURE["results"], FIXTURE["release"], FIXTURE["out"], FIXTURE["report"]
    )


def tearDownModule():
    FIXTURE["tmp"].cleanup()


def rows(path=None):
    with sqlite3.connect(path or FIXTURE["out"]) as db:
        db.row_factory = sqlite3.Row
        return {
            r["source_ref"]: findings.decode(r)
            for r in db.execute("SELECT * FROM findings")
        }


def by_ref(ref, path=None):
    return rows(path)[ref]


class ParserTests(unittest.TestCase):
    def test_each_series_parsed(self):
        refs = set(rows())
        for ref in (
            "D1 A1",
            "D1 A5",
            "D3 #1",
            "D3 #3",
            "D3 #4",
            "D4 D4-A DU/2023/920",
            "D5 #1",
            "D5 metadane DU/2023/920",
            "D6 #1",
            "D8 #1",
            "D9 #1",
            "D9 #2",
        ):
            self.assertIn(ref, refs)
        d4b = [r for r in rows().values() if r["source_ref"].startswith("D4-B")]
        self.assertEqual(
            sorted(r["status"] for r in d4b),
            ["confirmed", "needs_review", "observation"],
        )
        a5 = [r for r in rows().values() if r["source_ref"] == "D1 A5"]
        self.assertEqual([r["eli"] for r in a5], ["DU/2020/7"])

    def test_quote_check_attaches_to_series_finding(self):
        rec = by_ref("D3 #1")
        self.assertIn("quote_check", rec["also_in"])
        self.assertIn("quote_check", [e["type"] for e in rec["evidence"]])
        self.assertEqual(rec["verification_type"], "formal_date_test")

    def test_court_details(self):
        rec = by_ref("D9 #1")
        [j] = rec["judgments"]
        self.assertEqual(
            (j["signature"], j["date"], j["saos_id"]),
            ("II AKa 777/23", "2023-01-02", "999901"),
        )
        self.assertIn(
            "https://www.saos.org.pl/judgments/999901",
            [s["url"] for s in rec["sources"]],
        )

    def test_dates_kept_apart(self):
        rec = by_ref("D3 #1")
        # D3 report, quote check and REPORT.md each carry their own date.
        self.assertEqual(
            rec["dates"]["reported"], ["2026-12-10", "2026-12-12", "2026-12-13"]
        )
        about = {d["date"] for d in rec["dates"]["about"]}
        self.assertIn("2020-01-01", about)
        self.assertNotIn("2026-12-12", about)

    def test_unparsable_lines_reported(self):
        report = json.loads(FIXTURE["report"].read_text())
        reasons = {(p["file"], p["reason"]) for p in report["unparsed"]}
        for item in (
            ("quote_check.md", "unparsed_quote_line"),
            ("d1_triage.md", "table_row_without_eli"),
            ("d1_triage.md", "table_row_columns"),
            ("d3_findings.json", "unparsed_record"),
            ("d5_findings.json", "unparsed_record"),
            ("d8_findings.md", "table_row_without_number"),
            ("d9_findings.md", "court_ruling_without_signature"),
            ("m1_isap_metadata.md", "table_row_without_eli"),
        ):
            self.assertIn(item, reasons)
        self.assertEqual(
            FIXTURE["summary"]["counts"]["unparsed"], len(report["unparsed"])
        )
        skipped = {s["heading"] for s in report["skipped_sections"]}
        self.assertIn("Odrzucone po weryfikacji", skipped)
        self.assertIn("B. Odrzucone zarzuty", skipped)
        unused = {u["file"]: u["reason"] for u in report["files_not_imported"]}
        self.assertIn("D7", unused["d7_worklist.md"])
        self.assertEqual(unused["notatka.txt"], "nieznany plik, nie importowany")


class TypeTests(unittest.TestCase):
    def test_three_required_kinds(self):
        self.assertEqual(by_ref("D3 #1")["verification_type"], "formal_date_test")
        self.assertEqual(by_ref("D9 #1")["verification_type"], "court_ruling")
        self.assertEqual(by_ref("D6 #1")["verification_type"], "interpretation")
        self.assertEqual(
            by_ref("D5 metadane DU/2023/920")["verification_type"], "metadata_check"
        )
        for value in findings.SERIES_TYPE.values():
            self.assertIn(value, findings.TYPES)

    def test_no_upgrade(self):
        # A court confirmation and a quote check add evidence, never change the type.
        rec = by_ref("D6 #1")
        self.assertEqual(rec["verification_type"], "interpretation")
        types = [e["type"] for e in rec["evidence"]]
        self.assertIn("court_ruling", types)
        self.assertIn("quote_check", types)
        self.assertIn("D9", rec["also_in"])
        self.assertTrue(any("nie musi opisywać" in c for c in rec["caveats"]))

    def test_caveat_on_every_record(self):
        for rec in rows().values():
            self.assertIn(findings.COMMON_CAVEAT, rec["caveats"])
            self.assertIn(rec["status"], findings.STATUSES)
            self.assertIn(rec["quote_match"], findings.MATCHES)


class DedupTests(unittest.TestCase):
    def test_exact_duplicate_counted_once(self):
        all_rows = rows()
        self.assertNotIn("D3 #2", all_rows)
        rec = by_ref("D3 #1")
        self.assertIn("D3 #2", rec["source_refs"])
        self.assertTrue(any("duplikat" in c for c in rec["caveats"]))

    def test_variant_merged_across_series(self):
        rec = by_ref("D5 metadane DU/2023/920")
        self.assertEqual(rec["also_in"], ["M1"])
        self.assertNotIn("M1 DU/2023/920", rows())
        self.assertEqual(
            {
                o["origin"]
                for o in findings.get_finding(FIXTURE["out"], rec["id"])["occurrences"]
            },
            {"D5", "M1"},
        )

    def test_uncertain_kept_separate(self):
        d6, d9 = by_ref("D6 #1"), by_ref("D9 #1")
        self.assertNotEqual(d6["id"], d9["id"])
        linked = findings.get_finding(FIXTURE["out"], d9["id"])["possibly_same"]
        self.assertIn(d6["id"], [x["id"] for x in linked])

    def test_counts_raw_and_distinct(self):
        c = FIXTURE["summary"]["counts"]
        self.assertEqual(c["distinct_findings"], len(rows()))
        self.assertGreater(c["raw_occurrences"], c["distinct_findings"])
        self.assertEqual(
            sum(v["distinct"] for v in c["series"].values()), c["distinct_findings"]
        )
        self.assertEqual(
            sum(v["raw"] for v in c["series"].values()), c["raw_occurrences"]
        )
        d3 = c["series"]["D3"]
        self.assertEqual(d3["distinct"], 3)  # #1 (with #2), #3, #4
        self.assertEqual(
            sum(v["distinct"] for v in c["verification_types"].values()),
            c["distinct_findings"],
        )


class QuoteTests(unittest.TestCase):
    def test_exact(self):
        rec = by_ref("D8 #1")
        self.assertEqual(rec["quote_match"], "exact")
        self.assertTrue(rec["unit_id"].startswith("DU/1974/141:"))

    def test_normalized(self):
        rec = by_ref("D3 #1")  # double space in the D3 quote
        self.assertEqual(rec["quote_match"], "normalized")
        self.assertTrue(rec["unit_id"])

    def test_not_found_is_caveat_not_error(self):
        rec = by_ref("D3 #3")
        self.assertEqual(rec["quote_match"], "not_found")
        note = [c for c in rec["caveats"] if c.startswith("Cytatu nie znaleziono")]
        self.assertEqual(len(note), 1)
        self.assertIn("kategoria wersji", note[0])

    def test_duplicate_labels_not_guessed(self):
        # Two units are labelled Art. 38a: a quote picks one, without a quote both stay.
        self.assertEqual(by_ref("D6 #1")["unit_id"], "DU/2010/857:art-38a:2")
        rec = by_ref("D9 #1")
        self.assertEqual(rec["label"], "Art. 38a")
        self.assertIsNone(rec["unit_id"])
        self.assertEqual(len(rec["unit_candidates"]), 2)
        hostile = by_ref("D3 #4")
        self.assertIsNone(hostile["unit_id"])
        self.assertEqual(len(hostile["unit_candidates"]), 2)

    def test_missing_act(self):
        self.assertEqual(by_ref("D1 A5")["quote_match"], "act_not_local")


class IdentityAndHistoryTests(unittest.TestCase):
    def test_ids_stable_across_reimport_and_reordering(self):
        work = FIXTURE["work"]
        other = write_results(work / "reordered", order=(4, 3, 2, 1))
        out = work / "reordered.sqlite"
        build(other, FIXTURE["release"], out)
        first = {r["id"]: ref for ref, r in rows().items()}
        second = {r["id"]: ref for ref, r in rows(out).items()}
        self.assertEqual(first, second)
        self.assertTrue(all(i.startswith("fd-") for i in first))

    def test_second_import_is_noop_and_changes_are_recorded(self):
        work = FIXTURE["work"]
        out = work / "history.sqlite"
        build(FIXTURE["results"], FIXTURE["release"], out)
        again = build(
            FIXTURE["results"], FIXTURE["release"], out, when="2026-12-16T10:00:00"
        )
        self.assertEqual(again["changes"], {})
        changed = write_results(work / "changed", changed=True)
        result = build(changed, FIXTURE["release"], out, when="2026-12-17T10:00:00")
        self.assertEqual(
            result["changes"],
            {"withdrawn": 1, "text_changed": 4, "status_changed": 1},
        )
        old = rows()
        gone = findings.get_finding(out, old["D3 #3"]["id"])
        self.assertEqual(gone["status"], "withdrawn")
        self.assertEqual(
            [h["change"] for h in gone["history"]], ["created", "withdrawn"]
        )
        d5 = findings.get_finding(out, old["D5 #1"]["id"])
        fields = {h["field"] for h in d5["history"] if h["change"] == "text_changed"}
        self.assertEqual(fields, {"title", "claim"})
        status = [
            r
            for r in rows(out).values()
            if r["source_ref"].startswith("D4-B") and r["eli"] == "DU/2010/857"
        ]
        [rec] = status
        hist = findings.get_finding(out, rec["id"])["history"]
        # The rewritten D4-B bullet changes the status and, with it, the title and claim.
        moves = [
            (h["before"], h["after"]) for h in hist if h["change"] == "status_changed"
        ]
        self.assertEqual(moves, [("needs_review", "confirmed")])
        listed = findings.list_findings(out, limit=200)
        self.assertNotIn(gone["id"], [r["id"] for r in listed["results"]])
        listed = findings.list_findings(out, status="withdrawn")
        self.assertEqual([r["id"] for r in listed["results"]], [gone["id"]])
        # History is append-only: a third, unchanged import keeps every entry.
        before = len(findings.get_finding(out, rec["id"])["history"])
        build(changed, FIXTURE["release"], out, when="2026-12-18T10:00:00")
        self.assertEqual(len(findings.get_finding(out, rec["id"])["history"]), before)

    def test_release_files_untouched_except_output(self):
        release = FIXTURE["release"]
        before = {p: p.stat().st_mtime_ns for p in release.rglob("*") if p.is_file()}
        build(FIXTURE["results"], release, FIXTURE["work"] / "elsewhere.sqlite")
        after = {p: p.stat().st_mtime_ns for p in release.rglob("*") if p.is_file()}
        self.assertEqual(before, after)


class ReadApiTests(unittest.TestCase):
    def test_filters_and_validation(self):
        out = FIXTURE["out"]
        d9 = findings.list_findings(out, series="D9")
        self.assertEqual(d9["total"], 2)
        court = findings.list_findings(out, vtype="court_ruling")
        self.assertEqual({r["series"] for r in court["results"]}, {"D9"})
        act = findings.list_findings(out, eli="DU/1974/141", limit=200)
        self.assertTrue(all(r["eli"] == "DU/1974/141" for r in act["results"]))
        unit = by_ref("D8 #1")["unit_id"]
        hits = findings.list_findings(out, unit=unit)["results"]
        self.assertIn(by_ref("D8 #1")["id"], [r["id"] for r in hits])
        for bad in ({"series": "D2"}, {"vtype": "x"}, {"status": "x"}, {"limit": 0}):
            with self.assertRaises(ValueError):
                findings.list_findings(out, **bad)
        with self.assertRaises(ValueError):
            findings.get_finding(out, "fd-0000")

    def test_hostile_text_is_data(self):
        rec = by_ref("D3 #4")
        self.assertIn(HOSTILE, rec["title"])
        got = findings.get_finding(FIXTURE["out"], rec["id"])
        self.assertIn(HOSTILE, got["title"])

    def test_summary_of_incomplete_file_is_unavailable(self):
        # N12: a findings.sqlite with only the table the package check requires used
        # to crash `web` at start-up (no such table: meta).
        with tempfile.TemporaryDirectory() as tmp:
            with contextlib.closing(
                sqlite3.connect(Path(tmp) / "findings.sqlite")
            ) as db:
                db.execute("CREATE TABLE findings (id TEXT)")
                db.commit()
            got = findings.summary(tmp)
        self.assertFalse(got["available"])
        self.assertIn("niepełny", got["note"])


@unittest.skipUnless(
    os.environ.get("LEXSCOPE_FINDINGS_SOURCE"), "set LEXSCOPE_FINDINGS_SOURCE"
)
class RealResultsTests(unittest.TestCase):
    """Stable facts of the public results snapshot (opt-in, read-only)."""

    def test_real_import(self):
        source = Path(os.environ["LEXSCOPE_FINDINGS_SOURCE"])
        release = os.environ.get("LEXSCOPE_RELEASE")
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "findings.sqlite"
            first = findings.import_results(source, release, out, Path(tmp) / "r.json")
            second = findings.import_results(source, release, out)
            self.assertEqual(second["changes"], {})
            c = first["counts"]
            self.assertEqual(c["unparsed"], 0)
            series = {k: v["distinct"] for k, v in c["series"].items()}
            for name, n in (("D3", 51), ("D6", 153), ("D9", 27)):
                self.assertEqual(series[name], n, name)
            self.assertGreater(c["raw_occurrences"], c["distinct_findings"])
            ids = [r["id"] for r in findings.list_findings(out, limit=200)["results"]]
            self.assertEqual(len(ids), len(set(ids)))


if __name__ == "__main__":
    unittest.main()
