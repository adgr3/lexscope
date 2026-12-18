"""P04: provision <-> finding links (also for duplicate numbering), search over the public
text, the one-command candidate (tools/findings_candidate.py) and its offline proof.

Fictional records only, on the synthetic acts release of test_interfaces (Ustawa o
sporcie has two units labelled "Art. 38a"). Keys are TEST keys generated for this run;
releases, packages and user directories live in temporary directories. The pilot run on
real editorial output is opt-in: set LEXSCOPE_P04_RUN (cleanup run directory) and
LEXSCOPE_P04_RELEASE (target acts release); LEXSCOPE_P04_BATCHES (comma separated,
default pilot) and LEXSCOPE_P04_OUT (output root, default a temporary directory).
"""

import asyncio
import contextlib
import io
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric import ed25519

import test_findings_editorial as tfe
from test_interfaces import make_release
from test_packages import pem, trust_for
from test_public_findings import (  # fmt: skip
    FRAGMENT,
    hypothesis,
    record,
    write_approvals,
    write_records,
)
from tools import findings as F
from tools import findings_candidate as fc
from tools import packages as pk
from tools import pipeline
from tools import public_findings as pf

ROOT = Path(__file__).resolve().parent
FIX = {}
SPORT = "DU/2010/857"
FIRST, SECOND = f"{SPORT}:art-38a", f"{SPORT}:art-38a:2"


def records():
    """Three fictional records: an exact unit with a repeated number, an unresolved
    duplicate number (both units are candidates) and an editorial hypothesis."""
    both = {"eli": SPORT, "provision": "art. 38a", "label": "Art. 38a", "unit_ids": [FIRST, SECOND]}  # fmt: skip
    return [
        record(
            1, consequence="Odesłanie bez opisu wymaga ustalenia kolibra po treści."
        ),
        record(
            2,
            unit_candidates=[FIRST, SECOND],
            provisions=[both],
            quotes=[],
            quote_match="no_quote",
            title="Fikcyjna pozycja 2: nie wiadomo, który art. 38a",
        ),
        hypothesis(  # re-authored from case material: no report date (S04: no series)
            3,
            reported=(),
            how_to_verify="Porównaj oba odczytania; słowo kontrolne antylopa.",
            title="Fikcyjna hipoteza 3 o zakresie ochrony sędziów",
        ),
    ]


def setUpModule():
    tmp = tempfile.TemporaryDirectory()
    base = Path(tmp.name)
    FIX.update(tmp=tmp, base=base)
    release = base / "release"
    with contextlib.redirect_stdout(io.StringIO()):
        make_release(release)
    key = ed25519.Ed25519PrivateKey.generate()  # TEST key, lives only in this temp dir
    FIX.update(release=release, key=key, trust=trust_for(key))
    FIX["pem"] = base / "TEST-ONLY-ed25519.pem"
    FIX["pem"].write_bytes(pem(key))
    work = base / "public"
    work.mkdir()
    FIX["records"] = write_records(work / "records.jsonl", records())
    FIX["approvals"] = write_approvals(work / "approvals.json", FIX["records"], release)
    FIX["db"] = work / "public.sqlite"
    pf.build(FIX["records"], FIX["approvals"], release, FIX["db"])
    FIX["acts"] = base / "acts-1.tar"
    # An acts package without identity.sqlite: provisions must still reach findings.
    bare = base / "bare"
    bare.mkdir()
    for f in release.iterdir():
        if f.is_file() and f.name != "identity.sqlite":
            os.link(f, bare / f.name)
    pk.build(bare, "acts", FIX["acts"], "1", sign_key=FIX["pem"])
    FIX["findings_pkg"] = base / "findings-1.tar"
    pk.build(release, "findings", FIX["findings_pkg"], "1", sign_key=FIX["pem"],
             findings=FIX["db"], approvals=FIX["approvals"],
             created="2026-12-16T10:00:00Z")  # fmt: skip
    FIX["target"] = base / "user"
    pk.install(FIX["acts"], FIX["target"], FIX["trust"])
    pk.install(FIX["findings_pkg"], FIX["target"], FIX["trust"])
    FIX["active"] = pipeline.active(FIX["target"] / "releases" / "ACTIVE")
    units = pf.ActTexts(release).units(SPORT)
    FIX["first_fragment"] = next(u["id"] for u in units if u["label"] == "Art. 38a" and u["id"] != FRAGMENT)  # fmt: skip
    tfe.setUpModule()  # fictional P02 inventory and results tree (editorial fixtures)


