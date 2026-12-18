"""N03: findings after a change of the law, corrections, public export and navigation
finding <-> provision in CLI, web API and MCP, on two synthetic releases.

Release A is the fixture release of test_interfaces plus an invented act with expenditure
limits. Release B changes Art. 52 of the labour code, removes Art. 39 of the sport act
(the two Art. 38a stay) and changes one yearly limit. Cases, courts and signatures are
the invented ones of test_findings.
"""

import contextlib
import hashlib
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

import test_interfaces as base
from test_findings import write_results
from tools import findings, findings_update

ROOT = Path(__file__).resolve().parent
CLI = str(ROOT / "lexscope.py")
LIMIT = "DU/2020/100"
SIGNATURES = ("II AKa 777/23", "II PK 444/12")


def limit_text(last):
    return (
        "Ustawa o finansach testowych\fArt. 5. 1. Maksymalny limit wydatków budżetu "
        "państwa na lata 2021–2023 wynosi 30 mln zł, z tego w poszczególnych latach: "
        f"w 2021 r. – 10 mln zł; w 2022 r. – 10 mln zł; w 2023 r. – {last} mln zł.\f"
        "Art. 6. Ustawa wchodzi w życie po upływie 14 dni.\f"
    )


D6_LIMIT = """
## Ustawa o finansach testowych (DU/2020/100), 2026-12-11

### D6 #2. Ustawa o finansach testowych, art. 5: suma limitów wydatków na lata 2021–2023 nie zgadza się z kwotą łączną

Model policzył sumę. „Maksymalny limit wydatków budżetu państwa na lata 2021–2023 wynosi 30 mln zł”.
"""


def when(day):
    return datetime(2026, 12, day, 10, tzinfo=UTC)


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def tree(root):
    return {p: digest(p) for p in sorted(Path(root).rglob("*")) if p.is_file()}


FX = {}


def setUpModule():
    tmp = tempfile.TemporaryDirectory()
    work = Path(tmp.name)
    FX.update(tmp=tmp, work=work, a=work / "a", b=work / "b")
    base.REFERENCES.setdefault(LIMIT, {})  # make_release reads ELI references per act
    acts_a = {
        **base.ACTS,
        LIMIT: (
            "Ustawa",
            "O",
            0,
            "Ustawa z dnia 1 stycznia 2020 r. o finansach testowych.",
            limit_text("5"),
        ),
    }
    acts_b = {**base.ACTS2, LIMIT: acts_a[LIMIT][:4] + (limit_text("10"),)}
    kp = acts_b["DU/1974/141"]
    acts_b["DU/1974/141"] = kp[:4] + (
        kp[4].replace(
            "z winy pracownika.",
            "z winy pracownika w razie ciężkiego naruszenia obowiązków.",
        ),
    )
    with contextlib.redirect_stdout(io.StringIO()):
        base.make_release(FX["a"], acts_a)
        base.make_release(FX["b"], acts_b, FX["a"])
    results = write_results(work / "results")
    d6 = results / "d6_findings.md"
    d6.write_text(d6.read_text(encoding="utf-8") + D6_LIMIT, encoding="utf-8")
    FX["results"] = results
    out = FX["a"] / findings.FILENAME
    FX["import"] = findings.import_results(
        results, FX["a"], out, work / "import.json", now=when(15)
    )
    # The findings move with the new release; recomputed checks sit next to them.
    shutil.copy(out, FX["b"] / findings.FILENAME)
    FX["findings"] = FX["b"] / findings.FILENAME
    FX["checks"] = FX["b"] / findings.CHECKS_FILE
    FX["before"] = {"a": tree(FX["a"]), "findings": digest(FX["findings"])}
    FX["run"] = findings_update.check(
        FX["findings"],
        FX["b"],
        FX["a"],
        FX["checks"],
        work / "check.json",
        now=when(16),
    )
    FX["refs"] = {
        r["source_ref"]: r["id"]
        for r in findings.list_findings(FX["findings"], limit=200)["results"]
    }


def tearDownModule():
    FX["tmp"].cleanup()


def ref(name):
    return FX["refs"][name]


def state(name):
    return findings_update.latest(FX["checks"])[ref(name)]


