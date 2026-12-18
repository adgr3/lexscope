"""P01: working findings can never be packaged; public findings come only from the
public builder (tools/public_findings.py, FINDINGS.md "Publiczne znaleziska").

All case data here is fictional (invented courts, signatures and portal numbers, built at
run time where a scanner could see them). Releases, keys and packages live in temporary
directories; the signing key is a TEST key generated for this run only.
"""

import contextlib
import io
import json
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric import ed25519

from test_interfaces import make_findings, make_release
from test_packages import pem, trust_for
from tools import packages as pk
from tools import pipeline
from tools import public_findings as pf

ROOT = Path(__file__).resolve().parent
CLI = str(ROOT / "lexscope.py")
FIX = {}
# Fictional court material, assembled at run time.
FAKE_SIGNATURE = "II " + "AKa 999/21"
FAKE_COURT = "Sąd " + "Okręgowy w Zmyślonowie"
FAKE_PORTAL = "https://www." + "saos.org.pl/judgments/" + "1234567"
REVISION = "fictional-results@" + "0123abc"
# Second "Art. 38a" of the synthetic Ustawa o sporcie (fragment ID, content-addressed).
FRAGMENT = "a677701973fd883ddc69d003e4c74f7759f2bda213a6606ad98660fc5181764c"


# Provenance of the private research: internal records only, never public (S04).
PROVENANCE = (
    "series",
    "also_in",
    "source_ref",
    "source_refs",
    "source_revision",
    "discovery_method",
)


def record(n, reported=("2026-12-01",), **over):
    """A valid public record under rules 3 (closed field set, no status, no series, no
    source provenance or discovery method, fictional content, quotes verbatim in the
    synthetic release of test_interfaces)."""
    rec = {
        "id": f"fd-{n:016x}",
        "editorial_class": "law_reproducible",
        "title": f"Fikcyjna pozycja {n}: dwa przepisy oznaczone jako art. 38a",
        "claim": "Ustawa zawiera dwa różne przepisy z tym samym numerem art. 38a.",
        "detail": "Pierwszy art. 38a dotyczy obiektów, drugi stwierdza: „Sędzia sportowy korzysta z ochrony prawnej”.",
        "consequence": "Odesłanie do art. 38a bez dodatkowego opisu jest niejednoznaczne.",
        "counter_argument": "Kontekst odesłania zwykle wskazuje, o który przepis chodzi.",
        "alternative_readings": [],
        "how_to_verify": "Otwórz tekst ustawy i porównaj oba przepisy oznaczone art. 38a.",
        "eli": "DU/2010/857",
        "act_title": "Ustawa o sporcie",
        "provision": "art. 38a",
        "label": "Art. 38a",
        "unit_id": "DU/2010/857:art-38a:2" if n == 1 else None,
        "fragment_id": FRAGMENT if n == 1 else None,
        "unit_candidates": [],
        "provisions": [
            {
                "eli": "DU/2010/857",
                "provision": "art. 38a",
                "label": "Art. 38a",
                "unit_ids": ["DU/2010/857:art-38a:2"],
            }
        ],
        "acts_checked": [
            {
                "eli": "DU/2010/857",
                "wording": "Tekst w wydaniu z 2026-12-15",
                "version_category": None,
            }
        ],
        "quotes": [
            {
                "text": "Sędzia sportowy korzysta z ochrony prawnej.",
                "match": "exact",
                "unit_ids": ["DU/2010/857:art-38a:2"],
            }
        ],
        "quote_match": "exact",
        "version_category": None,
        "sources": [
            {
                "label": "ELI DU/2010/857",
                "url": "https://eli.gov.pl/eli/DU/2010/857/ogl",
            }
        ],
        "dates": {
            "reported": list(reported),
            "analysed": "2026-12-16",
            "law_as_of": "2026-12-15",
            "source_checked": "2026-12-17",
            "about": [{"date": "2011-01-01", "what": "wejście w życie"}],
        },
        "verification_type": "text_comparison",
        "evidence": [
            {"type": "text_comparison", "detail": "Porównanie brzmienia", "scope": None}
        ],
        "caveats": ["Bez recenzji prawnika; sprawdzono tylko tekst w tym wydaniu."],
        "qualifiers": [],
    }
    rec.update(over)
    return rec


def internal(n, status="confirmed", **over):
    """The same record as editors write it (rules 2, INTERNAL_RULES): with the internal
    status, the series, the source provenance and the discovery method, without
    dates.source_checked."""
    series = over.get("series", "D3")
    editorial = series == pf.EDITORIAL
    reported = () if editorial else ("2026-12-01",)
    rec = record(n, reported, **{k: v for k, v in over.items() if k not in PROVENANCE})
    ref = None if editorial else f"{series} #{n}"
    rec.update(
        series=series, discovery_method="text_comparison", also_in=[], source_ref=ref,
        source_refs=[ref] if ref else [], source_revision=REVISION,
    )  # fmt: skip
    rec.update({k: v for k, v in over.items() if k in PROVENANCE})
    rec["dates"] = {k: v for k, v in rec["dates"].items() if k != "source_checked"}
    rec["status"] = status
    return rec


def hypothesis(n, **over):
    """A valid class 2 record: an interpretation stated as a hypothesis."""
    fields = {
        "editorial_class": "interpretation_hypothesis",
        "verification_type": "interpretation",
        "evidence": [{"type": "interpretation", "detail": None, "scope": None}],
        "alternative_readings": [
            "Odczytanie A: przepis obejmuje tylko sędziów zawodów krajowych.",
            "Odczytanie B: przepis obejmuje każdego sędziego sportowego.",
        ],
    }
    return record(n, **{**fields, **over})


def write_records(path, records):
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records),
        encoding="utf-8",
    )
    return path


def write_approvals(path, records_path, release, review="agent_editorial"):
    data = pf.draft_approvals(records_path, release, review, "test-run", "2026-12-16")
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


def make_public(work, release, records=None):
    """Records, approvals and a built public file in work (helper for other tests)."""
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    records = records or [record(1), record(2), record(3)]
    rpath = write_records(work / "records.jsonl", records)
    apath = write_approvals(work / "approvals.json", rpath, release)
    db = work / "public.sqlite"
    pf.build(rpath, apath, release, db)
    return db, apath, rpath


def setUpModule():
    tmp = tempfile.TemporaryDirectory()
    base = Path(tmp.name)
    FIX.update(tmp=tmp, base=base)
    release = base / "release"
    with contextlib.redirect_stdout(io.StringIO()):
        make_release(release)
        make_findings(release, base / "work")  # working file with fictional D9 rows
    key = ed25519.Ed25519PrivateKey.generate()  # TEST key, lives only in this temp dir
    FIX["key_pem"] = base / "TEST-ONLY-ed25519.pem"
    FIX["key_pem"].write_bytes(pem(key))
    FIX["key"] = key
    FIX["trust"] = trust_for(key)
    FIX["release"] = release
    FIX["db"], FIX["approvals"], FIX["records"] = make_public(base / "public", release)
    FIX["acts"] = base / "acts-1.tar"
    pk.build(release, "acts", FIX["acts"], "1", sign_key=FIX["key_pem"])