def tearDownModule():
    tfe.tearDownModule()
    FIX["tmp"].cleanup()


def rid(n):
    return f"fd-{n:016x}"


def app():
    from tools.explorer import Explorer

    return Explorer(FIX["active"])


class TestLinks(unittest.TestCase):
    def links(self, db=None):
        with closing(pf._ro(db or FIX["db"])) as con:
            return [
                (r[0], r[1], r[2], r[3], r[4], r[5])
                for r in con.execute(
                    "SELECT finding_id, unit_id, fragment_id, link, via, same_label FROM links ORDER BY finding_id, seq"
                )
            ]

    def test_rows_for_exact_unit_duplicate_number_and_candidates(self):
        self.assertEqual(
            self.links(),
            [
                (rid(1), SECOND, FRAGMENT, "direct", "unit_id", 2),
                (rid(2), FIRST, FIX["first_fragment"], "candidate", "provision", 2),
                (rid(2), SECOND, FRAGMENT, "candidate", "provision", 2),
                (rid(3), SECOND, FRAGMENT, "direct", "provision", 2),
            ],
        )
        meta = json.loads(fc._meta(FIX["db"])["summary"])["links"]
        self.assertEqual((meta["direct"], meta["candidate"], meta["findings_with_candidates"]), (2, 2, 1))  # fmt: skip

    def test_provision_to_findings_without_identity(self):
        a = app()
        self.assertFalse(
            (FIX["active"] / "identity.sqlite").exists()
        )  # acts without it
        first = a.findings(unit=FIX["first_fragment"])
        self.assertEqual([(r["id"], r["link"]) for r in first["results"]], [(rid(2), "candidate")])  # fmt: skip
        self.assertEqual(first["results"][0]["same_label"], 2)
        second = a.findings(unit=FRAGMENT)
        self.assertEqual(
            [(r["id"], r["link"], r["link_via"]) for r in second["results"]],
            [(rid(1), "direct", "unit_id"), (rid(2), "candidate", "provision"), (rid(3), "direct", "provision")],
        )  # fmt: skip
        # A stable unit_id still works: the links carry the fragment of the bound acts.
        by_stable = a.findings(unit=FIRST)
        self.assertEqual([r["id"] for r in by_stable["results"]], [rid(2)])
        self.assertEqual(by_stable["unit"]["id"], FIX["first_fragment"])
        ctx = a.explore(FRAGMENT)
        self.assertEqual({r["finding_id"]: r["link"] for r in ctx["findings"]["results"]},
                         {rid(1): "direct", rid(2): "candidate", rid(3): "direct"})  # fmt: skip

    def test_finding_to_provisions_shows_the_ambiguity(self):
        got = app().finding(rid(2))
        self.assertEqual(
            got["provisions"], records()[1]["provisions"]
        )  # record field kept
        units = got["release_units"]
        self.assertEqual([(u["fragment_id"], u["link"], u["status"], u["label"], u["same_label"]) for u in units],
                         [(FIX["first_fragment"], "candidate", "current", "Art. 38a", 2),
                          (FRAGMENT, "candidate", "current", "Art. 38a", 2)])  # fmt: skip
        self.assertEqual(len(got["ambiguous"]), 2)
        exact = app().finding(rid(1))
        self.assertEqual([(u["link"], u["same_label"]) for u in exact["release_units"]], [("direct", 2)])  # fmt: skip
        self.assertEqual(exact["ambiguous"], [])

    def tamper(self, sql, args=()):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        copy = tmp / "copy.sqlite"
        shutil.copyfile(FIX["db"], copy)
        with closing(sqlite3.connect(copy)) as con:
            con.execute(sql, args)
            con.commit()
            con.execute("VACUUM")
        return copy

    def test_verify_refuses_tampered_links(self):
        for sql in (
            "DELETE FROM links WHERE finding_id='fd-0000000000000002' AND seq=1",
            f"UPDATE links SET unit_id='{FIRST}' WHERE finding_id='fd-0000000000000001'",
            "INSERT INTO links VALUES('fd-00000000000000ff',0,'DU/2010/857','Art. 38a','x','"
            + "0" * 64
            + "','direct','unit_id',1)",
        ):
            with self.subTest(sql=sql[:40]), self.assertRaises(pf.PublicFindingsError):
                pf.verify_db(self.tamper(sql))
        # A changed link kind keeps the shape: caught against the acts release, also when
        # packaging, never shipped.
        copy = self.tamper("UPDATE links SET link='direct' WHERE finding_id='fd-0000000000000002'")  # fmt: skip
        pf.verify_db(copy)
        with self.assertRaises(pf.PublicFindingsError) as cm:
            pf.verify_db(copy, release=FIX["release"])
        self.assertIn("links differ from the acts release", str(cm.exception))
        out = Path(self.enterContext(tempfile.TemporaryDirectory())) / "f.tar"
        with self.assertRaises(pk.Refused):
            pk.build(FIX["release"], "findings", out, "1", sign_key=FIX["pem"],
                     findings=copy, approvals=FIX["approvals"])  # fmt: skip
        self.assertFalse(out.exists())


