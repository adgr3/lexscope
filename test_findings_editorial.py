"""P03 editorial tooling (tools/findings_editorial.py) on fictional data only.

A synthetic acts release (test_interfaces.make_release), a fictional results tree and a
fictional P02 inventory live in a temporary directory. Court names, signatures and portal
numbers are invented and assembled at run time.
"""

import contextlib
import hashlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from test_interfaces import make_release
from tools import findings as F
from tools import findings_editorial as fe
from tools import findings_inventory as fi
from tools import public_findings as pf

FIX = {}
FAKE_COURT = "Sąd " + "Rejonowy w Zmyślonowie"
FAKE_SIGNATURE = "I " + "C 999/21"
COMMIT = "0123abc" + "0" * 33

REPORT_D3 = """# D3 (fikcja)

### 1. Ustawa o sporcie, art. 38a: dwa przepisy z tym samym numerem w jednej ustawie

Opis roboczy pozycji: ustawodawca dodał dwa razy artykuł o tym samym numerze i nikt tego nie poprawił przez lata.

### 2. Kodeks pracy, art. 53: odesłanie do przepisu, którego nie ma w wydaniu

Druga pozycja robocza bez dalszych szczegółów.
"""
REPORT_D9 = f"""# D9 (fikcja)

### D9 #1. Kodeks pracy art. 52: pracodawca może rozwiązać umowę bez wypowiedzenia

{FAKE_COURT}, 3.04.2021, {FAKE_SIGNATURE}: powód domagał się 12 345 zł i sąd uznał przepis za niejasny w tej sprawie, bo pracodawca nadużywał uprawnienia wobec długoletniego pracownika zakładu.
"""
REPORT_D11 = """# D11 (fikcja)

### 4. Rozporządzenie DU/2023/920: zbiorcza pozycja o wniosku

Pozycja zbiorcza.

#### 4/1. § 1 wniosek na piśmie

Podpozycja pierwsza.

### 5. DU/2023/920 § 2 to samo co w D1

Duplikat zadeklarowany.
"""
REPORT_D1 = """# D1 (fikcja)

### A1. DU/2023/920 § 2 wejście w życie

Pozycja D1.
"""


def lines_of(text, needle, count=1):
    start = text.splitlines().index(needle) + 1
    return [start, start + count - 1]


def occ(file, text, needle, count=1, ref=None):
    data = (FIX["tree"] / file).read_bytes()
    return {
        "tree": "public",
        "file": file,
        "sha256": hashlib.sha256(data).hexdigest(),
        "lines": lines_of(text, needle, count),
        "kind": "item",
        "ref": ref,
    }


def row(local, series, ref, provisions, occurrences, **over):
    base = {
        "candidate_key": fi.candidate_key(local),
        "local_key": local,
        "series": series,
        "ref": ref,
        "refs": [ref],
        "kind": "finding",
        "parent_key": None,
        "title_private": ref,
        "source_status": "confirmed",
        "qualifiers": [],
        "evidence_type": "formal_date_test",
        "secondary_evidence": [],
        "provisions": provisions,
        "elis": [p["eli"] for p in provisions],
        "court_material": "none",
        "court_markers": [],
        "depends_on_court": False,
        "occurrences": occurrences,
        "duplicate_group": None,
        "state": "pending",
        "aggregate": False,
    }
    base.update(over)
    return base