def tearDownModule():
    FIX["tmp"].cleanup()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def copy(self, name="copy.sqlite", src=None):
        dest = self.tmp / name
        shutil.copyfile(src or FIX["db"], dest)
        return dest

    def package(self, db=None, approvals=None, **kw):
        out = self.tmp / "out"
        out.mkdir(exist_ok=True)
        path = out / kw.pop("name", "findings-1.tar")
        pk.build(
            FIX["release"],
            "findings",
            path,
            kw.pop("version", "1"),
            sign_key=FIX["key_pem"],
            findings=db or FIX["db"],
            approvals=approvals or FIX["approvals"],
            **kw,
        )
        return path

    def assert_refused(self, db=None, approvals=None, text=None):
        out = self.tmp / "out"
        out.mkdir(exist_ok=True)
        with self.assertRaises(pk.Refused) as cm:
            pk.build(
                FIX["release"],
                "findings",
                out / "f.tar",
                "1",
                sign_key=FIX["key_pem"],
                findings=db,
                approvals=approvals,
            )
        self.assertEqual(list(out.iterdir()), [])  # refused before any archive
        if text:
            self.assertIn(text, str(cm.exception))
        return str(cm.exception)

    def assert_build_fails(self, records, approvals=None, text=None):
        rpath = write_records(self.tmp / "r.jsonl", records)
        folder = self.tmp / "built"
        folder.mkdir(exist_ok=True)
        with self.assertRaises(pf.PublicFindingsError) as cm:
            pf.build(rpath, approvals or FIX["approvals"], FIX["release"], folder / "n.sqlite")  # fmt: skip
        self.assertEqual(list(folder.iterdir()), [])  # not even a temporary file
        if text:
            self.assertIn(text, str(cm.exception))
        return str(cm.exception)

    def rewrite(self, db, sql, args=()):
        with closing(sqlite3.connect(db)) as c:
            c.execute(sql, args)
            c.commit()