class TestReader(unittest.TestCase):
    def test_labels_of_rules_three(self):
        s = F.summary(FIX["active"])
        self.assertTrue(s["public"])
        self.assertEqual(s["rules_version"], pf.RULES_VERSION)
        # S04: no series or discovery method in a public file or its summary.
        for k in ("series", "series_labels", "discovery_methods", "discovery_labels"):
            self.assertNotIn(k, s)
        self.assertEqual(s["editorial_classes"], {"law_reproducible": 2, "interpretation_hypothesis": 1})  # fmt: skip
        self.assertEqual(s["licence"]["licence_id"], "CC-BY-4.0")
        self.assertTrue(s["attribution"])
        self.assertEqual(s["note"], pf.NOTE)
        f = app().finding(rid(3))
        for k in ("series", "series_label", "discovery_method", "discovery_label"):
            self.assertNotIn(k, f)
        self.assertEqual(f["public_label"], pf.LABEL)
        self.assertEqual(f["disclaimer"], pf.DISCLAIMER)
        self.assertEqual((s["label"], s["disclaimer"]), (pf.LABEL, pf.DISCLAIMER))
        for k in ("status", "status_label", "review_type", "review_label", "reviews"):
            self.assertNotIn(k, f)
        for k in ("statuses", "status_labels", "review", "review_labels"):
            self.assertNotIn(k, s)
        self.assertEqual(
            f["model"]["lean_scope"], {**F.HYPOTHESIS_LEAN, "note": F.LEAN_NOTE}
        )
        self.assertEqual(f["model"]["reproduction"]["method"], [records()[2]["how_to_verify"]])  # fmt: skip
        self.assertEqual(f["model"]["reproduction"]["source_lines"], [])
        for k in ("consequence", "counter_argument", "how_to_verify", "alternative_readings"):  # fmt: skip
            self.assertEqual(f[k], records()[2][k])
        self.assertEqual(f["licence"]["licence_id"], "CC-BY-4.0")

    def test_search_over_every_public_text_field(self):
        a = app()
        for query, n, field in (
            ("antylopa", 3, "how_to_verify"),  # only in how_to_verify
            ("KOLIBRA", 1, "consequence"),
            ("sedzia sportowy", None, None),  # no diacritics needed
            ("krajowych", 3, "alternative_readings"),
        ):
            with self.subTest(query=query):
                got = a.findings(query=query)
                ids = [r["id"] for r in got["results"]]
                if n is None:
                    self.assertEqual(set(ids), {rid(1), rid(2), rid(3)})
                    continue
                self.assertEqual(ids, [rid(n)])
                self.assertEqual(got["results"][0]["match"]["field"], field)
        # Metadata is not searchable text: source revision, review type, link kinds.
        for query in ("fictional-results", "agent_editorial", "candidate", "0123abc"):
            self.assertEqual(a.findings(query=query)["total"], 0, query)
        ranked = a.findings(query="art 38a")["results"]
        self.assertEqual(ranked[0]["id"], rid(2))  # the words are in its title

    def test_snippets_come_only_from_public_fields(self):
        a = app()
        recs = {r["id"]: r for r in records()}
        for query in ("art", "38a", "sedzia", "ochrony", "odczytanie", "tekst", "recenzji", "fikcyjna", "kontekst"):  # fmt: skip
            for r in a.findings(query=query, limit=50)["results"]:
                m = r["match"]
                self.assertIn(m["field"], F.SEARCH_FIELDS, query)
                value = recs[r["id"]][m["field"]]
                texts = value if isinstance(value, list) else [value]
                self.assertTrue(any(m["excerpt"] in t for t in texts), (query, m))
                self.assertTrue(m["text"].strip("…") == m["excerpt"])

    def test_same_answers_in_cli_web_and_mcp(self):
        from tools import mcp_tools
        from tools.viewer import Viewer

        a = app()
        viewer = Viewer(a)
        server = mcp_tools.build_server(FIX["active"] / "acts.sqlite", app=a)

        async def call(name, **args):
            result = await server.call_tool(name, args)
            self.assertFalse(result.isError, result.content)
            return result.structuredContent

        web = viewer.route("findings", {"q": "antylopa"})
        mcp = asyncio.run(call("list_findings", query="antylopa"))
        r = subprocess.run([sys.executable, str(ROOT / "lexscope.py"), "--release", str(FIX["active"]),
                            "findings", "--query", "antylopa"],
                           capture_output=True, text=True, check=True)  # fmt: skip
        cli = json.loads(r.stdout)
        self.assertEqual(web["results"][0]["match"], cli["results"][0]["match"])
        self.assertEqual(mcp["results"][0]["match"], cli["results"][0]["match"])
        self.assertEqual(mcp["results"][0]["finding_id"], rid(3))
        unit = asyncio.run(call("list_findings", unit_id=f"fragment:{FIX['first_fragment']}"))  # fmt: skip
        self.assertEqual([(x["finding_id"], x["link"]) for x in unit["results"]], [(rid(2), "candidate")])  # fmt: skip
        detail = asyncio.run(call("get_finding", finding_id=rid(2)))
        self.assertEqual(
            [u["link"] for u in detail["release_units"]], ["candidate"] * 2
        )
        typed = asyncio.run(call("list_findings", verification_type="text_comparison"))
        self.assertEqual(typed["total"], 2)