class ReimportTests(unittest.TestCase):
    def test_reimport_without_duplicates_and_pin(self):
        out = FX["work"] / "again.sqlite"
        first = findings.import_results(FX["results"], FX["a"], out, now=when(15))
        second = findings.import_results(FX["results"], FX["a"], out, now=when(16))
        self.assertEqual(second["changes"], {})
        listed = findings.list_findings(out, limit=200)["results"]
        ids = [r["id"] for r in listed]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(len(ids), first["counts"]["distinct_findings"])
        with sqlite3.connect(out) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM runs").fetchone()[0], 2)
        pin = first["pin"]
        self.assertEqual(pin, second["pin"])
        self.assertEqual(pin["files"], len(json.loads((FX["work"] / "import.json").read_text())["files_used"]))  # fmt: skip
        self.assertEqual(findings.summary(FX["a"])["source_pin"]["inputs_sha256"], pin["inputs_sha256"])  # fmt: skip

    @unittest.skipUnless(shutil.which("git"), "git not installed")
    def test_git_pin(self):
        repo = FX["work"] / "snapshot"
        shutil.copytree(FX["results"], repo / "results")
        git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]  # fmt: skip
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        for args in (["init", "-q"], ["add", "."], ["commit", "-qm", "snapshot"]):
            subprocess.run(git + args, check=True, env=env, capture_output=True)
        head = subprocess.run(git + ["rev-parse", "HEAD"], check=True, env=env, capture_output=True, text=True).stdout.strip()  # fmt: skip
        out = FX["work"] / "pinned.sqlite"
        got = findings.import_results(
            repo / "results", FX["a"], out, expect_commit=head[:12], require_pin=True
        )
        self.assertEqual((got["pin"]["kind"], got["pin"]["commit"]), ("git", head))
        self.assertEqual((got["pin"]["subdir"], got["pin"]["dirty"]), ("results", False))  # fmt: skip
        with self.assertRaises(ValueError):
            findings.import_results(repo / "results", FX["a"], out, expect_commit="0" * 12)  # fmt: skip
        (repo / "results" / "notatka.txt").write_text("zmiana\n")
        with self.assertRaises(ValueError):
            findings.import_results(repo / "results", FX["a"], out, require_pin=True)


class CheckTests(unittest.TestCase):
    def test_states(self):
        self.assertEqual(state("D3 #1")["state"], "provision_changed")
        self.assertEqual(state("D8 #1")["state"], "provision_changed")
        removed = state("D5 #1")
        self.assertEqual((removed["state"], removed["reason"]), ("provision_removed", "identity_removed"))  # fmt: skip
        ambiguous = state("D9 #1")  # two units labelled Art. 38a, no quote decides
        self.assertEqual((ambiguous["state"], ambiguous["reason"]), ("ambiguous", "several_candidates"))  # fmt: skip
        self.assertEqual(state("D6 #1")["state"], "unchanged")
        self.assertEqual(state("D1 A5")["state"], "needs_review")
        self.assertEqual(state("D1 A1")["scope"], "act")
        for name in ("D3 #1", "D5 #1", "D9 #1", "D1 A5"):
            self.assertTrue(state(name)["review"], name)
        self.assertFalse(state("D6 #1")["review"])
        counts = FX["run"]["counts"]
        self.assertEqual(sum(counts["states"].values()), counts["findings"])
        self.assertLessEqual(set(counts["states"]), set(findings.UPDATE_STATES))
        self.assertEqual(counts["needs_review"], sum(1 for c in findings_update.latest(FX["checks"]).values() if c["review"]))  # fmt: skip

    def test_deterministic_tests_recomputed_apart_from_import(self):
        tests = {t["test"]: t for t in state("D3 #1")["tests"]}
        quote = tests["quote_location"]
        self.assertEqual((quote["imported"], quote["recomputed"]), ("normalized", "normalized"))  # fmt: skip
        # The formal date test and the interpretation cannot be rerun locally.
        self.assertIn("formal_date_test", state("D3 #1")["not_recomputed"])
        numbering = {t["test"]: t for t in state("D6 #1")["tests"]}["numbering"]
        self.assertEqual(numbering["claim"], "duplicate_number")
        self.assertTrue(numbering["claim_still_holds"])
        gone = {t["test"]: t for t in state("D5 #1")["tests"]}["numbering"]
        self.assertEqual((gone["baseline"], gone["recomputed"]), ("unique", "missing"))
        limit = {t["test"]: t for t in state("D6 #2")["tests"]}["limit_sum"]
        self.assertEqual(state("D6 #2")["state"], "provision_changed")
        self.assertTrue(limit["changed"])
        self.assertEqual(limit["baseline"]["checks"][0]["difference"], -500000000)
        self.assertTrue(limit["recomputed"]["checks"][0]["match"])
        # Imported values stay as imported; the check lives in its own file.
        self.assertEqual(state("D3 #1")["imported"]["quote_match"], "normalized")
        with sqlite3.connect(FX["findings"]) as db:
            names = {r[0] for r in db.execute("SELECT name FROM sqlite_master")}
        self.assertNotIn("checks", names)

    def test_inputs_untouched(self):
        self.assertEqual(tree(FX["a"]), FX["before"]["a"])
        self.assertEqual(digest(FX["findings"]), FX["before"]["findings"])
        with self.assertRaises(ValueError):
            findings_update.check(FX["findings"], FX["b"], FX["a"], FX["findings"])

    def test_cli(self):
        out = FX["work"] / "cli-checks.sqlite"
        run = subprocess.run(
            [
                sys.executable,
                "-m",
                "tools.findings",
                "check",
                str(FX["findings"]),
                "--release",
                str(FX["b"]),
                "--baseline",
                str(FX["a"]),
                "--out",
                str(out),
            ],
            capture_output=True,
            text=True,
            cwd=ROOT,
            check=False,
            timeout=120,
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(run.stdout)["counts"]["states"], FX["run"]["counts"]["states"])  # fmt: skip