def setUpModule():
    tmp = tempfile.TemporaryDirectory()
    base = Path(tmp.name)
    FIX.update(tmp=tmp, base=base)
    with contextlib.redirect_stdout(io.StringIO()):
        make_release(base / "release")
    tree = base / "results"
    tree.mkdir()
    FIX["tree"] = tree
    for name, text in (
        ("d3_findings.md", REPORT_D3),
        ("d9_findings.md", REPORT_D9),
        ("d11_findings.md", REPORT_D11),
        ("d1_triage.md", REPORT_D1),
    ):
        (tree / name).write_text(text, encoding="utf-8")
    sport = {"eli": "DU/2010/857", "provision": "art. 38a", "label": "Art. 38a"}
    kp = {"eli": "DU/1974/141", "provision": "art. 52", "label": "Art. 52"}
    reg = {"eli": "DU/2023/920", "provision": "§ 1", "label": "§ 1"}
    reg2 = {"eli": "DU/2023/920", "provision": "§ 2", "label": "§ 2"}
    missing = {"eli": "DU/1999/1", "provision": None, "label": None}
    parent = row(
        "D11|4",
        "D11",
        "D11 #4",
        [reg],
        [occ("d11_findings.md", REPORT_D11, "### 4. Rozporządzenie DU/2023/920: zbiorcza pozycja o wniosku", 3)],
        aggregate=True,
        evidence_type="regulation_vs_statute",
    )  # fmt: skip
    rows = [
        row("D3|1", "D3", "D3 #1", [sport],
            [occ("d3_findings.md", REPORT_D3, "### 1. Ustawa o sporcie, art. 38a: dwa przepisy z tym samym numerem w jednej ustawie", 3)]),
        row("D3|2", "D3", "D3 #2", [kp, missing],
            [occ("d3_findings.md", REPORT_D3, "### 2. Kodeks pracy, art. 53: odesłanie do przepisu, którego nie ma w wydaniu", 3)]),
        row("D9|1", "D9", "D9 #1", [kp],
            [occ("d9_findings.md", REPORT_D9, "### D9 #1. Kodeks pracy art. 52: pracodawca może rozwiązać umowę bez wypowiedzenia", 3)],
            court_material="primary", depends_on_court=True, evidence_type="court_derived"),
        parent,
        row("D11|4/1", "D11", "D11 #4/1", [reg],
            [occ("d11_findings.md", REPORT_D11, "#### 4/1. § 1 wniosek na piśmie", 3)],
            kind="sub_finding", parent_key=parent["candidate_key"]),
        row("D11|5", "D11", "D11 #5", [reg2],
            [occ("d11_findings.md", REPORT_D11, "### 5. DU/2023/920 § 2 to samo co w D1", 3)],
            duplicate_group="dg-fiction"),
        row("D1|A1", "D1", "D1 A1", [reg2],
            [occ("d1_triage.md", REPORT_D1, "### A1. DU/2023/920 § 2 wejście w życie", 3)],
            duplicate_group="dg-fiction"),
        row("D2|7", "D2", "D2 #7", [kp], [], kind="lead"),
    ]  # fmt: skip
    FIX["rows"] = {r["ref"]: r for r in rows}
    FIX["template_run"] = base / "run-template"
    inv = FIX["template_run"] / "inventory"
    inv.mkdir(parents=True)
    (inv / "register.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
        encoding="utf-8",
    )
    manifest = {
        "tool": fi.VERSION,
        "sources": [{"label": "public", "pin": {"path": str(tree), "commit": COMMIT}}],
    }
    (inv / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def tearDownModule():
    FIX["tmp"].cleanup()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.run_dir = self.tmp / "run"
        shutil.copytree(FIX["template_run"], self.run_dir)
        self.release = FIX["base"] / "release"

    def key(self, ref):
        return FIX["rows"][ref]["candidate_key"]

    def packets(self, **kw):
        return fe.make_packets(self.run_dir, self.release, **kw)

    def cands(self, batch):
        path = self.run_dir / "review/packets" / batch / "candidates.json"
        return {c["ref"]: c for c in json.loads(path.read_text())}

    def write_batch(self, batch, records, decisions):
        folder = self.run_dir / "review/batches" / batch
        folder.mkdir(parents=True, exist_ok=True)
        fe.write_jsonl(folder / "records.jsonl", records)
        fe.write_jsonl(folder / "decisions.jsonl", decisions)

    def record(self, c, **over):
        """A complete rules-2 record written from the packet template (fictional text)."""
        t = dict(c["template"])
        main = t["provisions"][0]
        t.update(
            editorial_class="law_reproducible",
            discovery_method="case_law_analysis"
            if c["court_touched"]
            else "text_comparison",
            title="Fikcyjny problem w przepisie testowym",
            claim="Opis problemu napisany od nowa na potrzeby testu.",
            detail="Porównanie przepisów napisane od nowa na potrzeby testu.",
            consequence="Skutek opisany ogólnie.",
            counter_argument="Kontrargument opisany ogólnie.",
            how_to_verify=f"Otwórz akt {main['eli']} w wydaniu.",
            verification_type="text_comparison",
            evidence=[{"type": "text_comparison", "detail": None, "scope": None}],
            caveats=["Sprawdzono tylko tekst w wydaniu testowym."],
            status="confirmed",
            provisions=[p for p in t["provisions"] if p["eli"] in self.present()],
        )
        t["acts_checked"] = [a for a in t["acts_checked"] if a["eli"] in self.present()]
        t["sources"] = [
            s for s in t["sources"] if any(e in s["url"] for e in self.present())
        ]
        t.update(over)
        return t

    def present(self):
        return pf.ActTexts(self.release).titles

    def decision(self, c, kind="public", cls=1, **over):
        d = {
            "candidate_key": c["candidate_key"],
            "decision": kind,
            "editorial_class": cls if kind in ("public", "private_review") else None,
            "record_id": c["public_id"] if kind == "public" else None,
            "merged_into": None,
            "reason_code": None,
            "reason": None,
            "current_wording": "defect_present",
            "amending_eli": None,
            "note": None,
        }
        d.update(over)
        return d


class TestPackets(Base):
    def test_batches_keep_families_and_skip_decided_keys(self):
        out = self.packets(size=2)
        index = json.loads((self.run_dir / "review/packets/index.json").read_text())
        where = {k: b for b, v in index.items() for k in v["keys"]}
        # Aggregate with its sub-item, cross-series duplicates in one batch.
        self.assertEqual(where[self.key("D11 #4")], where[self.key("D11 #4/1")])
        self.assertEqual(where[self.key("D11 #5")], where[self.key("D1 A1")])
        self.assertNotIn(self.key("D2 #7"), where)  # leads are not findings
        self.assertEqual(sum(len(v["keys"]) for v in index.values()), 7)
        self.assertTrue((self.run_dir / "review/packets/INDEX.md").is_file())
        again = self.packets(size=2)
        self.assertEqual(again["written"], [])
        self.assertEqual(again["skipped"]["in_packets"], 7)
        self.assertGreater(len(out["written"]), 1)

    def test_pilot_batch_then_the_rest_without_its_keys(self):
        self.packets(only=[self.key("D3 #1"), self.key("D9 #1")], batch="pilot")
        rest = self.packets()
        keys = [k for b in rest["written"] for k in json.loads((self.run_dir / "review/packets" / b["batch"] / "index.json").read_text())["keys"]]  # fmt: skip
        self.assertNotIn(self.key("D3 #1"), keys)
        self.assertEqual(len(keys), 5)
        with self.assertRaises(fe.EditorialError):
            self.packets(only=[self.key("D2 #7")], batch="x")  # not in scope

    def test_packet_content_texts_labels_and_checks(self):
        self.packets(
            only=[self.key("D3 #1"), self.key("D3 #2"), self.key("D9 #1")], batch="b"
        )
        c = self.cands("b")
        sec = c["D3 #1"]["sections"][0]
        self.assertEqual(sec["check"], "ok")
        self.assertIn("dwa przepisy z tym samym numerem", sec["text"])
        units = c["D3 #1"]["acts"][0]["provisions"][0]["units"]
        self.assertEqual([u["label"] for u in units], ["Art. 38a", "Art. 38a"])  # both
        acts = {a["eli"]: a for a in c["D3 #2"]["acts"]}
        self.assertFalse(acts["DU/1999/1"]["in_release"])
        self.assertTrue(c["D9 #1"]["court_touched"])
        self.assertEqual(c["D9 #1"]["template"]["series"], pf.EDITORIAL)
        self.assertIsNone(c["D9 #1"]["template"]["source_ref"])
        md = sorted((self.run_dir / "review/packets/b").glob("*.md"))
        self.assertEqual(len(md), 3)
        self.assertIn("PRYWATNE", md[0].read_text())

    def test_changed_report_is_not_extracted(self):
        self.packets(only=[self.key("D3 #1")], batch="b")
        path = FIX["tree"] / "d3_findings.md"
        original = path.read_text(encoding="utf-8")
        try:
            path.write_text(original + "\nzmiana\n", encoding="utf-8")
            self.packets(only=[self.key("D3 #2")], batch="c")
        finally:
            path.write_text(original, encoding="utf-8")
        sec = self.cands("c")["D3 #2"]["sections"][0]
        self.assertIsNone(sec["text"])
        self.assertIn("checksum", sec["check"])


class TestOpaqueIds(Base):
    def test_ids_random_stable_and_not_derivable(self):
        self.packets()
        ids = fe.Run(self.run_dir).id_map()
        self.assertEqual(len(set(ids.values())), 7)
        derivable = set()
        for series in (*F.ORDER, "D2", "D10", "D11"):
            for n in range(1, 3000):
                for key in (f"{series}|{n}", f"{series}|A{n}", f"{series}|{n}/1"):
                    derivable.add(F.finding_id(series, key))
                    derivable.add("fd-" + fi.candidate_key(key).removeprefix("cand-"))
        for r in FIX["rows"].values():
            derivable.add(F.finding_id(r["series"], r["local_key"]))
            derivable.add("fd-" + r["candidate_key"].removeprefix("cand-"))
        self.assertFalse(set(ids.values()) & derivable)
        before = dict(ids)
        shutil.rmtree(self.run_dir / "review/packets")
        self.packets()
        self.assertEqual(fe.Run(self.run_dir).id_map(), before)  # assigned once

    def test_builder_and_package_never_read_the_private_map(self):
        self.packets(only=[self.key("D3 #1")], batch="b")
        c = self.cands("b")["D3 #1"]
        rec = self.record(c)
        self.write_batch("b", [rec], [self.decision(c)])
        self.assertEqual(fe.validate(self.run_dir, self.release, "b")["status"], "ok")
        fe.assemble(self.run_dir, self.release)
        fe.draft_approvals(self.run_dir, self.release, "test-agent", "2026-12-16")
        review = self.run_dir / "review"
        opened = []
        watching = [True]

        def hook(event, args):
            if (
                watching[0]
                and event == "open"
                and args
                and isinstance(args[0], (str, Path))
            ):
                opened.append(str(args[0]))

        sys.addaudithook(hook)
        try:
            out = self.tmp / "public.sqlite"
            pf.build(
                review / "records.jsonl",
                review / "approvals.draft.json",
                self.release,
                out,
            )
            pf.verify_db(out)
        finally:
            watching[0] = False
        self.assertTrue(any(p.endswith("records.jsonl") for p in opened))
        self.assertFalse(
            [p for p in opened if "id_map" in p or "decisions" in p or "packets" in p]
        )
        for name in ("public_findings.py", "packages.py"):
            self.assertNotIn("id_map", (Path(pf.__file__).parent / name).read_text())
        data = json.loads((review / "approvals.draft.json").read_text())
        self.assertEqual(
            {a["review"]["type"] for a in data["approved"]}, {"agent_editorial"}
        )


class TestValidate(Base):
    def setUp(self):
        super().setUp()
        self.packets(only=[self.key(r) for r in ("D3 #1", "D3 #2", "D9 #1", "D11 #4", "D11 #4/1")], batch="b")  # fmt: skip
        self.c = self.cands("b")

    def good(self):
        c = self.c
        records = [
            self.record(c["D3 #1"]),
            self.record(c["D9 #1"]),
            self.record(c["D11 #4/1"]),
        ]
        decisions = [
            self.decision(c["D3 #1"]),
            self.decision(c["D9 #1"]),
            self.decision(c["D3 #2"], "pending", reason_code="act_not_in_release",
                          reason="Drugi akt nie występuje w wydaniu testowym.",
                          current_wording="act_not_in_release"),
            self.decision(c["D11 #4"], "merged", merged_into=c["D11 #4/1"]["candidate_key"],
                          reason_code="aggregate_split", reason="Pozycja zbiorcza rozbita na podpozycje."),
            self.decision(c["D11 #4/1"]),
        ]  # fmt: skip
        return records, decisions

    def check(self, records, decisions):
        self.write_batch("b", records, decisions)
        return fe.validate(self.run_dir, self.release, "b")

    def test_valid_batch_and_counts(self):
        records, decisions = self.good()
        rep = self.check(records, decisions)
        self.assertEqual(rep["status"], "ok", rep["errors"])
        self.assertEqual(rep["decisions"], {"public": 3, "pending": 1, "merged": 1})
        self.assertTrue((self.run_dir / "review/batches/b/validation.json").is_file())

    def test_every_candidate_needs_exactly_one_decision(self):
        records, decisions = self.good()
        rep = self.check(records, decisions[:-1])
        self.assertIn("exactly one required", " ".join(rep["errors"]))
        rep = self.check(records, decisions + [decisions[0]])
        self.assertIn("exactly one required", " ".join(rep["errors"]))
        rep = self.check(records[:1], decisions)
        self.assertIn("public decision without its record", " ".join(rep["errors"]))

    def test_merge_target_must_be_public(self):
        records, decisions = self.good()
        decisions[-1] = self.decision(self.c["D11 #4/1"], "private_review", 3, reason_code="needs_case_facts", reason="Sens wymaga faktów jednostkowej sprawy.")  # fmt: skip
        rep = self.check(records[:2], decisions)
        self.assertIn("merge target is not public", " ".join(rep["errors"]))

    def test_case_material_rules(self):
        records, decisions = self.good()
        d9 = self.c["D9 #1"]
        cases = {
            "series of the source": {"series": "D3", "source_ref": "D3 #9", "source_refs": ["D3 #9"],
                                         "discovery_method": "text_comparison"},
            "copied report text": {"detail": "Problem: pracodawca nadużywał uprawnienia wobec długoletniego pracownika zakładu."},
            "case amount": {"consequence": "Chodziło o 12 345 zł w jednej sprawie."},
            "court name": {"claim": f"Tak uznał {FAKE_COURT}."},
            "unverified quote": {"detail": "Przepis mówi: „pracodawca nie może nigdy rozwiązać umowy”."},
            "class mismatch": {"editorial_class": "interpretation_hypothesis"},
        }  # fmt: skip
        for name, over in cases.items():
            with self.subTest(name):
                bad = [records[0], self.record(d9, **over), records[2]]
                rep = self.check(bad, decisions)
                self.assertEqual(rep["status"], "failed", name)
        ok = self.check(records, decisions)
        self.assertEqual(ok["status"], "ok", ok["errors"])

    def test_decision_fields_are_closed(self):
        records, decisions = self.good()
        decisions[1] = {**decisions[1], "court": FAKE_COURT}
        rep = self.check(records, decisions)
        self.assertIn("decision fields outside the set", " ".join(rep["errors"]))
        decisions = self.good()[1]
        decisions[2] = {**decisions[2], "reason_code": "because"}
        rep = self.check(records, decisions)
        self.assertIn("needs reason_code", " ".join(rep["errors"]))


class TestAssemble(Base):
    def test_assemble_counts_private_list_and_public_build(self):
        self.packets(only=[self.key(r) for r in ("D3 #1", "D9 #1", "D11 #4", "D11 #4/1")], batch="b")  # fmt: skip
        c = self.cands("b")
        records = [
            self.record(c["D3 #1"]),
            self.record(c["D9 #1"]),
            self.record(c["D11 #4/1"]),
        ]
        decisions = [
            self.decision(c["D3 #1"]),
            self.decision(c["D9 #1"]),
            self.decision(c["D11 #4/1"]),
            self.decision(c["D11 #4"], "merged", merged_into=c["D11 #4/1"]["candidate_key"],
                          reason_code="aggregate_split", reason="Pozycja zbiorcza rozbita na podpozycje."),
        ]  # fmt: skip
        self.write_batch("b", records, decisions)
        out = fe.assemble(self.run_dir, self.release)
        self.assertEqual(out["records"], 3)
        self.assertEqual(out["series"]["D9"]["re_authored"], 1)
        self.assertEqual(out["series"]["D3"]["accepted"], 1)
        self.assertEqual(out["series"]["D3"]["undecided"], 1)
        self.assertEqual(out["series"]["D11"]["merged"], 1)
        review = self.run_dir / "review"
        published = (review / "records.jsonl").read_text()
        for private in ("cand-", "D9", FAKE_COURT, FAKE_SIGNATURE):
            self.assertNotIn(private, published)
        # S03: editors write rules 2 (with status); assemble publishes rules 3 and keeps
        # the internal statuses in a private file next to the register.
        rows = [json.loads(x) for x in published.splitlines()]
        self.assertTrue(
            all("status" not in r and r["dates"]["source_checked"] for r in rows)
        )
        self.assertEqual([pf.check_record(r) for r in rows], [[]] * 3)
        kept = [json.loads(x) for x in (review / "records.private.jsonl").read_text().splitlines()]  # fmt: skip
        self.assertEqual(sorted(k["id"] for k in kept), sorted(r["id"] for r in rows))
        self.assertTrue(all(k["status"] for k in kept))
        # S04: the source provenance (series, series numbers of the private reports,
        # their revision, discovery method) stays in the private file only; the public
        # file never names it.
        provenance = ("series", "also_in", "source_ref", "source_refs", "source_revision",
                      "discovery_method")  # fmt: skip
        by_id = {r["id"]: r for r in records}
        for k in kept:
            for field in provenance:
                self.assertEqual(k[field], by_id[k["id"]][field], field)
        for r in rows:
            for field in provenance:
                self.assertNotIn(field, r)
        refs = {ref for r in records for ref in r["source_refs"]}
        self.assertIn("D3 #1", refs)
        for value in refs | {r["source_revision"] for r in records}:
            self.assertNotIn(value, published)
        fe.draft_approvals(self.run_dir, self.release, "test-agent", "2026-12-16")
        with self.assertRaises(fe.EditorialError):  # never overwritten
            fe.draft_approvals(self.run_dir, self.release, "test-agent")
        self.assertNotIn(
            "source_revision", (review / "approvals.draft.json").read_text()
        )
        built = pf.build(review / "records.jsonl", review / "approvals.draft.json", self.release, self.tmp / "p.sqlite")  # fmt: skip
        self.assertEqual(built["records"], 3)
        self.assertEqual(built["review"], {"agent_editorial": 3})
        raw = (self.tmp / "p.sqlite").read_bytes()
        for value in refs | {r["source_revision"] for r in records}:
            self.assertNotIn(value.encode(), raw, value)
        self.assertIn(pf.EDITORIAL, {k["series"] for k in kept})
        self.assertIn("case_law_analysis", {k["discovery_method"] for k in kept})
        for value in (b"series", b"discovery", b"case_law_analysis"):
            self.assertNotIn(value, raw, value)


class TestLookups(Base):
    def test_quote_and_unit(self):
        got = fe.check_quote(self.release, ["DU/2010/857"], "Sędzia sportowy korzysta z ochrony prawnej.")  # fmt: skip
        self.assertEqual(got["match"], "exact")
        self.assertEqual(got["units"][0]["unit_id"], "DU/2010/857:art-38a:2")
        miss = fe.check_quote(
            self.release, ["DU/2010/857", "DU/1999/1"], "nie ma tego zdania"
        )
        self.assertIsNone(miss["match"])
        self.assertEqual(miss["missing_acts"], ["DU/1999/1"])
        text = fe.units_text(fe.show_units(self.release, "DU/2010/857", "Art. 38a"))
        self.assertEqual(text.count("[Art. 38a]"), 2)


if __name__ == "__main__":
    unittest.main()