class TestWithdrawalAndUpdate(unittest.TestCase):
    def test_withdrawn_record_disappears_and_no_old_index_stays(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        target = tmp / "user"
        pk.install(FIX["acts"], target, FIX["trust"])
        pk.install(FIX["findings_pkg"], target, FIX["trust"])
        old = pipeline.active(target / "releases" / "ACTIVE")
        (old / "findings-checks.sqlite").write_bytes(b"old checks")  # a stale side file
        kept = records()[:2]
        rpath = write_records(tmp / "records.jsonl", kept)
        data = json.loads(FIX["approvals"].read_text())
        data["approved"] = [x for x in data["approved"] if x["id"] != rid(3)]
        apath = tmp / "approvals.json"
        apath.write_text(json.dumps(data))
        # Without its approval the record cannot even be built back in.
        with self.assertRaises(pf.PublicFindingsError):
            pf.build(FIX["records"], apath, FIX["release"], tmp / "no.sqlite")
        db2 = tmp / "public-2.sqlite"
        pf.build(rpath, apath, FIX["release"], db2)
        pkg = tmp / "findings-2.tar"
        pk.build(FIX["release"], "findings", pkg, "2", sign_key=FIX["pem"], findings=db2,
                 approvals=apath, created="2026-12-16T11:00:00Z")  # fmt: skip
        report = pk.install(pkg, target, FIX["trust"])
        new = pipeline.active(target / "releases" / "ACTIVE")
        self.assertTrue(report["activated"])
        self.assertNotEqual(new, old)
        self.assertEqual(pk.sha_file(new / "findings.sqlite"), pk.sha_file(db2))
        self.assertEqual([p.name for p in new.iterdir() if p.name.startswith("findings")], ["findings.sqlite"])  # fmt: skip
        from tools.explorer import Explorer

        a = Explorer(new)
        self.assertEqual([r["id"] for r in a.findings(limit=50)["results"]], [rid(1), rid(2)])  # fmt: skip
        self.assertEqual(a.findings(query="antylopa")["total"], 0)
        self.assertNotIn(
            rid(3), [r["id"] for r in a.findings(unit=FRAGMENT)["results"]]
        )
        with self.assertRaises(ValueError):
            a.finding(rid(3))
        with closing(pf._ro(new / "findings.sqlite")) as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM links WHERE finding_id=?", (rid(3),)).fetchone()[0], 0)  # fmt: skip
        pf.verify_db(new / "findings.sqlite")


class TestDeadLinks(unittest.TestCase):
    def test_sources_acts_and_units_resolve(self):
        recs = records()
        self.assertEqual(fc.dead_links(recs, FIX["db"], FIX["release"])["problems"], [])
        bad = json.loads(json.dumps(recs))
        bad[0]["sources"].append({"label": "ELI", "url": "https://eli.gov.pl/eli/DU/1999/1/ogl"})  # fmt: skip
        bad[1]["sources"][0]["url"] = "https://example.org/DU/2010/857"
        found = fc.dead_links(bad, FIX["db"], FIX["release"])["problems"]
        self.assertTrue(any("DU/1999/1" in p for p in found), found)
        self.assertTrue(any("allowed hosts" in p for p in found), found)
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        copy = tmp / "c.sqlite"
        shutil.copyfile(FIX["db"], copy)
        with closing(sqlite3.connect(copy)) as con:
            con.execute("UPDATE links SET fragment_id=? WHERE finding_id=?", ("0" * 64, rid(1)))  # fmt: skip
            con.commit()
        found = fc.dead_links(recs, copy, FIX["release"])["problems"]
        self.assertEqual(found, [f"{rid(1)}: linked fragment not in the acts release"])


class TestGuard(unittest.TestCase):
    def test_guard_records_private_opens_and_blocks_network(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (tmp / "review").mkdir()
        (tmp / "review" / "x.json").write_text("{}")
        guard = fc.Guard([tmp / "review"])
        sys.addaudithook(guard)
        try:
            (tmp / "review" / "x.json").read_text()
            (tmp / "other.txt").write_text("ok")
            with self.assertRaises(OSError):
                socket.getaddrinfo("example.invalid", 443)
        finally:
            guard.active = False
        self.assertEqual([Path(p).name for p in guard.opened], ["x.json"])
        self.assertEqual(guard.network, ["socket.getaddrinfo"])

    def test_probe_reads_everything_and_reports_forbidden_opens(self):
        def run(*forbid):
            cmd = [sys.executable, "-m", "tools.findings_candidate", "probe",
                   "--release", str(FIX["active"]), "--records", str(FIX["records"])]  # fmt: skip
            for f in forbid:
                cmd += ["--forbid", str(f)]
            r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, check=False)  # fmt: skip
            return r.returncode, json.loads(r.stdout)

        code, out = run(FIX["base"] / "public" / "nothing-here")
        self.assertEqual((code, out["problems"]), (0, []), out)
        self.assertEqual(out["counts"], {"read": 3, "searched": 3, "links": 4})
        code, out = run(FIX["target"])  # the installed data itself: must be reported
        self.assertEqual(code, 1)
        self.assertTrue(out["opened"])
        self.assertTrue(any("private paths opened" in p for p in out["problems"]))


class TestPublishCandidate(tfe.Base):
    """The whole P04 command on a fictional editorial run."""

    def batch(self, name="b1"):
        keys = [self.key("D3 #1"), self.key("D3 #2")]
        self.packets(only=keys, batch=name)
        cands = self.cands(name)
        recs, decs = [], []
        for ref in ("D3 #1", "D3 #2"):
            recs.append(self.record(cands[ref]))
            decs.append(self.decision(cands[ref]))
        self.write_batch(name, recs, decs)
        return recs

    def tree(self, folder):
        return {
            p.relative_to(folder).as_posix(): (p.stat().st_mtime_ns, p.read_bytes())
            for p in sorted(Path(folder).rglob("*"))
            if p.is_file()
        }

    def test_one_command_build_package_report_and_offline_proof(self):
        recs = self.batch()
        before = self.tree(self.run_dir / "review")
        out_root = self.tmp / "p04"
        with contextlib.redirect_stderr(io.StringIO()):
            report = fc.publish(os.path.relpath(self.run_dir), os.path.relpath(self.release), ["b1"], "test-agent", os.path.relpath(out_root))  # relative paths: children run elsewhere  # fmt: skip
        self.assertEqual(
            self.tree(self.run_dir / "review"), before
        )  # nothing written there
        self.assertEqual(report["status"], "ok", json.dumps(report.get("proof"), ensure_ascii=False)[:3000])  # fmt: skip
        out = out_root / report["output"]
        files = sorted(
            p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file()
        )
        self.assertEqual(files, ["REPORT.md", "build/approvals.json", "build/records.jsonl",
                                 "findings/public-findings.sqlite", report["package"]["path"], "report.json"])  # fmt: skip
        self.assertEqual(report["counts"]["records"], 2)
        self.assertEqual(report["counts"]["review_type"], {"agent_editorial": 2})
        # Internal statuses stay in the private report, never in the public file.
        self.assertEqual(report["counts"]["status"], {"confirmed": 2})
        # So do series and discovery methods (S04): counted from the private fields.
        for k in ("series", "discovery_method"):
            self.assertEqual(sum(report["counts"][k].values()), 2, k)
        self.assertTrue(all("status" not in r and r["dates"]["source_checked"] == report["source_checked"]
                            for r in map(json.loads, (out / "build/records.jsonl").read_text().splitlines())))  # fmt: skip
        with closing(pf._ro(out / "findings/public-findings.sqlite")) as con:
            cols = [r[1] for r in con.execute("PRAGMA table_info(findings)")]
        self.assertNotIn("status", cols)
        self.assertFalse({"series", "discovery_method"} & set(cols))
        self.assertEqual(report["approvals"]["source"], "draft agent_editorial")
        self.assertEqual(report["dead_links"]["problems"], [])
        self.assertEqual(report["links"]["unlinked"], [])
        self.assertEqual(report["acts_release"]["digests"], pf.acts_of(self.release))
        self.assertEqual(report["licence"]["licence"]["licence_id"], "CC-BY-4.0")
        self.assertIn("TEST", report["package"]["key"])
        self.assertEqual([s["ok"] for s in report["proof"]["steps"]], [True] * 4)
        self.assertIn("network attempts 0", report["proof"]["steps"][1]["summary"])
        text = (out / "report.json").read_text() + (out / "REPORT.md").read_text()
        self.assertNotIn(str(self.tmp), text)  # no absolute paths in the report
        built = [json.loads(x) for x in (out / "build/records.jsonl").read_text().splitlines()]  # fmt: skip
        self.assertEqual(sorted(r["id"] for r in built), sorted(r["id"] for r in recs))
        # Withdrawal: a reviewed list without one record leaves it out (and says so).
        data = json.loads((out / "build/approvals.json").read_text())
        gone = data["approved"].pop()["id"]
        reviewed = self.tmp / "reviewed.json"
        reviewed.write_text(json.dumps(data))
        again = fc.publish(self.run_dir, self.release, ["b1"], "test-agent", out_root,
                           approvals=reviewed, prove=False,
                           now=fc.datetime(2099, 1, 1, tzinfo=fc.UTC),
                           source_checked=report["source_checked"])  # fmt: skip
        self.assertEqual(again["status"], "built", again.get("error"))
        self.assertEqual(again["approvals"]["excluded_without_approval"], [gone])
        with closing(pf._ro(out_root / again["output"] / "findings/public-findings.sqlite")) as con:  # fmt: skip
            self.assertEqual(con.execute("SELECT COUNT(*) FROM findings WHERE id=?", (gone,)).fetchone()[0], 0)  # fmt: skip

    def test_refuses_without_batches_and_on_failed_batch(self):
        with self.assertRaises(fc.CandidateError):
            fc.publish(
                self.run_dir, self.release, [], "x", self.tmp / "p04", prove=False
            )
        recs = self.batch()
        bad = dict(recs[0], title="Tekst z sygn. akt w opisie")
        self.write_batch("b1", [bad, recs[1]], [json.loads(x) for x in (self.run_dir / "review/batches/b1/decisions.jsonl").read_text().splitlines()])  # fmt: skip
        report = fc.publish(self.run_dir, self.release, ["b1"], "x", self.tmp / "p04", prove=False)  # fmt: skip
        self.assertEqual(report["status"], "failed")
        self.assertIn("batches failed validation", report["error"])
        self.assertFalse((self.tmp / "p04" / report["output"] / "package").exists())


@unittest.skipUnless(
    os.environ.get("LEXSCOPE_P04_RUN") and os.environ.get("LEXSCOPE_P04_RELEASE"),
    "opt-in: LEXSCOPE_P04_RUN and LEXSCOPE_P04_RELEASE (real editorial output)",
)
class TestPilotCandidate(unittest.TestCase):
    def test_pilot_publishes_and_proves(self):
        batches = os.environ.get("LEXSCOPE_P04_BATCHES", "pilot").split(",")
        out_root = os.environ.get("LEXSCOPE_P04_OUT") or self.enterContext(tempfile.TemporaryDirectory())  # fmt: skip
        report = fc.publish(os.environ["LEXSCOPE_P04_RUN"], os.environ["LEXSCOPE_P04_RELEASE"],
                            batches, "p04-test", out_root)  # fmt: skip
        self.assertEqual(report["status"], "ok", report.get("error") or report.get("proof"))  # fmt: skip


if __name__ == "__main__":
    unittest.main()