class CorrectionTests(unittest.TestCase):
    def test_correction_appends_history(self):
        path = FX["work"] / "corrected.sqlite"
        shutil.copy(FX["findings"], path)
        fid = ref("D9 #1")
        before = findings.get_finding(path, fid)["history"]
        got = findings.review(path, fid, "correction", "DU/2010/857:art-38a", "unit_id", "wybór ręczny", "test", when(17))  # fmt: skip
        self.assertEqual(got["history"][: len(before)], before)
        self.assertEqual(got["history"][-1]["change"], "correction")
        self.assertEqual(got["corrected"], {"unit_id": "DU/2010/857:art-38a"})
        self.assertIsNone(
            got["unit_id"]
        )  # the imported value stays visible as imported
        again = findings.review(path, fid, "correction", "DU/2010/857:art-38a:2", "unit_id", None, None, when(18))  # fmt: skip
        self.assertEqual([r["value"] for r in again["reviews"]], ["DU/2010/857:art-38a", "DU/2010/857:art-38a:2"])  # fmt: skip
        self.assertEqual((again["history"][-1]["before"], again["history"][-1]["after"]), ("DU/2010/857:art-38a", "DU/2010/857:art-38a:2"))  # fmt: skip
        rated = findings.review(path, fid, "assessment", "uncertain", now=when(18))
        self.assertEqual(rated["model"]["assessment"]["manual"], "uncertain")
        self.assertEqual(rated["model"]["assessment"]["source_status"], rated["status"])
        # A re-import keeps manual entries and the whole history.
        n = len(rated["history"])
        findings.import_results(FX["results"], FX["a"], path, now=when(19))
        kept = findings.get_finding(path, fid)
        self.assertEqual(len(kept["reviews"]), 3)
        self.assertEqual(kept["history"][:n], rated["history"])
        for bad in (("assessment", "maybe", None), ("correction", "x", "status"), ("correction", None, "unit_id")):  # fmt: skip
            with self.assertRaises(ValueError):
                findings.review(path, fid, bad[0], bad[1], bad[2])
        with self.assertRaises(ValueError):
            findings.review(path, "fd-0", "assessment", "agree")