class TestWorkingFindingsNeverPackaged(Base):
    def test_release_findings_sqlite_is_refused(self):
        # Regression: package build used to ship <release>/findings.sqlite as it was.
        with closing(pk.ro(FIX["release"] / "findings.sqlite")) as db:
            d9 = db.execute("SELECT COUNT(*) FROM findings WHERE series='D9'")
            self.assertGreater(d9.fetchone()[0], 0)  # the leak scenario is real
        msg = self.assert_refused(None, None, "never packaged")
        self.assertIn("--public-findings", msg)
        with self.assertRaises(pk.Refused):  # dry run asks for the same input
            pk.measure(FIX["release"], "findings")

    def test_working_file_given_as_public_file(self):
        self.assert_refused(
            FIX["release"] / "findings.sqlite", FIX["approvals"], "no builder marker"
        )

    def test_file_swapped_under_the_same_name(self):
        swapped = self.copy("public.sqlite", FIX["release"] / "findings.sqlite")
        self.assert_refused(swapped, FIX["approvals"], "no builder marker")

    def test_cli_refuses_with_exit_3(self):
        r = subprocess.run(
            [sys.executable, CLI, "package", "build", str(FIX["release"])]
            + ["--component", "findings", "--version", "1", "--unsigned"]
            + ["--out", str(self.tmp / "f.tar"), "--json"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertEqual(json.loads(r.stdout)["status"], "refused")
        self.assertFalse((self.tmp / "f.tar").exists())

    def test_release_export_blocks_findings_even_with_allow_unreleasable(self):
        from test_public_export import make_source, run

        src = make_source(self.tmp)
        shutil.copyfile(FIX["release"] / "findings.sqlite", src / "fixtures/db.sqlite")
        with zipfile.ZipFile(src / "fixtures/bundle.zip", "w") as z:
            z.write(FIX["db"], "inner/public.sqlite")  # even the public file
        r = run(src, self.tmp / "o", allow_unreleasable=True)
        self.assertEqual(r["status"], "blocked")
        hits = [f["path"] for f in r["findings"] if f["kind"] == "findings_database"]
        self.assertIn("fixtures/db.sqlite", hits)
        self.assertTrue(any(h.startswith("fixtures/bundle.zip!") for h in hits), hits)
        self.assertFalse((self.tmp / "o/tree").exists())


class TestApprovals(Base):
    def test_missing_list_and_unknown_version(self):
        self.assert_refused(FIX["db"], None, "never packaged")
        with self.assertRaises(pf.PublicFindingsError):
            pf.build(FIX["records"], None, FIX["release"], self.tmp / "x.sqlite")
        data = json.loads(FIX["approvals"].read_text())
        data["approved"][0]["rules_version"] = "public-findings-rules-99"
        bad = self.tmp / "a.json"
        bad.write_text(json.dumps(data))
        self.assert_refused(FIX["db"], bad, "unknown rules version")
        self.assertFalse((self.tmp / "x.sqlite").exists())

    def test_missing_decision(self):
        data = json.loads(FIX["approvals"].read_text())
        data["approved"] = data["approved"][1:]
        short = self.tmp / "a.json"
        short.write_text(json.dumps(data))
        self.assert_refused(FIX["db"], short, "no approval decision")
        self.assert_build_fails([record(1), record(2), record(3)], short, "no approval")

    def test_content_swapped_under_the_same_id(self):
        swapped = record(2, claim="Inna teza pod tym samym identyfikatorem.")
        self.assert_build_fails([record(1), swapped, record(3)], text="content differs")
        # The same swap inside a built file, hash column updated too.
        db = self.copy()
        rec = record(2, claim="Inna teza pod tym samym identyfikatorem.")
        self.rewrite(
            db,
            "UPDATE findings SET claim=?, content_sha256=? WHERE id=?",
            (rec["claim"], pf.content_sha256(rec), rec["id"]),
        )
        self.assert_refused(db, FIX["approvals"], "content differs")
        with self.assertRaises(pf.PublicFindingsError):
            pf.verify_db(db)  # meta.approvals_sha256 no longer matches the rows

    def test_binding_to_acts(self):
        data = json.loads(FIX["approvals"].read_text())
        data["approved"][0]["acts_release"]["units.sqlite"] = "0" * 64
        bad = self.tmp / "a.json"
        bad.write_text(json.dumps(data))
        msg = self.assert_refused(FIX["db"], bad)
        self.assertIn("another acts release", msg)

    def test_unknown_approval_key_is_refused(self):
        # Rules 3 bind id, content, rules and acts; a source revision (private
        # provenance, S04) or any other key is refused, never ignored.
        data = json.loads(FIX["approvals"].read_text())
        self.assertEqual(
            set(data["approved"][0]),
            {"id", "content_sha256", "rules_version", "acts_release", "review"},
        )
        for key, value in (("source_revision", REVISION), ("note", "x")):
            with self.subTest(key):
                data = json.loads(FIX["approvals"].read_text())
                data["approved"][1][key] = value
                bad = self.tmp / "a.json"
                bad.write_text(json.dumps(data))
                with self.assertRaises(pf.PublicFindingsError) as cm:
                    pf.load_approvals(bad)
                self.assertIn(f"unknown: {key}", str(cm.exception))
                self.assert_refused(FIX["db"], bad, f"unknown: {key}")

    def test_review_type_is_explicit_and_never_assumed_human(self):
        with self.assertRaises(pf.PublicFindingsError):
            pf.draft_approvals(FIX["records"], FIX["release"], "human", "x")
        data = json.loads(FIX["approvals"].read_text())  # private list keeps the type
        self.assertEqual({a["review"]["type"] for a in data["approved"]}, {"agent_editorial"})  # fmt: skip
        pf.verify_db(FIX["db"])


class TestClosedRecords(Base):
    def test_nested_json_with_court_material(self):
        cases = {
            "court quote": record(
                2, quotes=[{"text": f"{FAKE_COURT}, {FAKE_SIGNATURE}", "match": None}]
            ),
            "extra nested key": record(
                2,
                evidence=[
                    {"type": "interpretation", "detail": "x", "court": "zmyślony sąd"}
                ],
            ),
            "portal link": record(2, sources=[{"label": "x", "url": FAKE_PORTAL}]),
            "court in dates": record(
                2,
                dates={
                    "reported": [],
                    "analysed": "2026-12-16",
                    "law_as_of": "2026-12-15",
                    "source_checked": "2026-12-17",
                    "about": [{"date": "2020-01-01", "what": FAKE_COURT}],
                },
            ),
            "court evidence": record(2, verification_type="court_ruling"),
            "judgments key": record(2, judgments=[{"signature": FAKE_SIGNATURE}]),
            "path": record(2, detail="Zob. /home/" + "someone/results/d3.md:12"),
            "series reference": record(2, source_refs=["D9 #4"]),
            "source revision": record(2, source_revision=REVISION),
            "missing field": {
                k: v for k, v in record(2).items() if k != "how_to_verify"
            },
        }
        for name, bad in cases.items():
            with self.subTest(name):
                self.assert_build_fails([record(1), bad])

    def test_records_file_must_not_be_a_database(self):
        db = self.copy("records.jsonl", FIX["release"] / "findings.sqlite")
        with self.assertRaises(pf.PublicFindingsError) as cm:
            pf.build(db, FIX["approvals"], FIX["release"], self.tmp / "o.sqlite")
        self.assertIn("never an input", str(cm.exception))


class TestRulesV2(Base):
    """Rules 2: editorial classes, opaque IDs, editorial series, verified quotes and the
    relaxed (but still refusing) scanner."""

    def build_ok(self, records):
        rpath = write_records(self.tmp / "ok.jsonl", records)
        apath = write_approvals(self.tmp / "ok-a.json", rpath, FIX["release"])
        return pf.build(rpath, apath, FIX["release"], self.tmp / "ok.sqlite")

    def test_old_and_unknown_rules_are_refused(self):
        self.assertEqual(pf.RULES_VERSION, "public-findings-rules-3")
        for old in ("public-findings-rules-1", "public-findings-rules-2", "public-findings-rules-4"):  # fmt: skip
            self.assertIn("unknown rules version", pf.check_record(record(1), old)[0])
            data = json.loads(FIX["approvals"].read_text())
            data["approved"][0]["rules_version"] = old
            bad = self.tmp / "a.json"
            bad.write_text(json.dumps(data))
            self.assert_refused(FIX["db"], bad, "unknown rules version")

    def test_every_field_present_and_editorial_text_required(self):
        for field in ("consequence", "counter_argument", "how_to_verify", "claim"):
            with self.subTest(field):
                self.assert_build_fails([record(1, **{field: None})], text=field)
        nested = record(1)
        nested["quotes"] = [{"text": nested["quotes"][0]["text"], "match": "exact"}]
        self.assert_build_fails([nested], text="unit_ids: missing")
        self.assert_build_fails([record(1, caveats=[])], text="limit of the evidence")

    def test_class_two_is_a_hypothesis_with_readings(self):
        self.build_ok([hypothesis(1), record(2)])
        for bad, text in (
            (hypothesis(1, alternative_readings=["Jedno odczytanie."]), "two different readings"),
            (hypothesis(1, alternative_readings=["Jedno odczytanie.", "jedno odczytanie. "]),
             "two different readings"),
            (hypothesis(1, counter_argument=""), "counter_argument"),
            (hypothesis(1, verification_type="text_comparison",
                        evidence=[]), "interpretation"),
            (record(1, verification_type="interpretation"), "class 2"),
            (record(1, editorial_class="private_review"), "not allowed"),
        ):  # fmt: skip
            with self.subTest(text):
                self.assert_build_fails([bad], text=text)

    def test_editorial_series_hides_the_upstream_item(self):
        # Series, source references and the discovery method exist in internal records
        # only (rules 2, check_internal); a public record carrying any of them is refused
        # before anything else (S04).
        eok = internal(1, series=pf.EDITORIAL, discovery_method="case_law_analysis")
        self.assertEqual(pf.check_internal(eok), [])
        self.assertEqual(pf.check_internal(internal(1)), [])
        ok, _ = pf.to_public(eok, "2026-12-17")
        self.build_ok([ok])
        for bad, text in (
            ({**eok, "dates": {**eok["dates"], "reported": ["2026-12-01"]}}, "report date"),
            (internal(1, series="D6", discovery_method="case_law_analysis"), "editorial"),
            ({**eok, "source_ref": "D6 #7", "source_refs": ["D6 #7"]}, "no source reference"),
            ({**eok, "also_in": ["D6"]}, "no source reference"),
            (internal(1, source_ref="#7"), "does not name a series"),
            (internal(1, series="D5", source_ref="D3 #1", source_refs=["D3 #1"]), "another series"),
        ):  # fmt: skip
            with self.subTest(text):
                self.assertIn(text, " ".join(pf.check_internal(bad)))
        for field in PROVENANCE:
            with self.subTest(field):
                bad = {**record(1), field: internal(1)[field]}
                found = pf.check_record(bad)
                self.assertEqual(len(found), 1)
                self.assertIn(f"internal field(s) {field}", found[0])
                self.assertIn("convert with to_public", found[0])
                self.assert_build_fails([bad], text="convert with to_public")

    def test_ids_computable_from_series_and_number_are_refused(self):
        from tools import findings, findings_inventory

        self.assertEqual(pf.INVENTORY_KEY_SALT, findings_inventory.KEY_SALT)
        derived = findings.finding_id("D6", "D6|7")
        self.assert_build_fails([record(1, id=derived)], text="random id")
        cand = findings_inventory.candidate_key("D9|3").removeprefix("cand-")
        self.assert_build_fails([record(1, id="fd-" + cand)], text="random id")

    def approve_as_is(self, records):
        """An approval list that covers these exact records without any text check (as
        a careless reviewer might write it): the builder must still refuse them."""
        acts = pf.acts_of(FIX["release"])
        review = {"type": "agent_editorial", "by": "t", "at": "2026-12-16"}
        data = {"schema": pf.APPROVALS_SCHEMA, "approved": [
            {"id": r["id"], "content_sha256": pf.content_sha256(r),
             "rules_version": pf.RULES_VERSION,
             "acts_release": acts, "review": review} for r in records]}  # fmt: skip
        path = self.tmp / "as-is.json"
        path.write_text(json.dumps(data))
        return path

    def test_quotes_must_be_verified_statutory_text(self):
        far = {"eli": "DU/1999/1", "provision": None, "label": None, "unit_ids": []}
        cases = {
            "invented quote": (record(1, quotes=[{"text": "Sędzia sportowy nie korzysta z ochrony.",
                                                 "match": "normalized", "unit_ids": []}],
                                      quote_match="normalized"), "not found verbatim"),
            "exact claimed, only normalised": (record(1, quotes=[{
                "text": "Sędzia  sportowy korzysta z ochrony prawnej.", "match": "exact",
                "unit_ids": []}]), "only after normalisation"),
            "unit not holding it": (record(1, quotes=[{
                "text": "Sędzia sportowy korzysta z ochrony prawnej.", "match": "exact",
                "unit_ids": ["DU/2010/857:art-38a:1"]}]), "not in the units it names"),
            "quoted span in prose": (record(1, detail=f"Ustawa stanowi: „{FAKE_COURT} orzeka”."),
                                     "quoted text not found"),
            "act not in release": (record(1, provisions=[*record(1)["provisions"], far],
                acts_checked=[*record(1)["acts_checked"],
                              {"eli": "DU/1999/1", "wording": "x", "version_category": None}],
                sources=[*record(1)["sources"],
                         {"label": "x", "url": "https://eli.gov.pl/eli/DU/1999/1/ogl"}]),
                "not in the acts release"),
            "unknown unit": (record(1, unit_id="DU/2010/857:art-99"), "unit_id is not a unit"),
        }  # fmt: skip
        for name, (bad, text) in cases.items():
            with self.subTest(name):
                self.assertEqual(pf.check_record(bad), [])  # shape is fine
                self.assertIn(text, " ".join(pf.verify_text([bad], FIX["release"])))
                self.assert_build_fails([bad], self.approve_as_is([bad]), text)
        soft = record(
            1,
            quotes=[{"text": "Sędzia  sportowy korzysta\nz ochrony prawnej.",
                     "match": "normalized", "unit_ids": ["DU/2010/857:art-38a:2"]}],
            quote_match="normalized",
            detail="Ustawa „o sporcie” w art. 38a mówi: „Sędzia sportowy korzysta z ochrony prawnej”.",
        )  # fmt: skip
        self.build_ok([soft])
        rpath = write_records(self.tmp / "d.jsonl", [cases["invented quote"][0]])
        with self.assertRaises(pf.PublicFindingsError) as cm:  # draft refuses as well
            pf.draft_approvals(rpath, FIX["release"], "agent_editorial", "t")
        self.assertIn("not found verbatim", str(cm.exception))

    def test_scanner_relaxed_for_legal_sources_only(self):
        allowed = (
            "Uzasadnienie projektu ustawy nie wyjaśnia tej zmiany.",
            (
                "Przepis utracił moc na podstawie wyroku Trybunału Konstytucyjnego "
                "ogłoszonego w Dz. U. 2015 poz. 1234 (DU/2015/1234)."
            ),
            "Metoda odkrycia: analiza orzecznictwa; problem odtworzono z tekstu ustawy.",
            "Ustawa o Sądzie Najwyższym zawiera podobny przepis.",
            "Sąd właściwy ustala to z urzędu.",
            "Podmiotem jest spółka S.A. ogłaszająca w M.P. komunikat.",
        )
        for text in allowed:
            with self.subTest(text):
                self.assertEqual(pf.markers(text), [])
        refused = {
            "Trybunał Konstytucyjny uznał przepis za wadliwy.": "tribunal_without_address",
            "Wyrok w tej sprawie zapadł później.": "judgment_word",
            f"Tak orzekł {FAKE_COURT}.": "court_name",
            "Rozstrzygał sąd rejonowy w Zmyślonowie.": "court_with_place",
            "Sprawa o sygn. akt nieznanej.": "judgment_word",
            "Postanowieniem z dnia 3 marca 2021 r. oddalono wniosek.": "case_date",
            "Powód domagał się zapłaty.": "party",
            "Pracownik J.K. był kierowcą.": "initials",
            "Uzasadnienie wyroku nie odnosi się do tego.": "legislative_material_only",
            "Zob. bazę CBOSA.": "judgment_source",
            f"Zob. {FAKE_PORTAL}": "judgment_source",
            f"Zob. {FAKE_SIGNATURE}": "signature",
            "Wyrok TK z dnia 1 lipca 2015 r. (Dz. U. 2015 poz. 1234).": "case_date",
        }
        for text, marker in refused.items():
            with self.subTest(text):
                self.assertIn(marker, pf.markers(text))
        # Quoted spans leave the prose rules to the verbatim check, never the hard ones.
        self.assertEqual(pf.markers(f"Ustawa stanowi: „{FAKE_COURT} rozpoznaje”."), [])
        self.assertIn("signature", pf.markers(f"Zob. „{FAKE_SIGNATURE}”."))
        for name in ("signature", "judgment_source"):
            self.assertIn(name, pf.hard_markers(f"{FAKE_SIGNATURE} {FAKE_PORTAL}"))


class TestLicenceMeta(Base):
    """Licence and attribution of the published write-ups (tools/project.json)."""

    def meta(self, db):
        with closing(pk.ro(db)) as c:
            return dict(c.execute("SELECT key, value FROM meta").fetchall())

    def test_build_records_configured_licence_and_attribution(self):
        from tools import findings, project

        lic = project.data_licence(project.load())
        meta = self.meta(FIX["db"])
        self.assertEqual(json.loads(meta["licence"])["licence_id"], lic["licence_id"])
        self.assertEqual(meta["attribution"], lic["attribution"])
        got = findings.get_finding(FIX["db"], record(1)["id"])
        self.assertEqual(got["attribution"], lic["attribution"])

    def test_verify_checks_shape_not_todays_values(self):
        renamed = self.copy("renamed.sqlite")
        line = "Inna Nazwa, Ktoś Inny, https://example.org/someone/else, CC BY 4.0"
        self.rewrite(
            renamed, "UPDATE meta SET value=? WHERE key='attribution'", (line,)
        )
        self.rewrite(renamed, "VACUUM")
        pf.verify_db(renamed)  # a later rename does not invalidate older files
        for key, value in (
            ("attribution", "Zob. " + FAKE_PORTAL),
            (
                "attribution",
                "x, someone@example.org, https://example.org/a/b, CC BY 4.0",
            ),
            ("licence", '{"licence_id": "CC-BY-4.0"}'),
        ):
            with self.subTest(key=key, value=value):
                bad = self.copy("bad.sqlite")
                self.rewrite(bad, "UPDATE meta SET value=? WHERE key=?", (value, key))
                self.rewrite(bad, "VACUUM")
                with self.assertRaises(pf.PublicFindingsError) as cm:
                    pf.verify_db(bad)
                self.assertIn(f"meta.{key}", str(cm.exception))
        missing = self.copy("missing.sqlite")
        self.rewrite(missing, "DELETE FROM meta WHERE key='licence'")
        self.rewrite(missing, "VACUUM")
        with self.assertRaises(pf.PublicFindingsError):
            pf.verify_db(missing)

    def test_author_and_address_refused_in_records(self):
        from tools import project

        cfg = project.load()
        for text in (f"Opracował {cfg['author']}.", f"Zob. {cfg['repository_url']}"):
            with self.subTest(text):
                self.assertIn("project_identity", pf.markers(text))
                self.assert_build_fails([record(1, detail=text)])


class TestTamperedFile(Base):
    def test_side_tables_and_marker_in_history(self):
        db = self.copy()
        self.rewrite(db, "CREATE TABLE history(finding_id TEXT, before TEXT)")
        self.rewrite(
            db,
            "INSERT INTO history VALUES(?,?)",
            ("fd-0000000000000001", FAKE_SIGNATURE),
        )
        self.assert_refused(db, FIX["approvals"], "closed set")
        db2 = self.copy("c2.sqlite")
        self.rewrite(db2, "INSERT INTO meta VALUES('history', ?)", (FAKE_COURT,))
        self.assert_refused(db2, FIX["approvals"], "meta keys")
        db3 = self.copy("c3.sqlite")
        self.rewrite(db3, "ALTER TABLE findings ADD COLUMN judgments TEXT")
        self.assert_refused(db3, FIX["approvals"], "closed set")

    def test_dropped_table_leaves_no_trace(self):
        db = self.copy()
        with closing(sqlite3.connect(db)) as c:
            c.execute("CREATE TABLE scratch(x TEXT)")
            c.executemany(
                "INSERT INTO scratch VALUES(?)", [(FAKE_SIGNATURE * 40,)] * 50
            )
            c.commit()
            c.execute("DROP TABLE scratch")
            c.commit()
        msg = self.assert_refused(db, FIX["approvals"])
        self.assertTrue("free pages" in msg or "raw file bytes" in msg, msg)

    def test_rewritten_nested_json_is_revalidated(self):
        # A consistent forgery (row hash and meta digest recomputed) still fails the rules.
        db = self.copy()
        rec = record(2, quotes=[{"text": "x", "court": FAKE_COURT}])
        digest = pf.content_sha256(rec)
        with closing(sqlite3.connect(db)) as c:
            c.execute(
                "UPDATE findings SET quotes=?, content_sha256=? WHERE id=?",
                (pf.canonical(rec["quotes"]), digest, rec["id"]),
            )
            rows = c.execute("SELECT id, content_sha256 FROM findings")
            c.execute(
                "UPDATE meta SET value=? WHERE key='approvals_sha256'",
                (pf.approvals_digest([list(r) for r in rows]),),
            )
            c.commit()
        with self.assertRaises(pf.PublicFindingsError) as cm:
            pf.verify_db(db)
        self.assertIn("outside the public set", str(cm.exception))

    def test_wal_and_sidecars(self):
        db = self.copy()
        (self.tmp / "copy.sqlite-wal").write_bytes(b"")
        self.assert_refused(db, FIX["approvals"], "-wal")
        db2 = self.copy("w.sqlite")
        with closing(sqlite3.connect(db2)) as c:
            c.execute("PRAGMA journal_mode=WAL")
        for side in ("-wal", "-shm"):
            Path(str(db2) + side).unlink(missing_ok=True)
        self.assert_refused(db2, FIX["approvals"], "journal mode")

    def test_other_public_file_with_this_approval_list(self):
        other, _, _ = make_public(
            self.tmp / "other", FIX["release"], [record(1), record(9)]
        )
        self.assert_refused(other, FIX["approvals"], "no approval decision")


class TestArchiveAndInstall(Base):
    def target(self):
        target = self.tmp / "dane"
        pk.install(FIX["acts"], target, FIX["trust"])
        return target

    def active(self, target):
        return pipeline.active(target / "releases" / "ACTIVE")

    def test_package_holds_the_public_file_only(self):
        path = self.package()
        with tarfile.open(path) as tar:
            names = tar.getnames()
            manifest = json.loads(tar.extractfile(pk.MANIFEST).read())
        # The payload is exactly the public file; beside the manifest only the signed
        # licence notices (P05), never data.
        notices = sorted(n["path"] for n in manifest["notices"])
        self.assertEqual(
            notices,
            ["LICENSES/NOTICE", "LICENSES/SOURCES.md", "LICENSES/findings.md"],
        )
        self.assertEqual(
            sorted(names),
            sorted([pk.MANIFEST, pk.SIGNATURE, "payload/findings.sqlite", *notices]),
        )
        self.assertEqual(manifest["compat"]["public_findings"]["records"], 3)
        self.assertEqual(manifest["files"][0]["sha256"], pk.sha_file(FIX["db"]))

    def test_extra_file_or_sidecar_in_the_payload_is_refused(self):
        out = self.tmp / "pkgdir"
        pk.build(
            FIX["release"],
            "findings",
            out,
            "1",
            sign_key=FIX["key_pem"],
            fmt="dir",
            findings=FIX["db"],
            approvals=FIX["approvals"],
        )
        side = out / pk.PAYLOAD / "findings.sqlite-wal"
        side.write_bytes(FAKE_SIGNATURE.encode())
        manifest = json.loads((out / pk.MANIFEST).read_text())
        manifest["files"].append(
            {"path": "findings.sqlite-wal", "size": side.stat().st_size,
             "sha256": pk.sha_file(side)}
        )  # fmt: skip
        for k in ("bytes", "shipped_bytes"):
            manifest["totals"][k] += side.stat().st_size
        manifest["totals"]["files"] += 1
        data = (json.dumps(manifest, indent=1) + "\n").encode()
        (out / pk.MANIFEST).write_bytes(data)
        (out / pk.SIGNATURE).write_bytes(pk.sign(data, FIX["key"]))
        target = self.target()
        before = self.active(target)
        with self.assertRaises(pk.Refused) as cm:
            pk.install(out, target, FIX["trust"])
        self.assertIn("findings.sqlite only", str(cm.exception))
        self.assertEqual(self.active(target), before)

    def test_build_install_and_read_every_approved_record(self):
        from tools.explorer import Explorer

        target = self.target()
        report = pk.install(self.package(), target, FIX["trust"])
        self.assertTrue(report["activated"], report)
        release = self.active(target)
        app = Explorer(release)
        records = [json.loads(x) for x in FIX["records"].read_text().splitlines()]
        listed = app.findings(limit=50)
        self.assertEqual(
            [r["id"] for r in listed["results"]], [r["id"] for r in records]
        )
        self.assertTrue(listed["summary"]["available"])
        for rec in records:
            got = app.finding(rec["id"])
            for k in ("title", "claim", "detail", "quotes", "sources", "evidence"):
                self.assertEqual(got[k], rec[k], k)
            self.assertEqual(got["public_label"], pf.LABEL)
            self.assertNotIn("review_type", got)
            self.assertEqual((got["history"], got["occurrences"]), ([], []))
        linked = app.findings(unit=FRAGMENT)  # acts only: no identity.sqlite
        self.assertEqual([r["link"] for r in linked["results"]], ["direct"] * 3)
        r = subprocess.run(
            [
                sys.executable,
                CLI,
                "--release",
                str(release),
                "finding",
                records[0]["id"],
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(records[0]["title"], r.stdout)
        # Delta of an unchanged file: carried from the installed version, checked again.
        delta = self.package(
            name="findings-2.tar", version="2", base=self.tmp / "out/findings-1.tar",
            created="2099-01-01T00:00:00Z",
        )  # fmt: skip
        report = pk.install(delta, target, FIX["trust"])
        self.assertEqual(report["linked_files"], 1)

    def test_update_from_an_old_uncleaned_database(self):
        target = self.target()
        working = FIX["release"] / "findings.sqlite"
        fake = {"schema": pf.SCHEMA, "rules_version": pf.RULES_VERSION, "records": 1,
                "approvals_sha256": "0" * 64, "acts": {}, "ids": []}  # fmt: skip
        # An install made by an older Lexscope: the working file went into the store.
        with (
            patch.object(pf, "verify_db", return_value=fake),
            patch.object(pf, "staged_problems", return_value=[]),
        ):
            old = self.package(
                db=working, name="old.tar", created="2026-01-01T00:00:00Z"
            )
            pk.install(old, target, FIX["trust"])
        old_release = self.active(target)
        self.assertEqual(
            pk.sha_file(old_release / "findings.sqlite"), pk.sha_file(working)
        )
        (old_release / "findings-checks.sqlite").write_bytes(b"old checks")
        report = pk.install(self.package(), target, FIX["trust"])
        new = self.active(target)
        self.assertNotEqual(new, old_release, report)
        self.assertEqual(pk.sha_file(new / "findings.sqlite"), pk.sha_file(FIX["db"]))
        self.assertFalse((new / "findings-checks.sqlite").exists())
        pf.verify_db(new / "findings.sqlite")
        from tools.explorer import Explorer

        rows = Explorer(new).findings(limit=50)["results"]
        self.assertTrue(rows)
        self.assertFalse([r for r in rows if "series" in r])  # S04: no series at all

    def test_old_working_findings_dropped_when_acts_are_reinstalled(self):
        target = self.target()
        fake = {"schema": pf.SCHEMA, "rules_version": pf.RULES_VERSION, "records": 1,
                "approvals_sha256": "0" * 64, "acts": {}, "ids": []}  # fmt: skip
        with (
            patch.object(pf, "verify_db", return_value=fake),
            patch.object(pf, "staged_problems", return_value=[]),
        ):
            old = self.package(db=FIX["release"] / "findings.sqlite", name="old.tar")
        # An older installer kept no public marker in the manifest.
        out = self.tmp / "olddir"
        with tarfile.open(old) as tar:
            tar.extractall(out, filter="data")
        manifest = json.loads((out / pk.MANIFEST).read_text())
        del manifest["compat"]["public_findings"]
        data = (json.dumps(manifest, indent=1) + "\n").encode()
        (out / pk.MANIFEST).write_bytes(data)
        (out / pk.SIGNATURE).write_bytes(pk.sign(data, FIX["key"]))
        with self.assertRaises(pk.Refused):  # refused by today's install check
            pk.install(out, target, FIX["trust"])
        # Without that check (an older installer) it is stored but never composed.
        with (
            patch.object(pf, "staged_problems", return_value=[]),
            self.assertRaises(pk.Refused),
        ):
            pk.install(out, target, FIX["trust"])
        stored = pk.installed_versions(target, "findings")
        self.assertEqual(len(stored), 1)  # it reached the store in this simulation
        rec = next(iter(stored.values()))
        current = self.active(target)
        chosen = dict(pk.composition(current))
        chosen["findings"] = {
            "version": "1",
            "manifest_sha256": rec["manifest_sha256"],
            "created": rec["manifest"]["created"],
            "dir": Path(rec["dir"]).relative_to(target).as_posix(),
        }
        with self.assertRaises(pk.Refused):
            pk.compose(target, chosen, name="pkg-old")
        # Composed by hand as an old version would have done; acts reinstall drops it.
        old_release = target / "releases" / "pkg-old"
        shutil.copytree(current, old_release, copy_function=shutil.copyfile)
        shutil.copyfile(Path(rec["dir"]) / "payload/findings.sqlite", old_release / "findings.sqlite")  # fmt: skip
        (old_release / pk.COMPOSED).write_text(
            json.dumps({"schema": "lexscope-composed-1", "components": chosen})
        )
        pipeline.write_marker(target / "releases/ACTIVE", old_release, "test", current)
        report = pk.install(FIX["acts"], target, FIX["trust"])
        self.assertIn("findings", report["dropped"])
        self.assertFalse((self.active(target) / "findings.sqlite").exists())


class TestOneLabel(Base):
    """S03: every public record carries one label, "Wykryte przez AI", with the shared
    information; internal statuses and review decisions never leave the private side."""

    PRIVATE = ("status", "status_label", "source_status", "source_status_label",
               "review_type", "review_label", "review", "review_labels",
               "status_labels", "statuses",
               # S04: series and discovery method are provenance of the private research
               "series", "series_label", "series_labels", "discovery_method",
               "discovery_label", "discovery_labels", "discovery_methods")  # fmt: skip
    VALUES = ("confirmed", "needs_review", "observation", "disputed", "agent_editorial")

    def release_with_public_file(self):
        """A copy of the synthetic release whose findings.sqlite is the public file."""
        release = self.tmp / "release"
        shutil.copytree(FIX["release"], release, ignore=shutil.ignore_patterns("findings*.sqlite"))  # fmt: skip
        shutil.copyfile(FIX["db"], release / "findings.sqlite")
        return release

    def assert_no_private(self, obj, where):
        def walk(x, path):
            if isinstance(x, dict):
                for k, v in x.items():
                    self.assertNotIn(k, self.PRIVATE, f"{where}: {path}.{k}")
                    walk(v, f"{path}.{k}")
            elif isinstance(x, list):
                for i, v in enumerate(x):
                    walk(v, f"{path}[{i}]")
            elif isinstance(x, str):
                self.assertNotIn(x, self.VALUES, f"{where}: {path}")

        walk(obj, "")

    def test_constants_and_reader_agree(self):
        from tools import findings

        self.assertEqual(pf.LABEL, "Wykryte przez AI")
        self.assertEqual(
            pf.DISCLAIMER,
            "Znaleziska pochodzą z automatycznej analizy. Nie przeszły niezależnej "
            "weryfikacji prawniczej. Mogą zawierać błędy lub pomijać istotny kontekst.",
        )
        self.assertEqual((findings.PUBLIC_LABEL, findings.PUBLIC_DISCLAIMER), (pf.LABEL, pf.DISCLAIMER))  # fmt: skip
        for text in (pf.NOTE, findings.LEAN_NOTE, findings.HYPOTHESIS_LEAN["outside"]):
            self.assertNotRegex(text, r"(?i)potwierdzon\w* (?:wad|błęd)|zweryfikowan\w* przez człowieka")  # fmt: skip

    def test_public_sqlite_has_no_status_or_review_anywhere(self):
        db = FIX["db"]
        with closing(pk.ro(db)) as c:
            sql = " ".join(r[0] for r in c.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL"))  # fmt: skip
            cols = [r[1] for r in c.execute("PRAGMA table_info(findings)")]
            meta = dict(c.execute("SELECT key, value FROM meta"))
            c.row_factory = sqlite3.Row
            rows = [dict(r) for r in c.execute("SELECT * FROM findings")]
        for word in ("status", "review"):
            self.assertNotIn(word, sql)
            self.assertFalse([k for k in meta if word in k], meta.keys())
            self.assertFalse([k for k in cols if word in k], cols)
        self.assertEqual((meta["label"], meta["disclaimer"]), (pf.LABEL, pf.DISCLAIMER))
        summary = json.loads(meta["summary"])
        self.assert_no_private(summary, "meta.summary")
        for k, v in meta.items():
            for value in self.VALUES:
                self.assertNotIn(value, v, f"meta.{k}")
        for row in rows:
            decoded = {k: json.loads(v) if k in pf.JSON_COLUMNS else v for k, v in row.items()}  # fmt: skip
            self.assert_no_private(decoded, row["id"])
            self.assertNotIn("source_checked", row["id"])
            self.assertIn("source_checked", decoded["dates"])
        raw = db.read_bytes()
        for marker in (b"status", b"review_type", b"agent_editorial", b"needs_review"):
            self.assertNotIn(marker, raw)

    def test_cli_and_mcp_show_one_label_and_the_disclaimer(self):
        import asyncio

        from tools import mcp_tools
        from tools.explorer import Explorer

        release = self.release_with_public_file()
        rid = record(1)["id"]

        def cli(*args):
            r = subprocess.run([sys.executable, CLI, "--release", str(release), *args],
                               capture_output=True, text=True, check=False, timeout=60)  # fmt: skip
            self.assertEqual(r.returncode, 0, r.stderr)
            return json.loads(r.stdout)

        listed = cli("findings")
        got = cli("finding", rid)
        server = mcp_tools.build_server(release / "acts.sqlite", app=Explorer(release))

        async def call(name, **args):
            res = await server.call_tool(name, args)
            self.assertFalse(res.isError, res.content)
            return res.structuredContent

        mlisted = asyncio.run(call("list_findings"))
        mgot = asyncio.run(call("get_finding", finding_id=rid))
        for where, lst in (("cli findings", listed), ("mcp list_findings", mlisted)):
            self.assertEqual(lst["total"], 3, where)
            self.assertEqual((lst["label"], lst["disclaimer"]), (pf.LABEL, pf.DISCLAIMER), where)  # fmt: skip
            self.assertEqual(lst["summary"]["label"], pf.LABEL, where)
            self.assertEqual(lst["summary"]["disclaimer"], pf.DISCLAIMER, where)
            self.assertNotIn("status", lst["facets"], where)
            self.assertEqual({r["public_label"] for r in lst["results"]}, {pf.LABEL}, where)  # fmt: skip
            self.assert_no_private(lst, where)
        for where, one in (("cli finding", got), ("mcp get_finding", mgot)):
            self.assertEqual(one["public_label"], pf.LABEL, where)
            self.assertEqual(one["disclaimer"], pf.DISCLAIMER, where)
            self.assertEqual(one["model"]["assessment"]["label"], pf.LABEL, where)
            self.assertFalse(one["model"]["evidence_type"]["proves_legal_error"])
            self.assertIn(
                "nie potwierdza wady prawnej", one["model"]["lean_scope"]["note"]
            )
            dates = one["dates"]
            self.assertEqual((dates["analysed"], dates["law_as_of"], dates["source_checked"]),
                             ("2026-12-16", "2026-12-15", "2026-12-17"), where)  # fmt: skip
            for k in ("counter_argument", "alternative_readings", "caveats", "how_to_verify",
                      "verification_type", "evidence"):  # fmt: skip
                self.assertIn(k, one, where)
            # release_units[].status is the unit's state in this release, not a finding
            # status: checked apart.
            units = one.pop("release_units")
            self.assertEqual({u["status"] for u in units}, {"current"})
            for u in one.get("ambiguous", []):
                u.pop("status", None)
            self.assert_no_private(one, where)
        summary = Explorer(release).findings_summary()
        self.assertNotIn("withdrawn", summary)
        # The status filter is gone from the CLI and MCP; the shared function refuses it.
        r = subprocess.run([sys.executable, CLI, "--release", str(release), "findings",
                            "--status", "confirmed"], capture_output=True, text=True,
                           check=False, timeout=60)  # fmt: skip
        self.assertNotEqual(r.returncode, 0)
        with self.assertRaises(ValueError):
            Explorer(release).findings(status="confirmed")
        tool = next(t for t in asyncio.run(server.list_tools()) if t.name == "list_findings")  # fmt: skip
        self.assertNotIn("status", tool.inputSchema["properties"])
        self.assertNotIn("series", tool.inputSchema["properties"])  # S04
        for t in asyncio.run(server.list_tools()):
            if "finding" in t.name:
                for word in ("review_type", "needs_review", "confirmed", "status=",
                             "series", "discovery"):  # fmt: skip
                    self.assertNotIn(word, t.description or "", t.name)

    def test_rules_two_file_records_and_approvals_are_refused(self):
        # A file whose meta names rules 2 (consistent otherwise) is refused on read.
        db = self.copy()
        self.rewrite(db, "UPDATE meta SET value='public-findings-rules-2' WHERE key='rules_version'")  # fmt: skip
        with self.assertRaises(pf.PublicFindingsError) as cm:
            pf.verify_db(db)
        self.assertIn("unknown rules version", str(cm.exception))
        self.assert_refused(db, FIX["approvals"], "unknown rules version")
        # Old page-level versions too: 1 (status and review_type columns), 2 (series and
        # discovery_method columns, S04).
        self.assertEqual(pf.USER_VERSION, 3)
        for old in (1, 2):
            db2 = self.copy(f"v{old}.sqlite")
            self.rewrite(db2, f"PRAGMA user_version={old}")
            with self.assertRaises(pf.PublicFindingsError) as cm:
                pf.verify_db(db2)
            self.assertIn("user_version", str(cm.exception))
        # Internal records (with status, without source_checked) are never built.
        msg = self.assert_build_fails([internal(1), internal(2)])
        self.assertIn("convert with to_public", msg)
        with self.assertRaises(pf.PublicFindingsError):
            pf.draft_approvals(write_records(self.tmp / "i.jsonl", [internal(1)]),
                               FIX["release"], "agent_editorial", "t")  # fmt: skip
        self.assertIn("unknown rules version", pf.check_record(record(1), pf.INTERNAL_RULES)[0])  # fmt: skip
        # Approvals under rules 2 are refused.
        data = json.loads(FIX["approvals"].read_text())
        data["approved"][0]["rules_version"] = pf.INTERNAL_RULES
        bad = self.tmp / "a2.json"
        bad.write_text(json.dumps(data))
        with self.assertRaises(pf.PublicFindingsError):
            pf.load_approvals(bad)

    def test_to_public(self):
        src = internal(1, status="needs_review")
        before = json.loads(json.dumps(src))
        self.assertEqual(pf.check_internal(src), [])
        self.assertTrue(pf.check_record(src))  # not publishable as such
        public, private = pf.to_public(src, "2026-12-17")
        self.assertEqual(src, before)  # pure
        self.assertEqual(public, record(1))
        self.assertEqual(private, {
            "id": src["id"], "status": "needs_review", "series": "D3", "also_in": [],
            "source_ref": "D3 #1", "source_refs": ["D3 #1"], "source_revision": REVISION,
            "discovery_method": "text_comparison",
        })  # fmt: skip
        for k in PROVENANCE:
            self.assertNotIn(k, public)
        self.assertEqual(pf.check_record(public), [])
        self.assertNotIn("status", public)
        self.assertEqual(public["dates"]["analysed"], src["dates"]["analysed"])
        for bad in ("17.12.2026", None, ""):
            with self.assertRaises(pf.PublicFindingsError):
                pf.to_public(src, bad)
        with self.assertRaises(pf.PublicFindingsError):  # already public
            pf.to_public(public, "2026-12-17")
        # Internal rules keep the status safeguard of class 2.
        hyp = internal(2, status="confirmed", **{
            k: v for k, v in hypothesis(2).items()
            if k in ("editorial_class", "discovery_method", "verification_type", "evidence", "alternative_readings")
        })  # fmt: skip
        self.assertIn("never confirmed", " ".join(pf.check_internal(hyp)))
        pub, _ = pf.to_public({**hyp, "status": "needs_review"}, "2026-12-17")
        self.assertEqual(pf.check_record(pub), [])

    def test_public_file_carries_no_source_provenance(self):
        # S04: series numbers of private reports and revisions of private sources stay
        # private; neither the column names nor the values reach the file's bytes.
        revision = "private-reports@" + "4711abc"
        internals = [
            internal(1, source_ref="D3 #4711", source_refs=["D3 #4711", "D3 #4712 (D07)"],
                     also_in=["D6"], source_revision=revision),
            internal(3, series="D5", source_ref="D5 #9913", source_refs=["D5 #9913"],
                     source_revision=revision),
        ]  # fmt: skip
        for rec in internals:
            self.assertEqual(pf.check_internal(rec), [])
        pairs = [pf.to_public(r, "2026-12-17") for r in internals]
        for (pub, priv), src in zip(pairs, internals, strict=True):
            for k in PROVENANCE:
                self.assertNotIn(k, pub)
                self.assertEqual(priv[k], src[k])
        rpath = write_records(self.tmp / "p.jsonl", [pub for pub, _ in pairs])
        apath = write_approvals(self.tmp / "p-a.json", rpath, FIX["release"])
        self.assertNotIn("source_revision", apath.read_text())
        db = self.tmp / "p.sqlite"
        pf.build(rpath, apath, FIX["release"], db)
        pf.verify_db(db, pf.load_approvals(apath), pf.acts_of(FIX["release"]), FIX["release"])  # fmt: skip
        raw = db.read_bytes()
        for value in ("#4711", "#4712", "D07", "#9913", revision, "4711abc",
                      "also_in", "source_ref", "source_revision"):  # fmt: skip
            self.assertNotIn(value.encode(), raw, value)
        with closing(pk.ro(db)) as c:
            cols = {r[1] for r in c.execute("PRAGMA table_info(findings)")}
        self.assertFalse(cols & set(PROVENANCE))
        # The reader shows no provenance for a public file (no key, no empty value).
        release = self.tmp / "release"
        shutil.copytree(FIX["release"], release, ignore=shutil.ignore_patterns("findings*.sqlite"))  # fmt: skip
        shutil.copyfile(db, release / "findings.sqlite")
        from tools import findings

        got = findings.get_finding(release / "findings.sqlite", internals[0]["id"])
        self.assertNotIn("source_refs", got["model"]["observation"])
        self.assertNotIn("source_revision", got["model"]["source"])
        self.assertNotIn("4711", json.dumps(got, ensure_ascii=False))

    def test_public_file_carries_no_series_or_discovery_method(self):
        # S04: series "editorial" groups exactly the items derived from court material
        # and "case_law_analysis" names it; both stay in the private fields.
        import asyncio

        from tools import findings, mcp_tools
        from tools.explorer import Explorer

        internals = [
            internal(1, series=pf.EDITORIAL, discovery_method="case_law_analysis"),
            internal(2, series=pf.EDITORIAL, discovery_method="case_law_analysis"),
        ]
        pairs = [pf.to_public(r, "2026-12-17") for r in internals]
        for (pub, priv), src in zip(pairs, internals, strict=True):
            self.assertEqual(pf.check_record(pub), [])
            self.assertNotIn("series", pub)
            self.assertNotIn("discovery_method", pub)
            self.assertEqual((priv["series"], priv["discovery_method"]),
                             (src["series"], src["discovery_method"]))  # fmt: skip
        rpath = write_records(self.tmp / "e.jsonl", [pub for pub, _ in pairs])
        apath = write_approvals(self.tmp / "e-a.json", rpath, FIX["release"])
        db = self.tmp / "e.sqlite"
        pf.build(rpath, apath, FIX["release"], db)
        raw = db.read_bytes()
        for value in (b"series", b"discovery", b"case_law", b"Analiza orzecznictwa",
                      b'"editorial"'):  # fmt: skip
            self.assertNotIn(value, raw, value)
        with closing(pk.ro(db)) as c:
            self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], 3)
            cols = {r[1] for r in c.execute("PRAGMA table_info(findings)")}
            index = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='index'")}  # fmt: skip
            cells = {v for row in c.execute("SELECT * FROM findings") for v in row}
            summary = json.loads(c.execute("SELECT value FROM meta WHERE key='summary'").fetchone()[0])  # fmt: skip
        self.assertFalse(cols & {"series", "discovery_method"})
        self.assertIn("f_type", index)
        self.assertNotIn("f_series", index)
        self.assertNotIn(pf.EDITORIAL, cells)
        self.assertFalse({"series", "discovery_methods"} & set(summary))
        # The readers: list, facets, summary, one finding, MCP.
        release = self.tmp / "release"
        shutil.copytree(FIX["release"], release, ignore=shutil.ignore_patterns("findings*.sqlite"))  # fmt: skip
        shutil.copyfile(db, release / "findings.sqlite")
        app = Explorer(release)
        server = mcp_tools.build_server(release / "acts.sqlite", app=app)
        rid = internals[0]["id"]

        async def call(name, **args):
            res = await server.call_tool(name, args)
            self.assertFalse(res.isError, res.content)
            return res.structuredContent

        outputs = {
            "list": app.findings(limit=50),
            "summary": findings.summary(release),
            "facets": findings.facets(release / "findings.sqlite"),
            "finding": app.finding(rid),
            "mcp list": asyncio.run(call("list_findings")),
            "mcp finding": asyncio.run(call("get_finding", finding_id=rid)),
        }
        private = ("series", "series_label", "series_labels", "discovery_method",
                   "discovery_label", "discovery_labels", "discovery_methods")  # fmt: skip

        def walk(x, where):
            if isinstance(x, dict):
                for k, v in x.items():
                    self.assertNotIn(k, private, where)
                    walk(v, f"{where}.{k}")
            elif isinstance(x, list):
                for i, v in enumerate(x):
                    walk(v, f"{where}[{i}]")
            elif isinstance(x, str):
                self.assertNotIn("case_law", x, where)
                self.assertNotEqual(x, pf.EDITORIAL, where)

        for where, out in outputs.items():
            self.assertTrue(out, where)
            walk(out, where)
        self.assertEqual(outputs["list"]["total"], 2)
        with self.assertRaises(ValueError):  # no series filter on a public file
            app.findings(series=pf.EDITORIAL)
        r = subprocess.run([sys.executable, CLI, "--release", str(release), "findings",
                            "--series", pf.EDITORIAL], capture_output=True, text=True,
                           check=False, timeout=60)  # fmt: skip
        self.assertNotEqual(r.returncode, 0)

    def test_source_checked_is_required_and_not_before_the_analysis(self):
        rec = record(1)
        rec["dates"] = {k: v for k, v in rec["dates"].items() if k != "source_checked"}
        self.assert_build_fails([rec], text="dates.source_checked: missing")
        for day, text in (("2026-12-15", "precedes dates.analysed"),
                          ("17.12.2026", "source_checked: invalid value")):  # fmt: skip
            bad = record(1)
            bad["dates"] = {**bad["dates"], "source_checked": day}
            with self.subTest(day):
                self.assert_build_fails([bad], text=text)
        early = record(1)
        early["dates"] = {**early["dates"], "analysed": "2026-12-10", "source_checked": "2026-12-12"}  # fmt: skip
        self.assert_build_fails([early], text="precedes dates.law_as_of")


if __name__ == "__main__":
    unittest.main()