class ModelTests(unittest.TestCase):
    def test_layers_and_wording(self):
        f = findings.get_finding(FX["findings"], ref("D3 #1"))
        m = f["model"]
        self.assertEqual(
            set(m)
            >= {
                "observation",
                "evidence_type",
                "lean_scope",
                "assessment",
                "after_update",
                "reproduction",
                "back_link",
                "source",
                "version",
            },
            True,
        )
        self.assertFalse(m["evidence_type"]["proves_legal_error"])
        self.assertEqual(m["evidence_type"]["note"], findings.FORMAL_NOTE)
        self.assertEqual(f["caveats"][0], findings.FORMAL_NOTE)
        self.assertIn("nie jest dowodem błędu prawnego", findings.NOTE)
        self.assertTrue(m["lean_scope"]["formalized"])
        self.assertFalse(findings.get_finding(FX["findings"], ref("D6 #1"))["model"]["lean_scope"]["formalized"])  # fmt: skip
        self.assertEqual(m["back_link"]["web"], f"#finding?id={f['id']}")
        self.assertTrue(m["reproduction"]["source_lines"])
        self.assertEqual(m["source"]["pin"]["kind"], "files")


class ExportTests(unittest.TestCase):
    def test_public_export(self):
        out = FX["work"] / "public" / "findings.sqlite"
        report = FX["work"] / "public" / "report.json"
        before = digest(FX["findings"])
        got = findings_update.export_public(FX["findings"], out, report, now=when(20))
        self.assertEqual(digest(FX["findings"]), before)
        c = got["counts"]
        self.assertEqual(c["published"] + c["omitted"], c["source_rows"])
        self.assertEqual(c["omitted_by_reason"], {"court_ruling_primary": 2})
        self.assertEqual(got["leak_scan"], {})
        raw = out.read_bytes()
        for sig in (*SIGNATURES, "999901", "saos.org.pl"):
            self.assertNotIn(sig.encode(), raw)
        with sqlite3.connect(out) as db:
            db.row_factory = sqlite3.Row
            rows = {r["source_ref"]: dict(r) for r in db.execute("SELECT * FROM findings")}  # fmt: skip
            self.assertNotIn("judgments", rows["D6 #1"])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM occurrences WHERE origin='D9'").fetchone()[0], 0)  # fmt: skip
        self.assertNotIn("D9 #1", rows)
        d6 = rows["D6 #1"]
        self.assertNotIn("court_ruling", d6["evidence"])
        self.assertNotIn("D9", json.loads(d6["also_in"]))
        self.assertIn("evidence", json.loads(d6["redacted"]))
        self.assertIn(findings.FORMAL_NOTE, json.loads(rows["D3 #1"]["caveats"]))
        detail = json.loads(report.read_text())
        self.assertEqual(len(detail["omitted"]), c["omitted"])
        self.assertEqual(sum(c["redacted_fields"].values()), sum(len(r["fields"]) for r in detail["redacted_rows"]))  # fmt: skip
        with self.assertRaises(ValueError):  # always a new file
            findings_update.export_public(FX["findings"], out)

    def test_marker_in_description_is_redacted(self):
        path = FX["work"] / "marked.sqlite"
        shutil.copy(FX["findings"], path)
        with sqlite3.connect(path) as db:
            db.execute(
                "UPDATE findings SET detail=?, claim=? WHERE source_ref='D3 #1'",
                (
                    "Opis. Sąd Okręgowy w Testowie, 1.02.2024, I C 12/24: niejasne.",
                    "Odesłanie do przepisu o sądzie właściwym.",  # statute words only
                ),
            )
            # D6 #1 is linked to a ruling (D9): general court words count there.
            db.execute(
                "UPDATE findings SET claim=? WHERE source_ref='D6 #1'",
                ("Ten sam artykuł, który sąd uznał za niejasny.",),
            )
        approved = FX["work"] / "approved.txt"
        approved.write_text(f"# zatwierdzone\n{ref('D3 #1')}\n{ref('D6 #1')}\n{ref('D9 #1')}\n")  # fmt: skip
        out = FX["work"] / "marked-public.sqlite"
        got = findings_update.export_public(path, out, approved=approved)
        c = got["counts"]
        self.assertEqual(c["published"], 2)
        self.assertEqual(c["omitted_by_reason"]["court_ruling_primary"], 1)
        self.assertEqual(c["omitted_by_reason"]["not_approved"], c["source_rows"] - 3)
        self.assertIn("detail:signature", c["redactions"])
        self.assertIn("claim:court_word", c["redactions"])
        self.assertNotIn(b"I C 12/24", out.read_bytes())
        with sqlite3.connect(out) as db:
            claims = dict(db.execute("SELECT source_ref, claim FROM findings"))
        self.assertEqual(claims["D3 #1"], "Odesłanie do przepisu o sądzie właściwym.")
        self.assertEqual(claims["D6 #1"], findings_update.PLACEHOLDER)
        self.assertTrue(got["court_words_kept"])


class NavigationTests(unittest.TestCase):
    """finding -> provision and provision -> findings through one Explorer function."""

    @classmethod
    def setUpClass(cls):
        from tools.explorer import Explorer

        cls.app = Explorer(FX["b"])

    def cli(self, *args):
        run = subprocess.run(
            [sys.executable, CLI, "--release", str(FX["b"]), *args],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        return json.loads(run.stdout)

    def test_explorer_and_cli(self):
        fid = ref("D9 #1")
        f = self.app.finding(fid)
        self.assertEqual([(p["unit_id"], p["link"]) for p in f["release_units"]], [("DU/2010/857:art-38a", "candidate"), ("DU/2010/857:art-38a:2", "candidate")])  # fmt: skip
        self.assertEqual(f["model"]["after_update"]["state"], "ambiguous")
        self.assertEqual(self.cli("finding", fid), f)
        removed = self.app.finding(ref("D5 #1"))["release_units"]
        self.assertEqual([(p["unit_id"], p["status"]) for p in removed], [("DU/2010/857:art-39", "removed")])  # fmt: skip
        back = self.app.findings(unit="DU/2010/857:art-38a:2", limit=50)
        links = {r["source_ref"]: r["link"] for r in back["results"]}
        self.assertEqual(links["D6 #1"], "direct")
        self.assertEqual(links["D9 #1"], "candidate")
        self.assertEqual(back["unit"]["unit_id"], "DU/2010/857:art-38a:2")
        self.assertEqual({r["source_ref"]: r["update_state"] for r in back["results"]}["D6 #1"], "unchanged")  # fmt: skip
        self.assertEqual(self.cli("findings", "--unit", "DU/2010/857:art-38a:2", "--limit", "50"), back)  # fmt: skip

    def test_web_api(self):
        from tools.viewer import Viewer

        viewer = Viewer(self.app)
        fid = ref("D3 #1")
        self.assertEqual(viewer.route("finding", {"id": fid}), self.app.finding(fid))
        unit = self.app.finding(fid)["release_units"][0]["unit_id"]
        listed = viewer.route("findings", {"unit": unit})
        self.assertEqual(listed, self.app.findings(unit=unit, limit=50))
        self.assertIn(fid, [r["id"] for r in listed["results"]])
        script = (ROOT / "web/app.js").read_text(encoding="utf-8")
        for needle in ("f.release_units", "after_update", "api('findings',{unit:"):
            self.assertIn(needle, script)


class McpNavigationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.log = self.enterContext(open(os.devnull, "w"))  # server request log

    async def test_mcp(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        from tools.explorer import Explorer

        app = Explorer(FX["b"])
        config = StdioServerParameters(
            command=sys.executable, args=[CLI, "--release", str(FX["b"]), "mcp"]
        )
        async with (
            stdio_client(config, self.log) as (r, w),
            ClientSession(r, w) as s,
        ):
            await s.initialize()

            async def call(name, **args):
                result = await s.call_tool(name, args)
                self.assertFalse(result.isError, result.content)
                return result.structuredContent

            fid = ref("D9 #1")
            got = await call("get_finding", finding_id=fid)
            want = app.finding(fid)
            self.assertEqual([p["unit_id"] for p in got["release_units"]], [p["unit_id"] for p in want["release_units"]])  # fmt: skip
            self.assertEqual(got["model"]["after_update"]["state"], "ambiguous")
            unit = got["release_units"][1]["unit_id"]
            page = await call("get_unit", unit_id=unit, max_chars=40)
            self.assertEqual(page["unit_id"], unit)
            listed = await call("list_findings", unit_id=unit, limit=50)
            links = {r["finding_id"]: r["link"] for r in listed["results"]}
            self.assertEqual(links[fid], "candidate")
            self.assertEqual(links[ref("D6 #1")], "direct")


if __name__ == "__main__":
    unittest.main()
